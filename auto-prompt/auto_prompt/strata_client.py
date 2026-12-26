"""Strata local OpenAI-compatible Vision API client & process lifecycle helper."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import io
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any
from urllib.parse import urlparse

from PIL import Image, ImageOps
import requests

from .config import AppConfig


EN_MARKER = "===H3_PROMPT_EN==="
ZH_MARKER = "===TRANSLATION_ZH==="

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\n?(.*?)\n?\s*```\s*$", re.DOTALL)


class StrataError(RuntimeError):
    """Raised when Strata service is unreachable or returns an invalid response."""


@dataclass
class GenerationResult:
    prompt_en: str
    prompt_zh: str
    raw_response: str
    model: str
    elapsed_sec: float


def strip_thinking_and_fences(text: str) -> str:
    """Remove <think>...</think> reasoning blocks and outer Markdown code fences."""
    cleaned = (text or "").strip()
    cleaned = _THINK_BLOCK_RE.sub("", cleaned).strip()
    if "<think>" in cleaned.lower():
        cleaned = _UNCLOSED_THINK_RE.sub("", cleaned).strip()
    # Unwrap single outer code fence if present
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
    """Extract (prompt_en, prompt_zh) from delimited model output."""
    cleaned = strip_thinking_and_fences(raw_text)
    if not cleaned:
        return "", ""

    en_idx = cleaned.find(EN_MARKER)
    zh_idx = cleaned.find(ZH_MARKER)

    if en_idx != -1 and zh_idx != -1:
        if en_idx < zh_idx:
            en_part = cleaned[en_idx + len(EN_MARKER) : zh_idx]
            zh_part = cleaned[zh_idx + len(ZH_MARKER) :]
        else:
            zh_part = cleaned[zh_idx + len(ZH_MARKER) : en_idx]
            en_part = cleaned[en_idx + len(EN_MARKER) :]
        return _unwrap_fence(en_part), _unwrap_fence(zh_part)

    if en_idx != -1:
        en_part = cleaned[en_idx + len(EN_MARKER) :]
        return _unwrap_fence(en_part), ""

    if zh_idx != -1:
        en_part = cleaned[:zh_idx]
        zh_part = cleaned[zh_idx + len(ZH_MARKER) :]
        return _unwrap_fence(en_part), _unwrap_fence(zh_part)

    # Fallback: try common Chinese translation headings if markers were omitted
    fallback_split = re.split(
        r"\n\s*(?:#{1,3}\s*)?(?:中文对照|中文翻译|Chinese Translation)\s*[:：]?\s*\n",
        cleaned,
        maxsplit=1,
        flags=re.IGNORECASE,
    )
    if len(fallback_split) == 2:
        return _unwrap_fence(fallback_split[0]), _unwrap_fence(fallback_split[1])

    return cleaned, ""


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


def compose_user_instruction(
    *,
    global_prompt: str,
    custom_prompt: str,
    custom_mode: str = "append",
) -> str:
    """Combine global user prompt and per-image custom constraint."""
    g = (global_prompt or "").strip()
    c = (custom_prompt or "").strip()
    mode = (custom_mode or "append").strip().lower()

    if c and mode == "override":
        combined = c
    elif g and c:
        combined = f"{g}\n\nAdditional image-specific requirements:\n{c}"
    elif c:
        combined = c
    elif g:
        combined = g
    else:
        combined = (
            "Observe the image carefully and design natural, cinematic motion, subtle camera movement, "
            "and realistic ambient sound that develop organically from this first frame."
        )

    return (
        "Please analyze the attached image (<Picture 1>) as the exact first frame (0.00s) "
        "and write the MiniMax-H3 I2VA prompt plus Chinese translation strictly following the system instructions.\n\n"
        f"User instructions / constraints:\n{combined}"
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

        # Also attempt `strata.cmd stop` if it exists next to the bat file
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

        # Fallback: kill process listening on Strata port if still alive on Windows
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

    def generate_prompt(
        self,
        *,
        cfg: AppConfig,
        system_prompt: str,
        image_path: Path,
        user_text: str,
        model_override: str = "",
    ) -> GenerationResult:
        """Call Strata OpenAI-compatible vision endpoint and parse EN + ZH prompts."""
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
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_tokens,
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

        prompt_en, prompt_zh = parse_bilingual_output(raw_text)
        if not prompt_en:
            raise StrataError("模型返回内容为空（或在剥离思考过程后无有效提示词）。")

        elapsed = round(time.monotonic() - t0, 2)
        return GenerationResult(
            prompt_en=prompt_en,
            prompt_zh=prompt_zh,
            raw_response=raw_text,
            model=model_name,
            elapsed_sec=elapsed,
        )
