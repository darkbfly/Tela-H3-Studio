import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from studio import app as tela
from studio.routes import system_ops_routes as sr
from studio.services.tela_server import (
    TelaServeFallbackError,
    TelaServeManager,
    translate_tela_render_cmd_to_serve,
)


class _MockTelaServe:
    def __init__(self, *, reject_video_400: bool = False, video_bytes: bytes = b"FAKE_MP4"):
        self.reject_video_400 = reject_video_400
        self.video_bytes = video_bytes
        self.received_posts: list[tuple[str, dict]] = []
        self.deleted_jobs: list[str] = []
        self.poll_count = 0
        self._lock = threading.Lock()
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send_json(self, code: int, obj: dict):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == "/health":
                    self._send_json(200, {
                        "ok": True,
                        "ready": True,
                        "vram_loaded": True,
                        "idle_unload_seconds": 300,
                        "gpu": "MockGPU",
                        "version": "0.5.26",
                        "vram_free_mb": 12000,
                        "vram_total_mb": 16375,
                    })
                    return
                if self.path == "/v1/videos/job_1":
                    with parent._lock:
                        parent.poll_count += 1
                        cnt = parent.poll_count
                    status = "completed" if cnt >= 2 else "running"
                    self._send_json(200, {"id": "job_1", "status": status})
                    return
                if self.path == "/v1/videos/job_1/content":
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Content-Length", str(len(parent.video_bytes)))
                    self.end_headers()
                    self.wfile.write(parent.video_bytes)
                    return
                self._send_json(404, {"error": "not_found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                with parent._lock:
                    parent.received_posts.append((self.path, body))
                if self.path == "/v1/videos":
                    if parent.reject_video_400:
                        self._send_json(400, {"error": {"code": "invalid_request", "message": "unsupported"}})
                        return
                    self._send_json(202, {"id": "job_1", "status": "queued"})
                    return
                if self.path == "/v1/images/generations":
                    png_b64 = base64.b64encode(b"FAKE_PNG").decode("ascii")
                    self._send_json(200, {"data": [{"b64_json": png_b64}]})
                    return
                self._send_json(404, {"error": "not_found"})

            def do_DELETE(self):
                if self.path.startswith("/v1/videos/"):
                    with parent._lock:
                        parent.deleted_jobs.append(self.path)
                    self._send_json(200, {"deleted": True})
                    return
                self._send_json(404, {"error": "not_found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)


class TelaServeTests(unittest.TestCase):
    def test_config_persists_and_validates_tela_serve_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "studio_config.json"
            with patch.object(tela, "CONFIG_FILE", cfg_path), \
                    patch("studio.services.tela_server.TELA_SERVE.ensure_started"):
                r = tela.api_save_settings(tela.SettingsReq(
                    tela_serve_enabled=True,
                    tela_serve_port=18765,
                    tela_serve_idle_unload=600,
                ))
                self.assertTrue(r["ok"])
                cfg = tela.load_config()
                self.assertTrue(cfg["tela_serve_enabled"])
                self.assertEqual(cfg["tela_serve_port"], 18765)
                self.assertEqual(cfg["tela_serve_idle_unload"], 600)
                with self.assertRaises(HTTPException) as ctx:
                    tela.api_save_settings(tela.SettingsReq(tela_serve_port=80))
                self.assertEqual(ctx.exception.status_code, 400)

    def test_translate_standard_video_and_startup_flags_and_prompt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt_file = Path(tmp) / "p.txt"
            prompt_file.write_text("Cinematic waves at sunset", encoding="utf-8")
            ref_img = Path(tmp) / "ref.png"
            ref_img.write_bytes(b"\x89PNGFAKE")
            cmd = [
                "tela.exe", "render",
                "--models", tmp,
                "--device", "0",
                "--checkpoint", "minimax-h3-fl2va-int4.safetensors",
                "--quant", "dit=w4a8",
                "--text-encoder", "te.safetensors",
                "--vram-budget", "12G",
                "--prompt", f"@{prompt_file}",
                "--prompt-neg", "blurry",
                "--size", "1280x736",
                "--frames", "121",
                "--steps", "8",
                "--sampler", "euler",
                "--cfg", "1.0",
                "--shift", "6/3",
                "--audio", "generate",
                "--lora", "lightx2v.safetensors:1.0:branch",
                "--spark", "on",
                "--step-cache", "off",
                "--first-frame", str(ref_img),
                "--crf", "16",
                "--pix-fmt", "yuv420p",
                "--metadata", "embed",
                "-o", str(Path(tmp) / "out.mp4"),
            ]
            ep, payload, startup, out_p, reason = translate_tela_render_cmd_to_serve(cmd)
            self.assertEqual(ep, "/v1/videos")
            self.assertEqual(reason, "")
            self.assertEqual(payload["model"], "minimax-h3-fl2va-int4.safetensors")
            self.assertEqual(payload["prompt"], "Cinematic waves at sunset")
            self.assertEqual(payload["prompt_neg"], "blurry")
            self.assertEqual(payload["frames"], 121)
            self.assertEqual(payload["steps"], 8)
            self.assertEqual(payload["cfg"], 1.0)
            self.assertEqual(payload["audio"], "generate")
            self.assertEqual(payload["lora"], "lightx2v.safetensors:1.0:branch")
            self.assertTrue(payload["first_frame"].startswith("data:image/png;base64,"))
            self.assertIn("--quant", startup)
            self.assertIn("--text-encoder", startup)
            self.assertIn("--vram-budget", startup)
            self.assertTrue(out_p.endswith("out.mp4"))

    def test_translate_ref2va_with_qkv_chunk_window_frames_preview_and_ref_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt_file = Path(tmp) / "p.txt"
            prompt_file.write_text("integrated_multimodal_description: test", encoding="utf-8")
            ref_img = Path(tmp) / "ref.webp"
            ref_img.write_bytes(b"RIFFFAKEWEBP")
            cmd = [
                "tela.exe", "render",
                "--checkpoint", "minimax-h3-ref2va-int4.safetensors",
                "--quant", "dit=w4a8",
                "--quant", "vae-video-dec=int8",
                "--cuda-graph", "auto",
                "--vram-budget", "12gb",
                "--qkv-chunk", "auto",
                "--spark", "on",
                "--lora", "pika_h3_flex_ref2va_v1_bf16.safetensors:1:branch",
                "--lora", "E:/ComfyUI/models/loras/motion.safetensors:0.8:branch",
                "--sampler", "lcm",
                "--cfg", "1.0",
                "--knots", "1,0.5,0",
                "--size", "608x832",
                "--frames", "124",
                "--audio", "generate",
                "--crf", "16",
                "--pix-fmt", "yuv420p",
                "--seed", "873365688",
                "--window-frames", "124",
                "--ref", f"{ref_img}:0.92mp",
                "--video-codec", "auto",
                "--preview", "linear",
                "--prompt", f"@{prompt_file}",
                "-o", str(Path(tmp) / "out.mp4"),
            ]
            ep, payload, startup, out_p, reason = translate_tela_render_cmd_to_serve(cmd)
            self.assertEqual(ep, "/v1/videos")
            self.assertEqual(reason, "")
            self.assertIn("--qkv-chunk", startup)
            self.assertEqual(payload["window_frames"], 124)
            self.assertNotIn("preview", payload)
            self.assertEqual(len(payload["lora"]), 2)
            self.assertIsInstance(payload["refs"][0], dict)
            self.assertEqual(payload["refs"][0]["size"], "0.92mp")
            self.assertTrue(payload["refs"][0]["data"].startswith("data:image/webp;base64,"))
            self.assertTrue(out_p.endswith("out.mp4"))

    def test_translate_unsupported_flags_and_image_t2i(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_mp4 = str(Path(tmp) / "out.mp4")
            for extra in (
                ["--shots", "s.json"],
                ["--latent-upscaler", "3d_conv_v1"],
                ["--upscaler", "relayvsr"],
                ["--controlnet", "cn.safetensors"],
                ["--dwd-adapter", "dwd.safetensors"],
                ["--canvas", "c.png"],
                ["--audio", "custom.wav"],
            ):
                ep, payload, _, _, reason = translate_tela_render_cmd_to_serve([
                    "tela.exe", "render", "--checkpoint", "m.safetensors", "--prompt", "hi", *extra, "-o", out_mp4
                ])
                self.assertIsNone(ep)
                self.assertIsNone(payload)
                self.assertTrue(reason)

            # Missing checkpoint for video -> fallback
            ep, _, _, _, reason = translate_tela_render_cmd_to_serve([
                "tela.exe", "render", "--prompt", "hi", "-o", out_mp4
            ])
            self.assertIsNone(ep)
            self.assertIn("checkpoint", reason)

            # Text-to-image -> /v1/images/generations
            out_png = str(Path(tmp) / "out.png")
            ep_i, pay_i, _, _, err_i = translate_tela_render_cmd_to_serve([
                "tela.exe", "render", "--checkpoint", "m.safetensors", "--prompt", "a cat", "--size", "1024x1024", "-o", out_png
            ])
            self.assertEqual(ep_i, "/v1/images/generations")
            self.assertEqual(err_i, "")
            self.assertEqual(pay_i["response_format"], "b64_json")

    def test_submit_video_and_image_and_fallback_against_mock_server(self):
        with _MockTelaServe(video_bytes=b"MP4_OK") as srv, tempfile.TemporaryDirectory() as tmp:
            mgr = TelaServeManager()
            mgr._port = srv.port
            out_mp4 = Path(tmp) / "video.mp4"
            with patch.object(mgr, "ensure_started", return_value={"running": True}):
                res = mgr.submit_video_job(
                    {"model": "m.safetensors", "prompt": "hi"},
                    out_mp4,
                    poll_interval=0.05,
                )
            self.assertTrue(res["ok"])
            self.assertEqual(out_mp4.read_bytes(), b"MP4_OK")
            self.assertEqual(srv.deleted_jobs, ["/v1/videos/job_1"])

            out_png = Path(tmp) / "img.png"
            with patch.object(mgr, "ensure_started", return_value={"running": True}):
                res_i = mgr.submit_image_job({"prompt": "cat", "response_format": "b64_json"}, out_png)
            self.assertTrue(res_i["ok"])
            self.assertEqual(out_png.read_bytes(), b"FAKE_PNG")

        with _MockTelaServe(reject_video_400=True) as srv_fb, tempfile.TemporaryDirectory() as tmp:
            mgr = TelaServeManager()
            mgr._port = srv_fb.port
            out_mp4 = Path(tmp) / "fb.mp4"
            logs: list[str] = []
            with patch.object(mgr, "ensure_started", return_value={"running": True}):
                rc = mgr.try_run_render_cmd(
                    ["tela.exe", "render", "--checkpoint", "m.safetensors", "--prompt", "hi", "-o", str(out_mp4)],
                    cfg={"tela_serve_enabled": True},
                    log_cb=logs.append,
                )
            self.assertIsNone(rc)
            self.assertTrue(any("自动回退至 tela render" in m for m in logs))

            with patch.object(mgr, "ensure_started", return_value={"running": True}):
                with self.assertRaises(TelaServeFallbackError):
                    mgr.submit_video_job({"model": "m.safetensors", "prompt": "hi"}, out_mp4)

    def test_status_route_when_stopped(self):
        st = sr.api_tela_serve_status()
        self.assertIn("running", st)
        self.assertFalse(st["running"])

    def test_translate_ignores_preview_and_supports_vae_decode_and_spark_topk(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd = [
                "tela.exe", "render",
                "--models", tmp,
                "--checkpoint", "minimax-h3-fl2va-int4.safetensors",
                "--quant", "dit=w4a8",
                "--video-vae", "video_vae.safetensors",
                "--video-vae-decode", "video_vae.safetensors",
                "--quant", "vae-video-dec=int8",
                "--cuda-graph", "auto",
                "--spark", "on",
                "--spark-topk", "0.25",
                "--step-cache", "tea",
                "--step-cache-thresh", "0.15",
                "--preview", "auto",
                "--prompt", "A calm lake at dawn",
                "--size", "1280x736",
                "--frames", "121",
                "-o", str(Path(tmp) / "out.mp4"),
            ]
            ep, payload, startup, out_p, reason = translate_tela_render_cmd_to_serve(cmd)
            self.assertEqual(ep, "/v1/videos")
            self.assertEqual(reason, "")
            self.assertEqual(payload["spark_topk"], 0.25)
            self.assertEqual(payload["step_cache_thresh"], 0.15)
            self.assertIn("--video-vae-decode", startup)
            self.assertNotIn("--preview", startup)
            self.assertNotIn("preview", payload)
            # Order preserved: --video-vae-decode must stay before --quant vae-video-dec=int8
            self.assertLess(startup.index("--video-vae-decode"), startup.index("vae-video-dec=int8"))
            self.assertTrue(out_p.endswith("out.mp4"))

    def test_normalize_startup_flags_preserves_order_and_deduplicates(self):
        flags = [
            "--quant", "dit=w4a8",
            "--video-vae-decode", "vae.safetensors",
            "--quant", "vae-video-dec=int8",
            "--quant", "dit=w4a8",
        ]
        norm = TelaServeManager._normalize_startup_flags(flags)
        self.assertEqual(
            norm,
            (
                "--quant", "dit=w4a8",
                "--video-vae-decode", "vae.safetensors",
                "--quant", "vae-video-dec=int8",
            ),
        )

    def test_session_bypasses_system_proxy_and_fallback_releases_vram(self):
        mgr = TelaServeManager()
        self.assertFalse(mgr._session.trust_env)

        logs: list[str] = []
        stopped = {"called": False}

        def _fake_stop():
            stopped["called"] = True
            return {"running": False}

        with patch.object(mgr, "_is_proc_alive", return_value=True), \
             patch.object(mgr, "_fetch_health", return_value={"vram_loaded": True}), \
             patch.object(mgr, "stop", side_effect=_fake_stop):
            rc = mgr.try_run_render_cmd(
                ["tela.exe", "render", "--checkpoint", "m.safetensors", "--prompt", "hi", "--shots", "s.json", "-o", "out.mp4"],
                cfg={"tela_serve_enabled": True},
                log_cb=logs.append,
            )
        self.assertIsNone(rc)
        self.assertTrue(stopped["called"])
        self.assertTrue(any("释放常驻显存" in m for m in logs))

    def test_ensure_started_rotates_api_key_and_cleans_stale_listeners(self):
        mgr = TelaServeManager()
        fake_proc = MagicMock()
        fake_proc.pid = 43210
        fake_proc.poll.return_value = None
        fake_proc.stderr = None

        seen_keys: list[str] = []
        cleanup_calls: list[int] = []

        def _fake_popen(cmd, **_kwargs):
            idx = cmd.index("--api-key")
            seen_keys.append(cmd[idx + 1])
            return fake_proc

        def _fake_cleanup(port, *, exclude_pid=None, logger=None):
            cleanup_calls.append(port)
            return []

        fake_exe = Path(__file__).resolve()
        cfg = {
            "tela_serve_enabled": True,
            "tela_serve_port": 8765,
            "tela_serve_api_key": "stale-fixed-key-should-not-be-reused",
            "tela_serve_idle_unload": 300,
            "models_dir": "",
        }
        with patch("studio.services.tela_server.app_attr", side_effect=lambda name, default=None: fake_exe if name == "TELA_EXE" else (fake_exe.parent if name == "BIN_DIR" else default)), \
             patch.object(mgr, "_cleanup_stale_serve_listeners", side_effect=_fake_cleanup), \
             patch("studio.services.tela_server.subprocess.Popen", side_effect=_fake_popen), \
             patch.object(mgr, "_fetch_health", return_value={"ok": True, "ready": True}), \
             patch.object(mgr, "_verify_auth", return_value=True):
            st = mgr.ensure_started(cfg)
        self.assertTrue(st["running"])
        self.assertEqual(cleanup_calls, [8765])
        self.assertEqual(len(seen_keys), 1)
        self.assertNotEqual(seen_keys[0], "stale-fixed-key-should-not-be-reused")
        self.assertEqual(mgr._api_key, seen_keys[0])
        mgr.stop()
        self.assertEqual(mgr._api_key, "")
        self.assertFalse(mgr._is_proc_alive())

    def test_translate_strips_path_separators_from_lora_for_serve(self):
        cmd = [
            "tela.exe", "render",
            "--checkpoint", "minimax-h3-fl2va-int4.safetensors",
            "--lora", r"E:\ComfyUI\models\loras\sub\my_lora_v1.safetensors:0.8:branch",
            "--lora", "folder/second_lora.safetensors:1.0",
            "--prompt", "test prompt",
            "-o", "out.mp4",
        ]
        endpoint, payload, _flags, _out, reason = translate_tela_render_cmd_to_serve(cmd)
        self.assertEqual(reason, "")
        self.assertEqual(endpoint, "/v1/videos")
        self.assertEqual(
            payload["lora"],
            ["my_lora_v1.safetensors:0.8:branch", "second_lora.safetensors:1.0"],
        )


if __name__ == "__main__":
    unittest.main()
