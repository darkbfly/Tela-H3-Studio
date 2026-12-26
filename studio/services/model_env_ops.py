# -*- coding: utf-8 -*-
"""Self-updater, environment auto-fixers, model downloader, quantizer, RefMod builder & MCP lifecycle."""

from __future__ import annotations

import importlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import time
from typing import Any
import zipfile

from fastapi import HTTPException
import requests

from studio.compilers.media_grid import _is_audio_path, _is_video_path
from studio.compilers.solver_guards import (
    _compute_streaming_budget,
    compute_safe_vram_gb,
    compute_vram_budget_presets,
)
from studio.compilers.specs_features import (
    _resolve_auto_text_encoder_cli,
    _resolve_effective_video_vae_cli,
    _resolve_nested_catalog_vae,
)
from studio.core import context as core_context
from studio.core.config_store import (
    MODEL_DOWNLOAD_SOURCES,
    MODEL_DOWNLOAD_SOURCE_LABELS,
    _fallback_model_roots,
    _mask_proxy_url,
    _norm_model_dir_key,
    _normalize_gpu_limit,
    _normalize_model_download_proxy,
    _normalize_model_download_source,
    _normalize_preview_mode,
    _normalize_text_quant,
    _normalize_video_codec,
    _normalize_video_preset,
    _proxy_env_vars,
    _resolve_comfy_models_dir,
    _tela_runtime_env,
    _validate_model_download_proxy,
    load_config,
    save_config,
)
from studio.core.context import (
    BEST_TELA_VERSION,
    BIN_DIR,
    OUTPUT_DIR,
    RECOMMENDED_TELA_VERSION,
    ROOT_DIR,
    STUDIO_DIR,
    STUDIO_VERSION,
    TELA_EXE,
    UPLOAD_DIR,
    app_attr,
)
from studio.core.hardware_doctor import (
    _device_cli_flags,
    _invalidate_gpu_caches,
    _probe_exe_output,
    add_dir_to_persistent_windows_path,
    check_cuda_runtime_details,
    compute_ram_budget_flags,
    compute_tela_capabilities,
    compute_vram_budget_flags,
    find_tool,
    get_cached_doctor,
    get_host_memory_info,
    get_tela_version,
    inject_nvidia_cuda_paths,
    probe_ffmpeg_capabilities,
    refresh_windows_path,
    run_tela_doctor,
    set_persistent_env_models,
    tela_version_at_least,
)
from studio.mcp_server import (
    DEFAULT_MCP_PORT,
    McpBridge,
    generate_mcp_token,
    resolve_opaque_media_id,
)
from studio.model_registry import (
    MODEL_CATALOG,
    _read_safetensors_header,
    build_bundle_model_ids,
    inspect_controlnet_header,
    inspect_dial_header,
    inspect_latent_upscaler_header,
    inspect_safetensors_header,
    inspect_text_encoder_header,
    scan_models_directory,
)
from studio.schemas import (
    ComfySetupReq,
    DownloadBundleReq,
    DownloadReq,
    McpConfigReq,
    NewbieSetupReq,
    QuantizeReq,
    RefModBuildReq,
    SettingsReq,
    UpdatePrepareReq,
    UpdateRollbackReq,
)
from studio.services.generation_runner import _enqueue_render_batch, _get_doc_for_enqueue
from studio.task_queue import BatchQueueController, KIND_TO_FOLDER, extract_video_last_frame
from studio.updater import (
    BACKUP_NAME_RE,
    GITHUB_RELEASES_URL,
    TELA_RELEASES_URL,
    UPDATE_RESTART_EXIT_CODE,
    apply_pending_update,
    check_remote_release,
    create_backup,
    download_release_archive,
    evaluate_tela_compatibility,
    get_update_paths,
    is_git_repo,
    list_backups,
    load_cached_check,
    mark_last_result_seen,
    normalize_update_mirror,
    read_last_result,
    save_cached_check,
    stage_archive_for_apply,
    validate_update_archive,
)


# ==============================================================================
# Tela Studio Self-Updater & Compatible Tela Engine Metadata
# ==============================================================================
def _build_update_local_meta(cfg: dict[str, Any], doctor: dict[str, Any] | None = None) -> dict[str, Any]:
    root_dir = Path(app_attr("ROOT_DIR", ROOT_DIR))
    tela_exe = Path(app_attr("TELA_EXE", TELA_EXE))
    studio_ver = str(app_attr("STUDIO_VERSION", STUDIO_VERSION))
    rec_tela = str(app_attr("RECOMMENDED_TELA_VERSION", RECOMMENDED_TELA_VERSION))
    best_tela = str(app_attr("BEST_TELA_VERSION", BEST_TELA_VERSION))
    git_fn = app_attr("is_git_repo", is_git_repo)
    tela_ver_fn = app_attr("get_tela_version", get_tela_version)
    os_mod = app_attr("os", os)

    paths = get_update_paths(root_dir)
    cached = load_cached_check(root_dir, max_age_sec=0)
    last_res = read_last_result(root_dir)
    unseen_res = last_res if (last_res and not last_res.get("seen")) else None
    git_managed = git_fn(root_dir)
    supervised = os_mod.environ.get("TELA_SUPERVISED") == "1"
    pending_apply = paths["pending_file"].is_file()
    local_tela = (doctor or {}).get("tela_version") if isinstance(doctor, dict) else tela_ver_fn()
    tela_exists = (doctor or {}).get("tela_exists") if isinstance(doctor, dict) else tela_exe.is_file()
    min_tela = (
        str(cached.get("min_tela_version") or rec_tela)
        if (cached and cached.get("update_available"))
        else rec_tela
    )
    best_tela_eff = (
        str(cached.get("best_tela_version") or best_tela)
        if (cached and cached.get("update_available"))
        else best_tela
    )
    tela_compat = evaluate_tela_compatibility(
        str(local_tela or ""),
        bool(tela_exists),
        min_tela_version=min_tela,
        best_tela_version=best_tela_eff,
    )
    return {
        "current_version": studio_ver,
        "git_managed": git_managed,
        "supervised": supervised,
        "pending_apply": pending_apply,
        "auto_check_update": cfg.get("auto_check_update", True) is not False,
        "update_mirror": cfg.get("update_mirror", ""),
        "skipped_update_version": cfg.get("skipped_update_version", ""),
        "backups": list_backups(root_dir),
        "unseen_result": unseen_res,
        "tela_compat": tela_compat,
        "releases_url": GITHUB_RELEASES_URL,
        "tela_releases_url": TELA_RELEASES_URL,
    }


def _enrich_update_check_response(
    raw: dict[str, Any],
    cfg: dict[str, Any],
) -> dict[str, Any]:
    root_dir = Path(app_attr("ROOT_DIR", ROOT_DIR))
    tela_exe = Path(app_attr("TELA_EXE", TELA_EXE))
    studio_ver = str(app_attr("STUDIO_VERSION", STUDIO_VERSION))
    rec_tela = str(app_attr("RECOMMENDED_TELA_VERSION", RECOMMENDED_TELA_VERSION))
    best_tela_const = str(app_attr("BEST_TELA_VERSION", BEST_TELA_VERSION))
    git_fn = app_attr("is_git_repo", is_git_repo)
    tela_ver_fn = app_attr("get_tela_version", get_tela_version)
    os_mod = app_attr("os", os)

    res = dict(raw)
    git_managed = git_fn(root_dir)
    supervised = os_mod.environ.get("TELA_SUPERVISED") == "1"
    skipped_ver = str(cfg.get("skipped_update_version") or "").strip().lstrip("vV")
    latest_ver = str(res.get("latest_version") or "").strip().lstrip("vV")
    update_avail = bool(res.get("update_available"))
    has_sha = bool(res.get("has_verified_sha256"))
    has_asset = bool(res.get("asset_url"))

    local_tela = tela_ver_fn()
    tela_exists = tela_exe.is_file()
    min_tela = str(res.get("min_tela_version") or rec_tela)
    best_tela = str(res.get("best_tela_version") or best_tela_const)
    if not update_avail:
        min_tela = rec_tela
        best_tela = best_tela_const

    res["current_version"] = studio_ver
    res["git_managed"] = git_managed
    res["supervised"] = supervised
    res["skipped"] = bool(update_avail and skipped_ver and latest_ver == skipped_ver)
    res["can_self_update"] = bool(update_avail and not git_managed and has_sha and has_asset)
    if update_avail and git_managed:
        res["block_reason"] = "检测到当前目录为 Git 仓库，请使用 git pull 更新，避免覆盖本地代码库。"
    elif update_avail and not has_asset:
        res["block_reason"] = "该版本未附带标准 Release 压缩包，请前往 GitHub Releases 手动下载。"
    elif update_avail and not has_sha:
        res["block_reason"] = "缺少官方 SHA-256 校验值，已拒绝自动覆盖，请前往 GitHub Releases 手动核对下载。"
    else:
        res["block_reason"] = ""
    res["pending_apply"] = get_update_paths(root_dir)["pending_file"].is_file()
    res["backups"] = list_backups(root_dir)
    res["tela_compat"] = evaluate_tela_compatibility(
        local_tela,
        tela_exists,
        min_tela_version=min_tela,
        best_tela_version=best_tela,
    )
    return res


def _worker_prepare_studio_update(mirror_override: str | None) -> dict[str, Any]:
    root_dir = Path(app_attr("ROOT_DIR", ROOT_DIR))
    studio_ver = str(app_attr("STUDIO_VERSION", STUDIO_VERSION))
    rec_tela = str(app_attr("RECOMMENDED_TELA_VERSION", RECOMMENDED_TELA_VERSION))
    best_tela = str(app_attr("BEST_TELA_VERSION", BEST_TELA_VERSION))
    git_fn = app_attr("is_git_repo", is_git_repo)
    tasks = app_attr("TASKS", None)
    os_mod = app_attr("os", os)

    if git_fn(root_dir):
        raise RuntimeError("检测到当前目录为 Git 仓库，请使用 git pull 更新，避免覆盖本地代码库。")

    cfg = app_attr("load_config", load_config)()
    mirror = normalize_update_mirror(
        mirror_override if mirror_override is not None else str(cfg.get("update_mirror") or "")
    )
    if tasks is not None:
        tasks.log("→ 正在核对 GitHub 最新正式版元数据与官方 SHA-256 校验值...")
    info = check_remote_release(
        current_version=studio_ver,
        default_min_tela=rec_tela,
        default_best_tela=best_tela,
        mirror=mirror,
        timeout=12.0,
    )
    if not info.get("ok"):
        raise RuntimeError(info.get("error") or "暂时无法连接 GitHub 获取更新信息。")
    if not info.get("update_available"):
        if tasks is not None:
            tasks.log(f"✓ 当前已是最新版本 v{studio_ver}，无需更新。")
        return {
            "kind": "update",
            "ready_to_restart": False,
            "already_latest": True,
            "from_version": studio_ver,
            "to_version": info.get("latest_version") or studio_ver,
        }
    if not info.get("asset_url") or not info.get("asset_name"):
        raise RuntimeError("最新版本缺少标准 Release 压缩包，请前往 GitHub 手动下载。")
    if not info.get("has_verified_sha256"):
        raise RuntimeError("缺少官方 SHA-256 校验值，已拒绝自动覆盖，请前往 GitHub Releases 手动核对下载。")

    latest_ver = str(info["latest_version"])
    expected_sha = str(info["expected_sha256"])
    paths = get_update_paths(root_dir)
    archive_path = paths["updates_dir"] / Path(str(info["asset_name"])).name

    download_release_archive(
        str(info["asset_url"]),
        archive_path,
        mirror=mirror,
        log_cb=tasks.log if tasks is not None else (lambda _m: None),
        cancel_cb=(lambda: tasks.cancel_flag) if tasks is not None else (lambda: False),
    )

    if tasks is not None:
        tasks.log(f"→ 正在校验压缩包 SHA-256 与白名单路径安全 ({expected_sha[:12]}…)...")
    validate_update_archive(archive_path, expected_sha256=expected_sha, require_core_files=True)
    if tasks is not None:
        tasks.log("  ✓ SHA-256 与白名单路径校验通过！")
        tasks.log(f"→ 正在备份当前版本 v{studio_ver}（不触碰配置文件、模型与输出作品）...")
    backup_zip = create_backup(root_dir, studio_ver)
    if tasks is not None:
        tasks.log(f"  ✓ 旧版备份已保存：{backup_zip.name}")
        tasks.log("→ 正在安全解压到更新暂存区...")
    pending = stage_archive_for_apply(
        root_dir,
        archive_path,
        action="apply_update",
        from_version=studio_ver,
        to_version=latest_ver,
        backup_zip=backup_zip,
        expected_sha256=expected_sha,
    )
    if tasks is not None:
        tasks.log(f"✓ 更新包 v{latest_ver} 已校验并准备就绪，即将安全重启应用更新...")
    return {
        "kind": "update",
        "ready_to_restart": True,
        "from_version": studio_ver,
        "to_version": latest_ver,
        "backup_name": backup_zip.name,
        "file_count": pending["file_count"],
        "requirements_changed": pending["requirements_changed"],
        "supervised": os_mod.environ.get("TELA_SUPERVISED") == "1",
    }


