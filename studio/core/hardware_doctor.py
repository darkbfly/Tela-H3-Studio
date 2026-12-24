# -*- coding: utf-8 -*-
"""Windows PATH, FFmpeg/CUDA probing, GPU enumeration, VRAM/RAM budgets, and tela doctor."""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import site
import subprocess
import sys
import threading
import time
from typing import Any

from studio.core.config_store import _normalize_ram_budget_mode, _safe_float, load_config
from studio.core.context import (
    BEST_TELA_VERSION,
    DEFAULT_CONTEXT,
    RECOMMENDED_TELA_VERSION,
    _read_text_utf8_or_gbk,
    app_attr,
    ensure_tela_library_path,
    no_window_flags,
    tela_working_dir,
)

REQUIRED_CU12_DLLS = ("cudart64_12.dll", "cublas64_12.dll", "cublasLt64_12.dll")
REQUIRED_CU13_DLLS = ("cudart64_13.dll", "cublasLt64_13.dll")
REQUIRED_CUDA_DLLS = REQUIRED_CU12_DLLS

_GPU_LIST_CACHE_LOCK = threading.Lock()
_GPU_LIST_CACHE: dict[str, Any] = {"ts": 0.0, "cuda_vis": None, "gpus": None}

_DOCTOR_CACHE_LOCK = threading.Lock()
_DOCTOR_CACHE: dict[str, Any] = {"ts": 0.0, "models_dir": "", "device": -1, "data": None}

_CLI_CAPS_CACHE_LOCK = threading.Lock()
_CLI_CAPS_CACHE: dict[str, Any] = {"sig": None, "caps": None}


def refresh_windows_path() -> None:
    os_mod = app_attr("os", os)
    if os_mod.name != "nt":
        return
    bin_dir = app_attr("BIN_DIR", DEFAULT_CONTEXT.BIN_DIR)
    try:
        import winreg  # type: ignore

        reg_parts: list[str] = []
        for root, subkey in (
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            (winreg.HKEY_CURRENT_USER, r"Environment"),
        ):
            try:
                with winreg.OpenKey(root, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, "Path")
                    if val:
                        for seg in os_mod.path.expandvars(str(val)).split(os_mod.pathsep):
                            s = seg.strip()
                            if s:
                                reg_parts.append(s)
            except OSError:
                pass
        if reg_parts:
            cur_parts = [p for p in os_mod.environ.get("PATH", "").split(os_mod.pathsep) if p.strip()]
            merged: list[str] = []
            seen: set[str] = set()
            for entry in [str(bin_dir), *cur_parts, *reg_parts]:
                norm = entry.rstrip("\\/").lower()
                if norm and norm not in seen:
                    seen.add(norm)
                    merged.append(entry)
            os_mod.environ["PATH"] = os_mod.pathsep.join(merged)
    except Exception:
        pass


def set_persistent_env_models(models_dir: str, *, _status: dict[str, bool] | None = None) -> None:
    os_mod = app_attr("os", os)
    had_prev = "TELA_MODELS" in os_mod.environ
    prev_val = os_mod.environ.get("TELA_MODELS")
    os_mod.environ["TELA_MODELS"] = models_dir
    if _status is not None:
        _status["process_written"] = True
    try:
        if os_mod.name == "nt":
            import winreg  # type: ignore

            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
                winreg.SetValueEx(key, "TELA_MODELS", 0, winreg.REG_SZ, models_dir)
                if _status is not None:
                    _status["registry_written"] = True
    except BaseException:
        if _status is None:
            try:
                if had_prev and prev_val is not None:
                    os_mod.environ["TELA_MODELS"] = prev_val
                else:
                    os_mod.environ.pop("TELA_MODELS", None)
            except Exception:
                pass
        raise


def restore_persistent_env_models(
    prev_val: str | None,
    existed: bool,
    *,
    touch_process: bool = True,
    touch_registry: bool = False,
    reg_prev_val: str | None = None,
    reg_existed: bool | None = None,
) -> None:
    """Restores process `TELA_MODELS` and/or Windows HKCU registry entry independently during rollback."""
    os_mod = app_attr("os", os)
    if touch_process:
        if existed and prev_val is not None:
            os_mod.environ["TELA_MODELS"] = prev_val
        else:
            os_mod.environ.pop("TELA_MODELS", None)
    if touch_registry and os_mod.name == "nt":
        import winreg  # type: ignore

        r_existed = existed if reg_existed is None else bool(reg_existed)
        r_val = prev_val if reg_existed is None else reg_prev_val
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
            if r_existed and r_val is not None:
                winreg.SetValueEx(key, "TELA_MODELS", 0, winreg.REG_SZ, r_val)
            else:
                try:
                    winreg.DeleteValue(key, "TELA_MODELS")
                except FileNotFoundError:
                    pass


def _normalize_win_path_entry(raw: str) -> str:
    os_mod = app_attr("os", os)
    txt = os_mod.path.expandvars((raw or "").strip().strip('"')).rstrip("\\/")
    if not txt:
        return ""
    try:
        return os_mod.path.normcase(os_mod.path.normpath(txt))
    except Exception:
        return txt.lower()


def _is_dir_in_windows_user_path(directory: str | Path) -> bool:
    os_mod = app_attr("os", os)
    if os_mod.name != "nt":
        return True
    norm_fn = app_attr("_normalize_win_path_entry", _normalize_win_path_entry)
    target = norm_fn(str(directory))
    if not target:
        return False
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
            val, _ = winreg.QueryValueEx(key, "Path")
            entries = [norm_fn(p) for p in str(val).split(";") if p.strip()]
            return target in entries
    except OSError:
        return False


def add_dir_to_persistent_windows_path(directory: str | Path) -> bool:
    """Ensure *directory* is registered in persistent HKCU\\Environment\\Path and current process PATH."""
    os_mod = app_attr("os", os)
    norm_fn = app_attr("_normalize_win_path_entry", _normalize_win_path_entry)
    dir_str = str(Path(directory))
    if not dir_str:
        return False

    cur_parts = [p for p in os_mod.environ.get("PATH", "").split(os_mod.pathsep) if p.strip()]
    target_norm = norm_fn(dir_str)
    if target_norm not in {norm_fn(p) for p in cur_parts}:
        os_mod.environ["PATH"] = dir_str + (os_mod.pathsep + os_mod.environ["PATH"] if os_mod.environ.get("PATH") else "")

    if os_mod.name != "nt":
        return True

    try:
        import winreg  # type: ignore

        existing_val = ""
        reg_type = winreg.REG_EXPAND_SZ
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Environment") as key:
            try:
                raw_val, found_type = winreg.QueryValueEx(key, "Path")
                existing_val = str(raw_val or "")
                if found_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
                    reg_type = found_type
            except FileNotFoundError:
                existing_val = ""

            entries = [p.strip() for p in existing_val.split(";") if p.strip()]
            norms = {norm_fn(p) for p in entries}
            if target_norm not in norms:
                entries.append(dir_str)
                new_val = ";".join(entries)
                winreg.SetValueEx(key, "Path", 0, reg_type, new_val)
                try:
                    # Broadcast WM_SETTINGCHANGE so newly spawned shells pick up updated user PATH immediately
                    ctypes.windll.user32.SendMessageTimeoutW(
                        0xFFFF, 0x001A, 0, "Environment", 0x0002, 2000, None
                    )
                except Exception:
                    pass
        return True
    except Exception:
        return False


def _probe_exe_output(exe_path: str, args: list[str], timeout_sec: float = 5.0) -> tuple[bool, str]:
    if not exe_path:
        return False, ""
    os_mod = app_attr("os", os)
    sub = app_attr("subprocess", subprocess)
    flags = getattr(sub, "CREATE_NO_WINDOW", 0) if os_mod.name == "nt" else 0
    try:
        proc = sub.run(
            [exe_path, *args],
            stdout=sub.PIPE,
            stderr=sub.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=timeout_sec,
            creationflags=flags,
        )
        return proc.returncode == 0, (proc.stdout or "")
    except Exception:
        return False, ""


