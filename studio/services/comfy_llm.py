# -*- coding: utf-8 -*-
"""ComfyUI workflow parser, OpenAI-compatible LLM/vision gateway, and H3 prompt assistants."""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any
from urllib.parse import urlparse
import uuid

from fastapi import HTTPException
import requests

from studio.compilers.media_grid import (
    VALID_SAMPLERS,
    _detect_requested_window_beats,
    probe_media_file,
    resolve_video_size,
    seconds_to_h3_frames,
    validate_knots_csv,
)
from studio.compilers.solver_guards import _lint_prompt_density
from studio.core.config_store import load_config
from studio.core.context import OUTPUT_DIR, app_attr, no_window_flags
from studio.core.hardware_doctor import find_tool

logger = logging.getLogger("tela_studio")
from studio.h3_prompt_skill import (
    H3_MAX_TOKENS,
    H3_TEMPERATURE,
    H3SkillError,
    H3SkillRoute,
    build_h3_repair_instruction,
    build_h3_system_prompt,
    resolve_h3_skill_route,
    validate_h3_prompt_output,
)
from studio.model_registry import scan_models_directory
from studio.schemas import (
    AiWritePromptReq,
    AnalyzeMediaReq,
    LlmModelsReq,
    LlmTestReq,
    PolishPromptReq,
    SwapWatchReq,
)
from studio.services.local_ai_agent import (
    detect_cli_meta_error,
    discover_local_ai_agents,
    local_agent_configured,
    normalize_llm_provider,
    resolve_local_ai_agent,
    run_local_agent_chat,
    unload_local_llm_models,
)


# ==============================================================================
# ComfyUI High-Value Parameter Extractor (API JSON + UI Workflow JSON)
# ==============================================================================
def _snap_aspect(raw_aspect: str) -> str:
    low = (raw_aspect or "").lower()
    for asp in ("21:9", "16:9", "9:16", "4:3", "3:4", "1:1"):
        if asp in low:
            return asp
    return "16:9"


def _snap_mp(raw_mp: float) -> str:
    choices = [0.1, 0.4, 0.5, 0.7, 0.98, 1.5, 2.0]
    best = min(choices, key=lambda c: abs(c - raw_mp))
    return f"{best:g}"


SWAP_EXTRA_REF_ROLE_DESCRIPTIONS: dict[str, str] = {
    "outfit": "outfit, clothing, and wearable styling details for <Subject 1>",
    "prop": "handheld or interactive prop/object details",
    "bg": "background environment, set, and lighting reference",
    "symbol": "graphic symbol, emblem, logo, or visual motif element",
    "face": "supplementary facial/hair identity angle for <Subject 1>",
    "other": "supplementary outfit/prop/scene details for <Subject 1>",
}


def describe_extra_ref_role(role: str) -> str:
    """Maps a Swap `<Picture 2..7>` role key or custom label to an English prompt clause."""
    cleaned = " ".join(str(role or "").replace("\r", " ").replace("\n", " ").split()).strip()
    if not cleaned:
        return SWAP_EXTRA_REF_ROLE_DESCRIPTIONS["other"]
    key = cleaned.lower()
    if key in SWAP_EXTRA_REF_ROLE_DESCRIPTIONS:
        return SWAP_EXTRA_REF_ROLE_DESCRIPTIONS[key]
    return f"supplementary reference ({cleaned[:80]})"


