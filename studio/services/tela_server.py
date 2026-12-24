# -*- coding: utf-8 -*-
"""Resident `tela serve` daemon manager and safe CLI-to-HTTP translator."""

from __future__ import annotations

import atexit
import base64
import mimetypes
import os
from pathlib import Path
import secrets
import subprocess
import threading
import time
from typing import Any, Callable

import requests

from studio.core.config_store import _tela_runtime_env, load_config
from studio.core.context import BIN_DIR, TELA_EXE, app_attr, no_window_flags
from studio.core.hardware_doctor import inject_nvidia_cuda_paths, tela_working_dir

# Startup-only options accepted by `tela serve` (rejected per-request over HTTP).
_SERVE_STARTUP_VALUE_FLAGS: frozenset[str] = frozenset({
    "--quant",
    "--text-encoder",
    "--vram-budget",
    "--ram-budget",
    "--cuda-graph",
    "--spill-dir",
    "--gpu-limit",
    "--video-vae",
    "--audio-vae",
})

# CLI flags ignored when translating to HTTP (handled by server config or output staging).
_IGNORED_CLI_VALUE_FLAGS: frozenset[str] = frozenset({
    "--models",
    "--device",
    "--metadata",
    "--name",
    "--out",
    "-o",
    "--width",
    "--height",
})

_IGNORED_CLI_BOOL_FLAGS: frozenset[str] = frozenset({
    "--offline",
})

# Complex CLI-only flags that should transparently fall back to `tela render`.
_UNSUPPORTED_CLI_FLAGS: frozenset[str] = frozenset({
    "--shots",
    "--canvas",
    "--mask",
    "--dub",
    "--extend",
    "--controlnet",
    "--control",
    "--dwd-adapter",
    "--latent-upscaler",
    "--upscaler",
    "--stop-after-step",
    "--resume-step",
    "--refmod",
    "--dial",
    "--plato-key",
    "--remake",
    "--pins",
    "--keyframe-until",
    "--facefix",
    "--diff-diffusion",
    "--spectral",
    "--guidance",
    "--slg",
    "--spark-reblock-reuse",
    "--window-frames",
    "--window-blend",
    "--window-rope",
    "--ref-cache",
    "--ref-vlm-drop",
    "--image-vae",
    "--request",
    "--save-request",
    "--from",
    "--preset",
    "--input",
    "-i",
    "--refiner-residency",
    "--strict-fastpath",
    "--swiglu-quant",
})

_IMAGE_EXTS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})

_VIDEO_HTTP_KEY_MAP: dict[str, str] = {
    "--checkpoint": "model",
    "--prompt": "prompt",
    "--prompt-neg": "prompt_neg",
    "--size": "size",
    "--frames": "frames",
    "--seed": "seed",
    "--steps": "steps",
    "--sampler": "sampler",
    "--cfg": "cfg",
    "--shift": "shift",
    "--knots": "knots",
    "--audio": "audio",
    "--spark": "spark",
    "--spark-tau": "spark_tau",
    "--spark-warmup": "spark_warmup",
    "--spark-min-rows": "spark_min_rows",
    "--step-cache": "step_cache",
    "--crf": "crf",
    "--pix-fmt": "pix_fmt",
    "--video-codec": "video_codec",
    "--video-preset": "video_preset",
    "--window-overlap": "window_overlap",
}

_IMAGE_HTTP_KEY_MAP: dict[str, str] = {
    "--checkpoint": "model",
    "--prompt": "prompt",
    "--prompt-neg": "prompt_neg",
    "--size": "size",
    "--seed": "seed",
    "--steps": "steps",
    "--sampler": "sampler",
    "--cfg": "cfg",
    "--shift": "shift",
    "--knots": "knots",
}

_INT_KEYS: frozenset[str] = frozenset({
    "frames",
    "seed",
    "steps",
    "crf",
    "spark_min_rows",
    "window_overlap",
})
_FLOAT_KEYS: frozenset[str] = frozenset({
    "cfg",
    "spark_tau",
    "spark_warmup",
})


class TelaServeFallbackError(RuntimeError):
    """Raised when `tela serve` rejects a request and CLI fallback is safe."""


