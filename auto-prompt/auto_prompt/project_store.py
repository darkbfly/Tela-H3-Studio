"""Folder scanner, per-image multi-variant metadata store, and dedicated folder output sync."""

from __future__ import annotations

import csv
from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
from pathlib import Path
import re
import shutil
import threading
from typing import Any

from .strata_client import validate_h3_prompt


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
_UNSAFE_TAG_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\s]+')


def _natural_sort_key(name: str) -> list[Any]:
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _safe_tag(text: str) -> str:
    cleaned = _UNSAFE_TAG_RE.sub("_", (text or "").strip()).strip("._")
    return cleaned[:48] or "v"


@dataclass
class ImageItem:
    filename: str
    stem: str
    image_path: str
    size_bytes: int = 0
    status: str = "pending"  # pending | running | done | error
    locked: bool = False
    custom_prompt: str = ""
    action_prompt: str = ""
    dialogue_prompt: str = ""
    action_candidates: list[str] = field(default_factory=list)
    dialogue_candidates: list[str] = field(default_factory=list)
    optimized_prompts: list[str] = field(default_factory=list)
    prompt_en: str = ""
    prompt_zh: str = ""
    variants: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str = ""
    model: str = ""
    elapsed_sec: float = 0.0
    generated_at: str = ""
    updated_at: str = ""
    output_folder: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_combined_custom_prompt(item: ImageItem | dict[str, Any]) -> str:
    """Combine action_prompt, dialogue_prompt, and custom_prompt into one constraint block."""
    if isinstance(item, dict):
        action = str(item.get("action_prompt") or "").strip()
        dialogue = str(item.get("dialogue_prompt") or "").strip()
        other = str(item.get("custom_prompt") or "").strip()
    else:
        action = (item.action_prompt or "").strip()
        dialogue = (item.dialogue_prompt or "").strip()
        other = (item.custom_prompt or "").strip()

    if not action and not dialogue:
        return other

    parts: list[str] = []
    if action:
        parts.append(f"【动作限定】\n{action}")
    if dialogue:
        parts.append(f"【台词限定】\n{dialogue}")
    if other:
        parts.append(f"【其他限定】\n{other}")
    return "\n\n".join(parts)


