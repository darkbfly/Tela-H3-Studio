# -*- coding: utf-8 -*-
"""Persistent studio config, built-in/user recipes, and session/saved prompt banks."""

from __future__ import annotations

import datetime
import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Any
import urllib.parse
import uuid

from studio.core.context import DEFAULT_CONTEXT, _read_text_utf8_or_gbk, app_attr
from studio.mcp_server import DEFAULT_MCP_PORT

BUILTIN_RECIPES: list[dict[str, Any]] = [
    {
        "id": "builtin_lightx2v8",
        "name": "LightX2V 8步官方极速 (FL2VA 主力)",
        "short_name": "LightX2V 8步",
        "short_sub": "FL2VA 主力稳态",
        "builtin": True,
        "badge": "首推",
        "source": "builtin",
        "schema_version": 2,
        "target_task": "video",
        "recommended_vram_gb": 16,
        "scene_tags": ["lightx2v", "8step", "fl2va"],
        "slots": {
            "base": {"target_task": "video", "submode": "fl2va", "prefer_role": "fl2va", "checkpoint": "auto", "dit_quant": "auto"},
            "sampling": {"preset": "lightx2v8", "sampler": "euler", "steps": 8, "cfg": 1.0, "shift": "6/3", "knots": "", "spark_mode": "on", "step_cache": "off"},
            "loras": {"primary": "auto_lightx2v", "primary_strength": 1.0, "secondary": "", "secondary_strength": 0.8, "extra": []},
            "upscale": {"latent": "off", "pixel": "off"},
            "hardware": {"vram_policy": "auto", "refiner_residency": "auto", "video_codec": "auto", "audio_mode": "generate", "metadata_mode": "embed"},
            "bonus": {},
        },
        "desc": "上游官方主推 FL2VA 加速流：8 步 Euler + Shift 6/3 + Spark 全稀疏（CFG=1.0，免手工曲线），速度与动态稳定性最均衡。",
        "params": {
            "prefer_role": "fl2va",
            "lora": "auto_lightx2v",
            "lora_strength": 1.0,
            "dwd_adapter": "",
            "sampler": "euler",
            "steps": 8,
            "cfg": 1.0,
            "shift": "6/3",
            "knots": "",
            "spark_mode": "on",
            "spark_tau": None,
            "spark_warmup": None,
            "spark_min_rows": None,
            "step_cache": "off",
            "step_cache_thresh": 0.15,
            "window_mode": "auto",
            "aspect": "16:9",
            "mp": "0.98",
            "seconds": 5,
        },
    },
    {
        "id": "builtin_anyflow2",
        "name": "AnyFlow 2.0 4步连续轨 (Apache-2.0)",
        "short_name": "AnyFlow2 4步",
        "short_sub": "4步 Euler · 12/3",
        "builtin": True,
        "badge": "AnyFlow2",
        "source": "builtin",
        "schema_version": 2,
        "target_task": "video",
        "recommended_vram_gb": 12,
        "scene_tags": ["anyflow2", "4step", "fast"],
        "slots": {
            "base": {"target_task": "video", "submode": "standard", "prefer_role": "auto_submode", "checkpoint": "auto", "dit_quant": "auto"},
            "sampling": {"preset": "anyflow4", "sampler": "euler", "steps": 4, "cfg": 1.0, "shift": "12/3", "knots": "", "spark_mode": "on", "step_cache": "off"},
            "loras": {"primary": "auto_anyflow2", "primary_strength": 1.0, "secondary": "", "secondary_strength": 0.8, "extra": []},
            "upscale": {"latent": "off", "pixel": "off"},
            "hardware": {"vram_policy": "auto", "refiner_residency": "auto", "video_codec": "auto", "audio_mode": "generate", "metadata_mode": "embed"},
            "bonus": {},
        },
        "desc": "NVIDIA AnyFlow 2.0 4步连续时间轨 LoRA（Euler + 4/6/8步 + Shift 12/3 + CFG=1.0），自动匹配 Ref2VA/T2VA（INT8 零开销融合）。",
        "params": {
            "prefer_role": "auto_submode",
            "lora": "auto_anyflow2",
            "lora_strength": 1.0,
            "dwd_adapter": "",
            "sampler": "euler",
            "steps": 4,
            "cfg": 1.0,
            "shift": "12/3",
            "knots": "",
            "spark_mode": "on",
            "spark_tau": None,
            "spark_warmup": None,
            "spark_min_rows": None,
            "step_cache": "off",
            "step_cache_thresh": 0.15,
            "window_mode": "auto",
            "aspect": "16:9",
            "mp": "0.98",
            "seconds": 5,
        },
    },
    {
        "id": "builtin_pika6",
        "name": "Pika Flex 6步极速 (抽卡 / 图生)",
        "short_name": "Pika Flex 6步",
        "short_sub": "抽卡 / 图生极速",
        "builtin": True,
        "badge": "极速",
        "source": "builtin",
        "schema_version": 2,
        "target_task": "video",
        "recommended_vram_gb": 12,
        "scene_tags": ["pika", "6step", "lcm"],
        "slots": {
            "base": {"target_task": "video", "submode": "standard", "prefer_role": "auto_submode", "checkpoint": "auto", "dit_quant": "auto"},
            "sampling": {"preset": "pika6", "sampler": "lcm", "steps": 0, "cfg": 1.0, "shift": "", "knots": "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0", "spark_mode": "on", "step_cache": "off"},
            "loras": {"primary": "auto_pika", "primary_strength": 1.0, "secondary": "", "secondary_strength": 0.8, "extra": []},
            "upscale": {"latent": "off", "pixel": "off"},
            "hardware": {"vram_policy": "auto", "refiner_residency": "auto", "video_codec": "auto", "audio_mode": "generate", "metadata_mode": "embed"},
            "bonus": {},
        },
        "desc": "6 步 LCM 蒸馏曲线（CFG=1.0，关 TeaCache），适合快速抽分镜构图、图生视频与 Ref2VA 多参极速预览。",
        "params": {
            "prefer_role": "auto_submode",
            "lora": "auto_pika",
            "lora_strength": 1.0,
            "dwd_adapter": "",
            "sampler": "lcm",
            "steps": 0,
            "cfg": 1.0,
            "shift": "",
            "knots": "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0",
            "spark_mode": "on",
            "spark_tau": None,
            "spark_warmup": None,
            "spark_min_rows": None,
            "step_cache": "off",
            "step_cache_thresh": 0.15,
            "window_mode": "auto",
            "aspect": "16:9",
            "mp": "0.98",
            "seconds": 5,
        },
    },
    {
        "id": "builtin_czx15",
        "name": "CZX 15步渐进流 (电影级画质)",
        "short_name": "CZX 15步",
        "short_sub": "无LoRA 电影质感",
        "builtin": True,
        "badge": "口碑",
        "source": "builtin",
        "schema_version": 2,
        "target_task": "video",
        "recommended_vram_gb": 24,
        "scene_tags": ["czx15", "15step", "cinema"],
        "slots": {
            "base": {"target_task": "video", "submode": "fl2va", "prefer_role": "fl2va", "checkpoint": "auto", "dit_quant": "auto"},
            "sampling": {"preset": "czx15", "sampler": "euler", "steps": 15, "cfg": 1.0, "shift": "", "knots": "1,0.99,0.975,0.95,0.915,0.87,0.81,0.735,0.645,0.545,0.435,0.325,0.22,0.13,0.055,0", "spark_mode": "on", "spark_tau": 1.3, "spark_warmup": 0.2, "spark_min_rows": 12288, "step_cache": "off"},
            "loras": {"primary": "none", "primary_strength": 1.0, "secondary": "", "secondary_strength": 0.8, "extra": []},
            "upscale": {"latent": "off", "pixel": "off"},
            "hardware": {"vram_policy": "auto", "refiner_residency": "auto", "video_codec": "auto", "audio_mode": "generate", "metadata_mode": "embed"},
            "bonus": {},
        },
        "desc": "免 LoRA 原生 FL2VA 15 步渐进 Sigma 曲线 + Spark 保护，光影与镜头质感极强；推荐 0.5MP 或搭配 NVFP4 / 自动滑窗。",
        "params": {
            "prefer_role": "fl2va",
            "lora": "none",
            "lora_strength": 1.0,
            "dwd_adapter": "",
            "sampler": "euler",
            "steps": 15,
            "cfg": 1.0,
            "shift": "",
            "knots": "1,0.99,0.975,0.95,0.915,0.87,0.81,0.735,0.645,0.545,0.435,0.325,0.22,0.13,0.055,0",
            "spark_mode": "on",
            "spark_tau": 1.3,
            "spark_warmup": 0.2,
            "spark_min_rows": 12288,
            "step_cache": "off",
            "step_cache_thresh": 0.15,
            "window_mode": "auto",
            "aspect": "16:9",
            "mp": "0.5",
            "seconds": 15,
        },
    },
    {
        "id": "builtin_native25_tea",
        "name": "原生 25步全质量 + TeaCache",
        "short_name": "原生 25步",
        "short_sub": "TeaCache 满血",
        "builtin": True,
        "badge": "满血",
        "source": "builtin",
        "schema_version": 2,
        "target_task": "video",
        "recommended_vram_gb": 24,
        "scene_tags": ["native25", "teacache", "quality"],
        "slots": {
            "base": {"target_task": "video", "submode": "fl2va", "prefer_role": "fl2va", "checkpoint": "auto", "dit_quant": "auto"},
            "sampling": {"preset": "native25", "sampler": "euler", "steps": 25, "cfg": 1.0, "shift": "", "knots": "", "spark_mode": "on", "step_cache": "tea"},
            "loras": {"primary": "none", "primary_strength": 1.0, "secondary": "", "secondary_strength": 0.8, "extra": []},
            "upscale": {"latent": "off", "pixel": "off"},
            "hardware": {"vram_policy": "auto", "refiner_residency": "auto", "video_codec": "auto", "audio_mode": "generate", "metadata_mode": "embed"},
            "bonus": {},
        },
        "desc": "不挂加速 LoRA 的原生 25 步 Euler + TeaCache，支持开启 CFG>1 与负向提示词（开 CFG 时需单次直出不切窗）。",
        "params": {
            "prefer_role": "fl2va",
            "lora": "none",
            "lora_strength": 1.0,
            "dwd_adapter": "",
            "sampler": "euler",
            "steps": 25,
            "cfg": 1.0,
            "shift": "",
            "knots": "",
            "spark_mode": "on",
            "spark_tau": None,
            "spark_warmup": None,
            "spark_min_rows": None,
            "step_cache": "tea",
            "step_cache_thresh": 0.15,
            "window_mode": "auto",
            "aspect": "16:9",
            "mp": "0.98",
            "seconds": 5,
        },
    },
    {
        "id": "builtin_pih3_dwd",
        "name": "pi-H3 4步 DWD (免解码秒出)",
        "short_name": "pi-H3 4步",
        "short_sub": "DWD 免解码秒出",
        "builtin": True,
        "badge": "4步",
        "source": "builtin",
        "schema_version": 2,
        "target_task": "video",
        "recommended_vram_gb": 12,
        "scene_tags": ["pih3", "dwd", "4step"],
        "slots": {
            "base": {"target_task": "video", "submode": "fl2va", "prefer_role": "fl2va", "prefer_precision": "int8", "checkpoint": "auto", "dit_quant": "int8"},
            "sampling": {"preset": "pih3_dwd", "sampler": "piflow", "steps": 4, "cfg": 1.0, "shift": "", "knots": "", "dwd_adapter": "auto_pih3", "spark_mode": "on", "step_cache": "off"},
            "loras": {"primary": "none", "primary_strength": 1.0, "secondary": "", "secondary_strength": 0.8, "extra": []},
            "upscale": {"latent": "off", "pixel": "off"},
            "hardware": {"vram_policy": "auto", "refiner_residency": "auto", "video_codec": "auto", "audio_mode": "generate", "metadata_mode": "embed"},
            "bonus": {},
        },
        "desc": "FL2VA INT8 + pi-H3 1.5 4步 DWD + piflow，绕过 3D Video VAE 直接出片（需单次直出、禁挂其它 LoRA、仅支持 INT8 底座）。",
        "params": {
            "prefer_role": "fl2va",
            "prefer_precision": "int8",
            "lora": "none",
            "lora_strength": 1.0,
            "dwd_adapter": "auto_pih3",
            "sampler": "piflow",
            "steps": 4,
            "cfg": 1.0,
            "shift": "",
            "knots": "",
            "spark_mode": "on",
            "spark_tau": None,
            "spark_warmup": None,
            "spark_min_rows": None,
            "step_cache": "off",
            "step_cache_thresh": 0.15,
            "window_mode": "off",
            "aspect": "16:9",
            "mp": "0.98",
            "seconds": 5,
        },
    },
    {
        "id": "builtin_reframe_outpaint",
        "name": "ReFrame 6步 AI 扩画幅 (16:9⇄9:16)",
        "short_name": "ReFrame 扩画幅",
        "short_sub": "16:9⇄9:16 6步补边",
        "builtin": True,
        "badge": "扩画幅",
        "source": "builtin",
        "schema_version": 2,
        "target_task": "video",
        "category": "modes",
        "recommended_vram_gb": 16,
        "required_models": ["lora_reframe_h3_v1", "lora_pika_ref2va_6step"],
        "scene_tags": ["reframe", "outpaint", "6step", "ref2va"],
        "slots": {
            "base": {"target_task": "video", "submode": "inpaint", "reframe_mode": "outpaint", "prefer_role": "ref2va", "checkpoint": "auto", "dit_quant": "auto", "aspect": "16:9", "mp": "0.98", "seconds": 5},
            "sampling": {"preset": "custom", "sampler": "res_multistep", "steps": 0, "cfg": 1.0, "shift": "", "knots": "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0", "spark_mode": "on", "step_cache": "off", "window_mode": "off"},
            "loras": {"primary": "ReFrameVideo-H3-LoRA-v1.safetensors", "primary_strength": 1.0, "secondary": "pika_h3_flex_ref2va_v1_bf16.safetensors", "secondary_strength": 1.0, "extra": []},
            "upscale": {"latent": "off", "pixel": "relayvsr", "pixel_enabled": False},
            "hardware": {"vram_policy": "auto", "refiner_residency": "auto", "video_codec": "auto", "audio_mode": "forced", "metadata_mode": "embed"},
            "bonus": {"inpaint": True},
        },
        "desc": "原生 FFmpeg + tela 6步 AI 视频扩画幅（16:9⇄9:16/1:1/21:9/4:3/3:4），无损保留原音轨；真人写实/稳机位慢推摇效果最佳。",
        "params": {
            "prefer_role": "ref2va",
            "video_submode": "inpaint",
            "reframe_mode": "outpaint",
            "lora": "ReFrameVideo-H3-LoRA-v1.safetensors",
            "lora_strength": 1.0,
            "lora2": "pika_h3_flex_ref2va_v1_bf16.safetensors",
            "lora2_strength": 1.0,
            "lora_mode": "branch",
            "sampler": "res_multistep",
            "steps": 0,
            "cfg": 1.0,
            "shift": "",
            "knots": "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0",
            "denoise": 1.0,
            "diff_diffusion": "off",
            "spark_mode": "on",
            "step_cache": "off",
            "window_mode": "off",
            "audio_mode": "forced",
            "aspect": "16:9",
            "mp": "0.98",
            "seconds": 5,
        },
    },
    {
        "id": "builtin_reframe_erase",
        "name": "ReFrame 6步 局部涂抹救片 (去杂物)",
        "short_name": "ReFrame 去杂物",
        "short_sub": "框选/涂抹去穿帮",
        "builtin": True,
        "badge": "救片",
        "source": "builtin",
        "schema_version": 2,
        "target_task": "video",
        "category": "modes",
        "recommended_vram_gb": 16,
        "required_models": ["lora_reframe_h3_v1", "lora_pika_ref2va_6step"],
        "scene_tags": ["reframe", "erase", "inpaint", "6step", "ref2va"],
        "slots": {
            "base": {"target_task": "video", "submode": "inpaint", "reframe_mode": "erase", "prefer_role": "ref2va", "checkpoint": "auto", "dit_quant": "auto", "aspect": "auto", "mp": "0.98", "seconds": 5},
            "sampling": {"preset": "custom", "sampler": "res_multistep", "steps": 0, "cfg": 1.0, "shift": "", "knots": "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0", "spark_mode": "on", "step_cache": "off", "window_mode": "off"},
            "loras": {"primary": "ReFrameVideo-H3-LoRA-v1.safetensors", "primary_strength": 1.0, "secondary": "pika_h3_flex_ref2va_v1_bf16.safetensors", "secondary_strength": 1.0, "extra": []},
            "upscale": {"latent": "off", "pixel": "relayvsr", "pixel_enabled": False},
            "hardware": {"vram_policy": "auto", "refiner_residency": "auto", "video_codec": "auto", "audio_mode": "forced", "metadata_mode": "embed"},
            "bonus": {"inpaint": True},
        },
        "desc": "框选/涂抹穿帮杂物并自动矩形块化，配合 24px 缓冲带与无损遮罩干净救片；真人写实/稳机位效果最佳。",
        "params": {
            "prefer_role": "ref2va",
            "video_submode": "inpaint",
            "reframe_mode": "erase",
            "lora": "ReFrameVideo-H3-LoRA-v1.safetensors",
            "lora_strength": 1.0,
            "lora2": "pika_h3_flex_ref2va_v1_bf16.safetensors",
            "lora2_strength": 1.0,
            "lora_mode": "branch",
            "sampler": "res_multistep",
            "steps": 0,
            "cfg": 1.0,
            "shift": "",
            "knots": "1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0",
            "denoise": 1.0,
            "diff_diffusion": "off",
            "spark_mode": "on",
            "step_cache": "off",
            "window_mode": "off",
            "audio_mode": "forced",
            "aspect": "auto",
            "mp": "0.98",
            "seconds": 5,
        },
    },
]

