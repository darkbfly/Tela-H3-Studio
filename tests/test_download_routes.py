import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from studio import app as tela
from studio import model_registry


class DownloadSourceRoutingTests(unittest.TestCase):
    def test_singularity_has_official_hf_source_and_all_catalog_have_hf(self):
        by_id = {m["id"]: m for m in model_registry.MODEL_CATALOG}
        sing = by_id["dit_singularity_int8"]
        self.assertEqual(sing["hf_repo"], "WarmBloodAban/Minimax-h3_Singularity")
        self.assertEqual(sing["hf_path"], "Minimax-h3_Singularity_ref2va_Pruned_v1.3_int8.safetensors")
        missing_hf = [m["id"] for m in model_registry.MODEL_CATALOG if not (m.get("hf_repo") and m.get("hf_path"))]
        self.assertEqual(missing_hf, [])

    def test_config_persists_model_download_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "studio_config.json"
            with patch.object(tela, "CONFIG_FILE", cfg_path):
                self.assertEqual(tela.load_config()["model_download_source"], "auto")

                res = tela.api_save_settings(tela.SettingsReq(model_download_source="huggingface"))
                self.assertTrue(res["ok"])
                self.assertEqual(res["config"]["model_download_source"], "huggingface")
                self.assertEqual(tela.load_config()["model_download_source"], "huggingface")
                saved_raw = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertEqual(saved_raw["model_download_source"], "huggingface")

                with self.assertRaises(HTTPException) as ctx:
                    tela.api_save_settings(tela.SettingsReq(model_download_source="invalid_route"))
                self.assertEqual(ctx.exception.status_code, 400)

                # Invalid value on disk safely normalizes back to auto
                cfg_path.write_text(json.dumps({"model_download_source": "bogus"}), encoding="utf-8")
                self.assertEqual(tela.load_config()["model_download_source"], "auto")

    def _run_route_case(self, route: str, target: dict, succeed_on_endpoint: str | None = None):
        calls: list[tuple[list[str], dict | None]] = []
        manager = tela.TaskManager()

        def fake_run_cmd(cmd, env=None):
            calls.append((list(cmd), dict(env) if env else None))
            ep = (env or {}).get("HF_ENDPOINT", "modelscope")
            if succeed_on_endpoint and ep == succeed_on_endpoint:
                stage = Path(cmd[-1]) / cmd[-2]
                stage.parent.mkdir(parents=True, exist_ok=True)
                stage.write_bytes(b"ok-weights")
                return 0
            return 1

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.multiple(tela, TASKS=manager, MODEL_CATALOG=[target]), \
                    patch.object(tela, "check_cuda_runtime_details", return_value={"ok": True}), \
                    patch.object(tela, "find_tool", return_value="available"), \
                    patch.object(tela, "_ensure_download_sdks") as sdk_mock, \
                    patch.object(tela, "_is_valid_downloaded_model", side_effect=lambda p, *a, **kw: p.is_file()), \
                    patch.object(manager, "log"), \
                    patch.object(manager, "run_cmd", side_effect=fake_run_cmd):
                try:
                    res = tela._worker_download_models([target["id"]], root, download_source=route)
                    return res, None, calls, manager.download_snapshot(), sdk_mock.call_args.args
                except RuntimeError as exc:
                    return None, exc, calls, manager.download_snapshot(), sdk_mock.call_args.args

    def test_auto_route_falls_back_ms_to_hf_mirror_to_huggingface(self):
        target = {
            "id": "dual_model",
            "name": "Dual Model",
            "filename": "dual.safetensors",
            "category": "vae",
            "size_gb": 1.0,
            "ms_repo": "org/ms",
            "ms_path": "dual.safetensors",
            "hf_repo": "org/hf",
            "hf_path": "dual.safetensors",
        }
        res, err, calls, snap, sdk_args = self._run_route_case("auto", target, succeed_on_endpoint="https://huggingface.co")
        self.assertIsNone(err)
        self.assertEqual(res["download_source"], "auto")
        self.assertEqual(sdk_args, ("auto",))
        self.assertEqual(len(calls), 3)
        self.assertIsNone(calls[0][1])  # ModelScope
        self.assertEqual(calls[1][1]["HF_ENDPOINT"], "https://hf-mirror.com")
        self.assertEqual(calls[2][1]["HF_ENDPOINT"], "https://huggingface.co")
        self.assertEqual(snap[0]["state"], "installed")

    def test_hf_mirror_route_has_no_fallback_and_advises_auto(self):
        target = {
            "id": "dual_model",
            "name": "Dual Model",
            "filename": "dual.safetensors",
            "category": "vae",
            "size_gb": 1.0,
            "ms_repo": "org/ms",
            "ms_path": "dual.safetensors",
            "hf_repo": "org/hf",
            "hf_path": "dual.safetensors",
        }
        res, err, calls, snap, sdk_args = self._run_route_case("hf_mirror", target, succeed_on_endpoint=None)
        self.assertIsNone(res)
        self.assertIsNotNone(err)
        self.assertIn("auto", str(err))
        self.assertIn("不自动回退", str(err))
        self.assertEqual(sdk_args, ("hf_mirror",))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]["HF_ENDPOINT"], "https://hf-mirror.com")
        self.assertEqual(snap[0]["state"], "failed")

    def test_huggingface_route_has_no_fallback_and_advises_auto(self):
        target = {
            "id": "dual_model",
            "name": "Dual Model",
            "filename": "dual.safetensors",
            "category": "vae",
            "size_gb": 1.0,
            "ms_repo": "org/ms",
            "ms_path": "dual.safetensors",
            "hf_repo": "org/hf",
            "hf_path": "dual.safetensors",
        }
        res, err, calls, snap, sdk_args = self._run_route_case("huggingface", target, succeed_on_endpoint=None)
        self.assertIsNone(res)
        self.assertIsNotNone(err)
        self.assertIn("auto", str(err))
        self.assertIn("不自动回退", str(err))
        self.assertEqual(sdk_args, ("huggingface",))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]["HF_ENDPOINT"], "https://huggingface.co")
        self.assertEqual(snap[0]["state"], "failed")

    def test_modelscope_route_has_no_fallback_on_failure_or_missing_ms_repo(self):
        dual = {
            "id": "dual_model",
            "name": "Dual Model",
            "filename": "dual.safetensors",
            "category": "vae",
            "size_gb": 1.0,
            "ms_repo": "org/ms",
            "ms_path": "dual.safetensors",
            "hf_repo": "org/hf",
            "hf_path": "dual.safetensors",
        }
        res, err, calls, snap, sdk_args = self._run_route_case("modelscope", dual, succeed_on_endpoint=None)
        self.assertIsNone(res)
        self.assertIsNotNone(err)
        self.assertIn("auto", str(err))
        self.assertEqual(sdk_args, ("modelscope",))
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0][1])
        self.assertEqual(snap[0]["state"], "failed")

        hf_only = {
            "id": "hf_only",
            "name": "HF Only",
            "filename": "hf_only.safetensors",
            "category": "vae",
            "size_gb": 1.0,
            "ms_repo": None,
            "ms_path": None,
            "hf_repo": "org/hf",
            "hf_path": "hf_only.safetensors",
        }
        res2, err2, calls2, snap2, _ = self._run_route_case("modelscope", hf_only, succeed_on_endpoint="https://huggingface.co")
        self.assertIsNone(res2)
        self.assertIsNotNone(err2)
        self.assertIn("auto", str(err2))
        self.assertIn("未提供魔搭源", str(err2))
        self.assertEqual(len(calls2), 0)
        self.assertEqual(snap2[0]["state"], "failed")

    def test_download_apis_use_persisted_route_and_persist_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "studio_config.json"
            models_dir = Path(tmp) / "models"
            models_dir.mkdir()
            started = []

            def fake_start(kind, title, fn, *args):
                started.append((kind, title, fn, args))

            with patch.object(tela, "CONFIG_FILE", cfg_path), \
                    patch.object(tela, "set_persistent_env_models"), \
                    patch.object(tela, "run_tela_doctor", return_value={"gpu_cc": 89, "recommended_precision": "int4", "tela_version": "0.5.20"}), \
                    patch.object(tela, "scan_models_directory", return_value={"catalog": []}), \
                    patch.object(tela.TASKS, "start_task", side_effect=fake_start):
                tela.save_config({**tela.load_config(), "models_dir": str(models_dir), "model_download_source": "hf_mirror"})

                res1 = tela.api_download_models(tela.DownloadReq(model_ids=["video_vae_int8"]))
                self.assertEqual(res1["download_source"], "hf_mirror")
                self.assertEqual(started[-1][3][-1], "hf_mirror")

                res2 = tela.api_download_models(tela.DownloadReq(model_ids=["video_vae_int8"], download_source="huggingface"))
                self.assertEqual(res2["download_source"], "huggingface")
                self.assertEqual(started[-1][3][-1], "huggingface")
                self.assertEqual(tela.load_config()["model_download_source"], "huggingface")

                res3 = tela.api_download_bundle(tela.DownloadBundleReq(path=str(models_dir), precision="int4", playstyles=["swap"], download_source="modelscope"))
                self.assertEqual(res3["download_source"], "modelscope")
                self.assertEqual(started[-1][3][-1], "modelscope")
                self.assertEqual(tela.load_config()["model_download_source"], "modelscope")

                with self.assertRaises(HTTPException) as ctx:
                    tela.api_download_models(tela.DownloadReq(model_ids=["video_vae_int8"], download_source="unknown"))
                self.assertEqual(ctx.exception.status_code, 400)

    def test_config_persists_and_validates_model_download_proxy(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "studio_config.json"
            with patch.object(tela, "CONFIG_FILE", cfg_path):
                self.assertEqual(tela.load_config()["model_download_proxy"], "")

                for valid in (
                    "http://127.0.0.1:7890",
                    "https://proxy.example.com:8443",
                    "socks5://127.0.0.1:1080",
                    "socks5h://user:pass@127.0.0.1:1080",
                    "",
                ):
                    res = tela.api_save_settings(tela.SettingsReq(model_download_proxy=valid))
                    self.assertTrue(res["ok"])
                    self.assertEqual(res["config"]["model_download_proxy"], valid)
                    self.assertEqual(tela.load_config()["model_download_proxy"], valid)

                for invalid in (
                    "ftp://127.0.0.1:21",
                    "socks4://127.0.0.1:1080",
                    "http://",
                    "http://127.0.0.1:99999",
                    "http://127.0.0.1:7890/path",
                ):
                    with self.assertRaises(HTTPException) as ctx:
                        tela.api_save_settings(tela.SettingsReq(model_download_proxy=invalid))
                    self.assertEqual(ctx.exception.status_code, 400)

                cfg_path.write_text(json.dumps({"model_download_proxy": "ftp://bad:21"}), encoding="utf-8")
                self.assertEqual(tela.load_config()["model_download_proxy"], "")

    def test_worker_and_apis_forward_download_proxy_env(self):
        target = {
            "id": "dual_model",
            "name": "Dual Model",
            "filename": "dual.safetensors",
            "category": "vae",
            "size_gb": 1.0,
            "ms_repo": "org/ms",
            "ms_path": "dual.safetensors",
            "hf_repo": "org/hf",
            "hf_path": "dual.safetensors",
        }
        calls: list[tuple[list[str], dict | None]] = []
        manager = tela.TaskManager()

        def fake_run_cmd(cmd, env=None):
            calls.append((list(cmd), dict(env) if env else None))
            ep = (env or {}).get("HF_ENDPOINT", "modelscope")
            if ep == "https://hf-mirror.com":
                stage = Path(cmd[-1]) / cmd[-2]
                stage.parent.mkdir(parents=True, exist_ok=True)
                stage.write_bytes(b"ok-weights")
                return 0
            return 1

        proxy = "socks5://alice:s3cr3t@127.0.0.1:1080"
        logs: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.multiple(tela, TASKS=manager, MODEL_CATALOG=[target]), \
                    patch.object(tela, "check_cuda_runtime_details", return_value={"ok": True}), \
                    patch.object(tela, "find_tool", return_value="available"), \
                    patch.object(tela, "_ensure_download_sdks"), \
                    patch.object(tela, "_is_valid_downloaded_model", side_effect=lambda p, *a, **kw: p.is_file()), \
                    patch.object(manager, "log", side_effect=logs.append), \
                    patch.object(manager, "run_cmd", side_effect=fake_run_cmd):
                res = tela._worker_download_models(
                    [target["id"]], root, download_source="auto", download_proxy=proxy
                )
        self.assertEqual(res["download_proxy"], proxy)
        self.assertEqual(len(calls), 2)
        for _, env in calls:
            self.assertIsNotNone(env)
            self.assertEqual(env["TELA_DL_PROXY"], proxy)
            self.assertEqual(env["HTTP_PROXY"], proxy)
            self.assertEqual(env["HTTPS_PROXY"], proxy)
            self.assertEqual(env["ALL_PROXY"], proxy)
        self.assertTrue(any("alice:***@127.0.0.1:1080" in m for m in logs))
        self.assertFalse(any("s3cr3t" in m for m in logs))

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "studio_config.json"
            models_dir = Path(tmp) / "models"
            models_dir.mkdir()
            started = []

            def fake_start(kind, title, fn, *args):
                started.append((kind, title, fn, args))

            with patch.object(tela, "CONFIG_FILE", cfg_path), \
                    patch.object(tela, "set_persistent_env_models"), \
                    patch.object(tela, "run_tela_doctor", return_value={"gpu_cc": 89, "recommended_precision": "int4", "tela_version": "0.5.20"}), \
                    patch.object(tela, "scan_models_directory", return_value={"catalog": []}), \
                    patch.object(tela.TASKS, "start_task", side_effect=fake_start):
                tela.save_config({**tela.load_config(), "models_dir": str(models_dir)})
                res_api = tela.api_download_models(
                    tela.DownloadReq(model_ids=["video_vae_int8"], download_proxy="http://127.0.0.1:7890")
                )
                self.assertEqual(res_api["download_proxy"], "http://127.0.0.1:7890")
                self.assertEqual(started[-1][3][-1], "http://127.0.0.1:7890")
                self.assertEqual(tela.load_config()["model_download_proxy"], "http://127.0.0.1:7890")

                res_bundle = tela.api_download_bundle(
                    tela.DownloadBundleReq(path=str(models_dir), precision="int4", playstyles=["swap"], download_proxy="socks5://127.0.0.1:1080")
                )
                self.assertEqual(res_bundle["download_proxy"], "socks5://127.0.0.1:1080")
                self.assertEqual(started[-1][3][-1], "socks5://127.0.0.1:1080")
                self.assertEqual(tela.load_config()["model_download_proxy"], "socks5://127.0.0.1:1080")


if __name__ == "__main__":
    unittest.main()
