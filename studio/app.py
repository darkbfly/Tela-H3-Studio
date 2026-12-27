# -*- coding: utf-8 -*-
"""Tela Studio v0.5.9 — Visual Workbench & Production Backend for sfumato-ai/tela."""

from __future__ import annotations

import asyncio, base64, ctypes, datetime, hashlib, importlib, io, json, math, mimetypes, os, queue
import re, secrets, shlex, shutil, site, socket, struct, subprocess, sys, tempfile, threading
import time, traceback, uuid, webbrowser, zipfile
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_REPO_ROOT = str(Path(__file__).resolve().parents[1])
if os.path.normcase(_REPO_ROOT) not in {os.path.normcase(p) for p in sys.path if p}:
    sys.path.insert(0, _REPO_ROOT)

if __name__ == "__main__":
    sys.modules["studio.app"] = sys.modules[__name__]

from fastapi import Body, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import requests

STUDIO_VERSION = "0.5.9"
RECOMMENDED_TELA_VERSION = "0.5.1"
BEST_TELA_VERSION = "0.5.26"
os.environ.setdefault("CUDA_DEVICE_ORDER", "PCI_BUS_ID")

from studio.i18n import message, request_language
from studio.h3_prompt_skill import (
    H3_MAX_TOKENS, H3_TEMPERATURE, H3SkillError, H3SkillRoute,
    build_h3_repair_instruction, build_h3_system_prompt,
    resolve_h3_skill_route, validate_h3_prompt_output,
)
from studio.model_registry import (
    MODEL_CATALOG, _read_safetensors_header, build_bundle_model_ids,
    flatten_subfolders_with_hardlinks, inspect_controlnet_header, inspect_dial_header,
    inspect_latent_upscaler_header, inspect_safetensors_header, inspect_text_encoder_header,
    resolve_model_cli_spec, scan_models_directory,
)
from studio.updater import (
    BACKUP_NAME_RE, GITHUB_RELEASES_URL, TELA_RELEASES_URL, UPDATE_RESTART_EXIT_CODE,
    apply_pending_update, check_remote_release, create_backup, download_release_archive,
    evaluate_tela_compatibility, get_update_paths, is_git_repo, list_backups,
    load_cached_check, mark_last_result_seen, normalize_update_mirror, read_last_result,
    save_cached_check, stage_archive_for_apply, validate_update_archive,
)
from studio.task_queue import (
    BatchQueueController, KIND_TO_FOLDER, TaskHistoryStore,
    expand_batch_seeds, extract_video_last_frame, outputs_url, resolve_out_path,
)
from studio.mcp_server import (
    DEFAULT_MCP_PORT, McpBridge, McpServerManager,
    configure_lan_firewall_rule, generate_mcp_token, resolve_opaque_media_id,
)
from studio.core import *  # noqa: F403
from studio.core import context as _core_context
from studio.core.context import (
    _EXIT_CODE_OVERRIDE, _SEG_TMP_RE, _UVICORN_SERVER,
    _configure_utf8_stdio, _decode_text_bytes, _read_text_utf8_or_gbk,
    register_runtime_singletons,
)
from studio.core.config_store import (
    _CONFIG_IO_LOCK, _MAX_SAVED_PROMPTS, _MAX_SESSION_PROMPTS_PER_KIND, _SESSION_PROMPTS,
    _SESSION_PROMPTS_LOCK, _VALID_PROMPT_KINDS, _atomic_write_json, _fallback_model_roots,
    _norm_model_dir_key, _normalize_extra_models_dirs, _normalize_gpu_limit,
    _normalize_model_download_source, _normalize_ram_budget_mode, _normalize_text_quant,
    _normalize_video_codec, _normalize_video_preset,
    _normalize_vram_budget_mode, _normalize_vram_policy, _prompt_short_title,
    _resolve_comfy_models_dir, _safe_float, _safe_int, _tela_runtime_env, delete_session_prompt,
)
from studio.core.hardware_doctor import (
    _CLI_CAPS_CACHE, _CLI_CAPS_CACHE_LOCK, _DOCTOR_CACHE, _DOCTOR_CACHE_LOCK,
    _GPU_LIST_CACHE, _GPU_LIST_CACHE_LOCK, _device_cli_flags, _find_nvidia_smi,
    _infer_required_cuda_major, _invalidate_gpu_caches, _is_dir_in_windows_user_path,
    _is_gpu_cc_supported, _normalize_win_path_entry, _parse_compute_cap, _parse_vram_budget_gb,
    _probe_exe_output, _probe_tela_cli_capabilities, _probe_tela_doctor_json,
    _query_nvidia_smi_gpus, _win_short_path,
)
from studio.schemas import *  # noqa: F403
from studio.runtime import *  # noqa: F403
from studio.compilers import *  # noqa: F403
from studio.services import *  # noqa: F403
from studio.routes import *  # noqa: F403

