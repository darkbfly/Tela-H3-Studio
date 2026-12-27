# -*- coding: utf-8 -*-
"""FastAPI router for workspace UI, telemetry, logs, prompts, recipes, uploads, storage & gallery."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time
from typing import Any
from urllib.parse import quote, unquote
import uuid

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from studio.compilers.media_grid import validate_knots_csv
from studio.core.config_store import (
    BUILTIN_RECIPES,
    _VALID_PROMPT_KINDS,
    _prompt_short_title,
    delete_session_prompt,
    list_prompts_payload,
    load_config,
    load_saved_prompts,
    load_user_recipes,
    record_session_prompt,
    save_saved_prompts,
    save_user_recipes,
)
from studio.core.context import DEBUG_LOG_FILE, OUTPUT_DIR, STUDIO_DIR, app_attr
from studio.core.hardware_doctor import get_cached_doctor, run_tela_doctor
from studio.runtime import fmt_elapsed
from studio.schemas import (
    ComfyParseReq,
    DeleteGalleryReq,
    DetectCutsReq,
    GalleryStarReq,
    PreviewCmdReq,
    PromptItemReq,
    RevealFileReq,
    SaveAsMediaReq,
    SaveRecipeReq,
    StorageDedupReq,
)
from studio.services.auto_shutdown import AUTO_SHUTDOWN
from studio.services.comfy_llm import _parse_comfy_workflow_json
from studio.services.completion_notify import COMPLETION_NOTIFY
from studio.services.media_gallery import (
    _preview_render_plan,
    _scan_duplicate_storage,
    deduplicate_storage_service,
    delete_gallery_item,
    detect_video_cuts_service,
    generate_media_thumbnail_service,
    get_hw_telemetry,
    get_studio_status,
    list_gallery_items,
    toggle_gallery_star_service,
    upload_media_file,
    upscale_source_file,
)

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
def index_page() -> FileResponse:
    return FileResponse(Path(app_attr("STUDIO_DIR", STUDIO_DIR)) / "static" / "index.html")


@router.get("/favicon.ico", include_in_schema=False)
def favicon_ico() -> FileResponse:
    return FileResponse(Path(app_attr("STUDIO_DIR", STUDIO_DIR)) / "static" / "favicon.svg", media_type="image/svg+xml")


@router.get("/api/hw")
def api_hw() -> dict[str, Any]:
    return get_hw_telemetry()


@router.post("/api/video/detect-cuts")
def api_video_detect_cuts(req: DetectCutsReq) -> dict[str, Any]:
    return detect_video_cuts_service(req)


@router.get("/api/status")
def api_status() -> dict[str, Any]:
    return get_studio_status()


@router.post("/api/preview-cmd")
def api_preview_cmd(req: PreviewCmdReq) -> dict[str, Any]:
    """Single source of truth preview + L0-L6 conflict & anti-WDDM VRAM diagnostics."""
    cfg = app_attr("load_config", load_config)()
    models_dir = cfg.get("models_dir", "")
    doc = (
        app_attr("run_tela_doctor", run_tela_doctor)(models_dir)
        if req.fresh
        else app_attr("get_cached_doctor", get_cached_doctor)(models_dir, max_age=8.0)
    )
    return app_attr("_preview_render_plan", _preview_render_plan)(req, cfg, doc)


@router.get("/api/task")
def api_task_state() -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    queue_ctrl = app_attr("QUEUE_CTRL", None)
    auto_sd = app_attr("AUTO_SHUTDOWN", AUTO_SHUTDOWN)
    comp_notify = app_attr("COMPLETION_NOTIFY", COMPLETION_NOTIFY)
    fmt_fn = app_attr("fmt_elapsed", fmt_elapsed)
    elapsed_sec = tasks.elapsed_sec if tasks is not None else 0.0
    return {
        "running": tasks.running if tasks is not None else False,
        "task_type": tasks.task_type if tasks is not None else "",
        "title": tasks.title if tasks is not None else "",
        "progress_text": tasks.progress_text if tasks is not None else "",
        "elapsed_sec": elapsed_sec,
        "elapsed_text": fmt_fn(elapsed_sec) if elapsed_sec else "",
        "last_error": tasks.last_error if tasks is not None else "",
        "last_result": tasks.last_result if tasks is not None else None,
        "download_items": tasks.download_snapshot() if tasks is not None else [],
        "queue": queue_ctrl.snapshot() if queue_ctrl is not None else {},
        "auto_shutdown": auto_sd.snapshot() if auto_sd is not None else {},
        "notify": comp_notify.snapshot() if comp_notify is not None else {},
    }


@router.post("/api/task/cancel")
def api_task_cancel() -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    if tasks is not None:
        tasks.cancel()
    return {"ok": True}


@router.get("/api/logs/full")
def api_logs_full() -> dict[str, Any]:
    tasks = app_attr("TASKS", None)
    with tasks.lock:
        lines = list(tasks.history)
    return {"lines": lines, "log_file": str(app_attr("DEBUG_LOG_FILE", DEBUG_LOG_FILE))}


@router.get("/api/logs/stream")
async def api_logs_stream() -> StreamingResponse:
    tasks = app_attr("TASKS", None)
    q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=500)
    with tasks.lock:
        hist_slice = list(tasks.history)[-450:]
        hud_lines_snap = list(tasks.hud_lines)
        hud_status_snap = tasks.hud_status
    for old_line in hist_slice:
        try:
            q.put_nowait({"line": old_line})
        except queue.Full:
            break
    if hud_lines_snap:
        try:
            q.put_nowait({"hud_lines": hud_lines_snap})
        except queue.Full:
            pass
    if hud_status_snap:
        try:
            q.put_nowait({"hud_status": hud_status_snap})
        except queue.Full:
            pass
    auto_sd = app_attr("AUTO_SHUTDOWN", AUTO_SHUTDOWN)
    if auto_sd is not None:
        try:
            q.put_nowait({"auto_shutdown_updated": True, "auto_shutdown": auto_sd.snapshot()})
        except queue.Full:
            pass
    tasks.subscribers.append(q)

    async def event_gen():
        try:
            while True:
                try:
                    ev = q.get_nowait()
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                except queue.Empty:
                    yield ": ping\n\n"
                    await asyncio.sleep(0.15)
        finally:
            if q in tasks.subscribers:
                tasks.subscribers.remove(q)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@router.get("/api/prompts")
def api_list_prompts(kind: str = "") -> dict[str, Any]:
    return list_prompts_payload(kind)


@router.post("/api/prompts/temp")
def api_record_temp_prompt(req: PromptItemReq) -> dict[str, Any]:
    item = record_session_prompt(req.kind, req.text)
    payload = list_prompts_payload()
    return {"ok": True, "item": item, **payload}


@router.delete("/api/prompts/temp/{prompt_id}")
def api_delete_temp_prompt(prompt_id: str) -> dict[str, Any]:
    delete_session_prompt(prompt_id)
    return {"ok": True, **list_prompts_payload()}


@router.post("/api/prompts/saved")
def api_save_prompt(req: PromptItemReq) -> dict[str, Any]:
    kind = (req.kind or "").strip().lower()
    text = (req.text or "").strip()
    if kind not in _VALID_PROMPT_KINDS:
        raise HTTPException(status_code=400, detail="无效的提示词类型")
    if not text:
        raise HTTPException(status_code=400, detail="请先输入提示词内容")
    saved = load_saved_prompts()
    now_str = datetime.datetime.now().strftime("%m-%d %H:%M")
    existing = next((p for p in saved if p["kind"] == kind and p["text"] == text), None)
    if existing:
        if req.title.strip():
            existing["title"] = req.title.strip()[:48]
        existing["saved_at"] = now_str
        saved = [existing] + [p for p in saved if p["id"] != existing["id"]]
        entry = existing
    else:
        entry = {
            "id": f"prm_{int(time.time() * 1000)}_{uuid.uuid4().hex[:4]}",
            "kind": kind,
            "title": (req.title or "").strip()[:48] or _prompt_short_title(text),
            "text": text,
            "saved_at": now_str,
        }
        saved.insert(0, entry)
    save_saved_prompts(saved)
    return {"ok": True, "item": entry, **list_prompts_payload()}


@router.delete("/api/prompts/saved/{prompt_id}")
def api_delete_saved_prompt(prompt_id: str) -> dict[str, Any]:
    saved = [p for p in load_saved_prompts() if p.get("id") != prompt_id]
    save_saved_prompts(saved)
    return {"ok": True, **list_prompts_payload()}


@router.get("/api/recipes")
def api_list_recipes() -> dict[str, Any]:
    return {"recipes": BUILTIN_RECIPES + load_user_recipes()}


@router.post("/api/recipes")
def api_save_recipe(req: SaveRecipeReq) -> dict[str, Any]:
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="请填写配方名称")
    knots_raw = str(req.params.get("knots") or "").strip()
    if knots_raw:
        try:
            req.params["knots"] = validate_knots_csv(knots_raw)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    user_list = load_user_recipes()
    rid = req.id.strip() or f"custom_{int(time.time() * 1000)}"
    if any(b["id"] == rid for b in BUILTIN_RECIPES):
        rid = f"custom_{int(time.time() * 1000)}"
    target_task = str(req.target_task or "video").strip().lower()
    if target_task not in ("video", "image", "swap"):
        target_task = "video"
    try:
        rec_vram = int(req.recommended_vram_gb or 12)
    except (TypeError, ValueError):
        rec_vram = 12
    rec_vram = max(8, min(32, rec_vram))
    scene_tags = [str(t).strip()[:24] for t in (req.scene_tags or []) if str(t).strip()][:8]
    slots_payload = req.slots if isinstance(req.slots, dict) else {}
    author = str(req.author or "").strip()[:36]
    origin = str(req.origin or req.source or "custom").strip()[:24]
    required_models = [str(m).strip()[:120] for m in (req.required_models or []) if str(m).strip()][:16]
    entry = {
        "id": rid,
        "name": name,
        "builtin": False,
        "badge": req.badge.strip() or "已保存配方",
        "source": req.source or "custom",
        "author": author,
        "origin": origin,
        "required_models": required_models,
        "desc": req.desc.strip() or "用户自定义/工作流导入采样配方",
        "saved_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "schema_version": 2 if int(req.schema_version or 2) >= 2 else 1,
        "target_task": target_task,
        "recommended_vram_gb": rec_vram,
        "scene_tags": scene_tags,
        "slots": slots_payload,
        "params": req.params,
    }
    user_list = [r for r in user_list if r.get("id") != rid]
    user_list.insert(0, entry)
    save_user_recipes(user_list)
    return {"ok": True, "recipe": entry, "recipes": BUILTIN_RECIPES + user_list}


@router.delete("/api/recipes/{recipe_id}")
def api_delete_recipe(recipe_id: str) -> dict[str, Any]:
    if any(b["id"] == recipe_id for b in BUILTIN_RECIPES):
        raise HTTPException(status_code=400, detail="内置官方配方不可删除")
    user_list = load_user_recipes()
    new_list = [r for r in user_list if r.get("id") != recipe_id]
    save_user_recipes(new_list)
    return {"ok": True, "recipes": BUILTIN_RECIPES + new_list}


@router.post("/api/recipes/parse-comfy")
def api_parse_comfy_recipe(req: ComfyParseReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    doc = app_attr("run_tela_doctor", run_tela_doctor)(cfg.get("models_dir", ""))
    return app_attr("_parse_comfy_workflow_json", _parse_comfy_workflow_json)(
        req.raw_json, cfg.get("models_dir", ""), gpu_cc=doc.get("gpu_cc", 0)
    )


@router.post("/api/upload")
async def api_upload_file(file: UploadFile = File(...)) -> dict[str, Any]:
    return await upload_media_file(file)


@router.get("/api/storage/duplicates")
def api_storage_duplicates(scope: str = "all") -> dict[str, Any]:
    return app_attr("_scan_duplicate_storage", _scan_duplicate_storage)(scope)


@router.post("/api/storage/deduplicate")
def api_storage_deduplicate(req: StorageDedupReq) -> dict[str, Any]:
    return deduplicate_storage_service(req)


@router.get("/api/thumb")
def api_thumb(src: str = Query(...), w: int = Query(360), v: str = Query("")) -> FileResponse:
    return generate_media_thumbnail_service(src=src, w=w, v=v)


@router.get("/api/upscale-source")
def api_upscale_source(rel: str = Query("")) -> FileResponse:
    src = app_attr("upscale_source_file", upscale_source_file)(rel)
    return FileResponse(str(src), filename=src.name)


@router.get("/api/gallery")
def api_gallery(
    kind: str = "",
    page: int = 0,
    page_size: int = 0,
    limit: int = 0,
    starred_only: bool = False,
) -> dict[str, Any]:
    return list_gallery_items(kind=kind, page=page, page_size=page_size, limit=limit, starred_only=starred_only)


@router.post("/api/gallery/star")
def api_gallery_star(req: GalleryStarReq) -> dict[str, Any]:
    return toggle_gallery_star_service(req)


@router.post("/api/gallery/delete")
def api_gallery_delete(req: DeleteGalleryReq) -> dict[str, Any]:
    return delete_gallery_item(req)


def _resolve_output_media_file(kind: str = "", rel: str = "", url: str = "") -> Path:
    """Securely resolves a gallery/stage/history media item strictly inside OUTPUT_DIR."""
    out_dir = Path(app_attr("OUTPUT_DIR", OUTPUT_DIR)).resolve()
    raw_rel = unquote((rel or "").strip()).replace("\\", "/").lstrip("/")
    raw_url = unquote((url or "").strip().split("?", 1)[0].split("#", 1)[0])
    folder_map = {
        "image": "images",
        "images": "images",
        "video": "videos",
        "videos": "videos",
        "swap": "swaps",
        "swaps": "swaps",
        "upscale": "upscales",
        "upscales": "upscales",
        "upload": "uploads",
        "uploads": "uploads",
    }
    cand_rel = ""
    if raw_url.startswith("/outputs/"):
        cand_rel = raw_url[len("/outputs/"):].lstrip("/")
    elif raw_rel:
        k = folder_map.get((kind or "").strip().lower(), "")
        if k and not raw_rel.startswith(f"{k}/"):
            cand_rel = f"{k}/{raw_rel}"
        else:
            cand_rel = raw_rel
    if not cand_rel:
        raise HTTPException(status_code=400, detail="缺少有效的文件路径参数")
    parts = [p for p in cand_rel.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise HTTPException(status_code=400, detail="非法的文件路径")
    target = (out_dir / Path(*parts)).resolve()
    try:
        target.relative_to(out_dir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="不允许访问输出目录以外的文件") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"找不到成片文件：{target.name}")
    return target


def _pick_native_save_path(default_name: str, ext_clean: str, lang: str) -> tuple[bool, str]:
    """Opens native OS SaveFileDialog. Returns (dialog_available, selected_path)."""
    os_mod = app_attr("os", os)
    sub_mod = app_attr("subprocess", subprocess)
    shutil_mod = app_attr("shutil", shutil)
    from studio.i18n import message
    title_raw = message("另存为", lang)
    safe_name = Path((default_name or "export").strip() or "export").name
    if ext_clean and "." not in safe_name:
        safe_name = f"{safe_name}.{ext_clean}"

    if os_mod.name == "nt":
        title_ps = title_raw.replace("'", "''")
        name_ps = safe_name.replace("'", "''")
        filter_ps = f"{ext_clean.upper()} (*.{ext_clean})|*.{ext_clean}|All files (*.*)|*.*" if ext_clean else "All files (*.*)|*.*"
        ps_script = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$f = New-Object System.Windows.Forms.SaveFileDialog; "
            f"$f.Title = '{title_ps}'; "
            f"$f.FileName = '{name_ps}'; "
            f"$f.Filter = '{filter_ps}'; "
            f"$f.DefaultExt = '{ext_clean}'; "
            "$f.AddExtension = $true; "
            "$f.OverwritePrompt = $true; "
            "if ($f.ShowDialog() -eq 'OK') { [Console]::Out.Write($f.FileName) }"
        )
        try:
            proc = sub_mod.run(
                ["powershell", "-NoProfile", "-Sta", "-Command", ps_script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
            if proc.returncode != 0:
                return False, ""
            return True, (proc.stdout or "").strip()
        except Exception:
            return False, ""

    osascript = shutil_mod.which("osascript")
    if osascript:
        escaped_name = safe_name.replace('"', '\\"')
        escaped_title = title_raw.replace('"', '\\"')
        osa = f'POSIX path of (choose file name with prompt "{escaped_title}" default name "{escaped_name}")'
        try:
            proc = sub_mod.run(
                [osascript, "-e", osa],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
            )
            if proc.returncode != 0:
                if "cancel" in (proc.stderr or "").lower():
                    return True, ""
                return False, ""
            return True, (proc.stdout or "").strip()
        except Exception:
            return False, ""

    default_posix = str(Path.home() / safe_name)
    for tool_name, args_tail in (
        ("zenity", ["--file-selection", "--save", "--confirm-overwrite", f"--filename={safe_name}", f"--title={title_raw}"]),
        ("kdialog", ["--getsavefilename", default_posix, "--title", title_raw]),
        ("yad", ["--file", "--save", "--confirm-overwrite", f"--filename={safe_name}", f"--title={title_raw}"]),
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
                timeout=180,
            )
            return True, (proc.stdout or "").strip() if proc.returncode == 0 else ""
        except Exception:
            continue
    return False, ""


@router.get("/api/media/download")
def api_media_download(kind: str = "", rel: str = "", url: str = "") -> FileResponse:
    src = _resolve_output_media_file(kind=kind, rel=rel, url=url)
    return FileResponse(str(src), filename=src.name, content_disposition_type="attachment")


@router.post("/api/media/save-as")
def api_media_save_as(req: SaveAsMediaReq, request: Request) -> dict[str, Any]:
    from studio.i18n import request_language
    src = _resolve_output_media_file(kind=req.kind, rel=req.rel, url=req.url)
    ext_clean = src.suffix.lstrip(".").lower()
    default_name = Path((req.default_name or src.name).strip() or src.name).name
    if ext_clean and "." not in default_name:
        default_name = f"{default_name}.{ext_clean}"
    lang = request_language(request.headers.get("accept-language", ""))
    client_host = (request.client.host if request.client else "").strip().lower()
    qs = f"kind={quote(req.kind)}&rel={quote(req.rel)}&url={quote(req.url)}"
    if client_host not in ("", "127.0.0.1", "::1", "localhost", "testclient"):
        return {
            "ok": False,
            "fallback_download": True,
            "download_url": f"/api/media/download?{qs}",
            "name": src.name,
        }
    dialog_ok, dest_raw = _pick_native_save_path(default_name, ext_clean, lang)
    if not dialog_ok:
        return {
            "ok": False,
            "fallback_download": True,
            "download_url": f"/api/media/download?{qs}",
            "name": src.name,
        }
    if not dest_raw:
        return {"ok": True, "canceled": True, "path": "", "name": src.name}
    dest = Path(dest_raw)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.resolve() != src.resolve():
            shutil.copy2(src, dest)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"保存文件失败：{exc}") from exc
    return {"ok": True, "canceled": False, "path": str(dest), "name": dest.name}


@router.post("/api/media/reveal")
def api_media_reveal(req: RevealFileReq) -> dict[str, Any]:
    os_mod = app_attr("os", os)
    sub_mod = app_attr("subprocess", subprocess)
    shutil_mod = app_attr("shutil", shutil)
    src = _resolve_output_media_file(kind=req.kind, rel=req.rel, url=req.url)
    if os_mod.name == "nt":
        sub_mod.Popen(["explorer", f"/select,{src}"])
    elif shutil_mod.which("open"):
        sub_mod.Popen(["open", "-R", str(src)], start_new_session=True)
    else:
        opener = shutil_mod.which("xdg-open")
        if opener:
            try:
                sub_mod.Popen([opener, str(src.parent)], start_new_session=True)
            except Exception:
                pass
    return {"ok": True, "path": str(src), "dir": str(src.parent)}


@router.post("/api/open-folder")
def api_open_folder() -> dict[str, Any]:
    os_mod = app_attr("os", os)
    sub_mod = app_attr("subprocess", subprocess)
    shutil_mod = app_attr("shutil", shutil)
    out_dir = Path(app_attr("OUTPUT_DIR", OUTPUT_DIR))
    out_dir.mkdir(parents=True, exist_ok=True)
    if os_mod.name == "nt":
        sub_mod.Popen(["explorer", str(out_dir)])
    else:
        opener = shutil_mod.which("xdg-open") or shutil_mod.which("open")
        if opener:
            try:
                sub_mod.Popen([opener, str(out_dir)], start_new_session=True)
            except Exception:
                pass
    return {"ok": True, "path": str(out_dir)}


# ---------------- Workflow Draft Inbox (Prefill Without Enqueue) ----------------

_WORKFLOW_DRAFT_LOCK = threading.Lock()
_WORKFLOW_DRAFTS: list[dict[str, Any]] = []
_WORKFLOW_DRAFT_SEQ = 0
_WORKFLOW_DRAFT_MAX_PENDING = 20
_VALID_DRAFT_MODES = frozenset({"video_fl2va", "video_multiref", "image"})


class WorkflowDraftMedia(BaseModel):
    path: str = ""
    url: str = ""
    thumb_url: str = ""
    orig_name: str = ""
    media_type: str = "image"
    meta: dict[str, Any] | None = None


class WorkflowDraftReq(BaseModel):
    source: str = "external"
    mode: str = "video_fl2va"
    prompt: str = ""
    recipe_id: str = ""
    recipe_name: str = ""
    aspect: str = ""
    seconds: float | None = None
    keep_raw: bool = True
    media: WorkflowDraftMedia | None = None
    title: str = ""


def clear_workflow_drafts() -> None:
    """Clear in-memory pending workflow drafts (primarily for tests)."""
    global _WORKFLOW_DRAFT_SEQ
    with _WORKFLOW_DRAFT_LOCK:
        _WORKFLOW_DRAFTS.clear()
        _WORKFLOW_DRAFT_SEQ = 0


@router.post("/api/workflow/draft")
def api_create_workflow_draft(req: WorkflowDraftReq) -> dict[str, Any]:
    """Store a workflow draft for the open UI to prefill without enqueuing execution."""
    global _WORKFLOW_DRAFT_SEQ
    prompt = (req.prompt or "").strip()
    media_dict = req.media.model_dump() if req.media is not None else None
    has_media = bool(media_dict and (media_dict.get("path") or media_dict.get("url")))
    if not prompt and not has_media:
        raise HTTPException(status_code=400, detail="提示词与素材不能同时为空")

    mode_norm = (req.mode or "").strip().lower()
    if mode_norm not in _VALID_DRAFT_MODES:
        mode_norm = "video_fl2va"

    seconds_val: float | None = None
    if req.seconds is not None:
        seconds_val = max(0.5, min(600.0, float(req.seconds)))

    with _WORKFLOW_DRAFT_LOCK:
        _WORKFLOW_DRAFT_SEQ += 1
        draft: dict[str, Any] = {
            "id": _WORKFLOW_DRAFT_SEQ,
            "source": (req.source or "external").strip()[:64],
            "mode": mode_norm,
            "prompt": prompt,
            "recipe_id": (req.recipe_id or "").strip(),
            "recipe_name": (req.recipe_name or "").strip(),
            "aspect": (req.aspect or "").strip(),
            "seconds": seconds_val,
            "keep_raw": bool(req.keep_raw),
            "title": (req.title or "").strip()[:120],
            "media": media_dict if has_media else None,
            "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        }
        _WORKFLOW_DRAFTS.append(draft)
        if len(_WORKFLOW_DRAFTS) > _WORKFLOW_DRAFT_MAX_PENDING:
            del _WORKFLOW_DRAFTS[:-_WORKFLOW_DRAFT_MAX_PENDING]
        pending_count = len(_WORKFLOW_DRAFTS)
        latest_id = _WORKFLOW_DRAFT_SEQ

    return {
        "ok": True,
        "draft": draft,
        "draft_id": draft["id"],
        "latest_id": latest_id,
        "pending_count": pending_count,
    }


@router.get("/api/workflow/drafts")
def api_list_workflow_drafts(since_id: int = Query(0, ge=0)) -> dict[str, Any]:
    with _WORKFLOW_DRAFT_LOCK:
        items = [d for d in _WORKFLOW_DRAFTS if int(d.get("id", 0)) > since_id]
        latest_id = _WORKFLOW_DRAFT_SEQ
        pending_count = len(_WORKFLOW_DRAFTS)
    return {
        "ok": True,
        "drafts": items,
        "latest_id": latest_id,
        "pending_count": pending_count,
    }


@router.post("/api/workflow/drafts/{draft_id}/ack")
def api_ack_workflow_draft(draft_id: int) -> dict[str, Any]:
    removed = False
    with _WORKFLOW_DRAFT_LOCK:
        for i, d in enumerate(_WORKFLOW_DRAFTS):
            if int(d.get("id", 0)) == draft_id:
                del _WORKFLOW_DRAFTS[i]
                removed = True
                break
        pending_count = len(_WORKFLOW_DRAFTS)
    return {
        "ok": True,
        "draft_id": draft_id,
        "removed": removed,
        "pending_count": pending_count,
    }


__all__ = [
    "api_ack_workflow_draft",
    "api_create_workflow_draft",
    "api_delete_recipe",
    "api_delete_saved_prompt",
    "api_delete_temp_prompt",
    "api_gallery",
    "api_gallery_delete",
    "api_gallery_star",
    "api_hw",
    "api_list_prompts",
    "api_list_recipes",
    "api_list_workflow_drafts",
    "api_logs_full",
    "api_logs_stream",
    "api_media_download",
    "api_media_reveal",
    "api_media_save_as",
    "api_open_folder",
    "api_parse_comfy_recipe",
    "api_preview_cmd",
    "api_record_temp_prompt",
    "api_save_prompt",
    "api_save_recipe",
    "api_status",
    "api_storage_deduplicate",
    "api_storage_duplicates",
    "api_task_cancel",
    "api_task_state",
    "api_thumb",
    "api_upload_file",
    "api_upscale_source",
    "api_video_detect_cuts",
    "clear_workflow_drafts",
    "favicon_ico",
    "index_page",
    "router",
]