def _schedule_server_exit(exit_code: int, delay_sec: float = 0.35) -> None:
    code = int(exit_code)
    core_context._EXIT_CODE_OVERRIDE = code
    app_mod = sys.modules.get("studio.app")
    if app_mod is not None:
        app_mod._EXIT_CODE_OVERRIDE = code

    def _trigger() -> None:
        time.sleep(delay_sec)
        mcp = app_attr("MCP_SERVER", None)
        if mcp is not None:
            try:
                mcp.stop()
            except Exception:
                pass
        srv = app_attr("_UVICORN_SERVER", core_context._UVICORN_SERVER)
        if srv is not None:
            srv.should_exit = True
            time.sleep(5.0)
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(code)

    app_attr("threading", threading).Thread(target=_trigger, daemon=True).start()


# ==============================================================================
# Environment Auto-Fixers (Official CUDA pip/PATH + Portable FFmpeg)
# ==============================================================================
def _local_ai_search_roots() -> list[Path]:
    os_mod = app_attr("os", os)
    roots: list[Path] = []
    for p in (
        os_mod.environ.get("CONDA_PREFIX", ""),
        str(Path(sys.executable).resolve().parent),
        r"C:\AIGC",
        r"D:\AIGC",
        os.path.join(os_mod.environ.get("LOCALAPPDATA", ""), "Programs"),
        os.path.join(os_mod.environ.get("USERPROFILE", ""), "anaconda3"),
        os.path.join(os_mod.environ.get("USERPROFILE", ""), "miniconda3"),
        r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA",
    ):
        if p and Path(p).is_dir():
            roots.append(Path(p))
    return roots


def _try_borrow_ffmpeg_from_paths(extra_roots: list[Path]) -> bool:
    os_mod = app_attr("os", os)
    bin_dir = Path(app_attr("BIN_DIR", BIN_DIR))
    probe_caps = app_attr("probe_ffmpeg_capabilities", probe_ffmpeg_capabilities)
    probe_exe = app_attr("_probe_exe_output", _probe_exe_output)

    if os_mod.name != "nt":
        return probe_caps()["ok"]
    caps = probe_caps()
    if caps["ok"] and caps["has_libx264"]:
        return True
    for r in extra_roots:
        if not r or not r.is_dir():
            continue
        try:
            candidates = list(r.rglob("ffmpeg.exe"))
        except OSError:
            candidates = []
        for cand_ff in candidates:
            cand_probe = cand_ff.with_name("ffprobe.exe")
            if not cand_probe.is_file():
                continue
            ok_v, _ = probe_exe(str(cand_ff), ["-version"])
            ok_e, enc_out = probe_exe(str(cand_ff), ["-hide_banner", "-encoders"])
            ok_p, _ = probe_exe(str(cand_probe), ["-version"])
            if not (ok_v and ok_p and ok_e and "libx264" in enc_out):
                continue
            tmp_ff = bin_dir / "ffmpeg.exe.tmp_borrow"
            tmp_fp = bin_dir / "ffprobe.exe.tmp_borrow"
            try:
                shutil.copy2(str(cand_ff), str(tmp_ff))
                shutil.copy2(str(cand_probe), str(tmp_fp))
                # Verify standalone portability in BIN_DIR (catches DLL-dependent non-static builds)
                ok_standalone, enc_standalone = probe_exe(str(tmp_ff), ["-hide_banner", "-encoders"])
                ok_probe_standalone, _ = probe_exe(str(tmp_fp), ["-version"])
                if ok_standalone and ok_probe_standalone and "libx264" in enc_standalone:
                    os.replace(str(tmp_ff), str(bin_dir / "ffmpeg.exe"))
                    os.replace(str(tmp_fp), str(bin_dir / "ffprobe.exe"))
                    return True
            finally:
                for leftover in (tmp_ff, tmp_fp):
                    if leftover.exists():
                        try:
                            leftover.unlink()
                        except OSError:
                            pass
    return False


def _pip_install_with_pypi_fallback(
    pkgs: list[str],
    *,
    desc: str,
    only_binary: bool = False,
    upgrade: bool = False,
) -> int:
    """Installs pip packages trying Tsinghua PyPI mirror first and falling back to official PyPI."""
    tasks = app_attr("TASKS", None)
    base_cmd = [sys.executable, "-m", "pip", "install"]
    if upgrade:
        base_cmd.append("-U")
    if only_binary:
        base_cmd.append("--only-binary=:all:")
    base_cmd.extend(pkgs)
    rc = tasks.run_cmd([*base_cmd, "-i", "https://pypi.tuna.tsinghua.edu.cn/simple"])
    if rc != 0:
        if tasks is not None:
            tasks.log(f"⚠ {desc} 清华源失败，切换官方 PyPI 源 (https://pypi.org/simple) 重试...")
        rc = tasks.run_cmd([*base_cmd, "-i", "https://pypi.org/simple"])
    return rc


def _worker_fix_cublas() -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    check_cuda = app_attr("check_cuda_runtime_details", check_cuda_runtime_details)
    inject_fn = app_attr("inject_nvidia_cuda_paths", inject_nvidia_cuda_paths)
    pip_fn = app_attr("_pip_install_with_pypi_fallback", _pip_install_with_pypi_fallback)

    details = check_cuda()
    if details["ok"]:
        tk = str(details.get("toolkit") or "cu12").upper()
        if tasks is not None:
            tasks.log(f"✓ {tk} 核心运行库 (cudart / cublas / cublasLt) 已就绪！")
        return {"ok": True, "source": "already_installed"}

    missing = details["missing_dlls"]
    is_cu13 = details.get("toolkit") == "cu13"
    pkgs: list[str] = []
    if is_cu13:
        if "cudart64_13.dll" in missing:
            pkgs.append("nvidia-cuda-runtime-cu13")
        if "cublasLt64_13.dll" in missing:
            pkgs.append("nvidia-cublas-cu13")
        tk_label = "CUDA 13"
    else:
        if "cudart64_12.dll" in missing:
            pkgs.append("nvidia-cuda-runtime-cu12")
        if "cublas64_12.dll" in missing or "cublasLt64_12.dll" in missing:
            pkgs.append("nvidia-cublas-cu12")
        tk_label = "CUDA 12"

    if tasks is not None:
        tasks.log(f"⬇ 正在通过 pip 安装 NVIDIA 官方 {tk_label} 运行库包 ({', '.join(pkgs)})...")
    rc = pip_fn(pkgs, desc=f"{tk_label} 运行库", only_binary=True)
    if rc != 0:
        raise RuntimeError(f"自动安装 {tk_label} 运行库失败，请检查网络连接或手动安装 NVIDIA {tk_label} Toolkit。")

    importlib.invalidate_caches()
    injected = inject_fn()
    if not check_cuda()["ok"]:
        raise RuntimeError(f"安装已完成但仍未检测到 {tk_label} DLL，请重启程序后重试。")

    if tasks is not None:
        tasks.log(f"✓ {tk_label} 运行库已就位：{', '.join(str(p) for p in injected)}")
    return {"ok": True, "packages": pkgs, "paths": [str(p) for p in injected]}


def _download_file_stream(url: str, dst: Path, label: str, *, min_bytes: int = 10 * 1024 * 1024) -> bool:
    tasks = app_attr("TASKS", None)
    req_mod = app_attr("requests", requests)
    tmp = dst.with_suffix(dst.suffix + ".part")
    try:
        headers = {"User-Agent": "Tela-Studio/0.4"}
        with req_mod.get(url, stream=True, timeout=30, headers=headers) as resp:
            if not resp.ok:
                if tasks is not None:
                    tasks.log(f"  ⚠ 源返回状态 {resp.status_code} ({label})")
                return False
            total_bytes = int(resp.headers.get("content-length") or 0)
            done_bytes = 0
            last_report_mb = -10
            with open(tmp, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 512):
                    if tasks is not None and tasks.cancel_flag:
                        raise RuntimeError("任务已取消")
                    if not chunk:
                        continue
                    f.write(chunk)
                    done_bytes += len(chunk)
                    done_mb = int(done_bytes / (1024 * 1024))
                    if done_mb - last_report_mb >= 10:
                        last_report_mb = done_mb
                        if tasks is not None:
                            if total_bytes > 0:
                                tasks.log(f"  → 正在下载 {label}: {done_mb} MB / {total_bytes // (1024 * 1024)} MB")
                            else:
                                tasks.log(f"  → 正在下载 {label}: {done_mb} MB")
        if tmp.is_file() and tmp.stat().st_size >= min_bytes:
            if dst.exists():
                dst.unlink()
            tmp.replace(dst)
            return True
    except RuntimeError:
        raise
    except Exception as exc:
        if tasks is not None:
            tasks.log(f"  ⚠ 镜像直连提示 ({label}): {exc}")
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return False