def probe_ffmpeg_capabilities() -> dict[str, Any]:
    """Verify ffmpeg/ffprobe execute cleanly directly (bypassing cmd AutoRun) and check full-build codecs."""
    find_tool_fn = app_attr("find_tool", find_tool)
    probe_exe_fn = app_attr("_probe_exe_output", _probe_exe_output)
    in_user_path_fn = app_attr("_is_dir_in_windows_user_path", _is_dir_in_windows_user_path)
    norm_fn = app_attr("_normalize_win_path_entry", _normalize_win_path_entry)
    bin_dir = app_attr("BIN_DIR", DEFAULT_CONTEXT.BIN_DIR)

    ffmpeg_path = find_tool_fn("ffmpeg")
    ffprobe_path = find_tool_fn("ffprobe")
    ffplay_path = find_tool_fn("ffplay", refresh_path=False)
    info: dict[str, Any] = {
        "ok": False,
        "ffmpeg_path": ffmpeg_path,
        "ffprobe_path": ffprobe_path,
        "ffplay_path": ffplay_path,
        "version": "",
        "has_libx264": False,
        "has_libx265": False,
        "has_aac": False,
        "is_full_build": False,
        "in_user_path": False,
        "needs_upgrade": True,
        "source": "",
    }
    if not ffmpeg_path or not ffprobe_path:
        return info

    ok_ver, ver_out = probe_exe_fn(ffmpeg_path, ["-version"])
    ok_probe, _ = probe_exe_fn(ffprobe_path, ["-version"])
    if not ok_ver or not ok_probe:
        return info

    first_line = next((ln.strip() for ln in ver_out.splitlines() if ln.strip()), "")
    ok_enc, enc_out = probe_exe_fn(ffmpeg_path, ["-hide_banner", "-encoders"])
    has_x264 = ok_enc and ("libx264" in enc_out)
    has_x265 = ok_enc and ("libx265" in enc_out)
    has_aac = ok_enc and (" aac " in enc_out or "\taac" in enc_out or " libfdk_aac" in enc_out or " aac\n" in enc_out)

    ffmpeg_parent = str(Path(ffmpeg_path).resolve().parent)
    in_path = in_user_path_fn(ffmpeg_parent)
    is_full = bool(has_x264 and has_x265)
    is_local_bin = norm_fn(ffmpeg_parent) == norm_fn(str(bin_dir))

    info.update({
        "ok": bool(ok_ver and ok_probe and has_x264),
        "version": first_line[:120],
        "has_libx264": has_x264,
        "has_libx265": has_x265,
        "has_aac": has_aac,
        "is_full_build": is_full,
        "in_user_path": in_path,
        "needs_upgrade": not (ok_ver and ok_probe and has_x264 and is_full and in_path),
        "source": "bin" if is_local_bin else ("system_path" if ffmpeg_path else ""),
    })
    return info


def find_tool(name: str, *, refresh_path: bool = True) -> str:
    os_mod = app_attr("os", os)
    shutil_mod = app_attr("shutil", shutil)
    bin_dir = Path(app_attr("BIN_DIR", DEFAULT_CONTEXT.BIN_DIR))
    tela_exe = Path(app_attr("TELA_EXE", DEFAULT_CONTEXT.TELA_EXE))
    refresh_fn = app_attr("refresh_windows_path", refresh_windows_path)

    exe_name = f"{name}.exe" if os_mod.name == "nt" else name
    for cand_dir in (bin_dir, tela_exe.parent):
        local_bin = cand_dir / exe_name
        if local_bin.is_file():
            return str(local_bin)
    found = shutil_mod.which(name)
    if found:
        return found
    if refresh_path:
        refresh_fn()
        return shutil_mod.which(name) or ""
    return ""


def discover_nvidia_cuda_bin_dirs() -> list[Path]:
    """Discovers unmodified official NVIDIA CUDA 12/13 runtime directories (pip packages & CUDA Toolkit)."""
    os_mod = app_attr("os", os)
    if os_mod.name != "nt":
        return []
    site_mod = app_attr("site", site)
    sys_mod = app_attr("sys", sys)
    load_cfg_fn = app_attr("load_config", load_config)

    found: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path) -> None:
        if p.is_dir():
            key = str(p.resolve()).lower()
            if key not in seen:
                seen.add(key)
                found.append(p)

    site_roots: list[Path] = []
    try:
        for sp in site_mod.getsitepackages():
            site_roots.append(Path(sp))
    except Exception:
        pass
    try:
        usp = site_mod.getusersitepackages()
        if usp:
            site_roots.append(Path(usp))
    except Exception:
        pass
    for sp in sys_mod.path:
        if sp:
            site_roots.append(Path(sp))

    cfg_models = load_cfg_fn().get("models_dir", "")
    if cfg_models:
        mp = Path(cfg_models)
        site_roots.extend([
            mp.parent.parent / "python_embeded" / "Lib" / "site-packages",
            mp.parent / "venv" / "Lib" / "site-packages",
        ])

    for root in site_roots:
        for rel in (
            Path("nvidia") / "cu13" / "bin" / "x86_64",
            Path("nvidia") / "cu13" / "bin",
            Path("nvidia") / "cuda_runtime" / "bin",
            Path("nvidia") / "cublas" / "bin",
            Path("torch") / "lib",
        ):
            _add(root / rel)

    cuda_root = Path(r"C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA")
    if cuda_root.is_dir():
        for ver_dir in sorted(list(cuda_root.glob("v13.*")) + list(cuda_root.glob("v12.*")), reverse=True):
            _add(ver_dir / "bin")

    return found


def _active_tela_search_dirs(tela_exe: Path, bin_dir: Path) -> list[Path]:
    """Returns [custom_tela_dir, bin_dir] when customized, or [bin_dir] when using default layout (test-mock safe)."""
    dirs: list[Path] = []
    if str(tela_exe.parent).lower() != str(DEFAULT_CONTEXT.BIN_DIR).lower():
        dirs.append(tela_exe.parent)
    if str(bin_dir).lower() not in {str(d).lower() for d in dirs}:
        dirs.append(bin_dir)
    return dirs


def inject_nvidia_cuda_paths() -> list[Path]:
    """Prepends active tela kernel dir and discovered official CUDA runtime bin dirs to process PATH (zero DLL copying)."""
    os_mod = app_attr("os", os)
    tela_exe = Path(app_attr("TELA_EXE", DEFAULT_CONTEXT.TELA_EXE))
    bin_dir = Path(app_attr("BIN_DIR", DEFAULT_CONTEXT.BIN_DIR))
    dirs = list(app_attr("discover_nvidia_cuda_bin_dirs", discover_nvidia_cuda_bin_dirs)())
    extra_dirs = [d for d in _active_tela_search_dirs(tela_exe, bin_dir) if d.is_dir()]
    merged_dirs = extra_dirs + dirs
    if not merged_dirs:
        return []
    cur_parts = [p for p in os_mod.environ.get("PATH", "").split(os_mod.pathsep) if p]
    cur_norm = {p.rstrip("\\/").lower() for p in cur_parts}
    to_prepend: list[str] = []
    for d in merged_dirs:
        ds = str(d)
        dk = ds.rstrip("\\/").lower()
        if dk not in cur_norm and dk not in {x.rstrip("\\/").lower() for x in to_prepend}:
            to_prepend.append(ds)
    if to_prepend:
        os_mod.environ["PATH"] = os_mod.pathsep.join(to_prepend + cur_parts)
    return merged_dirs


def _infer_required_cuda_major() -> int:
    """Infers whether active tela dir requires CUDA 13 (`cu13`) vs CUDA 12 (`cu12`) via PE import scan first."""
    tela_exe = Path(app_attr("TELA_EXE", DEFAULT_CONTEXT.TELA_EXE))
    bin_dir = Path(app_attr("BIN_DIR", DEFAULT_CONTEXT.BIN_DIR))
    get_ver_fn = app_attr("get_tela_version", get_tela_version)
    ver_at_least_fn = app_attr("tela_version_at_least", tela_version_at_least)

    search_dirs = _active_tela_search_dirs(tela_exe, bin_dir)
    candidates: list[Path] = [tela_exe] if str(tela_exe.parent).lower() != str(DEFAULT_CONTEXT.BIN_DIR).lower() or str(bin_dir).lower() == str(DEFAULT_CONTEXT.BIN_DIR).lower() else []
    for d in search_dirs:
        candidates.extend((d / "tela.exe", d / "tela.dll", d / "h3.dll"))

    for bin_cand in candidates:
        if not bin_cand.is_file():
            continue
        try:
            raw = bin_cand.read_bytes().lower()
        except OSError:
            continue
        if b"cudart64_13.dll" in raw or b"cublaslt64_13.dll" in raw:
            return 13
        if b"cudart64_12.dll" in raw or b"cublas64_12.dll" in raw:
            return 12
    for d in search_dirs:
        if (d / "cudart64_13.dll").is_file() or (d / "cublasLt64_13.dll").is_file():
            return 13
        if (d / "cudart64_12.dll").is_file() or (d / "cublas64_12.dll").is_file():
            return 12
    ver = get_ver_fn()
    if ver and ver_at_least_fn(ver, (0, 5, 8)):
        return 13
    return 12


