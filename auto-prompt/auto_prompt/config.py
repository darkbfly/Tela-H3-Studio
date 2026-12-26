"""Configuration persistence and default system prompt management."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import threading
from typing import Any


APP_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = APP_ROOT / "config.json"
DEFAULT_SYSTEM_PROMPT_PATH = APP_ROOT / "prompts" / "system_prompt.md"

_CONFIG_LOCK = threading.RLock()


@dataclass
class AppConfig:
    strata_base_url: str = "http://192.168.1.10:8080"
    strata_bat_path: str = r"E:\Strata\start_strata_gguf_vision.bat"
    strata_model: str = ""
    auto_start_strata: bool = True
    auto_stop_strata_after_batch: bool = False
    strata_startup_timeout: int = 240
    request_timeout: int = 300
    temperature: float = 0.25
    max_tokens: int = 3500
    max_image_side: int = 1280
    jpeg_quality: int = 88
    global_user_prompt: str = ""
    custom_prompt_mode: str = "append"  # "append" | "override"
    system_prompt_path: str = "prompts/system_prompt.md"
    last_input_dir: str = ""
    recent_dirs: list[str] = field(default_factory=list)
    output_subdir_name: str = "_h3_prompts"
    custom_output_dir: str = ""
    server_host: str = "127.0.0.1"
    server_port: int = 17890

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def resolve_system_prompt_path(self) -> Path:
        p = Path(self.system_prompt_path or "prompts/system_prompt.md")
        if not p.is_absolute():
            p = APP_ROOT / p
        return p


def _coerce_config(raw: dict[str, Any]) -> AppConfig:
    defaults = AppConfig()
    data = defaults.to_dict()
    for key, val in raw.items():
        if key not in data:
            continue
        if key == "custom_prompt_mode":
            data[key] = "override" if str(val).strip().lower() == "override" else "append"
        elif key == "recent_dirs":
            if isinstance(val, list):
                data[key] = [str(x).strip() for x in val if str(x).strip()][:12]
        elif isinstance(data[key], bool):
            data[key] = bool(val)
        elif isinstance(data[key], int):
            try:
                data[key] = int(val)
            except (TypeError, ValueError):
                pass
        elif isinstance(data[key], float):
            try:
                data[key] = float(val)
            except (TypeError, ValueError):
                pass
        else:
            data[key] = str(val) if val is not None else ""
    data["strata_base_url"] = data["strata_base_url"].strip().rstrip("/") or defaults.strata_base_url
    data["max_image_side"] = max(256, min(4096, data["max_image_side"]))
    data["jpeg_quality"] = max(50, min(100, data["jpeg_quality"]))
    data["temperature"] = max(0.0, min(2.0, data["temperature"]))
    data["max_tokens"] = max(256, min(16384, data["max_tokens"]))
    data["strata_startup_timeout"] = max(15, min(900, data["strata_startup_timeout"]))
    data["request_timeout"] = max(30, min(1200, data["request_timeout"]))
    data["output_subdir_name"] = data["output_subdir_name"].strip() or "_h3_prompts"
    return AppConfig(**data)


class ConfigStore:
    """Thread-safe JSON config store."""

    def __init__(self, config_path: Path = CONFIG_PATH) -> None:
        self.config_path = config_path
        self._default_system_prompt_snapshot = self._read_default_template()

    @staticmethod
    def _read_default_template() -> str:
        if DEFAULT_SYSTEM_PROMPT_PATH.is_file():
            return DEFAULT_SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
        return ""

    def load(self) -> AppConfig:
        with _CONFIG_LOCK:
            if not self.config_path.is_file():
                cfg = AppConfig()
                self.save(cfg)
                return cfg
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raw = {}
            except Exception:
                raw = {}
            return _coerce_config(raw)

    def save(self, cfg: AppConfig) -> AppConfig:
        with _CONFIG_LOCK:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.config_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            tmp.replace(self.config_path)
            return cfg

    def update(self, patch: dict[str, Any]) -> AppConfig:
        with _CONFIG_LOCK:
            current = self.load().to_dict()
            current.update(patch)
            cfg = _coerce_config(current)
            return self.save(cfg)

    def add_recent_dir(self, directory: str) -> AppConfig:
        norm = str(Path(directory).resolve())
        with _CONFIG_LOCK:
            cfg = self.load()
            recent = [d for d in cfg.recent_dirs if d.lower() != norm.lower()]
            recent.insert(0, norm)
            cfg.recent_dirs = recent[:12]
            cfg.last_input_dir = norm
            return self.save(cfg)

    def read_system_prompt(self, cfg: AppConfig | None = None) -> str:
        c = cfg or self.load()
        path = c.resolve_system_prompt_path()
        if path.is_file():
            return path.read_text(encoding="utf-8")
        return self._default_system_prompt_snapshot

    def write_system_prompt(self, text: str, cfg: AppConfig | None = None) -> Path:
        c = cfg or self.load()
        path = c.resolve_system_prompt_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def reset_system_prompt(self, cfg: AppConfig | None = None) -> str:
        text = self._default_system_prompt_snapshot
        if not text and DEFAULT_SYSTEM_PROMPT_PATH.is_file():
            text = DEFAULT_SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
        self.write_system_prompt(text, cfg=cfg)
        return text