def format_extra_ref_roles_prompt(
    extra_count: int,
    extra_ref_roles: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Formats `<Picture 2..7>` role definitions cleanly for Swap prompts and LLM rules."""
    roles = list(extra_ref_roles or [])
    count = max(0, int(extra_count or 0))
    return [
        f"<Picture {idx + 2}> provides {describe_extra_ref_role(roles[idx] if idx < len(roles) else '')}."
        for idx in range(count)
    ]


def _extract_bg_pic_indices(extra_roles: list[str] | tuple[str, ...] | None) -> list[int]:
    """Returns 1-based `<Picture K>` indices (starting at 2) whose role is `bg`."""
    return [idx + 2 for idx, r in enumerate(extra_roles or []) if str(r or "").strip().lower() == "bg"]


def _parse_comfy_workflow_json(raw_json: str, models_dir: str = "", gpu_cc: int = 0) -> dict[str, Any]:
    """Extracts ONLY quality-impacting H3 parameters from a ComfyUI API or UI workflow JSON.
    Ignores second-pass latent upscaling, tiny preview VAE (taeh3), VHS muxers, and UI glue nodes.
    """
    try:
        doc = json.loads(raw_json)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"JSON 格式无效，请确认粘贴了完整的 ComfyUI 工作流 JSON：{exc}") from exc

    if not isinstance(doc, dict):
        raise HTTPException(status_code=400, detail="ComfyUI JSON 根节点必须是对象")

    # Normalize BOTH API-format {id: {class_type, inputs, _meta}} AND UI-format {nodes: [...]}
    nodes: dict[str, dict[str, Any]] = {}
    if isinstance(doc.get("nodes"), list):
        for n in doc["nodes"]:
            if not isinstance(n, dict):
                continue
            nid = str(n.get("id", len(nodes)))
            ctype = str(n.get("type") or "")
            wvals = n.get("widgets_values") if isinstance(n.get("widgets_values"), list) else []
            title = str(n.get("title") or ctype)
            inputs: dict[str, Any] = {}
            # Map common UI widget positions to semantic keys
            if ctype == "ManualSigmas" and wvals:
                inputs["sigmas"] = wvals[0]
            elif ctype == "SplitSigmas" and wvals:
                inputs["step"] = wvals[0]
                for link_in in (n.get("inputs") or []):
                    if isinstance(link_in, dict) and link_in.get("name") == "sigmas" and link_in.get("link") is not None:
                        inputs["sigmas_link"] = link_in.get("link")
            elif ctype == "DisableNoise":
                inputs["_disable_noise"] = True
            elif ctype == "MiniMaxH3LoRACompatibilityLoaderT8Advanced" and wvals:
                inputs["_t8_widgets"] = wvals
            elif ctype == "BlockSparseAttention" and len(wvals) >= 5:
                inputs["selection"] = wvals[0]
                inputs["selection.tau"] = wvals[1]
                inputs["start_percent"] = wvals[2]
                inputs["end_percent"] = wvals[3]
                if len(wvals) >= 6:
                    inputs["min_tokens"] = wvals[5]
            elif ctype == "KSamplerSelect" and wvals:
                inputs["sampler_name"] = wvals[0]
            elif ctype == "UNETLoader" and wvals:
                inputs["unet_name"] = wvals[0]
            elif ctype == "CLIPLoader" and wvals:
                inputs["clip_name"] = wvals[0]
            elif ctype in ("LoraLoader", "LoraLoaderModelOnly") and len(wvals) >= 2:
                inputs["lora_name"] = wvals[0]
                inputs["strength_model"] = wvals[1]
            elif ctype == "ResolutionSelector" and len(wvals) >= 2:
                inputs["aspect_ratio"] = wvals[0]
                inputs["megapixels"] = wvals[1]
            elif ctype in ("PrimitiveFloat", "PrimitiveInt") and wvals:
                inputs["value"] = wvals[0]
            elif ctype == "RandomNoise" and wvals:
                inputs["noise_seed"] = wvals[0]
            elif ctype in ("PrimitiveStringMultiline", "CLIPTextEncode") and wvals:
                inputs["value"] = wvals[0]
            elif ctype in ("ModelSamplingAuraFlow", "ModelSamplingSD3") and wvals:
                inputs["shift"] = wvals[0]
            elif ctype == "CFGGuider" and wvals:
                inputs["cfg"] = wvals[0]
            nodes[nid] = {"class_type": ctype, "inputs": inputs, "_meta": {"title": title}}
    else:
        for nid, node in doc.items():
            if isinstance(node, dict) and node.get("class_type"):
                nodes[str(nid)] = node

    if not nodes:
        raise HTTPException(status_code=400, detail="未在 JSON 中识别到有效的 ComfyUI 节点。")

    extracted: dict[str, Any] = {
        "prefer_role": "fl2va",
        "lora": "none",
        "lora_strength": 1.0,
        "lora2": "",
        "lora2_strength": 0.8,
        "extra_loras": [],
        "latent_upscaler": "off",
        "upscaler": "off",
        "referenced_models": [],
        "sampler": "euler",
        "steps": 15,
        "cfg": 1.0,
        "shift": "",
        "knots": "",
        "spark_mode": "on",
        "spark_tau": None,
        "spark_warmup": None,
        "spark_min_rows": None,
        "step_cache": "off",
        "step_cache_thresh": 0.15,
        "aspect": "16:9",
        "mp": "0.5",
        "seconds": 15,
        "text_encoder": "",
        "seed": -1,
        "dual_pass_enabled": False,
        "dual_pass_split_step": 0,
        "dual_pass_sampler": "euler",
        "dual_pass_spark_mode": "off",
        "dual_pass_lora": "none",
        "dual_pass_lora_strength": 1.0,
        "dual_pass_extra_loras": [],
    }
    highlights: list[dict[str, str]] = []
    mapped_notes: list[str] = []
    ignored_notes: list[str] = []
    suggested_name = "导入的 ComfyUI 配方"
    extracted_prompt = ""

    scan_fn = app_attr("scan_models_directory", scan_models_directory)
    scan = scan_fn(Path(models_dir) if models_dir else None, gpu_cc=gpu_cc)
    installed_tes: dict[str, str] = {}
    for t in scan.get("available_text_encoders", []):
        fn = str(t.get("filename") or "")
        if fn:
            installed_tes[fn.lower()] = fn
            installed_tes.setdefault(Path(fn).name.lower(), fn)
    installed_loras: dict[str, str] = {}
    for l in scan.get("available_loras", []):
        fn = str(l.get("filename") or "")
        if fn:
            installed_loras[fn.lower()] = fn
            installed_loras.setdefault(Path(fn).name.lower(), fn)

    def _resolve_scalar(val: Any) -> Any:
        if isinstance(val, list) and len(val) >= 1 and str(val[0]) in nodes:
            src = nodes[str(val[0])]
            s_in = src.get("inputs") or {}
            if "value" in s_in:
                return _resolve_scalar(s_in["value"])
            if "values.a" in s_in:
                return _resolve_scalar(s_in["values.a"])
        return val

    # Map UI-format link IDs to source node IDs for SplitSigmas resolution
    ui_link_src: dict[Any, str] = {}
    if isinstance(doc.get("links"), list):
        for lk in doc["links"]:
            if isinstance(lk, list) and len(lk) >= 2:
                ui_link_src[lk[0]] = str(lk[1])

    # 1. ManualSigmas + SplitSigmas / Stitched dual ManualSigmas + DisableNoise
    sigma_by_nid: dict[str, tuple[str, list[float], str]] = {}
    sigma_candidates: list[tuple[float, str, str, list[float], str]] = []
    has_disable_noise = any(n.get("class_type") == "DisableNoise" for n in nodes.values())
    for nid, n in nodes.items():
        if n.get("class_type") == "ManualSigmas":
            raw_s = str((n.get("inputs") or {}).get("sigmas") or "").strip()
            title = str((n.get("_meta") or {}).get("title") or f"节点#{nid}")
            try:
                norm_s = validate_knots_csv(raw_s)
                vals = [float(x) for x in norm_s.split(",")]
                first_v = vals[0]
                sigma_by_nid[nid] = (norm_s, vals, title)
                sigma_candidates.append((first_v, norm_s, title, vals, nid))
            except Exception:
                pass

    dp_matched = False
    # Case A: SplitSigmas referencing a ManualSigmas node
    for nid, n in nodes.items():
        if n.get("class_type") != "SplitSigmas":
            continue
        inp = n.get("inputs") or {}
        try:
            sp_step = int(_resolve_scalar(inp.get("step")))
        except (TypeError, ValueError):
            continue
        src_nid = ""
        sig_ref = inp.get("sigmas")
        if isinstance(sig_ref, list) and sig_ref:
            src_nid = str(sig_ref[0])
        elif inp.get("sigmas_link") in ui_link_src:
            src_nid = ui_link_src[inp["sigmas_link"]]
        target = sigma_by_nid.get(src_nid)
        if not target:
            continue
        t_norm, t_vals, t_title = target
        t_steps = len(t_vals) - 1
        if 1 <= sp_step < t_steps and t_vals[0] >= 0.90:
            extracted["knots"] = t_norm
            extracted["steps"] = t_steps
            extracted["dual_pass_enabled"] = True
            extracted["dual_pass_split_step"] = sp_step
            if t_title and t_title != "ManualSigmas":
                suggested_name = t_title.replace("{", "(").replace("}", ")")
            highlights.append({
                "key": "同分辨率双采",
                "value": f"{sp_step}+{t_steps - sp_step} 步 · 分界 σ={t_vals[sp_step]:g} (SplitSigmas)",
            })
            dp_matched = True
            break

    # Case B: Stitched dual ManualSigmas + DisableNoise (head end ~= tail start)
    if not dp_matched and has_disable_noise and len(sigma_candidates) >= 2:
        p1_cands = [c for c in sigma_candidates if c[3][0] >= 0.90 and c[3][-1] > 0.0 and len(c[3]) >= 2]
        p2_cands = [c for c in sigma_candidates if c[3][-1] == 0.0 and 0.0 < c[3][0] < 1.0 and len(c[3]) >= 2]
        for _, _, p1_title, p1_vals, p1_nid in sorted(p1_cands, key=lambda x: x[0], reverse=True):
            p1_end = p1_vals[-1]
            p2_hit = next(
                (c for c in p2_cands if c[4] != p1_nid and abs(c[3][0] - p1_end) <= 0.015),
                None,
            )
            if p2_hit is None:
                continue
            _, _, p2_title, p2_vals, _ = p2_hit
            stitched_vals = p1_vals + p2_vals[1:]
            stitched_raw = ",".join(f"{v:g}" for v in stitched_vals)
            try:
                norm_stitched = validate_knots_csv(stitched_raw)
            except Exception:
                continue
            sp_step = len(p1_vals) - 1
            total_steps = len(stitched_vals) - 1
            extracted["knots"] = norm_stitched
            extracted["steps"] = total_steps
            extracted["dual_pass_enabled"] = True
            extracted["dual_pass_split_step"] = sp_step
            if p1_title and p1_title != "ManualSigmas":
                suggested_name = p1_title.replace("{", "(").replace("}", ")")
            highlights.append({
                "key": "同分辨率双采",
                "value": f"{sp_step}+{total_steps - sp_step} 步 · 分界 σ={p1_end:g} (已拼接「{p1_title}」+「{p2_title}」)",
            })
            dp_matched = True
            break

    if not dp_matched and sigma_candidates:
        sigma_candidates.sort(key=lambda x: x[0], reverse=True)
        top_first, top_knots, top_title, _, _ = sigma_candidates[0]
        extracted["knots"] = top_knots
        extracted["steps"] = len(top_knots.split(",")) - 1
        if top_title and top_title != "ManualSigmas":
            suggested_name = top_title.replace("{", "(").replace("}", ")")
        highlights.append({
            "key": "手动 Sigmas (--knots)",
            "value": f"{extracted['steps']} 步渐进曲线 ({top_knots[:42]}{'...' if len(top_knots) > 42 else ''})",
        })
        for fval, _, tname, _, _ in sigma_candidates[1:]:
            ignored_notes.append(f"已忽略二采/重绘曲线「{tname}」(起始 σ={fval:g}，Tela 单次直出无需二采)")

    # 2. BlockSparseAttention -> Spark params
    for nid, n in nodes.items():
        if n.get("class_type") == "BlockSparseAttention":
            inp = n.get("inputs") or {}
            tau = inp.get("selection.tau")
            warmup = inp.get("start_percent")
            min_tok = inp.get("min_tokens")
            extracted["spark_mode"] = "on"
            if tau is not None:
                extracted["spark_tau"] = float(tau)
            if warmup is not None:
                extracted["spark_warmup"] = float(warmup)
            if min_tok is not None:
                extracted["spark_min_rows"] = int(min_tok)
            highlights.append({
                "key": "Spark 稀疏注意力",
                "value": f"开启 · tau={extracted['spark_tau']} · warmup={extracted['spark_warmup']} · min_rows={extracted['spark_min_rows']}",
            })
            break

    # 3. Sampler & Guider (BasicGuider vs CFGGuider)
    found_samplers: list[str] = []
    for nid, n in nodes.items():
        ct = n.get("class_type")
        inp = n.get("inputs") or {}
        if ct == "KSamplerSelect":
            raw_samp = str(inp.get("sampler_name") or "").lower()
            if raw_samp in VALID_SAMPLERS:
                found_samplers.append(raw_samp)
            elif raw_samp:
                found_samplers.append("euler")
                mapped_notes.append(f"采样器 `{raw_samp}` 已自动映射为 Tela 原生 `euler`（配合同款 Sigmas 曲线还原节奏）")
        elif ct == "BasicGuider":
            extracted["cfg"] = 1.0
            highlights.append({"key": "CFG 引导", "value": "1.0 (无负面引导，单次前向)"})
        elif ct == "CFGGuider":
            cval = _resolve_scalar(inp.get("cfg"))
            if isinstance(cval, (int, float)):
                extracted["cfg"] = round(float(cval), 2)
                highlights.append({"key": "CFG 引导", "value": f"{extracted['cfg']}"})
        elif ct in ("ModelSamplingAuraFlow", "ModelSamplingSD3"):
            sval = _resolve_scalar(inp.get("shift"))
            if isinstance(sval, (int, float)) and float(sval) > 0:
                # ComfyUI exposes a single float; tela `--shift` wants `video/audio`,
                # so carry it over as "<video>/<audio=3>".
                extracted["shift"] = f"{float(sval):g}/3"
                highlights.append({"key": "Shift 偏移", "value": extracted["shift"]})
    if found_samplers:
        extracted["sampler"] = found_samplers[0]
        if extracted.get("dual_pass_enabled") and len(found_samplers) >= 2:
            extracted["dual_pass_sampler"] = found_samplers[1]
            highlights.append({"key": "采样器 (双采)", "value": f"{found_samplers[0]} → {found_samplers[1]}"})
        else:
            highlights.append({"key": "采样器", "value": found_samplers[0]})

    # 4. UNETLoader & Multi-LoRA & CLIPLoader & Upscaler hints
    found_loras: list[tuple[str, str | None, float]] = []
    referenced_models: list[str] = []
    for nid, n in nodes.items():
        ct = n.get("class_type")
        inp = n.get("inputs") or {}
        if ct == "UNETLoader":
            uname = str(inp.get("unet_name") or "")
            ulow = uname.lower()
            if "ref2va" in ulow or "singularity" in ulow:
                extracted["prefer_role"] = "ref2va"
            elif "image" in ulow:
                extracted["prefer_role"] = "image"
            else:
                extracted["prefer_role"] = "fl2va"
            if "fp8" in ulow:
                mapped_notes.append(
                    f"工作流主模型 `{Path(uname).name}` 为 FP8 格式，已自动映射为本机同系列 {extracted['prefer_role'].upper()} 模型 (NVFP4/INT4/INT8)"
                )
            highlights.append({"key": "底座路线", "value": extracted["prefer_role"].upper()})
        elif ct in ("LoraLoader", "LoraLoaderModelOnly"):
            raw_l = str(inp.get("lora_name") or "").replace("\\", "/").strip()
            lname = Path(raw_l).name
            lstr = inp.get("strength_model", 1.0)
            try:
                lstr_val = round(float(lstr), 2)
            except Exception:
                lstr_val = 1.0
            if lname and lstr_val > 0.0:
                matched_l = installed_loras.get(raw_l.lower()) or installed_loras.get(lname.lower())
                found_loras.append((lname, matched_l, lstr_val))
                if lname not in referenced_models:
                    referenced_models.append(lname)
                highlights.append({"key": "加速 LoRA", "value": f"{lname} ({lstr_val})"})
            elif lname and lstr_val <= 0.0:
                ignored_notes.append(f"已忽略强度为 0 的旁路 LoRA `{lname}`")
        elif ct == "MiniMaxH3LoRACompatibilityLoaderT8Advanced":
            t8_pairs: list[tuple[str, float]] = []
            # Support both API dict inputs (`lora_name_1`/`strength_model_1` etc.) and UI widgets_values
            for idx_k in range(1, 12):
                ln = str(inp.get(f"lora_name_{idx_k}") or inp.get(f"lora_{idx_k}") or "").strip()
                st_raw = inp.get(f"strength_model_{idx_k}", inp.get(f"strength_{idx_k}", 0.0))
                if ln and ln.lower() not in ("none", "off"):
                    try:
                        t8_pairs.append((ln, float(st_raw)))
                    except (TypeError, ValueError):
                        pass
            if not t8_pairs and isinstance(inp.get("_t8_widgets"), list):
                wv = inp["_t8_widgets"]
                for j in range(len(wv) - 1):
                    cand = wv[j]
                    nxt = wv[j + 1]
                    if isinstance(cand, str) and cand.lower().endswith(".safetensors") and isinstance(nxt, (int, float)):
                        t8_pairs.append((cand, float(nxt)))
            for raw_l, st_f in t8_pairs:
                raw_l = raw_l.replace("\\", "/").strip()
                lname = Path(raw_l).name
                lstr_val = round(float(st_f), 2)
                if lname and lstr_val > 0.0:
                    matched_l = installed_loras.get(raw_l.lower()) or installed_loras.get(lname.lower())
                    found_loras.append((lname, matched_l, lstr_val))
                    if lname not in referenced_models:
                        referenced_models.append(lname)
                    highlights.append({"key": "加速 LoRA", "value": f"{lname} ({lstr_val})"})
        elif ct == "CLIPLoader":
            raw_c = str(inp.get("clip_name") or "").replace("\\", "/").strip()
            cname = Path(raw_c).name
            if cname:
                matched_te = installed_tes.get(raw_c.lower()) or installed_tes.get(cname.lower())
                if matched_te:
                    extracted["text_encoder"] = matched_te
                    highlights.append({"key": "文本编码器", "value": f"{cname} (本机已就绪)"})
                else:
                    extracted["text_encoder"] = ""
                    mapped_notes.append(f"工作流使用了 `{cname}`，本机暂未安装该变体，将使用默认 Qwen3-VL 编码器")
        # Detect Tela-native upscalers in workflow nodes
        blob = " ".join([str(ct or "")] + [str(v) for v in inp.values() if isinstance(v, str)]).lower()
        if "3d_conv" in blob and extracted["latent_upscaler"] == "off":
            extracted["latent_upscaler"] = "3d_conv_v1"
            referenced_models.append("latent_upscaler_3d_conv")
            highlights.append({"key": "潜空间二采", "value": "3D-Conv v1"})
        elif ("lms_v0.1" in blob or "upscaler_lms" in blob) and extracted["latent_upscaler"] == "off":
            extracted["latent_upscaler"] = "lms_v01"
            referenced_models.append("latent_upscaler_lms_v01")
            highlights.append({"key": "潜空间二采", "value": "LMS v0.1"})
        if "relayvsr" in blob and extracted["upscaler"] == "off":
            extracted["upscaler"] = "relayvsr-x4" if "x4" in blob else "relayvsr"
            referenced_models.append("relayvsr_x4_dit" if extracted["upscaler"] == "relayvsr-x4" else "relayvsr_x2_dit")
            highlights.append({"key": "高清超分", "value": extracted["upscaler"]})
        elif "seedvr2" in blob and extracted["upscaler"] == "off":
            extracted["upscaler"] = "seedvr2-7b" if "7b" in blob else "seedvr2-3b"
            referenced_models.append("seedvr2_7b_sharp_dit" if extracted["upscaler"] == "seedvr2-7b" else "seedvr2_3b_dit")
            highlights.append({"key": "高清超分", "value": extracted["upscaler"]})

    if found_loras:
        first_name, first_match, first_str = found_loras[0]
        if first_match:
            extracted["lora"] = first_match
        else:
            extracted["lora"] = "none" if (extracted.get("knots") and extracted.get("steps", 0) >= 10) else "auto"
            mapped_notes.append(f"工作流引用 LoRA `{first_name}` 本机未安装，已设为 {extracted['lora']}")
        extracted["lora_strength"] = first_str
        if len(found_loras) >= 2:
            sec_name, sec_match, sec_str = found_loras[1]
            extracted["lora2"] = sec_match or sec_name
            extracted["lora2_strength"] = sec_str
        if len(found_loras) >= 3:
            extracted["extra_loras"] = [
                {"file": m or nm, "strength": st, "mode": "auto"}
                for nm, m, st in found_loras[2:]
            ]
    extracted["referenced_models"] = referenced_models

    # 5. Resolution, Duration, Seed & optional Prompt
    for nid, n in nodes.items():
        ct = n.get("class_type")
        inp = n.get("inputs") or {}
        title = str((n.get("_meta") or {}).get("title") or "")
        if ct == "ResolutionSelector":
            asp = _snap_aspect(str(inp.get("aspect_ratio") or "16:9"))
            try:
                mp_val = float(inp.get("megapixels") or 0.5)
            except Exception:
                mp_val = 0.5
            snapped_mp = _snap_mp(mp_val)
            extracted["aspect"] = asp
            extracted["mp"] = snapped_mp
            highlights.append({
                "key": "推荐画幅与像素",
                "value": f"{asp} · {snapped_mp} MP ({resolve_video_size(asp, snapped_mp)})",
            })
        elif ct == "MiniMaxH3ReferenceToVideo":
            len_val = _resolve_scalar(inp.get("length"))
            if isinstance(len_val, (int, float)):
                # If linked from PrimitiveFloat seconds, len_val is seconds (<= 180); if frames, divide by 24
                sec_est = int(round(len_val)) if len_val <= 180 else int(round(len_val / 24.0))
                if sec_est >= 2:
                    extracted["seconds"] = sec_est
                    highlights.append({"key": "推荐时长", "value": f"{sec_est} 秒 ({seconds_to_h3_frames(sec_est)} 帧)"})
        elif ct == "PrimitiveFloat" and ("时长" in title or "sec" in title.lower() or "duration" in title.lower()):
            v = inp.get("value")
            if isinstance(v, (int, float)) and 1 <= v <= 300:
                extracted["seconds"] = int(round(v))
        elif ct == "RandomNoise":
            sv = inp.get("noise_seed")
            if isinstance(sv, int):
                extracted["seed"] = sv
        elif ct == "PrimitiveStringMultiline" and not extracted_prompt:
            val = str(inp.get("value") or "").strip()
            if len(val) > 10:
                extracted_prompt = val

        # Record cleanly skipped non-Tela ComfyUI nodes
        if ct in ("ModelPreviewOverrideKJ", "ModelAttentionBackend", "VHS_VideoCombine", "LatentUpscale", "LatentUpscaleBy"):
            ignored_notes.append(f"已忽略 ComfyUI 专属节点 `{ct}` ({title})")
        elif "忽略" in ct or "Reroute" in ct:
            pass

    if not any(h["key"].startswith("加速 LoRA") for h in highlights):
        highlights.append({"key": "加速 LoRA", "value": "无 LoRA (原生满血去噪)"})

    return {
        "ok": True,
        "suggested_name": suggested_name,
        "params": extracted,
        "extracted_prompt": extracted_prompt,
        "highlights": highlights,
        "mapped": mapped_notes,
        "ignored": ignored_notes[:8],
    }


# ==============================================================================
# OpenAI-Compatible LLM Gateway, Frame Sampling & H3 Prompt Assistants
# ==============================================================================
def _llm_is_local(base_url: str) -> bool:
    try:
        host = (urlparse(base_url.strip()).hostname or "").lower()
    except Exception:
        return False
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or host.endswith(".local")


def _llm_configured(cfg: dict[str, Any]) -> bool:
    if normalize_llm_provider(cfg.get("llm_provider")) == "local_agent":
        return app_attr("local_agent_configured", local_agent_configured)(cfg)
    base = (cfg.get("llm_api_base") or "").strip()
    key = (cfg.get("llm_api_key") or "").strip()
    return bool(base) and (bool(key) or _llm_is_local(base))


def _invoke_llm_chat(
    cfg: dict[str, Any],
    *,
    messages: list[dict[str, Any]],
    model_name: str,
    temperature: float,
    max_tokens: int | None,
    timeout: int,
    use_vision_error: bool = False,
    timeout_detail: str = "AI 请求超时，请重试。",
    conn_error_prefix: str = "调用大模型接口失败：",
) -> tuple[str, str]:
    """Routes chat completion to either a connected local AI agent or the OpenAI-compatible API."""
    if normalize_llm_provider(cfg.get("llm_provider")) == "local_agent":
        local_fn = app_attr("run_local_agent_chat", run_local_agent_chat)
        return local_fn(
            cfg,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens if max_tokens is not None else 2000,
            timeout=timeout,
        )
    url = _llm_chat_url(cfg["llm_api_base"])
    headers = _llm_headers(cfg.get("llm_api_key", ""))
    payload: dict[str, Any] = {
        "model": model_name,
        "messages": messages,
        "temperature": temperature,
    }
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    post_fn = app_attr("_post_chat_completion", _post_chat_completion)
    req_mod = app_attr("requests", requests)
    timeout_exc = getattr(getattr(req_mod, "exceptions", None), "Timeout", requests.exceptions.Timeout)
    try:
        try:
            resp = post_fn(url, headers=headers, payload=payload, timeout=timeout)
        except timeout_exc as exc:
            raise HTTPException(status_code=504, detail=timeout_detail) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"{conn_error_prefix}{exc}") from exc
        if not resp.ok:
            if use_vision_error:
                raise _vision_error(resp, model_name)
            raise HTTPException(
                status_code=502,
                detail=f"大模型接口返回错误 ({resp.status_code}): {resp.text[:160]}",
            )
        return _extract_llm_content(resp.json()), model_name
    finally:
        if cfg.get("llm_auto_unload") and _llm_is_local(cfg.get("llm_api_base", "")):
            try:
                app_attr("unload_local_llm_models", unload_local_llm_models)(cfg, model_hint=model_name)
            except Exception:
                pass


def _llm_chat_url(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if not url.endswith("/chat/completions"):
        url = url + "/chat/completions"
    return url


def _llm_models_url(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if url.endswith("/chat/completions"):
        url = url[: -len("/chat/completions")]
    if not url.endswith("/models"):
        url = url + "/models"
    return url


def _post_chat_completion(url: str, *, headers: dict[str, str], payload: dict[str, Any], timeout: int | float) -> requests.Response:
    """Adapt once per rejected option (max_completion_tokens / temperature); other errors return unchanged."""
    body = dict(payload)
    if (
        urlparse(url).hostname == "api.openai.com"
        and "max_tokens" in body
        and re.match(r"^(?:gpt-[5-9]|o[1-9])(?:[.-]|$)", str(body.get("model", "")))
    ):
        body["max_completion_tokens"] = body.pop("max_tokens")
    req_mod = app_attr("requests", requests)
    while True:
        response = req_mod.post(url, headers=headers, json=body, timeout=timeout)
        if response.status_code != 400:
            return response
        try:
            data = response.json()
        except ValueError:
            return response
        error = data.get("error") if isinstance(data, dict) else None
        if not isinstance(error, dict):
            return response
        param = error.get("param")
        message_text = str(error.get("message", "")).lower()
        if param == "max_tokens" and param in body and "max_completion_tokens" in message_text:
            body["max_completion_tokens"] = body.pop(param)
        elif param == "temperature" and param in body and (
            error.get("code") in ("unsupported_parameter", "unsupported_value")
            or "not supported" in message_text
            or "does not support" in message_text
        ):
            body.pop(param)
        else:
            return response


def _llm_headers(api_key: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    k = api_key.strip()
    if k:
        headers["Authorization"] = f"Bearer {k}"
    return headers


def _extract_llm_content(data: dict[str, Any]) -> str:
    choices = data.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("type") == "text"]
        return "\n".join(parts).strip()
    return ""


def _parse_llm_json(raw: str) -> dict[str, Any]:
    txt = re.sub(r"<think>.*?</think>", "", raw or "", flags=re.S | re.I).strip()
    m_fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.S | re.I)
    if m_fence:
        txt = m_fence.group(1).strip()
    else:
        s_idx = txt.find("{")
        e_idx = txt.rfind("}")
        if s_idx != -1 and e_idx > s_idx:
            txt = txt[s_idx : e_idx + 1]
    obj = json.loads(txt)
    if not isinstance(obj, dict):
        raise ValueError("JSON root is not an object")
    return obj


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


_REF_MOD_SUFFIX_RE = re.compile(r":(?:prompt|match|max|\d+(?:\.\d+)?mp|w[\d,-]+)$", re.I)


def _strip_ref_modifiers(raw_path: str) -> str:
    """Strips trailing Tela reference modifiers (:prompt, :match, :max, :<N>mp, :w<...>) from a path."""
    rem = str(raw_path or "").strip()
    while rem:
        m = _REF_MOD_SUFFIX_RE.search(rem)
        if not m or m.start() == 0:
            break
        rem = rem[:m.start()].strip()
    return rem


def _ensure_upload_path(raw_path: str) -> Path:
    """Allows uploaded media as well as outputs/images|videos|swaps|upscales for seamless cross-panel handoff."""
    out_dir = Path(app_attr("OUTPUT_DIR", OUTPUT_DIR))
    p = Path(_strip_ref_modifiers(raw_path)).resolve()
    allowed_roots = [
        (out_dir / "uploads").resolve(),
        (out_dir / "images").resolve(),
        (out_dir / "videos").resolve(),
        (out_dir / "swaps").resolve(),
        (out_dir / "upscales").resolve(),
    ]
    if not any(_is_within(p, r) for r in allowed_roots):
        raise HTTPException(status_code=400, detail="仅支持当前工作台已上传或已生成的素材文件")
    if not p.is_file():
        raise HTTPException(status_code=404, detail="找不到指定的素材文件，请重新上传")
    return p


def _image_to_data_uri(img_path: Path, max_side: int = 1024) -> str:
    find_fn = app_attr("find_tool", find_tool)
    out_dir = Path(app_attr("OUTPUT_DIR", OUTPUT_DIR))
    sub_mod = app_attr("subprocess", subprocess)
    os_mod = app_attr("os", os)
    ffmpeg = find_fn("ffmpeg")
    ext = img_path.suffix.lower()
    need_resize = bool(ffmpeg) and (img_path.stat().st_size > 900_000 or ext not in (".jpg", ".jpeg", ".png", ".webp"))
    if need_resize:
        cache_dir = out_dir / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_jpg = cache_dir / f"_vlm_{os_mod.getpid()}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}.jpg"
        try:
            proc = sub_mod.run(
                [
                    ffmpeg, "-y", "-v", "error", "-i", str(img_path),
                    "-vf", f"scale='if(gt(iw,ih),min({max_side},iw),-2)':'if(gt(iw,ih),-2,min({max_side},ih))'",
                    "-q:v", "4", "-frames:v", "1", str(tmp_jpg),
                ],
                capture_output=True,
                timeout=15,
                creationflags=sub_mod.CREATE_NO_WINDOW if os_mod.name == "nt" else 0,
            )
            if proc.returncode == 0 and tmp_jpg.is_file() and tmp_jpg.stat().st_size > 0:
                return "data:image/jpeg;base64," + base64.b64encode(tmp_jpg.read_bytes()).decode("ascii")
        except Exception:
            pass
        finally:
            tmp_jpg.unlink(missing_ok=True)
    mime = mimetypes.guess_type(str(img_path))[0] or "image/jpeg"
    if not mime.startswith("image/"):
        mime = "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(img_path.read_bytes()).decode("ascii")


_FRAME_LABEL_FONTS = (
    "C:/Windows/Fonts/consola.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
)


def _frame_label_font() -> str:
    for p in _FRAME_LABEL_FONTS:
        if Path(p).is_file():
            return p.replace("\\", "/").replace(":", "\\:")
    return ""


def _shot_frame_stamps(duration: float) -> list[float]:
    """Samples adaptive time-ordered frame stamps across a guide clip (1 / 6 / 9 / 12 frames)."""
    dur = float(duration or 0.0)
    if dur <= 1.5:
        return [0.0]
    n = 6 if dur <= 5.0 else (9 if dur <= 15.0 else 12)
    return [max(0.0, dur * (0.02 + 0.96 * i / max(1, n - 1))) for i in range(n)]


def _video_frames_to_data_uri(video_path: Path) -> str:
    """Renders a time-ordered contact-sheet grid from source video with optional timestamp labels."""
    find_fn = app_attr("find_tool", find_tool)
    probe_fn = app_attr("probe_media_file", probe_media_file)
    out_dir = Path(app_attr("OUTPUT_DIR", OUTPUT_DIR))
    sub_mod = app_attr("subprocess", subprocess)
    os_mod = app_attr("os", os)

    ffmpeg = find_fn("ffmpeg")
    if not ffmpeg:
        raise HTTPException(status_code=400, detail="抽取视频画面需要 FFmpeg，请先在顶部『模型管家』一键配置。")
    meta = probe_fn(video_path)
    width, height = int(meta.get("width") or 0), int(meta.get("height") or 0)
    portrait = height > width
    full_dur = float(meta.get("duration") or 0.0)
    stamps = _shot_frame_stamps(full_dur)
    n = len(stamps)
    cols = 3 if n <= 9 else 4
    rows = (n + cols - 1) // cols
    if portrait:
        cell_w, cell_h = (288, 512) if cols == 3 else (216, 384)
    else:
        cell_w, cell_h = (448, 252) if cols == 3 else (352, 198)
    bar, head = 24, 42
    fs = 14 if cell_w >= 288 else 11
    inputs: list[str] = []
    for ts in stamps:
        inputs += ["-ss", f"{ts:.2f}", "-i", str(video_path)]
    fit = (
        f"scale={cell_w}:{cell_h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
        f"pad={cell_w}:{cell_h}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    )
    font = _frame_label_font()

    def _build_graph(with_labels: bool) -> str:
        parts: list[str] = []
        for idx, ts in enumerate(stamps):
            cell = f"[{idx}:v]{fit}"
            if with_labels and font:
                cell += (
                    f",pad={cell_w}:{cell_h + bar}:0:{bar}:color=0x141414"
                    f",drawtext=fontfile='{font}':text='{idx + 1}/{n} t={ts:.1f}s':x=6:y=5:fontsize={fs}:fontcolor=white"
                )
            parts.append(cell + f"[f{idx}];")
        graph = "".join(parts) + "".join(f"[f{idx}]" for idx in range(n))
        cell_h_eff = cell_h + (bar if (with_labels and font) else 0)
        if n > 1:
            layout = "|".join(f"{(i % cols) * cell_w}_{(i // cols) * cell_h_eff}" for i in range(n))
            graph += f"xstack=inputs={n}:layout={layout}:fill=0x141414"
        else:
            graph = graph.rstrip(";")
        if with_labels and font:
            total_w = cols * cell_w
            total_h = rows * cell_h_eff + head
            graph += (
                f",pad={total_w}:{total_h}:0:{head}:color=0x0b0b0b,"
                f"drawtext=fontfile='{font}':text='SAME VIDEO - SAME PERSON - TIME ORDER L->R TOP->DOWN':"
                f"x=8:y=12:fontsize=12:fontcolor=0x9fe8ff"
            )
        return graph

    pid = os_mod.getpid()
    ts_ms = int(time.time() * 1000)
    cache_dir = out_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp_jpg = cache_dir / f"_vlm_{pid}_{ts_ms}.jpg"
    no_win = app_attr("no_window_flags", no_window_flags)(sub_mod, os_mod)
    last_err = ""
    try:
        for attempt in (("labels", "plain") if font else ("plain",)):
            graph = _build_graph(attempt == "labels")
            fc_file = cache_dir / f"_vlm_fc_{pid}_{ts_ms}_{attempt}.txt"
            use_script = False
            try:
                fc_file.write_text(graph, encoding="utf-8")
                use_script = True
            except OSError:
                use_script = False
            try:
                arg_variants = (
                    (["-filter_complex_script", str(fc_file)], ["-/filter_complex", str(fc_file)])
                    if use_script
                    else (["-filter_complex", graph],)
                )
                for v_idx, filter_args in enumerate(arg_variants):
                    proc = sub_mod.run(
                        [ffmpeg, "-y", "-v", "error", *inputs, *filter_args, "-q:v", "2", "-frames:v", "1", str(tmp_jpg)],
                        capture_output=True,
                        timeout=45,
                        creationflags=no_win,
                    )
                    if proc.returncode == 0 and tmp_jpg.is_file() and tmp_jpg.stat().st_size > 0:
                        return "data:image/jpeg;base64," + base64.b64encode(tmp_jpg.read_bytes()).decode("ascii")
                    raw_err = getattr(proc, "stderr", b"") or b""
                    err_txt = (
                        raw_err.decode("utf-8", errors="replace")
                        if isinstance(raw_err, (bytes, bytearray))
                        else str(raw_err)
                    )
                    err_tail = " ".join(err_txt.strip().splitlines()[-3:]).strip()
                    last_err = f"rc={getattr(proc, 'returncode', -1)}" + (f": {err_tail[:240]}" if err_tail else "")
                    if v_idx == 0 and "filter_complex_script" in err_txt and "unrecognized option" in err_txt.lower():
                        continue
                    logger.warning("ffmpeg contact sheet attempt=%s failed (%s)", attempt, last_err)
                    break
            finally:
                fc_file.unlink(missing_ok=True)
        detail_msg = "从原视频抽取画面失败，请确认视频文件完整" + (f"（{last_err}）" if last_err else "") + "。"
        raise HTTPException(status_code=500, detail=detail_msg)
    finally:
        tmp_jpg.unlink(missing_ok=True)


_PERF_LEAK_RE = re.compile(
    r"\b(?:mannequin|dummy|white model|gray model|grey model|original performer|source actor|"
    r"白模|灰模|假人|木偶|原演员)\b",
    re.I,
)


def _scrub_performer(text: str) -> str:
    """Removes leaked source-performer/mannequin sentences from candidate descriptions."""
    if not text or not text.strip():
        return ""
    parts = re.split(r"(?<=[.!?。！？])\s+", text.strip())
    kept = [s.strip() for s in parts if s.strip() and not _PERF_LEAK_RE.search(s)]
    return " ".join(kept).strip()


def _inline_phrase(text: str) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip()).rstrip(".,;:")
    return (s[0].lower() + s[1:]) if len(s) > 1 and s[0].isupper() and not s[:2].isupper() else s


def _split_watch_meta(raw: str) -> tuple[dict[str, Any], str]:
    text = (raw or "").strip()
    meta: dict[str, Any] = {}
    lines = text.splitlines()
    if lines:
        first = lines[0].strip()
        m = re.match(r"^(?:META\s*[:：]?\s*)(\{.*\})\s*$", first, re.I)
        if m:
            try:
                parsed = json.loads(m.group(1))
                if isinstance(parsed, dict):
                    meta = parsed
            except Exception:
                pass
            text = "\n".join(lines[1:]).strip()
    return meta, text


def _looks_turnaround(img_path: Path) -> bool:
    try:
        from PIL import Image
        with Image.open(img_path) as im:
            w, h = im.size
        return w > 0 and h > 0 and (w / h) >= 2.2
    except Exception:
        return False


def _six_analysis_json(raw: str) -> dict[str, Any] | None:
    cleaned = _clean_model_output(raw)
    _, rest = _split_watch_meta(cleaned)
    cand = rest or cleaned
    try:
        obj = json.loads(cand)
        if isinstance(obj, dict) and ("shots" in obj or "cast" in obj or "scene" in obj):
            return obj
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", cand)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _parse_six_analysis_text(raw: str) -> dict[str, Any]:
    an: dict[str, Any] = {"cast": [], "shots": []}
    for line in _clean_model_output(raw).splitlines():
        s = line.strip()
        if not s:
            continue
        if re.match(r"^style\s*:", s, re.I):
            an["style"] = re.split(r":", s, 1)[1].strip()
        elif re.match(r"^scene\s*:", s, re.I):
            an["scene"] = re.split(r":", s, 1)[1].strip()
        elif re.match(r"^soundscape\s*:", s, re.I):
            an["soundscape"] = re.split(r":", s, 1)[1].strip()
        elif re.match(r"^music\s*:", s, re.I):
            an["music"] = re.split(r":", s, 1)[1].strip()
        elif m := re.match(r"^cast\s*(\d+)\s*:\s*(.+)$", s, re.I):
            an["cast"].append({"pic": int(m.group(1)), "desc": m.group(2).strip()})
        elif m := re.match(r"^shot\s*\d+\s*:\s*(.+)$", s, re.I):
            an["shots"].append({"action": m.group(1).strip()})
    return an


def _compose_six_section(
    an: dict[str, Any],
    pic_count: int,
    *,
    keep_bg: bool = True,
    keep_audio: bool = True,
    char_type: str = "realistic",
    is_turnaround: bool = False,
    extra_ref_roles: list[str] | tuple[str, ...] | None = None,
    swap_scene_note: str = "",
) -> str:
    """Programmatically assembles an official 6-section Ref2VA swap prompt from structured analysis."""
    bg_pics = [p for p in _extract_bg_pic_indices(extra_ref_roles) if 2 <= p <= pic_count] if (extra_ref_roles is not None and pic_count > 1) else []
    bg_pic_set = set(bg_pics)
    desc_by_pic: dict[int, str] = {}
    for item in (an.get("cast") or []):
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("pic"))
        except Exception:
            continue
        if idx in bg_pic_set:
            continue
        d = _scrub_performer(str(item.get("desc") or "").strip())
        if d:
            desc_by_pic[idx] = d if d.endswith(".") else f"{d}."
    has_aux_roles = extra_ref_roles is not None and pic_count > 1
    aux_pics = [p for p in range(2, pic_count + 1) if p not in bg_pic_set] if has_aux_roles else []
    extra_desc_by_pic: dict[int, str] = {}
    for item in (an.get("extra_refs") or []):
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get("pic"))
        except Exception:
            continue
        if idx < 2 or idx > pic_count or idx in bg_pic_set:
            continue
        d = _scrub_performer(str(item.get("desc") or "").strip())
        if d:
            extra_desc_by_pic[idx] = d if d.endswith(".") else f"{d}."
    n_cast = 1 if has_aux_roles else max([pic_count] + list(desc_by_pic.keys()))
    subs = [f"<Subject {i}>" for i in range(1, n_cast + 1)]

    style = _inline_phrase(_scrub_performer(str(an.get("style") or ""))) or "the same visual style as <Video 1>"
    scene = _inline_phrase(str(an.get("scene") or ""))
    scene_bg = _inline_phrase(_scrub_performer(str(an.get("scene_bg") or "")))
    soundscape = _scrub_performer(_inline_phrase(str(an.get("soundscape") or "")))
    music_raw = re.sub(r"\s+", " ", str(an.get("music") or "").strip())
    music = "N/A" if (not music_raw or re.match(r"^n\s*/?\s*a\b", music_raw, re.I)) else _inline_phrase(music_raw)

    prop_note = (
        " Preserve original compact 3D cartoon head-to-body proportions."
        if char_type == "cartoon_3d"
        else (" Keep authentic anime styling and proportions." if char_type == "anime" else "")
    )
    turn_note = " Render only ONE unified character from the multi-view sheet." if is_turnaround else ""
    if bg_pics:
        env_phrase = "framing, lens, camera movement and motion timing"
    else:
        env_phrase = "scene, background, lighting, props, framing, lens and camera movement" if keep_bg else "framing, lens, camera movement and motion timing"

    out: list[str] = ["subject_definitions:"]
    for i in range(1, n_cast + 1):
        desc = desc_by_pic.get(i) or f"the character shown in <Picture {i}>."
        out.append(
            f"<Subject {i}> is the character from <Picture {i}>. {desc} "
            f"Appearance is decided by <Picture {i}> alone: face, hair, skin, body proportions, garments and accessories "
            f"are rebuilt exclusively from <Picture {i}> across every frame.{prop_note}{turn_note}"
        )
    if has_aux_roles:
        roles_list = list(extra_ref_roles or [])
        for idx in range(pic_count - 1):
            pic_idx = idx + 2
            if pic_idx in bg_pic_set:
                bg_desc_clause = scene_bg or "the environment, architecture, props, lighting and color palette shown in the background reference"
                out.append(
                    f"<Picture {pic_idx}> is an environment and background reference, not a character: {bg_desc_clause}."
                )
            else:
                role_txt = describe_extra_ref_role(roles_list[idx] if idx < len(roles_list) else "")
                extra_desc = extra_desc_by_pic.get(pic_idx) or desc_by_pic.get(pic_idx)
                out.append(
                    f"<Picture {pic_idx}> provides {role_txt}."
                    + (f" {extra_desc}" if extra_desc else "")
                )
    out.append(
        "<Video 1> is the source reference video supplying motion and camera trajectory, in which performers are replaced by "
        + ", ".join(subs)
        + " matching each corresponding reference image."
    )
    if keep_audio:
        out.append("<Audio 1> is the original audio track of <Video 1> reused continuously.")

    bg_replace_clauses = " ".join(f"Replace the background in <Video 1> with <Picture {k}>." for k in bg_pics)
    bg_setting_summary = f" The target setting, lighting and atmosphere come from {scene_bg}." if (bg_pics and scene_bg) else ""
    aux_summary = (
        f" Incorporate {', '.join(f'<Picture {k}>' for k in aux_pics)} according to their assigned reference roles."
        if aux_pics
        else ""
    )
    out += [
        "",
        "summary:",
        f"[video editing + reference generation{' + audio reuse' if keep_audio else ''}] "
        f"The target video is an edited version of <Video 1>. Replace the source performer(s) with {', '.join(subs)} "
        f"from frame 1 through the final frame; "
        + (f"{bg_replace_clauses}{bg_setting_summary} " if bg_pics else "")
        + f"the {env_phrase} follow <Video 1>.{aux_summary}",
        "",
        "retention_analysis:",
    ]
    for i in range(1, n_cast + 1):
        out.append(
            f"<Subject {i}> (every shot): fully_preserved - the face, hair, skin, body proportions, outfit and accessories from <Picture {i}>."
        )
    for k in bg_pics:
        out.append(
            f"<Picture {k}> (environment, architecture, lighting and color palette): fully_preserved - the set, architecture, props, lighting and palette match <Picture {k}>."
        )
    if has_aux_roles:
        roles_list = list(extra_ref_roles or [])
        for k in aux_pics:
            role_txt = describe_extra_ref_role(roles_list[k - 2] if (k - 2) < len(roles_list) else "")
            extra_desc = extra_desc_by_pic.get(k) or desc_by_pic.get(k)
            out.append(
                f"<Picture {k}> ({role_txt}): reference_preserved - "
                + (extra_desc if extra_desc else f"match the {role_txt} shown in <Picture {k}>.")
            )
    out.append(
        f"<Video 1> ({env_phrase}): {'fully_preserved' if (keep_bg and not bg_pics) else 'weak_reference'} - layout, timing and motion trajectory follow <Video 1>."
    )
    if keep_audio:
        out.append("<Audio 1>: fully_copy - the original synchronized audio of <Video 1> is preserved intact.")

    out += ["", "detailed_description:"]
    if bg_pics:
        bg_tags = ", ".join(f"<Picture {k}>" for k in bg_pics)
        stage_txt = (
            f"Replace the background in <Video 1> with {bg_tags}, where the setting features {scene_bg}"
            if scene_bg
            else f"Replace the background in <Video 1> with {bg_tags}"
        )
    else:
        stage_txt = (
            f"the setting follows {scene}"
            if (keep_bg and scene)
            else ("the setting matches <Video 1>" if keep_bg else "the motion staging follows <Video 1>")
        )
    scene_note_clean = " ".join((swap_scene_note or "").split()).strip()
    aux_detail_parts = []
    for k in aux_pics:
        d_txt = (extra_desc_by_pic.get(k) or desc_by_pic.get(k) or "").rstrip(".")
        aux_detail_parts.append(f"<Picture {k}> ({d_txt})" if d_txt else f"<Picture {k}>")
    aux_detail_clause = (
        f" Supporting details follow {', '.join(aux_detail_parts)}."
        if aux_detail_parts
        else ""
    )
    out.append(
        f"The target video features {style}. {', '.join(subs)} appear from the opening frame onwards, "
        f"consistent in wide shots and close-ups alike; {stage_txt}.{aux_detail_clause}"
    )
    shots = [s for s in (an.get("shots") or []) if isinstance(s, dict)][:4]
    if not shots:
        shots = [{"framing": "The same framing as <Video 1>", "camera": "matching camera movement", "action": "performing the action sequence from <Video 1>", "sound": ""}]
    for idx, sh in enumerate(shots, 1):
        segs = [
            str(sh.get("framing") or "").strip(),
            str(sh.get("camera") or "").strip(),
            _scrub_performer(str(sh.get("action") or "").strip()),
        ]
        body = ". ".join(x.rstrip(".") for x in segs if x) or "The performance follows <Video 1>"
        snd = str(sh.get("sound") or "").strip()
        extra_note = f" Scene direction: {scene_note_clean.rstrip('.')}." if (idx == 1 and scene_note_clean) else ""
        out.append(f"[Shot {idx}] {body}.{extra_note}" + (f" {snd}" if snd else ""))
    if keep_audio:
        out.append("The synchronized original audio of <Audio 1> continues uninterrupted.")

    out += [
        "",
        "overall_soundscape:",
        soundscape or ("The original audio of <Audio 1> and natural room ambience match <Video 1>." if keep_audio else "Natural physical motion sounds and ambient atmosphere."),
        "",
        "non_diegetic_music:",
        music,
    ]
    return "\n".join(out).strip()


_VISION_MODEL_HINT = "请到右上角『设置』换成支持看图的模型（如 qwen-vl-max、glm-4.5v、gpt-4o-mini）。"


def _vision_error(resp: requests.Response, model_name: str) -> HTTPException:
    snippet = resp.text[:200].strip()
    if resp.status_code in (400, 404, 422):
        return HTTPException(
            status_code=400,
            detail=f"当前模型「{model_name}」不支持看图或名称有误。{_VISION_MODEL_HINT}（返回 {resp.status_code}：{snippet}）",
        )
    return HTTPException(status_code=502, detail=f"视觉模型返回错误 ({resp.status_code})：{snippet}")


def _clean_model_output(text: str) -> str:
    t = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S | re.I).strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```\s*$", "", t)
    return t.strip()


def _build_h3_video_prompt_rules(seconds: float, req_beats: int, *, is_multiref: bool = False) -> str:
    """Official MiniMax-H3 (sfumato-ai/tela) prompt rules: duration pacing, [Shot N], verbatim <d> dialogue, N/A music, and strict || beat control."""
    sec_val = max(1.0, float(seconds or 5.0))
    eff_sec = app_attr("seconds_to_h3_frames", seconds_to_h3_frames)(sec_val) / 24.0
    body_field = "detailed_description" if is_multiref else "integrated_multimodal_description"
    if req_beats >= 2:
        beat_dur = sec_val / float(req_beats)
        window_rule = (
            f"Multi-window rule: output EXACTLY {req_beats} sequential window prompts separated by ' || ' "
            f"(~{beat_dur:.1f}s each). Each beat must be a complete self-contained prompt block continuing seamlessly "
            "from where the previous beat ended—NEVER repeat events or scenes from earlier beats."
        )
    else:
        window_rule = (
            f"Single-pass rule: output ONE continuous prompt for the entire {sec_val:g}s video. "
            "Do NOT insert '||' separators and do NOT split the prompt into separate windows."
        )
    return (
        f"Target duration: {sec_val:g}s (actual {eff_sec:.2f}s at 24fps). Pace camera motion, physical actions, and dialogue naturally for this exact duration without repeating scenes. "
        f"Start {body_field} with '[Shot 1]' stating the visual style and opening framing (no timestamp on Shot 1). "
        f"If an intra-clip scene cut happens, write '[Shot 2] At 00:xx.xxx, the camera cuts to ...' with a strictly increasing timestamp within {eff_sec:.2f}s. "
        "Dialogue rule: ONLY include spoken lines when the user's notes mention speech/dialogue/talking or explicitly request spoken lines (if no dialogue is requested, omit <d> completely and do not invent dialogue for silent shots). "
        "When dialogue is requested: assign stable speaker IDs like (S1), (S2) and keep the strict format: (S1) says: <d>[Language] verbatim line</d> "
        "(e.g., <d>[Chinese] 报警！</d> or <d>[English] Wait!</d>). Keep each line short (6–16 Chinese chars or 3–8 English words), "
        "limit to one speaker per shot, never span a spoken line across a shot cut or '||' window boundary, match the [Chinese] / [English] tag and spoken text language to the user's notes, "
        "NEVER translate verbatim dialogue, NEVER append parenthetical English translations like (\"Call the police!\"), and NEVER repeat the line. "
        "overall_soundscape: 1–3 concise English sentences for ambient sound and physical foley only (do not repeat dialogue). "
        "non_diegetic_music: write 'N/A' UNLESS the user explicitly requests background music / BGM / score. "
        + window_rule
    )


def _append_custom_system_prompt(base_prompt: str, custom_prompt: Any) -> str:
    extra = str(custom_prompt or "").strip()
    if not extra:
        return base_prompt
    return (
        f"{base_prompt.rstrip()}\n\n"
        "=== USER CUSTOM SYSTEM INSTRUCTIONS (HIGH PRIORITY) ===\n"
        f"{extra[:8000]}"
    )


def _execute_h3_skill_chat(
    *,
    cfg: dict[str, Any],
    model_name: str,
    route: H3SkillRoute,
    task_instruction: str,
    runtime_rules: str,
    user_content: Any,
    eff_sec: float,
    req_beats: int,
    timeout: int,
    use_vision_error: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Run an H3 prompt generation/rewrite using the bundled official skill with validation + 1 retry."""
    try:
        sys_prompt = build_h3_system_prompt(
            route=route,
            task_instruction=task_instruction,
            runtime_rules=runtime_rules,
            eff_sec=eff_sec,
            req_beats=req_beats,
        )
        sys_prompt = _append_custom_system_prompt(sys_prompt, cfg.get("llm_system_prompt_video"))
    except H3SkillError as exc:
        raise HTTPException(
            status_code=500,
            detail=f"MiniMax-H3 官方写词规范缺失或不可读取：{exc}",
        ) from exc

    base_messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_content},
    ]
    invoke_fn = app_attr("_invoke_llm_chat", _invoke_llm_chat)
    last_used_model = model_name

    def _call(messages: list[dict[str, Any]]) -> str:
        nonlocal last_used_model
        text, used_m = invoke_fn(
            cfg,
            messages=messages,
            model_name=model_name,
            temperature=H3_TEMPERATURE,
            max_tokens=H3_MAX_TOKENS,
            timeout=timeout,
            use_vision_error=use_vision_error,
            timeout_detail=f"AI 写词超时（{timeout}秒），请重试。",
        )
        if used_m:
            last_used_model = used_m
        return text

    raw_out = _call(base_messages)
    validation = validate_h3_prompt_output(
        raw_out,
        route=route,
        eff_sec=eff_sec,
        req_beats=req_beats,
    )

    if not validation["ok"]:
        initial_errors = list(validation["errors"])
        repair_msg = build_h3_repair_instruction(
            initial_errors,
            route=route,
            eff_sec=eff_sec,
            req_beats=req_beats,
        )
        retry_messages = base_messages + [
            {"role": "assistant", "content": raw_out or ""},
            {"role": "user", "content": repair_msg},
        ]
        try:
            retry_raw = _call(retry_messages)
        except HTTPException:
            retry_raw = ""
        if retry_raw and retry_raw.strip():
            raw_out = retry_raw
            validation = validate_h3_prompt_output(
                raw_out,
                route=route,
                eff_sec=eff_sec,
                req_beats=req_beats,
            )
        validation["retried"] = True
        validation["initial_errors"] = initial_errors

    cleaned = _clean_model_output(raw_out)
    if not cleaned:
        raise HTTPException(status_code=502, detail="模型返回了空内容，请重试。")
    if detect_cli_meta_error(cleaned):
        snippet = re.sub(r"\s+", " ", cleaned)[:140]
        raise HTTPException(
            status_code=502,
            detail=f"AI 未按 H3 提示词格式返回（已保留原提示词，未覆盖）：{snippet}",
        )
    if not validation["ok"]:
        low_cleaned = cleaned.lower()
        has_any_section = any(
            f"{sec.lower()}:" in low_cleaned for sec in route.expected_sections
        )
        if not has_any_section:
            snippet = re.sub(r"\s+", " ", cleaned)[:140]
            raise HTTPException(
                status_code=502,
                detail=f"AI 未按 H3 提示词格式返回（已保留原提示词，未覆盖）：{snippet}",
            )
    validation["used_model"] = last_used_model
    return cleaned, validation