FFMPEG_FULL_WINDOWS_SOURCES: tuple[tuple[str, str], ...] = (
    (
        "gh-proxy 镜像 (BtbN Full GPL)",
        "https://gh-proxy.com/https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    ),
    (
        "GitHub 官方 (BtbN Full GPL)",
        "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip",
    ),
    (
        "Gyan.dev 官方 (FFmpeg Release Essentials)",
        "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
    ),
)


def _extract_ffmpeg_zip_to_bin(zip_path: Path, bin_dir: Path) -> bool:
    """Safely extract ffmpeg.exe, ffprobe.exe (and optional ffplay.exe) from an official zip archive."""
    probe_exe = app_attr("_probe_exe_output", _probe_exe_output)
    wanted = ("ffmpeg.exe", "ffprobe.exe", "ffplay.exe")
    staged: dict[str, Path] = {}
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            members: dict[str, zipfile.ZipInfo] = {}
            for info in zf.infolist():
                if info.is_dir():
                    continue
                norm_name = info.filename.replace("\\", "/")
                if norm_name.startswith("/") or ".." in Path(norm_name).parts:
                    continue
                base = Path(norm_name).name.lower()
                if base in wanted and (base not in members or "/bin/" in norm_name.lower()):
                    members[base] = info
            if "ffmpeg.exe" not in members or "ffprobe.exe" not in members:
                return False
            bin_dir.mkdir(parents=True, exist_ok=True)
            for base, info in members.items():
                tmp_exe = bin_dir / f"{base}.new"
                with zf.open(info, "r") as src, open(tmp_exe, "wb") as dst:
                    shutil.copyfileobj(src, dst, length=1024 * 1024)
                staged[base] = tmp_exe

        ok_enc, enc_out = probe_exe(str(staged["ffmpeg.exe"]), ["-hide_banner", "-encoders"])
        ok_probe, _ = probe_exe(str(staged["ffprobe.exe"]), ["-version"])
        if not (ok_enc and ok_probe and "libx264" in enc_out):
            return False

        for base, tmp_exe in staged.items():
            os.replace(str(tmp_exe), str(bin_dir / base))
        return True
    finally:
        for tmp_exe in staged.values():
            if tmp_exe.exists():
                try:
                    tmp_exe.unlink()
                except OSError:
                    pass


def _worker_fix_ffmpeg(force_upgrade: bool = False) -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    os_mod = app_attr("os", os)
    bin_dir = Path(app_attr("BIN_DIR", BIN_DIR))
    probe_caps = app_attr("probe_ffmpeg_capabilities", probe_ffmpeg_capabilities)
    add_path_fn = app_attr("add_dir_to_persistent_windows_path", add_dir_to_persistent_windows_path)
    refresh_path_fn = app_attr("refresh_windows_path", refresh_windows_path)
    borrow_fn = app_attr("_try_borrow_ffmpeg_from_paths", _try_borrow_ffmpeg_from_paths)
    roots_fn = app_attr("_local_ai_search_roots", _local_ai_search_roots)
    dl_stream_fn = app_attr("_download_file_stream", _download_file_stream)
    extract_zip_fn = app_attr("_extract_ffmpeg_zip_to_bin", _extract_ffmpeg_zip_to_bin)

    caps = probe_caps()
    if not force_upgrade and caps["ok"] and caps["has_libx264"] and caps["ffprobe_path"]:
        ff_dir = Path(caps["ffmpeg_path"]).resolve().parent
        path_added = add_path_fn(ff_dir)
        if tasks is not None:
            tasks.log(
                f"✓ FFmpeg 与 FFprobe 已就绪 ({caps['version'] or ff_dir})"
                + ("，并已确认写入系统用户 PATH。" if path_added else "。")
            )
        return {"ok": True, **probe_caps()}

    if not force_upgrade and borrow_fn(roots_fn()):
        add_path_fn(bin_dir)
        caps_after = probe_caps()
        if tasks is not None:
            tasks.log(f"✓ 已从本机现有环境自动关联完整 FFmpeg，并写入用户 PATH：{bin_dir}")
        return {"ok": True, **caps_after}

    if os_mod.name == "nt":
        archive_path = bin_dir / "ffmpeg_latest_win64.zip"
        try:
            for src_label, url in FFMPEG_FULL_WINDOWS_SOURCES:
                if tasks is not None:
                    tasks.log(f"⬇ 正在下载最新完整版 FFmpeg ({src_label})...")
                if dl_stream_fn(url, archive_path, src_label, min_bytes=20 * 1024 * 1024):
                    if tasks is not None:
                        tasks.log("⚙ 正在解压校验 ffmpeg.exe / ffprobe.exe / libx264 编码器...")
                    if extract_zip_fn(archive_path, bin_dir):
                        add_path_fn(bin_dir)
                        caps_new = probe_caps()
                        if tasks is not None:
                            tasks.log(f"✓ 最新完整版 FFmpeg 安装完成 ({caps_new['version']})，并已自动写入 Windows 用户 PATH！")
                        return {"ok": True, **caps_new}
                    if tasks is not None:
                        tasks.log("  ⚠ 解压校验未通过，尝试下一镜像源...")
        finally:
            if archive_path.exists():
                try:
                    archive_path.unlink()
                except OSError:
                    pass

    if os_mod.name != "nt":
        raise RuntimeError(
            "Linux/macOS 请通过系统包管理器安装完整版 FFmpeg（含 ffmpeg 与 ffprobe），例如："
            "sudo apt-get update && sudo apt-get install -y ffmpeg 或 sudo dnf install -y ffmpeg。"
        )
    if tasks is not None:
        tasks.log("尝试调用 winget 兜底安装 FFmpeg ...")
    rc = tasks.run_cmd([
        "winget",
        "install",
        "--id",
        "Gyan.FFmpeg",
        "-e",
        "--accept-source-agreements",
        "--accept-package-agreements",
    ])
    refresh_path_fn()
    caps_winget = probe_caps()
    if rc == 0 or caps_winget["ok"]:
        if caps_winget.get("ffmpeg_path"):
            add_path_fn(Path(caps_winget["ffmpeg_path"]).resolve().parent)
        caps_final = probe_caps()
        if caps_final["ok"]:
            if tasks is not None:
                tasks.log(f"✓ FFmpeg 安装就绪并已加入 PATH：{caps_final['ffmpeg_path']}")
            return {"ok": True, **caps_final}
    raise RuntimeError("自动配置完整版 FFmpeg 未成功，请检查网络连接后重试。")


def _worker_fix_all_env() -> dict[str, Any]:
    app_attr("_worker_fix_cublas", _worker_fix_cublas)()
    app_attr("_worker_fix_ffmpeg", _worker_fix_ffmpeg)()
    return {"ok": True}


# ==============================================================================
# Smart Dual-Source Model Downloader + Header Completeness Verification
# ==============================================================================
def _ensure_download_sdks(download_source: str = "auto") -> None:
    route = _normalize_model_download_source(download_source)
    required: list[tuple[str, str]] = []
    if route in ("auto", "modelscope"):
        required.append(("modelscope", "modelscope"))
    if route in ("auto", "hf_mirror", "huggingface"):
        required.append(("huggingface_hub", "huggingface_hub"))
    missing: list[str] = []
    for mod, pkg in required:
        try:
            __import__(mod)
        except ImportError:
            missing.append(pkg)
    if missing:
        tasks = app_attr("TASKS", None)
        if tasks is not None:
            tasks.log(f"▶ 正在准备下载引擎 ({', '.join(missing)}) ...")
        rc = app_attr("_pip_install_with_pypi_fallback", _pip_install_with_pypi_fallback)(
            missing, desc="下载 SDK", only_binary=False, upgrade=True
        )
        if rc != 0:
            raise RuntimeError(f"安装下载组件 ({', '.join(missing)}) 失败：清华源与官方 PyPI 均未成功，请检查网络连接/系统代理后重试。")


def _is_valid_downloaded_model(file_path: Path, category: str, gpu_cc: int = 0) -> bool:
    min_bytes = 16 if category == "dials" else (1024 * 1024 if category == "vae_approx" else 5 * 1024 * 1024)
    if not file_path.is_file() or file_path.stat().st_size < min_bytes:
        return False
    if category == "diffusion_models":
        return bool(inspect_safetensors_header(file_path, gpu_cc=gpu_cc).get("valid"))
    if category == "text_encoders":
        allow_amp = tela_version_at_least(app_attr("get_tela_version", get_tela_version)(), (0, 5, 11))
        return bool(inspect_text_encoder_header(file_path, gpu_cc=gpu_cc, allow_ampere_nvfp4=allow_amp).get("valid"))
    if category == "latent_upscale_models":
        return bool(inspect_latent_upscaler_header(file_path).get("valid"))
    if category == "model_patches":
        return bool(inspect_controlnet_header(file_path).get("valid"))
    if category == "dials":
        return bool(inspect_dial_header(file_path).get("valid"))
    hdr, _ = _read_safetensors_header(file_path)
    return hdr is not None


def _worker_download_models(
    model_ids: list[str],
    models_dir: Path,
    gpu_cc: int = 0,
    download_source: str = "auto",
    download_proxy: str = "",
) -> dict[str, Any]:
    route = _normalize_model_download_source(download_source)
    route_label = MODEL_DOWNLOAD_SOURCE_LABELS[route]
    proxy_url = _normalize_model_download_proxy(download_proxy)
    proxy_env = _proxy_env_vars(proxy_url)
    catalog = app_attr("MODEL_CATALOG", MODEL_CATALOG)
    catalog_by_id = {m["id"]: m for m in catalog}
    targets = [catalog_by_id[mid] for mid in dict.fromkeys(model_ids) if mid in catalog_by_id]
    tasks = app_attr("TASKS", None)
    check_cuda = app_attr("check_cuda_runtime_details", check_cuda_runtime_details)
    find_fn = app_attr("find_tool", find_tool)
    ensure_sdks_fn = app_attr("_ensure_download_sdks", _ensure_download_sdks)
    is_valid_fn = app_attr("_is_valid_downloaded_model", _is_valid_downloaded_model)
    fix_cublas_fn = app_attr("_worker_fix_cublas", _worker_fix_cublas)
    fix_ffmpeg_fn = app_attr("_worker_fix_ffmpeg", _worker_fix_ffmpeg)
    studio_dir = Path(app_attr("STUDIO_DIR", STUDIO_DIR))

    with tasks.lock:
        tasks.download_items = [
            {"id": item["id"], "name": item["name"], "state": "pending", "source": "",
             "models_dir": str(models_dir)}
            for item in targets
        ]
    if not check_cuda()["ok"]:
        tasks.log("▶ [前置自检 1/2] 检测到缺少 CUDA 12 运行库，正在自动补齐...")
        fix_cublas_fn()
    if not (find_fn("ffmpeg") and find_fn("ffprobe")):
        tasks.log("▶ [前置自检 2/2] 检测到缺少 FFmpeg，正在自动配齐...")
        fix_ffmpeg_fn()
    if not model_ids:
        tasks.log("✓ 所选模型已全部齐备！")
        return {"ok": True, "completed": []}
    if not targets:
        raise RuntimeError("未选择有效的模型项")
    tasks.log(f"▶ 当前模型下载路由：{route_label}")
    if proxy_url:
        tasks.log(f"▶ 当前模型下载代理：{_mask_proxy_url(proxy_url)}")
    ensure_sdks_fn(route)

    total = len(targets)
    completed: list[str] = []
    tmp_dl = models_dir / "_studio_dl_tmp"
    allow_ms = route in ("auto", "modelscope")
    if route == "auto":
        hf_endpoints: tuple[tuple[str, str], ...] = (
            ("HF-Mirror 镜像", "https://hf-mirror.com"),
            ("HuggingFace 官方源", "https://huggingface.co"),
        )
    elif route == "hf_mirror":
        hf_endpoints = (("HF-Mirror 镜像", "https://hf-mirror.com"),)
    elif route == "huggingface":
        hf_endpoints = (("HuggingFace 官方源", "https://huggingface.co"),)
    else:
        hf_endpoints = ()

    fast_dl_script = studio_dir / "fast_hf_downloader.py"
    for idx, item in enumerate(targets, start=1):
        if tasks.cancel_flag:
            break
        cat_dir = models_dir / item["category"]
        cat_dir.mkdir(parents=True, exist_ok=True)
        final_dst = cat_dir / item["filename"]

        if is_valid_fn(final_dst, item["category"], gpu_cc=gpu_cc):
            tasks.log(f"[{idx}/{total}] ✓ 校验完整，自动跳过：{item['name']} ({item['filename']})")
            tasks.set_download_item(item["id"], state="installed")
            completed.append(item["filename"])
            continue
        elif final_dst.is_file():
            tasks.log(f"[{idx}/{total}] ⚠ 检测到不完整残缺文件，将重新下载：{item['filename']}")

        tasks.log(f"[{idx}/{total}] ⬇ 准备下载：{item['name']} (约 {item['size_gb']} GB)")
        tasks.set_download_item(item["id"], state="downloading")
        downloaded_ok = False

        if allow_ms:
            if item.get("ms_repo") and item.get("ms_path"):
                tasks.log(f"  → 连接阿里云 ModelScope 源：{item['ms_repo']} ...")
                tasks.set_download_item(item["id"], source="ModelScope")
                stage_dir = tmp_dl / "modelscope" / item["id"]
                stage_dir.mkdir(parents=True, exist_ok=True)
                ms_env = dict(proxy_env) if proxy_env else None
                rc = tasks.run_cmd(
                    [
                        sys.executable,
                        "-u",
                        str(fast_dl_script),
                        "--provider",
                        "modelscope",
                        item["ms_repo"],
                        item["ms_path"],
                        str(stage_dir),
                    ],
                    env=ms_env,
                )
                cand_in_stage = stage_dir / item["ms_path"]
                if tasks.cancel_flag:
                    raise RuntimeError("下载任务已取消")
                if rc == 0:
                    tasks.set_download_item(item["id"], state="verifying")
                    if is_valid_fn(cand_in_stage, item["category"], gpu_cc=gpu_cc):
                        if tasks.cancel_flag:
                            raise RuntimeError("下载任务已取消")
                        os.replace(cand_in_stage, final_dst)
                        downloaded_ok = True
                if not downloaded_ok and route == "auto":
                    tasks.set_download_item(item["id"], state="downloading")
                    tasks.log("  ⚠ ModelScope 源未完成，切换至 HF-Mirror 国内镜像源兜底...")
            elif route == "modelscope":
                tasks.set_download_item(item["id"], state="failed")
                raise RuntimeError(
                    f"当前下载路由（{route_label}）不支持该模型（未提供魔搭源）：{item['name']} ({item['filename']})。"
                    "请手动切换其他源或「自动智能 (auto)」路由后重试。"
                )

        if not downloaded_ok and hf_endpoints:
            if item.get("hf_repo") and item.get("hf_path"):
                tmp_dl.mkdir(parents=True, exist_ok=True)
                for ep_label, ep_url in hf_endpoints:
                    if downloaded_ok or tasks.cancel_flag:
                        break
                    tasks.log(f"  → 连接 {ep_label} ({ep_url})：{item['hf_repo']} ...")
                    tasks.set_download_item(item["id"], source=ep_label)
                    hf_env = {"HF_HUB_DISABLE_XET": "1", "HF_ENDPOINT": ep_url}
                    if proxy_env:
                        hf_env.update(proxy_env)
                    rc = tasks.run_cmd(
                        [sys.executable, "-u", str(fast_dl_script), item["hf_repo"], item["hf_path"], str(tmp_dl)],
                        env=hf_env,
                    )
                    staged_file = tmp_dl / item["hf_path"]
                    if rc == 0 and not tasks.cancel_flag:
                        tasks.set_download_item(item["id"], state="verifying")
                        if is_valid_fn(staged_file, item["category"], gpu_cc=gpu_cc):
                            if tasks.cancel_flag:
                                raise RuntimeError("下载任务已取消")
                            os.replace(staged_file, final_dst)
                        else:
                            tasks.set_download_item(item["id"], state="downloading")
                            continue
                        downloaded_ok = is_valid_fn(final_dst, item["category"], gpu_cc=gpu_cc)
            elif route in ("hf_mirror", "huggingface"):
                tasks.set_download_item(item["id"], state="failed")
                raise RuntimeError(
                    f"当前下载路由（{route_label}）不支持该模型（未提供 HuggingFace 源）：{item['name']} ({item['filename']})。"
                    "请手动切换其他源或「自动智能 (auto)」路由后重试。"
                )

        if not downloaded_ok:
            if tasks.cancel_flag:
                raise RuntimeError("下载任务已取消")
            tasks.set_download_item(item["id"], state="failed")
            if route == "auto":
                raise RuntimeError(
                    f"下载失败或文件校验未通过：{item['name']} ({item['filename']})。"
                    "如遇 SSL/代理连接错误，请检查系统代理或取消勾选 SSL 拦截后再点击重试（支持断点续传）。"
                )
            raise RuntimeError(
                f"当前下载路由（{route_label}）下载失败或文件校验未通过：{item['name']} ({item['filename']})。"
                "单源模式不自动回退，请手动切换其他源或「自动智能 (auto)」路由后重试（支持断点续传）。"
            )

        tasks.set_download_item(item["id"], state="installed")
        tasks.log(f"  ✓ 下载并校验就位：{final_dst}")
        completed.append(item["filename"])

    return {"ok": True, "completed": completed, "download_source": route, "download_proxy": proxy_url}


# ==============================================================================
# Local INT4 / NVFP4 Quantizer & RefMod Builder
# ==============================================================================
def _auto_quant_dst_name(src_ckpt: str, fmt: str) -> str:
    stem = Path(src_ckpt).stem
    stem = re.sub(r"[_-]?(int8|bf16|convrot|pruned)$", "", stem, flags=re.I)
    return f"{stem}-local-{fmt}.safetensors"


def _worker_quantize(
    models_dir: Path,
    src_ckpt: str,
    fmt: str,
    dst_name: str,
    gpu_device: int = 0,
    gpu_count: int = 1,
    category: str = "diffusion_models",
    extra_roots: list[Path] | None = None,
    cfg: dict[str, Any] | None = None,
    av_lambda: float | None = None,
    keep_int8_blocks: str = "",
) -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    tela_exe = app_attr("TELA_EXE", TELA_EXE)
    scan_fn = app_attr("scan_models_directory", scan_models_directory)
    load_cfg_fn = app_attr("load_config", load_config)
    env_fn = app_attr("_tela_runtime_env", _tela_runtime_env)

    cat_sub = "text_encoders" if category == "text_encoders" else "diffusion_models"
    base_dir = (models_dir / cat_sub).resolve()
    raw_src = (src_ckpt or "").strip()
    if not raw_src or Path(raw_src).is_absolute():
        raise RuntimeError(f"非法的源模型路径：{src_ckpt}")
    src_path = (base_dir / raw_src).resolve()
    if not src_path.is_relative_to(base_dir) or not src_path.is_file():
        src_path_fallback: Path | None = None
        if extra_roots:
            scan_q = scan_fn(models_dir, extra_roots=extra_roots)
            pool = scan_q.get("available_text_encoders", []) if cat_sub == "text_encoders" else scan_q.get("available_dit", [])
            req_norm = raw_src.replace("\\", "/").lower()
            for entry in pool:
                fn = str(entry.get("filename") or "").replace("\\", "/").lower()
                if fn == req_norm or Path(fn).name.lower() == Path(req_norm).name:
                    cand = Path(str(entry.get("abs_path") or ""))
                    if cand.is_file():
                        src_path_fallback = cand
                        break
        if src_path_fallback is None:
            raise RuntimeError(f"找不到源模型：{src_path}")
        src_path = src_path_fallback
    qfmt = "nvfp4" if fmt.lower().strip() == "nvfp4" else "int4"
    final_name = Path((dst_name or "").strip() or _auto_quant_dst_name(src_ckpt, qfmt)).name
    if not final_name or final_name in (".", ".."):
        raise RuntimeError("非法的目标模型文件名")
    if not final_name.endswith(".safetensors"):
        final_name += ".safetensors"
    dst_dir = (models_dir / cat_sub).resolve()
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst_path = (dst_dir / final_name).resolve()
    if not dst_path.is_relative_to(dst_dir):
        raise RuntimeError(f"非法的目标模型路径：{final_name}")
    dev_flags = ["--device", str(max(0, int(gpu_device)))] if (gpu_device > 0 or gpu_count > 1) else []
    cmd = [
        str(tela_exe),
        "quantize",
        *dev_flags,
        "--models",
        str(models_dir),
        "--in",
        str(src_path),
        "--format",
        qfmt,
        "-o",
        str(dst_path),
    ]
    tela_ver_q = app_attr("get_tela_version", get_tela_version)()
    caps_q = app_attr("compute_tela_capabilities", compute_tela_capabilities)(tela_ver_q)
    if caps_q.get("quantize_v2_mixed"):
        if av_lambda is not None and math.isfinite(float(av_lambda)):
            cmd += ["--av-lambda", f"{float(av_lambda):g}"]
        kib = (keep_int8_blocks or "").strip()
        if kib:
            cmd += ["--keep-int8-blocks", kib]
    tasks.log(f"执行本机 {qfmt.upper()} 权重压制 ({cat_sub})：{src_ckpt} -> {final_name}")
    rc = tasks.run_cmd(cmd, env=env_fn(cfg if isinstance(cfg, dict) else load_cfg_fn()))
    if rc != 0 or not dst_path.is_file():
        raise RuntimeError(f"本机压制 {qfmt.upper()} 未成功：{tasks.last_tela_error() or '请查看实时日志'}")
    return {"ok": True, "output_model": final_name, "format": qfmt, "category": cat_sub}


def _worker_build_refmod(req: RefModBuildReq, cfg: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    tela_exe = app_attr("TELA_EXE", TELA_EXE)
    scan_fn = app_attr("scan_models_directory", scan_models_directory)
    fb_roots_fn = app_attr("_fallback_model_roots", _fallback_model_roots)
    env_fn = app_attr("_tela_runtime_env", _tela_runtime_env)

    models_dir = Path(cfg["models_dir"])
    refmod_dir = (models_dir / "refmods").resolve()
    refmod_dir.mkdir(parents=True, exist_ok=True)
    raw_clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (req.name or "").strip()).strip(". ")
    stem = raw_clean[:-12].strip(". ") if raw_clean.lower().endswith(".safetensors") else raw_clean
    if not stem or stem in (".", "..") or ".." in stem:
        raise RuntimeError("请填写有效的 RefMod 模块名称（不能包含路径分隔符或特殊非法字符）。")
    out_file = (refmod_dir / f"{stem}.safetensors").resolve()
    if not out_file.is_relative_to(refmod_dir):
        raise RuntimeError("无效的 RefMod 输出路径。")

    items = [x.strip() for x in (req.ref_items or []) if x.strip()]
    if not items:
        raise RuntimeError("请至少选择 1 个参考图像、视频或音频来编译 RefMod。")
    for it in items:
        if not Path(it).is_file():
            raise RuntimeError(f"找不到参考素材：{it}")

    gpu_cc = int(doc.get("gpu_cc") or 0)
    tela_ver = str(doc.get("tela_version") or "")
    extra_roots_rm = fb_roots_fn(cfg, doc)
    scan_rm = scan_fn(
        models_dir,
        gpu_cc=gpu_cc,
        extra_roots=extra_roots_rm,
        tela_version=tela_ver,
    )
    text_quant_rm = _normalize_text_quant(str(cfg.get("text_quant") or "auto"))
    text_int4_rm = bool(cfg.get("text_int4", False) or text_quant_rm == "int4")
    eff_tq_rm = "int4" if (text_quant_rm == "auto" and text_int4_rm) else text_quant_rm
    cli_te = _resolve_auto_text_encoder_cli(scan_rm, str(models_dir), text_quant_rm, text_int4_rm)
    cli_vvae = _resolve_effective_video_vae_cli(scan_rm, str(models_dir))
    cli_avae = _resolve_nested_catalog_vae(scan_rm, "audio_vae_fp32", str(models_dir))
    caps_rm = doc.get("tela_caps") if isinstance(doc.get("tela_caps"), dict) else compute_tela_capabilities(tela_ver, probe_cli=True)
    ram_flags_rm = compute_ram_budget_flags(
        cfg,
        ram_budget_supported=bool(caps_rm.get("ram_budget", False)),
        spill_dir_supported=bool(caps_rm.get("spill_dir", False)),
    )
    models_args_rm: list[str] = (
        [] if extra_roots_rm else ["--models", str(models_dir)]
    )
    vram_gb_rm = float(doc.get("vram_total_gb") or 0.0)
    vram_free_rm = float(doc.get("vram_free_gb") or 0.0)
    policy_rm = str(cfg.get("vram_policy") or "auto")
    vram_budget_rm, _, _, _ = _compute_streaming_budget(
        vram_gb_rm,
        compute_safe_vram_gb(vram_total_gb=vram_gb_rm, vram_free_gb=vram_free_rm),
        policy_rm,
        est_active_gb=12.0,
        vram_free_gb=vram_free_rm,
        vram_budget_mode=str(cfg.get("vram_budget_mode") or "recommended"),
        vram_budget_custom_gb=float(cfg.get("vram_budget_custom_gb") or 0.0),
        tela_version=tela_ver,
    )

    cmd = [
        str(tela_exe),
        "refmod",
        *_device_cli_flags(doc, cfg),
        *models_args_rm,
    ]
    if cli_te:
        cmd += ["--text-encoder", cli_te]
    if eff_tq_rm != "auto":
        cmd += ["--quant", f"text={eff_tq_rm}"]
    if cli_vvae:
        cmd += ["--video-vae", cli_vvae]
    if cli_avae:
        cmd += ["--audio-vae", cli_avae]
    cmd += compute_vram_budget_flags(
        vram_gb_rm,
        policy_rm,
        explicit_budget=vram_budget_rm,
        skip_auto_cap=not bool(vram_budget_rm),
    )
    cmd += ram_flags_rm
    rm_sz_mode = (getattr(req, "ref_size_mode", "1mp") or "1mp").strip().lower()
    if rm_sz_mode in ("match", "max") and not caps_rm.get("ref_match_max"):
        rm_sz_mode = "1mp"
    elif rm_sz_mode not in ("1mp", "match", "max"):
        rm_sz_mode = "1mp"
    for it in items:
        if _is_video_path(it) or _is_audio_path(it):
            cmd += ["--ref", it]
        else:
            cmd += ["--ref", f"{it}:{rm_sz_mode}"]
    if req.mask_path and req.mask_path.strip():
        cmd += ["--mask", req.mask_path.strip()]
    concept = (req.concept or "").strip().lower()
    if concept in ("character", "object", "scene", "motion", "audio"):
        cmd += ["--concept", concept]
    if req.description and req.description.strip():
        cmd += ["--description", req.description.strip()]
    retention = (req.retention or "").strip()
    if retention:
        cmd += ["--retention", retention]
    dtype = (req.dtype or "bf16").strip().lower()
    if dtype in ("f32", "f16", "bf16"):
        cmd += ["--dtype", dtype]
    cmd += ["--name", stem, "-o", stem]

    tasks.log(f"正在预编码 RefMod 潜空间模块：{stem} (素材={len(items)}) ...")
    rc = tasks.run_cmd(cmd, env=env_fn(cfg))
    if rc != 0 or not out_file.is_file():
        raise RuntimeError(f"编译 RefMod 失败：{tasks.last_tela_error() or '请查看实时日志'}")
    return {"ok": True, "kind": "refmod", "refmod_name": stem, "filename": out_file.name}


def _delete_refmod_file(refmod_name: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """Safely deletes a compiled RefMod `.safetensors` file owned by `models_dir/refmods`."""
    models_dir_str = str(cfg.get("models_dir") or "").strip()
    if not models_dir_str:
        raise HTTPException(status_code=400, detail="尚未配置模型目录")
    raw = (refmod_name or "").strip().split(":", 1)[0].strip()
    if (
        not raw
        or raw.lower() in ("none", "off")
        or ".." in raw
        or "/" in raw
        or "\\" in raw
        or Path(raw).is_absolute()
    ):
        raise HTTPException(status_code=400, detail="无效的 RefMod 模块名称")
    stem = raw[:-12] if raw.lower().endswith(".safetensors") else raw
    if not stem:
        raise HTTPException(status_code=400, detail="无效的 RefMod 模块名称")

    refmod_root = (Path(models_dir_str) / "refmods").resolve()
    direct_target = (refmod_root / f"{stem}.safetensors").resolve()
    target: Path | None = None
    if direct_target.is_relative_to(refmod_root) and direct_target.is_file():
        target = direct_target
    elif refmod_root.is_dir():
        for cand in refmod_root.rglob("*.safetensors"):
            if cand.stem.lower() == stem.lower():
                cand_res = cand.resolve()
                if cand_res.is_relative_to(refmod_root) and cand_res.is_file():
                    target = cand_res
                    break

    if target is None:
        doc = app_attr("get_cached_doctor", get_cached_doctor)(models_dir_str, max_age=30.0)
        scan_rm = app_attr("scan_models_directory", scan_models_directory)(
            Path(models_dir_str),
            gpu_cc=doc.get("gpu_cc", 0),
            extra_roots=app_attr("_fallback_model_roots", _fallback_model_roots)(cfg, doc),
            tela_version=str(doc.get("tela_version") or ""),
        )
        fb_hit = next(
            (r for r in (scan_rm.get("available_refmods") or []) if str(r.get("name") or "").lower() == stem.lower()),
            None,
        )
        if fb_hit and fb_hit.get("from_fallback"):
            raise HTTPException(
                status_code=400,
                detail=f"该 RefMod 位于外部只读模型目录（ComfyUI / 附加模型目录）中，为保护您的外部模型库，请手工删除：{fb_hit.get('abs_path', '')}",
            )
        raise HTTPException(status_code=404, detail=f"找不到 RefMod 模块：{stem}")

    try:
        target.unlink()
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"删除 RefMod 失败：{exc}") from exc
    return {"ok": True, "name": target.stem, "deleted": target.name, "path": str(target)}


# ==============================================================================
# LAN MCP Bridge Builder & Lifecycle Sync
# ==============================================================================
def _build_mcp_bridge() -> McpBridge:
    out_dir = Path(app_attr("OUTPUT_DIR", OUTPUT_DIR))
    up_dir = Path(app_attr("UPLOAD_DIR", UPLOAD_DIR))
    studio_ver = str(app_attr("STUDIO_VERSION", STUDIO_VERSION))

    def _resolve_id(mid: str) -> str:
        return str(resolve_opaque_media_id(mid, up_dir, out_dir))

    def _get_caps() -> dict[str, Any]:
        cfg = app_attr("load_config", load_config)()
        models_dir = cfg.get("models_dir", "")
        doc = app_attr("get_cached_doctor", get_cached_doctor)(models_dir, max_age=10.0)
        scan = app_attr("scan_models_directory", scan_models_directory)(
            Path(models_dir) if models_dir else None,
            gpu_cc=doc.get("gpu_cc", 0),
            extra_roots=app_attr("_fallback_model_roots", _fallback_model_roots)(cfg, doc),
            tela_version=str(doc.get("tela_version") or ""),
        )
        queue_ctrl = app_attr("QUEUE_CTRL", None)
        q = queue_ctrl.snapshot(sanitize_paths=True)
        return {
            "studio_version": studio_ver,
            "gpu_name": doc.get("gpu_name", ""),
            "gpu_cc": doc.get("gpu_cc", 0),
            "vram_total_gb": doc.get("vram_total_gb", 0.0),
            "vram_free_gb": doc.get("vram_free_gb", 0.0),
            "tela_version": doc.get("tela_version", ""),
            "tela_caps": doc.get("tela_caps") or {},
            "ready_for_image": bool(scan.get("ready_for_image")),
            "ready_for_video": bool(scan.get("ready_for_video")),
            "ready_for_swap": bool(scan.get("ready_for_swap")),
            "ready_for_upscale": bool(scan.get("ready_for_upscale")),
            "ready_for_relayvsr": bool(scan.get("ready_for_relayvsr")),
            "ready_for_seedvr2_3b": bool(scan.get("ready_for_seedvr2_3b")),
            "ready_for_seedvr2_7b": bool(scan.get("ready_for_seedvr2_7b")),
            "has_h3_image_dit": bool(scan.get("has_h3_image_dit")),
            "has_viggle_remake_swap": bool(scan.get("has_viggle_remake_swap")),
            "has_viggle_remake_edit": bool(scan.get("has_viggle_remake_edit")),
            "checkpoints": [d.get("filename", "") for d in (scan.get("available_dit") or []) if d.get("filename")],
            "upscalers": [u.get("filename", "") for u in (scan.get("available_upscalers") or []) if u.get("filename")],
            "text_encoders": [t.get("filename", "") for t in (scan.get("available_text_encoders") or []) if t.get("filename")],
            "loras": [l.get("filename", "") for l in (scan.get("available_loras") or []) if l.get("filename")],
            "refmods": [r.get("name", "") for r in (scan.get("available_refmods") or []) if r.get("name")],
            "queue_active": q.get("active") is not None,
            "queue_pending_count": q.get("pending_count", 0),
            "queue_paused": bool(q.get("paused")),
        }

    def _submit_image(args: dict[str, Any]) -> dict[str, Any]:
        from studio.schemas import ImageGenReq

        cfg = app_attr("load_config", load_config)()
        if not cfg.get("models_dir"):
            raise RuntimeError("请先在宿主机 Tela Studio 配置模型目录")
        doc = app_attr("_get_doc_for_enqueue", _get_doc_for_enqueue)(cfg)
        refs = [_resolve_id(mid) for mid in (args.get("ref_media_ids") or [])[:9]]
        canvas_p = _resolve_id(str(args["canvas_media_id"])) if args.get("canvas_media_id") else ""
        mask_p = _resolve_id(str(args["mask_media_id"])) if args.get("mask_media_id") else ""
        req = ImageGenReq(
            image_submode="inpaint" if canvas_p or args.get("submode") == "inpaint" else "standard",
            prompt=str(args.get("prompt") or "").strip(),
            aspect=str(args.get("aspect") or "9:16"),
            megapixels=str(args.get("megapixels") or "4mp"),
            size=str(args.get("size") or ""),
            checkpoint=str(args.get("checkpoint") or "auto"),
            lora=str(args.get("lora") or "none"),
            lora_strength=float(args.get("lora_strength") if args.get("lora_strength") is not None else 1.0),
            steps=int(args.get("steps") or 0),
            cfg=float(args.get("cfg") if args.get("cfg") is not None else 1.0),
            seed=int(args.get("seed") if args.get("seed") is not None else -1),
            out_name=str(args.get("out_name") or ""),
            batch_count=int(args.get("count") or 1),
            batch_seed_mode=str(args.get("seed_mode") or "random"),
            ref_images=refs,
            canvas_path=canvas_p,
            mask_path=mask_p,
            mask_invert=bool(args.get("mask_invert", False)),
            mask_grow=int(args.get("mask_grow") or 0),
            mask_feather=int(args.get("mask_feather") or 0),
            denoise=float(args.get("denoise") if args.get("denoise") is not None else 0.75),
            diff_diffusion=str(args.get("diff_diffusion") or "auto"),
            facefix=bool(args.get("facefix", False)),
            color_match=str(args.get("color_match") or "off"),
            refmods=list(args.get("refmods") or []),
            gpu_limit=int(args["gpu_limit"]) if args.get("gpu_limit") is not None else None,
            extra_args="",
        )
        res = app_attr("_enqueue_render_batch", _enqueue_render_batch)("image", req, cfg, doc, source="mcp")
        return {
            "ok": True,
            "queued": res["queued"],
            "task_ids": [t["id"] for t in res["tasks"]],
        }

    def _submit_video(args: dict[str, Any]) -> dict[str, Any]:
        from studio.schemas import VideoGenReq

        cfg = app_attr("load_config", load_config)()
        if not cfg.get("models_dir"):
            raise RuntimeError("请先在宿主机 Tela Studio 配置模型目录")
        doc = app_attr("_get_doc_for_enqueue", _get_doc_for_enqueue)(cfg)
        submode_raw = str(args.get("submode") or "single").strip().lower()
        submode = "standard" if submode_raw == "single" else submode_raw
        if submode not in ("standard", "multiref", "fl2va", "inpaint", "shots"):
            submode = "standard"
        single_p = _resolve_id(args["single_media_id"]) if args.get("single_media_id") else ""
        first_p = _resolve_id(args["first_media_id"]) if args.get("first_media_id") else ""
        last_p = _resolve_id(args["last_media_id"]) if args.get("last_media_id") else ""
        canvas_p = _resolve_id(str(args["canvas_media_id"])) if args.get("canvas_media_id") else ""
        mask_p = _resolve_id(str(args["mask_media_id"])) if args.get("mask_media_id") else ""
        ref_items = [_resolve_id(mid) for mid in (args.get("ref_media_ids") or [])[:26]]
        req = VideoGenReq(
            prompt=str(args.get("prompt") or "").strip(),
            video_submode=submode,
            aspect=str(args.get("aspect") or "16:9"),
            mp=str(args.get("megapixels") or "0.98"),
            size=str(args.get("size") or ""),
            seconds=float(args.get("seconds") if args.get("seconds") is not None else 5.0),
            checkpoint=str(args.get("checkpoint") or "auto"),
            lora=str(args.get("lora") or "auto"),
            lora_strength=float(args.get("lora_strength") if args.get("lora_strength") is not None else 1.0),
            steps=int(args.get("steps") or 0),
            cfg=float(args.get("cfg") if args.get("cfg") is not None else 1.0),
            seed=int(args.get("seed") if args.get("seed") is not None else -1),
            out_name=str(args.get("out_name") or ""),
            batch_count=int(args.get("count") or 1),
            batch_seed_mode=str(args.get("seed_mode") or "random"),
            ref_image=single_p,
            first_frame=first_p,
            last_frame=last_p,
            ref_items=ref_items,
            canvas_path=canvas_p,
            mask_path=mask_p,
            mask_invert=bool(args.get("mask_invert", False)),
            mask_grow=int(args.get("mask_grow") or 0),
            mask_feather=int(args.get("mask_feather") or 0),
            denoise=float(args.get("denoise") if args.get("denoise") is not None else 0.85),
            diff_diffusion=str(args.get("diff_diffusion") or "auto"),
            facefix=bool(args.get("facefix", False)),
            color_match=str(args.get("color_match") or "off"),
            refmods=list(args.get("refmods") or []),
            window_blend=str(args.get("window_blend") or "auto"),
            gpu_limit=int(args["gpu_limit"]) if args.get("gpu_limit") is not None else None,
            extra_args="",
        )
        res = app_attr("_enqueue_render_batch", _enqueue_render_batch)("video", req, cfg, doc, source="mcp")
        return {
            "ok": True,
            "queued": res["queued"],
            "task_ids": [t["id"] for t in res["tasks"]],
        }

    def _submit_swap(args: dict[str, Any]) -> dict[str, Any]:
        from studio.schemas import SwapGenReq

        cfg = app_attr("load_config", load_config)()
        if not cfg.get("models_dir"):
            raise RuntimeError("请先在宿主机 Tela Studio 配置模型目录")
        doc = app_attr("_get_doc_for_enqueue", _get_doc_for_enqueue)(cfg)
        role_p = _resolve_id(str(args["role_media_id"])) if str(args.get("role_media_id") or "").strip() else ""
        vid_p = _resolve_id(str(args.get("video_media_id") or ""))
        extra_p = [_resolve_id(mid) for mid in (args.get("extra_media_ids") or [])[:6]]
        req = SwapGenReq(
            swap_engine=str(args.get("swap_engine") or "ref2va"),
            role_image=role_p,
            guide_video=vid_p,
            extra_ref_images=extra_p,
            refmods=list(args.get("refmods") or []),
            target_desc=str(args.get("target_desc") or ""),
            role_desc=str(args.get("role_desc") or ""),
            custom_prompt=str(args.get("custom_prompt") or ""),
            aspect=str(args.get("aspect") or "auto"),
            mp=str(args.get("megapixels") or "0.98"),
            size=str(args.get("size") or "auto"),
            duration_mode=str(args.get("duration_mode") or "preview_5s"),
            start_sec=float(args.get("start_sec") if args.get("start_sec") is not None else 0.0),
            seed=int(args.get("seed") if args.get("seed") is not None else -1),
            out_name=str(args.get("out_name") or ""),
            batch_count=int(args.get("count") or 1),
            batch_seed_mode=str(args.get("seed_mode") or "random"),
            pins=str(args.get("pins") or ""),
            keyframe_until=float(args.get("keyframe_until") if args.get("keyframe_until") is not None else 0.9),
            window_blend=str(args.get("window_blend") or "auto"),
            gpu_limit=int(args["gpu_limit"]) if args.get("gpu_limit") is not None else None,
            extra_args="",
        )
        res = app_attr("_enqueue_render_batch", _enqueue_render_batch)("swap", req, cfg, doc, source="mcp")
        return {
            "ok": True,
            "queued": res["queued"],
            "task_ids": [t["id"] for t in res["tasks"]],
        }

    def _extract_last(kind: str, rel: str) -> dict[str, Any]:
        ffmpeg_bin = app_attr("find_tool", find_tool)("ffmpeg")
        if not ffmpeg_bin:
            raise RuntimeError("宿主机未检测到 FFmpeg")
        res = extract_video_last_frame(out_dir, up_dir, kind, rel, ffmpeg_bin=ffmpeg_bin)
        return {
            "ok": True,
            "media_id": f"upload:{res['name']}",
            "name": res["name"],
            "width": res["width"],
            "height": res["height"],
        }

    def _get_status(task_id: str) -> dict[str, Any] | None:
        queue_ctrl = app_attr("QUEUE_CTRL", None)
        it = queue_ctrl.get_task(task_id, sanitize_paths=True)
        if not it:
            return None
        kind = str(it.get("kind") or "")
        out_rel = str(it.get("output_rel") or it.get("output_name") or "")
        if it.get("status") == "done" and kind in KIND_TO_FOLDER and out_rel:
            it["output_id"] = f"{kind}:{out_rel}"
            it["artifact_path"] = f"/artifacts/{kind}/{out_rel}"
        return it

    def _cancel(task_id: str) -> dict[str, Any]:
        queue_ctrl = app_attr("QUEUE_CTRL", None)
        tasks = app_attr("TASKS", None)
        snap = queue_ctrl.snapshot(sanitize_paths=True)
        active = snap.get("active")
        if active and active.get("id") == task_id:
            tasks.cancel()
            return {"ok": True, "task_id": task_id, "action": "canceling_active"}
        removed = queue_ctrl.remove_pending(task_id)
        if removed is not None:
            return {"ok": True, "task_id": task_id, "action": "removed_pending"}
        raise ValueError("队列中找不到指定任务")

    def _list_hist(kind: str, status: str, limit: int) -> list[dict[str, Any]]:
        task_history = app_attr("TASK_HISTORY", None)
        raw = task_history.list_items(kind=kind, status=status, limit=min(max(1, limit), 100))
        sanitized: list[dict[str, Any]] = []
        for it in raw:
            pub = BatchQueueController.public_task(it, include_params=False, sanitize_paths=True)
            k = str(pub.get("kind") or "")
            out_rel = str(pub.get("output_rel") or pub.get("output_name") or "")
            if pub.get("status") == "done" and k in KIND_TO_FOLDER and out_rel:
                pub["output_id"] = f"{k}:{out_rel}"
                pub["artifact_path"] = f"/artifacts/{k}/{out_rel}"
            sanitized.append(pub)
        return sanitized

    return McpBridge(
        studio_version=studio_ver,
        output_dir=out_dir,
        upload_dir=up_dir,
        get_capabilities=_get_caps,
        submit_image=_submit_image,
        submit_video=_submit_video,
        submit_swap=_submit_swap,
        extract_last_frame=_extract_last,
        list_queue=lambda: app_attr("QUEUE_CTRL", None).snapshot(sanitize_paths=True),
        get_task_status=_get_status,
        cancel_task=_cancel,
        list_history=_list_hist,
    )


def _build_mcp_status(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    c = cfg if cfg is not None else app_attr("load_config", load_config)()
    mcp_srv = app_attr("MCP_SERVER", None)
    st = mcp_srv.status()
    port = int(c.get("mcp_lan_port") or DEFAULT_MCP_PORT)
    token = str(c.get("mcp_lan_token") or "")
    enabled = bool(c.get("mcp_lan_enabled"))
    if not st["running"]:
        st["port"] = port
        local_url = f"http://127.0.0.1:{port}/mcp"
        lan_urls = [u.replace(f":{mcp_srv.status()['port']}/", f":{port}/") for u in st["lan_urls"]]
        st["local_url"] = local_url
        st["lan_urls"] = lan_urls
        primary_url = lan_urls[0] if lan_urls else local_url
        st["client_config_json"] = json.dumps(
            {
                "mcpServers": {
                    "tela-studio": {
                        "url": primary_url,
                        "headers": {"Authorization": f"Bearer {token or '<YOUR_MCP_TOKEN>'}"},
                    }
                }
            },
            ensure_ascii=False,
            indent=2,
        )
    return {
        **st,
        "enabled": enabled,
        "token": token,
        "has_token": bool(token),
    }


def _sync_mcp_server_from_config(cfg: dict[str, Any]) -> dict[str, Any]:
    mcp_srv = app_attr("MCP_SERVER", None)
    save_fn = app_attr("save_config", save_config)
    status_fn = app_attr("_build_mcp_status", _build_mcp_status)
    bridge_fn = app_attr("_build_mcp_bridge", _build_mcp_bridge)

    enabled = bool(cfg.get("mcp_lan_enabled"))
    port = int(cfg.get("mcp_lan_port") or DEFAULT_MCP_PORT)
    if not enabled:
        mcp_srv.stop()
        return status_fn(cfg)
    token = str(cfg.get("mcp_lan_token") or "").strip()
    if not token:
        token = generate_mcp_token()
        cfg["mcp_lan_token"] = token
        save_fn(cfg)
    res = mcp_srv.start(bridge_fn(), port, token)
    if not res.get("ok"):
        cfg["mcp_lan_enabled"] = False
        save_fn(cfg)
    return status_fn(cfg)


# ==============================================================================
# Route Business Services
# ==============================================================================
def scan_model_directory_service(req: ComfySetupReq) -> dict[str, Any]:
    if not req.path.strip().strip('"').strip():
        raise HTTPException(status_code=400, detail="请先选择或输入模型目录路径")
    models_dir = _resolve_comfy_models_dir(req.path)
    if not models_dir.is_dir():
        raise HTTPException(status_code=400, detail=f"找不到目录：{models_dir}")
    cfg = app_attr("load_config", load_config)()
    doc = app_attr("get_cached_doctor", get_cached_doctor)(cfg.get("models_dir", ""))
    scan = app_attr("scan_models_directory", scan_models_directory)(
        models_dir,
        gpu_cc=doc.get("gpu_cc", 0),
        tela_version=str(doc.get("tela_version") or ""),
    )
    return {
        "models_dir": str(models_dir),
        "installed_count": sum(bool(item["installed"]) for item in scan["catalog"]),
        "checkpoint_count": len(scan["available_dit"]),
    }


def _commit_config_and_env_models(
    orig_cfg: dict[str, Any],
    new_cfg: dict[str, Any],
    *,
    models_dir_to_persist: str = "",
    tela_bin_touched: bool = False,
    prev_tbd: str = "",
    need_inv_caches: bool = False,
    apply_tbd_fn: Any = None,
    inv_caches_fn: Any = None,
) -> None:
    """Commits config JSON first, then runtime/env/registry updates with full independent rollback."""
    save_cfg_fn = app_attr("save_config", save_config)
    os_mod = app_attr("os", os)
    had_prev_env_models = "TELA_MODELS" in os_mod.environ
    prev_env_models = os_mod.environ.get("TELA_MODELS")
    reg_env_captured = False
    reg_had_prev_models = False
    reg_prev_models: str | None = None
    cfg_written = False
    env_models_applied = False
    env_write_status = {"process_written": False, "registry_written": False}
    persist_env_fn = app_attr("set_persistent_env_models", set_persistent_env_models)
    is_real_persist_env = persist_env_fn is set_persistent_env_models
    try:
        save_cfg_fn(new_cfg)
        cfg_written = True
        if tela_bin_touched and apply_tbd_fn is not None:
            apply_tbd_fn(new_cfg["tela_bin_dir"])
            caps_cache = app_attr("_CLI_CAPS_CACHE", None)
            if isinstance(caps_cache, dict):
                caps_cache.clear()
                caps_cache["sig"] = None
                caps_cache["caps"] = None
            doc_cache = app_attr("_DOCTOR_CACHE", None)
            if isinstance(doc_cache, dict):
                doc_cache.clear()
        if need_inv_caches and inv_caches_fn is not None:
            inv_caches_fn()
        if models_dir_to_persist:
            if is_real_persist_env and os_mod.name == "nt":
                try:
                    import winreg  # type: ignore

                    try:
                        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
                            try:
                                rv, _ = winreg.QueryValueEx(key, "TELA_MODELS")
                                reg_had_prev_models = True
                                reg_prev_models = str(rv)
                            except FileNotFoundError:
                                reg_had_prev_models = False
                                reg_prev_models = None
                        reg_env_captured = True
                    except FileNotFoundError:
                        reg_had_prev_models = False
                        reg_prev_models = None
                        reg_env_captured = True
                except OSError:
                    reg_env_captured = False
            env_models_applied = True
            if is_real_persist_env:
                persist_env_fn(models_dir_to_persist, _status=env_write_status)
            else:
                persist_env_fn(models_dir_to_persist)
    except Exception as exc:
        rollback_failures: list[str] = []
        if cfg_written:
            try:
                save_cfg_fn(orig_cfg)
            except Exception as rb_exc:
                rollback_failures.append(f"配置文件（{rb_exc}）")
        if tela_bin_touched and apply_tbd_fn is not None:
            try:
                apply_tbd_fn(prev_tbd)
            except Exception as rb_exc:
                rollback_failures.append(f"引擎目录（{rb_exc}）")
        if env_models_applied:
            from studio.core.hardware_doctor import restore_persistent_env_models as _restore_env

            if env_write_status["process_written"] or not is_real_persist_env:
                try:
                    _restore_env(
                        prev_env_models,
                        had_prev_env_models,
                        touch_process=True,
                        touch_registry=False,
                    )
                except Exception as rb_exc:
                    rollback_failures.append(f"进程环境变量 TELA_MODELS（{rb_exc}）")
            if is_real_persist_env and env_write_status["registry_written"]:
                if reg_env_captured:
                    try:
                        _restore_env(
                            prev_env_models,
                            had_prev_env_models,
                            touch_process=False,
                            touch_registry=True,
                            reg_prev_val=reg_prev_models,
                            reg_existed=reg_had_prev_models,
                        )
                    except Exception as rb_exc:
                        rollback_failures.append(f"Windows 注册表 TELA_MODELS（{rb_exc}）")
                else:
                    rollback_failures.append("Windows 注册表 TELA_MODELS（写入前未能读取原值）")
        if isinstance(exc, OSError):
            if env_models_applied:
                if rollback_failures:
                    detail = f"写入 Windows 持久化环境变量 TELA_MODELS 失败，回滚未完全恢复（未恢复项：{'、'.join(rollback_failures)}）：{exc}"
                else:
                    detail = f"写入 Windows 持久化环境变量 TELA_MODELS 失败，已回滚设置：{exc}"
            else:
                if rollback_failures:
                    detail = f"保存配置文件失败，回滚未完全恢复（未恢复项：{'、'.join(rollback_failures)}）：{exc}"
                else:
                    detail = f"保存配置文件失败，已保持原设置：{exc}"
            raise HTTPException(
                status_code=500,
                detail=detail,
            ) from exc
        raise


def setup_comfyui_service(req: ComfySetupReq) -> dict[str, Any]:
    if not req.path.strip():
        raise HTTPException(status_code=400, detail="请先选择或输入 ComfyUI 目录路径")
    models_dir = _resolve_comfy_models_dir(req.path)
    if not models_dir.is_dir():
        raise HTTPException(status_code=400, detail=f"找不到目录：{models_dir}")

    for sub in ("diffusion_models", "text_encoders", "vae", "loras"):
        (models_dir / sub).mkdir(parents=True, exist_ok=True)

    orig_cfg = dict(app_attr("load_config", load_config)())
    cfg = dict(orig_cfg)
    cfg["onboarding_done"] = True
    cfg["user_mode"] = "comfyui"
    cfg["models_dir"] = str(models_dir)
    _commit_config_and_env_models(orig_cfg, cfg, models_dir_to_persist=str(models_dir))
    app_attr("inject_nvidia_cuda_paths", inject_nvidia_cuda_paths)()
    doc = app_attr("run_tela_doctor", run_tela_doctor)(str(models_dir))

    return {
        "ok": True,
        "models_dir": str(models_dir),
        "linked_count": 0,
        "linked_files": [],
        "scan": app_attr("scan_models_directory", scan_models_directory)(
            models_dir,
            gpu_cc=doc.get("gpu_cc", 0),
            tela_version=str(doc.get("tela_version") or ""),
        ),
    }


def setup_newbie_service(req: NewbieSetupReq) -> dict[str, Any]:
    raw = req.path.strip().strip('"')
    if not raw:
        raise HTTPException(status_code=400, detail="请选择模型存放文件夹路径")
    models_dir = Path(raw)
    try:
        for sub in ("diffusion_models", "text_encoders", "vae", "loras"):
            (models_dir / sub).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"无法创建目录 {models_dir}：{exc}") from exc

    orig_cfg = dict(app_attr("load_config", load_config)())
    cfg = dict(orig_cfg)
    cfg["onboarding_done"] = True
    cfg["user_mode"] = "newbie"
    cfg["models_dir"] = str(models_dir)
    _commit_config_and_env_models(orig_cfg, cfg, models_dir_to_persist=str(models_dir))
    doc = app_attr("run_tela_doctor", run_tela_doctor)(str(models_dir))
    return {
        "ok": True,
        "models_dir": str(models_dir),
        "scan": app_attr("scan_models_directory", scan_models_directory)(
            models_dir,
            gpu_cc=doc.get("gpu_cc", 0),
            tela_version=str(doc.get("tela_version") or ""),
        ),
    }


def save_settings_service(req: SettingsReq) -> dict[str, Any]:
    orig_cfg = dict(app_attr("load_config", load_config)())
    cfg = dict(orig_cfg)
    prev_tbd = str(orig_cfg.get("tela_bin_dir") or "")
    models_dir_to_persist = ""
    tela_bin_touched = False
    tela_serve_touched = False
    need_inv_caches = False
    inv_caches = app_attr("_invalidate_gpu_caches", _invalidate_gpu_caches)
    get_doc_fn = app_attr("get_cached_doctor", get_cached_doctor)
    presets_fn = app_attr("compute_vram_budget_presets", compute_vram_budget_presets)
    host_mem_fn = app_attr("get_host_memory_info", get_host_memory_info)
    from studio.core.context import apply_tela_bin_dir as _apply_tbd, resolve_tela_executable as _res_texe

    if req.models_dir is not None and req.models_dir.strip():
        mdir = _resolve_comfy_models_dir(req.models_dir)
        prev_mdir = str(cfg.get("models_dir") or "").strip()
        if str(mdir) != prev_mdir or not mdir.is_dir():
            try:
                for sub in ("diffusion_models", "text_encoders", "vae", "loras", "refmods"):
                    (mdir / sub).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HTTPException(status_code=400, detail=f"无法创建或访问模型目录 {mdir}：{exc}") from exc
        models_dir_to_persist = str(mdir)
        cfg["models_dir"] = str(mdir)
    if req.tela_bin_dir is not None:
        raw_tbd = req.tela_bin_dir.strip().strip('"')
        if raw_tbd:
            tp = Path(raw_tbd)
            if tp.is_file() and tp.name.lower() in ("tela.exe", "tela"):
                tp = tp.parent
            if not tp.is_dir() or not _res_texe(bin_dir=tp).is_file():
                raise HTTPException(status_code=400, detail=f"该目录中未找到 tela 内核可执行文件：{tp}")
            cfg["tela_bin_dir"] = str(tp)
        else:
            cfg["tela_bin_dir"] = ""
        tela_bin_touched = True
        need_inv_caches = True
    if req.tela_serve_enabled is not None:
        cfg["tela_serve_enabled"] = bool(req.tela_serve_enabled)
        tela_serve_touched = True
    if req.tela_serve_port is not None:
        sp_val = int(req.tela_serve_port)
        if not (1024 <= sp_val <= 65535):
            raise HTTPException(status_code=400, detail="常驻服务端口必须在 1024-65535 之间")
        if int(cfg.get("tela_serve_port") or 8765) != sp_val:
            cfg["tela_serve_port"] = sp_val
            tela_serve_touched = True
    if req.tela_serve_idle_unload is not None:
        idle_val = max(0, min(86400, int(req.tela_serve_idle_unload)))
        if int(cfg.get("tela_serve_idle_unload") or 300) != idle_val:
            cfg["tela_serve_idle_unload"] = idle_val
            tela_serve_touched = True
    if req.gpu_device is not None:
        cfg["gpu_device"] = max(0, int(req.gpu_device))
        need_inv_caches = True
    if req.vram_policy is not None:
        raw_pol = str(req.vram_policy).strip().lower()
        if raw_pol not in ("auto", "quality", "speed", "low_vram"):
            raise HTTPException(status_code=400, detail="无效的显存策略 (vram_policy)")
        cfg["vram_policy"] = raw_pol
    if req.vram_budget_mode is not None:
        raw_bm = str(req.vram_budget_mode).strip().lower()
        if raw_bm not in ("recommended", "low", "high", "custom", "unlimited"):
            raise HTTPException(status_code=400, detail="无效的显存预算档位 (vram_budget_mode)")
        cfg["vram_budget_mode"] = raw_bm
    if req.vram_budget_custom_gb is not None:
        try:
            cus_v = float(req.vram_budget_custom_gb)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="自定义显存上限必须是有效数字") from exc
        if not math.isfinite(cus_v) or cus_v < 0:
            raise HTTPException(status_code=400, detail="自定义显存上限不能为负数或无穷大")
        if cus_v > 0:
            cfg["vram_budget_custom_gb"] = round(cus_v, 1)
    if cfg.get("vram_budget_mode") == "custom":
        cus_saved = float(cfg.get("vram_budget_custom_gb") or 0.0)
        doc_lim = get_doc_fn(cfg.get("models_dir", ""), max_age=30.0, device=cfg.get("gpu_device"))
        vram_tot_lim = float(doc_lim.get("vram_total_gb") or 0.0)
        presets = presets_fn(
            vram_tot_lim,
            float(doc_lim.get("vram_free_gb") or 0.0),
            tela_version=str(doc_lim.get("tela_version") or ""),
        )
        min_g = float(presets["min_custom_gb"])
        max_g = float(presets["max_custom_gb"]) if vram_tot_lim > 0 else 96.0
        if cus_saved < min_g or (max_g > 0 and cus_saved > max_g):
            if req.vram_budget_custom_gb is not None or req.vram_budget_mode is not None:
                raise HTTPException(
                    status_code=400,
                    detail=f"自定义显存上限必须在 {min_g:g} ~ {max_g:g} GB 之间（当前为 {cus_saved:g} GB）。",
                )
            cfg["vram_budget_custom_gb"] = round(max(min_g, min(max_g, cus_saved)), 1)
    if req.ram_budget_mode is not None:
        raw_rm = str(req.ram_budget_mode).strip().lower()
        if raw_rm not in ("auto", "custom"):
            raise HTTPException(status_code=400, detail="无效的系统内存预算模式 (ram_budget_mode)")
        cfg["ram_budget_mode"] = raw_rm
    if req.ram_budget_custom_gb is not None:
        try:
            cus_r = float(req.ram_budget_custom_gb)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="自定义系统内存上限必须是有效数字") from exc
        if not math.isfinite(cus_r) or cus_r < 0:
            raise HTTPException(status_code=400, detail="自定义系统内存上限不能为负数或无穷大")
        if cus_r > 0:
            cfg["ram_budget_custom_gb"] = round(cus_r, 1)
    if cfg.get("ram_budget_mode") == "custom":
        ram_saved = float(cfg.get("ram_budget_custom_gb") or 0.0)
        host_mem = host_mem_fn()
        ram_tot = float(host_mem.get("ram_total_gb") or 0.0)
        max_r = max(128.0, round(ram_tot * 2.0, 1)) if ram_tot > 0 else 1024.0
        if ram_saved < 4.0 or ram_saved > max_r:
            if req.ram_budget_custom_gb is not None or req.ram_budget_mode is not None:
                raise HTTPException(
                    status_code=400,
                    detail=f"自定义系统内存上限必须在 4 ~ {max_r:g} GB 之间（当前为 {ram_saved:g} GB）。",
                )
            cfg["ram_budget_custom_gb"] = round(max(4.0, min(max_r, ram_saved)), 1)
    if req.spill_dir is not None:
        sdir = req.spill_dir.strip().strip('"')
        if sdir:
            sp = Path(sdir)
            try:
                sp.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HTTPException(status_code=400, detail=f"无法创建内存溢出目录 {sp}：{exc}") from exc
        cfg["spill_dir"] = sdir
    if req.text_quant is not None:
        cfg["text_quant"] = _normalize_text_quant(req.text_quant)
        cfg["text_int4"] = cfg["text_quant"] == "int4"
    elif req.text_int4 is not None:
        cfg["text_int4"] = bool(req.text_int4)
        cfg["text_quant"] = "int4" if cfg["text_int4"] else "auto"
    if req.preview_mode is not None:
        raw_pm = str(req.preview_mode or "").strip().lower()
        if raw_pm not in ("auto", "taeh3_12", "taeh3_24", "linear", "off"):
            raise HTTPException(status_code=400, detail="无效的预览解码模式 (preview_mode)")
        cfg["preview_mode"] = _normalize_preview_mode(raw_pm)
    if req.gpu_limit is not None:
        cfg["gpu_limit"] = _normalize_gpu_limit(req.gpu_limit)
    if req.video_codec is not None:
        raw_vc = str(req.video_codec or "").strip().lower()
        if raw_vc not in ("libx264", "auto", "h264_nvenc"):
            raise HTTPException(status_code=400, detail="无效的视频编码器 (video_codec)")
        cfg["video_codec"] = _normalize_video_codec(raw_vc)
    if req.video_preset is not None:
        raw_vp = str(req.video_preset or "").strip().lower()
        if raw_vp and _normalize_video_preset(raw_vp) != raw_vp:
            raise HTTPException(status_code=400, detail="无效的视频编码预设 (video_preset)")
        cfg["video_preset"] = _normalize_video_preset(raw_vp)
    if req.comfyui_fallback is not None:
        cfg["comfyui_fallback"] = bool(req.comfyui_fallback)
        need_inv_caches = True
    if req.extra_models_dirs is not None:
        norm_extra_dirs: list[str] = []
        prim_key = _norm_model_dir_key(str(cfg.get("models_dir") or ""))
        seen_ed: set[str] = set()
        for raw_ed in req.extra_models_dirs:
            s_ed = str(raw_ed or "").strip().strip('"').strip()
            if not s_ed:
                continue
            ed_p = _resolve_comfy_models_dir(s_ed)
            if not ed_p.is_dir():
                raise HTTPException(status_code=400, detail=f"找不到附加模型目录：{ed_p}")
            ed_str = str(ed_p)
            ed_k = _norm_model_dir_key(ed_str)
            if ed_k == prim_key or ed_k in seen_ed:
                continue
            seen_ed.add(ed_k)
            norm_extra_dirs.append(ed_str)
        if norm_extra_dirs != (cfg.get("extra_models_dirs") or []):
            need_inv_caches = True
        cfg["extra_models_dirs"] = norm_extra_dirs
    if req.user_ui_mode in ("beginner", "pro"):
        cfg["user_ui_mode"] = req.user_ui_mode
    if req.llm_provider is not None:
        cfg["llm_provider"] = "local_agent" if str(req.llm_provider).strip().lower() == "local_agent" else "api"
    if req.llm_local_agent is not None:
        cfg["llm_local_agent"] = str(req.llm_local_agent).strip().lower() or "auto"
    if req.llm_local_agent_model is not None:
        cfg["llm_local_agent_model"] = str(req.llm_local_agent_model).strip()
    if req.llm_api_base is not None:
        cfg["llm_api_base"] = req.llm_api_base.strip()
    if req.clear_llm_key:
        cfg["llm_api_key"] = ""
    elif req.llm_api_key is not None and req.llm_api_key.strip():
        cfg["llm_api_key"] = req.llm_api_key.strip()
    if req.llm_model is not None:
        cfg["llm_model"] = req.llm_model.strip()
    if req.llm_auto_analyze is not None:
        cfg["llm_auto_analyze"] = bool(req.llm_auto_analyze)
    if req.llm_auto_unload is not None:
        cfg["llm_auto_unload"] = bool(req.llm_auto_unload)
    if req.llm_system_prompt_video is not None:
        cfg["llm_system_prompt_video"] = str(req.llm_system_prompt_video or "").strip()[:8000]
    if req.llm_system_prompt_image is not None:
        cfg["llm_system_prompt_image"] = str(req.llm_system_prompt_image or "").strip()[:8000]
    if req.auto_check_update is not None:
        cfg["auto_check_update"] = bool(req.auto_check_update)
    if req.update_mirror is not None:
        try:
            cfg["update_mirror"] = normalize_update_mirror(req.update_mirror)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if req.model_download_source is not None:
        raw_dl_source = str(req.model_download_source or "").strip().lower()
        if raw_dl_source not in MODEL_DOWNLOAD_SOURCES:
            raise HTTPException(status_code=400, detail="不支持的模型下载源路由")
        cfg["model_download_source"] = raw_dl_source
    if req.model_download_proxy is not None:
        try:
            cfg["model_download_proxy"] = _validate_model_download_proxy(req.model_download_proxy)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if req.skipped_update_version is not None:
        cfg["skipped_update_version"] = req.skipped_update_version.strip().lstrip("vV")[:32]
    if req.expert_override_default is not None:
        cfg["expert_override_default"] = bool(req.expert_override_default)
    if req.queue_notify_desktop is not None:
        cfg["queue_notify_desktop"] = bool(req.queue_notify_desktop)
    if req.queue_notify_sound is not None:
        cfg["queue_notify_sound"] = bool(req.queue_notify_sound)
    if req.preflight_warn_popup is not None:
        cfg["preflight_warn_popup"] = bool(req.preflight_warn_popup)
    mcp_touched = False
    if req.mcp_lan_port is not None:
        port_val = int(req.mcp_lan_port)
        if not (1024 <= port_val <= 65535):
            raise HTTPException(status_code=400, detail="端口号必须在 1024-65535 之间")
        if int(cfg.get("mcp_lan_port") or DEFAULT_MCP_PORT) != port_val:
            cfg["mcp_lan_port"] = port_val
            mcp_touched = True
    if req.mcp_lan_enabled is not None:
        want_mcp = bool(req.mcp_lan_enabled)
        if bool(cfg.get("mcp_lan_enabled")) != want_mcp:
            cfg["mcp_lan_enabled"] = want_mcp
            mcp_touched = True
    if cfg.get("mcp_lan_enabled") and not str(cfg.get("mcp_lan_token") or "").strip():
        cfg["mcp_lan_token"] = generate_mcp_token()
    _commit_config_and_env_models(
        orig_cfg,
        cfg,
        models_dir_to_persist=models_dir_to_persist,
        tela_bin_touched=tela_bin_touched,
        prev_tbd=prev_tbd,
        need_inv_caches=need_inv_caches,
        apply_tbd_fn=app_attr("apply_tela_bin_dir", _apply_tbd),
        inv_caches_fn=inv_caches,
    )
    mcp_res = (
        app_attr("_sync_mcp_server_from_config", _sync_mcp_server_from_config)(cfg)
        if mcp_touched
        else app_attr("_build_mcp_status", _build_mcp_status)(cfg)
    )
    if tela_serve_touched:
        from studio.services.tela_server import TELA_SERVE
        if cfg.get("tela_serve_enabled"):
            _cfg_snap = dict(cfg)
            def _bg_start_serve() -> None:
                try:
                    TELA_SERVE.ensure_started(_cfg_snap)
                except Exception:
                    pass
            app_attr("threading", threading).Thread(target=_bg_start_serve, daemon=True).start()
        else:
            TELA_SERVE.stop()
    safe_cfg = dict(cfg)
    safe_cfg["has_llm_key"] = bool((cfg.get("llm_api_key") or "").strip())
    safe_cfg["llm_api_key"] = ""
    safe_cfg["mcp_lan_token"] = ""
    return {"ok": True, "config": safe_cfg, "mcp": mcp_res}