def check_cuda_runtime_details() -> dict[str, Any]:
    os_mod = app_attr("os", os)
    tela_exe = Path(app_attr("TELA_EXE", DEFAULT_CONTEXT.TELA_EXE))
    bin_dir = Path(app_attr("BIN_DIR", DEFAULT_CONTEXT.BIN_DIR))
    search_dirs = _active_tela_search_dirs(tela_exe, bin_dir)
    req_major = app_attr("_infer_required_cuda_major", _infer_required_cuda_major)()
    req_tk = "cu13" if req_major == 13 else "cu12"
    if os_mod.name != "nt":
        return {"ok": True, "missing_dlls": [], "toolkit": req_tk}
    app_attr("inject_nvidia_cuda_paths", inject_nvidia_cuda_paths)()
    path_dirs = [Path(p) for p in os_mod.environ.get("PATH", "").split(os_mod.pathsep) if p]

    def _missing(req_dlls: tuple[str, ...]) -> list[str]:
        miss: list[str] = []
        for dll_name in req_dlls:
            if any((d / dll_name).is_file() for d in search_dirs):
                continue
            if any((d / dll_name).is_file() for d in path_dirs):
                continue
            miss.append(dll_name)
        return miss

    req_dlls = (
        app_attr("REQUIRED_CU13_DLLS", REQUIRED_CU13_DLLS)
        if req_major == 13
        else app_attr("REQUIRED_CU12_DLLS", REQUIRED_CU12_DLLS)
    )
    miss = _missing(req_dlls)
    return {"ok": not miss, "missing_dlls": miss, "toolkit": req_tk}


def check_cublas_installed() -> bool:
    return bool(app_attr("check_cuda_runtime_details", check_cuda_runtime_details)()["ok"])


def _invalidate_gpu_caches() -> None:
    doc_lock = app_attr("_DOCTOR_CACHE_LOCK", _DOCTOR_CACHE_LOCK)
    doc_cache = app_attr("_DOCTOR_CACHE", _DOCTOR_CACHE)
    gpu_lock = app_attr("_GPU_LIST_CACHE_LOCK", _GPU_LIST_CACHE_LOCK)
    gpu_cache = app_attr("_GPU_LIST_CACHE", _GPU_LIST_CACHE)
    with doc_lock:
        doc_cache["ts"] = 0.0
        doc_cache["data"] = None
    with gpu_lock:
        gpu_cache["ts"] = 0.0
        gpu_cache["gpus"] = None


