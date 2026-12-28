"""Strata local OpenAI-compatible Vision API client & process lifecycle helper."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse

from PIL import Image, ImageOps
try:
    import pillow_heif  # type: ignore[import-not-found]
    pillow_heif.register_heif_opener()
except Exception:
    pass
import requests

from .config import AppConfig


EN_MARKER = "===H3_PROMPT_EN==="
ZH_MARKER = "===TRANSLATION_ZH==="

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)
_IDEA_MARKER_RE = re.compile(r"===\s*IDEA[_\s-]*(\d+)\s*===", re.IGNORECASE)
_ACTION_MARKER_RE = re.compile(r"===\s*ACTION[_\s-]*(\d+)\s*===", re.IGNORECASE)
_DIALOGUE_MARKER_RE = re.compile(r"===\s*DIALOGUE[_\s-]*(\d+)\s*===", re.IGNORECASE)
_EN_MARKER_RE = re.compile(
    r"===\s*(?:H3_PROMPT_EN|PROMPT_EN|ENGLISH(?:_PROMPT)?|EN)\s*===",
    re.IGNORECASE,
)
_ZH_MARKER_RE = re.compile(
    r"===\s*(?:TRANSLATION_ZH|H3_PROMPT_ZH|PROMPT_ZH|CHINESE(?:_TRANSLATION)?|ZH)\s*===",
    re.IGNORECASE,
)
_RESIDUAL_MARKER_RE = re.compile(r"===\s*[A-Z0-9_\- ]{2,32}\s*===", re.IGNORECASE)
_DIALOGUE_TAG_RE = re.compile(r"<d>.*?</d>", re.DOTALL | re.IGNORECASE)
_QUOTED_TEXT_RE = re.compile(r'"[^"\n]*"')
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

REQUIRED_H3_SECTIONS: tuple[str, ...] = (
    "integrated_multimodal_description:",
    "overall_soundscape:",
    "non_diegetic_music:",
)


class StrataError(RuntimeError):
    """Raised when Strata service is unreachable or returns an invalid response."""


@dataclass
class GenerationResult:
    prompt_en: str
    prompt_zh: str
    raw_response: str
    model: str
    elapsed_sec: float
    finish_reason: str = ""
    warnings: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.warnings is None:
            self.warnings = []


@dataclass
class OptimizationResult:
    ideas: list[str]
    raw_response: str
    model: str
    elapsed_sec: float


@dataclass
class ConstraintSuggestionsResult:
    actions: list[str]
    dialogues: list[str]
    raw_response: str
    model: str
    elapsed_sec: float


def strip_thinking_and_fences(text: str) -> str:
    """Remove <think>...</think> reasoning blocks and outer Markdown code fences."""
    cleaned = (text or "").strip()
    cleaned = _THINK_BLOCK_RE.sub("", cleaned).strip()
    if "<think>" in cleaned.lower():
        cleaned = _UNCLOSED_THINK_RE.sub("", cleaned).strip()
    m = _CODE_FENCE_RE.match(cleaned)
    if m:
        cleaned = m.group(1).strip()
    return cleaned


def _unwrap_fence(section: str) -> str:
    s = (section or "").strip()
    m = _CODE_FENCE_RE.match(s)
    if m:
        return m.group(1).strip()
    return s


def parse_bilingual_output(raw_text: str) -> tuple[str, str]:
    """Extract (prompt_en, prompt_zh) from delimited model output, tolerating marker variants."""
    cleaned = strip_thinking_and_fences(raw_text)
    if not cleaned:
        return "", ""

    en_match = _EN_MARKER_RE.search(cleaned)
    zh_match = _ZH_MARKER_RE.search(cleaned)

    if en_match and zh_match:
        if en_match.start() < zh_match.start():
            en_part = cleaned[en_match.end() : zh_match.start()]
            zh_part = cleaned[zh_match.end() :]
        else:
            zh_part = cleaned[zh_match.end() : en_match.start()]
            en_part = cleaned[en_match.end() :]
        return _unwrap_fence(en_part), _unwrap_fence(zh_part)

    if en_match:
        en_part = cleaned[en_match.end() :]
        return _unwrap_fence(en_part), ""

    if zh_match:
        en_part = cleaned[: zh_match.start()]
        zh_part = cleaned[zh_match.end() :]
        return _unwrap_fence(en_part), _unwrap_fence(zh_part)

    fallback_split = re.split(
        r"\n\s*(?:#{1,3}\s*)?(?:中文对照|中文翻译|Chinese Translation)\s*[:：]?\s*\n",
        cleaned,
        maxsplit=1,
        flags=re.IGNORECASE,
    )
    if len(fallback_split) == 2:
        return _unwrap_fence(fallback_split[0]), _unwrap_fence(fallback_split[1])

    return cleaned, ""


def validate_h3_prompt(prompt_en: str, finish_reason: str = "") -> list[str]:
    """Run MiniMax-H3 I2VA format health checks and return list of warning messages."""
    warnings: list[str] = []
    text = (prompt_en or "").strip()

    if (finish_reason or "").strip().lower() == "length":
        warnings.append("输出达到 max_tokens 上限，可能被截断")

    if not text:
        warnings.append("英文 H3 提示词为空")
        return warnings

    first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if "<Picture 1>" not in first_line or "0.00" not in first_line:
        warnings.append("首行缺少标准 I2VA 首帧对齐行（<Picture 1> / 0.00）")

    lower_text = text.lower()
    missing = [sec for sec in REQUIRED_H3_SECTIONS if sec not in lower_text]
    if missing:
        warnings.append(f"缺少必需段头: {', '.join(missing)}")

    if _RESIDUAL_MARKER_RE.search(text):
        warnings.append("英文区混入残余分隔符标记")

    # Strip dialogue <d>...</d> and quoted on-screen text "..." before checking leaked Chinese prose
    stripped = _DIALOGUE_TAG_RE.sub("", text)
    stripped = _QUOTED_TEXT_RE.sub("", stripped)
    cjk_count = len(_CJK_CHAR_RE.findall(stripped))
    if cjk_count >= 8:
        warnings.append(f"英文区疑似混入中文内容（检测到 {cjk_count} 个汉字）")

    return warnings


def parse_optimized_ideas(raw_text: str, expected_count: int = 1) -> list[str]:
    """Extract 1..N optimized user prompts from Stage-1 vision model output."""
    cleaned = strip_thinking_and_fences(raw_text)
    if not cleaned:
        return []

    matches = list(_IDEA_MARKER_RE.finditer(cleaned))
    if matches:
        ideas: list[str] = []
        for idx, m in enumerate(matches):
            start = m.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(cleaned)
            body = _unwrap_fence(cleaned[start:end])
            if body:
                ideas.append(body)
        if ideas:
            return ideas[: max(1, expected_count)]

    # Fallback when expected_count > 1 and model used "方案 1：" or "1." blocks
    if expected_count > 1:
        parts = re.split(
            r"(?:^|\n)\s*(?:方案\s*\d+\s*[:：]|Idea\s*\d+\s*[:：]|\d+[\.、]\s+)",
            cleaned,
            flags=re.IGNORECASE,
        )
        parts = [_unwrap_fence(p) for p in parts if _unwrap_fence(p)]
        if len(parts) >= 2:
            return parts[:expected_count]

    return [cleaned]


def parse_constraint_candidates(raw_text: str, target: str = "both") -> tuple[list[str], list[str]]:
    """Parse 3-5 action and/or dialogue candidates from model output."""
    cleaned = strip_thinking_and_fences(raw_text)
    if not cleaned:
        return [], []

    tgt = (target or "both").strip().lower()
    all_matches: list[tuple[int, int, str]] = []
    for m in _ACTION_MARKER_RE.finditer(cleaned):
        all_matches.append((m.start(), m.end(), "action"))
    for m in _DIALOGUE_MARKER_RE.finditer(cleaned):
        all_matches.append((m.start(), m.end(), "dialogue"))
    all_matches.sort(key=lambda x: x[0])

    actions: list[str] = []
    dialogues: list[str] = []

    if all_matches:
        for idx, (_, end, kind) in enumerate(all_matches):
            next_start = all_matches[idx + 1][0] if idx + 1 < len(all_matches) else len(cleaned)
            body = _unwrap_fence(cleaned[end:next_start]).strip()
            if not body:
                continue
            if kind == "action":
                actions.append(body)
            else:
                dialogues.append(body)
        return actions[:5], dialogues[:5]

    # Fallback for single-target responses using ===IDEA_N=== or numbered lines
    fallback_items = parse_optimized_ideas(cleaned, expected_count=5)
    if len(fallback_items) == 1 and "\n" in fallback_items[0]:
        lines = [
            re.sub(r"^\s*(?:[-*•]|\d+[\.、\)）])\s*", "", ln).strip()
            for ln in fallback_items[0].splitlines()
            if ln.strip()
        ]
        if len(lines) >= 2:
            fallback_items = lines[:5]

    if tgt == "action":
        return fallback_items[:5], []
    if tgt == "dialogue":
        return [], fallback_items[:5]
    return fallback_items[:5], []


def compose_constraint_suggestion_prompts(
    *,
    target: str = "both",
    count: int = 4,
    existing_action: str = "",
    existing_dialogue: str = "",
    existing_custom: str = "",
    action_system_prompt: str = "",
    dialogue_system_prompt: str = "",
) -> tuple[str, str]:
    """Build (system_prompt, user_text) for generating 3-5 action and/or dialogue candidates."""
    tgt = (target or "both").strip().lower()
    n = max(3, min(5, int(count or 4)))

    default_sys = (
        "你是一位资深 AI 视频分镜导演与台词编剧。"
        "请仔细观察附带的首帧参考图（<Picture 1>），结合人物外貌、姿势、服装、手部、道具与场景氛围，"
        "为用户构思具体、可直接用于视频生成的中文限定提示词候选项。\n"
        "要求：\n"
        "1. 忠于画面已有元素，动作必须具体可见（带施力/幅度/身体或衣物反应），避免空泛形容词。\n"
        "2. 台词必须口语自然、贴合画面情绪与节奏，简短有张力，可附简短语气/情绪提示。\n"
        "3. 每条候选之间必须有明显差异，不要换词重复。\n"
        "4. 严格按指定分隔符输出，不要输出 Markdown 代码块，不要输出额外解释。"
    )

    act_sys = (action_system_prompt or "").strip()
    dlg_sys = (dialogue_system_prompt or "").strip()
    if tgt == "action" and act_sys:
        sys_prompt = act_sys
    elif tgt == "dialogue" and dlg_sys:
        sys_prompt = dlg_sys
    elif tgt == "both" and (act_sys or dlg_sys):
        blocks: list[str] = []
        if act_sys:
            blocks.append(f"【动作限定生成规范】\n{act_sys}")
        if dlg_sys:
            blocks.append(f"【台词限定生成规范】\n{dlg_sys}")
        sys_prompt = "\n\n".join(blocks)
    else:
        sys_prompt = default_sys

    context_parts: list[str] = []
    if existing_action.strip():
        context_parts.append(f"当前已填写的动作参考：{existing_action.strip()}")
    if existing_dialogue.strip():
        context_parts.append(f"当前已填写的台词参考：{existing_dialogue.strip()}")
    if existing_custom.strip():
        context_parts.append(f"其他限定参考：{existing_custom.strip()}")
    ctx = "\n".join(context_parts) if context_parts else "（无额外输入，请完全根据图片内容发挥）"

    if tgt == "action":
        markers = "\n".join(f"===ACTION_{i}===\n（第 {i} 条具体动作方案，1~2 句，30~80 字）" for i in range(1, n + 1))
        user_text = (
            f"请根据附带图片，生成 {n} 个明显不同方向的「动作限定」候选方案。\n\n"
            f"{ctx}\n\n严格按以下格式输出：\n{markers}"
        )
    elif tgt == "dialogue":
        markers = "\n".join(f"===DIALOGUE_{i}===\n（第 {i} 条自然口语台词，附简短语气提示）" for i in range(1, n + 1))
        user_text = (
            f"请根据附带图片，生成 {n} 条明显不同情绪/风格的「台词限定」候选方案。\n\n"
            f"{ctx}\n\n严格按以下格式输出：\n{markers}"
        )
    else:
        a_markers = "\n".join(f"===ACTION_{i}===\n（第 {i} 条具体动作方案，1~2 句，30~80 字）" for i in range(1, n + 1))
        d_markers = "\n".join(f"===DIALOGUE_{i}===\n（第 {i} 条自然口语台词，附简短语气提示）" for i in range(1, n + 1))
        user_text = (
            f"请根据附带图片，同时生成 {n} 个差异化的「动作限定」候选方案和 {n} 条差异化的「台词限定」候选方案。\n\n"
            f"{ctx}\n\n严格按以下格式输出：\n{a_markers}\n{d_markers}"
        )

    return sys_prompt, user_text


def encode_image_data_url(
    image_path: Path,
    *,
    max_side: int = 1280,
    jpeg_quality: int = 88,
) -> str:
    """Load an image, normalize orientation & size, and return a JPEG base64 data URL."""
    with Image.open(image_path) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB",):
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                bg = Image.new("RGB", img.size, (255, 255, 255))
                rgba = img.convert("RGBA")
                bg.paste(rgba, mask=rgba.split()[-1])
                img = bg
            else:
                img = img.convert("RGB")
        w, h = img.size
        longest = max(w, h)
        if max_side > 0 and longest > max_side:
            scale = max_side / float(longest)
            new_size = (max(1, int(round(w * scale))), max(1, int(round(h * scale))))
            img = img.resize(new_size, Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"


def _merge_raw_user_constraints(
    *,
    global_prompt: str,
    custom_prompt: str,
    custom_mode: str = "append",
) -> str:
    g = (global_prompt or "").strip()
    c = (custom_prompt or "").strip()
    mode = (custom_mode or "append").strip().lower()
    if c and mode == "override":
        return c
    if g and c:
        return f"{g}\n\nAdditional image-specific requirements:\n{c}"
    return c or g


def compose_optimizer_instruction(
    *,
    global_prompt: str,
    custom_prompt: str,
    custom_mode: str = "append",
    count: int = 1,
) -> str:
    """Build Stage-1 user message asking AI to optimize/expand the user prompt based on the image."""
    merged = _merge_raw_user_constraints(
        global_prompt=global_prompt,
        custom_prompt=custom_prompt,
        custom_mode=custom_mode,
    )
    n = max(1, min(5, int(count or 1)))
    if not merged:
        merged = "（用户未填写额外限定，请根据画面内容自主构思最自然、有电影张力的动态与声音设计）"

    markers = ", ".join(f"===IDEA_{i}===" for i in range(1, n + 1))
    return (
        f"请仔细观察附带的首帧参考图（<Picture 1>），结合下方用户的原始想法/限定，为这张图片优化并产出 {n} 条"
        f"{'明显差异化的' if n > 1 else ''}中文视频动态与运镜提示词。\n"
        f"严格使用标记 {markers} 分隔输出。\n\n"
        f"用户原始提示词 / 限定条件：\n{merged}"
    )


def compose_user_instruction(
    *,
    global_prompt: str,
    custom_prompt: str,
    custom_mode: str = "append",
    optimized_prompt: str = "",
    variation_index: int = 1,
    variation_total: int = 1,
) -> str:
    """Combine global/custom or AI-optimized prompt into the Stage-2 H3 generation request."""
    if optimized_prompt.strip():
        combined = optimized_prompt.strip()
    else:
        combined = _merge_raw_user_constraints(
            global_prompt=global_prompt,
            custom_prompt=custom_prompt,
            custom_mode=custom_mode,
        )
        if not combined:
            combined = (
                "Observe the image carefully and design natural, cinematic motion, subtle camera movement, "
                "and realistic ambient sound that develop organically from this first frame."
            )

    var_note = ""
    if variation_total > 1 and not optimized_prompt.strip():
        var_note = (
            f"\n\nCreative variation requirement: This is variation #{variation_index} of {variation_total}. "
            "Choose a distinct camera movement, pacing, or character micro-action compared to other takes."
        )

    return (
        "Please analyze the attached image (<Picture 1>) as the exact first frame (0.00s) "
        "and write the MiniMax-H3 I2VA prompt plus Chinese translation strictly following the system instructions.\n\n"
        f"User instructions / constraints:\n{combined}{var_note}"
    )


def compose_refine_instruction(
    *,
    current_prompt_en: str,
    refine_instruction: str,
    global_prompt: str = "",
    custom_prompt: str = "",
) -> str:
    """Build user prompt for refining an existing H3 prompt based on user feedback."""
    parts = [
        "Please revise the existing MiniMax-H3 I2VA prompt for the attached image (<Picture 1>) "
        "according to the user's modification request below.",
        "Keep the exact official MiniMax-H3 I2VA format (first-frame alignment line + 3 lowercase sections) "
        "and output both ===H3_PROMPT_EN=== and ===TRANSLATION_ZH=== blocks.",
        f"\nCurrent English H3 Prompt:\n{current_prompt_en.strip()}",
    ]
    if custom_prompt.strip():
        parts.append(f"\nImage-specific constraints to preserve:\n{custom_prompt.strip()}")
    elif global_prompt.strip():
        parts.append(f"\nGlobal constraints:\n{global_prompt.strip()}")
    parts.append(f"\nModification request:\n{refine_instruction.strip()}")
    return "\n".join(parts)


class StrataClient:
    """Handles health checking, starting/stopping Strata, and calling Vision Chat API."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._managed_pid: int | None = None
        self._session = requests.Session()
        # Critical on Windows when Clash/proxy env vars are set: never proxy LAN/localhost AI calls.
        self._session.trust_env = False

    def check_health(self, cfg: AppConfig, timeout: float = 3.0) -> dict[str, Any]:
        base = cfg.strata_base_url.rstrip("/")
        models_url = f"{base}/v1/models"
        try:
            resp = self._session.get(models_url, timeout=timeout)
            if resp.status_code == 200:
                payload = resp.json()
                models = [
                    str(item.get("id", ""))
                    for item in (payload.get("data") or [])
                    if isinstance(item, dict) and item.get("id")
                ]
                active_model = cfg.strata_model.strip() or (models[0] if models else "default")
                return {
                    "online": True,
                    "base_url": base,
                    "models": models,
                    "active_model": active_model,
                    "managed_pid": self._managed_pid,
                    "error": "",
                }
            return {
                "online": False,
                "base_url": base,
                "models": [],
                "active_model": cfg.strata_model.strip(),
                "managed_pid": self._managed_pid,
                "error": f"HTTP {resp.status_code}",
            }
        except Exception as exc:
            return {
                "online": False,
                "base_url": base,
                "models": [],
                "active_model": cfg.strata_model.strip(),
                "managed_pid": self._managed_pid,
                "error": str(exc),
            }

    def start_strata(self, cfg: AppConfig) -> dict[str, Any]:
        """Launch Strata batch script in a new console window if not already online."""
        status = self.check_health(cfg, timeout=2.0)
        if status["online"]:
            return {"started": False, "already_online": True, "pid": self._managed_pid}

        bat_path = Path(cfg.strata_bat_path)
        if not bat_path.is_file():
            raise StrataError(f"找不到 Strata 启动脚本: {bat_path}")

        with self._lock:
            creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
            proc = subprocess.Popen(
                ["cmd.exe", "/c", str(bat_path)],
                cwd=str(bat_path.parent),
                creationflags=creationflags,
            )
            self._managed_pid = proc.pid
            return {"started": True, "already_online": False, "pid": proc.pid}

    def ensure_ready(
        self,
        cfg: AppConfig,
        *,
        stop_event: threading.Event | None = None,
        on_status: Any = None,
    ) -> dict[str, Any]:
        """Ensure Strata is reachable, launching it automatically if configured."""
        health = self.check_health(cfg, timeout=3.0)
        if health["online"]:
            return health

        if not cfg.auto_start_strata:
            raise StrataError(
                f"Strata 服务未在线 ({cfg.strata_base_url})，且未开启自动启动。"
                f"请先启动 {cfg.strata_bat_path} 或在设置中开启自动启动。"
            )

        if on_status:
            on_status("正在启动 Strata 本机 AI 服务，等待模型加载...")
        self.start_strata(cfg)

        deadline = time.monotonic() + max(15, int(cfg.strata_startup_timeout))
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                raise StrataError("已取消等待 Strata 启动。")
            health = self.check_health(cfg, timeout=3.0)
            if health["online"]:
                if on_status:
                    on_status(f"Strata 已就绪 ({health['active_model']})")
                return health
            time.sleep(2.0)

        raise StrataError(
            f"等待 Strata 启动超时（{cfg.strata_startup_timeout} 秒），请检查 Strata 控制台窗口日志。"
        )

    def stop_strata(self, cfg: AppConfig) -> dict[str, Any]:
        """Stop managed Strata process and any listener on the configured Strata port."""
        killed_pids: list[int] = []
        with self._lock:
            if self._managed_pid:
                self._kill_pid_tree(self._managed_pid)
                killed_pids.append(self._managed_pid)
                self._managed_pid = None

        bat_path = Path(cfg.strata_bat_path)
        strata_cmd = bat_path.parent / "terminal" / "current" / "bin" / "strata.cmd"
        if strata_cmd.is_file():
            try:
                subprocess.run(
                    ["cmd.exe", "/c", str(strata_cmd), "stop"],
                    cwd=str(bat_path.parent),
                    timeout=15,
                    capture_output=True,
                )
            except Exception:
                pass

        parsed = urlparse(cfg.strata_base_url)
        port = parsed.port or 8080
        if os.name == "nt":
            health = self.check_health(cfg, timeout=1.5)
            if health["online"]:
                for pid in self._find_listening_pids(port):
                    if pid != os.getpid():
                        self._kill_pid_tree(pid)
                        killed_pids.append(pid)

        return {"stopped": True, "killed_pids": killed_pids}

    @staticmethod
    def _kill_pid_tree(pid: int) -> None:
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    timeout=10,
                )
            except Exception:
                pass

    @staticmethod
    def _find_listening_pids(port: int) -> list[int]:
        pids: list[int] = []
        try:
            proc = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            needle = f":{port}"
            for line in (proc.stdout or "").splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[3].upper() == "LISTENING" and parts[1].endswith(needle):
                    try:
                        pid = int(parts[4])
                        if pid > 0 and pid not in pids:
                            pids.append(pid)
                    except ValueError:
                        pass
        except Exception:
            pass
        return pids

    def _call_vision_chat(
        self,
        *,
        cfg: AppConfig,
        system_prompt: str,
        image_path: Path,
        user_text: str,
        model_override: str = "",
        temperature_override: float | None = None,
        max_tokens_override: int | None = None,
    ) -> tuple[str, str, float, str]:
        t0 = time.monotonic()
        model_name = (model_override or cfg.strata_model or "").strip()
        if not model_name:
            health = self.check_health(cfg, timeout=3.0)
            if not health["online"]:
                raise StrataError(f"无法连接 Strata 服务 ({cfg.strata_base_url}): {health['error']}")
            model_name = health["active_model"] or "default"

        data_url = encode_image_data_url(
            image_path,
            max_side=cfg.max_image_side,
            jpeg_quality=cfg.jpeg_quality,
        )

        payload: dict[str, Any] = {
            "model": model_name,
            "temperature": cfg.temperature if temperature_override is None else temperature_override,
            "max_tokens": cfg.max_tokens if max_tokens_override is None else max_tokens_override,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_url}},
                        {"type": "text", "text": user_text},
                    ],
                },
            ],
        }

        url = f"{cfg.strata_base_url.rstrip('/')}/v1/chat/completions"
        try:
            resp = self._session.post(url, json=payload, timeout=cfg.request_timeout)
        except requests.RequestException as exc:
            raise StrataError(f"请求 Strata 接口失败: {exc}") from exc

        if resp.status_code != 200:
            detail = resp.text[:500]
            raise StrataError(f"Strata 返回错误 HTTP {resp.status_code}: {detail}")

        try:
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                raise StrataError(f"Strata 响应缺少 choices 字段: {str(data)[:300]}")
            finish_reason = str(choices[0].get("finish_reason") or "")
            msg = choices[0].get("message") or {}
            content = msg.get("content")
            if isinstance(content, list):
                text_parts = [
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                ]
                raw_text = "\n".join(text_parts)
            else:
                raw_text = str(content or "")
        except StrataError:
            raise
        except Exception as exc:
            raise StrataError(f"解析 Strata 响应 JSON 失败: {exc}") from exc

        elapsed = round(time.monotonic() - t0, 2)
        return raw_text, model_name, elapsed, finish_reason

    def _call_vision_chat_stream(
        self,
        *,
        cfg: AppConfig,
        system_prompt: str,
        image_path: Path,
        user_text: str,
        model_override: str = "",
        temperature_override: float | None = None,
        max_tokens_override: int | None = None,
        on_delta: Callable[[str], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> tuple[str, str, float, str]:
        t0 = time.monotonic()
        model_name = (model_override or cfg.strata_model or "").strip()
        if not model_name:
            health = self.check_health(cfg, timeout=3.0)
            if not health["online"]:
                raise StrataError(f"无法连接 Strata 服务 ({cfg.strata_base_url}): {health['error']}")
            model_name = health["active_model"] or "default"

        data_url = encode_image_data_url(
            image_path,
            max_side=cfg.max_image_side,
            jpeg_quality=cfg.jpeg_quality,
        )

        payload: dict[str, Any] = {
            "model": model_name,
            "temperature": cfg.temperature if temperature_override is None else temperature_override,
            "max_tokens": cfg.max_tokens if max_tokens_override is None else max_tokens_override,
            "stream": True,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_url}},
                        {"type": "text", "text": user_text},
                    ],
                },
            ],
        }

        url = f"{cfg.strata_base_url.rstrip('/')}/v1/chat/completions"
        try:
            resp = self._session.post(
                url,
                json=payload,
                timeout=cfg.request_timeout,
                stream=True,
            )
        except requests.RequestException as exc:
            raise StrataError(f"请求 Strata 接口失败: {exc}") from exc

        try:
            if resp.status_code != 200:
                detail = resp.text[:500]
                raise StrataError(f"Strata 返回错误 HTTP {resp.status_code}: {detail}")

            resp.encoding = "utf-8"
            content_type = (resp.headers.get("content-type") or "").lower()
            if "text/event-stream" not in content_type and "application/json" in content_type:
                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    raise StrataError(f"Strata 响应缺少 choices 字段: {str(data)[:300]}")
                finish_reason = str(choices[0].get("finish_reason") or "")
                msg = choices[0].get("message") or {}
                content = msg.get("content")
                if isinstance(content, list):
                    raw_text = "\n".join(
                        str(part.get("text", ""))
                        for part in content
                        if isinstance(part, dict) and part.get("type") == "text"
                    )
                else:
                    raw_text = str(content or "")
                if on_delta and raw_text:
                    on_delta(raw_text)
                return raw_text, model_name, round(time.monotonic() - t0, 2), finish_reason

            parts: list[str] = []
            finish_reason = ""
            for raw_bytes in resp.iter_lines(decode_unicode=False):
                if stop_event is not None and stop_event.is_set():
                    raise StrataError("用户已停止生成。")
                if not raw_bytes:
                    continue
                line = raw_bytes.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if not data_str:
                    continue
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except Exception:
                    continue
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                c0 = choices[0]
                if c0.get("finish_reason"):
                    finish_reason = str(c0.get("finish_reason") or "")
                delta = c0.get("delta") or {}
                content = delta.get("content")
                piece = ""
                if isinstance(content, str):
                    piece = content
                elif isinstance(content, list):
                    piece = "".join(
                        str(part.get("text", ""))
                        for part in content
                        if isinstance(part, dict) and part.get("type") == "text"
                    )
                if piece:
                    parts.append(piece)
                    if on_delta:
                        on_delta("".join(parts))

            raw_text = "".join(parts)
            return raw_text, model_name, round(time.monotonic() - t0, 2), finish_reason
        finally:
            resp.close()

    def optimize_user_prompts(
        self,
        *,
        cfg: AppConfig,
        optimizer_system_prompt: str,
        image_path: Path,
        user_text: str,
        count: int = 1,
        model_override: str = "",
        on_progress: Callable[[str, list[str]], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> OptimizationResult:
        """Stage 1: Ask vision model to craft 1..N vivid, image-grounded user prompts."""
        temp = max(cfg.temperature, 0.45 if count > 1 else 0.35)
        if on_progress is not None:
            def _handle_delta(accumulated: str) -> None:
                partial_ideas = parse_optimized_ideas(accumulated, expected_count=count)
                on_progress(accumulated, partial_ideas)

            raw_text, model_name, elapsed, _ = self._call_vision_chat_stream(
                cfg=cfg,
                system_prompt=optimizer_system_prompt,
                image_path=image_path,
                user_text=user_text,
                model_override=model_override,
                temperature_override=min(1.0, temp),
                on_delta=_handle_delta,
                stop_event=stop_event,
            )
        else:
            raw_text, model_name, elapsed, _ = self._call_vision_chat(
                cfg=cfg,
                system_prompt=optimizer_system_prompt,
                image_path=image_path,
                user_text=user_text,
                model_override=model_override,
                temperature_override=min(1.0, temp),
            )
        ideas = parse_optimized_ideas(raw_text, expected_count=count)
        if not ideas:
            raise StrataError("AI 优化用户提示词返回为空。")
        return OptimizationResult(
            ideas=ideas,
            raw_response=raw_text,
            model=model_name,
            elapsed_sec=elapsed,
        )

    def suggest_constraints(
        self,
        *,
        cfg: AppConfig,
        image_path: Path,
        target: str = "both",
        count: int = 4,
        existing_action: str = "",
        existing_dialogue: str = "",
        existing_custom: str = "",
        action_system_prompt: str = "",
        dialogue_system_prompt: str = "",
        model_override: str = "",
        on_progress: Callable[[str, list[str], list[str]], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> ConstraintSuggestionsResult:
        """Generate 3-5 action and/or dialogue candidate constraints grounded in the image."""
        sys_prompt, user_text = compose_constraint_suggestion_prompts(
            target=target,
            count=count,
            existing_action=existing_action,
            existing_dialogue=existing_dialogue,
            existing_custom=existing_custom,
            action_system_prompt=action_system_prompt,
            dialogue_system_prompt=dialogue_system_prompt,
        )
        temp = max(cfg.temperature, 0.55)
        if on_progress is not None:
            def _handle_delta(accumulated: str) -> None:
                a_list, d_list = parse_constraint_candidates(accumulated, target=target)
                on_progress(accumulated, a_list, d_list)

            raw_text, model_name, elapsed, _ = self._call_vision_chat_stream(
                cfg=cfg,
                system_prompt=sys_prompt,
                image_path=image_path,
                user_text=user_text,
                model_override=model_override,
                temperature_override=min(1.0, temp),
                on_delta=_handle_delta,
                stop_event=stop_event,
            )
        else:
            raw_text, model_name, elapsed, _ = self._call_vision_chat(
                cfg=cfg,
                system_prompt=sys_prompt,
                image_path=image_path,
                user_text=user_text,
                model_override=model_override,
                temperature_override=min(1.0, temp),
            )
        if stop_event is not None and stop_event.is_set():
            raise StrataError("用户已停止生成。")
        actions, dialogues = parse_constraint_candidates(raw_text, target=target)
        if target == "action" and not actions:
            raise StrataError("AI 生成动作候选返回为空。")
        if target == "dialogue" and not dialogues:
            raise StrataError("AI 生成台词候选返回为空。")
        if target == "both" and not actions and not dialogues:
            raise StrataError("AI 生成动作/台词候选返回为空。")
        return ConstraintSuggestionsResult(
            actions=actions,
            dialogues=dialogues,
            raw_response=raw_text,
            model=model_name,
            elapsed_sec=elapsed,
        )

    def generate_prompt(
        self,
        *,
        cfg: AppConfig,
        system_prompt: str,
        image_path: Path,
        user_text: str,
        model_override: str = "",
        max_tokens_override: int | None = None,
        on_progress: Callable[[str, str, str], None] | None = None,
        stop_event: threading.Event | None = None,
    ) -> GenerationResult:
        """Stage 2: Call Strata vision endpoint and parse EN + ZH MiniMax-H3 prompts."""
        if on_progress is not None:
            def _handle_delta(accumulated: str) -> None:
                part_en, part_zh = parse_bilingual_output(accumulated)
                on_progress(accumulated, part_en, part_zh)

            raw_text, model_name, elapsed, finish_reason = self._call_vision_chat_stream(
                cfg=cfg,
                system_prompt=system_prompt,
                image_path=image_path,
                user_text=user_text,
                model_override=model_override,
                max_tokens_override=max_tokens_override,
                on_delta=_handle_delta,
                stop_event=stop_event,
            )
        else:
            raw_text, model_name, elapsed, finish_reason = self._call_vision_chat(
                cfg=cfg,
                system_prompt=system_prompt,
                image_path=image_path,
                user_text=user_text,
                model_override=model_override,
                max_tokens_override=max_tokens_override,
            )
        prompt_en, prompt_zh = parse_bilingual_output(raw_text)
        if not prompt_en:
            raise StrataError("模型返回内容为空（或在剥离思考过程后无有效提示词）。")

        warnings = validate_h3_prompt(prompt_en, finish_reason=finish_reason)
        return GenerationResult(
            prompt_en=prompt_en,
            prompt_zh=prompt_zh,
            raw_response=raw_text,
            model=model_name,
            elapsed_sec=elapsed,
            finish_reason=finish_reason,
            warnings=warnings,
        )