def get_update_status_service() -> dict[str, Any]:
    root_dir = Path(app_attr("ROOT_DIR", ROOT_DIR))
    studio_ver = str(app_attr("STUDIO_VERSION", STUDIO_VERSION))
    cfg = app_attr("load_config", load_config)()
    meta = app_attr("_build_update_local_meta", _build_update_local_meta)(cfg)
    cached = load_cached_check(root_dir, max_age_sec=0)
    if cached and cached.get("current_version") == studio_ver:
        meta["last_check"] = app_attr("_enrich_update_check_response", _enrich_update_check_response)(cached, cfg)
    else:
        meta["last_check"] = None
    return meta


def check_update_service(force: bool = False) -> dict[str, Any]:
    root_dir = Path(app_attr("ROOT_DIR", ROOT_DIR))
    studio_ver = str(app_attr("STUDIO_VERSION", STUDIO_VERSION))
    rec_tela = str(app_attr("RECOMMENDED_TELA_VERSION", RECOMMENDED_TELA_VERSION))
    best_tela = str(app_attr("BEST_TELA_VERSION", BEST_TELA_VERSION))
    enrich_fn = app_attr("_enrich_update_check_response", _enrich_update_check_response)

    cfg = app_attr("load_config", load_config)()
    mirror = str(cfg.get("update_mirror") or "")
    if not force:
        cached = load_cached_check(root_dir)
        if cached and cached.get("ok") and cached.get("current_version") == studio_ver:
            return enrich_fn(cached, cfg)
    res = check_remote_release(
        current_version=studio_ver,
        default_min_tela=rec_tela,
        default_best_tela=best_tela,
        mirror=mirror,
        timeout=8.0,
    )
    if res.get("ok"):
        save_cached_check(root_dir, res)
    return enrich_fn(res, cfg)