class ProjectStore:
    """Manages an active image directory and its synced per-image output folders."""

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

        top_images = [
            p
            for p in in_path.iterdir()
            if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
        ]

        subdir_name = output_subdir_name.strip() or "_h3_prompts"
        if custom_output_dir and custom_output_dir.strip():
            out_path = Path(custom_output_dir.strip()).expanduser().resolve()
        else:
            # If user directly opens an already-generated output folder (e.g. _h3_prompts),
            # reuse it in place instead of nesting _h3_prompts/_h3_prompts.
            has_nested_images = any(
                sub.is_dir()
                and any(f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS for f in sub.iterdir())
                for sub in in_path.iterdir()
                if sub.is_dir() and sub.name != subdir_name
            )
            if not top_images and (
                (in_path / "prompts.json").is_file()
                or in_path.name.lower() == subdir_name.lower()
                or has_nested_images
            ):
                out_path = in_path
            else:
                out_path = in_path / subdir_name

        existing_meta = self._read_summary_json(out_path / "prompts.json")

        # Collect images from BOTH outer input_dir (pending) and output_dir subfolders (already moved/generated)
        discovered: dict[str, tuple[Path, Path | None]] = {}
        for p in top_images:
            discovered[p.name.lower()] = (p, None)

        if out_path.is_dir():
            for sub in out_path.iterdir():
                if not sub.is_dir():
                    continue
                for f in sub.iterdir():
                    if f.is_file() and f.suffix.lower() in IMAGE_EXTENSIONS:
                        key = f.name.lower()
                        # Prefer the per-image subfolder copy if it already exists there
                        if key not in discovered or (sub / f"{f.stem}.txt").is_file() or any(sub.glob(f"{f.stem}__*.txt")):
                            discovered[key] = (f, sub)

        entries = list(discovered.values())
        entries.sort(key=lambda pair: _natural_sort_key(pair[0].name))

        stem_counts: dict[str, int] = {}
        for img_path, _ in entries:
            key = img_path.stem.lower()
            stem_counts[key] = stem_counts.get(key, 0) + 1

        new_items: dict[str, ImageItem] = {}
        new_order: list[str] = []

        for img_path, existing_sub in entries:
            fname = img_path.name
            stem = img_path.stem
            prev = existing_meta.get(fname, {})

            if existing_sub is not None:
                item_out_dir = existing_sub
            else:
                folder_name = (
                    f"{stem}_{img_path.suffix.lstrip('.').lower()}"
                    if stem_counts.get(stem.lower(), 0) > 1
                    else stem
                )
                item_out_dir = out_path / folder_name

            sidecar_input_txt = in_path / f"{stem}.txt"
            custom_prompt = str(prev.get("custom_prompt", ""))
            if not custom_prompt and sidecar_input_txt.is_file():
                try:
                    custom_prompt = sidecar_input_txt.read_text(encoding="utf-8").strip()
                except Exception:
                    pass

            action_prompt = str(prev.get("action_prompt", ""))
            dialogue_prompt = str(prev.get("dialogue_prompt", ""))
            action_cands_raw = prev.get("action_candidates")
            action_candidates = (
                [str(x).strip() for x in action_cands_raw if str(x).strip()]
                if isinstance(action_cands_raw, list)
                else []
            )
            dialogue_cands_raw = prev.get("dialogue_candidates")
            dialogue_candidates = (
                [str(x).strip() for x in dialogue_cands_raw if str(x).strip()]
                if isinstance(dialogue_cands_raw, list)
                else []
            )

            optimized_prompts_raw = prev.get("optimized_prompts")
            optimized_prompts = (
                [str(x) for x in optimized_prompts_raw if str(x).strip()]
                if isinstance(optimized_prompts_raw, list)
                else []
            )

            variants_raw = prev.get("variants")
            variants: list[dict[str, Any]] = (
                [dict(v) for v in variants_raw if isinstance(v, dict)]
                if isinstance(variants_raw, list)
                else []
            )

            # Prefer per-image subfolder txt files for single-variant or legacy fallback
            en_candidates = [item_out_dir / f"{stem}.txt", out_path / f"{stem}.txt"]
            zh_candidates = [item_out_dir / f"{stem}.zh.txt", out_path / f"{stem}.zh.txt"]
            prompt_en = str(prev.get("prompt_en", ""))
            prompt_zh = str(prev.get("prompt_zh", ""))

            en_mtime_iso = ""
            if len(variants) <= 1:
                for en_file in en_candidates:
                    if en_file.is_file():
                        try:
                            disk_en = en_file.read_text(encoding="utf-8").strip()
                            if disk_en:
                                prompt_en = disk_en
                                en_mtime_iso = datetime.fromtimestamp(en_file.stat().st_mtime).strftime(
                                    "%Y-%m-%d %H:%M:%S"
                                )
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

            # Backfill single variant if legacy prompt_en exists without variants list
            if not variants and prompt_en:
                v_warns = validate_h3_prompt(prompt_en)
                variants = [
                    {
                        "variant_id": "v1",
                        "label": "默认 #1",
                        "system_prompt_name": "",
                        "optimized_user_prompt": optimized_prompts[0] if optimized_prompts else "",
                        "prompt_en": prompt_en,
                        "prompt_zh": prompt_zh,
                        "warnings": v_warns,
                        "model": str(prev.get("model", "")),
                        "elapsed_sec": float(prev.get("elapsed_sec", 0.0) or 0.0),
                        "updated_at": str(prev.get("updated_at", "")),
                    }
                ]
            elif variants:
                for v in variants:
                    if v.get("prompt_en"):
                        computed = validate_h3_prompt(str(v.get("prompt_en", "")))
                        prev_w = v.get("warnings") if isinstance(v.get("warnings"), list) else []
                        # Preserve length-truncation warning from prior run if still relevant
                        for w in prev_w:
                            if "截断" in str(w) and str(w) not in computed:
                                computed.insert(0, str(w))
                        v["warnings"] = computed
                prompt_en = str(variants[0].get("prompt_en", prompt_en))
                prompt_zh = str(variants[0].get("prompt_zh", prompt_zh))

            agg_warnings: list[str] = []
            for v in variants:
                for w in v.get("warnings") or []:
                    if w not in agg_warnings:
                        agg_warnings.append(str(w))

            has_saved_status = "status" in prev
            status = str(prev.get("status", "pending"))
            if status == "running":
                status = "done" if prompt_en else "pending"
            elif prompt_en and status == "pending" and not has_saved_status:
                status = "done"

            generated_at = str(prev.get("generated_at", "")).strip()
            if not generated_at and (status == "done" or prompt_en):
                generated_at = str(prev.get("updated_at", "")).strip() or en_mtime_iso

            item = ImageItem(
                filename=fname,
                stem=stem,
                image_path=str(img_path),
                size_bytes=img_path.stat().st_size,
                status=status,
                locked=bool(prev.get("locked", False)),
                custom_prompt=custom_prompt,
                action_prompt=action_prompt,
                dialogue_prompt=dialogue_prompt,
                action_candidates=action_candidates,
                dialogue_candidates=dialogue_candidates,
                optimized_prompts=optimized_prompts,
                prompt_en=prompt_en,
                prompt_zh=prompt_zh,
                variants=variants,
                warnings=agg_warnings,
                error=str(prev.get("error", "")),
                model=str(prev.get("model", "")),
                elapsed_sec=float(prev.get("elapsed_sec", 0.0) or 0.0),
                generated_at=generated_at,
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

    def _sorted_items_locked(self) -> list[ImageItem]:
        """Sort running items first, then generated items by generated_at descending (newest first), then pending items naturally."""
        running = [self._items[k] for k in self._order if self._items[k].status == "running"]
        generated = [
            self._items[k]
            for k in self._order
            if self._items[k].status != "running" and self._items[k].generated_at
        ]
        ungenerated = [
            self._items[k]
            for k in self._order
            if self._items[k].status != "running" and not self._items[k].generated_at
        ]
        running.sort(key=lambda i: _natural_sort_key(i.filename))
        generated.sort(key=lambda i: _natural_sort_key(i.filename))
        generated.sort(key=lambda i: i.generated_at, reverse=True)
        ungenerated.sort(key=lambda i: _natural_sort_key(i.filename))
        return running + generated + ungenerated

    def get_project_summary(self) -> dict[str, Any]:
        with self._lock:
            items = self._sorted_items_locked()
            counts = {
                "total": len(items),
                "pending": sum(1 for i in items if i.status == "pending"),
                "running": sum(1 for i in items if i.status == "running"),
                "done": sum(1 for i in items if i.status == "done"),
                "warning": sum(1 for i in items if i.warnings),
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
            for item in self._sorted_items_locked():
                if st == "locked" and not item.locked:
                    continue
                elif st == "unlocked" and item.locked:
                    continue
                elif st == "warning" and not item.warnings:
                    continue
                elif st in ("pending", "running", "done", "error") and item.status != st:
                    continue
                if (
                    q
                    and q not in item.filename.lower()
                    and q not in item.custom_prompt.lower()
                    and q not in item.action_prompt.lower()
                    and q not in item.dialogue_prompt.lower()
                ):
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

    def get_item_output_dir(self, filename: str) -> Path | None:
        with self._lock:
            item = self._items.get(filename)
            if not item or not self.output_dir:
                return None
            return self._resolve_item_output_dir_locked(item)

    @staticmethod
    def _refresh_item_warnings_locked(item: ImageItem) -> None:
        agg: list[str] = []
        for v in item.variants:
            for w in v.get("warnings") or []:
                if w not in agg:
                    agg.append(str(w))
        item.warnings = agg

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
        action_prompt: str | None = None,
        dialogue_prompt: str | None = None,
        action_candidates: list[str] | None = None,
        dialogue_candidates: list[str] | None = None,
        optimized_prompts: list[str] | None = None,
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
            if action_prompt is not None:
                item.action_prompt = action_prompt
            if dialogue_prompt is not None:
                item.dialogue_prompt = dialogue_prompt
            if action_candidates is not None:
                item.action_candidates = [str(x).strip() for x in action_candidates if str(x).strip()]
            if dialogue_candidates is not None:
                item.dialogue_candidates = [str(x).strip() for x in dialogue_candidates if str(x).strip()]
            if optimized_prompts is not None:
                item.optimized_prompts = [str(x).strip() for x in optimized_prompts if str(x).strip()]
            if locked is not None:
                item.locked = bool(locked)
            if prompt_en is not None:
                item.prompt_en = prompt_en.strip()
                new_warns = validate_h3_prompt(item.prompt_en) if item.prompt_en else []
                if item.variants:
                    item.variants[0]["prompt_en"] = item.prompt_en
                    item.variants[0]["warnings"] = new_warns
                    item.variants[0]["updated_at"] = _now_iso()
                elif item.prompt_en:
                    item.variants = [
                        {
                            "variant_id": "v1",
                            "label": "默认 #1",
                            "system_prompt_name": "",
                            "optimized_user_prompt": item.optimized_prompts[0] if item.optimized_prompts else "",
                            "prompt_en": item.prompt_en,
                            "prompt_zh": item.prompt_zh,
                            "warnings": new_warns,
                            "model": item.model,
                            "elapsed_sec": item.elapsed_sec,
                            "updated_at": _now_iso(),
                        }
                    ]
                self._refresh_item_warnings_locked(item)
                if item.prompt_en and item.status in ("pending", "error"):
                    item.status = "done"
                    item.error = ""
                changed_output = True
            if prompt_zh is not None:
                item.prompt_zh = prompt_zh.strip()
                if item.variants:
                    item.variants[0]["prompt_zh"] = item.prompt_zh
                    item.variants[0]["updated_at"] = _now_iso()
                changed_output = True
            item.updated_at = _now_iso()
            if changed_output:
                self._write_item_bundle_locked(item)
            self._sync_summary_files_locked()
            return ImageItem(**item.to_dict())

    def save_optimized_prompts(
        self,
        filename: str,
        optimized_prompts: list[str],
        *,
        clear_existing_prompts: bool = True,
    ) -> ImageItem | None:
        with self._lock:
            item = self._items.get(filename)
            if not item:
                return None
            item.optimized_prompts = [str(x).strip() for x in optimized_prompts if str(x).strip()]
            if clear_existing_prompts:
                item.prompt_en = ""
                item.prompt_zh = ""
                item.variants = []
                item.warnings = []
                item.error = ""
                item.status = "pending"
                # Remove stale prompt .txt files in item's output folder (keep the image file intact)
                if item.output_folder:
                    out_dir = Path(item.output_folder)
                    if out_dir.is_dir():
                        for old_txt in out_dir.glob(f"{item.stem}*.txt"):
                            try:
                                old_txt.unlink()
                            except OSError:
                                pass
            now_ts = _now_iso()
            item.generated_at = now_ts
            item.updated_at = now_ts
            self._sync_summary_files_locked()
            return ImageItem(**item.to_dict())

    def save_constraint_candidates(
        self,
        filename: str,
        *,
        action_candidates: list[str] | None = None,
        dialogue_candidates: list[str] | None = None,
    ) -> ImageItem | None:
        with self._lock:
            item = self._items.get(filename)
            if not item:
                return None
            if action_candidates is not None:
                item.action_candidates = [str(x).strip() for x in action_candidates if str(x).strip()]
            if dialogue_candidates is not None:
                item.dialogue_candidates = [str(x).strip() for x in dialogue_candidates if str(x).strip()]
            now_ts = _now_iso()
            item.generated_at = now_ts
            item.updated_at = now_ts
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
        system_prompt_name: str = "",
        optimized_user_prompt: str = "",
        warnings: list[str] | None = None,
    ) -> ImageItem | None:
        label = Path(system_prompt_name).stem if system_prompt_name else "默认 #1"
        v_warns = list(warnings) if warnings is not None else validate_h3_prompt(prompt_en)
        variant = {
            "variant_id": "v1",
            "label": label,
            "system_prompt_name": system_prompt_name,
            "optimized_user_prompt": optimized_user_prompt.strip(),
            "prompt_en": prompt_en.strip(),
            "prompt_zh": prompt_zh.strip(),
            "warnings": v_warns,
            "model": model,
            "elapsed_sec": elapsed_sec,
            "updated_at": _now_iso(),
        }
        return self.save_variants_result(filename, variants=[variant])

    def save_variants_result(
        self,
        filename: str,
        *,
        variants: list[dict[str, Any]],
        optimized_prompts: list[str] | None = None,
    ) -> ImageItem | None:
        with self._lock:
            item = self._items.get(filename)
            if not item:
                return None
            cleaned_variants: list[dict[str, Any]] = []
            total_elapsed = 0.0
            last_model = ""
            for idx, v in enumerate(variants, start=1):
                en = str(v.get("prompt_en", "")).strip()
                zh = str(v.get("prompt_zh", "")).strip()
                el = float(v.get("elapsed_sec", 0.0) or 0.0)
                total_elapsed += el
                if v.get("model"):
                    last_model = str(v["model"])
                v_warns = (
                    [str(w) for w in v.get("warnings")]
                    if isinstance(v.get("warnings"), list)
                    else validate_h3_prompt(en)
                )
                cleaned_variants.append(
                    {
                        "variant_id": str(v.get("variant_id") or f"v{idx}"),
                        "label": str(v.get("label") or f"方案 #{idx}"),
                        "system_prompt_name": str(v.get("system_prompt_name") or ""),
                        "optimized_user_prompt": str(v.get("optimized_user_prompt") or "").strip(),
                        "prompt_en": en,
                        "prompt_zh": zh,
                        "warnings": v_warns,
                        "model": str(v.get("model") or ""),
                        "elapsed_sec": round(el, 2),
                        "updated_at": str(v.get("updated_at") or _now_iso()),
                    }
                )

            item.variants = cleaned_variants
            self._refresh_item_warnings_locked(item)
            if optimized_prompts is not None:
                item.optimized_prompts = [str(x).strip() for x in optimized_prompts if str(x).strip()]
            if cleaned_variants:
                item.prompt_en = cleaned_variants[0]["prompt_en"]
                item.prompt_zh = cleaned_variants[0]["prompt_zh"]
            item.status = "done"
            item.error = ""
            item.model = last_model or item.model
            item.elapsed_sec = round(total_elapsed, 2)
            now_ts = _now_iso()
            item.generated_at = now_ts
            item.updated_at = now_ts
            self._write_item_bundle_locked(item)
            self._sync_summary_files_locked()
            return ImageItem(**item.to_dict())

    def update_variant(
        self,
        filename: str,
        variant_id: str,
        *,
        prompt_en: str | None = None,
        prompt_zh: str | None = None,
        optimized_user_prompt: str | None = None,
        model: str | None = None,
        elapsed_sec: float | None = None,
        warnings: list[str] | None = None,
        touch_generated_at: bool = False,
    ) -> ImageItem | None:
        with self._lock:
            item = self._items.get(filename)
            if not item:
                return None
            target = None
            for v in item.variants:
                if v.get("variant_id") == variant_id:
                    target = v
                    break
            if target is None:
                if item.variants:
                    target = item.variants[0]
                else:
                    return None
            if prompt_en is not None:
                target["prompt_en"] = prompt_en.strip()
                target["warnings"] = (
                    list(warnings)
                    if warnings is not None
                    else validate_h3_prompt(target["prompt_en"])
                )
            elif warnings is not None:
                target["warnings"] = list(warnings)
            if prompt_zh is not None:
                target["prompt_zh"] = prompt_zh.strip()
            if optimized_user_prompt is not None:
                target["optimized_user_prompt"] = optimized_user_prompt.strip()
            if model is not None:
                target["model"] = model
            if elapsed_sec is not None:
                target["elapsed_sec"] = round(float(elapsed_sec), 2)
            target["updated_at"] = _now_iso()

            self._refresh_item_warnings_locked(item)

            if item.variants:
                item.prompt_en = str(item.variants[0].get("prompt_en", ""))
                item.prompt_zh = str(item.variants[0].get("prompt_zh", ""))
            item.status = "done" if item.prompt_en else item.status
            item.error = ""
            now_ts = _now_iso()
            if touch_generated_at:
                item.generated_at = now_ts
            item.updated_at = now_ts
            self._write_item_bundle_locked(item)
            self._sync_summary_files_locked()
            return ImageItem(**item.to_dict())

    def _resolve_item_output_dir_locked(self, item: ImageItem) -> Path:
        if item.output_folder:
            existing = Path(item.output_folder)
            if existing.is_dir():
                return existing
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

    @staticmethod
    def _atomic_write_text(path: Path, text: str) -> None:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)

    def _write_item_bundle_locked(self, item: ImageItem) -> None:
        if not self.output_dir:
            return
        item_dir = self._resolve_item_output_dir_locked(item)
        item_dir.mkdir(parents=True, exist_ok=True)

        # Move the source image into the dedicated per-image output folder (verified before deleting outer file)
        src_img = Path(item.image_path)
        dst_img = item_dir / item.filename
        if src_img.is_file():
            same_file = False
            try:
                same_file = src_img.resolve() == dst_img.resolve()
            except OSError:
                same_file = False

            if not same_file:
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

                # Verify destination image integrity before removing outer original
                if dst_img.is_file() and dst_img.stat().st_size == src_img.stat().st_size:
                    try:
                        src_img.unlink()
                    except OSError:
                        pass
                    item.image_path = str(dst_img)

        variants = item.variants
        written_names: set[str] = set()
        if len(variants) <= 1:
            en_text = variants[0]["prompt_en"] if variants else item.prompt_en
            zh_text = variants[0]["prompt_zh"] if variants else item.prompt_zh
            user_text = variants[0].get("optimized_user_prompt", "") if variants else ""

            en_name = f"{item.stem}.txt"
            self._atomic_write_text(item_dir / en_name, en_text + ("\n" if en_text else ""))
            written_names.add(en_name)
            if zh_text:
                zh_name = f"{item.stem}.zh.txt"
                self._atomic_write_text(item_dir / zh_name, zh_text + "\n")
                written_names.add(zh_name)
            if user_text:
                user_name = f"{item.stem}.user.txt"
                self._atomic_write_text(item_dir / user_name, user_text + "\n")
                written_names.add(user_name)
        else:
            for idx, v in enumerate(variants, start=1):
                tag = _safe_tag(f"{idx:02d}_{v.get('label') or v.get('variant_id') or idx}")
                en_text = str(v.get("prompt_en") or "")
                zh_text = str(v.get("prompt_zh") or "")
                user_text = str(v.get("optimized_user_prompt") or "")

                en_name = f"{item.stem}__{tag}.txt"
                self._atomic_write_text(item_dir / en_name, en_text + ("\n" if en_text else ""))
                written_names.add(en_name)
                if zh_text:
                    zh_name = f"{item.stem}__{tag}.zh.txt"
                    self._atomic_write_text(item_dir / zh_name, zh_text + "\n")
                    written_names.add(zh_name)
                if user_text:
                    user_name = f"{item.stem}__{tag}.user.txt"
                    self._atomic_write_text(item_dir / user_name, user_text + "\n")
                    written_names.add(user_name)

        # Clean up stale prompt txt files in this item's folder when variant count changes
        for old_txt in item_dir.glob(f"{item.stem}*.txt"):
            if old_txt.name not in written_names:
                try:
                    old_txt.unlink()
                except OSError:
                    pass

    def reset_item_to_outer(self, filename: str) -> dict[str, Any]:
        """Move an image back to the outer folder, clean generated prompt files, and reset status to pending."""
        with self._lock:
            if not self.input_dir or not self.output_dir:
                raise ValueError("尚未加载图片文件夹")
            item = self._items.get(filename)
            if not item:
                raise FileNotFoundError(f"未找到图片: {filename}")

            in_resolved = self.input_dir.resolve()
            out_resolved = self.output_dir.resolve()
            # If user opened _h3_prompts directly, "outer folder" is its parent directory.
            outer_dir = self.input_dir.parent if in_resolved == out_resolved else self.input_dir
            outer_dir.mkdir(parents=True, exist_ok=True)

            src_img = Path(item.image_path)
            dst_img = outer_dir / item.filename
            item_dir = Path(item.output_folder) if item.output_folder else self._resolve_item_output_dir_locked(item)

            moved = False
            if src_img.is_file():
                same_file = False
                try:
                    same_file = src_img.resolve() == dst_img.resolve()
                except OSError:
                    same_file = False

                if not same_file:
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

                    # Verify integrity before removing the inner copy
                    if dst_img.is_file() and dst_img.stat().st_size == src_img.stat().st_size:
                        try:
                            src_img.unlink()
                        except OSError:
                            pass
                        moved = True
                    else:
                        raise RuntimeError(f"复制图片回外层目录校验失败: {dst_img}")
            elif not dst_img.is_file():
                raise FileNotFoundError(f"找不到图片文件: {src_img}")

            removed_folder = False
            if item_dir.is_dir():
                try:
                    same_as_outer = item_dir.resolve() == outer_dir.resolve()
                except OSError:
                    same_as_outer = False
                if not same_as_outer:
                    for old_txt in item_dir.glob(f"{item.stem}*.txt"):
                        try:
                            old_txt.unlink()
                        except OSError:
                            pass
                    try:
                        # Remove item folder only if empty
                        if not any(item_dir.iterdir()):
                            item_dir.rmdir()
                            removed_folder = True
                    except OSError:
                        pass

            item.image_path = str(dst_img)
            item.output_folder = ""
            item.status = "pending"
            item.error = ""
            item.prompt_en = ""
            item.prompt_zh = ""
            item.optimized_prompts = []
            item.variants = []
            item.warnings = []
            item.model = ""
            item.elapsed_sec = 0.0
            item.generated_at = ""
            item.updated_at = _now_iso()

            self._sync_summary_files_locked()
            return {
                "filename": item.filename,
                "image_path": str(dst_img),
                "outer_dir": str(outer_dir),
                "moved": moved,
                "removed_folder": removed_folder,
            }

        item.output_folder = str(item_dir)

    def _sync_summary_files_locked(self) -> None:
        if not self.output_dir:
            return
        self.output_dir.mkdir(parents=True, exist_ok=True)
        items = [self._items[k] for k in self._order]

        # 1. prompts.json
        json_path = self.output_dir / "prompts.json"
        payload = {
            "input_dir": str(self.input_dir or ""),
            "output_dir": str(self.output_dir or ""),
            "updated_at": _now_iso(),
            "items": [i.to_dict() for i in items],
        }
        self._atomic_write_text(
            json_path,
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        )

        # 2. prompts.csv (UTF-8 with BOM for Windows Excel compatibility)
        csv_path = self.output_dir / "prompts.csv"
        csv_tmp = csv_path.with_suffix(".csv.tmp")
        fieldnames = [
            "filename",
            "status",
            "locked",
            "variant_count",
            "action_prompt",
            "dialogue_prompt",
            "custom_prompt",
            "optimized_prompt_1",
            "prompt_en",
            "prompt_zh",
            "model",
            "elapsed_sec",
            "generated_at",
            "updated_at",
            "error",
            "warnings",
            "output_folder",
            "image_path",
        ]
        with csv_tmp.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for i in items:
                row = i.to_dict()
                row["variant_count"] = len(i.variants)
                row["optimized_prompt_1"] = i.optimized_prompts[0] if i.optimized_prompts else ""
                row["warnings"] = " | ".join(i.warnings)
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