def _image_caption_language_rule(ui_language: str = "") -> str:
    """Builds same-language caption instructions for H3-Image write/polish without forced translation."""
    lang_low = (ui_language or "").strip().lower()
    if lang_low in ("zh-tw", "zh_tw", "zh-hant", "zh_hant", "traditional", "繁體中文"):
        no_notes_lang = "Traditional Chinese"
    elif lang_low.startswith("zh") or lang_low in ("chinese", "cn", "中文", "简体中文"):
        no_notes_lang = "Simplified Chinese"
    elif lang_low.startswith("en") or lang_low == "english":
        no_notes_lang = "English"
    else:
        no_notes_lang = ""
    fallback_clause = (
        f"When the user provided no text notes, write the caption in {no_notes_lang}."
        if no_notes_lang
        else "When the user provided no text notes, default to English."
    )
    return (
        "Language rule: always write the output still-image caption in the SAME language as the user's input notes/prompt "
        "(Chinese notes -> fluent Chinese caption; English notes -> fluent English caption) without unwanted translation. "
        "Preserve all quoted visible text verbatim in its original script and casing. "
        + fallback_clause
    )


def _build_h3_image_system_prompt(
    *,
    image_count: int = 0,
    pics: str = "",
    image_submode: str = "standard",
    facefix: bool = False,
    aspect: str = "",
    notes_line: str = "",
    is_vision: bool = False,
) -> str:
    """Build MiniMax-H3-Image-PE aligned plain-text prompt instructions for still-image modes."""
    sub = (image_submode or "standard").strip().lower()
    cnt = max(0, int(image_count or 0))
    pics_str = (pics or ", ".join(f"<Picture {i}>" for i in range(1, cnt + 1))).strip()
    aspect_clean = (aspect or "").strip()

    parts = [
        "You are an expert still-image prompt engineer for sfumato-ai/tela MiniMax-H3-Image, following MiniMax-H3-Image-PE still-image caption principles.",
        "Describe ONE finished, visually inspectable still image in fluent, concrete prose rather than meta editing commands.",
        "For photographs, portraits, or depicted scenes: specify subject identity, explicit camera-relative orientation "
        "(front-facing, back-facing, left/right profile, front/rear three-quarter), readable pose and hand-to-object contact, "
        "garment fabric weave, environment, directional lighting, optical lens depth, and natural skin or material texture.",
        "For design or communication artifacts (posters, character cards, product sheets, infographics, UI screens, covers, packaging): "
        "organize reading-order layout slots (headline, hero visual, supporting callouts or labels, palette, intentional negative space) with concrete visible content.",
        "Preserve all requested visible text (Chinese, English, numbers, formulas, punctuation, casing) verbatim inside quotes and state where it sits on the surface.",
        "Respect exact requested subject count and left/right/depth spatial layout; use positive visual wording (avoid negative tokens such as no, never, or without under CFG=1.0).",
        "Avoid quality-tag spam such as 'masterpiece, 8k' and avoid writing raw pixel dimensions.",
    ]

    if sub == "inpaint" and facefix:
        parts.append(
            "Submode — FaceFix inpainting: focus on high-fidelity facial restoration inside the masked area (crisp eyes, authentic skin pores, natural expression), "
            "seamlessly matching surrounding skin tone, directional lighting, and fine grain."
            + (f" Preserve any explicitly cited references ({pics_str}) cleanly." if cnt > 0 and pics_str else "")
        )
    elif sub == "inpaint":
        if cnt >= 2 and pics_str:
            ref_clause = f" Inspect and reference ALL {cnt} attached images ({pics_str}) for newly synthesized details inside the masked area."
        elif cnt > 0 and pics_str:
            ref_clause = f" Reference {pics_str} only for newly synthesized details inside the masked area."
        else:
            ref_clause = ""
        parts.append(
            "Submode — Still-image masked inpainting: describe the target completed appearance inside the masked area "
            "so it blends seamlessly with surrounding perspective, lighting, color grading, and grain." + ref_clause
        )
    elif cnt > 0:
        multi_clause = (
            f" You MUST inspect and faithfully incorporate ALL {cnt} attached references ({pics_str}) without ignoring <Picture 2> through <Picture {cnt}>."
            if cnt >= 2
            else ""
        )
        parts.append(
            f"Submode — Reference-guided still generation: attached references are {pics_str}.{multi_clause} "
            "Cite these exact <Picture N> tags accurately and avoid inventing unattached <Picture M> tags; "
            "if a reference is a multi-view turnaround sheet, specify rendering only one unified character."
        )
    else:
        parts.append(
            "Submode — Text-to-Image still generation: expand into a rich completed still-image caption "
            "(60-180 words, or longer when detailing posters, infographics, or character sheets)"
            + (", keeping any user-written <Picture N> tags intact." if not is_vision else ".")
        )

    if aspect_clean and aspect_clean.lower() not in ("auto", "custom"):
        parts.append(f"Compose naturally for a {aspect_clean} canvas without writing pixel dimensions into the caption.")

    if notes_line and notes_line.strip():
        parts.append(notes_line.strip())

    parts.append(
        "STRICT OUTPUT: Output ONLY ONE plain-text still-image caption. "
        "Never wrap in JSON objects or Markdown code fences, omit explanations, and never output video section headers such as "
        "integrated_multimodal_description:, overall_soundscape:, non_diegetic_music:, or subject_definitions:."
    )
    return " ".join(parts)