def prepare_studio_update_service(req: UpdatePrepareReq | None = None) -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    queue_ctrl = app_attr("QUEUE_CTRL", None)
    root_dir = Path(app_attr("ROOT_DIR", ROOT_DIR))
    git_fn = app_attr("is_git_repo", is_git_repo)
    if (tasks is not None and tasks.running) or (queue_ctrl is not None and queue_ctrl.is_any_busy()):
        raise HTTPException(status_code=409, detail="当前有任务正在运行，请等待完成后再更新。")
    if git_fn(root_dir):
        raise HTTPException(
            status_code=400,
            detail="检测到当前目录为 Git 仓库，请使用 git pull 更新，避免覆盖本地代码库。",
        )
    mirror_override = req.mirror if req is not None else None
    if mirror_override is not None:
        try:
            normalize_update_mirror(mirror_override)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    tasks.start_task(
        "update",
        "下载并校验 Tela Studio 新版本",
        app_attr("_worker_prepare_studio_update", _worker_prepare_studio_update),
        mirror_override,
    )
    return {"ok": True}


def rollback_studio_update_service(req: UpdateRollbackReq) -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    queue_ctrl = app_attr("QUEUE_CTRL", None)
    root_dir = Path(app_attr("ROOT_DIR", ROOT_DIR))
    studio_ver = str(app_attr("STUDIO_VERSION", STUDIO_VERSION))
    git_fn = app_attr("is_git_repo", is_git_repo)
    os_mod = app_attr("os", os)

    if (tasks is not None and tasks.running) or (queue_ctrl is not None and queue_ctrl.is_any_busy()):
        raise HTTPException(status_code=409, detail="当前有任务正在运行，请等待完成后再回滚。")
    if git_fn(root_dir):
        raise HTTPException(
            status_code=400,
            detail="检测到当前目录为 Git 仓库，请直接使用 git 命令切换版本。",
        )
    raw_name = Path((req.backup_name or "").strip()).name
    if not raw_name or not BACKUP_NAME_RE.match(raw_name):
        raise HTTPException(status_code=400, detail="备份文件名无效。")
    paths = get_update_paths(root_dir)
    backup_path = (paths["backups_dir"] / raw_name).resolve()
    if not backup_path.is_file() or not backup_path.is_relative_to(paths["backups_dir"].resolve()):
        raise HTTPException(status_code=404, detail="找不到指定的历史版本备份。")

    m = BACKUP_NAME_RE.match(raw_name)
    target_ver = m.group(1) if m else "0.0.0"
    try:
        safety_backup = create_backup(root_dir, studio_ver, protect={backup_path.name})
        pending = stage_archive_for_apply(
            root_dir,
            backup_path,
            action="rollback",
            from_version=studio_ver,
            to_version=target_ver,
            backup_zip=safety_backup,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"准备回滚包失败：{exc}") from exc

    return {
        "ok": True,
        "ready_to_restart": True,
        "from_version": studio_ver,
        "to_version": target_ver,
        "file_count": pending["file_count"],
        "supervised": os_mod.environ.get("TELA_SUPERVISED") == "1",
    }


