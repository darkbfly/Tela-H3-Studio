"""Serial background queue manager supporting two-stage AI optimization and multi-variant H3 generation."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import threading
import time
from typing import Any

from .config import ConfigStore
from .project_store import ProjectStore, build_combined_custom_prompt
from .strata_client import (
    GenerationResult,
    StrataClient,
    compose_optimizer_instruction,
    compose_refine_instruction,
    compose_user_instruction,
    validate_h3_prompt,
)


@dataclass
class QueueTask:
    filename: str
    action: str = "generate"  # "generate" | "optimize_only" | "refine"
    instruction: str = ""
    variant_id: str = ""
    use_existing_optimized: bool = False
    force_reoptimize: bool = False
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
        self._current_stage = ""
        self._total_in_run = 0
        self._completed_in_run = 0
        self._failed_in_run = 0
        self._skipped_in_run = 0
        self._last_error = ""
        self._logs: deque[str] = deque(maxlen=150)

        self._streaming_active = False
        self._streaming_file = ""
        self._streaming_stage = ""
        self._streaming_raw = ""
        self._streaming_ideas: list[str] = []
        self._streaming_actions: list[str] = []
        self._streaming_dialogues: list[str] = []
        self._streaming_suggest_target = ""
        self._streaming_prompt_en = ""
        self._streaming_prompt_zh = ""
        self._streaming_variant_label = ""
        self._streaming_seq = 0

    def _set_streaming_optimize(self, filename: str, raw_text: str, ideas: list[str]) -> None:
        with self._lock:
            self._streaming_active = True
            self._streaming_file = filename
            self._streaming_stage = "optimize_user_prompt"
            self._streaming_raw = raw_text
            self._streaming_ideas = list(ideas)
            self._streaming_actions = []
            self._streaming_dialogues = []
            self._streaming_suggest_target = ""
            self._streaming_prompt_en = ""
            self._streaming_prompt_zh = ""
            self._streaming_variant_label = ""
            self._streaming_seq += 1

    def _set_streaming_suggest(
        self,
        filename: str,
        target: str,
        raw_text: str,
        actions: list[str],
        dialogues: list[str],
    ) -> None:
        with self._lock:
            self._streaming_active = True
            self._streaming_file = filename
            self._streaming_stage = "suggest_constraints"
            self._streaming_raw = raw_text
            self._streaming_ideas = []
            self._streaming_actions = list(actions)
            self._streaming_dialogues = list(dialogues)
            self._streaming_suggest_target = target
            self._streaming_prompt_en = ""
            self._streaming_prompt_zh = ""
            self._streaming_variant_label = ""
            self._streaming_seq += 1

    def _set_streaming_h3(
        self,
        filename: str,
        stage: str,
        raw_text: str,
        prompt_en: str,
        prompt_zh: str,
        variant_label: str = "",
    ) -> None:
        with self._lock:
            self._streaming_active = True
            self._streaming_file = filename
            self._streaming_stage = stage
            self._streaming_raw = raw_text
            self._streaming_ideas = []
            self._streaming_actions = []
            self._streaming_dialogues = []
            self._streaming_suggest_target = ""
            self._streaming_prompt_en = prompt_en
            self._streaming_prompt_zh = prompt_zh
            self._streaming_variant_label = variant_label
            self._streaming_seq += 1

    def _clear_streaming(self) -> None:
        with self._lock:
            if (
                self._streaming_active
                or self._streaming_raw
                or self._streaming_ideas
                or self._streaming_actions
                or self._streaming_dialogues
                or self._streaming_prompt_en
                or self._streaming_prompt_zh
            ):
                self._streaming_active = False
                self._streaming_file = ""
                self._streaming_stage = ""
                self._streaming_raw = ""
                self._streaming_ideas = []
                self._streaming_actions = []
                self._streaming_dialogues = []
                self._streaming_suggest_target = ""
                self._streaming_prompt_en = ""
                self._streaming_prompt_zh = ""
                self._streaming_variant_label = ""
                self._streaming_seq += 1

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
                "current_stage": self._current_stage,
                "pending_files": [t.filename for t in self._queue],
                "pending_count": len(self._queue),
                "total_in_run": self._total_in_run,
                "completed_in_run": self._completed_in_run,
                "failed_in_run": self._failed_in_run,
                "skipped_in_run": self._skipped_in_run,
                "last_error": self._last_error,
                "logs": list(self._logs),
                "streaming": {
                    "active": self._streaming_active,
                    "filename": self._streaming_file,
                    "stage": self._streaming_stage,
                    "raw": self._streaming_raw,
                    "ideas": list(self._streaming_ideas),
                    "actions": list(self._streaming_actions),
                    "dialogues": list(self._streaming_dialogues),
                    "suggest_target": self._streaming_suggest_target,
                    "prompt_en": self._streaming_prompt_en,
                    "prompt_zh": self._streaming_prompt_zh,
                    "variant_label": self._streaming_variant_label,
                    "seq": self._streaming_seq,
                },
            }

    def enqueue_batch(
        self,
        filenames: list[str],
        *,
        skip_locked: bool = True,
        skip_done: bool = False,
        force_reoptimize: bool = False,
        reset_to_pending: bool = False,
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
                if reset_to_pending:
                    self.project_store.set_status(fname, "pending", "")
                self._queue.append(
                    QueueTask(
                        filename=fname,
                        action="generate",
                        skip_if_locked=skip_locked,
                        force_reoptimize=bool(force_reoptimize),
                    )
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
        variant_id: str = "",
        use_existing_optimized: bool = False,
        front: bool = True,
    ) -> dict[str, Any]:
        item = self.project_store.get_item(filename)
        if not item:
            raise FileNotFoundError(f"未找到图片: {filename}")

        if action in ("refine", "optimize_only", "suggest_actions", "suggest_dialogues", "suggest_constraints"):
            act = action
        else:
            act = "generate"

        if act == "refine" and not item.prompt_en.strip():
            raise ValueError("该图片尚未生成英文 H3 提示词，无法执行二次微调，请先生成。")
        if act == "refine" and not instruction.strip():
            raise ValueError("请输入二次微调修改意见。")

        with self._lock:
            self._queue = deque(t for t in self._queue if t.filename != filename)
            task = QueueTask(
                filename=filename,
                action=act,
                instruction=instruction.strip(),
                variant_id=variant_id.strip(),
                use_existing_optimized=bool(use_existing_optimized),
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

            labels = {
                "refine": "二次微调",
                "optimize_only": "AI 优化用户词",
                "suggest_actions": "AI 生成动作候选",
                "suggest_dialogues": "AI 生成台词候选",
                "suggest_constraints": "AI 生成动作+台词候选",
                "generate": "单张生成 H3",
            }
            self._log(f"已加入{labels[act]}任务: {filename}")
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

    def _set_stage(self, stage: str) -> None:
        with self._lock:
            self._current_stage = stage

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
                        self._current_stage = ""
                    else:
                        paused = False
                        task = None

                if paused:
                    time.sleep(0.4)
                    continue

                if task is None:
                    break

                cfg = self.config_store.load()
                item = self.project_store.get_item(task.filename)

                if not item:
                    with self._lock:
                        self._skipped_in_run += 1
                        self._current_file = ""
                        self._current_action = ""
                        self._current_stage = ""
                    continue

                if task.skip_if_locked and item.locked:
                    with self._lock:
                        self._skipped_in_run += 1
                        self._current_file = ""
                        self._current_action = ""
                        self._current_stage = ""
                    self._log(f"跳过已锁定图片: {task.filename}")
                    continue

                prev_status = item.status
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
                        restore_st = (
                            "pending"
                            if (task.force_reoptimize or prev_status == "pending")
                            else ("done" if item.prompt_en else "pending")
                        )
                        self.project_store.set_status(
                            task.filename,
                            restore_st,
                            "",
                        )
                        break

                    active_model = health.get("active_model", "")
                    image_path = Path(item.image_path)

                    if task.action == "optimize_only":
                        self._run_optimize_only(cfg, item, image_path, active_model, prev_status)
                    elif task.action == "suggest_actions":
                        self._run_suggest_constraints(cfg, item, image_path, "action", active_model, prev_status)
                    elif task.action == "suggest_dialogues":
                        self._run_suggest_constraints(cfg, item, image_path, "dialogue", active_model, prev_status)
                    elif task.action == "suggest_constraints":
                        self._run_suggest_constraints(cfg, item, image_path, "both", active_model, prev_status)
                    elif task.action == "refine":
                        self._run_refine(cfg, item, image_path, task, active_model)
                    else:
                        self._run_generate(cfg, item, image_path, task, active_model)

                    with self._lock:
                        self._completed_in_run += 1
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
                        self._current_stage = ""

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
                self._current_stage = ""

    def _run_optimize_only(
        self,
        cfg: Any,
        item: Any,
        image_path: Path,
        active_model: str,
        prev_status: str,
    ) -> None:
        count = max(1, int(cfg.variants_per_prompt))
        self._set_stage(f"阶段 1：AI 优化用户词（{count} 条）")
        self._log(f"开始 AI 优化用户词: {item.filename}（目标 {count} 条）")

        optimizer_sys = self.config_store.read_optimizer_prompt()
        opt_user = compose_optimizer_instruction(
            global_prompt=cfg.global_user_prompt,
            custom_prompt=build_combined_custom_prompt(item),
            custom_mode=cfg.custom_prompt_mode,
            count=count,
        )
        self._set_streaming_optimize(item.filename, "", [])
        try:
            opt_res = self.strata_client.optimize_user_prompts(
                cfg=cfg,
                optimizer_system_prompt=optimizer_sys,
                image_path=image_path,
                user_text=opt_user,
                count=count,
                model_override=active_model,
                on_progress=lambda raw, ideas: self._set_streaming_optimize(item.filename, raw, ideas),
                stop_event=self._stop_event,
            )
            self.project_store.save_optimized_prompts(item.filename, opt_res.ideas)
        finally:
            self._clear_streaming()
        restored = "done" if item.prompt_en else (prev_status if prev_status != "running" else "pending")
        self.project_store.set_status(item.filename, restored, "")
        self._log(f"用户词优化完成: {item.filename}（共 {len(opt_res.ideas)} 条，耗时 {opt_res.elapsed_sec}s）")

    def _run_suggest_constraints(
        self,
        cfg: Any,
        item: Any,
        image_path: Path,
        target: str,
        active_model: str,
        prev_status: str,
    ) -> None:
        stage_names = {
            "action": "AI 生成 3-5 个动作候选",
            "dialogue": "AI 生成 3-5 个台词候选",
            "both": "AI 生成动作 + 台词候选（各 3-5 个）",
        }
        self._set_stage(stage_names.get(target, "AI 生成限定候选"))
        self._log(f"开始{stage_names.get(target, '生成限定候选')}: {item.filename}")

        self._set_streaming_suggest(item.filename, target, "", [], [])
        try:
            res = self.strata_client.suggest_constraints(
                cfg=cfg,
                image_path=image_path,
                target=target,
                count=4,
                existing_action=item.action_prompt,
                existing_dialogue=item.dialogue_prompt,
                existing_custom=item.custom_prompt,
                action_system_prompt=self.config_store.read_action_suggester_prompt(),
                dialogue_system_prompt=self.config_store.read_dialogue_suggester_prompt(),
                model_override=active_model,
                on_progress=lambda raw, acts, dlgs: self._set_streaming_suggest(
                    item.filename, target, raw, acts, dlgs
                ),
                stop_event=self._stop_event,
            )
            self.project_store.save_constraint_candidates(
                item.filename,
                action_candidates=res.actions if target in ("action", "both") and res.actions else None,
                dialogue_candidates=res.dialogues if target in ("dialogue", "both") and res.dialogues else None,
            )
        finally:
            self._clear_streaming()
        restored = "done" if item.prompt_en else (prev_status if prev_status != "running" else "pending")
        self.project_store.set_status(item.filename, restored, "")
        self._log(
            f"限定候选生成完成: {item.filename}（动作 {len(res.actions)} 条 / 台词 {len(res.dialogues)} 条，耗时 {res.elapsed_sec}s）"
        )

    def _generate_with_auto_retry(
        self,
        *,
        cfg: Any,
        system_prompt: str,
        image_path: Path,
        user_text: str,
        active_model: str,
        label: str,
        filename: str = "",
        stage: str = "generate_h3",
        variant_label: str = "",
    ) -> GenerationResult:
        stream_cb = (
            (lambda raw, en, zh: self._set_streaming_h3(filename, stage, raw, en, zh, variant_label))
            if filename
            else None
        )
        if filename:
            self._set_streaming_h3(filename, stage, "", "", "", variant_label)
        try:
            res = self.strata_client.generate_prompt(
                cfg=cfg,
                system_prompt=system_prompt,
                image_path=image_path,
                user_text=user_text,
                model_override=active_model,
                on_progress=stream_cb,
                stop_event=self._stop_event,
            )
            warnings = list(res.warnings) if res.warnings else validate_h3_prompt(res.prompt_en, res.finish_reason)
            res.warnings = warnings

            if not warnings or not getattr(cfg, "auto_retry_on_format_warning", True) or self._stop_event.is_set():
                return res

            self._log(f"格式体检发现告警 [{label}]: {'；'.join(warnings)} -> 自动重试 1 次...")
            retry_max_tokens = None
            if (res.finish_reason or "").lower() == "length" or any("截断" in w for w in warnings):
                retry_max_tokens = min(32768, max(8192, int(cfg.max_tokens) + 2048))

            retry_user_text = (
                f"{user_text}\n\n"
                "CRITICAL FORMAT CORRECTION (previous attempt had format issues: "
                f"{'; '.join(warnings)}):\n"
                "1. Start the English prompt with the exact first-frame alignment line containing <Picture 1> and 0.00 seconds.\n"
                "2. Include all three exact lowercase headers: integrated_multimodal_description:, overall_soundscape:, non_diegetic_music:.\n"
                "3. Strictly separate the English prompt and Chinese translation using ===H3_PROMPT_EN=== and ===TRANSLATION_ZH===."
            )
            try:
                if filename:
                    self._set_streaming_h3(filename, stage, "", "", "", f"{variant_label} (重试)".strip())
                retry_res = self.strata_client.generate_prompt(
                    cfg=cfg,
                    system_prompt=system_prompt,
                    image_path=image_path,
                    user_text=retry_user_text,
                    model_override=active_model,
                    max_tokens_override=retry_max_tokens,
                    on_progress=stream_cb,
                    stop_event=self._stop_event,
                )
                retry_warns = (
                    list(retry_res.warnings)
                    if retry_res.warnings
                    else validate_h3_prompt(retry_res.prompt_en, retry_res.finish_reason)
                )
                retry_res.warnings = retry_warns
                if len(retry_warns) <= len(warnings):
                    if not retry_warns:
                        self._log(f"自动重试通过体检 [{label}] ✓")
                    else:
                        self._log(f"自动重试后仍有告警 [{label}]: {'；'.join(retry_warns)}（已保留结果）")
                    return retry_res
                self._log(f"自动重试未优于首次结果 [{label}]，保留首次结果。")
                return res
            except Exception as exc:
                self._log(f"自动重试调用失败 [{label}]: {exc}，保留首次结果。")
                return res
        finally:
            if filename:
                self._clear_streaming()

    def _run_refine(
        self,
        cfg: Any,
        item: Any,
        image_path: Path,
        task: QueueTask,
        active_model: str,
    ) -> None:
        self._set_stage("AI 二次微调")
        target_variant = None
        if task.variant_id and item.variants:
            for v in item.variants:
                if v.get("variant_id") == task.variant_id:
                    target_variant = v
                    break
        if target_variant is None and item.variants:
            target_variant = item.variants[0]

        current_en = str(target_variant.get("prompt_en")) if target_variant else item.prompt_en
        sys_name = str(target_variant.get("system_prompt_name") or "") if target_variant else ""
        try:
            sys_prompt = (
                self.config_store.read_system_prompt_by_name(sys_name)
                if sys_name
                else self.config_store.read_system_prompt(cfg)
            )
        except FileNotFoundError:
            sys_prompt = self.config_store.read_system_prompt(cfg)

        user_text = compose_refine_instruction(
            current_prompt_en=current_en,
            refine_instruction=task.instruction,
            global_prompt=cfg.global_user_prompt,
            custom_prompt=build_combined_custom_prompt(item),
        )
        self._log(f"开始微调: {item.filename} ({task.variant_id or 'v1'})")
        res = self._generate_with_auto_retry(
            cfg=cfg,
            system_prompt=sys_prompt,
            image_path=image_path,
            user_text=user_text,
            active_model=active_model,
            label=f"{item.filename} 微调",
            filename=item.filename,
            stage="refine_h3",
            variant_label=str(target_variant.get("label") or "微调") if target_variant else "微调",
        )
        if target_variant:
            self.project_store.update_variant(
                item.filename,
                str(target_variant.get("variant_id", "v1")),
                prompt_en=res.prompt_en,
                prompt_zh=res.prompt_zh,
                model=res.model,
                elapsed_sec=res.elapsed_sec,
                warnings=res.warnings,
                touch_generated_at=True,
            )
        else:
            self.project_store.save_generation_result(
                item.filename,
                prompt_en=res.prompt_en,
                prompt_zh=res.prompt_zh,
                model=res.model,
                elapsed_sec=res.elapsed_sec,
                warnings=res.warnings,
            )
        self._log(f"微调完成: {item.filename}（耗时 {res.elapsed_sec}s）")

    def _run_generate(
        self,
        cfg: Any,
        item: Any,
        image_path: Path,
        task: QueueTask,
        active_model: str,
    ) -> None:
        selected_sys = list(cfg.selected_system_prompts or [])
        if not selected_sys:
            avail = self.config_store.list_system_prompts()
            if avail:
                selected_sys = [avail[0]["name"]]
        count = max(1, int(cfg.variants_per_prompt))

        opt_ideas: list[str] = []
        should_optimize = bool(cfg.optimize_user_prompt or getattr(cfg, "auto_optimize_custom_prompt", False))
        if task.use_existing_optimized and item.optimized_prompts:
            opt_ideas = list(item.optimized_prompts)
            self._log(f"复用已审阅的 {len(opt_ideas)} 条优化用户词: {item.filename}")
        elif (
            should_optimize
            and not task.force_reoptimize
            and getattr(cfg, "auto_optimize_custom_prompt", False)
            and item.optimized_prompts
            and not cfg.optimize_user_prompt
        ):
            opt_ideas = list(item.optimized_prompts)
            self._log(f"复用已自动优化的 {len(opt_ideas)} 条用户词: {item.filename}")
        elif should_optimize:
            self._set_stage(f"阶段 1：AI 优化用户词（{count} 条）")
            self._log(f"阶段 1 优化用户词: {item.filename}（目标 {count} 条）")
            optimizer_sys = self.config_store.read_optimizer_prompt()
            opt_user = compose_optimizer_instruction(
                global_prompt=cfg.global_user_prompt,
                custom_prompt=build_combined_custom_prompt(item),
                custom_mode=cfg.custom_prompt_mode,
                count=count,
            )
            self._set_streaming_optimize(item.filename, "", [])
            try:
                opt_res = self.strata_client.optimize_user_prompts(
                    cfg=cfg,
                    optimizer_system_prompt=optimizer_sys,
                    image_path=image_path,
                    user_text=opt_user,
                    count=count,
                    model_override=active_model,
                    on_progress=lambda raw, ideas: self._set_streaming_optimize(item.filename, raw, ideas),
                    stop_event=self._stop_event,
                )
                opt_ideas = opt_res.ideas
                self.project_store.save_optimized_prompts(item.filename, opt_ideas)
            finally:
                self._clear_streaming()
            self._log(f"阶段 1 完成: {item.filename}（产出 {len(opt_ideas)} 条用户词，耗时 {opt_res.elapsed_sec}s）")

        if self._stop_event.is_set():
            self.project_store.set_status(
                item.filename,
                "pending" if task.force_reoptimize else ("done" if item.prompt_en else "pending"),
                "",
            )
            return

        # Build Stage-2 jobs
        jobs: list[tuple[str, str, int, int, str]] = []
        for sys_name in selected_sys:
            if opt_ideas:
                for idx, idea_text in enumerate(opt_ideas, start=1):
                    jobs.append((sys_name, idea_text, idx, len(opt_ideas), Path(sys_name).stem))
            else:
                for idx in range(1, count + 1):
                    jobs.append((sys_name, "", idx, count, Path(sys_name).stem))

        variants_out: list[dict[str, Any]] = []
        total_jobs = len(jobs)
        for j_idx, (sys_name, idea_text, v_idx, v_total, sys_stem) in enumerate(jobs, start=1):
            if self._stop_event.is_set():
                break
            self._set_stage(f"阶段 2：生成 H3（{j_idx}/{total_jobs} · {sys_stem}）")
            sys_prompt = self.config_store.read_system_prompt_by_name(sys_name)
            user_text = compose_user_instruction(
                global_prompt=cfg.global_user_prompt,
                custom_prompt=build_combined_custom_prompt(item),
                custom_mode=cfg.custom_prompt_mode,
                optimized_prompt=idea_text,
                variation_index=v_idx,
                variation_total=v_total,
            )
            self._log(f"阶段 2 生成 H3 [{j_idx}/{total_jobs}]: {item.filename} · {sys_stem}")
            label = f"{sys_stem} #{v_idx}" if v_total > 1 else sys_stem
            res = self._generate_with_auto_retry(
                cfg=cfg,
                system_prompt=sys_prompt,
                image_path=image_path,
                user_text=user_text,
                active_model=active_model,
                label=f"{item.filename} · {sys_stem}",
                filename=item.filename,
                stage="generate_h3",
                variant_label=label,
            )
            variants_out.append(
                {
                    "variant_id": f"v{j_idx}",
                    "label": label,
                    "system_prompt_name": sys_name,
                    "optimized_user_prompt": idea_text,
                    "prompt_en": res.prompt_en,
                    "prompt_zh": res.prompt_zh,
                    "warnings": res.warnings,
                    "model": res.model,
                    "elapsed_sec": res.elapsed_sec,
                }
            )

        if variants_out:
            self.project_store.save_variants_result(
                item.filename,
                variants=variants_out,
                optimized_prompts=opt_ideas if opt_ideas else None,
            )
            total_t = round(sum(float(v["elapsed_sec"]) for v in variants_out), 2)
            self._log(f"完成: {item.filename}（共 {len(variants_out)} 条 H3 提示词，耗时 {total_t}s）")
        else:
            self.project_store.set_status(
                item.filename,
                "pending" if task.force_reoptimize else ("done" if item.prompt_en else "pending"),
                "",
            )