# ==============================================================================
# Route Service Implementations
# ==============================================================================
def run_swap_watch_prompt(req: SwapWatchReq) -> dict[str, Any]:
    """One-click analyze-then-assemble swap prompt generator from reference images + video grid."""
    if (req.swap_engine or "").strip().lower() == "viggle_edit":
        raise HTTPException(status_code=400, detail="Viggle 视频编辑模式不使用人物替换看片写词，请改用『AI 写词 / 扩写』。")
    cfg = app_attr("load_config", load_config)()
    if not app_attr("_llm_configured", _llm_configured)(cfg):
        raise HTTPException(status_code=400, detail="尚未配置大模型接口，请到右上角『设置』填写支持看图的模型。")
    if not req.role_image.strip():
        raise HTTPException(status_code=400, detail="请先上传目标人物参考图。")
    if not req.guide_video.strip():
        raise HTTPException(status_code=400, detail="请先上传原动作视频，看片写词需要视频画面。")
    is_local_agent = normalize_llm_provider(cfg.get("llm_provider")) == "local_agent"
    model_name = (cfg.get("llm_local_agent_model") if is_local_agent else cfg.get("llm_model") or "") or ""
    model_name = model_name.strip()
    if not is_local_agent and not model_name:
        raise HTTPException(status_code=400, detail="请先在『设置』填写支持看图的模型名称。")

    ensure_fn = app_attr("_ensure_upload_path", _ensure_upload_path)
    img_uri_fn = app_attr("_image_to_data_uri", _image_to_data_uri)
    vid_uri_fn = app_attr("_video_frames_to_data_uri", _video_frames_to_data_uri)

    role_path = ensure_fn(req.role_image)
    vid_path = ensure_fn(req.guide_video)
    raw_roles = list(getattr(req, "extra_ref_roles", None) or [])
    extra_paths: list[Path] = []
    extra_roles: list[str] = []
    for idx, raw_img in enumerate(req.extra_images[:6]):
        s_img = str(raw_img or "").strip()
        if s_img:
            extra_paths.append(ensure_fn(s_img))
            extra_roles.append(str(raw_roles[idx]).strip() if idx < len(raw_roles) else "")
    pic_count = 1 + len(extra_paths)

    bg_pics = _extract_bg_pic_indices(extra_roles)
    bg_pic_set = set(bg_pics)
    content: list[dict[str, Any]] = [
        {"type": "text", "text": "<Picture 1> (New replacement character reference):"},
        {"type": "image_url", "image_url": {"url": img_uri_fn(role_path, max_side=640)}},
    ]
    for i, (ep, role_tag) in enumerate(zip(extra_paths, extra_roles), 2):
        role_desc_txt = describe_extra_ref_role(role_tag)
        tag_badge = f" [{role_tag}]" if role_tag else ""
        if i in bg_pic_set:
            label_txt = (
                f"<Picture {i}>{tag_badge} (ENVIRONMENT / BACKGROUND REFERENCE ONLY — NOT A CHARACTER; "
                "describe only environment, architecture, props, lighting and color palette, ignoring any people):"
            )
        else:
            label_txt = f"<Picture {i}>{tag_badge} ({role_desc_txt}):"
        content.append({"type": "text", "text": label_txt})
        content.append({"type": "image_url", "image_url": {"url": img_uri_fn(ep, max_side=640)}})
    content.append({"type": "text", "text": "<Video 1> sampled frame grid (chronological L->R top->bottom):"})
    content.append({"type": "image_url", "image_url": {"url": vid_uri_fn(vid_path)}})
    scene_note = (getattr(req, "swap_scene_note", "") or "").strip()
    user_notes = (req.notes or "").strip()
    if scene_note:
        content.append({"type": "text", "text": f"Pre-write scene/action/camera guidance: {scene_note}"})
    if user_notes and user_notes != scene_note:
        content.append({"type": "text", "text": f"Additional user notes: {user_notes}"})

    extra_role_hint = ""
    if extra_paths:
        role_lines = [
            (
                f"<Picture {i}> role: ENVIRONMENT / BACKGROUND REFERENCE ONLY — NOT A CHARACTER"
                if i in bg_pic_set
                else f"<Picture {i}> role: {describe_extra_ref_role(r)}"
            )
            for i, r in enumerate(extra_roles, 2)
        ]
        extra_role_hint = " Auxiliary reference asset roles: " + "; ".join(role_lines) + "."
    scene_hint = f' Follow the user scene/action/camera guidance: "{scene_note[:800]}".' if scene_note else ""
    bg_tags = ", ".join(f"<Picture {k}>" for k in bg_pics)
    bg_anti_subj2 = (
        f" CRITICAL: {bg_tags} is ENVIRONMENT / BACKGROUND REFERENCE ONLY — NOT A CHARACTER; lock cast strictly to pic=1 (<Subject 1>) with ZERO <Subject 2>."
        if bg_pics
        else ""
    )

    aux_pics = [i for i in range(2, pic_count + 1) if i not in bg_pic_set]
    style_mode = (req.prompt_style or "h3_6section").strip().lower()
    if style_mode == "h3_6section":
        scene_bg_schema = (
            f'- "scene_bg": "25-40 word English description of ONLY environment, architecture, props, lighting and color palette shown in {bg_tags} (ignore any people)"\n'
            if bg_pics
            else ""
        )
        extra_refs_schema = (
            f'- "extra_refs": [{{"pic": 2, "desc": "15-30 word English description of visible details in each auxiliary non-background image ({", ".join(str(p) for p in aux_pics)})"}}]\n'
            if aux_pics
            else ""
        )
        inspect_all_line = (
            f"CRITICAL: Inspect ALL auxiliary images (<Picture 2> through <Picture {pic_count}>) and describe character appearance ONLY from <Picture 1> (never invent extra characters from background or auxiliary references), and NEVER describe the original source performer's appearance or clothing inside scene/shots.\n"
            if pic_count > 1
            else "CRITICAL: Describe character appearance ONLY from <Picture 1>, and NEVER describe the original source performer's appearance or clothing inside scene/shots.\n"
        )
        sys_prompt = (
            "You analyze character-swap assets for MiniMax-H3 Ref2VA and return STRICT JSON only (no markdown fences).\n"
            f"Images supplied: <Picture 1..{pic_count}> = replacement character & auxiliary reference assets; last image = <Video 1> sampled frame grid.\n"
            + (f"{extra_role_hint.strip()}\n" if extra_role_hint else "")
            + (f"{bg_anti_subj2.strip()}\n" if bg_anti_subj2 else "")
            + (f"{scene_hint.strip()}\n" if scene_hint else "")
            + inspect_all_line
            + "Use positive wording only (avoid 'never/not/no/without').\n"
            'Return JSON with keys:\n'
            '- "char_type": "realistic" | "cartoon_3d" | "anime"\n'
            '- "is_turnaround": boolean (true only if <Picture 1> is a multi-view turnaround sheet)\n'
            '- "target_desc": short phrase identifying who to replace in multi-person shots, or "" for solo shots\n'
            '- "style": concise visual look phrase (e.g. "live-action photorealistic footage")\n'
            '- "scene": setting and lighting description of <Video 1>\n'
            + scene_bg_schema
            + extra_refs_schema
            + '- "cast": [{"pic": 1, "desc": "25-40 word English description of visible face, hair, outfit and accessories in <Picture 1>"}] (ONLY pic=1; ZERO <Subject 2>)\n'
            '- "shots": [{"framing": "...", "camera": "...", "action": "motion and timing in <Video 1> without naming original performer traits", "sound": "..."}]\n'
            '- "soundscape": concise ambient sound description\n'
            '- "music": "N/A"'
        )
    else:
        if bg_pics:
            multi_rule = (
                f"You have <Picture 1..{pic_count}>. Inspect ALL images (<Picture 1> through <Picture {pic_count}>).{extra_role_hint}{bg_anti_subj2} "
                "Explicitly instruct replacing the background of <Video 1> with the background reference image while using ZERO <Subject 2> tags."
            )
        elif pic_count > 1:
            multi_rule = (
                f"You have <Picture 1..{pic_count}>. Inspect ALL images (<Picture 1> through <Picture {pic_count}>) "
                f"and incorporate every auxiliary reference accurately.{extra_role_hint}"
            )
        else:
            multi_rule = "CRITICAL: Only ONE reference image <Picture 1> exists; describe only <Subject 1> / <Picture 1> and use ZERO <Picture 2> tags."
        sys_prompt = (
            "Write a concise single-paragraph English prompt for MiniMax-H3 character swap. Use positive wording only.\n"
            + multi_rule
            + (f"\n{scene_hint.strip()}" if scene_hint else "")
            + "\nOutput line 1 strictly as: META "
            + '{"char_type":"realistic|cartoon_3d|anime","is_turnaround":false,"target_desc":""}\n'
            + "Then blank line and ONE concise prompt starting with 'Replace ... in <Video 1> with the character from <Picture 1>, ...', "
            + "describing <Picture 1>'s visible outfit/hair and <Video 1>'s motion/setting without describing the source actor's clothes."
        )

    raw_text, used_model = app_attr("_invoke_llm_chat", _invoke_llm_chat)(
        cfg,
        messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": content}],
        model_name=model_name,
        temperature=0.25,
        max_tokens=3000,
        timeout=90,
        use_vision_error=True,
        timeout_detail="看片写词超时（90秒），请重试。",
    )
    raw_out = _clean_model_output(raw_text)
    if not raw_out:
        raise HTTPException(status_code=502, detail="视觉模型返回了空内容，请重试。")

    meta_out: dict[str, Any] = {"char_type": "realistic", "is_turnaround": _looks_turnaround(role_path), "target_desc": ""}
    if style_mode == "h3_6section":
        an = _six_analysis_json(raw_out) or _parse_six_analysis_text(raw_out)
        if an.get("char_type") in ("realistic", "cartoon_3d", "anime"):
            meta_out["char_type"] = an["char_type"]
        if isinstance(an.get("is_turnaround"), bool):
            meta_out["is_turnaround"] = an["is_turnaround"] or meta_out["is_turnaround"]
        if isinstance(an.get("target_desc"), str):
            meta_out["target_desc"] = re.sub(r"^(the|a|an)\s+", "", an["target_desc"].strip(), flags=re.I)
        compose_fn = app_attr("_compose_six_section", _compose_six_section)
        final_prompt = compose_fn(
            an,
            pic_count,
            keep_bg=bool(req.keep_bg),
            keep_audio=bool(req.keep_audio),
            char_type=meta_out["char_type"],
            is_turnaround=bool(meta_out["is_turnaround"]),
            extra_ref_roles=extra_roles if extra_paths else None,
            swap_scene_note=scene_note,
        )
    else:
        parsed_meta, clean_body = _split_watch_meta(raw_out)
        if parsed_meta.get("char_type") in ("realistic", "cartoon_3d", "anime"):
            meta_out["char_type"] = parsed_meta["char_type"]
        if isinstance(parsed_meta.get("is_turnaround"), bool):
            meta_out["is_turnaround"] = parsed_meta["is_turnaround"] or meta_out["is_turnaround"]
        if isinstance(parsed_meta.get("target_desc"), str):
            meta_out["target_desc"] = re.sub(r"^(the|a|an)\s+", "", parsed_meta["target_desc"].strip(), flags=re.I)
        final_prompt = clean_body

    lint_fn = app_attr("_lint_prompt_density", _lint_prompt_density)
    lint_warnings = lint_fn(final_prompt, cfg=1.0, is_viggle_edit=False)
    return {
        "ok": True,
        "prompt": final_prompt,
        "meta": meta_out,
        "lint_warnings": lint_warnings,
        "model": used_model,
    }