def _read_prompt_arg(val: str) -> str:
    s = str(val or "")
    if s.startswith("@") and len(s) > 1:
        p = Path(s[1:])
        if p.is_file():
            return p.read_text(encoding="utf-8", errors="replace")
    return s


def _file_to_data_uri(raw_path: str) -> tuple[str | None, str]:
    p = Path(str(raw_path or "").strip())
    if not p.is_file():
        return None, f"找不到参考文件：{p}"
    if p.suffix.lower() not in _IMAGE_EXTS:
        return None, f"常驻模式暂不支持非图片参考文件：{p.name}"
    mime, _ = mimetypes.guess_type(str(p))
    if not mime or not mime.startswith("image/"):
        mime = "image/png"
    try:
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{b64}", ""
    except OSError as exc:
        return None, f"读取参考图片失败：{exc}"


def _parse_ref_path_and_suffix(spec: str) -> tuple[str, str]:
    """Splits a `tela --ref <path>[:modifier...]` spec safely on Windows drive letters."""
    s = str(spec or "").strip()
    start_idx = 2 if (len(s) >= 2 and s[1] == ":" and s[0].isalpha()) else 0
    colon = s.find(":", start_idx)
    if colon == -1:
        return s, ""
    return s[:colon], s[colon:]


def _coerce_scalar(key: str, raw: str) -> Any:
    if key in _INT_KEYS:
        try:
            return int(raw)
        except ValueError:
            return raw
    if key in _FLOAT_KEYS:
        try:
            return float(raw)
        except ValueError:
            return raw
    return raw