_CONFIG_IO_LOCK = threading.RLock()


def _safe_float(raw: Any, default: float = 0.0) -> float:
    try:
        v = float(raw)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _safe_int(raw: Any, default: int = 0) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def _normalize_vram_policy(raw: Any) -> str:
    val = str(raw or "auto").strip().lower()
    return val if val in ("auto", "quality", "speed", "low_vram") else "auto"


def _normalize_vram_budget_mode(raw: Any) -> str:
    val = str(raw or "recommended").strip().lower()
    return val if val in ("recommended", "low", "high", "custom", "unlimited") else "recommended"


def _normalize_ram_budget_mode(raw: Any) -> str:
    val = str(raw or "auto").strip().lower()
    return val if val in ("auto", "custom") else "auto"


MODEL_DOWNLOAD_SOURCES: tuple[str, ...] = ("auto", "hf_mirror", "huggingface", "modelscope")
MODEL_DOWNLOAD_SOURCE_LABELS: dict[str, str] = {
    "auto": "自动智能（魔搭 → HF-Mirror → HF 官方）",
    "hf_mirror": "HF-Mirror 国内镜像",
    "huggingface": "HuggingFace 官方直连",
    "modelscope": "ModelScope 魔搭直连",
}


MODEL_DOWNLOAD_PROXY_SCHEMES: tuple[str, ...] = ("http", "https", "socks5", "socks5h")