def restart_studio_update_service() -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    queue_ctrl = app_attr("QUEUE_CTRL", None)
    root_dir = Path(app_attr("ROOT_DIR", ROOT_DIR))
    os_mod = app_attr("os", os)

    if (
        (tasks is not None and tasks.running)
        or (queue_ctrl is not None and queue_ctrl.is_any_busy())
        or (queue_ctrl is not None and queue_ctrl.snapshot().get("pending_count", 0) > 0)
    ):
        raise HTTPException(status_code=409, detail="当前有任务正在运行，请等待完成后再重启应用更新。")
    paths = get_update_paths(root_dir)
    if not paths["pending_file"].is_file():
        raise HTTPException(status_code=400, detail="没有已校验就绪的待应用更新。")

    sched_exit = app_attr("_schedule_server_exit", _schedule_server_exit)
    supervised = os_mod.environ.get("TELA_SUPERVISED") == "1"
    if supervised:
        sched_exit(UPDATE_RESTART_EXIT_CODE, delay_sec=0.35)
        return {
            "ok": True,
            "restarting": True,
            "supervised": True,
            "message": "正在应用更新并重启 Tela Studio，页面将自动刷新...",
        }

    res = apply_pending_update(root_dir, skip_pip=False)
    if not res.get("ok"):
        raise HTTPException(status_code=500, detail=res.get("error") or "应用更新失败。")
    sched_exit(0, delay_sec=0.45)
    return {
        "ok": True,
        "restarting": False,
        "supervised": False,
        "applied": True,
        "to_version": res.get("to_version") or "",
        "message": "更新已安装完成，请重新启动 Tela Studio 后刷新页面。",
    }


