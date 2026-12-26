"""Folder scanner, per-image metadata store, and EN/ZH/JSON/CSV output sync."""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import threading
from typing import Any


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _natural_sort_key(name: str) -> list[Any]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class ImageItem:
    filename: str
    stem: str
    image_path: str
    size_bytes: int = 0
    status: str = "pending"  # pending | running | done | error
    locked: bool = False
    custom_prompt: str = ""
    prompt_en: str = ""
    prompt_zh: str = ""
    error: str = ""
    model: str = ""
    elapsed_sec: float = 0.0
    updated_at: str = ""
    output_folder: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ProjectStore:
    """Manages an active image directory and its synced output directory."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.input_dir: Path | None = None
        self.output_dir: Path | None = None
        self._items: dict[str, ImageItem] = {}
        self._order: list[str] = []

    def is_loaded(self) -> bool:
        with self._lock:
            return self.input_dir is not None

    def load_folder(
        self,
        input_dir: str | Path,
        *,
        output_subdir_name: str = "_h3_prompts",
        custom_output_dir: str = "",
    ) -> dict[str, Any]:
        in_path = Path(input_dir).expanduser().resolve()
        if not in_path.is_dir():
            raise FileNotFoundError(f"图片文件夹不存在: {in_path}")

        if custom_output_dir and custom_output_dir.strip():
            out_path = Path(custom_output_dir.strip()).expanduser().resolve()
        else:
            out_path = in_path / (output_subdir_name.strip() or "_h3_prompts")

        existing_meta = self._read_summary_json(out_path / "prompts.json")

        image_files = [
            p
            for p in in_path.iterdir()
            if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
        ]
        image_files.sort(key=lambda p: _natural_sort_key(p.name))

        stem_counts: dict[str, int] = {}
        for img_path in image_files:
            key = img_path.stem.lower()
            stem_counts[key] = stem_counts.get(key, 0) + 1

        new_items: dict[str, ImageItem] = {}
        new_order: list[str] = []

        for img_path in image_files:
            fname = img_path.name
            stem = img_path.stem
            prev = existing_meta.get(fname, {})

            folder_name = (
                f"{stem}_{img_path.suffix.lstrip('.').lower()}"
                if stem_counts.get(stem.lower(), 0) > 1
                else stem
            )
            item_out_dir = out_path / folder_name

            # Read sidecar <stem>.txt in input folder as default custom_prompt if not saved in json yet
            sidecar_input_txt = in_path / f"{stem}.txt"
            custom_prompt = str(prev.get("custom_prompt", ""))
            if not custom_prompt and sidecar_input_txt.is_file():
                try:
                    custom_prompt = sidecar_input_txt.read_text(encoding="utf-8").strip()
                except Exception:
                    pass

            # Prefer per-image subfolder txt files, falling back to legacy flat output txt files
            en_candidates = [item_out_dir / f"{stem}.txt", out_path / f"{stem}.txt"]
            zh_candidates = [item_out_dir / f"{stem}.zh.txt", out_path / f"{stem}.zh.txt"]
            prompt_en = str(prev.get("prompt_en", ""))
            prompt_zh = str(prev.get("prompt_zh", ""))

            for en_file in en_candidates:
                if en_file.is_file():
                    try:
                        disk_en = en_file.read_text(encoding="utf-8").strip()
                        if disk_en:
                            prompt_en = disk_en
                            break
                    except Exception:
                        pass
            for zh_file in zh_candidates:
                if zh_file.is_file():
                    try:
                        disk_zh = zh_file.read_text(encoding="utf-8").strip()
                        if disk_zh:
                            prompt_zh = disk_zh
                            break
                    except Exception:
                        pass

            status = str(prev.get("status", "pending"))
            if status == "running":
                status = "done" if prompt_en else "pending"
            elif prompt_en and status == "pending":
                status = "done"

            item = ImageItem(
                filename=fname,
                stem=stem,
                image_path=str(img_path),
                size_bytes=img_path.stat().st_size,
                status=status,
                locked=bool(prev.get("locked", False)),
                custom_prompt=custom_prompt,
                prompt_en=prompt_en,
                prompt_zh=prompt_zh,
                error=str(prev.get("error", "")),
                model=str(prev.get("model", "")),
                elapsed_sec=float(prev.get("elapsed_sec", 0.0) or 0.0),
                updated_at=str(prev.get("updated_at", "")),
                output_folder=str(item_out_dir) if item_out_dir.is_dir() else str(prev.get("output_folder", "")),
            )
            new_items[fname] = item
            new_order.append(fname)

        with self._lock:
            self.input_dir = in_path
            self.output_dir = out_path
            self._items = new_items
            self._order = new_order

        return self.get_project_summary()

    def get_project_summary(self) -> dict[str, Any]:
        with self._lock:
            items = [self._items[k] for k in self._order]
            counts = {
                "total": len(items),
                "pending": sum(1 for i in items if i.status == "pending"),
                "running": sum(1 for i in items if i.status == "running"),
                "done": sum(1 for i in items if i.status == "done"),
                "error": sum(1 for i in items if i.status == "error"),
                "locked": sum(1 for i in items if i.locked),
            }
            return {
                "input_dir": str(self.input_dir) if self.input_dir else "",
                "output_dir": str(self.output_dir) if self.output_dir else "",
                "counts": counts,
                "items": [i.to_dict() for i in items],
            }

    def list_items(self, *, status: str = "all", query: str = "") -> list[dict[str, Any]]:
        st = (status or "all").strip().lower()
        q = (query or "").strip().lower()
        with self._lock:
            out: list[dict[str, Any]] = []
            for fname in self._order:
                item = self._items[fname]
                if st == "locked" and not item.locked:
                    continue
                elif st == "unlocked" and item.locked:
                    continue
                elif st in ("pending", "running", "done", "error") and item.status != st:
                    continue
                if q and q not in item.filename.lower() and q not in item.custom_prompt.lower():
                    continue
                out.append(item.to_dict())
            return out

    def get_item(self, filename: str) -> ImageItem | None:
        with self._lock:
            item = self._items.get(filename)
            return ImageItem(**item.to_dict()) if item else None

    def get_image_path(self, filename: str) -> Path | None:
        with self._lock:
            item = self._items.get(filename)
            if not item:
                return None
            p = Path(item.image_path)
            return p if p.is_file() else None

    def set_status(self, filename: str, status: str, error: str = "") -> ImageItem | None:
        with self._lock:
            item = self._items.get(filename)
            if not item:
                return None
            item.status = status
            if status != "running":
                item.error = error
                item.updated_at = _now_iso()
                self._sync_summary_files_locked()
            return ImageItem(**item.to_dict())

    def update_item(
        self,
        filename: str,
        *,
        custom_prompt: str | None = None,
        locked: bool | None = None,
        prompt_en: str | None = None,
        prompt_zh: str | None = None,
    ) -> ImageItem | None:
        with self._lock:
            item = self._items.get(filename)
            if not item:
                return None
            changed_output = False
            if custom_prompt is not None:
                item.custom_prompt = custom_prompt
            if locked is not None:
                item.locked = bool(locked)
            if prompt_en is not None:
                item.prompt_en = prompt_en.strip()
                if item.prompt_en and item.status in ("pending", "error"):
                    item.status = "done"
                    item.error = ""
                changed_output = True
            if prompt_zh is not None:
                item.prompt_zh = prompt_zh.strip()
                changed_output = True
            item.updated_at = _now_iso()
            if changed_output:
                self._write_item_txt_files_locked(item)
            self._sync_summary_files_locked()
            return ImageItem(**item.to_dict())

    def save_generation_result(
        self,
        filename: str,
        *,
        prompt_en: str,
        prompt_zh: str,
        model: str,
        elapsed_sec: float,
    ) -> ImageItem | None:
        with self._lock:
            item = self._items.get(filename)
            if not item:
                return None
            item.prompt_en = prompt_en.strip()
            item.prompt_zh = prompt_zh.strip()
            item.status = "done"
            item.error = ""
            item.model = model
            item.elapsed_sec = elapsed_sec
            item.updated_at = _now_iso()
            self._write_item_txt_files_locked(item)
            self._sync_summary_files_locked()
            return ImageItem(**item.to_dict())

    def _resolve_item_output_dir_locked(self, item: ImageItem) -> Path:
        assert self.output_dir is not None
        same_stem = sum(
            1 for other in self._items.values() if other.stem.lower() == item.stem.lower()
        )
        if same_stem > 1:
            ext = Path(item.filename).suffix.lstrip(".").lower()
            folder_name = f"{item.stem}_{ext}" if ext else item.stem
        else:
            folder_name = item.stem
        return self.output_dir / folder_name

    def _write_item_txt_files_locked(self, item: ImageItem) -> None:
        if not self.output_dir:
            return
        item_dir = self._resolve_item_output_dir_locked(item)
        item_dir.mkdir(parents=True, exist_ok=True)

        # Copy the source image into the dedicated per-image output folder
        src_img = Path(item.image_path)
        if src_img.is_file():
            dst_img = item_dir / item.filename
            need_copy = True
            if dst_img.is_file():
                try:
                    s_stat = src_img.stat()
                    d_stat = dst_img.stat()
                    if s_stat.st_size == d_stat.st_size and int(s_stat.st_mtime) == int(d_stat.st_mtime):
                        need_copy = False
                except OSError:
                    need_copy = True
            if need_copy:
                shutil.copy2(src_img, dst_img)

        en_file = item_dir / f"{item.stem}.txt"
        en_tmp = en_file.with_suffix(".txt.tmp")
        en_tmp.write_text(item.prompt_en + ("\n" if item.prompt_en else ""), encoding="utf-8")
        en_tmp.replace(en_file)

        if item.prompt_zh:
            zh_file = item_dir / f"{item.stem}.zh.txt"
            zh_tmp = zh_file.with_suffix(".zh.txt.tmp")
            zh_tmp.write_text(item.prompt_zh + "\n", encoding="utf-8")
            zh_tmp.replace(zh_file)

        item.output_folder = str(item_dir)

    def _sync_summary_files_locked(self) -> None:
        if not self.output_dir:
            return
        self.output_dir.mkdir(parents=True, exist_ok=True)
        items = [self._items[k] for k in self._order]

        # 1. prompts.json
        json_path = self.output_dir / "prompts.json"
        json_tmp = json_path.with_suffix(".json.tmp")
        payload = {
            "input_dir": str(self.input_dir or ""),
            "output_dir": str(self.output_dir or ""),
            "updated_at": _now_iso(),
            "items": [i.to_dict() for i in items],
        }
        json_tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        json_tmp.replace(json_path)

        # 2. prompts.csv (UTF-8 with BOM for Windows Excel compatibility)
        csv_path = self.output_dir / "prompts.csv"
        csv_tmp = csv_path.with_suffix(".csv.tmp")
        fieldnames = [
            "filename",
            "status",
            "locked",
            "custom_prompt",
            "prompt_en",
            "prompt_zh",
            "model",
            "elapsed_sec",
            "updated_at",
            "error",
            "output_folder",
            "image_path",
        ]
        with csv_tmp.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for i in items:
                row = i.to_dict()
                writer.writerow({k: row.get(k, "") for k in fieldnames})
        csv_tmp.replace(csv_path)

    @staticmethod
    def _read_summary_json(path: Path) -> dict[str, dict[str, Any]]:
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            items = raw.get("items") if isinstance(raw, dict) else None
            if not isinstance(items, list):
                return {}
            result: dict[str, dict[str, Any]] = {}
            for entry in items:
                if isinstance(entry, dict) and entry.get("filename"):
                    result[str(entry["filename"])] = entry
            return result
        except Exception:
            return {}