def _validate_model_download_proxy(raw: Any) -> str:
    """Validates and normalizes an optional HTTP/HTTPS/SOCKS5/SOCKS5h proxy URL.

    Returns empty string when blank. Raises ValueError on unsupported scheme or malformed URL.
    """
    val = str(raw or "").strip()
    if not val:
        return ""
    if any(ch.isspace() or ord(ch) < 32 for ch in val):
        raise ValueError("代理地址不能包含空格或控制字符")
    parsed = urllib.parse.urlsplit(val)
    scheme = (parsed.scheme or "").lower()
    if scheme not in MODEL_DOWNLOAD_PROXY_SCHEMES:
        raise ValueError("代理协议仅支持 http://、https://、socks5:// 或 socks5h://")
    if not parsed.hostname:
        raise ValueError("代理地址缺少主机名或 IP（示例：socks5://127.0.0.1:1080）")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("代理端口无效，请输入 1-65535 之间的数字") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("代理端口必须在 1-65535 之间")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("代理地址格式错误，请勿包含路径或查询参数")
    netloc = parsed.netloc
    return f"{scheme}://{netloc}"


def _normalize_model_download_proxy(raw: Any) -> str:
    try:
        return _validate_model_download_proxy(raw)
    except ValueError:
        return ""


def _mask_proxy_url(proxy_url: str) -> str:
    """Masks embedded password credentials before writing proxy URLs into logs."""
    val = str(proxy_url or "").strip()
    if not val:
        return ""
    try:
        parsed = urllib.parse.urlsplit(val)
        if parsed.password is None:
            return val
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port_part = f":{parsed.port}" if parsed.port is not None else ""
        user_part = urllib.parse.quote(parsed.username or "", safe="")
        return f"{parsed.scheme}://{user_part}:***@{host}{port_part}"
    except Exception:
        return val


