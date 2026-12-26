"""Serial background queue manager for Strata (--parallel 1) prompt generation."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Any

from .config import ConfigStore
from .project_store import ProjectStore
from .strata_client import (
    StrataClient,
    compose_refine_instruction,
    compose_user_instruction,
)


@dataclass
class QueueTask:
    filename: str
    action: str = "generate"  # "generate" | "refine"
    instruction: str = ""
    skip_if_locked: bool = True


class QueueManager:
    """Single-worker serial queue with live status, pause/resume, stop, and hot prompt reload."""

    def __init__(
        self,
        *,
        config_store: ConfigStore,
        project_store: ProjectStore,
        strata_client: StrataClient,
    ) -> None:
        self.config_store = config_store
        self.project_store = project_store
        self.strata_client = strata_client

        self._lock = threading.RLock()
        self._queue: deque[QueueTask] = deque()
        self._worker: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._paused = False

        self._running = False
        self._starting_strata = False
        self._current_file = ""
        self._current_action = ""
        self._total_in_run = 0
        self._completed_in_run = 0
        self._failed_in_run = 0
        self._skipped_in_run = 0
        self._last_error = ""
        self._logs: deque[str] = deque(maxlen=120)

    def _log(self, message: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._logs.append(f"[{ts}] {message}")

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "paused": self._paused,
                "starting_strata": self._starting_strata,
                "current_file": self._current_file,
                "current_action": self._current_action,
                "pending_files": [t.filename for t in self._queue],
                "pending_count": len(self._queue),
                "total_in_run": self._total_in_run,
                "completed_in_run": self._completed_in_run,
                "failed_in_run": self._failed_in_run,
                "skipped_in_run": self._skipped_in_run,
                "last_error": self._last_error,
                "logs": list(self._logs),
            }

    def enqueue_batch(
        self,
        filenames: list[str],
        *,
        skip_locked: bool = True,
        skip_done: bool = False,
    ) -> dict[str, Any]:
        added: list[str] = []
        skipped: list[str] = []

        with self._lock:
            existing_pending = {t.filename for t in self._queue}
            if self._current_file:
                existing_pending.add(self._current_file)

            for fname in filenames:
                item = self.project_store.get_item(fname)
                if not item:
                    continue
                if skip_locked and item.locked:
                    skipped.append(fname)
                    continue
                if skip_done and item.status == "done" and item.prompt_en:
                    skipped.append(fname)
                    continue
                if fname in existing_pending:
                    continue
                self._queue.append(
                    QueueTask(filename=fname, action="generate", skip_if_locked=skip_locked)
                )
                existing_pending.add(fname)
                added.append(fname)

            if added:
                if not self._running:
                    self._reset_run_counters_locked(len(added))
                else:
                    self._total_in_run += len(added)
                self._log(f"已加入队列 {len(added)} 张图片（跳过 {len(skipped)} 张）。")
                self._ensure_worker_locked()

        return {"added": added, "skipped": skipped, "status": self.get_status()}

    def enqueue_single(
        self,
        filename: str,
        *,
        action: str = "generate",
        instruction: str = "",
        front: bool = True,
    ) -> dict[str, Any]:
        item = self.project_store.get_item(filename)
        if not item:
            raise FileNotFoundError(f"未找到图片: {filename}")

        act = "refine" if action == "refine" else "generate"
        if act == "refine" and not item.prompt_en.strip():
            raise ValueError("该图片尚未生成英文 H3 提示词，无法执行二次微调，请先生成。")
        if act == "refine" and not instruction.strip():
            raise ValueError("请输入二次微调修改意见。")

        with self._lock:
            # Remove any duplicate pending task for the same filename so latest request wins
            self._queue = deque(t for t in self._queue if t.filename != filename)
            task = QueueTask(
                filename=filename,
                action=act,
                instruction=instruction.strip(),
                skip_if_locked=False,
            )
            if front:
                self._queue.appendleft(task)
            else:
                self._queue.append(task)

            if not self._running:
                self._reset_run_counters_locked(1)
            else:
                self._total_in_run += 1

            label = "二次微调" if act == "refine" else "单张重新生成"
            self._log(f"已加入{label}任务: {filename}")
            self._ensure_worker_locked()

        return {"queued": filename, "action": act, "status": self.get_status()}

    def pause(self) -> dict[str, Any]:
        with self._lock:
            self._paused = True
            self._log("队列已暂停（当前正在处理的图片完成后将停下）。")
        return self.get_status()

    def resume(self) -> dict[str, Any]:
        with self._lock:
            self._paused = False
            self._log("队列已继续。")
            if self._queue and not self._running:
                self._ensure_worker_locked()
        return self.get_status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            dropped = len(self._queue)
            self._queue.clear()
            self._paused = False
            self._stop_event.set()
            self._log(f"已请求停止队列（清空待处理 {dropped} 张，已完成的均已保存）。")
        return self.get_status()

    def _reset_run_counters_locked(self, total: int) -> None:
        self._total_in_run = total
        self._completed_in_run = 0
        self._failed_in_run = 0
        self._skipped_in_run = 0
        self._last_error = ""

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop_event.clear()
        self._running = True
        self._worker = threading.Thread(target=self._worker_loop, name="AutoPromptWorker", daemon=True)
        self._worker.start()

    def _worker_loop(self) -> None:
        processed_any = False
        try:
            while True:
                if self._stop_event.is_set():
                    break

                with self._lock:
                    if self._paused:
                        paused = True
                        task = None
                    elif self._queue:
                        paused = False
                        task = self._queue.popleft()
                        self._current_file = task.filename
                        self._current_action = task.action
                    else:
                        paused = False
                        task = None

                if paused:
                    time.sleep(0.4)
                    continue

                if task is None:
                    break

                # Always load fresh config, system prompt, and item metadata right before running
                cfg = self.config_store.load()
                system_prompt = self.config_store.read_system_prompt(cfg)
                item = self.project_store.get_item(task.filename)

                if not item:
                    with self._lock:
                        self._skipped_in_run += 1
                        self._current_file = ""
                        self._current_action = ""
                    continue

                if task.skip_if_locked and item.locked:
                    with self._lock:
                        self._skipped_in_run += 1
                        self._current_file = ""
                        self._current_action = ""
                    self._log(f"跳过已锁定图片: {task.filename}")
                    continue

                self.project_store.set_status(task.filename, "running")
                processed_any = True

                try:
                    with self._lock:
                        self._starting_strata = True
                    health = self.strata_client.ensure_ready(
                        cfg,
                        stop_event=self._stop_event,
                        on_status=self._log,
                    )
                    with self._lock:
                        self._starting_strata = False

                    if self._stop_event.is_set():
                        self.project_store.set_status(
                            task.filename,
                            "done" if item.prompt_en else "pending",
                            "",
                        )
                        break

                    if task.action == "refine":
                        user_text = compose_refine_instruction(
                            current_prompt_en=item.prompt_en,
                            refine_instruction=task.instruction,
                            global_prompt=cfg.global_user_prompt,
                            custom_prompt=item.custom_prompt,
                        )
                        self._log(f"开始微调: {task.filename}")
                    else:
                        user_text = compose_user_instruction(
                            global_prompt=cfg.global_user_prompt,
                            custom_prompt=item.custom_prompt,
                            custom_mode=cfg.custom_prompt_mode,
                        )
                        self._log(f"开始生成: {task.filename}")

                    res = self.strata_client.generate_prompt(
                        cfg=cfg,
                        system_prompt=system_prompt,
                        image_path=Path(item.image_path),
                        user_text=user_text,
                        model_override=health.get("active_model", ""),
                    )

                    self.project_store.save_generation_result(
                        task.filename,
                        prompt_en=res.prompt_en,
                        prompt_zh=res.prompt_zh,
                        model=res.model,
                        elapsed_sec=res.elapsed_sec,
                    )
                    with self._lock:
                        self._completed_in_run += 1
                    self._log(f"完成: {task.filename}（耗时 {res.elapsed_sec}s）")
                except Exception as exc:
                    err_msg = str(exc)
                    with self._lock:
                        self._starting_strata = False
                        self._failed_in_run += 1
                        self._last_error = err_msg
                    self.project_store.set_status(task.filename, "error", err_msg)
                    self._log(f"失败: {task.filename} -> {err_msg}")
                finally:
                    with self._lock:
                        self._current_file = ""
                        self._current_action = ""

            # Auto-stop Strata after batch completes if configured
            if processed_any and not self._stop_event.is_set():
                cfg = self.config_store.load()
                if cfg.auto_stop_strata_after_batch:
                    self._log("批次已完成，正在按配置自动关闭 Strata 释放显存...")
                    self.strata_client.stop_strata(cfg)
                    self._log("已触发 Strata 关闭。")
        finally:
            with self._lock:
                self._running = False
                self._starting_strata = False
                self._current_file = ""
                self._current_action = ""