def run_llm_local_agents(force: bool = False) -> dict[str, Any]:
    return app_attr("discover_local_ai_agents", discover_local_ai_agents)(force=force)


def run_llm_unload_local() -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    return app_attr("unload_local_llm_models", unload_local_llm_models)(cfg, model_hint=str(cfg.get("llm_model") or ""))


def run_llm_test(req: LlmTestReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    provider = normalize_llm_provider(req.llm_provider or cfg.get("llm_provider"))
    if provider == "local_agent":
        test_cfg = {
            **cfg,
            "llm_provider": "local_agent",
            "llm_local_agent": (req.llm_local_agent or cfg.get("llm_local_agent") or "auto").strip(),
            "llm_local_agent_model": (
                req.llm_local_agent_model
                if req.llm_local_agent_model != ""
                else (cfg.get("llm_local_agent_model") or "")
            ).strip(),
        }
        t0 = time.monotonic()
        reply, used_model = app_attr("run_local_agent_chat", run_local_agent_chat)(
            test_cfg,
            messages=[{"role": "user", "content": "Reply with OK only."}],
            temperature=0,
            max_tokens=64,
            timeout=45,
        )
        latency_ms = int((time.monotonic() - t0) * 1000)
        return {"ok": True, "provider": "local_agent", "model": used_model, "reply": reply[:60], "latency_ms": latency_ms}
    base = (req.llm_api_base or cfg.get("llm_api_base") or "").strip()
    key = (req.llm_api_key if req.llm_api_key != "" else (cfg.get("llm_api_key") or "")).strip()
    model = (req.llm_model or cfg.get("llm_model") or "").strip()
    if not base:
        raise HTTPException(status_code=400, detail="请先填写接口地址（Base URL）")
    if not key and not _llm_is_local(base):
        raise HTTPException(status_code=400, detail="请填写 API Key（本地 Ollama / LM Studio 可留空）")
    if not model:
        raise HTTPException(status_code=400, detail="请先填写模型名称")

    post_fn = app_attr("_post_chat_completion", _post_chat_completion)
    req_mod = app_attr("requests", requests)
    timeout_exc = getattr(getattr(req_mod, "exceptions", None), "Timeout", requests.exceptions.Timeout)

    t0 = time.monotonic()
    try:
        resp = post_fn(
            _llm_chat_url(base),
            headers=_llm_headers(key),
            payload={"model": model, "messages": [{"role": "user", "content": "Reply with OK only."}], "max_tokens": 64, "temperature": 0},
            timeout=30,
        )
    except timeout_exc as exc:
        raise HTTPException(status_code=504, detail="连接超时（30秒），请检查网络或接口地址。") from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"无法连接到接口：{exc}") from exc

    latency_ms = int((time.monotonic() - t0) * 1000)
    if resp.status_code == 401:
        raise HTTPException(status_code=502, detail="鉴权失败 (401)：API Key 无效或已过期。")
    if resp.status_code == 404:
        raise HTTPException(status_code=502, detail="路径或模型不存在 (404)：请检查 Base URL 和模型名。")
    if not resp.ok:
        raise HTTPException(status_code=502, detail=f"接口返回错误 ({resp.status_code})：{resp.text[:200].strip()}")
    try:
        data = resp.json()
    except Exception as exc:
        raise HTTPException(status_code=502, detail="接口返回的不是有效 JSON。") from exc
    return {"ok": True, "model": data.get("model") or model, "reply": _extract_llm_content(data)[:60], "latency_ms": latency_ms}