def _proxy_env_vars(proxy_url: str) -> dict[str, str]:
    """Builds subprocess proxy environment variables for FastDL and SDK fallbacks."""
    clean = _normalize_model_download_proxy(proxy_url)
    if not clean:
        return {}
    return {
        "TELA_DL_PROXY": clean,
        "HTTP_PROXY": clean,
        "HTTPS_PROXY": clean,
        "ALL_PROXY": clean,
        "http_proxy": clean,
        "https_proxy": clean,
        "all_proxy": clean,
    }


def _normalize_model_download_source(raw: Any) -> str:
    val = str(raw or "auto").strip().lower()
    return val if val in MODEL_DOWNLOAD_SOURCES else "auto"


def _resolve_comfy_models_dir(raw_path: str) -> Path:
    p = Path(raw_path.strip().strip('"'))
    if (p / "diffusion_models").is_dir() or (p / "vae").is_dir() or p.name.lower() == "models":
        return p
    if (p / "models").is_dir():
        return p / "models"
    if (p / "ComfyUI" / "models").is_dir():
        return p / "ComfyUI" / "models"
    return p


def _normalize_extra_models_dirs(raw_dirs: Any, primary_models_dir: str = "") -> list[str]:
    """Normalizes configured additional read-only model root paths, deduplicated against primary."""
    if not isinstance(raw_dirs, list):
        return []
    norm_key_fn = app_attr("_norm_model_dir_key", _norm_model_dir_key)
    resolve_comfy_fn = app_attr("_resolve_comfy_models_dir", _resolve_comfy_models_dir)
    prim_key = norm_key_fn(primary_models_dir) if (primary_models_dir or "").strip() else ""
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_dirs:
        s = str(item or "").strip().strip('"').strip()
        if not s:
            continue
        p = Path(s)
        if p.is_dir():
            p = resolve_comfy_fn(str(p))
        clean = str(p)
        k = norm_key_fn(clean)
        if not k or k == prim_key or k in seen:
            continue
        seen.add(k)
        out.append(clean)
    return out


