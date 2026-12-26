"""FastAPI server for the Auto-Prompt local Web workbench."""

from __future__ import annotations

from collections import OrderedDict
import io
import os
from pathlib import Path
import subprocess
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel

from .config import APP_ROOT, ConfigStore
from .project_store import IMAGE_EXTENSIONS, ProjectStore
from .queue_manager import QueueManager
from .strata_client import StrataClient, StrataError


STATIC_DIR = APP_ROOT / "static"


class LoadProjectRequest(BaseModel):
    input_dir: str
    custom_output_dir: str = ""


class UpdateItemRequest(BaseModel):
    custom_prompt: str | None = None
    optimized_prompts: list[str] | None = None
    locked: bool | None = None
    prompt_en: str | None = None
    prompt_zh: str | None = None


class UpdateVariantRequest(BaseModel):
    optimized_user_prompt: str | None = None
    prompt_en: str | None = None
    prompt_zh: str | None = None


class SystemPromptRequest(BaseModel):
    content: str


class NamedSystemPromptRequest(BaseModel):
    name: str
    content: str


class BatchQueueRequest(BaseModel):
    mode: str = "pending"  # "pending" | "selected" | "all"
    filenames: list[str] = []
    skip_locked: bool = True


class SingleQueueRequest(BaseModel):
    filename: str
    action: str = "generate"  # "generate" | "optimize_only" | "refine"
    instruction: str = ""
    variant_id: str = ""
    use_existing_optimized: bool = False


class PickFolderRequest(BaseModel):
    initial_dir: str = ""


def _pick_folder_windows(initial_dir: str = "") -> str:
    """Open native Windows FolderBrowserDialog and return selected path (or empty string)."""
    if os.name != "nt":
        return ""
    init = (initial_dir or "").replace("'", "''")
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$f = New-Object System.Windows.Forms.Form; "
        "$f.TopMost = $true; $f.StartPosition = 'Manual'; $f.Location = New-Object System.Drawing.Point(-32000,-32000); "
        "$f.ShowInTaskbar = $false; $f.Show(); "
        "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
        "$d.Description = '选择包含图片的文件夹'; "
        "$d.ShowNewFolderButton = $true; "
        + (f"if (Test-Path '{init}') {{ $d.SelectedPath = '{init}' }}; " if init else "")
        + "$res = $d.ShowDialog($f); $f.Close(); "
        "if ($res -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath }"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
        capture_output=True,
        text=True,
        timeout=180,
    )
    return (proc.stdout or "").strip()