def run_llm_models(req: LlmModelsReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    if normalize_llm_provider(req.llm_provider or cfg.get("llm_provider")) == "local_agent":
        agent = resolve_local_ai_agent({**cfg, "llm_local_agent": req.llm_local_agent or cfg.get("llm_local_agent") or "auto"})
        return {"ok": True, "models": list(agent.get("models") or []) if agent else []}
    base = (req.llm_api_base or cfg.get("llm_api_base") or "").strip()
    key = (req.llm_api_key if req.llm_api_key != "" else (cfg.get("llm_api_key") or "")).strip()
    if not base:
        raise HTTPException(status_code=400, detail="请先填写接口地址（Base URL）")
    if not key and not _llm_is_local(base):
        raise HTTPException(status_code=400, detail="请先填写 API Key")
    req_mod = app_attr("requests", requests)
    try:
        resp = req_mod.get(_llm_models_url(base), headers=_llm_headers(key), timeout=15)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"拉取模型列表失败：{exc}") from exc
    if not resp.ok:
        raise HTTPException(status_code=502, detail=f"该服务商不支持拉取模型列表 ({resp.status_code})，请手动填写模型名称。")
    try:
        data = resp.json()
        raw_items = data.get("data") if isinstance(data, dict) else (data if isinstance(data, list) else [])
        ids = {str(m.get("id") or m.get("name") or "").strip() for m in raw_items if isinstance(m, dict)}
        models = sorted(i for i in ids if i)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"解析模型列表失败：{exc}") from exc
    return {"ok": True, "models": models[:300]}