def _find_nvidia_smi() -> str:
    os_mod = app_attr("os", os)
    shutil_mod = app_attr("shutil", shutil)
    smi = shutil_mod.which("nvidia-smi")
    if not smi and os_mod.name == "nt":
        sys32_smi = Path(os_mod.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
        if sys32_smi.is_file():
            smi = str(sys32_smi)
    return smi or ""


def _parse_compute_cap(raw: str) -> int:
    s = (raw or "").strip()
    if not s:
        return 0
    try:
        if "." in s:
            maj, minor = s.split(".", 1)
            return int(maj) * 10 + int(minor[:1])
        return int(s)
    except Exception:
        return 0


def _win_short_path(path_str: str) -> str:
    """Returns Windows 8.3 ASCII short path when available for legacy ACP CLI binaries."""
    os_mod = app_attr("os", os)
    raw = (path_str or "").strip()
    if os_mod.name != "nt" or not raw or raw.isascii():
        return raw
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(raw, buf, len(buf))
        if 0 < n < len(buf) and buf.value and buf.value.isascii():
            return buf.value
    except Exception:
        pass
    return raw


def _probe_tela_doctor_json(
    models_dir: str = "",
    device: int = 0,
    *,
    comfyui_fallback: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    tela_exe = app_attr("TELA_EXE", DEFAULT_CONTEXT.TELA_EXE)
    bin_dir = app_attr("BIN_DIR", DEFAULT_CONTEXT.BIN_DIR)
    check_cublas_fn = app_attr("check_cublas_installed", check_cublas_installed)
    if not (tela_exe.is_file() and check_cublas_fn()):
        return None, ""
    app_attr("inject_nvidia_cuda_paths", inject_nvidia_cuda_paths)()
    short_fn = app_attr("_win_short_path", _win_short_path)
    os_mod = app_attr("os", os)
    sub = app_attr("subprocess", subprocess)

    cli_models_dir = short_fn(models_dir) if models_dir else ""
    cmd = [str(tela_exe), "doctor", "--json", "--device", str(max(0, int(device)))]
    # Passing `--models <dir>` short-circuits discovery to that single root
    # (native/src/core/parse.h), so only pass it when ComfyUI fallback is OFF;
    # otherwise TELA_MODELS keeps the primary root AND enables comfyui fallback.
    if cli_models_dir and not comfyui_fallback:
        cmd += ["--models", cli_models_dir]
    env = dict(os_mod.environ)
    env["NO_COLOR"] = "1"
    env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    if cli_models_dir:
        env["TELA_MODELS"] = cli_models_dir
    if not comfyui_fallback:
        env["COMFYUI_MODELS"] = "off"
    app_attr("ensure_tela_library_path", ensure_tela_library_path)(
        tela_exe=tela_exe,
        bin_dir=bin_dir,
        env=env,
        os_name=os_mod.name,
    )
    work_dir = app_attr("tela_working_dir", tela_working_dir)(tela_exe=tela_exe, bin_dir=bin_dir)
    cflags = app_attr("no_window_flags", no_window_flags)(sub, os_mod)
    try:
        proc = sub.run(
            cmd,
            cwd=str(work_dir),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            creationflags=cflags,
        )
        raw_out = (proc.stdout or "").strip()
        full_raw = raw_out or (proc.stderr or "").strip()
        s_idx = raw_out.find("{")
        e_idx = raw_out.rfind("}")
        if s_idx != -1 and e_idx > s_idx:
            data = json.loads(raw_out[s_idx : e_idx + 1])
            if isinstance(data, dict):
                return data, full_raw
        return None, full_raw
    except Exception as exc:
        return None, f"doctor --json 调用异常: {exc}"


def _query_nvidia_smi_gpus() -> list[dict[str, Any]]:
    smi = app_attr("_find_nvidia_smi", _find_nvidia_smi)()
    if not smi:
        return []
    sub = app_attr("subprocess", subprocess)
    os_mod = app_attr("os", os)
    parse_cc_fn = app_attr("_parse_compute_cap", _parse_compute_cap)
    cc_ok_fn = app_attr("_is_gpu_cc_supported", _is_gpu_cc_supported)
    get_ver_fn = app_attr("get_tela_version", get_tela_version)
    try:
        proc = sub.run(
            [smi, "--query-gpu=index,name,driver_version,memory.total,memory.free,compute_cap", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6,
            creationflags=getattr(sub, "CREATE_NO_WINDOW", 0) if os_mod.name == "nt" else 0,
        )
        gpus: list[dict[str, Any]] = []
        for raw_line in (proc.stdout or "").strip().splitlines():
            parts = [x.strip() for x in raw_line.split(",")]
            if len(parts) < 5:
                continue
            try:
                phys_idx = int(parts[0])
            except ValueError:
                phys_idx = len(gpus)
            cc = parse_cc_fn(parts[5]) if len(parts) >= 6 else 0
            v_tot = round(float(parts[3]) / 1024.0, 1) if parts[3] else 0.0
            v_free = round(float(parts[4]) / 1024.0, 1) if parts[4] else 0.0
            gpus.append({
                "index": len(gpus),
                "physical_index": phys_idx,
                "name": parts[1],
                "driver_version": parts[2],
                "vram_total_gb": v_tot,
                "vram_free_gb": v_free,
                "gpu_cc": cc,
                "cc_supported": cc_ok_fn(cc, tela_version=get_ver_fn()) if 0 < cc < 86 else True,
                "is_blackwell": cc >= 120,
                "recommended_precision": "nvfp4" if cc >= 120 else "int4",
            })
        return gpus
    except Exception:
        return []


def enumerate_nvidia_gpus(force_refresh: bool = False) -> list[dict[str, Any]]:
    """Enumerates all CUDA-visible NVIDIA GPUs aligned to tela `--device N` ordinals."""
    os_mod = app_attr("os", os)
    gpu_lock = app_attr("_GPU_LIST_CACHE_LOCK", _GPU_LIST_CACHE_LOCK)
    gpu_cache = app_attr("_GPU_LIST_CACHE", _GPU_LIST_CACHE)
    tela_exe = app_attr("TELA_EXE", DEFAULT_CONTEXT.TELA_EXE)
    check_cublas_fn = app_attr("check_cublas_installed", check_cublas_installed)
    probe_doc_fn = app_attr("_probe_tela_doctor_json", _probe_tela_doctor_json)
    cc_ok_fn = app_attr("_is_gpu_cc_supported", _is_gpu_cc_supported)
    get_ver_fn = app_attr("get_tela_version", get_tela_version)

    cuda_vis = os_mod.environ.get("CUDA_VISIBLE_DEVICES", "").strip()
    now = time.monotonic()
    if not force_refresh:
        with gpu_lock:
            if (
                gpu_cache["gpus"] is not None
                and gpu_cache["cuda_vis"] == cuda_vis
                and (now - gpu_cache["ts"]) <= 15.0
            ):
                return [dict(g) for g in gpu_cache["gpus"]]

    smi_gpus = app_attr("_query_nvidia_smi_gpus", _query_nvidia_smi_gpus)()
    drv_ver = smi_gpus[0]["driver_version"] if smi_gpus else ""

    # Respect CUDA_VISIBLE_DEVICES filtering/reordering so ordinal index matches tela `--device N`
    if cuda_vis and smi_gpus:
        tokens = [t.strip() for t in cuda_vis.split(",") if t.strip()]
        if tokens == ["-1"] or tokens == ["NoDevFiles"]:
            visible: list[dict[str, Any]] = []
        elif all(t.isdigit() for t in tokens):
            by_phys = {g["physical_index"]: g for g in smi_gpus}
            visible = []
            for tok in tokens:
                p = int(tok)
                if p in by_phys:
                    rec = dict(by_phys[p])
                    rec["index"] = len(visible)
                    visible.append(rec)
        else:
            visible = smi_gpus[: max(1, len(tokens))]
    else:
        visible = smi_gpus

    # On multi-GPU hosts, reconcile exact CUDA device ordinals & cc via `tela doctor --json --device N`
    if len(visible) > 1 and tela_exe.is_file() and check_cublas_fn():
        reconciled: list[dict[str, Any]] = []
        for idx in range(len(visible)):
            data, _ = probe_doc_fn("", device=idx)
            gpu = (data or {}).get("gpu") or {}
            if gpu.get("ok") is False and not gpu.get("name"):
                continue
            base = dict(visible[idx])
            if gpu.get("name"):
                base["name"] = str(gpu["name"])
            if gpu.get("cc") is not None:
                base["gpu_cc"] = int(gpu["cc"])
            if gpu.get("vram_total_mb"):
                base["vram_total_gb"] = round(float(gpu["vram_total_mb"]) / 1024.0, 1)
            if gpu.get("vram_free_mb"):
                base["vram_free_gb"] = round(float(gpu["vram_free_mb"]) / 1024.0, 1)
            cc = int(base.get("gpu_cc") or 0)
            base["index"] = idx
            base["driver_version"] = base.get("driver_version") or drv_ver
            base["cc_supported"] = cc_ok_fn(cc, tela_version=get_ver_fn()) if 0 < cc < 86 else True
            base["is_blackwell"] = cc >= 120
            base["recommended_precision"] = "nvfp4" if cc >= 120 else "int4"
            reconciled.append(base)
        if reconciled:
            visible = reconciled
    elif not visible and tela_exe.is_file() and check_cublas_fn():
        for idx in range(8):
            data, _ = probe_doc_fn("", device=idx)
            gpu = (data or {}).get("gpu") or {}
            if not gpu.get("name"):
                break
            cc = int(gpu.get("cc") or 0)
            visible.append({
                "index": idx,
                "physical_index": idx,
                "name": str(gpu["name"]),
                "driver_version": drv_ver,
                "vram_total_gb": round(float(gpu.get("vram_total_mb") or 0) / 1024.0, 1),
                "vram_free_gb": round(float(gpu.get("vram_free_mb") or 0) / 1024.0, 1),
                "gpu_cc": cc,
                "cc_supported": cc_ok_fn(cc, tela_version=get_ver_fn()) if 0 < cc < 86 else True,
                "is_blackwell": cc >= 120,
                "recommended_precision": "nvfp4" if cc >= 120 else "int4",
            })

    with gpu_lock:
        gpu_cache["ts"] = time.monotonic()
        gpu_cache["cuda_vis"] = cuda_vis
        gpu_cache["gpus"] = [dict(g) for g in visible]
    return visible


def get_active_gpu_device(cfg: dict[str, Any] | None = None, gpus: list[dict[str, Any]] | None = None) -> int:
    conf = cfg if cfg is not None else app_attr("load_config", load_config)()
    try:
        dev = max(0, int(conf.get("gpu_device") or 0))
    except (TypeError, ValueError):
        dev = 0
    if gpus is not None and gpus and dev >= len(gpus):
        dev = 0
    return dev


def _device_cli_flags(doc: dict[str, Any], cfg: dict[str, Any]) -> list[str]:
    dev = (
        int(doc["gpu_device"])
        if doc.get("gpu_device") is not None
        else app_attr("get_active_gpu_device", get_active_gpu_device)(cfg)
    )
    cnt = int(doc.get("gpu_count") or 1)
    if dev > 0 or cnt > 1:
        return ["--device", str(max(0, dev))]
    return []


def inspect_nvidia_driver(device: int | None = None) -> dict[str, Any]:
    os_mod = app_attr("os", os)
    res: dict[str, Any] = {
        "has_gpu": False,
        "gpu_name": "",
        "driver_version": "",
        "vram_total_gb": 0.0,
        "gpu_count": 0,
        "driver_ok": True,
        "driver_warn": "",
        "message": "待检测",
    }
    if not app_attr("_find_nvidia_smi", _find_nvidia_smi)():
        res["driver_ok"] = False
        res["message"] = "未检测到 NVIDIA 显卡驱动（请先安装 NVIDIA 官方驱动 572+）"
        return res
    try:
        gpus = app_attr("enumerate_nvidia_gpus", enumerate_nvidia_gpus)()
        res["gpu_count"] = len(gpus)
        if gpus:
            get_dev_fn = app_attr("get_active_gpu_device", get_active_gpu_device)
            idx = get_dev_fn(gpus=gpus) if device is None else max(0, min(len(gpus) - 1, int(device)))
            g = gpus[idx]
            res["has_gpu"] = True
            res["gpu_name"] = g["name"]
            res["driver_version"] = g.get("driver_version", "")
            res["vram_total_gb"] = g["vram_total_gb"]
            ver_str = res["driver_version"]
            if ver_str and ver_str.split(".")[0].isdigit():
                major = int(ver_str.split(".")[0])
                if major < 570:
                    res["driver_ok"] = False
                    res["driver_warn"] = f"当前驱动 {ver_str} 低于 CUDA 12.8 要求，请升级至 NVIDIA 572+ 驱动"
                    res["message"] = res["driver_warn"]
                elif major < 572:
                    res["driver_ok"] = True
                    res["driver_warn"] = f"当前驱动 {ver_str} 建议升级至 572+ 以获得完整 CUDA 12.8 支持"
                    res["message"] = f"{g['name']} ({g['vram_total_gb']:.0f}GB) · 驱动 {ver_str}"
                else:
                    res["driver_ok"] = True
                    res["message"] = f"{g['name']} ({g['vram_total_gb']:.0f}GB) · 驱动 {ver_str}"
            else:
                res["message"] = f"{g['name']} ({g['vram_total_gb']:.0f}GB)"
    except Exception as exc:
        res["message"] = f"驱动读取提示: {exc}"
    return res


def get_host_memory_info() -> dict[str, float]:
    """Reads real physical RAM AND Windows total/available commit memory (RAM + PageFile)."""
    os_mod = app_attr("os", os)
    info = {
        "ram_total_gb": 0.0,
        "ram_avail_gb": 0.0,
        "commit_total_gb": 0.0,
        "commit_avail_gb": 0.0,
        "pagefile_gb": 0.0,
    }
    if os_mod.name == "nt":
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(stat)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                info["ram_total_gb"] = round(stat.ullTotalPhys / (1024**3), 1)
                info["ram_avail_gb"] = round(stat.ullAvailPhys / (1024**3), 1)
                info["commit_total_gb"] = round(stat.ullTotalPageFile / (1024**3), 1)
                info["commit_avail_gb"] = round(stat.ullAvailPageFile / (1024**3), 1)
                info["pagefile_gb"] = round(max(0.0, (stat.ullTotalPageFile - stat.ullTotalPhys) / (1024**3)), 1)
                return info
        except Exception:
            pass
    else:
        try:
            meminfo_path = Path("/proc/meminfo")
            if meminfo_path.is_file():
                kv: dict[str, int] = {}
                for raw_ln in meminfo_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if ":" not in raw_ln:
                        continue
                    key, val_part = raw_ln.split(":", 1)
                    digits = "".join(ch for ch in val_part.strip().split(" ", 1)[0] if ch.isdigit())
                    if digits:
                        kv[key.strip()] = int(digits)
                tot_kb = kv.get("MemTotal", 0)
                if tot_kb > 0:
                    avail_kb = kv.get("MemAvailable", kv.get("MemFree", 0))
                    swap_tot_kb = kv.get("SwapTotal", 0)
                    swap_free_kb = kv.get("SwapFree", 0)
                    info["ram_total_gb"] = round(tot_kb / (1024**2), 1)
                    info["ram_avail_gb"] = round(avail_kb / (1024**2), 1)
                    info["pagefile_gb"] = round(swap_tot_kb / (1024**2), 1)
                    info["commit_total_gb"] = round((tot_kb + swap_tot_kb) / (1024**2), 1)
                    info["commit_avail_gb"] = round((avail_kb + swap_free_kb) / (1024**2), 1)
                    return info
            pages = os_mod.sysconf("SC_PHYS_PAGES")
            page_size = os_mod.sysconf("SC_PAGE_SIZE")
            total = round((pages * page_size) / (1024**3), 1)
            info["ram_total_gb"] = total
            info["commit_total_gb"] = total
        except Exception:
            pass
    return info


def get_host_ram_gb() -> float:
    return app_attr("get_host_memory_info", get_host_memory_info)()["ram_total_gb"]


def compute_vram_budget_flags(
    vram_total_gb: float,
    vram_policy: str,
    explicit_budget: str = "",
    *,
    skip_auto_cap: bool = False,
) -> list[str]:
    """Computes exact --vram-budget, --qkv-chunk and small-VRAM --preload-codecs flags for 6GB~32GB+ GPUs."""
    small_gpu = vram_policy == "low_vram" or (0 < vram_total_gb <= 13.5)
    tail = ["--qkv-chunk", "auto"] + (["--preload-codecs", "off"] if small_gpu else [])
    if explicit_budget:
        return ["--vram-budget", explicit_budget, *tail]
    if skip_auto_cap:
        return tail
    if vram_policy == "low_vram":
        cap = "4600mb" if 0 < vram_total_gb <= 7.0 else "6gb"
        return ["--vram-budget", cap, *tail]
    if vram_total_gb <= 0:
        return tail
    if vram_total_gb <= 7.0:
        return ["--vram-budget", "4600mb", *tail]
    if vram_total_gb <= 9.0:
        return ["--vram-budget", "6gb", *tail]
    if vram_total_gb <= 11.0:
        return ["--vram-budget", "7gb", *tail]
    if vram_total_gb <= 13.5:
        return ["--vram-budget", "9gb", *tail]
    if vram_total_gb <= 17.5:
        return ["--vram-budget", "12gb", *tail]
    return tail


def compute_ram_budget_flags(
    cfg: dict[str, Any] | None = None,
    *,
    ram_budget_supported: bool = True,
    spill_dir_supported: bool = True,
) -> list[str]:
    """Emits --ram-budget / --spill-dir when user configured explicit host RAM limits."""
    if not isinstance(cfg, dict):
        return []
    flags: list[str] = []
    rmode = _normalize_ram_budget_mode(cfg.get("ram_budget_mode"))
    rgb = max(0.0, _safe_float(cfg.get("ram_budget_custom_gb"), 0.0))
    if rmode == "custom" and rgb >= 4.0 and ram_budget_supported:
        if abs(rgb - round(rgb)) < 0.05:
            flags += ["--ram-budget", f"{int(round(rgb))}gb"]
        else:
            mb = max(4096, int((rgb * 1024.0) // 100.0) * 100)
            flags += ["--ram-budget", f"{mb}mb"]
    sdir = str(cfg.get("spill_dir") or "").strip()
    if sdir and spill_dir_supported:
        flags += ["--spill-dir", sdir]
    return flags


def _parse_vram_budget_gb(flag_val: str) -> float:
    s = (flag_val or "").strip().lower()
    if s.endswith("mb"):
        try:
            return round(float(s[:-2]) / 1024.0, 2)
        except ValueError:
            return 0.0
    if s.endswith("gb"):
        try:
            return float(s[:-2])
        except ValueError:
            return 0.0
    return 0.0


def resolve_effective_vram_budget_gb(
    vram_total_gb: float,
    vram_policy: str,
    explicit_budget: str = "",
    *,
    skip_auto_cap: bool = False,
) -> float:
    """Returns the effective --vram-budget GiB passed to tela.exe (0.0 when uncapped)."""
    flags = app_attr("compute_vram_budget_flags", compute_vram_budget_flags)(
        vram_total_gb, vram_policy, explicit_budget, skip_auto_cap=skip_auto_cap
    )
    parse_fn = app_attr("_parse_vram_budget_gb", _parse_vram_budget_gb)
    for idx, tok in enumerate(flags):
        if tok == "--vram-budget" and idx + 1 < len(flags):
            return parse_fn(flags[idx + 1])
    return 0.0


def get_cached_doctor(models_dir: str = "", max_age: float = 8.0, device: int | None = None) -> dict[str, Any]:
    dev = app_attr("get_active_gpu_device", get_active_gpu_device)() if device is None else max(0, int(device))
    doc_lock = app_attr("_DOCTOR_CACHE_LOCK", _DOCTOR_CACHE_LOCK)
    doc_cache = app_attr("_DOCTOR_CACHE", _DOCTOR_CACHE)
    now = time.monotonic()
    with doc_lock:
        if (
            doc_cache["data"] is not None
            and doc_cache["models_dir"] == models_dir
            and doc_cache["device"] == dev
            and (now - doc_cache["ts"]) <= max_age
        ):
            return dict(doc_cache["data"])
    doc = app_attr("run_tela_doctor", run_tela_doctor)(models_dir, device=dev)
    with doc_lock:
        doc_cache["ts"] = time.monotonic()
        doc_cache["models_dir"] = models_dir
        doc_cache["device"] = dev
        doc_cache["data"] = dict(doc)
    return doc


def list_windows_drives() -> list[dict[str, Any]]:
    os_mod = app_attr("os", os)
    shutil_mod = app_attr("shutil", shutil)
    root_dir = app_attr("ROOT_DIR", DEFAULT_CONTEXT.ROOT_DIR)
    drives: list[dict[str, Any]] = []
    if os_mod.name == "nt":
        for letter in "CDEFGHIJ":
            root = Path(f"{letter}:\\")
            try:
                if root.exists():
                    usage = shutil_mod.disk_usage(str(root))
                    drives.append({
                        "drive": f"{letter}:",
                        "default_dir": f"{letter}:\\Tela_Models",
                        "free_gb": round(usage.free / (1024**3), 1),
                        "total_gb": round(usage.total / (1024**3), 1),
                    })
            except OSError:
                pass
    else:
        target_path = root_dir if root_dir.exists() else Path("/")
        try:
            usage = shutil_mod.disk_usage(str(target_path))
        except OSError:
            try:
                usage = shutil_mod.disk_usage("/")
            except OSError:
                usage = None
        if usage is not None:
            drives.append({
                "drive": "/",
                "default_dir": str(root_dir / "models"),
                "free_gb": round(usage.free / (1024**3), 1),
                "total_gb": round(usage.total / (1024**3), 1),
            })
    return drives


def get_tela_version() -> str:
    tela_exe = app_attr("TELA_EXE", DEFAULT_CONTEXT.TELA_EXE)
    bin_dir = app_attr("BIN_DIR", DEFAULT_CONTEXT.BIN_DIR)
    sub = app_attr("subprocess", subprocess)
    os_mod = app_attr("os", os)
    if not tela_exe.is_file():
        return ""
    work_dir = app_attr("tela_working_dir", tela_working_dir)(tela_exe=tela_exe, bin_dir=bin_dir)
    cflags = app_attr("no_window_flags", no_window_flags)(sub, os_mod)
    run_kw: dict[str, Any] = {
        "cwd": str(work_dir),
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 5,
        "creationflags": cflags,
    }
    if os_mod.name != "nt":
        run_env = dict(os_mod.environ)
        app_attr("ensure_tela_library_path", ensure_tela_library_path)(
            tela_exe=tela_exe, bin_dir=bin_dir, env=run_env, os_name=os_mod.name
        )
        run_kw["env"] = run_env
    try:
        proc = sub.run([str(tela_exe), "--version"], **run_kw)
        out = (proc.stdout or proc.stderr or "").strip()
        m = re.search(r"tela\s+([0-9]+\.[0-9]+\.[0-9]+[^\s]*)", out, re.I)
        return m.group(1) if m else out[:40]
    except Exception:
        return ""


def parse_semver(ver: str) -> tuple[int, int, int] | None:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", ver or "")
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def tela_version_at_least(ver: str, min_ver: tuple[int, int, int]) -> bool:
    """Returns True when ver is unknown/absent (preserves unit-test mocks) or >= min_ver."""
    parsed = app_attr("parse_semver", parse_semver)(ver)
    return True if parsed is None else parsed >= min_ver


def _is_gpu_cc_supported(
    cc: int,
    *,
    tela_version: str = "",
    tela_caps: dict[str, Any] | None = None,
) -> bool:
    if cc <= 0 or cc >= 86:
        return True
    if cc >= 75:
        if isinstance(tela_caps, dict) and "turing_sm75" in tela_caps:
            return bool(tela_caps["turing_sm75"])
        return app_attr("tela_version_at_least", tela_version_at_least)(tela_version, (0, 5, 20))
    return False


def _probe_tela_cli_capabilities() -> dict[str, bool]:
    """Detects live CLI flags supported by local tela.exe (works even on dev/unreleased semver tags)."""
    defaults = {
        "upscaler": False,
        "ram_budget": False,
        "spill_dir": False,
        "res_2s": False,
        "swiglu_quant": False,
        "audio_window": False,
        "relayvsr_x4": False,
        "latent_upscaler": False,
        "selflift": False,
        "controlnet": False,
        "dial": False,
        "ref_match_max": False,
        "ref_prompt_only": False,
        "spark_reblock_reuse": False,
        "dub": False,
        "extend": False,
        "guidance": False,
        "slg": False,
        "refiner_residency": False,
        "metadata": False,
        "vae_video_dec_fp16": False,
        "text_w4a16": False,
        "preview_taeh3": False,
        "quantize_v2_mixed": False,
        "spectral": False,
        "spectral_speed": False,
        "step_cache_liteca": False,
        "taomate_refvsr": False,
        "video_codec_nvenc": False,
    }
    tela_exe = app_attr("TELA_EXE", DEFAULT_CONTEXT.TELA_EXE)
    bin_dir = app_attr("BIN_DIR", DEFAULT_CONTEXT.BIN_DIR)
    caps_lock = app_attr("_CLI_CAPS_CACHE_LOCK", _CLI_CAPS_CACHE_LOCK)
    caps_cache = app_attr("_CLI_CAPS_CACHE", _CLI_CAPS_CACHE)

    if not tela_exe.is_file():
        return defaults
    try:
        st = tela_exe.stat()
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return defaults
    with caps_lock:
        if caps_cache.get("sig") == sig and isinstance(caps_cache.get("caps"), dict):
            return dict(caps_cache["caps"])
    if not app_attr("check_cublas_installed", check_cublas_installed)():
        return defaults
    app_attr("inject_nvidia_cuda_paths", inject_nvidia_cuda_paths)()
    sub = app_attr("subprocess", subprocess)
    os_mod = app_attr("os", os)
    work_dir = app_attr("tela_working_dir", tela_working_dir)(tela_exe=tela_exe, bin_dir=bin_dir)
    cflags = app_attr("no_window_flags", no_window_flags)(sub, os_mod)
    base_kw: dict[str, Any] = {
        "cwd": str(work_dir),
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 5,
        "creationflags": cflags,
    }
    if os_mod.name != "nt":
        run_env = dict(os_mod.environ)
        app_attr("ensure_tela_library_path", ensure_tela_library_path)(
            tela_exe=tela_exe, bin_dir=bin_dir, env=run_env, os_name=os_mod.name
        )
        base_kw["env"] = run_env
    try:
        proc = sub.run([str(tela_exe), "render", "--help"], **base_kw)
        help_txt = ((proc.stdout or "") + "\n" + (proc.stderr or "")).lower()
    except Exception:
        return defaults
    q_help_txt = ""
    if "--keep-int8-blocks" not in help_txt and "--av-lambda" not in help_txt:
        try:
            q_proc = sub.run([str(tela_exe), "quantize", "--help"], **base_kw)
            q_help_txt = ((q_proc.stdout or "") + "\n" + (q_proc.stderr or "")).lower()
        except Exception:
            q_help_txt = ""
    caps = {
        "upscaler": "--upscaler" in help_txt,
        "ram_budget": "--ram-budget" in help_txt,
        "spill_dir": "--spill-dir" in help_txt,
        "res_2s": "res_2s" in help_txt,
        "swiglu_quant": "--swiglu-quant" in help_txt,
        "audio_window": "<start>-<end>" in help_txt or "start-end" in help_txt,
        "relayvsr_x4": "relayvsr-x4" in help_txt,
        "latent_upscaler": "--latent-upscaler" in help_txt,
        "selflift": "--stop-after-step" in help_txt and "--resume-step" in help_txt,
        "controlnet": "--controlnet" in help_txt,
        "dial": "--dial" in help_txt,
        "ref_match_max": ":max" in help_txt,
        "ref_prompt_only": ":prompt" in help_txt,
        "spark_reblock_reuse": "--spark-reblock-reuse" in help_txt,
        "dub": "--dub" in help_txt,
        "extend": "--extend" in help_txt,
        "guidance": "--guidance" in help_txt,
        "slg": "--slg" in help_txt,
        "refiner_residency": "--refiner-residency" in help_txt,
        "metadata": "--metadata" in help_txt,
        "vae_video_dec_fp16": ("vae-video-dec=int8|int8:bf16|int4|fp16" in help_txt) or (
            "vae-video-dec" in help_txt and "fp16" in help_txt
        ),
        "text_w4a16": "w4a16" in help_txt,
        "preview_taeh3": (":fps=" in help_txt) or ("taeh3" in help_txt),
        "quantize_v2_mixed": (
            "--keep-int8-blocks" in help_txt
            or "--av-lambda" in help_txt
            or "--keep-int8-blocks" in q_help_txt
            or "--av-lambda" in q_help_txt
        ),
        "spectral": "--spectral" in help_txt,
        "spectral_speed": "--spectral" in help_txt and "speed" in help_txt,
        "step_cache_liteca": "liteca" in help_txt,
        "taomate_refvsr": "taomate" in help_txt,
        "video_codec_nvenc": "--video-codec" in help_txt,
    }
    with caps_lock:
        caps_cache["sig"] = sig
        caps_cache["caps"] = dict(caps)
    return caps


def compute_tela_capabilities(ver: str, *, probe_cli: bool = False) -> dict[str, Any]:
    parse_sv = app_attr("parse_semver", parse_semver)
    ver_at_least = app_attr("tela_version_at_least", tela_version_at_least)
    rec_ver = app_attr("RECOMMENDED_TELA_VERSION", RECOMMENDED_TELA_VERSION)
    best_ver = app_attr("BEST_TELA_VERSION", BEST_TELA_VERSION)
    probe_cli_fn = app_attr("_probe_tela_cli_capabilities", _probe_tela_cli_capabilities)

    parsed = parse_sv(ver)
    rec = parse_sv(rec_ver) or (0, 5, 1)
    best = parse_sv(best_ver) or rec
    cli_caps = probe_cli_fn() if probe_cli else {
        "upscaler": False,
        "ram_budget": False,
        "spill_dir": False,
        "res_2s": False,
        "swiglu_quant": False,
        "audio_window": False,
        "relayvsr_x4": False,
        "latent_upscaler": False,
        "selflift": False,
        "controlnet": False,
        "dial": False,
        "ref_match_max": False,
        "ref_prompt_only": False,
        "spark_reblock_reuse": False,
        "dub": False,
        "extend": False,
        "guidance": False,
        "slg": False,
        "refiner_residency": False,
        "metadata": False,
        "vae_video_dec_fp16": False,
        "text_w4a16": False,
        "preview_taeh3": False,
        "quantize_v2_mixed": False,
        "spectral": False,
        "spectral_speed": False,
        "step_cache_liteca": False,
        "taomate_refvsr": False,
        "video_codec_nvenc": False,
        "relayvsr_streaming": False,
        "serve_waitfree_preview": False,
        "serve_start_free": False,
        "serve_idle_unload": False,
    }
    # Semver >= 0.5.19 / >= 0.5.20 / >= 0.5.21 / >= 0.5.22 / >= 0.5.23 / >= 0.5.24 / >= 0.5.26 implies upstream release features (unless explicit binary probe says otherwise)
    ver_0519 = parsed is None or parsed >= (0, 5, 19) or ("dev" in (ver or "").lower() and parsed >= (0, 5, 18))
    ver_0520 = parsed is None or parsed >= (0, 5, 20) or ("dev" in (ver or "").lower() and parsed >= (0, 5, 19))
    ver_0521 = parsed is None or parsed >= (0, 5, 21) or ("dev" in (ver or "").lower() and parsed >= (0, 5, 20))
    ver_0522 = parsed is None or parsed >= (0, 5, 22) or ("dev" in (ver or "").lower() and parsed >= (0, 5, 21))
    ver_0523 = bool(ver_at_least(ver, (0, 5, 23)))
    ver_0524 = bool(ver_at_least(ver, (0, 5, 24)))
    ver_0526 = bool(ver_at_least(ver, (0, 5, 26)))
    return {
        "ref_cache": ver_at_least(ver, (0, 4, 9)),
        "attn_fp4": ver_at_least(ver, (0, 4, 11)),
        "vae_bf16": ver_at_least(ver, (0, 4, 16)),
        "viggle_remake": ver_at_least(ver, (0, 4, 19)),
        "text_4bit": ver_at_least(ver, (0, 4, 22)),
        "window_warmup": ver_at_least(ver, (0, 4, 23)),
        "gpu_limit": ver_at_least(ver, (0, 4, 25)),
        "multi_video_ref": ver_at_least(ver, (0, 5, 0)),
        "inpaint": ver_at_least(ver, (0, 5, 0)),
        "refmod": ver_at_least(ver, (0, 5, 0)),
        "shots_batch": ver_at_least(ver, (0, 5, 0)),
        "comfyui_multi_root": ver_at_least(ver, (0, 5, 0)),
        "doctor_abi_v4": ver_at_least(ver, (0, 5, 1)),
        "res_multistep": ver_at_least(ver, (0, 5, 3)),
        "multistep_samplers": ver_at_least(ver, (0, 5, 5)),
        "multi_audio_ref": ver_at_least(ver, (0, 5, 5)),
        "multi_video_window": ver_at_least(ver, (0, 5, 5)),
        "pins_none": ver_at_least(ver, (0, 5, 5)),
        "window_ref_scope": ver_at_least(ver, (0, 5, 5)),
        "anyflow2": ver_at_least(ver, (0, 5, 6)),
        "sub4gb_vram": ver_at_least(ver, (0, 5, 7)),
        "doctor_abi_v5": ver_at_least(ver, (0, 5, 8)),
        "text_nvfp4_ampere": ver_at_least(ver, (0, 5, 11)),
        "shot_ref_with_frames": ver_at_least(ver, (0, 5, 13)),
        "vae_audio_auto": ver_at_least(ver, (0, 5, 18)),
        "upscaler": bool(cli_caps.get("upscaler") or ver_0519),
        "ram_budget": bool(cli_caps.get("ram_budget") or ver_0519),
        "spill_dir": bool(cli_caps.get("spill_dir") or ver_0519),
        "res_2s": bool(cli_caps.get("res_2s") or ver_0519),
        "swiglu_quant": bool(cli_caps.get("swiglu_quant") or ver_0519),
        "audio_window": bool(cli_caps.get("audio_window") or ver_0519),
        "relayvsr_x4": bool(cli_caps.get("relayvsr_x4") or ver_0520),
        "latent_upscaler": bool(cli_caps.get("latent_upscaler") or ver_0520),
        "selflift": bool(cli_caps.get("selflift") or ver_0520),
        "controlnet": bool(cli_caps.get("controlnet") or ver_0520),
        "dial": bool(cli_caps.get("dial") or ver_0520),
        "ref_match_max": bool(cli_caps.get("ref_match_max") or ver_0520),
        "ref_prompt_only": bool(cli_caps.get("ref_prompt_only") or ver_0520),
        "spark_reblock_reuse": bool(cli_caps.get("spark_reblock_reuse") or ver_0520),
        "turing_sm75": bool(ver_0520),
        "shots_upscaler_fixed": bool(ver_0520),
        "dub": bool(cli_caps.get("dub") or ver_0521),
        "extend": bool(cli_caps.get("extend") or ver_0521),
        "guidance": bool(cli_caps.get("guidance") or ver_0521),
        "slg": bool(cli_caps.get("slg") or ver_0521),
        "refiner_residency": bool(cli_caps.get("refiner_residency") or ver_0521),
        "metadata": bool(cli_caps.get("metadata") or ver_0521),
        "unpruned_adaln": bool(ver_0521),
        "vae_video_dec_fp16": bool(cli_caps.get("vae_video_dec_fp16") or ver_0522),
        "text_w4a16": bool(cli_caps.get("text_w4a16") or ver_0522),
        "preview_taeh3": bool(cli_caps.get("preview_taeh3") or ver_0522),
        "quantize_v2_mixed": bool(cli_caps.get("quantize_v2_mixed") or ver_0522),
        "spectral": bool(cli_caps.get("spectral") or ver_0523),
        "spectral_speed": bool(cli_caps.get("spectral_speed") or ver_0524),
        "step_cache_liteca": bool(cli_caps.get("step_cache_liteca") or ver_0524),
        "taomate_refvsr": bool(cli_caps.get("taomate_refvsr") or ver_0524),
        "video_codec_nvenc": bool(cli_caps.get("video_codec_nvenc") or ver_0524),
        "relayvsr_streaming": bool(cli_caps.get("relayvsr_streaming") or ver_0526),
        "serve_waitfree_preview": bool(ver_0526),
        "serve_start_free": bool(ver_0526),
        "serve_idle_unload": bool(ver_0526),
        "recommended_version": rec_ver,
        "best_version": best_ver,
        "needs_upgrade": parsed is not None and parsed < rec,
        "recommend_upgrade_best": parsed is not None and parsed < best,
    }


def run_tela_doctor(models_dir: str = "", device: int | None = None) -> dict[str, Any]:
    """Runs `tela doctor --json --device N` for the selected GPU and merges real Windows physical + commit memory stats."""
    os_mod = app_attr("os", os)
    tela_exe = app_attr("TELA_EXE", DEFAULT_CONTEXT.TELA_EXE)
    cfg_file = app_attr("CONFIG_FILE", DEFAULT_CONTEXT.CONFIG_FILE)
    read_text_fn = app_attr("_read_text_utf8_or_gbk", _read_text_utf8_or_gbk)
    doc_lock = app_attr("_DOCTOR_CACHE_LOCK", _DOCTOR_CACHE_LOCK)
    doc_cache = app_attr("_DOCTOR_CACHE", _DOCTOR_CACHE)

    mem = app_attr("get_host_memory_info", get_host_memory_info)()
    gpus = app_attr("enumerate_nvidia_gpus", enumerate_nvidia_gpus)()
    get_dev_fn = app_attr("get_active_gpu_device", get_active_gpu_device)
    dev = get_dev_fn(gpus=gpus) if device is None else max(0, int(device))
    if gpus and dev >= len(gpus):
        dev = 0
    cuda_vis = os_mod.environ.get("CUDA_VISIBLE_DEVICES", "").strip()
    tela_ver = app_attr("get_tela_version", get_tela_version)()
    info: dict[str, Any] = {
        "tela_exists": tela_exe.is_file(),
        "tela_version": tela_ver,
        "tela_caps": app_attr("compute_tela_capabilities", compute_tela_capabilities)(tela_ver, probe_cli=True),
        "abi_version": 0,
        "cuda_toolkit": "",
        "cuda_architectures": "",
        "l2_hints": False,
        "codec_gazer": None,
        "models_roots": [],
        "models_write_dir": models_dir or "",
        "doctor_checkpoints": [],
        "gpu_device": dev,
        "gpu_count": len(gpus),
        "cuda_visible_devices": cuda_vis,
        "gpu_name": "未检测到 NVIDIA GPU",
        "gpu_cc": 0,
        "gpu_support": "unknown",
        "gpu_unified": False,
        "cc_supported": True,
        "kernel_image_ok": True,
        "kernel_image_error": "",
        "is_blackwell": False,
        "recommended_precision": "int4",
        "vram_total_gb": 0.0,
        "vram_free_gb": 0.0,
        "cuda_driver_version": 0,
        "cuda_runtime_version": 0,
        "max_resident_blocks": {},
        "ram_total_gb": mem["ram_total_gb"],
        "ram_avail_gb": mem["ram_avail_gb"],
        "commit_total_gb": mem["commit_total_gb"],
        "commit_avail_gb": mem["commit_avail_gb"],
        "pagefile_gb": mem["pagefile_gb"],
        "host_os": "windows" if os_mod.name == "nt" else "linux",
        "host_pin_free_gb": 0.0,
        "host_allow_pin": True,
        "host_ram_budget_gb": 0.0,
        "host_env_overrides": {},
        "presets": [],
        "spill_dir": "",
        "spill_writable": True,
        "spill_free_gb": 0.0,
        "cache_subdirs": [],
        "vram_tier": "mid",
        "raw_output": "",
    }
    if gpus and dev < len(gpus):
        sel = gpus[dev]
        info["gpu_name"] = sel["name"]
        info["vram_total_gb"] = sel["vram_total_gb"]
        info["vram_free_gb"] = sel["vram_free_gb"]
        info["gpu_cc"] = sel["gpu_cc"]

    comfy_fb = True
    if cfg_file.is_file():
        try:
            saved_cfg = json.loads(read_text_fn(cfg_file))
            if isinstance(saved_cfg, dict):
                comfy_fb = bool(saved_cfg.get("comfyui_fallback", True))
        except Exception:
            pass
    data, raw_out = app_attr("_probe_tela_doctor_json", _probe_tela_doctor_json)(
        models_dir, device=dev, comfyui_fallback=comfy_fb
    )
    if raw_out:
        info["raw_output"] = raw_out
    if data:
        if data.get("abi_version") is not None:
            info["abi_version"] = int(data["abi_version"])
        build = data.get("build") or {}
        if isinstance(build, dict):
            if build.get("cuda_toolkit"):
                info["cuda_toolkit"] = str(build["cuda_toolkit"])
            if build.get("cuda_architectures"):
                info["cuda_architectures"] = str(build["cuda_architectures"])
            if "l2_hints" in build:
                info["l2_hints"] = bool(build.get("l2_hints"))
        gpu = data.get("gpu") or {}
        host = data.get("host") or {}
        media = data.get("media") or {}
        models_block = data.get("models") or {}
        if isinstance(models_block, dict):
            if isinstance(models_block.get("roots"), list):
                info["models_roots"] = models_block["roots"]
            if models_block.get("write_dir"):
                info["models_write_dir"] = str(models_block["write_dir"])
            if isinstance(models_block.get("checkpoints"), list):
                info["doctor_checkpoints"] = models_block["checkpoints"]
        if "codec_gazer" in media:
            info["codec_gazer"] = bool(media.get("codec_gazer"))
        if gpu.get("name"):
            info["gpu_name"] = str(gpu["name"])
        if gpu.get("cc") is not None:
            info["gpu_cc"] = int(gpu["cc"])
        if gpu.get("support"):
            info["gpu_support"] = str(gpu["support"])
        if "unified" in gpu:
            info["gpu_unified"] = bool(gpu.get("unified"))
        if "kernel_image_ok" in gpu:
            info["kernel_image_ok"] = bool(gpu.get("kernel_image_ok"))
        if gpu.get("kernel_image_error"):
            info["kernel_image_error"] = str(gpu["kernel_image_error"])
        if gpu.get("vram_total_mb"):
            info["vram_total_gb"] = round(float(gpu["vram_total_mb"]) / 1024.0, 1)
        if gpu.get("vram_free_mb"):
            info["vram_free_gb"] = round(float(gpu["vram_free_mb"]) / 1024.0, 1)
        if gpu.get("driver_version"):
            info["cuda_driver_version"] = int(gpu["driver_version"])
        if gpu.get("runtime_version"):
            info["cuda_runtime_version"] = int(gpu["runtime_version"])
        if isinstance(gpu.get("max_resident_blocks"), dict):
            info["max_resident_blocks"] = gpu["max_resident_blocks"]
        if host.get("ram_total_mb") and info["ram_total_gb"] <= 0:
            info["ram_total_gb"] = round(float(host["ram_total_mb"]) / 1024.0, 1)
        if host.get("ram_avail_mb") and info["ram_avail_gb"] <= 0:
            info["ram_avail_gb"] = round(float(host["ram_avail_mb"]) / 1024.0, 1)
        if host.get("os"):
            info["host_os"] = str(host["os"])
        if host.get("pin_free_bytes") is not None:
            info["host_pin_free_gb"] = round(float(host["pin_free_bytes"]) / (1024.0**3), 1)
        if "allow_pin" in host:
            info["host_allow_pin"] = bool(host.get("allow_pin"))
        if host.get("ram_budget_bytes") is not None:
            info["host_ram_budget_gb"] = round(float(host["ram_budget_bytes"]) / (1024.0**3), 1)
        if isinstance(host.get("env"), dict):
            info["host_env_overrides"] = dict(host["env"])
        assets_block = data.get("assets") or {}
        if isinstance(assets_block, dict) and isinstance(assets_block.get("presets"), list):
            info["presets"] = [str(x) for x in assets_block["presets"] if str(x).strip()]
        spill_block = data.get("spill") or {}
        if isinstance(spill_block, dict):
            if spill_block.get("dir"):
                info["spill_dir"] = str(spill_block["dir"])
            if "writable" in spill_block:
                info["spill_writable"] = bool(spill_block.get("writable"))
            if spill_block.get("free_bytes") is not None:
                info["spill_free_gb"] = round(float(spill_block["free_bytes"]) / (1024.0**3), 1)
        cache_block = data.get("cache") or {}
        if isinstance(cache_block, dict) and isinstance(cache_block.get("subdirs"), list):
            info["cache_subdirs"] = list(cache_block["subdirs"])

    cc = info["gpu_cc"]
    info["cc_supported"] = app_attr("_is_gpu_cc_supported", _is_gpu_cc_supported)(
        cc, tela_version=tela_ver, tela_caps=info["tela_caps"]
    )
    if info["kernel_image_ok"] is False:
        info["cc_supported"] = False
    info["is_blackwell"] = cc >= 120
    info["recommended_precision"] = "nvfp4" if cc >= 120 else "int4"

    total_vram = info["vram_total_gb"]
    if total_vram >= 20.0:
        info["vram_tier"] = "high"
    elif total_vram >= 11.5:
        info["vram_tier"] = "mid"
    elif total_vram > 0:
        info["vram_tier"] = "low"
    with doc_lock:
        doc_cache["ts"] = time.monotonic()
        doc_cache["models_dir"] = models_dir
        doc_cache["device"] = dev
        doc_cache["data"] = dict(info)
    return info


__all__ = [
    "REQUIRED_CU12_DLLS",
    "REQUIRED_CU13_DLLS",
    "REQUIRED_CUDA_DLLS",
    "_CLI_CAPS_CACHE",
    "_CLI_CAPS_CACHE_LOCK",
    "_DOCTOR_CACHE",
    "_DOCTOR_CACHE_LOCK",
    "_GPU_LIST_CACHE",
    "_GPU_LIST_CACHE_LOCK",
    "_device_cli_flags",
    "_find_nvidia_smi",
    "_infer_required_cuda_major",
    "_invalidate_gpu_caches",
    "_is_dir_in_windows_user_path",
    "_is_gpu_cc_supported",
    "_normalize_win_path_entry",
    "_parse_compute_cap",
    "_parse_vram_budget_gb",
    "_probe_exe_output",
    "_probe_tela_cli_capabilities",
    "_probe_tela_doctor_json",
    "_query_nvidia_smi_gpus",
    "_win_short_path",
    "add_dir_to_persistent_windows_path",
    "check_cublas_installed",
    "check_cuda_runtime_details",
    "compute_ram_budget_flags",
    "compute_tela_capabilities",
    "compute_vram_budget_flags",
    "discover_nvidia_cuda_bin_dirs",
    "enumerate_nvidia_gpus",
    "find_tool",
    "get_active_gpu_device",
    "get_cached_doctor",
    "get_host_memory_info",
    "get_host_ram_gb",
    "get_tela_version",
    "inject_nvidia_cuda_paths",
    "inspect_nvidia_driver",
    "list_windows_drives",
    "parse_semver",
    "probe_ffmpeg_capabilities",
    "refresh_windows_path",
    "resolve_effective_vram_budget_gb",
    "run_tela_doctor",
    "set_persistent_env_models",
    "tela_version_at_least",
]