def translate_tela_render_cmd_to_serve(
    cmd: list[str],
) -> tuple[str | None, dict[str, Any] | None, list[str], str | None, str]:
    """Translates a `tela render ...` CLI command into a `tela serve` HTTP request.

    Returns `(endpoint, payload, startup_flags, out_path, fallback_reason)`.
    When `endpoint` is `None`, callers must fall back to executing `cmd` via CLI.
    """
    if len(cmd) < 2 or str(cmd[1]).strip().lower() != "render":
        return None, None, [], None, "非 tela render 命令"

    out_path: str | None = None
    width_val: str = ""
    height_val: str = ""
    startup_flags: list[str] = []
    loras: list[str] = []
    refs: list[str] = []
    payload: dict[str, Any] = {}
    is_image_output = False

    i = 2
    n = len(cmd)
    while i < n:
        tok = str(cmd[i])
        if not tok.startswith("-"):
            return None, None, [], None, f"包含未识别的位置参数 {tok}"

        if tok in _IGNORED_CLI_BOOL_FLAGS:
            i += 1
            continue

        if tok in _UNSUPPORTED_CLI_FLAGS:
            return None, None, [], None, f"包含常驻模式暂未映射的参数 {tok}"

        if tok in ("-o", "--out"):
            if i + 1 >= n:
                return None, None, [], None, "缺少输出路径参数"
            out_path = str(cmd[i + 1])
            is_image_output = Path(out_path).suffix.lower() in _IMAGE_EXTS
            i += 2
            continue

        if tok == "--width" and i + 1 < n:
            width_val = str(cmd[i + 1])
            i += 2
            continue
        if tok == "--height" and i + 1 < n:
            height_val = str(cmd[i + 1])
            i += 2
            continue

        if tok in _SERVE_STARTUP_VALUE_FLAGS:
            if i + 1 >= n:
                return None, None, [], None, f"参数 {tok} 缺少值"
            startup_flags.extend([tok, str(cmd[i + 1])])
            i += 2
            continue

        if tok in _IGNORED_CLI_VALUE_FLAGS:
            i += 2
            continue

        if tok == "--lora":
            if i + 1 >= n:
                return None, None, [], None, "参数 --lora 缺少值"
            val = str(cmd[i + 1]).strip()
            if val and val.lower() != "none":
                loras.append(val)
            i += 2
            continue

        if tok == "--ref":
            if i + 1 >= n:
                return None, None, [], None, "参数 --ref 缺少值"
            ref_path, ref_mod = _parse_ref_path_and_suffix(str(cmd[i + 1]))
            if ref_mod:
                return None, None, [], None, f"常驻模式暂不支持带修饰符的参考图参数（{ref_mod}）"
            data_uri, err = _file_to_data_uri(ref_path)
            if not data_uri:
                return None, None, [], None, err
            refs.append(data_uri)
            i += 2
            continue

        if tok in ("--first-frame", "--last-frame"):
            if i + 1 >= n:
                return None, None, [], None, f"参数 {tok} 缺少值"
            data_uri, err = _file_to_data_uri(str(cmd[i + 1]))
            if not data_uri:
                return None, None, [], None, err
            key = "first_frame" if tok == "--first-frame" else "last_frame"
            payload[key] = data_uri
            i += 2
            continue

        if tok == "--audio":
            if i + 1 >= n:
                return None, None, [], None, "参数 --audio 缺少值"
            aud = str(cmd[i + 1]).strip()
            if aud.lower() not in ("forced", "generate", "none"):
                return None, None, [], None, "常驻模式暂不支持自定义外部音频文件 (--audio <path>)"
            payload["audio"] = aud.lower()
            i += 2
            continue

        if tok in _VIDEO_HTTP_KEY_MAP:
            if i + 1 >= n:
                return None, None, [], None, f"参数 {tok} 缺少值"
            raw_v = str(cmd[i + 1])
            key = _VIDEO_HTTP_KEY_MAP[tok]
            if tok in ("--prompt", "--prompt-neg"):
                raw_v = _read_prompt_arg(raw_v)
            payload[key] = _coerce_scalar(key, raw_v)
            i += 2
            continue

        return None, None, [], None, f"包含常驻模式暂未映射的参数 {tok}"

    if "size" not in payload and width_val and height_val:
        payload["size"] = f"{width_val}x{height_val}"

    if not out_path:
        return None, None, [], None, "缺少输出路径 (-o)"
    if not str(payload.get("prompt") or "").strip():
        return None, None, [], None, "缺少提示词 (--prompt)"

    if is_image_output:
        if refs or "first_frame" in payload or "last_frame" in payload:
            return None, None, [], None, "带参考图生图暂回退至 tela render"
        img_payload: dict[str, Any] = {"response_format": "b64_json"}
        for cli_k, http_k in _IMAGE_HTTP_KEY_MAP.items():
            if http_k in payload:
                img_payload[http_k] = payload[http_k]
        if loras:
            img_payload["lora"] = loras[0] if len(loras) == 1 else loras
        return "/v1/images/generations", img_payload, startup_flags, out_path, ""

    if not str(payload.get("model") or "").strip():
        return None, None, [], None, "未显式指定底座模型 (--checkpoint)，自动回退至 tela render"
    if refs:
        payload["refs"] = refs
    if loras:
        payload["lora"] = loras[0] if len(loras) == 1 else loras
    return "/v1/videos", payload, startup_flags, out_path, ""


