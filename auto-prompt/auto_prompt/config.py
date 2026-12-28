"""Configuration persistence, multi-system-prompt library, and optimizer prompt management."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import threading
from typing import Any


APP_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = APP_ROOT / "config.json"
PROMPTS_DIR = APP_ROOT / "prompts"
OPTIMIZER_PROMPT_FILENAME = "user_prompt_optimizer.md"
ACTION_SUGGESTER_FILENAME = "action_suggester.md"
DIALOGUE_SUGGESTER_FILENAME = "dialogue_suggester.md"
RESERVED_HELPER_PROMPTS = {
    OPTIMIZER_PROMPT_FILENAME.lower(),
    ACTION_SUGGESTER_FILENAME.lower(),
    DIALOGUE_SUGGESTER_FILENAME.lower(),
}
DEFAULT_SYSTEM_PROMPT_FILENAME = "01_H3标准电影_I2VA.md"
LEGACY_SYSTEM_PROMPT_FILENAME = "system_prompt.md"

_CONFIG_LOCK = threading.RLock()
_INVALID_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _natural_key(name: str) -> list[Any]:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name)]


def sanitize_prompt_filename(name: str) -> str:
    clean = _INVALID_NAME_RE.sub("_", (name or "").strip()).strip(". ")
    if not clean:
        raise ValueError("模板名称不能为空")
    if not clean.lower().endswith((".md", ".txt")):
        clean = f"{clean}.md"
    if clean.lower() in RESERVED_HELPER_PROMPTS:
        raise ValueError("该名称为系统保留的辅助提示词文件名，请换一个名称")
    return clean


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
    max_tokens: int = 8192
    max_image_side: int = 1280
    jpeg_quality: int = 88
    global_user_prompt: str = ""
    custom_prompt_mode: str = "append"  # "append" | "override"
    optimize_user_prompt: bool = False
    auto_optimize_custom_prompt: bool = False
    variants_per_prompt: int = 1
    auto_retry_on_format_warning: bool = True
    selected_system_prompts: list[str] = field(
        default_factory=lambda: [DEFAULT_SYSTEM_PROMPT_FILENAME]
    )
    system_prompt_path: str = f"prompts/{DEFAULT_SYSTEM_PROMPT_FILENAME}"
    last_input_dir: str = ""
    recent_dirs: list[str] = field(default_factory=list)
    output_subdir_name: str = "_h3_prompts"
    custom_output_dir: str = ""
    server_host: str = "127.0.0.1"
    server_port: int = 17890
    tela_base_url: str = "http://127.0.0.1:17860"
    tela_target_mode: str = "video_fl2va"  # "video_fl2va" | "video_multiref" | "image"
    tela_recipe_id: str = ""
    tela_aspect: str = "auto"
    tela_seconds: float = 5.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def resolve_system_prompt_path(self) -> Path:
        p = Path(self.system_prompt_path or f"prompts/{DEFAULT_SYSTEM_PROMPT_FILENAME}")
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
        elif key == "tela_target_mode":
            mode = str(val).strip().lower()
            data[key] = mode if mode in ("video_fl2va", "video_multiref", "image") else "video_fl2va"
        elif key == "recent_dirs":
            if isinstance(val, list):
                data[key] = [str(x).strip() for x in val if str(x).strip()][:12]
        elif key == "selected_system_prompts":
            if isinstance(val, list):
                cleaned = [str(x).strip() for x in val if str(x).strip()]
                data[key] = cleaned or [DEFAULT_SYSTEM_PROMPT_FILENAME]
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
    data["tela_base_url"] = data["tela_base_url"].strip().rstrip("/") or defaults.tela_base_url
    data["tela_aspect"] = data["tela_aspect"].strip() or "auto"
    data["tela_seconds"] = max(1.0, min(60.0, float(data["tela_seconds"])))
    data["max_image_side"] = max(256, min(4096, data["max_image_side"]))
    data["jpeg_quality"] = max(50, min(100, data["jpeg_quality"]))
    data["temperature"] = max(0.0, min(2.0, data["temperature"]))
    data["max_tokens"] = max(256, min(32768, data["max_tokens"]))
    data["strata_startup_timeout"] = max(15, min(900, data["strata_startup_timeout"]))
    data["request_timeout"] = max(30, min(1200, data["request_timeout"]))
    data["variants_per_prompt"] = max(1, min(5, int(data["variants_per_prompt"])))
    data["output_subdir_name"] = data["output_subdir_name"].strip() or "_h3_prompts"
    return AppConfig(**data)


class ConfigStore:
    """Thread-safe JSON config store + multi-system-prompt library."""

    def __init__(
        self,
        config_path: Path = CONFIG_PATH,
        prompts_dir: Path = PROMPTS_DIR,
    ) -> None:
        self.config_path = config_path
        self.prompts_dir = prompts_dir
        self._builtin_snapshots: dict[str, str] = self._capture_builtin_snapshots()

    def _capture_builtin_snapshots(self) -> dict[str, str]:
        snaps: dict[str, str] = {}
        if PROMPTS_DIR.is_dir():
            for p in PROMPTS_DIR.iterdir():
                if p.is_file() and p.suffix.lower() in (".md", ".txt"):
                    try:
                        snaps[p.name] = p.read_text(encoding="utf-8")
                    except Exception:
                        pass
        return snaps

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
            cfg = _coerce_config(raw)
            # Ensure selected_system_prompts references valid existing templates
            available = [item["name"] for item in self.list_system_prompts()]
            if available:
                valid = [n for n in cfg.selected_system_prompts if n in available]
                cfg.selected_system_prompts = valid or [available[0]]
            return cfg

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
            available = [item["name"] for item in self.list_system_prompts()]
            if available:
                valid = [n for n in cfg.selected_system_prompts if n in available]
                cfg.selected_system_prompts = valid or [available[0]]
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

    # ---------------- Multi System Prompt Library ----------------

    def list_system_prompts(self) -> list[dict[str, Any]]:
        self.prompts_dir.mkdir(parents=True, exist_ok=True)
        files = [
            p
            for p in self.prompts_dir.iterdir()
            if p.is_file()
            and p.suffix.lower() in (".md", ".txt")
            and p.name.lower() not in RESERVED_HELPER_PROMPTS
        ]
        # Hide legacy system_prompt.md if numbered presets exist
        names_lower = {p.name.lower() for p in files}
        if DEFAULT_SYSTEM_PROMPT_FILENAME.lower() in names_lower:
            files = [p for p in files if p.name.lower() != LEGACY_SYSTEM_PROMPT_FILENAME.lower()]
        files.sort(key=lambda p: _natural_key(p.name))
        out: list[dict[str, Any]] = []
        for p in files:
            try:
                content = p.read_text(encoding="utf-8")
            except Exception:
                content = ""
            out.append(
                {
                    "name": p.name,
                    "label": p.stem,
                    "path": str(p),
                    "content": content,
                }
            )
        return out

    def read_system_prompt_by_name(self, name: str) -> str:
        safe = sanitize_prompt_filename(name)
        path = self.prompts_dir / safe
        if path.is_file():
            return path.read_text(encoding="utf-8")
        if safe in self._builtin_snapshots:
            return self._builtin_snapshots[safe]
        raise FileNotFoundError(f"系统提示词模板不存在: {safe}")

    def save_system_prompt_by_name(self, name: str, content: str) -> dict[str, Any]:
        safe = sanitize_prompt_filename(name)
        self.prompts_dir.mkdir(parents=True, exist_ok=True)
        path = self.prompts_dir / safe
        path.write_text(content, encoding="utf-8")
        return {
            "name": safe,
            "label": path.stem,
            "path": str(path),
            "content": content,
        }

    def delete_system_prompt_by_name(self, name: str) -> bool:
        safe = sanitize_prompt_filename(name)
        existing = self.list_system_prompts()
        if len(existing) <= 1:
            raise ValueError("至少需要保留 1 套系统提示词模板")
        path = self.prompts_dir / safe
        if not path.is_file():
            return False
        path.unlink()
        # Clean up config selection if needed
        cfg = self.load()
        if safe in cfg.selected_system_prompts:
            remaining = [n for n in cfg.selected_system_prompts if n != safe]
            if not remaining:
                rest = self.list_system_prompts()
                remaining = [rest[0]["name"]] if rest else []
            self.update({"selected_system_prompts": remaining})
        return True

    def reset_default_prompts(self) -> list[dict[str, Any]]:
        self.prompts_dir.mkdir(parents=True, exist_ok=True)
        for fname, content in self._builtin_snapshots.items():
            if fname.lower() == LEGACY_SYSTEM_PROMPT_FILENAME.lower():
                continue
            (self.prompts_dir / fname).write_text(content, encoding="utf-8")
        return self.list_system_prompts()

    # ---------------- Optimizer Prompt ----------------

    def read_optimizer_prompt(self) -> str:
        path = self.prompts_dir / OPTIMIZER_PROMPT_FILENAME
        if path.is_file():
            return path.read_text(encoding="utf-8")
        return self._builtin_snapshots.get(OPTIMIZER_PROMPT_FILENAME, "")

    def write_optimizer_prompt(self, content: str) -> Path:
        self.prompts_dir.mkdir(parents=True, exist_ok=True)
        path = self.prompts_dir / OPTIMIZER_PROMPT_FILENAME
        path.write_text(content, encoding="utf-8")
        return path

    def reset_optimizer_prompt(self) -> str:
        content = self._builtin_snapshots.get(OPTIMIZER_PROMPT_FILENAME, "")
        self.write_optimizer_prompt(content)
        return content

    # ---------------- Action & Dialogue Suggester Prompts ----------------

    def read_action_suggester_prompt(self) -> str:
        path = self.prompts_dir / ACTION_SUGGESTER_FILENAME
        if path.is_file():
            return path.read_text(encoding="utf-8")
        return self._builtin_snapshots.get(ACTION_SUGGESTER_FILENAME, "")

    def write_action_suggester_prompt(self, content: str) -> Path:
        self.prompts_dir.mkdir(parents=True, exist_ok=True)
        path = self.prompts_dir / ACTION_SUGGESTER_FILENAME
        path.write_text(content, encoding="utf-8")
        return path

    def reset_action_suggester_prompt(self) -> str:
        content = self._builtin_snapshots.get(ACTION_SUGGESTER_FILENAME, "")
        self.write_action_suggester_prompt(content)
        return content

    def read_dialogue_suggester_prompt(self) -> str:
        path = self.prompts_dir / DIALOGUE_SUGGESTER_FILENAME
        if path.is_file():
            return path.read_text(encoding="utf-8")
        return self._builtin_snapshots.get(DIALOGUE_SUGGESTER_FILENAME, "")

    def write_dialogue_suggester_prompt(self, content: str) -> Path:
        self.prompts_dir.mkdir(parents=True, exist_ok=True)
        path = self.prompts_dir / DIALOGUE_SUGGESTER_FILENAME
        path.write_text(content, encoding="utf-8")
        return path

    def reset_dialogue_suggester_prompt(self) -> str:
        content = self._builtin_snapshots.get(DIALOGUE_SUGGESTER_FILENAME, "")
        self.write_dialogue_suggester_prompt(content)
        return content

    # ---------------- Legacy single-prompt helpers ----------------

    def read_system_prompt(self, cfg: AppConfig | None = None) -> str:
        c = cfg or self.load()
        if c.selected_system_prompts:
            try:
                return self.read_system_prompt_by_name(c.selected_system_prompts[0])
            except FileNotFoundError:
                pass
        path = c.resolve_system_prompt_path()
        if path.is_file():
            return path.read_text(encoding="utf-8")
        return self._builtin_snapshots.get(DEFAULT_SYSTEM_PROMPT_FILENAME, "")

    def write_system_prompt(self, text: str, cfg: AppConfig | None = None) -> Path:
        c = cfg or self.load()
        target_name = (
            c.selected_system_prompts[0]
            if c.selected_system_prompts
            else DEFAULT_SYSTEM_PROMPT_FILENAME
        )
        res = self.save_system_prompt_by_name(target_name, text)
        return Path(res["path"])

    def reset_system_prompt(self, cfg: AppConfig | None = None) -> str:
        self.reset_default_prompts()
        return self.read_system_prompt(cfg)
