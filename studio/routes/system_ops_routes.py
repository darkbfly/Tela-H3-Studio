# -*- coding: utf-8 -*-
"""FastAPI router for directory setup, settings, self-updater, env fixers, downloads, quantize, RefMod & MCP."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from studio.core.config_store import load_config, save_config
from studio.core.context import ROOT_DIR, app_attr
from studio.core.integrity_guard import clear_integrity_cache, verify_studio_integrity
from studio.i18n import message, request_language
from studio.mcp_server import DEFAULT_MCP_PORT, configure_lan_firewall_rule, generate_mcp_token
from studio.schemas import (
    ComfySetupReq,
    DeleteRefModReq,
    DownloadBundleReq,
    DownloadReq,
    IntegrityVerifyReq,
    McpConfigReq,
    McpFirewallReq,
    NewbieSetupReq,
    NotifyTestReq,
    QuantizeReq,
    RefModBuildReq,
    SettingsReq,
    UpdatePrepareReq,
    UpdateRollbackReq,
    UpdateSkipReq,
)
from studio.services.completion_notify import send_test_notification
from studio.services.tela_server import TELA_SERVE
from studio.services.model_env_ops import (
    _build_mcp_status,
    _delete_refmod_file,
    _worker_fix_all_env,
    _worker_fix_cublas,
    _worker_fix_ffmpeg,
    check_update_service,
    get_update_status_service,
    mcp_config_service,
    prepare_studio_update_service,
    restart_studio_update_service,
    rollback_studio_update_service,
    save_settings_service,
    scan_model_directory_service,
    setup_comfyui_service,
    setup_newbie_service,
    start_build_refmod_service,
    start_download_bundle_service,
    start_download_models_service,
    start_quantize_service,
)
from studio.updater import mark_last_result_seen

router = APIRouter()


@router.post("/api/pick-folder")
def api_pick_folder(request: Request) -> dict[str, str]:
    os_mod = app_attr("os", os)
    sub_mod = app_attr("subprocess", subprocess)
    shutil_mod = app_attr("shutil", shutil)
    title_raw = message("请选择文件夹", request_language(request.headers.get("accept-language", "")))
    if os_mod.name != "nt":
        for tool_name, args_tail in (
            ("zenity", ["--file-selection", "--directory", f"--title={title_raw}"]),
            ("kdialog", ["--getexistingdirectory", str(Path.home()), "--title", title_raw]),
            ("yad", ["--file", "--directory", f"--title={title_raw}"]),
        ):
            exe = shutil_mod.which(tool_name)
            if not exe:
                continue
            try:
                proc = sub_mod.run(
                    [exe, *args_tail],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=120,
                )
                return {"path": (proc.stdout or "").strip() if proc.returncode == 0 else ""}
            except Exception:
                continue
        return {"path": ""}
    title = title_raw.replace("'", "''")
    ps_script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
        f"$f.Description = '{title}'; "
        "$f.ShowNewFolderButton = $true; "
        "if ($f.ShowDialog() -eq 'OK') { [Console]::Out.Write($f.SelectedPath) }"
    )
    try:
        proc = sub_mod.run(
            ["powershell", "-NoProfile", "-Sta", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        return {"path": (proc.stdout or "").strip()}
    except Exception:
        return {"path": ""}


@router.post("/api/scan-model-directory")
def api_scan_model_directory(req: ComfySetupReq) -> dict[str, Any]:
    return scan_model_directory_service(req)


@router.post("/api/setup-comfyui")
def api_setup_comfyui(req: ComfySetupReq) -> dict[str, Any]:
    return setup_comfyui_service(req)


@router.post("/api/setup-newbie")
def api_setup_newbie(req: NewbieSetupReq) -> dict[str, Any]:
    return setup_newbie_service(req)


@router.post("/api/settings")
def api_save_settings(req: SettingsReq) -> dict[str, Any]:
    return save_settings_service(req)


@router.post("/api/notify/test")
def api_notify_test(kind: str = "", req: NotifyTestReq | None = None) -> dict[str, Any]:
    eff_kind = (kind or (req.kind if req is not None else "") or "both").strip().lower()
    return send_test_notification(kind=eff_kind)


@router.get("/api/update/status")
def api_update_status() -> dict[str, Any]:
    return get_update_status_service()


@router.get("/api/update/check")
def api_update_check(force: bool = False) -> dict[str, Any]:
    return check_update_service(force=force)


@router.post("/api/update/prepare")
def api_update_prepare(req: UpdatePrepareReq | None = None) -> dict[str, Any]:
    return prepare_studio_update_service(req)


@router.post("/api/update/rollback")
def api_update_rollback(req: UpdateRollbackReq) -> dict[str, Any]:
    return rollback_studio_update_service(req)


@router.post("/api/update/restart")
def api_update_restart() -> dict[str, Any]:
    return restart_studio_update_service()


@router.post("/api/update/skip")
def api_update_skip(req: UpdateSkipReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    cfg["skipped_update_version"] = (req.version or "").strip().lstrip("vV")[:32]
    app_attr("save_config", save_config)(cfg)
    return {"ok": True, "skipped_update_version": cfg["skipped_update_version"]}


@router.post("/api/update/ack-result")
def api_update_ack_result() -> dict[str, Any]:
    root_dir = Path(app_attr("ROOT_DIR", ROOT_DIR))
    mark_last_result_seen(root_dir)
    return {"ok": True}


@router.post("/api/fix-cublas")
def api_fix_cublas() -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    tasks.start_task("env_fix", "自动补齐 CUDA 运行库", app_attr("_worker_fix_cublas", _worker_fix_cublas))
    return {"ok": True}


@router.post("/api/fix-ffmpeg")
def api_fix_ffmpeg(force: bool = Query(default=False)) -> dict[str, Any]:
    title = "升级最新完整版 FFmpeg 并写入 PATH" if force else "自动配置完整版 FFmpeg 与 PATH"
    tasks = app_attr("TASKS", None)
    fix_fn = app_attr("_worker_fix_ffmpeg", _worker_fix_ffmpeg)
    tasks.start_task("env_fix", title, lambda: fix_fn(force_upgrade=force))
    return {"ok": True}


@router.post("/api/fix-all-env")
def api_fix_all_env() -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    tasks.start_task("env_fix", "一键自动补齐 CUDA 12 运行库与 FFmpeg", app_attr("_worker_fix_all_env", _worker_fix_all_env))
    return {"ok": True}


@router.post("/api/download-models")
def api_download_models(req: DownloadReq) -> dict[str, Any]:
    return start_download_models_service(req)


@router.post("/api/download-bundle")
def api_download_bundle(req: DownloadBundleReq) -> dict[str, Any]:
    return start_download_bundle_service(req)


@router.post("/api/quantize")
@router.post("/api/quantize-int4")
def api_quantize(req: QuantizeReq) -> dict[str, Any]:
    return start_quantize_service(req)


@router.post("/api/refmod")
def api_build_refmod(req: RefModBuildReq) -> dict[str, Any]:
    return start_build_refmod_service(req)


@router.delete("/api/refmods/{refmod_name}")
def api_delete_refmod(refmod_name: str) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    return app_attr("_delete_refmod_file", _delete_refmod_file)(refmod_name, cfg)


@router.post("/api/refmods/delete")
def api_delete_refmod_post(req: DeleteRefModReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    return app_attr("_delete_refmod_file", _delete_refmod_file)(req.name, cfg)


@router.get("/api/mcp/status")
def api_mcp_status() -> dict[str, Any]:
    return app_attr("_build_mcp_status", _build_mcp_status)()


@router.post("/api/mcp/config")
def api_mcp_config(req: McpConfigReq) -> dict[str, Any]:
    return mcp_config_service(req)


@router.post("/api/mcp/rotate-token")
def api_mcp_rotate_token() -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    new_token = generate_mcp_token()
    cfg["mcp_lan_token"] = new_token
    app_attr("save_config", save_config)(cfg)
    mcp_srv = app_attr("MCP_SERVER", None)
    if mcp_srv is not None:
        mcp_srv.update_token(new_token)
    return {"ok": True, "mcp": app_attr("_build_mcp_status", _build_mcp_status)(cfg)}


@router.post("/api/mcp/firewall")
def api_mcp_firewall(req: McpFirewallReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    port = int(req.port if req.port is not None else (cfg.get("mcp_lan_port") or DEFAULT_MCP_PORT))
    res = configure_lan_firewall_rule(port, enable=bool(req.enable))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("message") or "配置防火墙失败")
    return res


@router.get("/api/integrity/status")
def api_integrity_status() -> dict[str, Any]:
    return app_attr("verify_studio_integrity", verify_studio_integrity)(trigger="status")


@router.get("/api/tela-serve/status")
def api_tela_serve_status() -> dict[str, Any]:
    return TELA_SERVE.status()


@router.post("/api/tela-serve/start")
def api_tela_serve_start() -> dict[str, Any]:
    try:
        st = TELA_SERVE.ensure_started()
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"ok": True, "serve": st}


@router.post("/api/tela-serve/stop")
def api_tela_serve_stop() -> dict[str, Any]:
    st = TELA_SERVE.stop()
    return {"ok": True, "serve": st}


@router.post("/api/system/exit")
def api_system_exit() -> dict[str, Any]:
    """Stops tela serve / orphaned tela listeners & MCP, then exits the Studio backend."""
    cleaned_pids: list[int] = []
    try:
        TELA_SERVE.stop()
    except Exception:
        pass
    try:
        cfg = app_attr("load_config", load_config)()
        port = int(cfg.get("tela_serve_port") or 8765)
        cleaned_pids = TELA_SERVE._cleanup_stale_serve_listeners(port)
    except Exception:
        pass
    mcp_srv = app_attr("MCP_SERVER", None)
    if mcp_srv is not None:
        try:
            mcp_srv.stop()
        except Exception:
            pass

    def _shutdown_later() -> None:
        time.sleep(0.25)
        srv = app_attr("_UVICORN_SERVER", None)
        if srv is not None:
            srv.should_exit = True
        time.sleep(2.5)
        os._exit(0)

    threading.Thread(target=_shutdown_later, name="studio-exit", daemon=True).start()
    return {"ok": True, "cleaned_pids": cleaned_pids}


@router.post("/api/integrity/verify")
def api_integrity_verify(req: IntegrityVerifyReq | None = None) -> dict[str, Any]:
    app_attr("clear_integrity_cache", clear_integrity_cache)()
    force = bool(req.force_remote) if req is not None else False
    mirror = str(req.mirror or "").strip() if req is not None else ""
    return app_attr("verify_studio_integrity", verify_studio_integrity)(
        trigger="manual",
        force_remote=force,
        update_mirror=mirror,
    )


__all__ = [
    "api_build_refmod",
    "api_delete_refmod",
    "api_delete_refmod_post",
    "api_download_bundle",
    "api_download_models",
    "api_fix_all_env",
    "api_fix_cublas",
    "api_fix_ffmpeg",
    "api_integrity_status",
    "api_system_exit",
    "api_integrity_verify",
    "api_mcp_config",
    "api_mcp_firewall",
    "api_mcp_rotate_token",
    "api_mcp_status",
    "api_notify_test",
    "api_pick_folder",
    "api_quantize",
    "api_save_settings",
    "api_scan_model_directory",
    "api_setup_comfyui",
    "api_setup_newbie",
    "api_tela_serve_start",
    "api_tela_serve_status",
    "api_tela_serve_stop",
    "api_update_ack_result",
    "api_update_check",
    "api_update_prepare",
    "api_update_restart",
    "api_update_rollback",
    "api_update_skip",
    "api_update_status",
    "router",
]