class TelaServeManager:
    """Manages a single local `tela serve` subprocess bound to 127.0.0.1."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[Any] | None = None
        self._api_key: str = ""
        self._sig: tuple[Any, ...] | None = None
        self._port: int = 8765
        self._idle_unload_seconds: int = 300
        self._last_error: str = ""
        atexit.register(self._safe_atexit_stop)

    def _safe_atexit_stop(self) -> None:
        try:
            self.stop()
        except Exception:
            pass

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._port}"

    def _headers(self) -> dict[str, str]:
        hdrs: dict[str, str] = {"Accept": "application/json"}
        if self._api_key:
            hdrs["Authorization"] = f"Bearer {self._api_key}"
        return hdrs

    def _is_proc_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _build_sig(
        self,
        cfg: dict[str, Any],
        tela_exe: Path,
        startup_flags: list[str] | None = None,
    ) -> tuple[Any, ...]:
        port = int(cfg.get("tela_serve_port") or 8765)
        idle_s = max(0, int(cfg.get("tela_serve_idle_unload") or 0))
        models_dir = str(cfg.get("models_dir") or "").strip()
        device = max(0, int(cfg.get("gpu_device") or 0))
        extra = tuple(str(x) for x in (startup_flags or ()))
        return (str(tela_exe), models_dir, port, idle_s, device, extra)

    def _fetch_health(self, timeout: float = 1.5) -> dict[str, Any] | None:
        try:
            r = requests.get(f"{self.base_url}/health", headers=self._headers(), timeout=timeout)
            if r.status_code == 200:
                data = r.json()
                return data if isinstance(data, dict) else None
        except Exception:
            return None
        return None

    def status(self, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        c = cfg if isinstance(cfg, dict) else app_attr("load_config", load_config)()
        enabled = bool(c.get("tela_serve_enabled", False))
        cfg_port = int(c.get("tela_serve_port") or 8765)
        cfg_idle = max(0, int(c.get("tela_serve_idle_unload") or 0))
        with self._lock:
            alive = self._is_proc_alive()
            pid = self._proc.pid if alive and self._proc is not None else None
            port = self._port if alive else cfg_port
            idle_s = self._idle_unload_seconds if alive else cfg_idle
            last_error = self._last_error
        health = self._fetch_health(timeout=1.2) if alive else None
        residency = health.get("residency") if isinstance(health, dict) else None
        return {
            "enabled": enabled,
            "running": bool(alive and health is not None),
            "starting": bool(alive and health is None),
            "pid": pid,
            "port": port,
            "url": f"http://127.0.0.1:{port}",
            "idle_unload_seconds": int(health.get("idle_unload_seconds", idle_s)) if isinstance(health, dict) else idle_s,
            "vram_loaded": bool(health.get("vram_loaded", False)) if isinstance(health, dict) else False,
            "ready": bool(health.get("ready", False)) if isinstance(health, dict) else False,
            "gpu": str(health.get("gpu") or "") if isinstance(health, dict) else "",
            "version": str(health.get("version") or "") if isinstance(health, dict) else "",
            "vram_free_mb": health.get("vram_free_mb") if isinstance(health, dict) else None,
            "vram_total_mb": health.get("vram_total_mb") if isinstance(health, dict) else None,
            "jobs_in_progress": int(health.get("jobs_in_progress", 0)) if isinstance(health, dict) else 0,
            "jobs_queued": int(health.get("jobs_queued", 0)) if isinstance(health, dict) else 0,
            "renders": int(health.get("renders", 0)) if isinstance(health, dict) else 0,
            "residency": residency if isinstance(residency, dict) else {},
            "last_error": last_error,
        }

    def ensure_started(
        self,
        cfg: dict[str, Any] | None = None,
        *,
        startup_flags: list[str] | None = None,
        wait_timeout: float = 15.0,
    ) -> dict[str, Any]:
        c = cfg if isinstance(cfg, dict) else app_attr("load_config", load_config)()
        tela_exe = Path(app_attr("TELA_EXE", TELA_EXE))
        bin_dir = Path(app_attr("BIN_DIR", BIN_DIR))
        if not tela_exe.is_file():
            with self._lock:
                self._last_error = f"找不到 tela 内核可执行文件：{tela_exe}"
            raise RuntimeError(self._last_error)

        sig = self._build_sig(c, tela_exe, startup_flags=startup_flags)
        with self._lock:
            if self._is_proc_alive() and self._sig == sig:
                health = self._fetch_health(timeout=1.5)
                if health is not None:
                    return self.status(c)
            if self._is_proc_alive():
                self._stop_locked()

            port = int(sig[2])
            idle_s = int(sig[3])
            models_dir = str(sig[1])
            device = int(sig[4])
            extra_flags = list(sig[5])
            self._port = port
            self._idle_unload_seconds = idle_s
            self._api_key = secrets.token_urlsafe(24)
            self._last_error = ""

            cmd = [
                str(tela_exe),
                "serve",
                "--listen",
                f"127.0.0.1:{port}",
                "--api-key",
                self._api_key,
                "--start-free",
            ]
            if idle_s > 0:
                cmd += ["--idle-unload-seconds", str(idle_s)]
            if models_dir:
                cmd += ["--models", models_dir]
            if device > 0:
                cmd += ["--device", str(device)]
            cmd.extend(extra_flags)

            try:
                app_attr("inject_nvidia_cuda_paths", inject_nvidia_cuda_paths)()
            except Exception:
                pass
            env = dict(app_attr("_tela_runtime_env", _tela_runtime_env)(c))
            merged_env = dict(os.environ, **env)
            work_dir = tela_working_dir(tela_exe=tela_exe, bin_dir=bin_dir)
            cflags = no_window_flags(subprocess, os)

            try:
                self._proc = subprocess.Popen(
                    cmd,
                    cwd=str(work_dir),
                    env=merged_env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=cflags,
                )
                self._sig = sig
            except Exception as exc:
                self._proc = None
                self._sig = None
                self._last_error = f"启动 tela serve 失败：{exc}"
                raise RuntimeError(self._last_error) from exc

        deadline = time.monotonic() + max(2.0, float(wait_timeout))
        while time.monotonic() < deadline:
            with self._lock:
                if not self._is_proc_alive():
                    err_out = ""
                    try:
                        if self._proc is not None and self._proc.stderr is not None:
                            err_out = (self._proc.stderr.read() or "").strip()
                    except Exception:
                        pass
                    self._proc = None
                    self._sig = None
                    self._last_error = f"tela serve 提前退出：{err_out[-400:] if err_out else '请检查端口是否被占用'}"
                    raise RuntimeError(self._last_error)
            health = self._fetch_health(timeout=1.0)
            if health is not None:
                return self.status(c)
            time.sleep(0.25)

        self.stop()
        with self._lock:
            self._last_error = f"等待 tela serve 就绪超时（{int(wait_timeout)}s）"
        raise RuntimeError(self._last_error)

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._sig = None
        self._api_key = ""
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
        except Exception:
            pass

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_locked()
        return self.status()

    def submit_video_job(
        self,
        payload: dict[str, Any],
        out_path: Path,
        *,
        cfg: dict[str, Any] | None = None,
        startup_flags: list[str] | None = None,
        log_cb: Callable[[str], None] | None = None,
        cancel_cb: Callable[[], bool] | None = None,
        poll_interval: float = 0.5,
    ) -> dict[str, Any]:
        """Submits a video generation job to `tela serve` and downloads the result MP4."""
        logger = log_cb or (lambda _m: None)
        self.ensure_started(cfg, startup_flags=startup_flags)
        hdrs = {**self._headers(), "Content-Type": "application/json"}
        resp = requests.post(f"{self.base_url}/v1/videos", json=payload, headers=hdrs, timeout=30)
        if resp.status_code in (400, 404, 405, 501):
            raise TelaServeFallbackError(
                f"tela serve 拒绝请求 (HTTP {resp.status_code}): {resp.text[:300]}"
            )
        if resp.status_code not in (200, 201, 202):
            raise RuntimeError(f"tela serve 提交失败 (HTTP {resp.status_code}): {resp.text[:300]}")
        job = resp.json()
        job_id = str(job.get("id") or "").strip()
        if not job_id:
            raise RuntimeError(f"tela serve 未返回任务 ID：{job}")
        logger(f"  [tela serve] 已提交常驻任务 {job_id}（model={payload.get('model')}），等待推理完成...")

        try:
            last_status = ""
            while True:
                if cancel_cb and cancel_cb():
                    try:
                        requests.delete(f"{self.base_url}/v1/videos/{job_id}", headers=self._headers(), timeout=5)
                    except Exception:
                        pass
                    raise RuntimeError("任务已取消")
                st_resp = requests.get(f"{self.base_url}/v1/videos/{job_id}", headers=self._headers(), timeout=15)
                if st_resp.status_code != 200:
                    raise RuntimeError(f"查询任务状态失败 (HTTP {st_resp.status_code}): {st_resp.text[:200]}")
                st_data = st_resp.json()
                status = str(st_data.get("status") or "").lower()
                if status and status != last_status:
                    last_status = status
                    logger(f"  [tela serve] 任务状态：{status}")
                if status in ("completed", "succeeded", "done"):
                    break
                if status in ("failed", "error", "cancelled", "canceled"):
                    err_msg = st_data.get("error") or st_data.get("message") or status
                    raise RuntimeError(f"tela serve 渲染失败：{err_msg}")
                time.sleep(max(0.1, float(poll_interval)))

            dl_resp = requests.get(
                f"{self.base_url}/v1/videos/{job_id}/content",
                headers=self._headers(),
                stream=True,
                timeout=60,
            )
            if dl_resp.status_code != 200:
                raise RuntimeError(f"下载成片失败 (HTTP {dl_resp.status_code}): {dl_resp.text[:200]}")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = out_path.with_suffix(out_path.suffix + ".part")
            with open(tmp, "wb") as f:
                for chunk in dl_resp.iter_content(chunk_size=1024 * 512):
                    if chunk:
                        f.write(chunk)
            tmp.replace(out_path)
            logger(f"  [tela serve] ✓ 成片已保存：{out_path}")
            return {"ok": True, "job_id": job_id, "output_path": str(out_path)}
        finally:
            try:
                requests.delete(f"{self.base_url}/v1/videos/{job_id}", headers=self._headers(), timeout=5)
            except Exception:
                pass

    def submit_image_job(
        self,
        payload: dict[str, Any],
        out_path: Path,
        *,
        cfg: dict[str, Any] | None = None,
        startup_flags: list[str] | None = None,
        log_cb: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Submits a text-to-image job to `tela serve` and writes the returned image bytes."""
        logger = log_cb or (lambda _m: None)
        self.ensure_started(cfg, startup_flags=startup_flags)
        hdrs = {**self._headers(), "Content-Type": "application/json"}
        logger(f"  [tela serve] 正在通过常驻服务生成图像（model={payload.get('model') or 'default'}）...")
        resp = requests.post(f"{self.base_url}/v1/images/generations", json=payload, headers=hdrs, timeout=300)
        if resp.status_code in (400, 404, 405, 501):
            raise TelaServeFallbackError(
                f"tela serve 拒绝图像请求 (HTTP {resp.status_code}): {resp.text[:300]}"
            )
        if resp.status_code != 200:
            raise RuntimeError(f"tela serve 图像生成失败 (HTTP {resp.status_code}): {resp.text[:300]}")
        data = resp.json()
        items = data.get("data") or []
        if not items or not isinstance(items[0], dict) or not items[0].get("b64_json"):
            raise RuntimeError("tela serve 图像返回缺少 b64_json 数据")
        raw = base64.b64decode(items[0]["b64_json"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(out_path.suffix + ".part")
        tmp.write_bytes(raw)
        tmp.replace(out_path)
        logger(f"  [tela serve] ✓ 图像已保存：{out_path}")
        return {"ok": True, "output_path": str(out_path)}

    def try_run_render_cmd(
        self,
        cmd: list[str],
        *,
        cfg: dict[str, Any] | None = None,
        log_cb: Callable[[str], None] | None = None,
        cancel_cb: Callable[[], bool] | None = None,
    ) -> int | None:
        """Runs a `tela render` command via `tela serve` when enabled & supported.

        Returns `0` on success, `1` on hard render/cancel failure, or `None` when
        caller should fall back to executing `cmd` with the CLI subprocess.
        """
        c = cfg if isinstance(cfg, dict) else app_attr("load_config", load_config)()
        if not bool(c.get("tela_serve_enabled", False)):
            return None
        logger = log_cb or (lambda _m: None)
        endpoint, payload, startup_flags, out_path_s, reason = translate_tela_render_cmd_to_serve(cmd)
        if not endpoint or payload is None or not out_path_s:
            logger(f"  [tela serve] {reason}，自动回退至 tela render。")
            return None

        out_path = Path(out_path_s)
        try:
            if endpoint == "/v1/videos":
                self.submit_video_job(
                    payload,
                    out_path,
                    cfg=c,
                    startup_flags=startup_flags,
                    log_cb=logger,
                    cancel_cb=cancel_cb,
                )
            else:
                self.submit_image_job(
                    payload,
                    out_path,
                    cfg=c,
                    startup_flags=startup_flags,
                    log_cb=logger,
                )
            return 0
        except TelaServeFallbackError as fb_exc:
            logger(f"  [tela serve] {fb_exc}，自动回退至 tela render。")
            return None
        except RuntimeError as exc:
            if cancel_cb and cancel_cb():
                logger("  [tela serve] 任务已取消。")
                return 1
            logger(f"  [tela serve] 执行失败：{exc}")
            return 1


TELA_SERVE = TelaServeManager()

__all__ = [
    "TELA_SERVE",
    "TelaServeFallbackError",
    "TelaServeManager",
    "translate_tela_render_cmd_to_serve",
]
