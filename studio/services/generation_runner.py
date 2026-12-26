# -*- coding: utf-8 -*-
"""Windows-safe CLI staging, swap prompt formatting, generation workers, task registry & batch queue enqueue."""

from __future__ import annotations

from dataclasses import dataclass
import datetime
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
from typing import Any, Callable
from urllib.parse import quote
import uuid

from fastapi import HTTPException
from pydantic import BaseModel

from studio.compilers.media_grid import (
    _calc_h3_tail_pad_frames,
    _is_audio_path,
    _is_video_path,
    _pad_video_tail_frames,
    _probe_image_dimensions,
    _split_ref_item_spec,
    _trim_video_to_exact_frames,
    align32,
    probe_media_file,
    resolve_image_size,
    resolve_video_size,
    seconds_to_h3_frames,
)
from studio.compilers.pipelines import (
    _step_desc_from_cmd,
    compile_image_plan,
    compile_swap_plan,
    compile_upscale_plan,
    compile_video_plan,
    resolve_image_render_size,
)
from studio.compilers.specs_features import (
    _format_ref_spec_with_modifiers,
    _normalize_shots_payload,
    _parse_ref_item_modifiers,
    _parse_refmod_entries,
)
from studio.core.config_store import _fallback_model_roots, _tela_runtime_env, load_config
from studio.core.context import OUTPUT_DIR, app_attr, no_window_flags
from studio.core.hardware_doctor import _win_short_path, find_tool, get_cached_doctor, run_tela_doctor
from studio.core.integrity_guard import enforce_task_integrity_or_raise
from studio.model_registry import scan_models_directory
from studio.schemas import (
    ImageGenReq,
    PreviewCmdReq,
    SwapGenReq,
    UpscaleReq,
    VideoGenReq,
)
from studio.services.auto_shutdown import AUTO_SHUTDOWN
from studio.services.comfy_llm import describe_extra_ref_role
from studio.services.completion_notify import COMPLETION_NOTIFY
from studio.services.tela_server import TELA_SERVE
from studio.services.media_gallery import (
    _color_match_image,
    _current_task_elapsed,
    _preview_render_plan,
    _record_last_run,
    _resolve_actual_output_size,
    _safe_tela_io_dir,
    _split_storyboard_video_by_shots,
    _write_output_meta,
)
from studio.task_queue import expand_batch_seeds, outputs_url, resolve_out_path


# ==============================================================================
# Windows UTF-8 Prompt Staging & Non-ASCII Path Protection
# ==============================================================================
def _prepare_render_out_path(out_path: Path) -> tuple[Path, bool]:
    """Stages -o to an ASCII temp filename on Windows when out_path contains non-ASCII characters."""
    os_mod = app_attr("os", os)
    if os_mod.name != "nt" or str(out_path).isascii():
        return out_path, False
    stage_dir = app_attr("_safe_tela_io_dir", _safe_tela_io_dir)()
    ext = out_path.suffix or ".mp4"
    stage_path = stage_dir / f"stage_{datetime.datetime.now().strftime('%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}{ext}"
    return stage_path, True


def _tela_sidecar_pairs(src_media: Path, dst_media: Path) -> list[tuple[Path, Path]]:
    """Returns candidate tela `--metadata sidecar` JSON paths (excluding `.meta.json`)."""
    src_meta = src_media.with_suffix(".meta.json")
    dst_meta = dst_media.with_suffix(".meta.json")
    candidates = [
        (Path(f"{src_media}.json"), Path(f"{dst_media}.json")),
        (src_media.with_suffix(".json"), dst_media.with_suffix(".json")),
    ]
    pairs: list[tuple[Path, Path]] = []
    for src_sc, dst_sc in candidates:
        if (
            src_sc == src_meta
            or dst_sc == dst_meta
            or src_sc.name.lower().endswith(".meta.json")
            or dst_sc.name.lower().endswith(".meta.json")
        ):
            continue
        if (src_sc, dst_sc) not in pairs:
            pairs.append((src_sc, dst_sc))
    return pairs


def _move_with_copy_fallback(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(src), str(dst))
    except OSError:
        shutil.copy2(str(src), str(dst))
        src.unlink(missing_ok=True)


def _cleanup_media_and_sidecars(media_path: Path) -> None:
    media_path.unlink(missing_ok=True)
    for sidecar_path, _ in _tela_sidecar_pairs(media_path, media_path):
        sidecar_path.unlink(missing_ok=True)


def _finalize_render_out_path(tela_target: Path, final_out_path: Path, staged: bool) -> None:
    if not staged:
        return
    if not tela_target.is_file():
        return
    _move_with_copy_fallback(tela_target, final_out_path)
    for src_sc, dst_sc in _tela_sidecar_pairs(tela_target, final_out_path):
        if src_sc.is_file() and src_sc != dst_sc:
            _move_with_copy_fallback(src_sc, dst_sc)


def _write_utf8_prompt_file(prefix: str, prompt_text: str) -> Path:
    ts = datetime.datetime.now().strftime("%m%d_%H%M%S_%f")
    safe_dir = app_attr("_safe_tela_io_dir", _safe_tela_io_dir)()
    pfile = safe_dir / f"{prefix}_{ts}_{uuid.uuid4().hex[:6]}_prompt.txt"
    clean = (prompt_text or "").lstrip("\ufeff").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    pfile.write_text(clean, encoding="utf-8", newline="\n")
    tasks = app_attr("TASKS", None)
    if tasks is not None:
        tasks.log(f"[PROMPT UTF-8] {clean[:500]}")
    return pfile


def _stage_tela_input_path(raw_path: str, staged_files: list[Path], prefix: str = "in") -> str:
    """Ensures an existing input file path passed to tela.exe is ASCII-safe on Chinese GBK Windows.

    Prefers Windows 8.3 short paths (zero copy); falls back to a zero-space NTFS hardlink
    (or copy across volumes) inside `_safe_tela_io_dir()` when 8.3 names are disabled.
    """
    os_mod = app_attr("os", os)
    val = (raw_path or "").strip()
    if os_mod.name != "nt" or not val or val.isascii():
        return raw_path
    short_p = app_attr("_win_short_path", _win_short_path)(val)
    if short_p and short_p.isascii():
        return short_p
    src = Path(val)
    if not src.is_file():
        return raw_path
    ext = re.sub(r"[^a-zA-Z0-9.]", "", src.suffix) or ".bin"
    if not ext.startswith("."):
        ext = ".bin"
    stage_dir = app_attr("_safe_tela_io_dir", _safe_tela_io_dir)()
    dst = stage_dir / f"{prefix}_{uuid.uuid4().hex[:10]}{ext}"
    try:
        os_mod.link(str(src), str(dst))
    except OSError:
        try:
            shutil.copy2(str(src), str(dst))
        except OSError:
            return raw_path
    staged_files.append(dst)
    return str(dst)


def _stage_tela_ref_spec(spec: str, staged_files: list[Path]) -> str:
    parsed = _parse_ref_item_modifiers(spec)
    clean_p = parsed["path"]
    if not clean_p or clean_p.isascii():
        return spec
    staged = app_attr("_stage_tela_input_path", _stage_tela_input_path)(clean_p, staged_files, prefix="ref")
    if staged == clean_p:
        return spec
    return _format_ref_spec_with_modifiers(
        staged,
        size_spec=parsed["size_spec"],
        win_spec=parsed["win_spec"],
        prompt_only=bool(parsed["prompt_only"]),
    )


def _stage_tela_colon_spec(spec: str, staged_files: list[Path], *, prefix: str) -> str:
    """Stages `<path_or_alias>[:suffix...]` when the head path is a non-ASCII local file."""
    val = (spec or "").strip()
    if not val or val.isascii():
        return spec
    head = val[2:] if (len(val) >= 2 and val[1] == ":" and val[0].isalpha()) else val
    colon_idx = head.find(":")
    if colon_idx >= 0:
        split_at = colon_idx + (2 if head is not val else 0)
        base = val[:split_at]
        suffix = val[split_at:]
    else:
        base = val
        suffix = ""
    if not base or base.isascii():
        return spec
    staged = app_attr("_stage_tela_input_path", _stage_tela_input_path)(base, staged_files, prefix=prefix)
    if staged == base:
        return spec
    return f"{staged}{suffix}"


def _stage_tela_mask_spec(spec: str, staged_files: list[Path]) -> str:
    val = (spec or "").strip()
    if not val or val.isascii():
        return spec
    m = re.search(r"((?::(?:invert|grow=\d+|feather=\d+))+)$", val, re.I)
    suffix = m.group(1) if m else ""
    base = val[: m.start()] if m else val
    staged = app_attr("_stage_tela_input_path", _stage_tela_input_path)(base, staged_files, prefix="mask")
    return f"{staged}{suffix}"


def _stage_tela_audio_spec(spec: str, staged_files: list[Path]) -> str:
    val = (spec or "").strip()
    if not val or val.lower() in ("forced", "generate", "none") or val.isascii():
        return spec
    m = re.search(r"(:[0-9]+(?:\.[0-9]+)?-[0-9]+(?:\.[0-9]+)?)$", val)
    suffix = m.group(1) if m else ""
    base = val[: m.start()] if m else val
    staged = app_attr("_stage_tela_input_path", _stage_tela_input_path)(base, staged_files, prefix="aud")
    return f"{staged}{suffix}"


def _stage_tela_cmd_for_windows(cmd: list[str]) -> tuple[list[str], list[Path]]:
    """Normalizes non-ASCII Windows CLI args for `tela.exe` (handles GBK/CP936 engines <= v0.5.18)."""
    os_mod = app_attr("os", os)
    if os_mod.name != "nt" or not cmd:
        return list(cmd), []
    exe_name = Path(str(cmd[0])).name.lower()
    if exe_name not in ("tela.exe", "tela"):
        return list(cmd), []

    short_fn = app_attr("_win_short_path", _win_short_path)
    stage_in = app_attr("_stage_tela_input_path", _stage_tela_input_path)
    stage_ref = app_attr("_stage_tela_ref_spec", _stage_tela_ref_spec)
    stage_colon = app_attr("_stage_tela_colon_spec", _stage_tela_colon_spec)
    stage_mask = app_attr("_stage_tela_mask_spec", _stage_tela_mask_spec)
    stage_audio = app_attr("_stage_tela_audio_spec", _stage_tela_audio_spec)
    write_prompt = app_attr("_write_utf8_prompt_file", _write_utf8_prompt_file)

    out = list(cmd)
    staged_files: list[Path] = []
    i = 1
    while i < len(out):
        flag = out[i]
        if i + 1 >= len(out):
            break
        val = out[i + 1]
        if flag in ("--models", "--spill-dir"):
            if val and not val.isascii():
                out[i + 1] = short_fn(val) or val
            i += 2
        elif flag in ("-i", "--input", "--first-frame", "--last-frame", "--canvas", "--in", "--dub", "--from", "--plato-key"):
            out[i + 1] = stage_in(val, staged_files, prefix="in")
            i += 2
        elif flag == "--extend":
            out[i + 1] = stage_colon(val, staged_files, prefix="ext")
            i += 2
        elif flag == "--ref":
            out[i + 1] = stage_ref(val, staged_files)
            i += 2
        elif flag == "--mask":
            out[i + 1] = stage_mask(val, staged_files)
            i += 2
        elif flag == "--audio":
            out[i + 1] = stage_audio(val, staged_files)
            i += 2
        elif flag == "--control":
            out[i + 1] = stage_in(val, staged_files, prefix="ctrl")
            i += 2
        elif flag == "--controlnet":
            out[i + 1] = stage_colon(val, staged_files, prefix="cn")
            i += 2
        elif flag == "--lora":
            out[i + 1] = stage_colon(val, staged_files, prefix="lora")
            i += 2
        elif flag == "--latent-upscaler":
            out[i + 1] = stage_colon(val, staged_files, prefix="lup")
            i += 2
        elif flag == "--dial":
            out[i + 1] = stage_colon(val, staged_files, prefix="dial")
            i += 2
        elif flag == "--preview":
            if (
                val
                and val not in ("auto", "on", "off", "vae", "linear")
                and not val.startswith(("auto:", "on:", "vae:"))
                and not val.isascii()
            ):
                out[i + 1] = stage_colon(val, staged_files, prefix="prv")
            i += 2
        elif flag in ("--prompt", "--prompt-neg"):
            if val and not val.startswith("@") and not val.isascii():
                pfile = write_prompt("cli_prompt", val)
                staged_files.append(pfile)
                out[i + 1] = f"@{pfile}"
            i += 2
        else:
            i += 1
    return out, staged_files


def _prepare_shots_for_tela(
    norm_shots: list[dict[str, Any]],
    *,
    force_windows_compat: bool | None = None,
) -> tuple[list[dict[str, Any]], list[Path]]:
    """Makes storyboard `shots.json` safe on Chinese GBK Windows (`tela <= 0.5.18` & `>= 0.5.19`).

    Older `tela.exe` builds probe inline `shots[*].prompt` strings via `std::filesystem::is_regular_file`
    under Windows CP_ACP (GBK), throwing `No mapping for the Unicode character exists in the target
    multi-byte code page.` on UTF-8 Chinese/fullwidth prompts. Writing non-ASCII shot prompts to
    pure-ASCII `@file` UTF-8 paths bypasses bare-string path probing on all `tela` versions.
    """
    os_mod = app_attr("os", os)
    use_win = (os_mod.name == "nt") if force_windows_compat is None else bool(force_windows_compat)
    write_prompt = app_attr("_write_utf8_prompt_file", _write_utf8_prompt_file)
    stage_in = app_attr("_stage_tela_input_path", _stage_tela_input_path)
    stage_ref = app_attr("_stage_tela_ref_spec", _stage_tela_ref_spec)

    prepared: list[dict[str, Any]] = []
    staged_files: list[Path] = []
    for idx, sh in enumerate(norm_shots or [], 1):
        obj = dict(sh)
        if use_win:
            for pkey in ("prompt", "prompt_neg"):
                pval = obj.get(pkey)
                if isinstance(pval, str) and pval.strip() and not pval.strip().startswith("@") and not pval.isascii():
                    pfile = write_prompt(f"shot{idx}_{pkey}", pval)
                    staged_files.append(pfile)
                    obj[pkey] = f"@{pfile}"
            for fkey in ("first_frame", "last_frame"):
                fval = obj.get(fkey)
                if isinstance(fval, str) and fval.strip() and not fval.isascii():
                    obj[fkey] = stage_in(fval, staged_files, prefix=f"shot{idx}_{fkey}")
            rval = obj.get("ref")
            if isinstance(rval, str) and rval.strip() and not rval.isascii():
                obj["ref"] = stage_ref(rval, staged_files)
            elif isinstance(rval, list):
                obj["ref"] = [
                    stage_ref(x, staged_files) if isinstance(x, str) and not x.isascii() else x
                    for x in rval
                ]
        prepared.append(obj)
    return prepared, staged_files


# ==============================================================================
# Swap Prompt Formatting & Shared Execution Helpers
# ==============================================================================
_COMPLETE_PROMPT_RE = re.compile(
    r"<Video\s+\d+>|<Audio\s+\d+>|^\s*(subject_definitions:|integrated_multimodal_description:|For the target video|How the reference pictures align|#\s*H3|##\s*【)",
    re.IGNORECASE | re.MULTILINE,
)
_SWAP_WRAP_HEAD = "replace the "
_SWAP_WRAP_MID = " in <video 1> with a single character ("


def _is_complete_prompt(text: str) -> bool:
    return bool(_COMPLETE_PROMPT_RE.search(text or ""))