def _normalize_text_quant(raw: str) -> str:
    val = (raw or "auto").strip().lower()
    return val if val in ("auto", "int8", "int4", "w4a8", "w4a16", "nvfp4", "nvfp4a8", "bf16") else "auto"


def _normalize_preview_mode(raw: Any) -> str:
    val = str(raw or "auto").strip().lower()
    return val if val in ("auto", "taeh3_12", "taeh3_24", "linear", "off") else "auto"


def _normalize_gpu_limit(raw: Any) -> int:
    try:
        val = int(raw or 0)
    except (TypeError, ValueError):
        return 0
    if val <= 0:
        return 0
    return max(10, min(100, val))


_VALID_VIDEO_CODECS: tuple[str, ...] = ("libx264", "auto", "h264_nvenc")
_VALID_VIDEO_PRESETS: tuple[str, ...] = (
    "",
    "p1",
    "p2",
    "p3",
    "p4",
    "p5",
    "p6",
    "p7",
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
    "placebo",
)


def _normalize_video_codec(raw: Any) -> str:
    val = str(raw or "libx264").strip().lower()
    return val if val in _VALID_VIDEO_CODECS else "libx264"


def _normalize_video_preset(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    return val if val in _VALID_VIDEO_PRESETS else ""


DEFAULT_CONFIG: dict[str, Any] = {
    "onboarding_done": False,
    "user_mode": "",
    "user_ui_mode": "beginner",  # beginner | pro
    "models_dir": "",
    "tela_bin_dir": "",
    "tela_serve_enabled": False,
    "tela_serve_port": 8765,
    "tela_serve_idle_unload": 300,
    "tela_serve_api_key": "",
    "extra_models_dirs": [],
    "gpu_device": 0,
    "vram_policy": "auto",  # auto | quality | speed | low_vram
    "vram_budget_mode": "recommended",  # recommended | low | high | custom | unlimited
    "vram_budget_custom_gb": 0.0,
    "ram_budget_mode": "auto",  # auto | custom
    "ram_budget_custom_gb": 0.0,
    "spill_dir": "",
    "text_quant": "auto",  # auto | int8 | int4 | w4a8 | w4a16 | nvfp4 | nvfp4a8 | bf16
    "text_int4": False,  # Legacy compat synced with text_quant == "int4"
    "preview_mode": "auto",  # auto | taeh3_12 | taeh3_24 | linear | off
    "gpu_limit": 0,  # 0=off, or 10..100 for --gpu-limit <N>%
    "video_codec": "libx264",  # libx264 | auto | h264_nvenc
    "video_preset": "",  # "" | p1..p7 | ultrafast..placebo
    "comfyui_fallback": True,  # Read-only $COMFYUI_MODELS fallback discovery
    "llm_provider": "api",  # api | local_agent
    "llm_local_agent": "auto",  # auto | antigravity | zcode | workbuddy | doubao | dsh | gemini | qwen | opencode | ollama | lmstudio | claude | codex | openclaw
    "llm_local_agent_model": "",
    "llm_api_base": "",
    "llm_api_key": "",
    "llm_model": "deepseek-chat",
    "llm_auto_analyze": True,
    "llm_auto_unload": False,
    "llm_system_prompt_video": "",
    "llm_system_prompt_image": "",
    "auto_check_update": True,
    "update_mirror": "",
    "model_download_source": "auto",  # auto | hf_mirror | huggingface | modelscope
    "model_download_proxy": "",  # "" | http://... | https://... | socks5://... | socks5h://...
    "skipped_update_version": "",
    "mcp_lan_enabled": False,
    "mcp_lan_port": DEFAULT_MCP_PORT,
    "mcp_lan_token": "",
    "expert_override_default": False,
    "queue_notify_desktop": False,
    "queue_notify_sound": True,
    "preflight_warn_popup": False,
}


def load_config() -> dict[str, Any]:
    os_mod = app_attr("os", os)
    cfg_file = app_attr("CONFIG_FILE", DEFAULT_CONTEXT.CONFIG_FILE)
    io_lock = app_attr("_CONFIG_IO_LOCK", _CONFIG_IO_LOCK)
    read_text_fn = app_attr("_read_text_utf8_or_gbk", _read_text_utf8_or_gbk)
    default_mcp_port = app_attr("DEFAULT_MCP_PORT", DEFAULT_MCP_PORT)

    default_models = os_mod.environ.get("TELA_MODELS") or os_mod.environ.get("H3_MODELS") or ""
    cfg: dict[str, Any] = {
        **DEFAULT_CONFIG,
        "models_dir": default_models,
        "extra_models_dirs": [],
        "mcp_lan_port": default_mcp_port,
    }
    with io_lock:
        if cfg_file.is_file():
            try:
                saved = json.loads(read_text_fn(cfg_file))
                if isinstance(saved, dict):
                    cfg.update(saved)
                    if "text_quant" not in saved and saved.get("text_int4"):
                        cfg["text_quant"] = "int4"
            except Exception:
                pass
    cfg["user_ui_mode"] = "pro" if str(cfg.get("user_ui_mode") or "").strip().lower() == "pro" else "beginner"
    cfg["gpu_device"] = max(0, _safe_int(cfg.get("gpu_device"), 0))
    cfg["vram_policy"] = _normalize_vram_policy(cfg.get("vram_policy"))
    cfg["vram_budget_mode"] = _normalize_vram_budget_mode(cfg.get("vram_budget_mode"))
    cfg["vram_budget_custom_gb"] = max(0.0, round(_safe_float(cfg.get("vram_budget_custom_gb"), 0.0), 1))
    cfg["ram_budget_mode"] = _normalize_ram_budget_mode(cfg.get("ram_budget_mode"))
    cfg["ram_budget_custom_gb"] = max(0.0, round(_safe_float(cfg.get("ram_budget_custom_gb"), 0.0), 1))
    cfg["spill_dir"] = str(cfg.get("spill_dir") or "").strip()
    cfg["tela_bin_dir"] = str(cfg.get("tela_bin_dir") or "").strip().strip('"')
    cfg["tela_serve_enabled"] = bool(cfg.get("tela_serve_enabled", False))
    serve_port_v = _safe_int(cfg.get("tela_serve_port"), 8765)
    cfg["tela_serve_port"] = serve_port_v if 1024 <= serve_port_v <= 65535 else 8765
    cfg["tela_serve_idle_unload"] = max(0, min(86400, _safe_int(cfg.get("tela_serve_idle_unload"), 300)))
    cfg["tela_serve_api_key"] = str(cfg.get("tela_serve_api_key") or "").strip()
    cfg["text_quant"] = app_attr("_normalize_text_quant", _normalize_text_quant)(str(cfg.get("text_quant") or "auto"))
    cfg["text_int4"] = cfg["text_quant"] == "int4"
    cfg["preview_mode"] = app_attr("_normalize_preview_mode", _normalize_preview_mode)(cfg.get("preview_mode"))
    cfg["gpu_limit"] = app_attr("_normalize_gpu_limit", _normalize_gpu_limit)(cfg.get("gpu_limit"))
    cfg["video_codec"] = app_attr("_normalize_video_codec", _normalize_video_codec)(cfg.get("video_codec"))
    cfg["video_preset"] = app_attr("_normalize_video_preset", _normalize_video_preset)(cfg.get("video_preset"))
    cfg["comfyui_fallback"] = bool(cfg.get("comfyui_fallback", True))
    cfg["llm_provider"] = "local_agent" if str(cfg.get("llm_provider") or "").strip().lower() == "local_agent" else "api"
    cfg["llm_local_agent"] = str(cfg.get("llm_local_agent") or "auto").strip().lower() or "auto"
    cfg["llm_local_agent_model"] = str(cfg.get("llm_local_agent_model") or "").strip()
    cfg["llm_system_prompt_video"] = str(cfg.get("llm_system_prompt_video") or "").strip()[:8000]
    cfg["llm_system_prompt_image"] = str(cfg.get("llm_system_prompt_image") or "").strip()[:8000]
    cfg["extra_models_dirs"] = app_attr("_normalize_extra_models_dirs", _normalize_extra_models_dirs)(
        cfg.get("extra_models_dirs"), str(cfg.get("models_dir") or "")
    )
    cfg["model_download_source"] = app_attr("_normalize_model_download_source", _normalize_model_download_source)(
        cfg.get("model_download_source")
    )
    cfg["model_download_proxy"] = app_attr("_normalize_model_download_proxy", _normalize_model_download_proxy)(
        cfg.get("model_download_proxy")
    )
    cfg["expert_override_default"] = bool(cfg.get("expert_override_default", False))
    cfg["queue_notify_desktop"] = bool(cfg.get("queue_notify_desktop", False))
    cfg["queue_notify_sound"] = bool(cfg.get("queue_notify_sound", True))
    cfg["preflight_warn_popup"] = bool(cfg.get("preflight_warn_popup", False))
    port_v = _safe_int(cfg.get("mcp_lan_port"), default_mcp_port)
    cfg["mcp_lan_port"] = port_v if 1024 <= port_v <= 65535 else default_mcp_port
    return cfg


def _tela_runtime_env(cfg: dict[str, Any]) -> dict[str, str]:
    """Builds subprocess environment variables for tela CLI calls respecting ComfyUI fallback preference."""
    env: dict[str, str] = {
        "TELA_PREVIEW_PROTO": "ansi",
        "TERM": "xterm-256color",
        "NO_COLOR": "",
        "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
    }
    models_dir_env = str(cfg.get("models_dir") or "").strip() if isinstance(cfg, dict) else ""
    if models_dir_env:
        short_fn = app_attr("_win_short_path", None)
        if short_fn is None:
            from studio.core.hardware_doctor import _win_short_path as short_fn
        # TELA_MODELS pins the primary search root WITHOUT disabling the read-only
        # ComfyUI fallback (unlike passing `--models`, which short-circuits discovery).
        env["TELA_MODELS"] = short_fn(models_dir_env) or models_dir_env
    if not bool(cfg.get("comfyui_fallback", True)):
        env["COMFYUI_MODELS"] = "off"
    return env


def _norm_model_dir_key(raw: str) -> str:
    os_mod = app_attr("os", os)
    try:
        return os_mod.path.normcase(str(Path(raw).resolve()))
    except OSError:
        return os_mod.path.normcase(str(raw or ""))


def _fallback_model_roots(cfg: dict[str, Any], doc: dict[str, Any] | None = None) -> list[Path]:
    """Extracts user-configured extra model roots plus verified ComfyUI fallback roots."""
    if not isinstance(cfg, dict):
        cfg = {}
    norm_key_fn = app_attr("_norm_model_dir_key", _norm_model_dir_key)
    norm_extra_fn = app_attr("_normalize_extra_models_dirs", _normalize_extra_models_dirs)
    own_dir_key = norm_key_fn(str(cfg.get("models_dir") or ""))
    out: list[Path] = []
    seen: set[str] = set()

    def _add_root(raw_p: str) -> None:
        s = str(raw_p or "").strip()
        if not s:
            return
        p = Path(s)
        if not p.is_dir():
            return
        k = norm_key_fn(s)
        if not k or (own_dir_key and k == own_dir_key) or k in seen:
            return
        seen.add(k)
        out.append(p)

    for extra_p in norm_extra_fn(cfg.get("extra_models_dirs"), str(cfg.get("models_dir") or "")):
        _add_root(extra_p)

    if bool(cfg.get("comfyui_fallback", True)) and isinstance(doc, dict):
        for item in doc.get("models_roots") or []:
            if not isinstance(item, dict):
                continue
            if not item.get("exists") or str(item.get("source") or "").lower() in ("tela", "explicit"):
                continue
            _add_root(str(item.get("path") or ""))
    return out


def _atomic_write_json(path: Path, payload: Any) -> None:
    os_mod = app_attr("os", os)
    io_lock = app_attr("_CONFIG_IO_LOCK", _CONFIG_IO_LOCK)
    tmp = path.with_name(f"{path.name}.{os_mod.getpid()}.{threading.get_ident()}.tmp")
    with io_lock:
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)