def start_download_models_service(req: DownloadReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="请先完成模型存放目录设置")
    cfg_dirty = False
    if req.download_source is not None:
        raw_src = str(req.download_source or "").strip().lower()
        if raw_src not in MODEL_DOWNLOAD_SOURCES:
            raise HTTPException(status_code=400, detail="不支持的模型下载源路由")
        dl_source = raw_src
        if cfg.get("model_download_source") != dl_source:
            cfg["model_download_source"] = dl_source
            cfg_dirty = True
    else:
        dl_source = _normalize_model_download_source(cfg.get("model_download_source"))
    if req.download_proxy is not None:
        try:
            dl_proxy = _validate_model_download_proxy(req.download_proxy)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if cfg.get("model_download_proxy", "") != dl_proxy:
            cfg["model_download_proxy"] = dl_proxy
            cfg_dirty = True
    else:
        dl_proxy = _normalize_model_download_proxy(cfg.get("model_download_proxy"))
    if cfg_dirty:
        app_attr("save_config", save_config)(cfg)
    mdir = Path(cfg["models_dir"])
    doc = app_attr("run_tela_doctor", run_tela_doctor)(str(mdir))
    tasks = app_attr("TASKS", None)
    task_args: tuple[Any, ...] = (
        (req.model_ids, mdir, doc.get("gpu_cc", 0), dl_source, dl_proxy)
        if dl_proxy
        else (req.model_ids, mdir, doc.get("gpu_cc", 0), dl_source)
    )
    tasks.start_task(
        "download",
        f"环境自检 + 模型下载 · {MODEL_DOWNLOAD_SOURCE_LABELS[dl_source]} ({len(req.model_ids)} 项模型)",
        app_attr("_worker_download_models", _worker_download_models),
        *task_args,
    )
    return {"ok": True, "download_source": dl_source, "download_proxy": dl_proxy}