def _build_swap_prompt(
    *,
    role_desc: str,
    target_desc: str = "",
    char_type: str = "realistic",
    prompt_style: str = "concise",
    is_turnaround: bool = False,
    keep_bg: bool = True,
    blur_mode: str = "none",
    keep_audio: bool = True,
    extra_count: int = 0,
    extra_ref_roles: list[str] | tuple[str, ...] | None = None,
    swap_scene_note: str = "",
) -> str:
    desc = role_desc.strip()
    has_desc = bool(desc)
    if not has_desc:
        desc = "the character"
    target_raw = target_desc.strip()
    blurred = blur_mode != "none"
    if target_raw:
        target_short = f"the blurred {target_raw}" if blurred else f"the {target_raw}"
    else:
        target_short = "the blurred person" if blurred else "the main person"
    lead = {"cartoon_3d": "the 3D cartoon character", "anime": "the anime character"}.get(char_type, "the character")
    turnaround_note = (
        " (which is a multi-view character turnaround sheet of a single character; render only ONE character)"
        if is_turnaround
        else ""
    )
    roles_list = list(extra_ref_roles or [])
    extra_parts: list[str] = []
    for idx, pic_i in enumerate(range(2, extra_count + 2)):
        raw_role = str(roles_list[idx] if idx < len(roles_list) else "").strip()
        if raw_role and raw_role.lower() != "other":
            extra_parts.append(f"<Picture {pic_i}> ({describe_extra_ref_role(raw_role)})")
        else:
            extra_parts.append(f"<Picture {pic_i}>")
    extra_tags = ", ".join(extra_parts)
    extra_clause = f", incorporating details from {extra_tags}," if extra_tags else ","
    scene_note_clean = " ".join((swap_scene_note or "").split()).strip()
    scene_note_suffix = f" Scene direction: {scene_note_clean.rstrip('.')}." if scene_note_clean else ""

    if char_type == "cartoon_3d":
        retained = (
            "the 3D cartoon design, head-to-body proportions, limb length, surface texture and expression style "
            "from <Picture 1> are retained, without stretching into human proportions"
        )
        motion_tail = " onto its original compact cartoon body"
    elif char_type == "anime":
        retained = "the anime character design, facial style, hair, outfit and stylized proportions from <Picture 1> are retained"
        motion_tail = ""
    else:
        retained = "the face, hairstyle and outfit from <Picture 1> are retained"
        motion_tail = ""
    others = "other people, scene background, camera movement and lighting" if keep_bg else "other people and camera movement"

    if prompt_style == "h3_6section":
        lines = ["subject_definitions:", f"<Subject 1> is {lead} {desc} from <Picture 1>{turnaround_note}."]
        for idx, pic_i in enumerate(range(2, extra_count + 2)):
            raw_role = str(roles_list[idx] if idx < len(roles_list) else "").strip()
            lines.append(f"<Picture {pic_i}> provides {describe_extra_ref_role(raw_role)}.")
        lines += [
            f"<Subject 2> is {target_short} in <Video 1>, the one being replaced.",
            f"<Subject 3> is everything else in <Video 1>: the {others}.",
            "<Video 1> is the source video for the target video edit.",
        ]
        if keep_audio:
            lines.append("<Audio 1> is the synchronized audio track of <Video 1> and is reused in the target video.")
        compact_note = ", keeping its whole compact cartoon body in proportion" if char_type == "cartoon_3d" else ""
        lines += [
            "",
            "summary:",
            f"[video editing + reference generation{' + audio reuse' if keep_audio else ''}] The target video is an edited "
            "version of <Video 1>. <Subject 2> is fully replaced by <Subject 1>, who stands in the same position and "
            "performs the same actions. Everything else in <Subject 3> stays as it is in <Video 1>.",
            "",
            "retention_analysis:",
            f"<Subject 1> (appears in [Shot 1]): fully_preserved - {retained}.",
            "<Subject 2> (position, actions and blocking): attribute_transfer - the exact position, posture, movements "
            f"and timing of <Subject 2> are transferred onto <Subject 1>{motion_tail}.",
            f"<Subject 3> (appears in [Shot 1]): fully_preserved - the {others} stay exactly as in <Video 1>.",
        ]
        if keep_audio:
            lines.append("<Audio 1>: fully_copy - <Audio 1> is reused 1:1 as the target video's complete final audio track.")
        lines += [
            "",
            "detailed_description:",
            f"[Shot 1] In the same framing as <Video 1>, <Subject 1> ({desc}) stands exactly where {target_short} stood "
            f"and repeats the same actions with the same timing{compact_note}{extra_clause} {target_short} is fully "
            f"replaced by <Subject 1>. The {others} stay exactly as in <Video 1>.{scene_note_suffix}",
            "",
            "overall_soundscape:",
            "The audio of <Audio 1> continues unchanged throughout the video." if keep_audio else "Natural ambient sound matching the scene.",
            "",
            "non_diegetic_music:",
            "N/A",
        ]
        return "\n".join(lines)

    if not has_desc:
        return (
            f"Replace {target_short} in <Video 1> with the character shown in <Picture 1>{turnaround_note}{extra_clause} "
            f"strictly keeping the exact face, hairstyle, skin tone, and clothing from <Picture 1> consistent in every frame, "
            f"repeating the same actions and timing, and keeping the {others} from <Video 1>.{scene_note_suffix}"
        )

    return (
        f"Replace {target_short} in <Video 1> with a single character ({desc}) from <Picture 1>{turnaround_note}, "
        f"with {retained} consistently in every frame{extra_clause} repeating the same actions and timing, keeping the {others} from <Video 1>.{scene_note_suffix}"
    )