def save_config(cfg: dict[str, Any]) -> None:
    cfg_file = app_attr("CONFIG_FILE", DEFAULT_CONTEXT.CONFIG_FILE)
    if isinstance(cfg, dict):
        if "vram_budget_mode" in cfg:
            cfg["vram_budget_mode"] = _normalize_vram_budget_mode(cfg.get("vram_budget_mode"))
        if "video_codec" in cfg:
            cfg["video_codec"] = _normalize_video_codec(cfg.get("video_codec"))
        if "video_preset" in cfg:
            cfg["video_preset"] = _normalize_video_preset(cfg.get("video_preset"))
    app_attr("_atomic_write_json", _atomic_write_json)(cfg_file, cfg)


def load_user_recipes() -> list[dict[str, Any]]:
    recipes_file = app_attr("RECIPES_FILE", DEFAULT_CONTEXT.RECIPES_FILE)
    read_text_fn = app_attr("_read_text_utf8_or_gbk", _read_text_utf8_or_gbk)
    if not recipes_file.is_file():
        return []
    try:
        data = json.loads(read_text_fn(recipes_file))
        if isinstance(data, list):
            return [r for r in data if isinstance(r, dict) and r.get("id") and r.get("name")]
    except Exception:
        pass
    return []


def save_user_recipes(recipes: list[dict[str, Any]]) -> None:
    recipes_file = app_attr("RECIPES_FILE", DEFAULT_CONTEXT.RECIPES_FILE)
    app_attr("_atomic_write_json", _atomic_write_json)(recipes_file, recipes)