def run_analyze_media(req: AnalyzeMediaReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    if not app_attr("_llm_configured", _llm_configured)(cfg):
        raise HTTPException(status_code=400, detail="尚未配置大模型接口，请到右上角『设置』填写支持看图的模型。")
    is_local_agent = normalize_llm_provider(cfg.get("llm_provider")) == "local_agent"
    model_name = ((cfg.get("llm_local_agent_model") if is_local_agent else cfg.get("llm_model")) or "").strip()
    has_role = bool(req.role_image.strip())
    has_video = bool(req.guide_video.strip())
    if not is_local_agent and not model_name:
        raise HTTPException(status_code=400, detail="请先在『设置』填写模型名称。")
    if not has_role and not has_video:
        raise HTTPException(status_code=400, detail="请先上传角色参考图或原动作视频。")

    ensure_fn = app_attr("_ensure_upload_path", _ensure_upload_path)
    img_uri_fn = app_attr("_image_to_data_uri", _image_to_data_uri)
    vid_uri_fn = app_attr("_video_frames_to_data_uri", _video_frames_to_data_uri)

    strict = "Return STRICT JSON only — no markdown fences, no commentary. "
    if has_role:
        path = ensure_fn(req.role_image)
        image_uri = img_uri_fn(path)
        sys_prompt = (
            "You help fill in a character-swap form for a video generation model. The image is the reference of the NEW "
            "character that will replace a person in a video. " + strict +
            "Keys:\n"
            '- "role_desc": concise English description (20-40 words) of the visible traits that distinguish this character: '
            "gender and age impression, hair or headwear, every clothing layer with its color, notable accessories, body type. "
            "For cartoons, mascots or anime also give proportions and rendering style. "
            "Only describe what is visible; do not describe the background; do not write tags like <Picture 1>.\n"
            '- "char_type": "realistic", "cartoon_3d" or "anime".\n'
            '- "is_turnaround": true only if the image is a multi-view character sheet showing the same character several times.\n'
            '- "crop_warning": if the image looks like an uncropped phone screenshot, a short Chinese tip; otherwise "".'
        )
        user_content: Any = [
            {"type": "text", "text": "Describe the character in this reference image."},
            {"type": "image_url", "image_url": {"url": image_uri}},
        ]
    else:
        path = ensure_fn(req.guide_video)
        image_uri = vid_uri_fn(path)
        sys_prompt = (
            "You help fill in a character-swap form. The image shows frames from the SOURCE video where ONE person will be replaced. "
            + strict +
            "Keys:\n"
            '- "target_desc": an English phrase, without a leading article, singling out the person to replace (clothing, colors, position). '
            'If only one person appears, return "".\n'
            '- "shot_note": one short Chinese sentence (40 chars max) naming who you picked, or "单人镜头，替换对象留空即可".'
        )
        user_content = [
            {"type": "text", "text": "Who in these source-video frames should be replaced?"},
            {"type": "image_url", "image_url": {"url": image_uri}},
        ]

    raw_text, used_model = app_attr("_invoke_llm_chat", _invoke_llm_chat)(
        cfg,
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content},
        ],
        model_name=model_name,
        temperature=0.2,
        max_tokens=1200,
        timeout=60,
        use_vision_error=True,
        timeout_detail="看图识别超时（60秒），请重试。",
    )
    try:
        parsed = _parse_llm_json(raw_text)
    except Exception as exc:
        raise HTTPException(status_code=502, detail="模型返回内容不是有效 JSON，请重试或更换视觉模型。") from exc

    if has_role:
        char_type = str(parsed.get("char_type") or "").strip().lower()
        return {
            "ok": True,
            "model": used_model,
            "role_desc": str(parsed.get("role_desc") or "").strip(),
            "char_type": char_type if char_type in ("realistic", "cartoon_3d", "anime") else "realistic",
            "is_turnaround": str(parsed.get("is_turnaround")).strip().lower() in ("true", "1", "yes"),
            "crop_warning": str(parsed.get("crop_warning") or "").strip(),
        }
    target_desc = str(parsed.get("target_desc") or "").strip()
    return {
        "ok": True,
        "model": used_model,
        "target_desc": re.sub(r"^(the|a|an)\s+", "", target_desc, flags=re.I) if target_desc else "",
        "shot_note": str(parsed.get("shot_note") or "").strip(),
    }