def _unwrap_nested_swap_prompt(prompt: str) -> str:
    text = (prompt or "").strip()
    low = text.lower()
    if not low.startswith(_SWAP_WRAP_HEAD):
        return text
    mid = low.find(_SWAP_WRAP_MID)
    if mid == -1:
        return text
    open_idx = mid + len(_SWAP_WRAP_MID) - 1
    depth = 0
    close_idx = -1
    for i in range(open_idx, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                close_idx = i
                break
    if close_idx == -1 or not text[close_idx + 1 :].lstrip().lower().startswith("from <picture 1>"):
        return text
    inner = text[open_idx + 1 : close_idx].strip()
    return inner if _is_complete_prompt(inner) else text


def _raise_if_plan_blocked(plan: dict[str, Any]) -> None:
    conflicts = plan.get("conflicts", []) + plan.get("model_conflicts", [])
    errs = [c["message"] for c in conflicts if c.get("severity") == "error"]
    if errs:
        raise RuntimeError("参数冲突拦截（防呆保护）：" + "；".join(errs))
    tasks = app_attr("TASKS", None)
    for c in plan.get("conflicts", []):
        if c.get("severity") == "warn" and tasks is not None:
            tasks.log(f"⚠ [{c['layer']}] {c['message']}")
    vp = plan.get("vram_plan") or {}
    if vp.get("summary") and tasks is not None:
        tasks.log(f"▶ 显存调度：{vp['summary']}")


def _refresh_doc_if_queued_stale(cfg: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
    if isinstance(doc, dict) and doc.get("_stale_while_busy"):
        return app_attr("run_tela_doctor", run_tela_doctor)(cfg.get("models_dir", ""), device=doc.get("gpu_device"))
    return doc


def _resolve_runtime_seed(seed: int | None, *, avoid: set[int] | None = None) -> int:
    """Resolve a runtime seed: preserve explicit >= 0 seeds, or roll a 31-bit OS CSPRNG seed for < 0."""
    s = int(seed if seed is not None else -1)
    if s >= 0:
        return s
    for _ in range(16):
        cand = secrets.randbelow(2_147_483_647) + 1
        if not avoid or cand not in avoid:
            return cand
    return secrets.randbelow(2_147_483_647) + 1


def _prepare_worker_seed(req: Any, requested_seed: int | None) -> tuple[Any, int, int]:
    """Resolve explicit vs random runtime seed and return `(run_req, actual_seed, orig_seed)`."""
    raw_req_seed = int(req.seed if req.seed is not None else -1)
    orig_seed = raw_req_seed if requested_seed is None else int(requested_seed)
    actual_seed = app_attr("_resolve_runtime_seed", _resolve_runtime_seed)(raw_req_seed)
    run_req = req.model_copy(update={"seed": actual_seed}) if actual_seed != raw_req_seed else req
    return run_req, actual_seed, orig_seed


def _resolve_worker_output_target(folder: str, out_name: str, auto_name: str, ext: str) -> tuple[Path, str, str]:
    """Resolve `(out_path, out_rel, out_url)` under `OUTPUT_DIR / folder`."""
    out_dir = Path(app_attr("OUTPUT_DIR", OUTPUT_DIR))
    sub_root = out_dir / folder
    out_path = resolve_out_path(sub_root, out_name, auto_name, ext)
    out_rel = out_path.resolve().relative_to(sub_root.resolve()).as_posix()
    out_url = outputs_url(out_path, out_dir) or (
        f"/outputs/{quote(folder, safe='')}/" + "/".join(quote(seg, safe="") for seg in out_rel.split("/"))
    )
    return out_path, out_rel, out_url


def _enforce_worker_integrity() -> None:
    try:
        app_attr("enforce_task_integrity_or_raise", enforce_task_integrity_or_raise)("worker")
    except HTTPException as exc:
        detail = exc.detail
        msg = detail.get("message") if isinstance(detail, dict) else str(detail or "完整性校验未通过")
        raise RuntimeError(str(msg or "完整性校验未通过")) from exc


_RELAYVSR_AUTO_CHUNK_THRESHOLD_SEC = 45.0
_RELAYVSR_DEFAULT_CHUNK_SEC = 30.0


_GENERATION_RENDER_FLAGS: frozenset[str] = frozenset(
    {
        "--checkpoint",
        "-c",
        "--model",
        "-m",
        "--prompt",
        "-p",
        "--prompt-file",
        "--frames",
        "-f",
        "--seconds",
        "--duration",
        "--steps",
        "--cfg",
        "--sampler",
        "--knots",
        "--ref",
        "--first-frame",
        "--last-frame",
        "--inpaint",
        "--mask",
        "--extend",
        "--dub",
        "--latent-upscaler",
        "--resume-latent",
        "--save-latent",
        "--lora",
        "--controlnet",
        "--dial",
        "--size",
        "-s",
    }
)


def _locate_relayvsr_io_indices(
    cmd: list[str],
    *,
    pixel_upscale_meta: dict[str, Any] | None = None,
) -> tuple[bool, int, int]:
    """Detects a standalone pixel-upscale RelayVSR command and returns `(is_relay, in_val_idx, out_val_idx)`."""
    if not cmd:
        return False, -1, -1
    if isinstance(pixel_upscale_meta, dict):
        if not (pixel_upscale_meta.get("is_standalone") and pixel_upscale_meta.get("is_relayvsr")):
            return False, -1, -1
        try:
            m_in = int(pixel_upscale_meta.get("input_index", -1))
            m_out = int(pixel_upscale_meta.get("output_index", -1))
        except (TypeError, ValueError):
            m_in = m_out = -1
        if (
            0 < m_in < len(cmd)
            and 0 < m_out < len(cmd)
            and str(cmd[m_in - 1]) in ("-i", "--input")
            and str(cmd[m_out - 1]) in ("-o", "--output")
        ):
            return True, m_in, m_out

    head = [str(c).lower() for c in cmd[:4]]
    has_upscale_sub = "upscale" in head
    has_render_sub = "render" in head
    if not (has_upscale_sub or has_render_sub):
        return False, -1, -1

    has_relay_upscaler = False
    value_flags = ("--upscaler", "--model", "-m") if has_upscale_sub else ("--upscaler",)
    prefix_flags = tuple(f"{f}=" for f in value_flags)
    for idx, raw_tok in enumerate(cmd):
        tok_low = str(raw_tok).lower()
        if tok_low in value_flags and idx + 1 < len(cmd):
            if "relayvsr" in str(cmd[idx + 1]).lower():
                has_relay_upscaler = True
                break
        elif tok_low.startswith(prefix_flags):
            if "relayvsr" in tok_low.split("=", 1)[1]:
                has_relay_upscaler = True
                break
    if not has_relay_upscaler:
        return False, -1, -1

    if not has_upscale_sub:
        for raw_tok in cmd:
            flag_key = str(raw_tok).split("=", 1)[0].strip().lower()
            if flag_key in _GENERATION_RENDER_FLAGS:
                return False, -1, -1

    in_idx = -1
    out_idx = -1
    for idx in range(len(cmd) - 1):
        tok = str(cmd[idx])
        if tok in ("-i", "--input") and in_idx < 0:
            in_idx = idx + 1
        elif tok in ("-o", "--output"):
            out_idx = idx + 1
    return (in_idx > 0 and out_idx > 0), in_idx, out_idx


def _unique_stage1_saved_path(out_path: Path) -> Path:
    """Returns a non-colliding sibling path for preserving a completed Stage 1 artifact."""
    suffix = out_path.suffix or ".mp4"
    cand = out_path.with_name(f"{out_path.stem}_stage1_saved{suffix}")
    idx = 1
    while cand.exists():
        cand = out_path.with_name(f"{out_path.stem}_stage1_saved_{idx}{suffix}")
        idx += 1
    return cand


def _is_readable_nonempty_file(path: Path | None) -> bool:
    """Returns True if `path` exists, is non-empty, and can be read without OSError."""
    if path is None:
        return False
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return False
        with path.open("rb") as fh:
            fh.read(1)
        return True
    except OSError:
        return False


_STAGE2_VERIFY_TIMEOUT_SEC = 60.0


def _has_valid_video_container_header(path: Path) -> bool:
    """Fast header sanity check catching non-video text/garbage even if ffprobe is unavailable."""
    try:
        with path.open("rb") as fh:
            hdr = fh.read(32)
    except OSError:
        return False
    ext = path.suffix.lower()
    if ext in (".mp4", ".mov", ".m4v"):
        return len(hdr) >= 12 and hdr[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"wide", b"skip")
    if ext in (".mkv", ".webm"):
        return len(hdr) >= 4 and hdr[:4] == b"\x1a\x45\xdf\xa3"
    if ext == ".avi":
        return len(hdr) >= 12 and hdr[:4] == b"RIFF" and hdr[8:12] == b"AVI "
    return len(hdr) > 0


def _parse_ffprobe_fps(raw_fps: Any) -> float:
    txt = str(raw_fps or "").strip()
    if not txt:
        return 0.0
    if "/" in txt:
        num_s, den_s = txt.split("/", 1)
        try:
            num_v = float(num_s)
            den_v = float(den_s)
            if den_v > 0 and num_v > 0 and math.isfinite(num_v) and math.isfinite(den_v):
                val = num_v / den_v
                return val if math.isfinite(val) and val > 0 else 0.0
        except ValueError:
            return 0.0
        return 0.0
    try:
        val = float(txt)
        return val if math.isfinite(val) and val > 0 else 0.0
    except ValueError:
        return 0.0


def _probe_audio_streams_coverage(
    ffprobe: str,
    media_path: Path,
    subproc_kw: dict[str, Any],
) -> tuple[str, str, list[dict[str, float | int]] | None]:
    """Probes ALL decodable audio streams' start, end, and covered duration; returns ('ok'|'missing'|'invalid'|'unverified', err, tracks)."""
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "a",
                "-count_frames",
                "-print_format",
                "json",
                "-show_entries",
                "stream=index,codec_type,sample_rate,channels,start_time,duration,nb_frames,nb_read_frames:format=duration,start_time:frame=stream_index,best_effort_timestamp_time,pkt_pts_time,pkt_dts_time,duration_time,pkt_duration_time",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_STAGE2_VERIFY_TIMEOUT_SEC,
            **subproc_kw,
        )
    except subprocess.TimeoutExpired:
        return "unverified", "音频流完整性校验超时", None
    except OSError:
        return "unverified", "音频流完整性校验执行失败", None

    if proc.returncode != 0:
        return "invalid", "成片音频流损坏或被截断", None
    stderr_low = (proc.stderr or "").strip().lower()
    if any(
        tok in stderr_low
        for tok in (
            "partial file",
            "invalid data",
            "moov atom not found",
            "truncated",
            "corrupt",
            "error reading",
            "end of file",
            "error while decoding",
            "channel element",
            "prediction is not allowed",
        )
    ):
        return "invalid", "成片音频流损坏或被截断", None
    try:
        data = json.loads(proc.stdout or "{}")
    except (json.JSONDecodeError, ValueError):
        return "invalid", "音频流探测失败或文件已损坏", None
    streams = data.get("streams") or []
    audio_streams = [st for st in streams if isinstance(st, dict) and st.get("codec_type") == "audio"]
    if not audio_streams:
        return "missing", "", []
    frames_list = data.get("frames") or []
    if not isinstance(frames_list, list):
        frames_list = []

    single_idx: int | None = None
    if len(audio_streams) == 1:
        try:
            single_idx = int(audio_streams[0].get("index")) if audio_streams[0].get("index") is not None else 0
        except (TypeError, ValueError):
            single_idx = 0
    frames_by_idx: dict[int, list[dict[str, Any]]] = {}
    for fr in frames_list:
        if not isinstance(fr, dict):
            continue
        raw_si = fr.get("stream_index")
        if raw_si is None or raw_si == "":
            if single_idx is not None:
                frames_by_idx.setdefault(single_idx, []).append(fr)
            continue
        try:
            frames_by_idx.setdefault(int(raw_si), []).append(fr)
        except (TypeError, ValueError):
            continue

    tracks: list[dict[str, float | int]] = []
    for pos, a_st in enumerate(audio_streams):
        try:
            st_idx = int(a_st.get("index")) if a_st.get("index") is not None else pos
        except (TypeError, ValueError):
            st_idx = pos
        st_frames = frames_by_idx.get(st_idx, [])
        try:
            nb_read_frames = int(a_st.get("nb_read_frames") or 0)
        except (TypeError, ValueError):
            nb_read_frames = 0
        if nb_read_frames <= 0:
            nb_read_frames = len(st_frames)
        if nb_read_frames <= 0:
            continue

        pts_list: list[float] = []
        valid_fdurs: list[float] = []
        max_ts: float | None = None
        last_dur_at_max: float | None = None
        last_pos_fdur: float | None = None
        for fr in st_frames:
            fdur_val: float | None = None
            for d_key in ("duration_time", "pkt_duration_time"):
                raw_d = fr.get(d_key)
                if raw_d is None or raw_d == "":
                    continue
                try:
                    dv = float(raw_d)
                    if math.isfinite(dv) and dv > 0:
                        fdur_val = dv
                        break
                except (TypeError, ValueError):
                    continue
            if fdur_val is not None:
                valid_fdurs.append(fdur_val)
                last_pos_fdur = fdur_val
            ts_val: float | None = None
            for t_key in ("best_effort_timestamp_time", "pkt_pts_time", "pkt_dts_time"):
                raw_t = fr.get(t_key)
                if raw_t is None or raw_t == "":
                    continue
                try:
                    tv = float(raw_t)
                    if math.isfinite(tv):
                        ts_val = tv
                        break
                except (TypeError, ValueError):
                    continue
            if ts_val is not None:
                pts_list.append(ts_val)
                if max_ts is None or ts_val >= max_ts:
                    max_ts = ts_val
                    last_dur_at_max = fdur_val

        if not pts_list:
            return "unverified", "无法读取音轨解码帧时间戳，暂无法确认音频完整覆盖", None

        first_ts = min(pts_list)
        last_ts = max_ts if max_ts is not None else first_ts
        last_dur = last_dur_at_max if last_dur_at_max is not None else (last_pos_fdur if last_pos_fdur is not None else 0.025)
        last_end_ts = last_ts + last_dur
        decoded_span = last_end_ts - first_ts
        if len(valid_fdurs) >= max(1, int(len(pts_list) * 0.9)):
            covered_dur = min(decoded_span, sum(valid_fdurs))
        else:
            covered_dur = decoded_span

        stream_dur = 0.0
        try:
            sdv = float(a_st.get("duration") or 0.0)
            if math.isfinite(sdv) and sdv > 0:
                stream_dur = sdv
        except (TypeError, ValueError):
            stream_dur = 0.0

        tracks.append(
            {
                "stream_index": st_idx,
                "nb_read_frames": nb_read_frames,
                "first_ts": first_ts,
                "last_end_ts": last_end_ts,
                "covered_dur": covered_dur,
                "stream_dur": stream_dur,
            }
        )

    if not tracks:
        return "missing", "音频流无可解码帧", []
    return "ok", "", tracks


def _verify_stage2_output_media(
    out_path: Path,
    stage1_path: Path,
    *,
    expect_audio: bool = True,
    audio_cap_sec: float | None = None,
) -> tuple[str, str]:
    """Verifies Stage 2 output integrity; returns ('verified'|'invalid'|'unverified', reason)."""
    if not _is_readable_nonempty_file(out_path):
        return "invalid", "输出文件缺失或为空"
    ext = out_path.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
        img_meta = app_attr("probe_media_file", probe_media_file)(out_path)
        if not img_meta.get("probed") or int(img_meta.get("width") or 0) <= 0 or int(img_meta.get("height") or 0) <= 0:
            return "invalid", "媒体探测失败或缺少有效画面"
        try:
            from PIL import Image

            with Image.open(out_path) as im:
                im.verify()
            with Image.open(out_path) as im2:
                im2.load()
        except Exception:
            return "invalid", "媒体探测失败或图片已损坏"
        return "verified", ""

    if not _is_video_path(str(out_path)):
        return "verified", ""

    if not _has_valid_video_container_header(out_path):
        return "invalid", "视频容器头损坏或无效"

    ffprobe = app_attr("find_tool", find_tool)("ffprobe")
    if not ffprobe:
        return "unverified", "未找到 ffprobe，无法校验视频流完整性"

    subproc_kw: dict[str, Any] = {"creationflags": no_window_flags()} if os.name == "nt" else {}
    # Pass 1: fast packet pre-screen + container metadata.
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-count_packets",
                "-print_format",
                "json",
                "-show_entries",
                "stream=codec_type,width,height,r_frame_rate,avg_frame_rate,nb_frames,nb_read_packets,duration,start_time",
                "-show_entries",
                "format=duration,start_time",
                str(out_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_STAGE2_VERIFY_TIMEOUT_SEC,
            **subproc_kw,
        )
    except subprocess.TimeoutExpired:
        return "unverified", "视频流完整性校验超时"
    except OSError:
        return "unverified", "视频流完整性校验执行失败"

    if proc.returncode != 0:
        return "invalid", "媒体探测失败或文件已损坏"
    stderr_low = (proc.stderr or "").strip().lower()
    if any(
        tok in stderr_low
        for tok in (
            "partial file",
            "invalid data",
            "moov atom not found",
            "truncated",
            "corrupt",
            "error reading",
            "end of file",
            "invalid nal",
        )
    ):
        return "invalid", "成片视频流不完整或文件被截断"
    try:
        data = json.loads(proc.stdout or "{}")
    except (json.JSONDecodeError, ValueError):
        return "invalid", "媒体探测失败或文件已损坏"
    streams = data.get("streams") or []
    v_st = next((st for st in streams if isinstance(st, dict) and st.get("codec_type") == "video"), None)
    if v_st is None or int(v_st.get("width") or 0) <= 0 or int(v_st.get("height") or 0) <= 0:
        return "invalid", "媒体探测失败或缺少有效画面"

    try:
        nb_read_packets = int(v_st.get("nb_read_packets") or 0)
    except (TypeError, ValueError):
        nb_read_packets = 0
    if nb_read_packets <= 0:
        return "invalid", "成片缺少可读视频帧"

    try:
        declared_frames = int(v_st.get("nb_frames") or 0)
    except (TypeError, ValueError):
        declared_frames = 0

    out_fps = _parse_ffprobe_fps(v_st.get("avg_frame_rate")) or _parse_ffprobe_fps(v_st.get("r_frame_rate")) or 24.0
    frame_tol = max(2, int(round(out_fps * 0.25)))
    if declared_frames > 0 and nb_read_packets < declared_frames - frame_tol:
        return "invalid", f"成片可读视频帧数不足（实读 {nb_read_packets}f < 标称 {declared_frames}f）"

    s1_meta = app_attr("probe_media_file", probe_media_file)(stage1_path)
    if not s1_meta.get("probed"):
        return "unverified", "一阶段视频探测失败，无法比对成片时长与帧数"

    s1_fps = float(s1_meta.get("fps") or 0.0) or 24.0
    s1_dur = float(s1_meta.get("video_duration") or s1_meta.get("duration") or 0.0)
    s1_frames = int(s1_meta.get("nb_frames") or 0)
    dur_tol = max(0.5, 2.0 / max(s1_fps, 1.0))
    cmp_frame_tol = max(2, int(round(s1_fps * 0.25)))
    if s1_frames > 0 and nb_read_packets < s1_frames - cmp_frame_tol:
        return "invalid", f"成片视频帧数异常（{nb_read_packets}f < 一阶段 {s1_frames}f）"

    # Pass 2: actual decoded frames and display timestamp coverage (VFR-safe, catches missing leading keyframes).
    try:
        proc2 = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-count_frames",
                "-print_format",
                "json",
                "-show_entries",
                "stream=codec_type,nb_frames,nb_read_frames,duration,start_time:format=duration,start_time:frame=best_effort_timestamp_time,pkt_pts_time,pkt_dts_time,duration_time,pkt_duration_time",
                str(out_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_STAGE2_VERIFY_TIMEOUT_SEC,
            **subproc_kw,
        )
    except subprocess.TimeoutExpired:
        return "unverified", "视频流完整性校验超时"
    except OSError:
        return "unverified", "视频流完整性校验执行失败"

    if proc2.returncode != 0:
        return "invalid", "媒体探测失败或文件已损坏"
    stderr2_low = (proc2.stderr or "").strip().lower()
    if any(
        tok in stderr2_low
        for tok in (
            "partial file",
            "invalid data",
            "moov atom not found",
            "truncated",
            "corrupt",
            "error reading",
            "end of file",
            "invalid nal",
            "missing picture",
            "non-existing pps",
            "error while decoding",
        )
    ):
        return "invalid", "成片视频流不完整或文件被截断"
    try:
        data2 = json.loads(proc2.stdout or "{}")
    except (json.JSONDecodeError, ValueError):
        return "invalid", "媒体探测失败或文件已损坏"
    streams2 = data2.get("streams") or []
    v_st2 = next((st for st in streams2 if isinstance(st, dict) and st.get("codec_type") == "video"), None)
    if v_st2 is None:
        return "invalid", "媒体探测失败或缺少有效画面"
    frames_list = data2.get("frames") or []
    if not isinstance(frames_list, list):
        frames_list = []

    try:
        nb_read_frames = int(v_st2.get("nb_read_frames") or 0)
    except (TypeError, ValueError):
        nb_read_frames = 0
    if nb_read_frames <= 0:
        nb_read_frames = len(frames_list)
    if nb_read_frames <= 0:
        return "invalid", "成片缺少可解码视频帧"

    if declared_frames > 0 and nb_read_frames < declared_frames - frame_tol:
        return "invalid", f"成片可解码视频帧数不足（可解码 {nb_read_frames}f < 标称 {declared_frames}f）"
    if s1_frames > 0 and nb_read_frames < s1_frames - cmp_frame_tol:
        return "invalid", f"成片可解码视频帧数异常（{nb_read_frames}f < 一阶段 {s1_frames}f）"

    pts_list: list[float] = []
    valid_fdurs: list[float] = []
    max_ts: float | None = None
    last_dur_at_max: float | None = None
    last_pos_fdur: float | None = None
    for fr in frames_list:
        if not isinstance(fr, dict):
            continue
        fdur_val: float | None = None
        for d_key in ("duration_time", "pkt_duration_time"):
            raw_d = fr.get(d_key)
            if raw_d is None or raw_d == "":
                continue
            try:
                dv = float(raw_d)
                if math.isfinite(dv) and dv > 0:
                    fdur_val = dv
                    break
            except (TypeError, ValueError):
                continue
        if fdur_val is not None:
            valid_fdurs.append(fdur_val)
            last_pos_fdur = fdur_val
        ts_val: float | None = None
        for t_key in ("best_effort_timestamp_time", "pkt_pts_time", "pkt_dts_time"):
            raw_t = fr.get(t_key)
            if raw_t is None or raw_t == "":
                continue
            try:
                tv = float(raw_t)
                if math.isfinite(tv):
                    ts_val = tv
                    break
            except (TypeError, ValueError):
                continue
        if ts_val is not None:
            pts_list.append(ts_val)
            if max_ts is None or ts_val >= max_ts:
                max_ts = ts_val
                last_dur_at_max = fdur_val

    if not pts_list:
        if s1_dur > 0:
            return "unverified", "无法读取成片解码帧时间戳，暂无法确认画面完整覆盖"
        return "verified", ""

    first_ts = min(pts_list)
    last_ts = max_ts if max_ts is not None else first_ts
    last_dur = last_dur_at_max if last_dur_at_max is not None else (last_pos_fdur if last_pos_fdur is not None else (1.0 / max(out_fps, 1.0)))
    decoded_span = (last_ts + last_dur) - first_ts
    if len(valid_fdurs) >= max(1, int(len(pts_list) * 0.9)):
        covered_dur = min(decoded_span, sum(valid_fdurs))
    else:
        covered_dur = decoded_span

    out_start = 0.0
    for cand_start in (v_st.get("start_time"), (data.get("format") or {}).get("start_time")):
        if cand_start is None or cand_start == "":
            continue
        try:
            sv = float(cand_start)
            if math.isfinite(sv):
                out_start = max(0.0, sv)
                break
        except (TypeError, ValueError):
            continue
    if first_ts - out_start > dur_tol:
        return "invalid", f"成片首帧显示时间异常（首个可解码帧位于 {first_ts:.2f}s）"

    out_dur = 0.0
    for cand_dur in (v_st.get("duration"), (data.get("format") or {}).get("duration")):
        try:
            dv = float(cand_dur or 0.0)
            if math.isfinite(dv) and dv > 0:
                out_dur = dv
                break
        except (TypeError, ValueError):
            continue

    if s1_dur > 0 and covered_dur < s1_dur - dur_tol:
        return "invalid", f"成片可解码时长不足（{covered_dur:.2f}s < 一阶段 {s1_dur:.2f}s）"
    if s1_dur > 0 and out_dur > 0 and out_dur < s1_dur - dur_tol:
        return "invalid", f"成片视频时长异常（{out_dur:.2f}s < 一阶段 {s1_dur:.2f}s）"

    if expect_audio and bool(s1_meta.get("has_audio")):
        s1_aud_st, s1_aud_err, s1_tracks = _probe_audio_streams_coverage(ffprobe, stage1_path, subproc_kw)
        if s1_aud_st == "unverified":
            return "unverified", f"一阶段音频探测无法完成（{s1_aud_err}），暂无法确认成片音轨完整性"
        if s1_aud_st == "invalid":
            return "unverified", "一阶段音轨探测异常，暂无法比对成片音频完整性"
        cap_val = float(audio_cap_sec) if (audio_cap_sec is not None and float(audio_cap_sec) > 0) else 0.0
        s1_active: list[dict[str, float]] = []
        for t in (s1_tracks or []):
            s1_first = float(t["first_ts"])
            s1_end = float(t["last_end_ts"])
            s1_cov = float(t["covered_dur"])
            s1_sdur = float(t["stream_dur"])
            if s1_cov <= 0:
                continue
            if cap_val > 0:
                if s1_first >= cap_val:
                    continue
                eff_end = min(s1_end, cap_val)
                eff_span = max(0.0, eff_end - s1_first)
                eff_cov = min(s1_cov, eff_span)
                eff_sdur = min(s1_sdur, cap_val) if s1_sdur > 0 else 0.0
                if eff_cov <= 0:
                    continue
            else:
                eff_end = s1_end
                eff_cov = s1_cov
                eff_sdur = s1_sdur
            s1_active.append(
                {
                    "first_ts": s1_first,
                    "last_end_ts": eff_end,
                    "covered_dur": eff_cov,
                    "stream_dur": eff_sdur,
                }
            )
        if s1_aud_st == "ok" and s1_active:
            out_aud_st, out_aud_err, out_tracks = _probe_audio_streams_coverage(ffprobe, out_path, subproc_kw)
            if out_aud_st == "unverified":
                return "unverified", out_aud_err
            if out_aud_st == "invalid":
                return "invalid", out_aud_err
            if out_aud_st == "missing" or not out_tracks:
                if len(s1_active) == 1:
                    return "invalid", "成片缺失音轨，一阶段包含有效音频"
                return "invalid", f"成片音轨数量不足（仅 0 条 < 一阶段 {len(s1_active)} 条）"
            if len(out_tracks) < len(s1_active):
                return "invalid", f"成片音轨数量不足（仅 {len(out_tracks)} 条 < 一阶段 {len(s1_active)} 条）"
            for track_idx, (s1_t, out_t) in enumerate(zip(s1_active, out_tracks), 1):
                s1_aud_cov = float(s1_t["covered_dur"])
                aud_tol = max(0.35, min(0.5, s1_aud_cov * 0.15)) if s1_aud_cov >= 1.0 else max(0.15, s1_aud_cov * 0.25)
                prefix = f"成片第 {track_idx} 条音轨" if len(s1_active) > 1 else "成片音轨"
                if float(out_t["first_ts"]) > float(s1_t["first_ts"]) + aud_tol:
                    return (
                        "invalid",
                        f"{prefix}起始时间异常（首帧 {float(out_t['first_ts']):.2f}s > 预期 {float(s1_t['first_ts']):.2f}s）",
                    )
                if float(out_t["last_end_ts"]) < float(s1_t["last_end_ts"]) - aud_tol:
                    return (
                        "invalid",
                        f"{prefix}结束时间异常（结束于 {float(out_t['last_end_ts']):.2f}s < 预期 {float(s1_t['last_end_ts']):.2f}s）",
                    )
                if float(out_t["covered_dur"]) < s1_aud_cov - aud_tol:
                    return (
                        "invalid",
                        f"{prefix}时长不足（{float(out_t['covered_dur']):.2f}s < 预期 {s1_aud_cov:.2f}s）",
                    )
                if (
                    float(s1_t["stream_dur"]) > 0
                    and float(out_t["stream_dur"]) > 0
                    and float(out_t["stream_dur"]) < float(s1_t["stream_dur"]) - aud_tol
                ):
                    return (
                        "invalid",
                        f"{prefix}时长不足（{float(out_t['stream_dur']):.2f}s < 预期 {float(s1_t['stream_dur']):.2f}s）",
                    )
    return "verified", ""


def _preserve_stage1_artifact(stage2_tmp_p: Path, out_path: Path) -> Path:
    """Moves a completed Stage 1 intermediate video (+ sidecars + .meta.json) to a unique sibling path."""
    saved_p = _unique_stage1_saved_path(out_path)
    try:
        _move_with_copy_fallback(stage2_tmp_p, saved_p)
        extra_pairs = list(_tela_sidecar_pairs(stage2_tmp_p, saved_p))
        src_meta = stage2_tmp_p.with_suffix(".meta.json")
        dst_meta = saved_p.with_suffix(".meta.json")
        extra_pairs.append((src_meta, dst_meta))
        for src_sc, dst_sc in extra_pairs:
            if src_sc.is_file() and src_sc != dst_sc:
                try:
                    _move_with_copy_fallback(src_sc, dst_sc)
                except OSError:
                    pass
        return saved_p
    except OSError:
        return stage2_tmp_p


def _attach_preserved_stage1_and_raise(
    kind: str,
    plan: dict[str, Any],
    req: Any,
    eff: dict[str, Any],
    actual_seed: int,
    orig_seed: int,
    prompt_text: str,
    base_err_msg: str,
    *,
    cause: BaseException | None = None,
) -> None:
    """Records Stage 1 preservation metadata and raises RuntimeError with `preserved_stage1` attached."""
    saved_s1 = str(plan.get("_preserved_stage1_path") or "").strip()
    if saved_s1:
        saved_p = Path(saved_s1)
        out_dir = Path(app_attr("OUTPUT_DIR", OUTPUT_DIR))
        saved_url = outputs_url(saved_p, out_dir)
        meta_p = saved_p.with_suffix(".meta.json")
        if saved_p.is_file() and not meta_p.is_file():
            try:
                app_attr("_write_output_meta", _write_output_meta)(saved_p, {
                    "kind": kind,
                    "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
                    "preserved_stage1": True,
                    "checkpoint": str(eff.get("checkpoint") or ""),
                    "lora": str(eff.get("lora") or ""),
                    "size": str(eff.get("stage2_size") or eff.get("size") or ""),
                    "seed": actual_seed,
                    "requested_seed": orig_seed,
                    "prompt": prompt_text,
                    "params": {**req.model_dump(), "seed": orig_seed},
                })
            except Exception:
                pass
        exc = RuntimeError(f"{base_err_msg}（已保留阶段 1 视频：{saved_p.name}）")
        setattr(
            exc,
            "preserved_stage1",
            {
                "path": str(saved_p),
                "url": saved_url,
                "name": saved_p.name,
            },
        )
        if cause is not None:
            raise exc from cause
        raise exc
    if cause is not None:
        raise RuntimeError(base_err_msg) from cause
    raise RuntimeError(base_err_msg)


def _run_tela_cmd_with_relayvsr_chunking(
    cmd: list[str],
    *,
    tasks: Any,
    runtime_env: dict[str, str],
    tela_caps: dict[str, Any] | None = None,
    chunk_mode: str = "auto",
    chunk_sec_override: float = 0.0,
    overlap_frames: int = 0,
    pixel_upscale_meta: dict[str, Any] | None = None,
    chunk_exec_info: dict[str, Any] | None = None,
) -> int:
    """Runs a Tela CLI command; uses native O(1) RelayVSR streaming on tela>=0.5.26 or FFmpeg chunking fallback/custom."""
    is_relay, in_idx, out_idx = _locate_relayvsr_io_indices(cmd, pixel_upscale_meta=pixel_upscale_meta)
    if not is_relay or tasks is None:
        if tasks is not None:
            serve_rc = TELA_SERVE.try_run_render_cmd(
                cmd,
                cfg=app_attr("load_config", load_config)(),
                log_cb=tasks.log,
                cancel_cb=lambda: bool(getattr(tasks, "cancel_flag", False)),
            )
            if serve_rc is not None:
                return serve_rc
        return tasks.run_cmd(cmd, env=runtime_env, capture_tela_hud=True)

    mode_low = (chunk_mode or "auto").strip().lower()
    if mode_low not in ("auto", "custom", "off"):
        mode_low = "auto"
    raw_chunk_env = os.environ.get("TELA_RELAYVSR_CHUNK_SEC", "").strip()
    if mode_low == "off":
        return tasks.run_cmd(cmd, env=runtime_env, capture_tela_hud=True)

    streaming_native = bool((tela_caps or {}).get("relayvsr_streaming", False))
    if mode_low == "auto" and not raw_chunk_env and streaming_native:
        tasks.log("检测到 tela v0.5.26+ 原生 O(1) 流式 RelayVSR，已启用单遍直通（免切片无缝拼接）。")
        return tasks.run_cmd(cmd, env=runtime_env, capture_tela_hud=True)

    if mode_low == "custom":
        try:
            chunk_sec = max(5.0, min(300.0, float(chunk_sec_override or _RELAYVSR_DEFAULT_CHUNK_SEC)))
        except (TypeError, ValueError):
            chunk_sec = _RELAYVSR_DEFAULT_CHUNK_SEC
        ov_frames = max(0, min(24, int(overlap_frames or 0)))
    else:
        try:
            chunk_sec = float(raw_chunk_env) if raw_chunk_env else _RELAYVSR_DEFAULT_CHUNK_SEC
        except ValueError:
            chunk_sec = _RELAYVSR_DEFAULT_CHUNK_SEC
        ov_frames = max(0, min(24, int(overlap_frames or 0)))
    if chunk_sec <= 0:
        return tasks.run_cmd(cmd, env=runtime_env, capture_tela_hud=True)

    in_path = Path(str(cmd[in_idx]))
    out_path = Path(str(cmd[out_idx]))
    if not in_path.is_file() or not _is_video_path(str(in_path)):
        return tasks.run_cmd(cmd, env=runtime_env, capture_tela_hud=True)

    meta = app_attr("probe_media_file", probe_media_file)(in_path)
    fps = float(meta.get("fps") or 0.0) or 24.0
    in_nb_frames = int(meta.get("nb_frames") or 0)
    video_dur = float(meta.get("video_duration") or 0.0)
    if video_dur <= 0:
        if in_nb_frames > 0 and fps > 0:
            video_dur = float(in_nb_frames) / fps
        else:
            video_dur = float(meta.get("duration") or 0.0)
    threshold = chunk_sec * 1.05 if mode_low == "custom" else max(_RELAYVSR_AUTO_CHUNK_THRESHOLD_SEC, chunk_sec * 1.35)
    if video_dur <= threshold:
        if mode_low == "custom":
            exact_within = (
                in_nb_frames > 0 and in_nb_frames <= int(round(chunk_sec * fps))
            ) or (in_nb_frames <= 0 and video_dur <= chunk_sec + 1e-3)
            if exact_within:
                tasks.log(f"视频时长 ({video_dur:.2f}s) 不超过自定义分段时长 ({chunk_sec:g}s)，无需分段，按整段执行。")
            else:
                tasks.log(
                    f"视频时长 ({video_dur:.2f}s) 仅略高于自定义分段时长 ({chunk_sec:g}s，在 5% 尾段容差 {threshold:.2f}s 内)，无需拆出极短尾段，按整段执行。"
                )
        return tasks.run_cmd(cmd, env=runtime_env, capture_tela_hud=True)

    ffmpeg = app_attr("find_tool", find_tool)("ffmpeg")
    if not ffmpeg:
        if mode_low == "custom":
            tasks.log("未找到 FFmpeg，无法按自定义分段切分视频。")
            return 1
        return tasks.run_cmd(cmd, env=runtime_env, capture_tela_hud=True)

    chunk_dir = _safe_tela_io_dir() / f"relay_seg_{secrets.token_hex(4)}"
    try:
        chunk_dir.mkdir(parents=True, exist_ok=True)
        subproc_kw: dict[str, Any] = {"creationflags": no_window_flags()} if os.name == "nt" else {}
        segments: list[Path] = []
        trim_leading_frames: list[int] = []
        split_err = ""
        if ov_frames > 0:
            if in_nb_frames > 0:
                chunk_frames = max(1, int(round(chunk_sec * fps)))
                seg_idx = 0
                cur_frame = 0
                while cur_frame < in_nb_frames:
                    lead_ov = 0 if seg_idx == 0 else min(ov_frames, cur_frame)
                    extract_start_f = cur_frame - lead_ov
                    end_f = min(in_nb_frames, cur_frame + chunk_frames)
                    seg_p = chunk_dir / f"seg_{seg_idx:03d}.mp4"
                    split_res = subprocess.run(
                        [
                            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                            "-i", str(in_path),
                            "-map", "0:v:0", "-an",
                            "-vf", f"trim=start_frame={extract_start_f}:end_frame={end_f},setpts=PTS-STARTPTS",
                            "-c:v", "libx264", "-crf", "12", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                            str(seg_p),
                        ],
                        capture_output=True, text=True, timeout=600, **subproc_kw,
                    )
                    if split_res.returncode != 0 or not seg_p.is_file():
                        split_err = (split_res.stderr or "").strip()[:200]
                        segments = []
                        break
                    segments.append(seg_p)
                    trim_leading_frames.append(lead_ov)
                    cur_frame += chunk_frames
                    seg_idx += 1
            else:
                ov_sec = ov_frames / max(fps, 1.0)
                seg_idx = 0
                cur_start = 0.0
                while cur_start < video_dur - 0.05:
                    lead_ov = 0 if seg_idx == 0 else ov_frames
                    extract_start = max(0.0, cur_start - (ov_sec if seg_idx > 0 else 0.0))
                    seg_end = min(video_dur, cur_start + chunk_sec)
                    seg_len = max(0.1, seg_end - extract_start)
                    seg_p = chunk_dir / f"seg_{seg_idx:03d}.mp4"
                    split_res = subprocess.run(
                        [
                            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                            "-ss", f"{extract_start:.6f}", "-t", f"{seg_len:.6f}",
                            "-i", str(in_path),
                            "-map", "0:v:0", "-an",
                            "-c:v", "libx264", "-crf", "12", "-preset", "ultrafast",
                            str(seg_p),
                        ],
                        capture_output=True, text=True, timeout=600, **subproc_kw,
                    )
                    if split_res.returncode != 0 or not seg_p.is_file():
                        split_err = (split_res.stderr or "").strip()[:200]
                        segments = []
                        break
                    segments.append(seg_p)
                    trim_leading_frames.append(lead_ov)
                    cur_start += chunk_sec
                    seg_idx += 1
        else:
            delta = min(0.05, 0.5 / max(fps, 1.0))
            seg_pattern = str(chunk_dir / "seg_%03d.mp4")
            split_res = subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(in_path),
                    "-map", "0:v:0", "-an",
                    "-c:v", "libx264", "-crf", "12", "-preset", "ultrafast",
                    "-sc_threshold", "0",
                    "-force_key_frames", f"expr:gte(t,n_forced*{chunk_sec:g})",
                    "-f", "segment", "-segment_time", f"{chunk_sec:g}",
                    "-segment_time_delta", f"{delta:.6f}",
                    "-reset_timestamps", "1",
                    seg_pattern,
                ],
                capture_output=True,
                text=True,
                timeout=600,
                **subproc_kw,
            )
            segments = sorted(chunk_dir.glob("seg_*.mp4"))
            trim_leading_frames = [0] * len(segments)
            if split_res.returncode != 0:
                split_err = (split_res.stderr or "").strip()[:200]

        if split_err or len(segments) < 2:
            if mode_low == "custom":
                tasks.log(
                    f"自定义分段超分（每段 {chunk_sec:g}s）切分失败或分段不足（仅 {len(segments)} 段），"
                    f"已中止以避免静默退回整段执行：{split_err or 'segment count < 2'}"
                )
                return 1
            tasks.log(f"自动分段切分未产生多段（{len(segments)} 段），回退整段执行。")
            return tasks.run_cmd(cmd, env=runtime_env, capture_tela_hud=True)

        total = len(segments)
        ov_note = f"，重叠 {ov_frames} 帧" if ov_frames > 0 else ""
        tasks.log(f"检测到长视频（{video_dur:.1f}s），RelayVSR 启用分段超分（共 {total} 段，每段约 {chunk_sec:g}s{ov_note}）...")
        upscaled_parts: list[Path] = []
        for idx, (seg_p, lead_trim) in enumerate(zip(segments, trim_leading_frames), 1):
            up_p = chunk_dir / f"up_{idx - 1:03d}.mp4"
            seg_cmd = list(cmd)
            seg_cmd[in_idx] = str(seg_p)
            seg_cmd[out_idx] = str(up_p)
            tasks.log(f"▶ RelayVSR 分段超分 [{idx}/{total}] ({seg_p.name}) ...")
            rc = tasks.run_cmd(seg_cmd, env=runtime_env, capture_tela_hud=True)
            if rc != 0 or not up_p.is_file():
                return rc if rc != 0 else 1
            if lead_trim > 0:
                trimmed_p = chunk_dir / f"up_trim_{idx - 1:03d}.mp4"
                trim_res = subprocess.run(
                    [
                        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                        "-i", str(up_p),
                        "-vf", f"select=gte(n\\,{lead_trim}),setpts=PTS-STARTPTS",
                        "-an",
                        "-c:v", "libx264", "-crf", "14", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                        str(trimmed_p),
                    ],
                    capture_output=True, text=True, timeout=600, **subproc_kw,
                )
                if trim_res.returncode != 0 or not trimmed_p.is_file():
                    return 1
                upscaled_parts.append(trimmed_p)
            else:
                upscaled_parts.append(up_p)

        concat_list = chunk_dir / "concat.txt"
        concat_lines = [f"file '{str(p).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in upscaled_parts]
        concat_list.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tasks.log(f"▶ 正在无损拼接 {total} 段超分成片并保留原视频音轨...")
        last_err = ""
        audio_cap = ["-t", f"{video_dur:.6f}"] if video_dur > 0 else []
        for audio_codec in ("copy", "aac"):
            mux_cmd = [
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(concat_list),
                *audio_cap,
                "-i", str(in_path),
                "-map", "0:v:0", "-map", "1:a?",
                "-c:v", "copy",
                "-c:a", audio_codec,
                *(["-b:a", "192k"] if audio_codec == "aac" else []),
                str(out_path),
            ]
            mux_res = subprocess.run(mux_cmd, capture_output=True, text=True, timeout=600, **subproc_kw)
            if mux_res.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
                out_meta = app_attr("probe_media_file", probe_media_file)(out_path)
                out_vid_dur = float(out_meta.get("video_duration") or out_meta.get("duration") or 0.0)
                out_frames = int(out_meta.get("nb_frames") or 0)
                dur_tol = max(0.5, 2.0 / max(fps, 1.0))
                frame_tol = max(2, int(round(fps * 0.25)))
                if video_dur > 0 and out_vid_dur > 0 and out_vid_dur < video_dur - dur_tol:
                    last_err = f"成片视频时长异常（{out_vid_dur:.2f}s < 原视频 {video_dur:.2f}s）"
                    out_path.unlink(missing_ok=True)
                    continue
                if in_nb_frames > 0 and out_frames > 0 and abs(out_frames - in_nb_frames) > frame_tol:
                    last_err = f"成片视频帧数异常（{out_frames}f != 原视频 {in_nb_frames}f）"
                    out_path.unlink(missing_ok=True)
                    continue
                if chunk_exec_info is not None:
                    chunk_exec_info["chunked"] = True
                    chunk_exec_info["audio_cap_sec"] = video_dur if video_dur > 0 else 0.0
                return 0
            last_err = (mux_res.stderr or "").strip()[:240]
        tasks.log(f"分段拼接失败：{last_err}")
        return 1
    finally:
        shutil.rmtree(chunk_dir, ignore_errors=True)


def _execute_planned_tela_cmds(
    plan: dict[str, Any],
    cfg: dict[str, Any],
    tela_out_path: Path,
    out_path: Path,
    is_staged: bool,
    *,
    stage1_log: str = "",
    stage2_log: str = "",
    tela_caps: dict[str, Any] | None = None,
    relayvsr_chunk_mode: str = "auto",
    relayvsr_chunk_sec: float = 0.0,
    relayvsr_chunk_overlap_frames: int = 0,
) -> int:
    """Execute 1-stage, dual-pass (`dual_pass_cmd`), or 2-stage (`post_upscale_cmd`) Tela commands."""
    _enforce_worker_integrity()
    tasks = app_attr("TASKS", None)
    runtime_env = app_attr("_tela_runtime_env", _tela_runtime_env)(cfg)
    if tela_caps is None:
        from studio.core.hardware_doctor import compute_tela_capabilities as _comp_caps, get_tela_version as _gtv
        eff_ver = str((plan.get("effective") or {}).get("tela_version") or _gtv() or "")
        tela_caps = _comp_caps(eff_ver, probe_cli=False)
    chunk_kw = {
        "tela_caps": tela_caps,
        "chunk_mode": relayvsr_chunk_mode,
        "chunk_sec_override": relayvsr_chunk_sec,
        "overlap_frames": relayvsr_chunk_overlap_frames,
    }
    dual_pass_cmd = plan.get("dual_pass_cmd") or []
    dual_pass_latent_p = (
        Path(plan["dual_pass_latent_path"])
        if (dual_pass_cmd and plan.get("dual_pass_latent_path"))
        else None
    )
    post_upscale_cmd = plan.get("post_upscale_cmd") or []
    stage2_tmp_p = Path(plan["stage2_tmp_path"]) if (post_upscale_cmd and plan.get("stage2_tmp_path")) else None
    rc = -1
    stage1_completed = False
    final_verified = False
    try:
        if dual_pass_cmd and dual_pass_latent_p is not None:
            eff_dp = plan.get("effective") or {}
            dp_s = eff_dp.get("dual_pass_split_step") or "?"
            dp_sig = eff_dp.get("dual_pass_sigma")
            sig_note = f"，σ={dp_sig:g}" if dp_sig is not None else ""
            if tasks is not None:
                tasks.log(f"▶ [双采阶段 1/2] 正在执行一采（截断于第 {dp_s} 步{sig_note}，输出中间潜空间）...")
            serve_rc = TELA_SERVE.try_run_render_cmd(
                plan["cmd"],
                cfg=app_attr("load_config", load_config)(),
                log_cb=tasks.log if tasks is not None else None,
                cancel_cb=(lambda: bool(getattr(tasks, "cancel_flag", False))) if tasks is not None else None,
            )
            rc = serve_rc if serve_rc is not None else tasks.run_cmd(plan["cmd"], env=runtime_env, capture_tela_hud=True)
            if rc == 0 and dual_pass_latent_p.is_file():
                if tasks is not None:
                    tasks.log(
                        f"▶ [双采阶段 2/2] 一采完成，正在从潜空间续采（{eff_dp.get('dual_pass_sampler') or 'euler'} · Spark={eff_dp.get('dual_pass_spark_mode') or 'off'}）..."
                    )
                rc = _run_tela_cmd_with_relayvsr_chunking(
                    dual_pass_cmd,
                    tasks=tasks,
                    runtime_env=runtime_env,
                    pixel_upscale_meta={"is_standalone": False, "is_relayvsr": False},
                    **chunk_kw,
                )
            elif rc == 0 and tasks is not None:
                rc = -1
                tasks.log(f"✗ 双采阶段 1 未生成预期潜空间文件：{dual_pass_latent_p.name}")
            if rc == 0:
                _finalize_render_out_path(tela_out_path, out_path, is_staged)
        elif post_upscale_cmd and stage2_tmp_p is not None:
            if stage1_log and tasks is not None:
                tasks.log(stage1_log)
            serve_rc = TELA_SERVE.try_run_render_cmd(
                plan["cmd"],
                cfg=app_attr("load_config", load_config)(),
                log_cb=tasks.log if tasks is not None else None,
                cancel_cb=(lambda: bool(getattr(tasks, "cancel_flag", False))) if tasks is not None else None,
            )
            rc = serve_rc if serve_rc is not None else tasks.run_cmd(plan["cmd"], env=runtime_env, capture_tela_hud=True)
            if rc == 0 and _is_readable_nonempty_file(stage2_tmp_p):
                stage1_completed = True
                if stage2_log and tasks is not None:
                    tasks.log(stage2_log)
                stage2_chunk_info: dict[str, Any] = {}
                rc = _run_tela_cmd_with_relayvsr_chunking(
                    post_upscale_cmd,
                    tasks=tasks,
                    runtime_env=runtime_env,
                    pixel_upscale_meta=plan.get("post_upscale_meta"),
                    chunk_exec_info=stage2_chunk_info,
                    **chunk_kw,
                )
                if rc == 0:
                    if not _is_readable_nonempty_file(tela_out_path):
                        rc = 1
                        if tasks is not None:
                            tasks.log(f"⚠ 阶段 2 返回成功码但未生成有效输出文件：{tela_out_path.name}")
                    else:
                        _finalize_render_out_path(tela_out_path, out_path, is_staged)
                        expect_audio = not any(
                            str(tok).strip().lower() in ("--no-audio", "-an") for tok in post_upscale_cmd
                        )
                        stage2_audio_cap = (
                            float(stage2_chunk_info["audio_cap_sec"])
                            if stage2_chunk_info.get("chunked") and float(stage2_chunk_info.get("audio_cap_sec") or 0.0) > 0
                            else None
                        )
                        verify_status, verify_err = _verify_stage2_output_media(
                            out_path,
                            stage2_tmp_p,
                            expect_audio=expect_audio,
                            audio_cap_sec=stage2_audio_cap,
                        )
                        plan["_stage2_verify_status"] = verify_status
                        if verify_status == "verified":
                            final_verified = True
                        elif verify_status == "unverified":
                            plan["_stage2_verify_warning"] = verify_err
                            if tasks is not None:
                                tasks.log(
                                    f"⚠ 阶段 2 成片暂无法完成完整性校验（{verify_err}），将保留阶段 1 视频以便核查：{out_path.name}"
                                )
                        else:
                            rc = 1
                            _cleanup_media_and_sidecars(out_path)
                            if tasks is not None:
                                tasks.log(f"⚠ 阶段 2 成片落盘校验失败（{verify_err}）：{out_path.name}")
        else:
            rc = _run_tela_cmd_with_relayvsr_chunking(
                plan["cmd"],
                tasks=tasks,
                runtime_env=runtime_env,
                pixel_upscale_meta=plan.get("pixel_upscale_meta"),
                **chunk_kw,
            )
            if rc == 0:
                _finalize_render_out_path(tela_out_path, out_path, is_staged)
    finally:
        if dual_pass_latent_p is not None:
            dual_pass_latent_p.unlink(missing_ok=True)
        if stage2_tmp_p is not None:
            if final_verified:
                _cleanup_media_and_sidecars(stage2_tmp_p)
            elif stage1_completed and stage2_tmp_p.is_file():
                preserved_stage1_p = _preserve_stage1_artifact(stage2_tmp_p, out_path)
                plan["_preserved_stage1_path"] = str(preserved_stage1_p)
                if tasks is not None:
                    is_canceled = bool(getattr(tasks, "cancel_flag", False))
                    if plan.get("_stage2_verify_status") == "unverified":
                        tasks.log(
                            f"⚠ 阶段 2 成片已完成但未通过自动完整性校验，已同时保留阶段 1 原片：{preserved_stage1_p.name}（请人工核对成片无误后再自行清理原片）"
                        )
                    elif is_canceled:
                        tasks.log(
                            f"⚠ 阶段 2 像素超分已取消，已保留阶段 1 已完成视频：{preserved_stage1_p.name}（可直接拖入「高清超分」重试，无需重跑前段）"
                        )
                    else:
                        tasks.log(
                            f"⚠ 阶段 2 像素超分失败，已保留阶段 1 已完成视频：{preserved_stage1_p.name}（可直接拖入「高清超分」重试，无需重跑前段）"
                        )
            else:
                _cleanup_media_and_sidecars(stage2_tmp_p)
        if is_staged:
            _cleanup_media_and_sidecars(tela_out_path)
    return rc


# ==============================================================================
# Four Generation Workers: Image, Video, Swap, Upscale
# ==============================================================================
def _worker_gen_image(
    req: ImageGenReq,
    cfg: dict[str, Any],
    doc: dict[str, Any],
    requested_seed: int | None = None,
) -> dict[str, Any]:
    _enforce_worker_integrity()
    doc = app_attr("_refresh_doc_if_queued_stale", _refresh_doc_if_queued_stale)(cfg, doc)
    run_req, actual_seed, orig_seed = _prepare_worker_seed(req, requested_seed)
    size, _, _ = app_attr("resolve_image_render_size", resolve_image_render_size)(run_req)
    ts = datetime.datetime.now().strftime("%m%d_%H%M%S")
    auto_name = f"img_{ts}_{size}.png"
    out_path, out_rel, out_url = _resolve_worker_output_target("images", req.out_name, auto_name, ".png")

    refs = [r.strip() for r in req.ref_images if r.strip()]
    if not refs and req.ref_image.strip():
        refs = [req.ref_image.strip()]
    refs = refs[:9]

    prompt = req.prompt.strip()
    if not prompt and (req.image_submode or "").strip().lower() == "inpaint" and req.facefix:
        prompt = "Restore crisp natural facial details matching surrounding skin tone and lighting"
    if refs and not req.keep_raw_prompt and "<Picture" not in prompt and not _is_complete_prompt(prompt):
        if len(refs) == 1:
            prompt = f"Portrait of the character from <Picture 1>, {prompt}"
        else:
            pic_tags = " and ".join(f"<Picture {i}>" for i in range(1, len(refs) + 1))
            prompt = f"Compose scene combining {pic_tags}: {prompt}"

    write_prompt = app_attr("_write_utf8_prompt_file", _write_utf8_prompt_file)
    pfile = write_prompt("img", prompt)
    neg_arg = ""
    if float(req.cfg or 1.0) > 1.0 and req.prompt_neg.strip():
        neg_file = write_prompt("img_neg", req.prompt_neg)
        neg_arg = f"@{neg_file}"

    tela_out_path, is_staged = _prepare_render_out_path(out_path)
    plan = app_attr("compile_image_plan", compile_image_plan)(
        run_req,
        cfg,
        doc,
        out_path_str=str(tela_out_path),
        prompt_arg=f"@{pfile}",
        neg_prompt_arg=neg_arg,
        is_preview=False,
    )
    app_attr("_raise_if_plan_blocked", _raise_if_plan_blocked)(plan)

    tasks = app_attr("TASKS", None)
    eff = plan["effective"]
    size = str(eff.get("size") or size)
    final_ckpt = eff["checkpoint"]
    final_lora = eff["lora"]
    is_h3_img = "image" in final_ckpt.lower()
    if tasks is not None:
        if is_h3_img:
            tasks.log(f"执行超清生图 ({size}, 命中原生 H3-Image 底座: {final_ckpt}, 参考图={len(refs)}) ...")
        elif (req.image_submode or "standard").strip().lower() == "inpaint":
            tasks.log(f"执行静帧局部重绘 / FaceFix ({size}, 底座: {final_ckpt}, denoise={req.denoise:g}) ...")
        else:
            tasks.log(f"执行超清生图 ({size}, 底座: {final_ckpt}, 参考图={len(refs)}) ...")
        tasks.log(f"实际随机种子：{actual_seed}" if orig_seed < 0 else f"固定种子：{actual_seed}")

    rc = _execute_planned_tela_cmds(
        plan,
        cfg,
        tela_out_path,
        out_path,
        is_staged,
        tela_caps=doc.get("tela_caps") if isinstance(doc, dict) else None,
        relayvsr_chunk_mode=str(getattr(req, "relayvsr_chunk_mode", "auto") or "auto"),
        relayvsr_chunk_sec=float(getattr(req, "relayvsr_chunk_sec", 30.0) or 30.0),
        relayvsr_chunk_overlap_frames=int(getattr(req, "relayvsr_chunk_overlap_frames", 0) or 0),
    )
    if rc != 0 or not out_path.is_file():
        err = tasks.last_tela_error() if tasks is not None else ""
        raise RuntimeError(f"生图失败：{err or '请点击上方日志查看详情'}")

    cm_mode = (getattr(req, "color_match", "off") or "off").strip().lower()
    if cm_mode in ("reinhard", "mean"):
        cm_src_raw = (req.canvas_path or "").strip() if ((req.image_submode or "").strip().lower() == "inpaint" and (req.canvas_path or "").strip()) else (refs[0] if refs else "")
        cm_src_path = _parse_ref_item_modifiers(cm_src_raw)["path"]
        if cm_src_path and app_attr("_color_match_image", _color_match_image)(out_path, Path(cm_src_path), cm_mode):
            if tasks is not None:
                tasks.log(f"已应用源图色彩还原 ({cm_mode})。")

    resized_to_source = False
    src_sz_str = str(eff.get("source_size") or "")
    if eff.get("resize_back_to_source") and src_sz_str and out_path.is_file():
        try:
            sw, sh = [int(x) for x in src_sz_str.lower().split("x", 1)]
            if sw > 0 and sh > 0:
                from PIL import Image

                resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
                with Image.open(out_path) as im:
                    if im.size != (sw, sh):
                        tmp_resized = out_path.with_name(f"{out_path.stem}_src_{uuid.uuid4().hex[:6]}{out_path.suffix}")
                        try:
                            out_im = im.resize((sw, sh), resampling)
                            out_im.save(tmp_resized)
                            os.replace(str(tmp_resized), str(out_path))
                        finally:
                            tmp_resized.unlink(missing_ok=True)
                resized_to_source = True
                if tasks is not None:
                    tasks.log(f"已按原图像素输出：{sw}x{sh} (网格渲染 {size})。")
        except Exception as exc:
            if tasks is not None:
                tasks.log(f"⚠ 回缩至原图像素 ({src_sz_str}) 失败，保留网格输出 {size}：{exc}")

    actual_size = app_attr("_resolve_actual_output_size", _resolve_actual_output_size)(
        out_path,
        src_sz_str if resized_to_source else size,
        str(eff.get("upscaler") or ""),
        float(getattr(req, "upscaler_scale", 2.0) or 2.0),
        str(eff.get("upscaler_family") or ""),
    )
    el_sec_img, el_txt_img = app_attr("_current_task_elapsed", _current_task_elapsed)()
    app_attr("_write_output_meta", _write_output_meta)(out_path, {
        "kind": "image",
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "elapsed_sec": el_sec_img,
        "elapsed_text": el_txt_img,
        "checkpoint": final_ckpt,
        "lora": final_lora,
        "used_h3_image_dit": is_h3_img,
        "size": actual_size,
        "base_size": size,
        "source_size": src_sz_str,
        "resized_to_source": resized_to_source,
        "upscaler": str(eff.get("upscaler") or ""),
        "upscaler_family": str(eff.get("upscaler_family") or ""),
        "dials": list(eff.get("dials") or []),
        "aspect": req.aspect,
        "megapixels": req.megapixels,
        "color_match": cm_mode,
        "seed": actual_seed,
        "requested_seed": orig_seed,
        "prompt": req.prompt.strip(),
        "params": {**req.model_dump(), "seed": orig_seed},
    })
    app_attr("_record_last_run", _record_last_run)(
        "image",
        checkpoint=final_ckpt,
        lora=final_lora,
        size=actual_size,
        quant=str(cfg.get("text_quant") or ""),
        name=out_path.stem,
    )
    return {
        "kind": "image",
        "path": str(out_path),
        "url": out_url,
        "name": out_path.name,
        "rel": out_rel,
        "output_rel": out_rel,
        "size": actual_size,
        "used_h3_image_dit": is_h3_img,
        "seed": actual_seed,
    }


def _worker_gen_video(
    req: VideoGenReq,
    cfg: dict[str, Any],
    doc: dict[str, Any],
    requested_seed: int | None = None,
) -> dict[str, Any]:
    _enforce_worker_integrity()
    doc = app_attr("_refresh_doc_if_queued_stale", _refresh_doc_if_queued_stale)(cfg, doc)
    run_req, actual_seed, orig_seed = _prepare_worker_seed(req, requested_seed)

    target_size = resolve_video_size(req.aspect, req.mp, req.size)
    frames = seconds_to_h3_frames(req.seconds)
    sec_tag = f"{req.seconds:g}"
    ts = datetime.datetime.now().strftime("%m%d_%H%M%S")
    auto_name = f"vid_{ts}_{sec_tag}s_{target_size}.mp4"
    out_path, out_rel, out_url = _resolve_worker_output_target("videos", req.out_name, auto_name, ".mp4")

    submode = (req.video_submode or "standard").strip().lower()
    dub_p = (getattr(req, "dub_video", "") or "").strip()
    is_dub = (submode == "dub") or bool(dub_p)
    items = [x.strip() for x in req.ref_items if x.strip()]
    canvas_p = (req.canvas_path or "").strip()

    tasks = app_attr("TASKS", None)
    probe_fn = app_attr("probe_media_file", probe_media_file)
    find_fn = app_attr("find_tool", find_tool)
    write_prompt = app_attr("_write_utf8_prompt_file", _write_utf8_prompt_file)
    calc_pad_fn = app_attr("_calc_h3_tail_pad_frames", _calc_h3_tail_pad_frames)
    pad_tail_fn = app_attr("_pad_video_tail_frames", _pad_video_tail_frames)
    trim_fn = app_attr("_trim_video_to_exact_frames", _trim_video_to_exact_frames)
    safe_dir_fn = app_attr("_safe_tela_io_dir", _safe_tela_io_dir)

    # Audio resolution with multi-video, inpaint canvas, and short-video forced-audio protection
    eff_req = run_req
    audio_resolved = ""
    if req.audio_mode == "custom_file":
        if req.audio_file.strip() and Path(req.audio_file.strip()).is_file():
            if Path(req.audio_file.strip()).suffix.lower() == ".aac":
                raise RuntimeError("外挂音轨不支持 .aac，请换用 .wav / .mp3 / .m4a / .flac / .ogg。")
        else:
            eff_req = eff_req.model_copy(update={"audio_mode": "generate"})
    elif submode == "inpaint" and req.audio_mode in ("auto", "forced"):
        if canvas_p and Path(canvas_p).is_file() and probe_fn(Path(canvas_p)).get("has_audio"):
            audio_resolved = canvas_p
        else:
            eff_req = eff_req.model_copy(update={"audio_mode": "generate"})
            if tasks is not None:
                tasks.log("提示：重绘底板无音轨，已自动切换为 AI 同步音频 (generate)。")
    elif req.audio_mode == "forced":
        cand_vids = [_split_ref_item_spec(p)[0] for p in items if _is_video_path(p)]
        cand_auds = [_split_ref_item_spec(p)[0] for p in items if _is_audio_path(p)]
        if len(cand_auds) >= 2:
            if tasks is not None:
                tasks.log(f"提示：多音频参考 (<Audio 1..{len(cand_auds)}>) 不支持 --audio forced，已自动切换为 AI 混合立体声 (generate)。")
            eff_req = eff_req.model_copy(update={"audio_mode": "generate"})
        elif len(cand_vids) > 1 and not cand_auds:
            if tasks is not None:
                tasks.log("提示：多视频参考下未指定独立音轨，已自动切换为 AI 同步音频 (generate)。")
            eff_req = eff_req.model_copy(update={"audio_mode": "generate"})
        elif cand_vids:
            vmeta = probe_fn(Path(cand_vids[0]))
            if not vmeta.get("has_audio"):
                if tasks is not None:
                    tasks.log("提示：参考视频无音轨，已自动切换为 AI 同步立体声 (generate)。")
                eff_req = eff_req.model_copy(update={"audio_mode": "generate"})
            elif vmeta.get("duration", 0.0) > 0 and vmeta["duration"] + 1.5 < req.seconds:
                if tasks is not None:
                    tasks.log(f"提示：参考视频时长 ({vmeta['duration']:.1f}s) 短于目标时长 ({req.seconds}s)，已自动切换为 AI 音频生成 (generate) 避免截断。")
                eff_req = eff_req.model_copy(update={"audio_mode": "generate"})
        elif not cand_auds:
            if tasks is not None:
                tasks.log("提示：未检测到参考视频音轨，已自动切换为 AI 同步立体声 (generate)。")
            eff_req = eff_req.model_copy(update={"audio_mode": "generate"})

    prompt = req.prompt.strip()
    if submode == "multiref":
        img_refs = [x for x in items if not _is_video_path(x) and not _is_audio_path(x)][:9]
        vid_refs = [x for x in items if _is_video_path(x)][:16]
        aud_refs = [x for x in items if _is_audio_path(x)][:16]
        if not req.keep_raw_prompt and "<Picture" not in prompt and "<Video" not in prompt and "<Audio" not in prompt and not _is_complete_prompt(prompt):
            tags = [f"<Picture {i}>" for i in range(1, len(img_refs) + 1)]
            tags += [f"<Video {i}>" for i in range(1, len(vid_refs) + 1)]
            tags += [f"<Audio {i}>" for i in range(1, len(aud_refs) + 1)]
            prompt = f"Using multimodal references ({', '.join(tags)}): {prompt}"
    elif not is_dub and submode == "standard" and req.ref_image.strip():
        if not req.keep_raw_prompt and "<Picture 1>" not in prompt and not _is_complete_prompt(prompt):
            prompt = f"Animate <Picture 1>: {prompt}"

    shots_arg = "@storyboard.json"
    prompt_arg = "@prompt.txt"
    norm_shots: list[dict[str, Any]] = []
    shot_staged_files: list[Path] = []
    tela_out_path: Path | None = None
    is_staged = False
    inpaint_temp_files: list[Path] = []
    reframe_stage_dir: Path | None = None
    inpaint_trim_target = 0
    reframe_mode = (getattr(req, "reframe_mode", "") or "").strip().lower()
    is_reframe = (not is_dub and submode == "inpaint" and reframe_mode in ("outpaint", "erase"))
    ffmpeg_inp = find_fn("ffmpeg") if (not is_dub and not is_reframe and submode == "inpaint" and canvas_p and Path(canvas_p).is_file() and _is_video_path(canvas_p)) else ""
    rc = -1
    eff: dict[str, Any] = {}
    effective_ckpt = ""
    effective_lora = ""
    try:
        if is_reframe:
            import time as _rf_time
            from studio.services.reframe_prep import build_reframe_ref2va_prompt
            from studio.services.reframe_service import run_reframe_first_frame_completion, run_reframe_prepare_service
            from studio.schemas import ReframePrepareReq

            if not canvas_p or not Path(canvas_p).is_file():
                raise RuntimeError("请先上传原视频底板 (--canvas)")
            if tasks is not None:
                tasks.log("▶ [ReFrame 前处理] 正在生成平灰 RGB(128,128,128) 粗剪轨、32×32×(1+4+4) 无损遮罩与引导轨...")
            reframe_stage_dir = safe_dir_fn() / f"reframe_{ts}_{uuid.uuid4().hex[:6]}"
            reframe_stage_dir.mkdir(parents=True, exist_ok=True)
            staged_replace_ref: Path | None = None
            replace_ref_raw = str(getattr(req, "reframe_replace_image", "") or "").strip()
            if reframe_mode == "erase" and replace_ref_raw:
                rep_src = Path(replace_ref_raw)
                if not rep_src.is_file():
                    raise RuntimeError("找不到替换参考图文件")
                staged_replace_ref = reframe_stage_dir / f"replace_ref{rep_src.suffix.lower() or '.png'}"
                shutil.copy2(rep_src, staged_replace_ref)
            rf_req = ReframePrepareReq(
                canvas_path=canvas_p,
                mode=reframe_mode,
                target_aspect=str(getattr(req, "reframe_target_aspect", "") or req.aspect or "16:9"),
                mp=req.mp or "0.98",
                size=req.size or "",
                anchor_x=float(getattr(req, "reframe_anchor_x", 0.5) if getattr(req, "reframe_anchor_x", None) is not None else 0.5),
                anchor_y=float(getattr(req, "reframe_anchor_y", 0.5) if getattr(req, "reframe_anchor_y", None) is not None else 0.5),
                zoom=float(getattr(req, "reframe_zoom", 1.0) if getattr(req, "reframe_zoom", None) is not None else 1.0),
                regions=list(getattr(req, "reframe_regions", None) or []),
                mask_blend_band=int(getattr(req, "reframe_mask_blend_band", 24) if getattr(req, "reframe_mask_blend_band", None) is not None else 24),
                scene_desc=str(getattr(req, "reframe_scene_desc", "") or ""),
                target_desc=str(getattr(req, "reframe_target_desc", "") or ""),
                seconds=float(req.seconds or 0.0),
                replace_ref_image=str(staged_replace_ref) if staged_replace_ref else "",
            )
            prep_info = run_reframe_prepare_service(rf_req, work_dir=reframe_stage_dir)
            target_size = str(prep_info["target_size"])
            frames = int(prep_info["aligned_frames"])

            pic1_p = str(getattr(req, "reframe_first_frame_path", "") or "").strip()
            if pic1_p and Path(pic1_p).is_file():
                if tasks is not None:
                    tasks.log("复用用户已确认的首帧补全图")
            elif bool(getattr(req, "reframe_auto_first_frame", True)):
                pic1_p = ""
                ff_res = run_reframe_first_frame_completion(
                    prep_info,
                    cfg,
                    doc,
                    seed=actual_seed,
                    steps=6,
                    allow_skip_if_missing=True,
                    custom_first_frame_prompt=str(getattr(req, "reframe_first_frame_prompt", "") or ""),
                    log_fn=(tasks.log if tasks is not None else None),
                )
                if ff_res.get("skipped"):
                    if tasks is not None:
                        tasks.log("提示：未检测到 H3-Image 首帧补全底座，跳过自动首帧补全，直接执行视频重绘。")
                else:
                    pic1_p = str(ff_res.get("first_frame_path") or "")
                    if tasks is not None:
                        tasks.log(f"首帧补全完成（{ff_res.get('elapsed_sec', 0)}s），等待显存释放后进入视频重绘...")
                    _rf_time.sleep(3.0)
            else:
                pic1_p = ""

            rf_refs = (
                ([f"{pic1_p}:match"] if pic1_p else [])
                + ([str(staged_replace_ref)] if staged_replace_ref else [])
                + [str(prep_info["video1_guide_mp4"])]
            )
            if not prompt:
                prompt = build_reframe_ref2va_prompt(
                    mode=reframe_mode,
                    scene_description=str(prep_info.get("scene_desc") or "a continuous realistic live-action scene"),
                    target_description=str(prep_info.get("target_desc") or ""),
                    has_picture_ref=bool(pic1_p),
                    has_replace_ref=bool(staged_replace_ref),
                )
            elif not req.keep_raw_prompt and "<Video 1>" not in prompt:
                prompt = build_reframe_ref2va_prompt(
                    mode=reframe_mode,
                    scene_description=prompt,
                    target_description=str(prep_info.get("target_desc") or ""),
                    has_picture_ref=bool(pic1_p),
                    has_replace_ref=bool(staged_replace_ref),
                )

            eff_req = eff_req.model_copy(
                update={
                    "canvas_path": str(prep_info["rough_cut_mp4"]),
                    "mask_path": str(prep_info["aligned_mask_mov"]),
                    "ref_items": rf_refs,
                    "denoise": 1.0,
                    "diff_diffusion": "off",
                    "mask_grow": 0,
                    "mask_feather": 0,
                    "mask_invert": False,
                    "size": target_size,
                    "aspect": "custom",
                    "keep_raw_prompt": True,
                }
            )
            if req.audio_mode in ("auto", "forced"):
                if prep_info.get("has_audio"):
                    audio_resolved = str(prep_info["rough_cut_mp4"])
                else:
                    audio_resolved = ""
                    eff_req = eff_req.model_copy(update={"audio_mode": "generate"})
        if ffmpeg_inp:
            cmeta = probe_fn(Path(canvas_p))
            orig_cf = int(cmeta.get("nb_frames") or 0)
            if orig_cf <= 0 and float(cmeta.get("duration") or 0.0) > 0:
                orig_cf = int(round(float(cmeta["duration"]) * float(cmeta.get("fps") or 24.0)))
            grid_cf, pad_cf = calc_pad_fn(orig_cf)
            floor_cf = (grid_cf - 17) if pad_cf > 0 else orig_cf
            if pad_cf > 0 and frames >= floor_cf:
                canvas_fps = float(cmeta.get("fps") or 24.0)
                padded_canvas = safe_dir_fn() / f"inpaint_canvas_{ts}_{uuid.uuid4().hex[:6]}.mp4"
                if pad_tail_fn(
                    ffmpeg_inp,
                    Path(canvas_p),
                    padded_canvas,
                    orig_frames=orig_cf,
                    pad_frames=pad_cf,
                    has_audio=bool(cmeta.get("has_audio")),
                    crf=18,
                    fps=canvas_fps,
                    preserve_fps=True,
                ):
                    inpaint_temp_files.append(padded_canvas)
                    updates: dict[str, Any] = {"canvas_path": str(padded_canvas)}
                    if audio_resolved == canvas_p:
                        audio_resolved = str(padded_canvas)
                    mask_raw_p = (eff_req.mask_path or "").strip()
                    if mask_raw_p and Path(mask_raw_p).is_file() and _is_video_path(mask_raw_p):
                        padded_mask = safe_dir_fn() / f"inpaint_mask_{ts}_{uuid.uuid4().hex[:6]}.mp4"
                        if pad_tail_fn(
                            ffmpeg_inp,
                            Path(mask_raw_p),
                            padded_mask,
                            orig_frames=orig_cf,
                            pad_frames=pad_cf,
                            has_audio=False,
                            crf=18,
                            fps=canvas_fps,
                            preserve_fps=True,
                        ):
                            inpaint_temp_files.append(padded_mask)
                            updates["mask_path"] = str(padded_mask)
                    eff_req = eff_req.model_copy(update=updates)
                    inpaint_trim_target = orig_cf
                    if tasks is not None:
                        tasks.log(
                            f"重绘底板 {orig_cf} 帧 ({orig_cf / 24.0:.2f}s) 已临时尾帧补齐 +{pad_cf} 帧至 {grid_cf} 帧防引擎截短，渲染后将裁回精确 {orig_cf} 帧。"
                        )

        if submode == "shots":
            follow_first = bool(getattr(req, "shots_follow_first", True))
            models_dir_v = cfg.get("models_dir", "")
            scan_vid_w = app_attr("scan_models_directory", scan_models_directory)(
                Path(models_dir_v) if models_dir_v else None,
                gpu_cc=int(doc.get("gpu_cc") or 0),
                extra_roots=app_attr("_fallback_model_roots", _fallback_model_roots)(cfg, doc),
                tela_version=str(doc.get("tela_version") or ""),
            )
            norm_shots, shot_errs = _normalize_shots_payload(
                req.shots,
                shots_follow_first=follow_first,
                scan_refmods=scan_vid_w.get("available_refmods"),
                global_refmod_specs=[
                    rm["spec"]
                    for rm in _parse_refmod_entries(req.refmods, scan_refmods=scan_vid_w.get("available_refmods"))
                ],
            )
            if shot_errs or not norm_shots:
                raise RuntimeError("故事板参数无效：" + ("；".join(shot_errs) if shot_errs else "至少需要 1 个分镜"))
            prepared_shots, shot_staged_files = app_attr("_prepare_shots_for_tela", _prepare_shots_for_tela)(norm_shots)
            shot_used_seeds: set[int] = {actual_seed}
            for s_idx, sh_obj in enumerate(prepared_shots):
                sh_raw_seed = sh_obj.get("seed")
                if sh_raw_seed is not None and str(sh_raw_seed).strip() != "":
                    if int(sh_raw_seed) < 0:
                        sh_seed = actual_seed if s_idx == 0 else app_attr("_resolve_runtime_seed", _resolve_runtime_seed)(-1, avoid=shot_used_seeds)
                        sh_obj["seed"] = sh_seed
                        shot_used_seeds.add(sh_seed)
                    else:
                        shot_used_seeds.add(int(sh_raw_seed))
                elif orig_seed < 0:
                    sh_seed = actual_seed if s_idx == 0 else app_attr("_resolve_runtime_seed", _resolve_runtime_seed)(-1, avoid=shot_used_seeds)
                    sh_obj["seed"] = sh_seed
                    shot_used_seeds.add(sh_seed)
            shots_file = safe_dir_fn() / f"vid_{ts}_{uuid.uuid4().hex[:6]}_shots.json"
            shots_file.write_text(
                json.dumps({"shots": prepared_shots}, ensure_ascii=True, indent=2),
                encoding="utf-8",
                newline="\n",
            )
            shots_arg = f"@{shots_file}"
            if tasks is not None:
                tasks.log(f"[SHOTS JSON] 已生成 {len(norm_shots)} 镜连续故事板（跟随第1镜={follow_first}）：{shots_file.name}")
        else:
            pfile = write_prompt("vid", prompt)
            prompt_arg = f"@{pfile}"

        eff_cfg_val = float(req.cfg or 1.0)
        if submode == "shots" and bool(getattr(req, "shots_follow_first", True)) and abs(eff_cfg_val - 1.0) < 1e-6:
            raw_sh0 = req.shots[0] if isinstance(req.shots, list) and req.shots and isinstance(req.shots[0], dict) else {}
            try:
                if raw_sh0.get("cfg") is not None and str(raw_sh0.get("cfg")).strip() != "":
                    eff_cfg_val = float(raw_sh0["cfg"])
            except (TypeError, ValueError):
                pass

        neg_arg = ""
        if eff_cfg_val > 1.0 and req.prompt_neg.strip():
            neg_file = write_prompt("vid_neg", req.prompt_neg)
            neg_arg = f"@{neg_file}"

        tela_out_path, is_staged = _prepare_render_out_path(out_path)
        plan = app_attr("compile_video_plan", compile_video_plan)(
            eff_req,
            cfg,
            doc,
            out_path_str=str(tela_out_path),
            prompt_arg=prompt_arg,
            neg_prompt_arg=neg_arg,
            shots_arg=shots_arg,
            audio_resolved=audio_resolved,
            is_preview=False,
        )
        app_attr("_raise_if_plan_blocked", _raise_if_plan_blocked)(plan)

        eff = plan["effective"]
        effective_ckpt = eff["checkpoint"]
        effective_lora = eff["lora"]
        _step_desc = str(eff.get("step_desc") or _step_desc_from_cmd(plan.get("cmd") or []))
        if tasks is not None:
            if eff["use_window"]:
                tasks.log(f"▶ 启用长视频 Context Window 分窗渲染 (窗口={eff['window_frames']}帧, 重叠={eff['window_overlap']}帧)")
            tasks.log(
                f"执行视频渲染 (子模式={submode}, 底座={effective_ckpt}, 尺寸={target_size}, "
                f"目标={req.seconds:g}秒 → 对齐 {frames}帧/{frames/24.0:.2f}秒 · {_step_desc}) ..."
            )
            tasks.log(f"实际随机种子：{actual_seed}" if orig_seed < 0 else f"固定种子：{actual_seed}")

        exec_exc: Exception | None = None
        try:
            rc = _execute_planned_tela_cmds(
                plan,
                cfg,
                tela_out_path,
                out_path,
                is_staged,
                stage1_log=f"▶ [阶段 1/2] 正在执行一采 + 潜空间二采 (SelfLift → {eff.get('stage2_size', '')}) ...",
                stage2_log=f"▶ [阶段 2/2] 二采完成（显存已释放），接力执行像素后处理超分 (→ {eff.get('final_size', '')}) ...",
            )
        except Exception as exc:
            exec_exc = exc
            rc = -1
    finally:
        for sf in (*shot_staged_files, *inpaint_temp_files):
            try:
                sf.unlink(missing_ok=True)
            except OSError:
                pass
        if reframe_stage_dir is not None:
            shutil.rmtree(reframe_stage_dir, ignore_errors=True)
    if exec_exc is not None:
        _attach_preserved_stage1_and_raise(
            "video", plan, req, eff, actual_seed, orig_seed, req.prompt.strip(),
            f"视频生成失败：{exec_exc}", cause=exec_exc,
        )
    if rc != 0 or not out_path.is_file():
        err = tasks.last_tela_error() if tasks is not None else ""
        _attach_preserved_stage1_and_raise(
            "video", plan, req, eff, actual_seed, orig_seed, req.prompt.strip(),
            f"视频生成失败：{err or '请点击上方日志查看详情'}",
        )

    if not is_dub and inpaint_trim_target > 0 and ffmpeg_inp:
        raw_out_meta = probe_fn(out_path)
        raw_f = int(raw_out_meta.get("nb_frames") or 0)
        if raw_f <= 0 and float(raw_out_meta.get("duration") or 0.0) > 0:
            raw_f = int(round(float(raw_out_meta["duration"]) * float(raw_out_meta.get("fps") or 24.0)))
        if raw_f > inpaint_trim_target:
            if trim_fn(
                ffmpeg_inp,
                out_path,
                inpaint_trim_target,
                crf=int(req.crf if req.crf is not None else 16),
                pix_fmt=req.pix_fmt,
            ):
                if tasks is not None:
                    tasks.log(
                        f"已裁去临时补齐的 {raw_f - inpaint_trim_target} 帧尾帧，成片精确对齐底板 {inpaint_trim_target} 帧 ({inpaint_trim_target / 24.0:.2f}s)。"
                    )

    base_out_size = str(eff.get("size") or target_size)
    actual_size = app_attr("_resolve_actual_output_size", _resolve_actual_output_size)(
        out_path,
        base_out_size,
        str(eff.get("upscaler") or ""),
        float(getattr(req, "upscaler_scale", 2.0) or 2.0),
        str(eff.get("upscaler_family") or ""),
        latent_upscaler_spec=str(eff.get("latent_upscaler") or ""),
        latent_scale=float(eff.get("latent_upscaler_scale") or 2.0),
    )
    meta_frames = int(eff.get("frames") or frames) if (submode == "inpaint" or is_dub) else frames
    meta_seconds = float(req.seconds)
    if submode == "inpaint" or is_dub:
        final_inp_meta = probe_fn(out_path)
        probed_f = int(final_inp_meta.get("nb_frames") or 0)
        probed_d = float(final_inp_meta.get("duration") or 0.0)
        if probed_f > 0:
            meta_frames = probed_f
        elif inpaint_trim_target > 0:
            meta_frames = inpaint_trim_target
        if probed_d > 0:
            meta_seconds = round(probed_d, 2)
        elif meta_frames > 0:
            meta_seconds = round(meta_frames / 24.0, 2)
    meta_extra: dict[str, Any] = {}
    if submode == "shots" and norm_shots:
        total_sec = 0.0
        total_frames = 0
        for sh in norm_shots:
            if sh.get("frames"):
                total_frames += int(sh["frames"])
                total_sec += int(sh["frames"]) / 24.0
            else:
                sh_sec = float(sh.get("seconds") or 0.0)
                total_sec += sh_sec
                total_frames += seconds_to_h3_frames(sh_sec)
        meta_frames = total_frames
        meta_seconds = round(total_sec, 2)
        split_clips: list[dict[str, Any]] = []
        if bool(getattr(req, "shots_split_export", False)) and len(norm_shots) >= 2:
            split_clips = app_attr("_split_storyboard_video_by_shots", _split_storyboard_video_by_shots)(
                out_path,
                norm_shots,
                find_fn("ffmpeg"),
                {"checkpoint": effective_ckpt, "lora": effective_lora, "size": actual_size},
            )
        meta_extra = {
            "shots_count": len(norm_shots),
            "shots_total_seconds": round(total_sec, 2),
            "shots_total_frames": total_frames,
            "shots_prompts": [str(sh.get("prompt") or "") for sh in norm_shots],
            "prompt": " || ".join(str(sh.get("prompt") or "") for sh in norm_shots),
            **({"split_clips": split_clips} if split_clips else {}),
        }
    el_sec_vid, el_txt_vid = app_attr("_current_task_elapsed", _current_task_elapsed)()
    app_attr("_write_output_meta", _write_output_meta)(out_path, {
        "kind": "video",
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "elapsed_sec": el_sec_vid,
        "elapsed_text": el_txt_vid,
        "checkpoint": effective_ckpt,
        "lora": effective_lora,
        "size": actual_size,
        "base_size": base_out_size,
        "upscaler": str(eff.get("upscaler") or ""),
        "upscaler_family": str(eff.get("upscaler_family") or ""),
        "latent_upscaler": str(eff.get("latent_upscaler") or ""),
        "controlnet": str(eff.get("controlnet") or ""),
        "dials": list(eff.get("dials") or []),
        "seconds": meta_seconds,
        "frames": meta_frames,
        "seed": actual_seed,
        "requested_seed": orig_seed,
        "prompt": req.prompt.strip(),
        "params": {**req.model_dump(), "seed": orig_seed},
        **meta_extra,
    })
    res_vid: dict[str, Any] = {
        "kind": "video",
        "path": str(out_path),
        "url": out_url,
        "name": out_path.name,
        "rel": out_rel,
        "output_rel": out_rel,
        "size": actual_size,
        "seconds": meta_seconds if (submode == "inpaint" or is_dub) else req.seconds,
        "seed": actual_seed,
    }
    if meta_extra.get("split_clips"):
        res_vid["split_clips"] = meta_extra["split_clips"]
    saved_s1_vid = str(plan.get("_preserved_stage1_path") or "").strip()
    if saved_s1_vid:
        s1_p = Path(saved_s1_vid)
        res_vid["preserved_stage1"] = {
            "path": str(s1_p),
            "url": outputs_url(s1_p, Path(app_attr("OUTPUT_DIR", OUTPUT_DIR))),
            "name": s1_p.name,
        }
        if plan.get("_stage2_verify_status") == "unverified":
            res_vid["stage2_verify_status"] = "unverified"
        if plan.get("_stage2_verify_warning"):
            res_vid["stage2_verify_warning"] = str(plan["_stage2_verify_warning"])
    app_attr("_record_last_run", _record_last_run)(
        "video",
        checkpoint=effective_ckpt,
        lora=effective_lora,
        size=actual_size,
        frames=meta_frames,
        duration=meta_seconds,
        quant=str(cfg.get("text_quant") or ""),
        shots=len(norm_shots) if submode == "shots" else 1,
        name=out_path.stem,
    )
    return res_vid


def _worker_gen_swap(
    req: SwapGenReq,
    cfg: dict[str, Any],
    doc: dict[str, Any],
    requested_seed: int | None = None,
) -> dict[str, Any]:
    _enforce_worker_integrity()
    doc = app_attr("_refresh_doc_if_queued_stale", _refresh_doc_if_queued_stale)(cfg, doc)
    run_req, actual_seed, orig_seed = _prepare_worker_seed(req, requested_seed)

    tasks = app_attr("TASKS", None)
    probe_fn = app_attr("probe_media_file", probe_media_file)
    find_fn = app_attr("find_tool", find_tool)
    write_prompt = app_attr("_write_utf8_prompt_file", _write_utf8_prompt_file)
    calc_pad_fn = app_attr("_calc_h3_tail_pad_frames", _calc_h3_tail_pad_frames)
    pad_tail_fn = app_attr("_pad_video_tail_frames", _pad_video_tail_frames)
    trim_fn = app_attr("_trim_video_to_exact_frames", _trim_video_to_exact_frames)
    safe_dir_fn = app_attr("_safe_tela_io_dir", _safe_tela_io_dir)
    out_dir = Path(app_attr("OUTPUT_DIR", OUTPUT_DIR))

    ffmpeg = find_fn("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("未检测到 FFmpeg，请先在顶部『模型管家』一键配置 FFmpeg。")

    role_raw = (req.role_image or "").strip()
    role_p = Path(role_raw) if role_raw else None
    guide_p = Path(req.guide_video.strip())
    scan_rm_pre = app_attr("scan_models_directory", scan_models_directory)(
        Path(cfg["models_dir"]) if cfg.get("models_dir") else None,
        gpu_cc=int(doc.get("gpu_cc") or 0),
        extra_roots=app_attr("_fallback_model_roots", _fallback_model_roots)(cfg, doc),
        tela_version=str(doc.get("tela_version") or ""),
    ) if cfg.get("models_dir") else {}
    has_visual_refmod = any(
        rm.get("has_visual")
        for rm in _parse_refmod_entries(req.refmods, scan_refmods=scan_rm_pre.get("available_refmods"))
    )
    if role_raw:
        if not role_p or not role_p.is_file():
            raise RuntimeError(f"找不到角色参考图：{role_raw}")
    elif not has_visual_refmod:
        raise RuntimeError("请上传角色参考图（或在 v0.5.1+ 中挂载视觉 RefMod 模块）。")
    if not guide_p.is_file():
        raise RuntimeError(f"找不到原动作视频：{guide_p}")

    meta = probe_fn(guide_p)
    if (req.aspect or "").strip().lower() == "custom":
        target_size = resolve_video_size("custom", req.mp, req.size)
    elif req.aspect and req.aspect != "auto":
        target_size = resolve_video_size(req.aspect, req.mp, meta["suggested_size"])
    elif req.size and req.size != "auto" and "x" in req.size:
        ws, hs = req.size.split("x", 1)
        target_size = f"{align32(int(ws))}x{align32(int(hs))}"
    else:
        target_size = resolve_video_size(meta["suggested_aspect"], req.mp or "0.98", meta["suggested_size"])
    tw, th = [int(x) for x in target_size.split("x")]

    # Pre-flight validation BEFORE spending time on FFmpeg preprocessing!
    if req.duration_mode == "preview_5s":
        raw_est_f = min(124, max(5, int(meta.get("nb_frames") or round(float(meta.get("duration") or 5.0) * 24.0))))
        est_grid_f, _ = calc_pad_fn(raw_est_f)
        est_dur = max(5.17, round(est_grid_f / 24.0, 2))
    else:
        raw_est_f = int(meta.get("nb_frames") or round(float(meta.get("duration") or 15.0) * 24.0))
        est_grid_f, _ = calc_pad_fn(raw_est_f) if raw_est_f >= 5 else (0, 0)
        est_dur = round(est_grid_f / 24.0, 2) if est_grid_f > 0 else float(meta.get("duration") or 15.0)
    pre_plan = app_attr("compile_swap_plan", compile_swap_plan)(
        run_req, cfg, doc, target_size=target_size, clip_dur=est_dur, is_preview=False
    )
    if pre_plan["has_errors"]:
        app_attr("_raise_if_plan_blocked", _raise_if_plan_blocked)(pre_plan)

    ts = datetime.datetime.now().strftime("%m%d_%H%M%S")
    stem = f"swap_{ts}_{'5s' if req.duration_mode == 'preview_5s' else 'full'}"
    out_path, out_rel, out_url = _resolve_worker_output_target("swaps", req.out_name, f"{stem}.mp4", ".mp4")
    orig_ref_path = out_path.with_name(f"{out_path.stem}_orig_ref.mp4")
    orig_url = outputs_url(orig_ref_path, out_dir)
    guide_input_path = safe_dir_fn() / f"guide_{ts}_{uuid.uuid4().hex[:6]}_in.mp4"

    in_time_args: list[str] = []
    out_time_args: list[str] = []
    if req.duration_mode == "preview_5s":
        start_s = max(0.0, float(req.start_sec))
        src_dur = float(meta.get("duration") or 0.0)
        if src_dur > 0:
            if src_dur <= 5.5:
                if start_s > 0.0 and tasks is not None:
                    tasks.log(f"原视频总长 {src_dur:.2f}s，已自动从 0.0s 起完整取段（忽略起始秒 {start_s:.1f}s）。")
                start_s = 0.0
            elif start_s + 5.17 > src_dur:
                clamped_s = max(0.0, round(src_dur - 5.20, 2))
                if tasks is not None:
                    tasks.log(f"起始秒 {start_s:.1f}s 剩余时长不足 5 秒，已自动前移至 {clamped_s:.2f}s。")
                start_s = clamped_s
        if start_s > 0:
            in_time_args = ["-ss", f"{start_s:.2f}"]
        out_time_args = ["-frames:v", "124", "-t", "5.18"]

    crop_fit = f"scale={tw}:{th}:force_original_aspect_ratio=increase,crop={tw}:{th},setsar=1"

    if tasks is not None:
        tasks.log("第 1/2 步：正在使用 FFmpeg 无变形居中裁切并对齐 24fps 帧率...")
    rc_orig = tasks.run_cmd([
        ffmpeg, "-y", *in_time_args, "-i", str(guide_p),
        "-r", "24", "-vf", crop_fit, *out_time_args,
        "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
        str(orig_ref_path),
    ])
    if rc_orig != 0 or not orig_ref_path.is_file():
        raise RuntimeError("FFmpeg 预处理原视频失败。")

    orig_frames = 0
    pad_frames = 0
    try:
        orig_meta = probe_fn(orig_ref_path)
        orig_frames = int(orig_meta.get("nb_frames") or 0)
        if orig_frames <= 0 and float(orig_meta.get("duration") or 0.0) > 0:
            orig_frames = int(round(float(orig_meta["duration"]) * 24.0))
        grid_frames, pad_frames = calc_pad_fn(orig_frames)
        orig_has_audio = bool(orig_meta.get("has_audio"))

        if req.blur_mode == "none":
            if pad_frames > 0:
                if tasks is not None:
                    tasks.log(
                        f"原片段 {orig_frames} 帧 ({orig_frames / 24.0:.2f}s) 不足 17k+5 网格，已临时尾帧补齐 +{pad_frames} 帧至 {grid_frames} 帧防引擎截短，渲染后将裁回精确 {orig_frames} 帧。"
                    )
                if not pad_tail_fn(
                    ffmpeg,
                    orig_ref_path,
                    guide_input_path,
                    orig_frames=orig_frames,
                    pad_frames=pad_frames,
                    has_audio=orig_has_audio,
                    crf=18,
                ):
                    raise RuntimeError("FFmpeg 尾帧补齐预处理原视频失败。")
            else:
                shutil.copy2(str(orig_ref_path), str(guide_input_path))
        else:
            if req.blur_mode == "full_body":
                blur_vf = "split[main][tmp];[tmp]crop=iw*0.68:ih*0.76:iw*0.16:ih*0.10,avgblur=22[blur];[main][blur]overlay=W*0.16:H*0.10"
            else:
                blur_vf = "split[main][tmp];[tmp]crop=iw*0.56:ih*0.42:iw*0.22:ih*0.08,avgblur=26[blur];[main][blur]overlay=W*0.22:H*0.08"
            if pad_frames > 0:
                if tasks is not None:
                    tasks.log(
                        f"原片段 {orig_frames} 帧 ({orig_frames / 24.0:.2f}s) 不足 17k+5 网格，已临时尾帧补齐 +{pad_frames} 帧至 {grid_frames} 帧防引擎截短，渲染后将裁回精确 {orig_frames} 帧。"
                    )
                if not pad_tail_fn(
                    ffmpeg,
                    orig_ref_path,
                    guide_input_path,
                    orig_frames=orig_frames,
                    pad_frames=pad_frames,
                    has_audio=orig_has_audio,
                    vf_prefix=blur_vf,
                    crf=18,
                ):
                    raise RuntimeError("FFmpeg 模糊预处理原视频失败。")
            else:
                rc_ff = tasks.run_cmd([
                    ffmpeg, "-y", "-i", str(orig_ref_path),
                    "-r", "24", "-vf", blur_vf,
                    "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                    str(guide_input_path),
                ])
                if rc_ff != 0 or not guide_input_path.is_file():
                    raise RuntimeError("FFmpeg 模糊预处理原视频失败。")

        in_meta = probe_fn(guide_input_path)
        if req.audio_mode in ("auto", "forced"):
            if in_meta["has_audio"]:
                final_audio = "forced"
            else:
                final_audio = "generate"
                if tasks is not None:
                    tasks.log("提示：原动作视频不含音轨，已自动切换为 AI 同步配音 (generate)。")
        else:
            final_audio = req.audio_mode

        raw_roles = list(getattr(req, "extra_ref_roles", None) or [])
        extra_imgs: list[Path] = []
        extra_roles: list[str] = []
        for idx, raw_extra in enumerate(req.extra_ref_images):
            cleaned_extra = _parse_ref_item_modifiers(str(raw_extra or ""))["path"]
            if cleaned_extra and Path(cleaned_extra).is_file():
                extra_imgs.append(Path(cleaned_extra))
                extra_roles.append(str(raw_roles[idx]).strip() if idx < len(raw_roles) else "")
                if len(extra_imgs) >= 6:
                    break

        custom_prompt = _unwrap_nested_swap_prompt(req.custom_prompt)
        is_viggle_edit = (req.swap_engine or "ref2va").strip().lower() == "viggle_edit"
        if custom_prompt.strip():
            final_prompt = custom_prompt.strip()
        elif is_viggle_edit:
            final_prompt = (req.role_desc or req.target_desc or "Edit the video according to the reference keyframes.").strip()
        elif _is_complete_prompt(req.role_desc):
            final_prompt = req.role_desc.strip()
        else:
            final_prompt = _build_swap_prompt(
                role_desc=req.role_desc,
                target_desc=req.target_desc,
                char_type=req.char_type,
                prompt_style=req.prompt_style,
                is_turnaround=req.is_turnaround,
                keep_bg=req.keep_bg,
                blur_mode=req.blur_mode,
                keep_audio=final_audio == "forced",
                extra_count=len(extra_imgs),
                extra_ref_roles=extra_roles,
                swap_scene_note=getattr(req, "swap_scene_note", ""),
            )

        clip_dur = float(in_meta.get("duration") or (5.17 if req.duration_mode == "preview_5s" else 15.0))
        pfile = write_prompt("swap", final_prompt)
        neg_arg = ""
        if float(req.cfg or 1.0) > 1.0 and req.prompt_neg.strip():
            neg_file = write_prompt("swap_neg", req.prompt_neg)
            neg_arg = f"@{neg_file}"

        tela_out_path, is_staged = _prepare_render_out_path(out_path)
        plan = app_attr("compile_swap_plan", compile_swap_plan)(
            run_req,
            cfg,
            doc,
            target_size=target_size,
            clip_dur=clip_dur,
            final_audio=final_audio,
            guide_input_path_str=str(guide_input_path),
            out_path_str=str(tela_out_path),
            prompt_arg=f"@{pfile}",
            neg_prompt_arg=neg_arg,
            is_preview=False,
        )
        app_attr("_raise_if_plan_blocked", _raise_if_plan_blocked)(plan)

        eff = plan["effective"]
        final_ckpt = eff["checkpoint"]
        final_lora = eff["lora"]
        if tasks is not None:
            if eff["guide_mp"]:
                tasks.log(f"参考视频精细度：guide_megapixels={eff['guide_mp']} (默认 0.23)")
            if eff["use_window"]:
                tasks.log(f"▶ 启用长视频分窗换人 (时长={clip_dur:.1f}s, 窗口={eff['window_frames']}帧, 重叠={eff['window_overlap']}帧)")
            eng_tag = "Viggle 视频编辑" if is_viggle_edit else ("Viggle 换人" if (req.swap_engine or "").strip().lower() == "viggle_swap" else "Tela 角色替换")
            tasks.log(f"第 2/2 步：启动 {eng_tag} ({target_size}, 片段={clip_dur:.1f}s) ...")
            tasks.log(f"实际随机种子：{actual_seed}" if orig_seed < 0 else f"固定种子：{actual_seed}")

        exec_exc: Exception | None = None
        try:
            rc = _execute_planned_tela_cmds(
                plan,
                cfg,
                tela_out_path,
                out_path,
                is_staged,
                stage1_log=f"▶ [阶段 1/2] 正在执行换人一采 + 潜空间二采 (SelfLift → {eff.get('stage2_size', '')}) ...",
                stage2_log=f"▶ [阶段 2/2] 二采完成（显存已释放），接力执行像素后处理超分 (→ {eff.get('final_size', '')}) ...",
            )
        except Exception as exc:
            exec_exc = exc
            rc = -1
        finally:
            guide_input_path.unlink(missing_ok=True)
        if exec_exc is not None:
            _attach_preserved_stage1_and_raise(
                "swap", plan, req, eff, actual_seed, orig_seed, final_prompt,
                f"换人渲染失败：{exec_exc}", cause=exec_exc,
            )
        if rc != 0 or not out_path.is_file():
            err = tasks.last_tela_error() if tasks is not None else ""
            _attach_preserved_stage1_and_raise(
                "swap", plan, req, eff, actual_seed, orig_seed, final_prompt,
                f"换人渲染失败：{err or '请点击上方日志查看详情'}",
            )
    except BaseException:
        orig_ref_path.unlink(missing_ok=True)
        guide_input_path.unlink(missing_ok=True)
        raise

    if pad_frames > 0 and orig_frames > 0:
        raw_out_meta = probe_fn(out_path)
        raw_out_frames = int(raw_out_meta.get("nb_frames") or 0)
        if raw_out_frames <= 0 and float(raw_out_meta.get("duration") or 0.0) > 0:
            raw_out_frames = int(round(float(raw_out_meta["duration"]) * 24.0))
        if raw_out_frames > orig_frames:
            if trim_fn(
                ffmpeg,
                out_path,
                orig_frames,
                crf=int(req.crf if req.crf is not None else 16),
                pix_fmt=req.pix_fmt,
            ):
                if tasks is not None:
                    tasks.log(
                        f"已裁去临时补齐的 {raw_out_frames - orig_frames} 帧尾帧，成片精确对齐原片段 {orig_frames} 帧 ({orig_frames / 24.0:.2f}s)。"
                    )

    final_meta = probe_fn(out_path)
    final_frames = int(final_meta.get("nb_frames") or 0)
    if final_frames <= 0 and float(final_meta.get("duration") or 0.0) > 0:
        final_frames = int(round(float(final_meta["duration"]) * 24.0))
    if final_frames <= 0:
        final_frames = orig_frames if orig_frames > 0 else int(round(clip_dur * 24.0))
    final_dur = float(final_meta.get("duration") or 0.0)
    if final_dur <= 0:
        final_dur = (orig_frames / 24.0) if orig_frames > 0 else clip_dur

    actual_size = app_attr("_resolve_actual_output_size", _resolve_actual_output_size)(
        out_path,
        target_size,
        str(eff.get("upscaler") or ""),
        float(getattr(req, "upscaler_scale", 2.0) or 2.0),
        str(eff.get("upscaler_family") or ""),
        latent_upscaler_spec=str(eff.get("latent_upscaler") or ""),
        latent_scale=float(eff.get("latent_upscaler_scale") or 2.0),
    )
    el_sec_sw, el_txt_sw = app_attr("_current_task_elapsed", _current_task_elapsed)()
    app_attr("_write_output_meta", _write_output_meta)(out_path, {
        "kind": "swap",
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "elapsed_sec": el_sec_sw,
        "elapsed_text": el_txt_sw,
        "checkpoint": final_ckpt,
        "lora": final_lora,
        "size": actual_size,
        "base_size": target_size,
        "upscaler": str(eff.get("upscaler") or ""),
        "upscaler_family": str(eff.get("upscaler_family") or ""),
        "latent_upscaler": str(eff.get("latent_upscaler") or ""),
        "controlnet": str(eff.get("controlnet") or ""),
        "dials": list(eff.get("dials") or []),
        "duration": round(final_dur, 2),
        "frames": final_frames,
        "seed": actual_seed,
        "requested_seed": orig_seed,
        "prompt": final_prompt,
        "params": {**req.model_dump(), "seed": orig_seed},
    })
    app_attr("_record_last_run", _record_last_run)(
        "swap",
        checkpoint=final_ckpt,
        lora=final_lora,
        size=actual_size,
        frames=final_frames,
        duration=round(final_dur, 2),
        quant=str(cfg.get("text_quant") or ""),
        name=out_path.stem,
    )
    res_sw: dict[str, Any] = {
        "kind": "swap",
        "path": str(out_path),
        "url": out_url,
        "orig_url": orig_url if orig_ref_path.is_file() else "",
        "name": out_path.name,
        "rel": out_rel,
        "output_rel": out_rel,
        "size": actual_size,
        "seed": actual_seed,
    }
    saved_s1_sw = str(plan.get("_preserved_stage1_path") or "").strip()
    if saved_s1_sw:
        s1_p = Path(saved_s1_sw)
        res_sw["preserved_stage1"] = {
            "path": str(s1_p),
            "url": outputs_url(s1_p, Path(app_attr("OUTPUT_DIR", OUTPUT_DIR))),
            "name": s1_p.name,
        }
        if plan.get("_stage2_verify_status") == "unverified":
            res_sw["stage2_verify_status"] = "unverified"
        if plan.get("_stage2_verify_warning"):
            res_sw["stage2_verify_warning"] = str(plan["_stage2_verify_warning"])
    return res_sw


def _worker_gen_upscale(
    req: UpscaleReq,
    cfg: dict[str, Any],
    doc: dict[str, Any],
    requested_seed: int | None = None,
) -> dict[str, Any]:
    _enforce_worker_integrity()
    doc = app_attr("_refresh_doc_if_queued_stale", _refresh_doc_if_queued_stale)(cfg, doc)
    run_req, actual_seed, orig_seed = _prepare_worker_seed(req, requested_seed)

    in_p = Path((req.input_path or "").strip())
    if not in_p.is_file():
        raise RuntimeError(f"找不到输入文件：{req.input_path}")
    is_vid = _is_video_path(str(in_p))
    ext = ".mp4" if is_vid else ".png"
    ts = datetime.datetime.now().strftime("%m%d_%H%M%S")
    is_relay = "relay" in (req.upscaler or "").lower()
    eng_tag = "relayvsr" if is_relay else "seedvr2"
    auto_name = f"up_{eng_tag}_{ts}_{float(req.scale or 2.0):g}x{ext}"
    out_path, out_rel, out_url = _resolve_worker_output_target("upscales", req.out_name, auto_name, ext)

    tela_out_path, is_staged = _prepare_render_out_path(out_path)
    plan = app_attr("compile_upscale_plan", compile_upscale_plan)(
        run_req, cfg, doc, out_path_str=str(tela_out_path), is_preview=False
    )
    app_attr("_raise_if_plan_blocked", _raise_if_plan_blocked)(plan)

    tasks = app_attr("TASKS", None)
    eff = plan["effective"]
    if tasks is not None:
        tasks.log(f"执行高清超分 ({eff['upscaler_family'] or req.upscaler}, {float(req.scale or 2.0):g}×, 输入={in_p.name}) ...")
        if not is_relay:
            tasks.log(f"实际随机种子：{actual_seed}" if orig_seed < 0 else f"固定种子：{actual_seed}")

    rc = _execute_planned_tela_cmds(
        plan,
        cfg,
        tela_out_path,
        out_path,
        is_staged,
        tela_caps=doc.get("tela_caps") if isinstance(doc, dict) else None,
        relayvsr_chunk_mode=str(getattr(req, "relayvsr_chunk_mode", "auto") or "auto"),
        relayvsr_chunk_sec=float(getattr(req, "relayvsr_chunk_sec", 30.0) or 30.0),
        relayvsr_chunk_overlap_frames=int(getattr(req, "relayvsr_chunk_overlap_frames", 0) or 0),
    )
    if rc != 0 or not out_path.is_file():
        err = tasks.last_tela_error() if tasks is not None else ""
        raise RuntimeError(f"高清超分失败：{err or '请点击上方日志查看详情'}")

    out_size = ""
    if is_vid:
        ometa = app_attr("probe_media_file", probe_media_file)(out_path)
        if ometa.get("width") and ometa.get("height"):
            out_size = f"{ometa['width']}x{ometa['height']}"
    else:
        iw, ih, _ = app_attr("_probe_image_dimensions", _probe_image_dimensions)(out_path)
        if iw > 0 and ih > 0:
            out_size = f"{iw}x{ih}"

    el_sec_up, el_txt_up = app_attr("_current_task_elapsed", _current_task_elapsed)()
    app_attr("_write_output_meta", _write_output_meta)(out_path, {
        "kind": "upscale",
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "elapsed_sec": el_sec_up,
        "elapsed_text": el_txt_up,
        "upscaler": eff["upscaler"],
        "upscaler_family": eff["upscaler_family"],
        "scale": float(req.scale or 2.0),
        "size": out_size,
        "seed": actual_seed,
        "requested_seed": orig_seed,
        "params": {**req.model_dump(), "seed": orig_seed},
    })
    return {
        "kind": "upscale",
        "path": str(out_path),
        "url": out_url,
        "name": out_path.name,
        "rel": out_rel,
        "output_rel": out_rel,
        "size": out_size,
        "seed": actual_seed,
    }


# ==============================================================================
# Unified Task Registry & Batch Enqueue Helpers
# ==============================================================================
@dataclass(frozen=True)
class GenerationTaskSpec:
    """Binds a generation task kind to its schema, plan compiler, worker, and output folder."""

    kind: str
    request_model: type[BaseModel]
    compiler: Callable[..., dict[str, Any]]
    worker: Callable[..., dict[str, Any]]
    output_folder: str


TASK_REGISTRY: dict[str, GenerationTaskSpec] = {
    "image": GenerationTaskSpec(
        kind="image",
        request_model=ImageGenReq,
        compiler=compile_image_plan,
        worker=_worker_gen_image,
        output_folder="images",
    ),
    "video": GenerationTaskSpec(
        kind="video",
        request_model=VideoGenReq,
        compiler=compile_video_plan,
        worker=_worker_gen_video,
        output_folder="videos",
    ),
    "swap": GenerationTaskSpec(
        kind="swap",
        request_model=SwapGenReq,
        compiler=compile_swap_plan,
        worker=_worker_gen_swap,
        output_folder="swaps",
    ),
    "upscale": GenerationTaskSpec(
        kind="upscale",
        request_model=UpscaleReq,
        compiler=compile_upscale_plan,
        worker=_worker_gen_upscale,
        output_folder="upscales",
    ),
}

_LAST_BROADCAST_COMP_SEQ = 0


def _sync_last_broadcast_comp_seq(val: int) -> None:
    for mod_name in ("studio.app", "studio.services"):
        mod_obj = sys.modules.get(mod_name)
        if mod_obj is not None and hasattr(mod_obj, "_LAST_BROADCAST_COMP_SEQ"):
            setattr(mod_obj, "_LAST_BROADCAST_COMP_SEQ", val)


def _broadcast_queue_change(snap: dict[str, Any]) -> None:
    global _LAST_BROADCAST_COMP_SEQ
    comp_seq = int(snap.get("completion_seq") or 0)
    if comp_seq < _LAST_BROADCAST_COMP_SEQ:
        _LAST_BROADCAST_COMP_SEQ = 0
        _sync_last_broadcast_comp_seq(0)
    payload: dict[str, Any] = {"queue_updated": True, "queue": snap}
    notify_ctrl = app_attr("COMPLETION_NOTIFY", COMPLETION_NOTIFY)
    sd_ctrl = app_attr("AUTO_SHUTDOWN", AUTO_SHUTDOWN)
    if comp_seq > _LAST_BROADCAST_COMP_SEQ and snap.get("active") is None and snap.get("last_completed"):
        _LAST_BROADCAST_COMP_SEQ = comp_seq
        _sync_last_broadcast_comp_seq(comp_seq)
        completed = snap["last_completed"]
        payload["queue_event"] = "done"
        payload["completed"] = completed
        if notify_ctrl is not None:
            notify_ctrl.on_task_finished(completed, snap)
        if sd_ctrl is not None:
            sd_snap = sd_ctrl.on_task_finished(completed, snap)
            if sd_snap is not None:
                payload["auto_shutdown"] = sd_snap
    elif int(snap.get("total_queued") or 0) > 0 and sd_ctrl is not None:
        aborted = sd_ctrl.on_queue_enqueue()
        if aborted is not None:
            payload["auto_shutdown"] = aborted
    tasks = app_attr("TASKS", None)
    if snap.get("history_save_error"):
        payload["history_save_error"] = snap["history_save_error"]
        if tasks is not None:
            tasks.log(f"⚠ {snap['history_save_error']}（队列将继续执行后续任务，记录已暂存内存待重试）")
    if tasks is not None:
        tasks._broadcast(payload)


def _get_doc_for_enqueue(cfg: dict[str, Any]) -> dict[str, Any]:
    mdir = cfg.get("models_dir", "")
    queue_ctrl = app_attr("QUEUE_CTRL", None)
    tasks = app_attr("TASKS", None)
    busy = bool((queue_ctrl is not None and queue_ctrl.is_any_busy()) or (tasks is not None and tasks.running))
    if busy:
        doc = dict(app_attr("get_cached_doctor", get_cached_doctor)(mdir, max_age=30.0))
        doc["_stale_while_busy"] = True
        return doc
    return app_attr("run_tela_doctor", run_tela_doctor)(mdir)


def _render_task_base_title(kind: str, req: Any, *, step_desc: str = "") -> str:
    if kind == "image":
        if (getattr(req, "image_submode", "standard") or "standard").strip().lower() == "inpaint":
            return "局部重绘 / FaceFix 图像"
        return "生成超清图像"
    if kind == "upscale":
        eng = "RelayVSR" if "relay" in str(getattr(req, "upscaler", "")).lower() else "SeedVR2"
        sc = float(getattr(req, "scale", 2.0) or 2.0)
        return f"高清超分 ({eng} {sc:g}×)"
    if kind == "video":
        step_tag = f" · {step_desc}" if step_desc and step_desc != "自动步" else ""
        vsub = (getattr(req, "video_submode", "standard") or "standard").strip().lower()
        if vsub == "shots":
            return f"多镜头故事板连拍 ({len(getattr(req, 'shots', None) or [])}镜{step_tag})"
        if vsub == "inpaint":
            return f"视频局部重绘 ({req.seconds:g}秒{step_tag})"
        if vsub == "dub" or (getattr(req, "dub_video", "") or "").strip():
            return "无损音频配音 (Dub)"
        if vsub == "extend" or (getattr(req, "extend_clip", "") or "").strip():
            frames = seconds_to_h3_frames(req.seconds)
            return f"视频无缝续写 ({req.seconds:g}秒 · {frames}帧{step_tag})"
        frames = seconds_to_h3_frames(req.seconds)
        return f"生成 {req.seconds:g} 秒 ({frames}帧{step_tag}) 有声视频"
    eng = (getattr(req, "swap_engine", "ref2va") or "ref2va").strip().lower()
    prefix = "Viggle 视频编辑" if eng == "viggle_edit" else ("Viggle 换人" if eng == "viggle_swap" else "视频换人")
    return f"{prefix} (5秒试片)" if getattr(req, "duration_mode", "preview_5s") == "preview_5s" else f"{prefix} (全长输出)"


def _enqueue_render_batch(
    kind: str,
    req: ImageGenReq | VideoGenReq | SwapGenReq | UpscaleReq,
    cfg: dict[str, Any],
    doc: dict[str, Any],
    source: str = "webui",
) -> dict[str, Any]:
    app_attr("enforce_task_integrity_or_raise", enforce_task_integrity_or_raise)("task")
    spec = TASK_REGISTRY[kind]
    worker_fn = app_attr(spec.worker.__name__, spec.worker)
    preview_plan: dict[str, Any] | None = None
    if source == "webui":
        preview_fn = app_attr("_preview_render_plan", _preview_render_plan)
        preview_plan = preview_fn(PreviewCmdReq(task=kind, params=req.model_dump()), cfg, doc)
        readiness = preview_plan["readiness"]
        if not readiness["ready"]:
            raise HTTPException(status_code=400, detail="；".join(readiness["reasons"]))
    orig_requested_seed = int(req.seed if req.seed is not None else -1)
    seeds = expand_batch_seeds(orig_requested_seed, int(req.batch_count or 1), str(req.batch_seed_mode or "random"))
    total = len(seeds)
    batch_group = uuid.uuid4().hex[:8] if total > 1 else ""
    step_desc = str(((preview_plan or {}).get("effective") or {}).get("step_desc") or "").strip()
    if not step_desc and kind == "video":
        knots_raw = str(getattr(req, "knots", "") or "").strip()
        if knots_raw:
            parts = [p for p in knots_raw.split(",") if p.strip()]
            if len(parts) >= 2:
                step_desc = f"{len(parts) - 1}步(Sigmas)"
        elif int(getattr(req, "steps", 0) or 0) > 0:
            step_desc = f"{int(req.steps)}步"
    base_title = _render_task_base_title(kind, req, step_desc=step_desc)
    prompt_preview = (
        getattr(req, "prompt", "")
        or getattr(req, "custom_prompt", "")
        or getattr(req, "role_desc", "")
        or (Path(str(getattr(req, "input_path", "") or "")).name if kind == "upscale" else "")
        or ""
    ).strip()

    resolve_seed_fn = app_attr("_resolve_runtime_seed", _resolve_runtime_seed)
    seed_mode_norm = str(req.batch_seed_mode or "random").strip().lower()
    batch_specs: list[dict[str, Any]] = []
    used_seeds: set[int] = set()
    for idx, seed_val in enumerate(seeds, 1):
        actual_seed = resolve_seed_fn(seed_val, avoid=used_seeds)
        used_seeds.add(actual_seed)
        if total > 1 and seed_mode_norm == "increment":
            item_requested_seed = actual_seed
        elif total > 1 and seed_mode_norm == "same":
            item_requested_seed = orig_requested_seed if orig_requested_seed < 0 else actual_seed
        elif total > 1:
            item_requested_seed = -1
        else:
            item_requested_seed = orig_requested_seed
        item_req = req.model_copy(
            deep=True,
            update={
                "seed": actual_seed,
                "batch_count": 1,
                "batch_seed_mode": req.batch_seed_mode,
            },
        )
        reuse_params = {**item_req.model_dump(mode="json"), "seed": item_requested_seed}
        title = base_title
        if total > 1:
            seed_tag = f"seed={actual_seed}"
            title = f"{base_title} [{idx}/{total} · {seed_tag}]"
        batch_specs.append({
            "kind": kind,
            "title": title,
            "target_fn": worker_fn,
            "target_args": (item_req, cfg, doc, item_requested_seed),
            "params": reuse_params,
            "prompt": prompt_preview,
            "out_name": str(item_req.out_name or ""),
            "seed": actual_seed,
            "seed_mode": str(req.batch_seed_mode or "random"),
            "batch_base_seed": orig_requested_seed,
            "batch_group": batch_group,
            "batch_index": idx,
            "batch_total": total,
        })

    sd_ctrl = app_attr("AUTO_SHUTDOWN", AUTO_SHUTDOWN)
    if sd_ctrl is not None:
        sd_ctrl.on_queue_enqueue()

    queue_ctrl = app_attr("QUEUE_CTRL", None)
    try:
        queued_tasks = queue_ctrl.enqueue_render_batch(batch_specs, source=source)
    except RuntimeError as exc:
        if source == "webui":
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise

    sd_snap = sd_ctrl.snapshot() if sd_ctrl is not None else {}
    res_payload: dict[str, Any] = {
        "ok": True,
        "queued": len(queued_tasks),
        "tasks": queued_tasks,
        "queue": queue_ctrl.snapshot(),
        "auto_shutdown": sd_snap,
    }
    if sd_snap.get("cancel_failed"):
        res_payload["auto_shutdown_warning"] = (
            f"新任务已入队，但撤销系统定时关机失败：{sd_snap.get('command_error') or '请立即重试取消'}"
        )
    return res_payload


def rerun_history_task(task_id: str) -> dict[str, Any]:
    queue_ctrl = app_attr("QUEUE_CTRL", None)
    item = queue_ctrl.get_task(task_id, sanitize_paths=False)
    if item is None:
        raise HTTPException(status_code=404, detail="找不到指定任务记录")
    kind = str(item.get("kind") or "").strip().lower()
    raw_params = item.get("params")
    spec = TASK_REGISTRY.get(kind)
    if spec is None or not isinstance(raw_params, dict):
        raise HTTPException(status_code=400, detail="该历史记录缺少可重跑参数")
    cfg = app_attr("load_config", load_config)()
    if not cfg.get("models_dir"):
        raise HTTPException(status_code=400, detail="请先配置模型目录")
    doc = app_attr("_get_doc_for_enqueue", _get_doc_for_enqueue)(cfg)
    req_obj: Any = spec.request_model(**{k: v for k, v in raw_params.items() if k in spec.request_model.model_fields})
    return app_attr("_enqueue_render_batch", _enqueue_render_batch)(kind, req_obj, cfg, doc, source="webui")


__all__ = [
    "GenerationTaskSpec",
    "TASK_REGISTRY",
    "_COMPLETE_PROMPT_RE",
    "_LAST_BROADCAST_COMP_SEQ",
    "_SWAP_WRAP_HEAD",
    "_SWAP_WRAP_MID",
    "_broadcast_queue_change",
    "_build_swap_prompt",
    "_enforce_worker_integrity",
    "_enqueue_render_batch",
    "_finalize_render_out_path",
    "_get_doc_for_enqueue",
    "_is_complete_prompt",
    "_prepare_render_out_path",
    "_prepare_shots_for_tela",
    "_raise_if_plan_blocked",
    "_refresh_doc_if_queued_stale",
    "_render_task_base_title",
    "_resolve_runtime_seed",
    "_safe_tela_io_dir",
    "_stage_tela_audio_spec",
    "_stage_tela_cmd_for_windows",
    "_stage_tela_colon_spec",
    "_stage_tela_input_path",
    "_stage_tela_mask_spec",
    "_stage_tela_ref_spec",
    "_tela_sidecar_pairs",
    "_unwrap_nested_swap_prompt",
    "_worker_gen_image",
    "_worker_gen_swap",
    "_worker_gen_upscale",
    "_worker_gen_video",
    "_write_utf8_prompt_file",
    "rerun_history_task",
]