def start_download_bundle_service(req: DownloadBundleReq) -> dict[str, Any]:
    orig_cfg = dict(app_attr("load_config", load_config)())
    cfg = dict(orig_cfg)
    raw = req.path.strip().strip('"') or cfg.get("models_dir", "")
    if not raw:
        raise HTTPException(status_code=400, detail="请先选择模型存放目录")
    if req.download_source is not None:
        raw_src = str(req.download_source or "").strip().lower()
        if raw_src not in MODEL_DOWNLOAD_SOURCES:
            raise HTTPException(status_code=400, detail="不支持的模型下载源路由")
        dl_source = raw_src
    else:
        dl_source = _normalize_model_download_source(cfg.get("model_download_source"))
    if req.download_proxy is not None:
        try:
            dl_proxy = _validate_model_download_proxy(req.download_proxy)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        dl_proxy = _normalize_model_download_proxy(cfg.get("model_download_proxy"))
    models_dir = Path(raw)
    try:
        for sub in ("diffusion_models", "text_encoders", "vae", "loras"):
            (models_dir / sub).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"无法创建目录 {models_dir}：{exc}") from exc

    cfg["onboarding_done"] = True
    cfg["models_dir"] = str(models_dir)
    cfg["model_download_source"] = dl_source
    cfg["model_download_proxy"] = dl_proxy
    _commit_config_and_env_models(orig_cfg, cfg, models_dir_to_persist=str(models_dir))

    doc = app_attr("run_tela_doctor", run_tela_doctor)(str(models_dir))
    gpu_cc = doc.get("gpu_cc", 0)
    prec = req.precision
    if prec == "auto":
        prec = doc.get("recommended_precision", "int4")

    target_ids = build_bundle_model_ids(prec, req.playstyles, gpu_cc=gpu_cc)
    scan = app_attr("scan_models_directory", scan_models_directory)(
        models_dir,
        gpu_cc=gpu_cc,
        extra_roots=app_attr("_fallback_model_roots", _fallback_model_roots)(cfg, doc),
        tela_version=str(doc.get("tela_version") or ""),
    )
    installed_map = {c["id"]: c["installed"] for c in scan["catalog"]}
    missing_ids = [mid for mid in target_ids if not installed_map.get(mid, False)]

    tasks = app_attr("TASKS", None)
    task_args: tuple[Any, ...] = (
        (missing_ids, models_dir, gpu_cc, dl_source, dl_proxy)
        if dl_proxy
        else (missing_ids, models_dir, gpu_cc, dl_source)
    )
    tasks.start_task(
        "download",
        f"一键配齐 ({prec.upper()} · {MODEL_DOWNLOAD_SOURCE_LABELS[dl_source]} · {len(missing_ids)} 项待下载)",
        app_attr("_worker_download_models", _worker_download_models),
        *task_args,
    )
    return {
        "ok": True,
        "models_dir": str(models_dir),
        "precision": prec,
        "queued_models": len(missing_ids),
        "model_ids": missing_ids,
        "download_source": dl_source,
        "download_proxy": dl_proxy,
    }


def start_quantize_service(req: QuantizeReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="尚未配置模型目录")
    qfmt = "nvfp4" if (req.format or "").lower().strip() == "nvfp4" else "int4"
    cat = "text_encoders" if (req.category or "").strip().lower() == "text_encoders" else "diffusion_models"
    doc = app_attr("run_tela_doctor", run_tela_doctor)(cfg["models_dir"])
    if qfmt == "nvfp4" and doc["gpu_cc"] > 0 and doc["gpu_cc"] < 120:
        raise HTTPException(status_code=400, detail=f"NVFP4 仅支持 RTX 50 系 (sm_120+)，当前显卡为 sm_{doc['gpu_cc']}，请选择 INT4。")
    if req.av_lambda is not None and not math.isfinite(float(req.av_lambda)):
        raise HTTPException(status_code=400, detail="av_lambda 必须是有效数字")
    dst_name = req.dst_filename.strip() or _auto_quant_dst_name(req.src_checkpoint, qfmt)
    tasks = app_attr("TASKS", None)
    tasks.start_task(
        "quantize",
        f"本机压制 {qfmt.upper()} 权重 ({dst_name})",
        app_attr("_worker_quantize", _worker_quantize),
        Path(cfg["models_dir"]),
        req.src_checkpoint,
        qfmt,
        dst_name,
        int(doc.get("gpu_device") or 0),
        int(doc.get("gpu_count") or 1),
        cat,
        app_attr("_fallback_model_roots", _fallback_model_roots)(cfg, doc),
        cfg,
        req.av_lambda,
        str(req.keep_int8_blocks or "").strip(),
    )
    return {"ok": True, "dst_filename": dst_name, "category": cat}


def start_build_refmod_service(req: RefModBuildReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="尚未配置模型目录")
    doc = app_attr("run_tela_doctor", run_tela_doctor)(cfg["models_dir"])
    if not tela_version_at_least(str(doc.get("tela_version") or ""), (0, 5, 0)):
        raise HTTPException(status_code=400, detail="构建 RefMod 潜空间模块需 tela v0.5.0+。")
    if not [x for x in (req.ref_items or []) if x.strip()]:
        raise HTTPException(status_code=400, detail="请至少选择 1 个参考素材。")
    tasks = app_attr("TASKS", None)
    tasks.start_task(
        "refmod",
        f"编译 RefMod 模块 ({req.name.strip()})",
        app_attr("_worker_build_refmod", _worker_build_refmod),
        req,
        cfg,
        doc,
    )
    return {"ok": True}


def mcp_config_service(req: McpConfigReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    if req.port is not None:
        port_val = int(req.port)
        if not (1024 <= port_val <= 65535):
            raise HTTPException(status_code=400, detail="端口号必须在 1024-65535 之间")
        cfg["mcp_lan_port"] = port_val
    if req.enabled is not None:
        cfg["mcp_lan_enabled"] = bool(req.enabled)
    if cfg.get("mcp_lan_enabled") and not str(cfg.get("mcp_lan_token") or "").strip():
        cfg["mcp_lan_token"] = generate_mcp_token()
    app_attr("save_config", save_config)(cfg)
    want_enabled = bool(cfg.get("mcp_lan_enabled"))
    st = app_attr("_sync_mcp_server_from_config", _sync_mcp_server_from_config)(cfg)
    if want_enabled and not st.get("running"):
        raise HTTPException(status_code=500, detail=st.get("last_error") or "启动局域网 MCP 服务失败")
    return {"ok": True, "mcp": st}


__all__ = [
    "FFMPEG_FULL_WINDOWS_SOURCES",
    "_auto_quant_dst_name",
    "_build_mcp_bridge",
    "_build_mcp_status",
    "_build_update_local_meta",
    "_delete_refmod_file",
    "_download_file_stream",
    "_enrich_update_check_response",
    "_ensure_download_sdks",
    "_extract_ffmpeg_zip_to_bin",
    "_is_valid_downloaded_model",
    "_local_ai_search_roots",
    "_pip_install_with_pypi_fallback",
    "_schedule_server_exit",
    "_sync_mcp_server_from_config",
    "_try_borrow_ffmpeg_from_paths",
    "_worker_build_refmod",
    "_worker_download_models",
    "_worker_fix_all_env",
    "_worker_fix_cublas",
    "_worker_fix_ffmpeg",
    "_worker_prepare_studio_update",
    "_worker_quantize",
    "check_update_service",
    "get_update_status_service",
    "mcp_config_service",
    "prepare_studio_update_service",
    "restart_studio_update_service",
    "rollback_studio_update_service",
    "save_settings_service",
    "scan_model_directory_service",
    "setup_comfyui_service",
    "setup_newbie_service",
    "start_build_refmod_service",
    "start_download_bundle_service",
    "start_download_models_service",
    "start_quantize_service",
]