def run_ai_write_prompt(req: AiWritePromptReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    if not app_attr("_llm_configured", _llm_configured)(cfg):
        raise HTTPException(status_code=400, detail="尚未配置大模型接口，请到右上角『设置』填写支持看图的模型。")
    is_local_agent = normalize_llm_provider(cfg.get("llm_provider")) == "local_agent"
    model_name = ((cfg.get("llm_local_agent_model") if is_local_agent else cfg.get("llm_model")) or "").strip()
    if not is_local_agent and not model_name:
        raise HTTPException(status_code=400, detail="请先在『设置』填写模型名称。")
    if req.mode not in ("image", "video_standard", "video_multiref", "video_fl2va"):
        raise HTTPException(status_code=400, detail=f"无效的写词模式：{req.mode}")

    ensure_fn = app_attr("_ensure_upload_path", _ensure_upload_path)
    img_uri_fn = app_attr("_image_to_data_uri", _image_to_data_uri)
    image_uris = [img_uri_fn(ensure_fn(p)) for p in req.images[:9] if str(p or "").strip()]
    raw_canvas = str(getattr(req, "canvas_image", "") or "").strip()
    canvas_uri = img_uri_fn(ensure_fn(raw_canvas)) if (req.mode == "image" and req.image_submode == "inpaint" and raw_canvas) else ""
    raw_first = str(getattr(req, "first_frame_image", "") or "").strip()
    raw_last = str(getattr(req, "last_frame_image", "") or "").strip()
    first_anchor_uri = img_uri_fn(ensure_fn(raw_first)) if (req.mode == "video_multiref" and raw_first) else ""
    last_anchor_uri = img_uri_fn(ensure_fn(raw_last)) if (req.mode == "video_multiref" and raw_last) else ""
    if not image_uris and not canvas_uri and not first_anchor_uri and not last_anchor_uri:
        raise HTTPException(status_code=400, detail="没有参考图时请先写几句草稿，再点「AI 扩写」。")

    pics = ", ".join(f"<Picture {i}>" for i in range(1, len(image_uris) + 1))
    unseen = [t.strip() for t in req.other_refs if re.fullmatch(r"<(?:Video|Audio) \d+>", t.strip())]
    notes = (req.user_text or "").strip()
    sec_val = max(1.0, float(req.seconds or 5.0))
    eff_sec = app_attr("seconds_to_h3_frames", seconds_to_h3_frames)(sec_val) / 24.0
    req_beats = app_attr("_detect_requested_window_beats", _detect_requested_window_beats)(notes, sec_val, req.window_beats)
    notes_line = (
        f" The user's notes: \"{notes[:1200]}\". Use them for scene, action, mood and spoken lines."
        if notes
        else " The user wrote no notes: choose a natural scene and action fitting the pictures."
    )
    unseen_line = (
        " Also reference unseen attachments: " + ", ".join(unseen) + "."
        if unseen
        else ""
    )

    lead_parts: list[str] = []
    if len(image_uris) >= 2:
        lead_parts.append(f"Total attached <Picture> reference images: {len(image_uris)} ({pics}). Inspect ALL {len(image_uris)} images before writing.")
    if canvas_uri:
        lead_parts.append("A base image (--canvas) to edit inside the masked region is attached first (it is NOT a <Picture N> reference).")
    if first_anchor_uri or last_anchor_uri:
        anchor_bits = []
        if first_anchor_uri:
            anchor_bits.append("starting keyframe anchor (--first-frame)")
        if last_anchor_uri:
            anchor_bits.append("ending keyframe anchor (--last-frame)")
        lead_parts.append(f"Additional video anchors attached after <Picture> refs: {', '.join(anchor_bits)}.")
    lead_parts.append((f"Notes: {notes}" if notes else "No notes.") + " Write the prompt.")
    content: list[dict[str, Any]] = [{"type": "text", "text": " ".join(lead_parts)}]
    if canvas_uri:
        content.append({"type": "text", "text": "Base image to edit (--canvas, NOT a <Picture N> ref):"})
        content.append({"type": "image_url", "image_url": {"url": canvas_uri}})
    for i, uri in enumerate(image_uris, 1):
        content.append({"type": "text", "text": f"<Picture {i}>:"})
        content.append({"type": "image_url", "image_url": {"url": uri}})
    if first_anchor_uri:
        content.append({"type": "text", "text": "Optional starting keyframe anchor (--first-frame, NOT a <Picture N> ref):"})
        content.append({"type": "image_url", "image_url": {"url": first_anchor_uri}})
    if last_anchor_uri:
        content.append({"type": "text", "text": "Optional ending keyframe anchor (--last-frame, NOT a <Picture N> ref):"})
        content.append({"type": "image_url", "image_url": {"url": last_anchor_uri}})

    route = app_attr("resolve_h3_skill_route", resolve_h3_skill_route)(
        mode=req.mode,
        image_count=len(image_uris),
        frame_role=req.frame_role,
    )
    if route is not None:
        rules = app_attr("_build_h3_video_prompt_rules", _build_h3_video_prompt_rules)(
            sec_val, req_beats, is_multiref=route.is_multiref
        )
        anchor_note = ""
        if first_anchor_uri and last_anchor_uri:
            anchor_note = " Align opening framing with the attached --first-frame anchor and ending framing with the attached --last-frame anchor."
        elif first_anchor_uri:
            anchor_note = " Align opening framing with the attached --first-frame anchor."
        elif last_anchor_uri:
            anchor_note = " Align ending framing with the attached --last-frame anchor."
        if route.h3_input_mode == "Ref2VA":
            if len(image_uris) >= 2:
                task_instruction = (
                    f"Generate a complete MiniMax-H3 Ref2VA prompt from ALL {len(image_uris)} attached reference images ({pics}). "
                    f"Inspect and define every single attached image (<Picture 1> through <Picture {len(image_uris)}>) without dropping later references. "
                    f"Keep all <Picture N>, <Subject N>, <Video N>, and <Audio N> tags consistent.{anchor_note}{unseen_line}{notes_line}"
                )
            else:
                task_instruction = (
                    f"Generate a complete MiniMax-H3 Ref2VA prompt from attached reference images ({pics or 'attached anchors'}). "
                    f"Keep all <Picture N>, <Subject N>, <Video N>, and <Audio N> tags consistent.{anchor_note}{unseen_line}{notes_line}"
                )
        elif route.h3_input_mode == "FL2VA":
            task_instruction = (
                "Generate a complete MiniMax-H3 FL2VA prompt by inspecting BOTH first frame <Picture 1> and last frame <Picture 2>, "
                f"connecting them with a smooth, continuous physical path.{notes_line}"
            )
        elif route.h3_input_mode == "L2VA":
            task_instruction = (
                "Generate a complete MiniMax-H3 L2VA prompt where <Picture 1> is the final frame. "
                f"Infer a plausible opening state and converge smoothly onto <Picture 1> at the end.{notes_line}"
            )
        else:
            task_instruction = (
                "Generate a complete MiniMax-H3 I2VA prompt where <Picture 1> is the starting frame. "
                f"Anchor [Shot 1] on the subjects, clothing, composition, and scene in <Picture 1> before moving forward.{notes_line}"
            )
        exec_fn = app_attr("_execute_h3_skill_chat", _execute_h3_skill_chat)
        out, validation = exec_fn(
            cfg=cfg,
            model_name=model_name,
            route=route,
            task_instruction=task_instruction,
            runtime_rules=rules,
            user_content=content,
            eff_sec=eff_sec,
            req_beats=req_beats,
            timeout=90,
            use_vision_error=True,
        )
        return {
            "ok": True,
            "prompt": out,
            "model": validation.get("used_model") or model_name,
            "window_beats": req_beats,
            "skill_id": route.skill_id,
            "h3_input_mode": route.h3_input_mode,
            "h3_guide": route.h3_guide,
            "h3_validation": validation,
        }

    # Non-H3-video mode: H3-Image still-image prompt (does NOT load H3 video skill)
    canvas_note = (
        " A base image (--canvas) to edit inside the masked region is attached; preserve areas outside the mask seamlessly."
        if canvas_uri
        else ""
    )
    sys_prompt = app_attr("_build_h3_image_system_prompt", _build_h3_image_system_prompt)(
        image_count=len(image_uris),
        pics=pics,
        image_submode=req.image_submode,
        facefix=req.facefix,
        aspect=req.aspect,
        notes_line=notes_line + canvas_note,
        is_vision=True,
    )
    sys_prompt = sys_prompt + " " + app_attr("_image_caption_language_rule", _image_caption_language_rule)(
        getattr(req, "language", "") or ""
    )
    sys_prompt = _append_custom_system_prompt(sys_prompt, cfg.get("llm_system_prompt_image"))

    raw_out, used_model = app_attr("_invoke_llm_chat", _invoke_llm_chat)(
        cfg,
        messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": content}],
        model_name=model_name,
        temperature=0.35,
        max_tokens=3000,
        timeout=90,
        use_vision_error=True,
        timeout_detail="AI 写词超时（90秒），请重试。",
    )
    out = _clean_model_output(raw_out)
    if not out:
        raise HTTPException(status_code=502, detail="模型返回了空内容，请重试。")
    if detect_cli_meta_error(out):
        snippet = re.sub(r"\s+", " ", out)[:140]
        raise HTTPException(
            status_code=502,
            detail=f"AI 未按 H3 提示词格式返回（已保留原提示词，未覆盖）：{snippet}",
        )
    return {"ok": True, "prompt": out, "model": used_model, "window_beats": req_beats}


def run_polish_prompt(req: PolishPromptReq) -> dict[str, Any]:
    cfg = app_attr("load_config", load_config)()
    scene_note = (getattr(req, "swap_scene_note", "") or "").strip()
    text = req.raw_text.strip() or (scene_note if req.mode in ("swap", "viggle_edit") else "")
    if not text:
        raise HTTPException(status_code=400, detail="请先输入画面或角色要点，再调用 AI 扩写")
    if not app_attr("_llm_configured", _llm_configured)(cfg):
        raise HTTPException(status_code=400, detail="尚未在右上角『设置』配置大模型接口；无 AI 接口时可直接手写或使用模板。")

    is_local_agent = normalize_llm_provider(cfg.get("llm_provider")) == "local_agent"
    model_name = ((cfg.get("llm_local_agent_model") if is_local_agent else cfg.get("llm_model")) or ("deepseek-chat" if not is_local_agent else "")).strip()
    if not is_local_agent and not model_name:
        model_name = "deepseek-chat"
    sec_val = max(1.0, float(req.seconds or 5.0))
    eff_sec = app_attr("seconds_to_h3_frames", seconds_to_h3_frames)(sec_val) / 24.0
    req_beats = app_attr("_detect_requested_window_beats", _detect_requested_window_beats)(text, sec_val, req.window_beats)

    roles_list = list(getattr(req, "extra_ref_roles", None) or [])
    eff_extra_count = max(0, int(req.extra_ref_count or 0))
    if eff_extra_count == 0 and any(str(r or "").strip() for r in roles_list):
        eff_extra_count = max(idx + 1 for idx, r in enumerate(roles_list) if str(r or "").strip())
    bg_pics_polish = _extract_bg_pic_indices(roles_list[:eff_extra_count] if eff_extra_count > 0 else roles_list)
    if eff_extra_count > 0:
        role_clauses = [
            (
                f"<Picture {idx + 2}> (ENVIRONMENT / BACKGROUND REFERENCE ONLY — NOT A CHARACTER; use only to replace background setting, lighting and palette, NEVER as a character or <Subject 2>)"
                if (idx + 2) in bg_pics_polish
                else f"<Picture {idx + 2}> ({describe_extra_ref_role(roles_list[idx] if idx < len(roles_list) else '')})"
            )
            for idx in range(eff_extra_count)
        ]
        swap_extra_hint = "Reference additional assets with exact roles: " + "; ".join(role_clauses) + ". "
        if bg_pics_polish:
            bg_tags_pol = ", ".join(f"<Picture {k}>" for k in bg_pics_polish)
            swap_extra_hint += (
                f"Lock character identity strictly to <Subject 1> from <Picture 1> with ZERO <Subject 2>; "
                f"replace the background in <Video 1> with {bg_tags_pol} and describe ONLY its environment, architecture, props, lighting and palette. "
            )
    else:
        swap_extra_hint = ""
    swap_scene_hint = (
        f' Incorporate the user\'s pre-write scene/action/camera guidance: "{scene_note[:800]}".'
        if scene_note
        else ""
    )
    user_prompt_input = (
        f"{text}\n\n[Scene/Action Guidance]: {scene_note}"
        if (scene_note and req.mode in ("swap", "viggle_edit") and scene_note != text)
        else text
    )

    route = app_attr("resolve_h3_skill_route", resolve_h3_skill_route)(
        mode=req.mode,
        prompt_style=req.prompt_style,
        image_count=req.image_count,
        frame_role=req.frame_role,
        has_ref_image=req.has_ref_image,
    )

    if route is not None:
        rules = app_attr("_build_h3_video_prompt_rules", _build_h3_video_prompt_rules)(
            sec_val, req_beats, is_multiref=route.is_multiref
        )
        if req.mode == "swap":
            target_raw = req.target_desc.strip()
            if target_raw:
                target_subject = f"the blurred {target_raw}" if req.blur_mode != "none" else f"the {target_raw}"
            else:
                target_subject = "the blurred person" if req.blur_mode != "none" else "the main person"
            turnaround_hint = (
                "<Picture 1> is a multi-view character sheet of ONE character; render only ONE character. "
                if req.is_turnaround
                else ""
            )
            type_hint = {
                "cartoon_3d": "The character is a 3D cartoon/chibi mascot: preserve original head-to-body ratio and compact cartoon proportions. ",
                "anime": "The character is a stylized anime character: keep anime facial proportions, hair, outfit and shading. ",
            }.get(req.char_type, "The character is a realistic human: keep concrete face, hair and clothing fabric traits. ")
            bg_clause = (
                "Preserve the scene background, camera motion, and lighting from <Video 1>."
                if req.keep_bg
                else "Preserve the motion rhythm and camera movement from <Video 1>."
            )
            task_instruction = (
                "Rewrite the user's character-swap draft into a complete MiniMax-H3 Ref2VA 6-section video-editing prompt. "
                f"{type_hint}{turnaround_hint}{swap_extra_hint}"
                f"Replace {target_subject} in <Video 1> with <Subject 1> from <Picture 1>. {bg_clause}{swap_scene_hint}"
            )
        elif route.h3_input_mode == "Ref2VA":
            img_n = max(0, int(req.image_count or 0))
            if img_n >= 2:
                pol_pics = ", ".join(f"<Picture {i}>" for i in range(1, img_n + 1))
                task_instruction = (
                    "Rewrite the user's multi-reference video draft into a complete MiniMax-H3 Ref2VA 6-section prompt. "
                    f"Explicitly account for ALL {img_n} attached images ({pol_pics}) without omitting <Picture 2> through <Picture {img_n}>. "
                    "Keep all <Picture N>, <Video N>, <Audio N>, and <Subject N> tags consistent."
                )
            else:
                task_instruction = (
                    "Rewrite the user's multi-reference video draft into a complete MiniMax-H3 Ref2VA 6-section prompt. "
                    "Keep all <Picture N>, <Video N>, <Audio N>, and <Subject N> tags consistent."
                )
        elif route.h3_input_mode == "FL2VA":
            task_instruction = (
                "Rewrite the user's draft into a complete MiniMax-H3 FL2VA prompt connecting first frame <Picture 1> "
                "to last frame <Picture 2> along a continuous physical path."
            )
        elif route.h3_input_mode == "L2VA":
            task_instruction = (
                "Rewrite the user's draft into a complete MiniMax-H3 L2VA prompt where <Picture 1> is the final frame, "
                "inferring a plausible opening state and landing smoothly on <Picture 1>."
            )
        elif route.h3_input_mode == "I2VA":
            task_instruction = (
                "Rewrite the user's draft into a complete MiniMax-H3 I2VA prompt anchored on <Picture 1> as the starting frame, "
                "preserving any <Picture N> tags verbatim."
            )
        else:
            task_instruction = (
                "Rewrite the user's draft into a complete MiniMax-H3 T2VA prompt with concrete camera moves, "
                "continuous physical actions, and synchronized sound."
            )

        exec_fn = app_attr("_execute_h3_skill_chat", _execute_h3_skill_chat)
        out, validation = exec_fn(
            cfg=cfg,
            model_name=model_name,
            route=route,
            task_instruction=task_instruction,
            runtime_rules=rules,
            user_content=user_prompt_input,
            eff_sec=eff_sec,
            req_beats=req_beats,
            timeout=90,
            use_vision_error=False,
        )
        return {
            "prompt": out,
            "engine": "llm",
            "window_beats": req_beats,
            "skill_id": route.skill_id,
            "h3_input_mode": route.h3_input_mode,
            "h3_guide": route.h3_guide,
            "h3_validation": validation,
        }

    # Non-H3-video modes: concise swap, viggle_edit, and H3-Image (never load H3 video skill)
    if req.mode == "swap":
        target_raw = req.target_desc.strip()
        if target_raw:
            target_subject = f"the blurred {target_raw}" if req.blur_mode != "none" else f"the {target_raw}"
        else:
            target_subject = "the blurred person" if req.blur_mode != "none" else "the main person"
        turnaround_hint = (
            "<Picture 1> is a multi-view character sheet of ONE character; render only ONE character. "
            if req.is_turnaround
            else ""
        )
        type_hint = {
            "cartoon_3d": "The character is a 3D cartoon/chibi mascot: preserve original head-to-body ratio and compact cartoon proportions. ",
            "anime": "The character is a stylized anime character: keep anime facial proportions, hair, outfit and shading. ",
        }.get(req.char_type, "The character is a realistic human: keep concrete face, hair and clothing fabric traits. ")
        bg_clause = (
            "Preserve the scene background, camera motion, and lighting from <Video 1>."
            if req.keep_bg
            else "Preserve the motion rhythm and camera movement from <Video 1>."
        )
        sys_prompt = (
            "You are the official prompt engineer for sfumato-ai/tela character swap. "
            f"{type_hint}{turnaround_hint}{swap_extra_hint}"
            f"Start with 'Replace {target_subject} in <Video 1> with the character from <Picture 1>', repeating the same actions. {bg_clause}{swap_scene_hint} Output ONLY the prompt."
        )
        sys_prompt = _append_custom_system_prompt(sys_prompt, cfg.get("llm_system_prompt_video"))
    elif req.mode == "viggle_edit":
        sys_prompt = (
            "You are a video editing prompt engineer for Viggle Remake (sfumato-ai/tela). "
            f"{swap_extra_hint}Rewrite the user's video edit instruction into a clear, concise English instruction "
            f"describing the exact visual edit while preserving camera motion, lighting consistency, and any <Picture N> / <Video 1> tags.{swap_scene_hint} "
            "Output ONLY the prompt text with no markdown fences."
        )
        sys_prompt = _append_custom_system_prompt(sys_prompt, cfg.get("llm_system_prompt_video"))
    else:
        img_cnt = max(0, int(req.image_count or (1 if req.has_ref_image else 0)))
        img_pics = ", ".join(f"<Picture {i}>" for i in range(1, img_cnt + 1))
        sys_prompt = app_attr("_build_h3_image_system_prompt", _build_h3_image_system_prompt)(
            image_count=img_cnt,
            pics=img_pics,
            image_submode=req.image_submode,
            facefix=req.facefix,
            aspect=req.aspect,
            is_vision=False,
        )
        sys_prompt = sys_prompt + " " + app_attr("_image_caption_language_rule", _image_caption_language_rule)(
            getattr(req, "language", "") or ""
        )
        sys_prompt = _append_custom_system_prompt(sys_prompt, cfg.get("llm_system_prompt_image"))

    raw_out, used_model = app_attr("_invoke_llm_chat", _invoke_llm_chat)(
        cfg,
        messages=[{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_prompt_input}],
        model_name=model_name,
        temperature=0.35,
        max_tokens=1500 if req.mode == "image" else None,
        timeout=60,
        use_vision_error=False,
        timeout_detail="AI 扩写超时（60秒），请重试。",
        conn_error_prefix="调用大模型 API 失败: ",
    )
    out = _clean_model_output(raw_out)
    if not out:
        raise HTTPException(status_code=502, detail="模型返回了空内容，请重试。")
    if detect_cli_meta_error(out):
        snippet = re.sub(r"\s+", " ", out)[:140]
        raise HTTPException(
            status_code=502,
            detail=f"AI 未按 H3 提示词格式返回（已保留原提示词，未覆盖）：{snippet}",
        )
    return {
        "prompt": out,
        "engine": "local_agent" if is_local_agent else "llm",
        "model": used_model,
        "window_beats": req_beats,
    }


__all__ = [
    "SWAP_EXTRA_REF_ROLE_DESCRIPTIONS",
    "_FRAME_LABEL_FONTS",
    "_PERF_LEAK_RE",
    "_VISION_MODEL_HINT",
    "_build_h3_image_system_prompt",
    "_build_h3_video_prompt_rules",
    "_clean_model_output",
    "_compose_six_section",
    "_ensure_upload_path",
    "_execute_h3_skill_chat",
    "_extract_bg_pic_indices",
    "_extract_llm_content",
    "_frame_label_font",
    "_image_caption_language_rule",
    "_image_to_data_uri",
    "_inline_phrase",
    "_invoke_llm_chat",
    "_is_within",
    "_llm_chat_url",
    "_llm_configured",
    "_llm_headers",
    "_llm_is_local",
    "_llm_models_url",
    "_looks_turnaround",
    "_parse_comfy_workflow_json",
    "_parse_llm_json",
    "_parse_six_analysis_text",
    "_post_chat_completion",
    "_scrub_performer",
    "_shot_frame_stamps",
    "_six_analysis_json",
    "_snap_aspect",
    "_snap_mp",
    "_split_watch_meta",
    "_strip_ref_modifiers",
    "_video_frames_to_data_uri",
    "_vision_error",
    "describe_extra_ref_role",
    "format_extra_ref_roles_prompt",
    "run_ai_write_prompt",
    "run_analyze_media",
    "run_llm_local_agents",
    "run_llm_models",
    "run_llm_test",
    "run_llm_unload_local",
    "run_polish_prompt",
    "run_swap_watch_prompt",
]