def create_app(
    *,
    config_store: ConfigStore | None = None,
    project_store: ProjectStore | None = None,
    strata_client: StrataClient | None = None,
) -> FastAPI:
    cfg_store = config_store or ConfigStore()
    proj_store = project_store or ProjectStore()
    strata = strata_client or StrataClient()
    queue_mgr = QueueManager(
        config_store=cfg_store,
        project_store=proj_store,
        strata_client=strata,
    )

    thumb_cache: OrderedDict[tuple[str, int], bytes] = OrderedDict()
    thumb_cache_max = 256

    initial_cfg = cfg_store.load()
    if initial_cfg.last_input_dir and Path(initial_cfg.last_input_dir).is_dir():
        try:
            proj_store.load_folder(
                initial_cfg.last_input_dir,
                output_subdir_name=initial_cfg.output_subdir_name,
                custom_output_dir=initial_cfg.custom_output_dir,
            )
        except Exception:
            pass

    app = FastAPI(title="Auto-Prompt H3 Workbench", version="0.2.0")
    app.state.config_store = cfg_store
    app.state.project_store = proj_store
    app.state.strata_client = strata
    app.state.queue_manager = queue_mgr

    @app.get("/")
    def index() -> FileResponse:
        index_html = STATIC_DIR / "index.html"
        if not index_html.is_file():
            raise HTTPException(status_code=500, detail="前端文件 static/index.html 缺失")
        return FileResponse(index_html, headers={"Cache-Control": "no-store"})

    # ---------------- Config & Multi System Prompts ----------------

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        return cfg_store.load().to_dict()

    @app.put("/api/config")
    def put_config(patch: dict[str, Any]) -> dict[str, Any]:
        cfg = cfg_store.update(patch)
        return cfg.to_dict()

    @app.get("/api/system-prompts")
    def list_system_prompts() -> dict[str, Any]:
        cfg = cfg_store.load()
        return {
            "prompts": cfg_store.list_system_prompts(),
            "selected": cfg.selected_system_prompts,
            "optimizer_prompt": cfg_store.read_optimizer_prompt(),
        }

    @app.post("/api/system-prompts")
    def save_named_system_prompt(body: NamedSystemPromptRequest) -> dict[str, Any]:
        try:
            saved = cfg_store.save_system_prompt_by_name(body.name, body.content)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "prompt": saved, "prompts": cfg_store.list_system_prompts()}

    @app.delete("/api/system-prompts/{name}")
    def delete_named_system_prompt(name: str) -> dict[str, Any]:
        try:
            deleted = cfg_store.delete_system_prompt_by_name(name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail=f"未找到模板: {name}")
        return {
            "ok": True,
            "prompts": cfg_store.list_system_prompts(),
            "selected": cfg_store.load().selected_system_prompts,
        }

    @app.post("/api/system-prompts/reset")
    def reset_all_system_prompts() -> dict[str, Any]:
        prompts = cfg_store.reset_default_prompts()
        return {
            "ok": True,
            "prompts": prompts,
            "optimizer_prompt": cfg_store.read_optimizer_prompt(),
        }

    @app.get("/api/optimizer-prompt")
    def get_optimizer_prompt() -> dict[str, Any]:
        return {"content": cfg_store.read_optimizer_prompt()}

    @app.put("/api/optimizer-prompt")
    def put_optimizer_prompt(body: SystemPromptRequest) -> dict[str, Any]:
        saved = cfg_store.write_optimizer_prompt(body.content)
        return {"ok": True, "path": str(saved)}

    @app.post("/api/optimizer-prompt/reset")
    def reset_optimizer_prompt() -> dict[str, Any]:
        return {"ok": True, "content": cfg_store.reset_optimizer_prompt()}

    # Legacy single-prompt endpoints kept for compatibility
    @app.get("/api/system-prompt")
    def get_system_prompt() -> dict[str, Any]:
        cfg = cfg_store.load()
        return {
            "path": str(cfg.resolve_system_prompt_path()),
            "content": cfg_store.read_system_prompt(cfg),
        }

    @app.put("/api/system-prompt")
    def put_system_prompt(body: SystemPromptRequest) -> dict[str, Any]:
        cfg = cfg_store.load()
        saved_path = cfg_store.write_system_prompt(body.content, cfg)
        return {"ok": True, "path": str(saved_path)}

    @app.post("/api/system-prompt/reset")
    def reset_system_prompt() -> dict[str, Any]:
        cfg = cfg_store.load()
        content = cfg_store.reset_system_prompt(cfg)
        return {"ok": True, "content": content}

    # ---------------- Folder & Project ----------------

    @app.post("/api/pick-folder")
    def pick_folder(body: PickFolderRequest) -> dict[str, Any]:
        selected = _pick_folder_windows(body.initial_dir)
        return {"path": selected}

    @app.post("/api/project/load")
    def load_project(body: LoadProjectRequest) -> dict[str, Any]:
        cfg = cfg_store.load()
        try:
            summary = proj_store.load_folder(
                body.input_dir,
                output_subdir_name=cfg.output_subdir_name,
                custom_output_dir=body.custom_output_dir,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cfg_store.add_recent_dir(summary["input_dir"])
        if body.custom_output_dir != cfg.custom_output_dir:
            cfg_store.update({"custom_output_dir": body.custom_output_dir})
        return summary

    @app.get("/api/project")
    def get_project() -> dict[str, Any]:
        return proj_store.get_project_summary()

    @app.post("/api/project/upload")
    async def upload_project_files(files: list[UploadFile] = File(...)) -> dict[str, Any]:
        if not files:
            raise HTTPException(status_code=400, detail="未收到任何文件")

        cfg = cfg_store.load()
        if not proj_store.is_loaded() or proj_store.input_dir is None:
            default_dir = (
                Path(cfg.last_input_dir)
                if cfg.last_input_dir and Path(cfg.last_input_dir).is_dir()
                else APP_ROOT / "photo"
            )
            default_dir.mkdir(parents=True, exist_ok=True)
            proj_store.load_folder(
                default_dir,
                output_subdir_name=cfg.output_subdir_name,
                custom_output_dir=cfg.custom_output_dir,
            )
            cfg_store.add_recent_dir(str(default_dir))

        assert proj_store.input_dir is not None
        in_dir = proj_store.input_dir
        added_images: list[str] = []
        updated_prompts: list[str] = []
        skipped: list[str] = []

        for upload in files:
            raw_name = Path((upload.filename or "").replace("\\", "/")).name
            if not raw_name:
                continue
            ext = Path(raw_name).suffix.lower()
            content = await upload.read()
            if not content:
                skipped.append(raw_name)
                continue

            if ext in IMAGE_EXTENSIONS:
                target = in_dir / raw_name
                if target.exists():
                    stem = Path(raw_name).stem
                    idx = 1
                    while (in_dir / f"{stem}_{idx}{ext}").exists():
                        idx += 1
                    target = in_dir / f"{stem}_{idx}{ext}"
                target.write_bytes(content)
                added_images.append(target.name)
            elif ext in (".txt", ".md"):
                stem = Path(raw_name).stem
                try:
                    text = content.decode("utf-8")
                except UnicodeDecodeError:
                    text = content.decode("gbk", errors="replace")
                (in_dir / f"{stem}.txt").write_text(text.strip() + "\n", encoding="utf-8")
                updated_prompts.append(raw_name)
            else:
                skipped.append(raw_name)

        summary = proj_store.load_folder(
            in_dir,
            output_subdir_name=cfg.output_subdir_name,
            custom_output_dir=cfg.custom_output_dir,
        )
        # If a matching text file was dropped, sync it into existing item's custom_prompt too
        for txt_name in updated_prompts:
            stem = Path(txt_name).stem
            for item in summary["items"]:
                if item["stem"].lower() == stem.lower():
                    txt_val = (in_dir / f"{stem}.txt").read_text(encoding="utf-8").strip()
                    proj_store.update_item(item["filename"], custom_prompt=txt_val)
        if updated_prompts:
            summary = proj_store.get_project_summary()

        return {
            "added_images": added_images,
            "updated_prompts": updated_prompts,
            "skipped": skipped,
            "summary": summary,
        }

    @app.post("/api/open-output-dir")
    def open_output_dir() -> dict[str, Any]:
        out_dir = proj_store.output_dir
        if not out_dir:
            raise HTTPException(status_code=400, detail="请先加载图片文件夹")
        out_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(out_dir))  # type: ignore[attr-defined]
        return {"ok": True, "output_dir": str(out_dir)}

    # ---------------- Items & Variants ----------------

    @app.get("/api/items")
    def list_items(
        status: str = Query("all"),
        q: str = Query(""),
    ) -> dict[str, Any]:
        summary = proj_store.get_project_summary()
        return {
            "input_dir": summary["input_dir"],
            "output_dir": summary["output_dir"],
            "counts": summary["counts"],
            "items": proj_store.list_items(status=status, query=q),
        }

    @app.post("/api/items/{filename:path}/open-folder")
    def open_item_folder(filename: str) -> dict[str, Any]:
        target_dir = proj_store.get_item_output_dir(filename)
        if not target_dir:
            raise HTTPException(status_code=404, detail=f"未找到图片: {filename}")
        if not target_dir.is_dir():
            # Fall back to output_dir or input_dir if this image hasn't been generated yet
            fallback = proj_store.output_dir if (proj_store.output_dir and proj_store.output_dir.is_dir()) else proj_store.input_dir
            if not fallback or not fallback.is_dir():
                raise HTTPException(status_code=400, detail="该图片尚未生成输出目录")
            target_dir = fallback
        if os.name == "nt":
            os.startfile(str(target_dir))  # type: ignore[attr-defined]
        return {"ok": True, "folder": str(target_dir)}

    @app.get("/api/items/{filename:path}")
    def get_item(filename: str) -> dict[str, Any]:
        item = proj_store.get_item(filename)
        if not item:
            raise HTTPException(status_code=404, detail=f"未找到图片: {filename}")
        return item.to_dict()

    @app.patch("/api/items/{filename:path}/variants/{variant_id}")
    def patch_item_variant(
        filename: str,
        variant_id: str,
        body: UpdateVariantRequest,
    ) -> dict[str, Any]:
        updated = proj_store.update_variant(
            filename,
            variant_id,
            prompt_en=body.prompt_en,
            prompt_zh=body.prompt_zh,
            optimized_user_prompt=body.optimized_user_prompt,
        )
        if not updated:
            raise HTTPException(status_code=404, detail=f"未找到图片或变体: {filename}/{variant_id}")
        return updated.to_dict()

    @app.patch("/api/items/{filename:path}")
    def patch_item(filename: str, body: UpdateItemRequest) -> dict[str, Any]:
        updated = proj_store.update_item(
            filename,
            custom_prompt=body.custom_prompt,
            optimized_prompts=body.optimized_prompts,
            locked=body.locked,
            prompt_en=body.prompt_en,
            prompt_zh=body.prompt_zh,
        )
        if not updated:
            raise HTTPException(status_code=404, detail=f"未找到图片: {filename}")
        return updated.to_dict()

    # ---------------- Media (Thumb & Full Image) ----------------

    @app.get("/api/thumb/{filename:path}")
    def get_thumb(filename: str) -> Response:
        img_path = proj_store.get_image_path(filename)
        if not img_path:
            raise HTTPException(status_code=404, detail="图片不存在")
        key = (str(img_path), img_path.stat().st_mtime_ns)
        cached = thumb_cache.get(key)
        if cached is not None:
            thumb_cache.move_to_end(key)
            return Response(content=cached, media_type="image/jpeg")

        with Image.open(img_path) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((360, 360), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=82, optimize=True)
            data = buf.getvalue()

        thumb_cache[key] = data
        while len(thumb_cache) > thumb_cache_max:
            thumb_cache.popitem(last=False)
        return Response(content=data, media_type="image/jpeg")

    @app.get("/api/image/{filename:path}")
    def get_image(filename: str) -> FileResponse:
        img_path = proj_store.get_image_path(filename)
        if not img_path:
            raise HTTPException(status_code=404, detail="图片不存在")
        return FileResponse(img_path)

    # ---------------- Strata Control ----------------

    @app.get("/api/strata/status")
    def strata_status() -> dict[str, Any]:
        cfg = cfg_store.load()
        return strata.check_health(cfg, timeout=2.5)

    @app.post("/api/strata/start")
    def strata_start() -> dict[str, Any]:
        cfg = cfg_store.load()
        try:
            return strata.start_strata(cfg)
        except StrataError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/strata/stop")
    def strata_stop() -> dict[str, Any]:
        cfg = cfg_store.load()
        return strata.stop_strata(cfg)

    # ---------------- Queue Control ----------------

    @app.get("/api/queue/status")
    def queue_status() -> dict[str, Any]:
        return queue_mgr.get_status()

    @app.post("/api/queue/start-batch")
    def queue_start_batch(body: BatchQueueRequest) -> dict[str, Any]:
        if not proj_store.is_loaded():
            raise HTTPException(status_code=400, detail="请先加载图片文件夹")

        mode = (body.mode or "pending").strip().lower()
        if mode == "selected":
            targets = body.filenames
            skip_done = False
        elif mode == "failed_or_warning":
            targets = [
                i["filename"]
                for i in proj_store.list_items(status="all")
                if i["status"] == "error" or bool(i.get("warnings"))
            ]
            skip_done = False
        elif mode == "all":
            targets = [i["filename"] for i in proj_store.list_items(status="all")]
            skip_done = False
        else:
            targets = [
                i["filename"]
                for i in proj_store.list_items(status="all")
                if i["status"] in ("pending", "error")
            ]
            skip_done = True

        if not targets:
            raise HTTPException(status_code=400, detail="没有符合条件的待处理图片")

        return queue_mgr.enqueue_batch(
            targets,
            skip_locked=body.skip_locked,
            skip_done=skip_done,
        )

    @app.post("/api/queue/single")
    def queue_single(body: SingleQueueRequest) -> dict[str, Any]:
        if not proj_store.is_loaded():
            raise HTTPException(status_code=400, detail="请先加载图片文件夹")
        try:
            return queue_mgr.enqueue_single(
                body.filename,
                action=body.action,
                instruction=body.instruction,
                variant_id=body.variant_id,
                use_existing_optimized=body.use_existing_optimized,
                front=True,
            )
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/queue/pause")
    def queue_pause() -> dict[str, Any]:
        return queue_mgr.pause()

    @app.post("/api/queue/resume")
    def queue_resume() -> dict[str, Any]:
        return queue_mgr.resume()

    @app.post("/api/queue/stop")
    def queue_stop() -> dict[str, Any]:
        return queue_mgr.stop()

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    return app