DEFAULT_CONTEXT.ensure_runtime_dirs()
_startup_cfg = load_config()
if _startup_cfg.get("tela_bin_dir"):
    _core_context.apply_tela_bin_dir(_startup_cfg.get("tela_bin_dir", ""))

# ==============================================================================
# Global Task Runner, Queue Controller, MCP Server & FastAPI App Factory
# ==============================================================================
TASKS = TaskManager()
TASK_HISTORY = TaskHistoryStore(TASK_HISTORY_FILE, max_items=500)
QUEUE_CTRL = BatchQueueController(
    history_store=TASK_HISTORY,
    run_render_item=TASKS.run_queued_render,
    on_queue_change=_broadcast_queue_change,
    max_remote_pending=20,
)
MCP_SERVER = McpServerManager()
register_runtime_singletons(
    TASKS=TASKS,
    TASK_HISTORY=TASK_HISTORY,
    QUEUE_CTRL=QUEUE_CTRL,
    MCP_SERVER=MCP_SERVER,
)
app = FastAPI(title="Tela Studio", version=STUDIO_VERSION)
app.mount("/outputs", StaticFiles(directory=str(OUTPUT_DIR)), name="outputs")
mimetypes.init()
for _ext, _mime in (
    (".js", "text/javascript"),
    (".mjs", "text/javascript"),
    (".css", "text/css"),
    (".svg", "image/svg+xml"),
    (".png", "image/png"),
    (".jpg", "image/jpeg"),
    (".jpeg", "image/jpeg"),
    (".webp", "image/webp"),
    (".json", "application/json"),
    (".wav", "audio/wav"),
):
    mimetypes.add_type(_mime, _ext, strict=True)
app.mount("/static", StaticFiles(directory=str(STUDIO_DIR / "static")), name="static")