_SESSION_PROMPTS_LOCK = threading.Lock()
_SESSION_PROMPTS: list[dict[str, Any]] = []
_VALID_PROMPT_KINDS = ("video", "swap", "image")
_MAX_SESSION_PROMPTS_PER_KIND = 20
_MAX_SAVED_PROMPTS = 120


def _prompt_short_title(text: str, max_len: int = 34) -> str:
    first = " ".join((text or "").strip().splitlines()[0].split()) if (text or "").strip() else ""
    if len(first) <= max_len:
        return first
    return first[: max_len - 1].rstrip() + "…"


def load_saved_prompts() -> list[dict[str, Any]]:
    prompts_file = app_attr("PROMPTS_FILE", DEFAULT_CONTEXT.PROMPTS_FILE)
    read_text_fn = app_attr("_read_text_utf8_or_gbk", _read_text_utf8_or_gbk)
    valid_kinds = app_attr("_VALID_PROMPT_KINDS", _VALID_PROMPT_KINDS)
    if not prompts_file.is_file():
        return []
    try:
        data = json.loads(read_text_fn(prompts_file))
        if isinstance(data, list):
            return [
                p
                for p in data
                if isinstance(p, dict)
                and p.get("id")
                and p.get("kind") in valid_kinds
                and isinstance(p.get("text"), str)
                and p["text"].strip()
            ]
    except Exception:
        pass
    return []