@app.middleware("http")
async def _static_no_cache_middleware(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/static/") and response.status_code == 200:
        low_path = path.lower()
        if low_path.endswith((".js", ".mjs")):
            response.headers["content-type"] = "text/javascript; charset=utf-8"
        elif low_path.endswith(".css"):
            response.headers["content-type"] = "text/css; charset=utf-8"
    if (
        (path == "/" or path.startswith("/static/") or (path.startswith("/api/") and path != "/api/logs/stream"))
        and "Cache-Control" not in response.headers
    ):
        response.headers["Cache-Control"] = "no-cache"
    return response


app.include_router(workspace_router)
app.include_router(generation_router)
app.include_router(system_ops_router)
app.include_router(canvas_router)


# ==============================================================================
# Standalone Window Launcher & Entrypoint
# ==============================================================================
def _find_free_port(preferred: int = 17860) -> int:
    for port in range(preferred, preferred + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return preferred


def _resolve_listen_port() -> int:
    raw = (os.environ.get("TELA_PORT") or "").strip()
    if raw.isdigit():
        pinned = int(raw)
        if 1024 <= pinned <= 65535:
            # During supervised restart, wait briefly for the previous worker socket to close
            deadline = time.monotonic() + 3.5
            while time.monotonic() < deadline:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    try:
                        s.bind(("127.0.0.1", pinned))
                        return pinned
                    except OSError:
                        pass
                time.sleep(0.15)
            return _find_free_port(pinned)
    return _find_free_port(17860)


def _open_app_window(url: str) -> None:
    time.sleep(1.2)
    if os.name == "nt":
        browser_candidates = [
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / r"Microsoft\Edge\Application\msedge.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Microsoft\Edge\Application\msedge.exe",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / r"Google\Chrome\Application\chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe",
        ]
        for b in browser_candidates:
            if b.is_file():
                try:
                    subprocess.Popen([str(b), f"--app={url}", "--window-size=1400,920"])
                    return
                except Exception:
                    pass
    webbrowser.open(url)


def _auto_canvas_patch_worker() -> None:
    """Background check after startup: reinstall the latest canvas patch if the
    bundled copy was rolled back by a Studio self-update. Skipped silently when
    offline, up to date, or explicitly disabled via TELA_DISABLE_AUTO_PATCH=1."""
    if os.environ.get("TELA_DISABLE_AUTO_PATCH") == "1":
        return
    time.sleep(4)
    try:
        from studio.canvas_patch_updater import auto_update_on_startup
        auto_update_on_startup()
    except Exception:
        pass


_CONSOLE_CTRL_HANDLER_REF: Any = None


def _cleanup_runtime_services(cfg: dict[str, Any] | None = None) -> None:
    try:
        MCP_SERVER.stop()
    except Exception:
        pass
    try:
        TELA_SERVE.stop()
    except Exception:
        pass
    try:
        c = cfg if isinstance(cfg, dict) else load_config()
        serve_port = int(c.get("tela_serve_port") or 8765)
        TELA_SERVE._cleanup_stale_serve_listeners(serve_port)
    except Exception:
        pass


def _install_windows_console_close_handler(cfg: dict[str, Any]) -> None:
    global _CONSOLE_CTRL_HANDLER_REF
    if os.name != "nt":
        return
    try:
        import ctypes

        HandlerRoutine = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

        def _handler(ctrl_type: int) -> int:
            # 0=CTRL_C, 1=CTRL_BREAK, 2=CTRL_CLOSE, 5=CTRL_LOGOFF, 6=CTRL_SHUTDOWN
            if ctrl_type in (0, 1, 2, 5, 6):
                _cleanup_runtime_services(cfg)
                srv = _UVICORN_SERVER or _core_context._UVICORN_SERVER
                if srv is not None and ctrl_type in (2, 5, 6):
                    srv.should_exit = True
                return 0
            return 0

        cb = HandlerRoutine(_handler)
        if ctypes.windll.kernel32.SetConsoleCtrlHandler(cb, True):
            _CONSOLE_CTRL_HANDLER_REF = cb
    except Exception:
        pass


def main() -> None:
    global _UVICORN_SERVER
    import uvicorn

    _configure_utf8_stdio()
    port = _resolve_listen_port()
    url = f"http://127.0.0.1:{port}"
    cfg = load_config()
    mcp_st = _sync_mcp_server_from_config(cfg) if cfg.get("mcp_lan_enabled") else None
    if cfg.get("tela_serve_enabled"):
        def _autostart_tela_serve() -> None:
            try:
                from studio.services.tela_server import TELA_SERVE
                TELA_SERVE.ensure_started(cfg)
            except Exception as exc:
                print(f"  [tela serve] 自动启动失败: {exc}")
        threading.Thread(target=_autostart_tela_serve, daemon=True).start()
    integrity_st = verify_studio_integrity(trigger="startup")
    banner_1, banner_2 = format_anti_resale_banner_lines()
    print("\n========================================================")
    print(f"  Tela Studio v{STUDIO_VERSION} {message('console.started')} / {message('console.started', 'en')}: {url}")
    print(banner_1)
    print(banner_2)
    if not integrity_st.get("ok"):
        print(f"  [INTEGRITY WARNING] {integrity_st.get('alarm_message')}")
    if mcp_st and mcp_st.get("running"):
        for lu in (mcp_st.get("lan_urls") or [mcp_st.get("local_url")]):
            print(f"  [LAN MCP] {lu} (Bearer Token Auth)")
    print(f"  ({message('console.keep_open')} / {message('console.keep_open', 'en')})")
    print("========================================================\n")
    if os.environ.get("TELA_NO_BROWSER") != "1":
        threading.Thread(target=_open_app_window, args=(url,), daemon=True).start()
    threading.Thread(target=_auto_canvas_patch_worker, daemon=True).start()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    _core_context._UVICORN_SERVER = server
    _UVICORN_SERVER = server
    _install_windows_console_close_handler(cfg)
    try:
        server.run()
    finally:
        _cleanup_runtime_services(cfg)
    exit_code = _EXIT_CODE_OVERRIDE or _core_context._EXIT_CODE_OVERRIDE
    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