def save_saved_prompts(items: list[dict[str, Any]]) -> None:
    prompts_file = app_attr("PROMPTS_FILE", DEFAULT_CONTEXT.PROMPTS_FILE)
    max_saved = app_attr("_MAX_SAVED_PROMPTS", _MAX_SAVED_PROMPTS)
    app_attr("_atomic_write_json", _atomic_write_json)(prompts_file, items[:max_saved])


def record_session_prompt(kind: str, text: str) -> dict[str, Any] | None:
    k = (kind or "").strip().lower()
    cleaned = (text or "").strip()
    valid_kinds = app_attr("_VALID_PROMPT_KINDS", _VALID_PROMPT_KINDS)
    if k not in valid_kinds or len(cleaned) < 2:
        return None
    now_str = datetime.datetime.now().strftime("%H:%M:%S")
    now_ts = time.monotonic()
    prompts = app_attr("_SESSION_PROMPTS", _SESSION_PROMPTS)
    lock = app_attr("_SESSION_PROMPTS_LOCK", _SESSION_PROMPTS_LOCK)
    max_per_kind = app_attr("_MAX_SESSION_PROMPTS_PER_KIND", _MAX_SESSION_PROMPTS_PER_KIND)
    short_title_fn = app_attr("_prompt_short_title", _prompt_short_title)
    with lock:
        # Deduplicate identical prompt for the same kind (bump to top)
        for idx, item in enumerate(prompts):
            if item["kind"] == k and item["text"] == cleaned:
                item["time_str"] = now_str
                item["_ts"] = now_ts
                prompts.insert(0, prompts.pop(idx))
                return {key: val for key, val in item.items() if not key.startswith("_")}
        # If the newest entry for the same kind was typed <45s ago and one is a direct edit/prefix of the other, update in-place
        for idx, item in enumerate(prompts):
            if item["kind"] == k:
                prev = item["text"]
                if (now_ts - float(item.get("_ts") or 0.0)) < 45.0 and (
                    cleaned.startswith(prev) or prev.startswith(cleaned)
                ):
                    item["text"] = cleaned
                    item["title"] = short_title_fn(cleaned)
                    item["time_str"] = now_str
                    item["_ts"] = now_ts
                    prompts.insert(0, prompts.pop(idx))
                    return {key: val for key, val in item.items() if not key.startswith("_")}
                break
        entry: dict[str, Any] = {
            "id": f"tmp_{uuid.uuid4().hex[:10]}",
            "kind": k,
            "title": short_title_fn(cleaned),
            "text": cleaned,
            "time_str": now_str,
            "_ts": now_ts,
        }
        prompts.insert(0, entry)
        # Trim per kind
        kept: list[dict[str, Any]] = []
        counts: dict[str, int] = {}
        for item in prompts:
            ik = item["kind"]
            counts[ik] = counts.get(ik, 0) + 1
            if counts[ik] <= max_per_kind:
                kept.append(item)
        prompts[:] = kept
        return {key: val for key, val in entry.items() if not key.startswith("_")}


def delete_session_prompt(prompt_id: str) -> None:
    prompts = app_attr("_SESSION_PROMPTS", _SESSION_PROMPTS)
    lock = app_attr("_SESSION_PROMPTS_LOCK", _SESSION_PROMPTS_LOCK)
    with lock:
        prompts[:] = [p for p in prompts if p.get("id") != prompt_id]


def list_prompts_payload(kind: str = "") -> dict[str, list[dict[str, Any]]]:
    want = (kind or "").strip().lower()
    prompts = app_attr("_SESSION_PROMPTS", _SESSION_PROMPTS)
    lock = app_attr("_SESSION_PROMPTS_LOCK", _SESSION_PROMPTS_LOCK)
    load_saved_fn = app_attr("load_saved_prompts", load_saved_prompts)
    with lock:
        temps = [
            {k: v for k, v in item.items() if not k.startswith("_")}
            for item in prompts
            if not want or item["kind"] == want
        ]
    saved = [
        item
        for item in load_saved_fn()
        if not want or item["kind"] == want
    ]
    return {"temp": temps, "saved": saved}


__all__ = [
    "BUILTIN_RECIPES",
    "DEFAULT_CONFIG",
    "MODEL_DOWNLOAD_PROXY_SCHEMES",
    "MODEL_DOWNLOAD_SOURCES",
    "MODEL_DOWNLOAD_SOURCE_LABELS",
    "_CONFIG_IO_LOCK",
    "_MAX_SAVED_PROMPTS",
    "_MAX_SESSION_PROMPTS_PER_KIND",
    "_SESSION_PROMPTS",
    "_SESSION_PROMPTS_LOCK",
    "_VALID_PROMPT_KINDS",
    "_atomic_write_json",
    "_fallback_model_roots",
    "_mask_proxy_url",
    "_norm_model_dir_key",
    "_normalize_extra_models_dirs",
    "_normalize_gpu_limit",
    "_normalize_model_download_proxy",
    "_normalize_model_download_source",
    "_normalize_preview_mode",
    "_normalize_ram_budget_mode",
    "_normalize_text_quant",
    "_normalize_video_codec",
    "_normalize_video_preset",
    "_normalize_vram_budget_mode",
    "_normalize_vram_policy",
    "_prompt_short_title",
    "_proxy_env_vars",
    "_resolve_comfy_models_dir",
    "_safe_float",
    "_safe_int",
    "_tela_runtime_env",
    "_validate_model_download_proxy",
    "delete_session_prompt",
    "list_prompts_payload",
    "load_config",
    "load_saved_prompts",
    "load_user_recipes",
    "record_session_prompt",
    "save_config",
    "save_saved_prompts",
    "save_user_recipes",
]
