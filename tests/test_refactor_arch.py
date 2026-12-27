# -*- coding: utf-8 -*-
"""Phase 1, 2A, 2B & 4 architecture refactoring tests: backend DAG/registries & frontend acyclic ESM graph."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import textwrap
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from studio import app as studio_app
from studio import catalog, compilers, model_registry, routes, runtime, schemas, services
from studio.catalog import definitions as cat_defs
from studio.catalog import headers as cat_headers
from studio.catalog import scanner as cat_scanner
from studio.compilers import media_grid, pipelines, solver_guards, specs_features
from studio.core import config_store, context as core_context, hardware_doctor


class SchemaArchitectureTests(unittest.TestCase):
    def test_composable_mixins_preserve_per_mode_defaults(self):
        img = schemas.ImageGenReq()
        vid = schemas.VideoGenReq()
        swp = schemas.SwapGenReq(guide_video="guide.mp4")
        ups = schemas.UpscaleReq()

        self.assertIsInstance(img, schemas.CommonGenMixin)
        self.assertIsInstance(img, schemas.PostUpscalerMixin)
        self.assertIsInstance(img, schemas.PromptInpaintMixin)
        self.assertIsInstance(vid, schemas.VideoSwapSharedMixin)
        self.assertIsInstance(vid, schemas.LatentUpscalerMixin)
        self.assertIsInstance(vid, schemas.ControlNetMixin)
        self.assertIsInstance(swp, schemas.VideoSwapSharedMixin)
        self.assertIsInstance(ups, schemas.MigratedModel)

        # Distinct per-model defaults must remain exact
        self.assertEqual(img.aspect, "9:16")
        self.assertEqual(vid.aspect, "16:9")
        self.assertEqual(swp.aspect, "auto")

        self.assertEqual(img.lora, "none")
        self.assertEqual(vid.lora, "auto")
        self.assertEqual(swp.lora, "auto")

        self.assertEqual(img.denoise, 0.75)
        self.assertEqual(vid.denoise, 0.85)
        self.assertNotIn("denoise", schemas.SwapGenReq.model_fields)

        self.assertEqual(img.size, "")
        self.assertEqual(vid.size, "")
        self.assertEqual(swp.size, "auto")

        self.assertEqual(vid.audio_mode, "generate")
        self.assertEqual(swp.audio_mode, "auto")
        self.assertIn("spark_topk", schemas.VideoGenReq.model_fields)
        self.assertNotIn("spark_topk", schemas.SwapGenReq.model_fields)

        self.assertEqual(ups.upscaler, "relayvsr")
        self.assertEqual(ups.scale, 2.0)
        self.assertEqual(ups.quant, "int8")
        self.assertEqual(ups.overlap, 2)
        self.assertEqual(ups.tile_overlap, 64)

        # Re-exported classes on studio.app must stay identical
        for cls_name in schemas.__all__:
            self.assertIs(getattr(studio_app, cls_name), getattr(schemas, cls_name))

    def test_deprecated_field_aliases_migration(self):
        with patch.dict(schemas.DEPRECATED_FIELD_ALIASES, {"legacy_aspect": "aspect", "legacy_steps": "steps"}):
            # Legacy key maps to current field name
            req = schemas.VideoGenReq(legacy_aspect="9:16", legacy_steps=12)
            self.assertEqual(req.aspect, "9:16")
            self.assertEqual(req.steps, 12)

            # Explicit new key takes precedence over deprecated alias
            req2 = schemas.VideoGenReq(legacy_aspect="9:16", aspect="21:9")
            self.assertEqual(req2.aspect, "21:9")

            # Unrelated target field on another schema is safely ignored
            ups = schemas.UpscaleReq(legacy_aspect="9:16", scale=4.0)
            self.assertEqual(ups.scale, 4.0)


class CoreMonkeypatchCompatibilityTests(unittest.TestCase):
    def test_version_constants_synced_between_app_and_core_context(self):
        self.assertEqual(core_context.STUDIO_VERSION, studio_app.STUDIO_VERSION)
        self.assertEqual(core_context.RECOMMENDED_TELA_VERSION, studio_app.RECOMMENDED_TELA_VERSION)
        self.assertEqual(core_context.BEST_TELA_VERSION, studio_app.BEST_TELA_VERSION)

    def test_patch_object_on_studio_app_intercepts_config_store(self):
        with TemporaryDirectory() as td:
            cfg_path = Path(td) / "studio_config.json"
            with patch.object(studio_app, "CONFIG_FILE", cfg_path):
                cfg = config_store.load_config()
                cfg["models_dir"] = str(Path(td) / "models")
                config_store.save_config(cfg)
                self.assertTrue(cfg_path.is_file())
                reloaded = config_store.load_config()
                self.assertEqual(reloaded["models_dir"], cfg["models_dir"])

        with TemporaryDirectory() as td:
            with patch.object(studio_app, "_SESSION_PROMPTS", []), \
                 patch.object(studio_app, "PROMPTS_FILE", Path(td) / "missing_prompts.json"):
                rec = config_store.record_session_prompt("video", "Cinematic drone over misty mountains")
                self.assertIsNotNone(rec)
                payload = config_store.list_prompts_payload("video")
                self.assertEqual(len(payload["temp"]), 1)
                self.assertEqual(len(studio_app._SESSION_PROMPTS), 1)
                config_store.delete_session_prompt(rec["id"])
                self.assertEqual(studio_app._SESSION_PROMPTS, [])

    def test_patch_object_on_studio_app_intercepts_hardware_doctor(self):
        with patch.object(studio_app, "find_tool", return_value="") as mock_find:
            caps = hardware_doctor.probe_ffmpeg_capabilities()
            self.assertFalse(caps["ok"])
            self.assertGreaterEqual(mock_find.call_count, 2)

        with TemporaryDirectory() as td:
            fake_bin = Path(td) / "bin"
            fake_bin.mkdir()
            fake_exe = fake_bin / "tela.exe"
            fake_exe.write_bytes(b"MZ_dummy")
            with patch.object(studio_app, "BIN_DIR", fake_bin), \
                 patch.object(studio_app, "TELA_EXE", fake_exe), \
                 patch.object(studio_app, "check_cublas_installed", return_value=True), \
                 patch.object(studio_app, "get_tela_version", return_value="0.5.20"), \
                 patch.object(studio_app, "_probe_tela_cli_capabilities", return_value={k: True for k in (
                     "upscaler", "ram_budget", "spill_dir", "res_2s", "swiglu_quant", "audio_window",
                     "relayvsr_x4", "latent_upscaler", "selflift", "controlnet", "dial",
                     "ref_match_max", "ref_prompt_only", "spark_reblock_reuse",
                 )}), \
                 patch.object(studio_app, "_probe_tela_doctor_json", return_value=(None, "")):
                doc = hardware_doctor.run_tela_doctor()
                self.assertTrue(doc["tela_exists"])
                self.assertEqual(doc["tela_version"], "0.5.20")
                self.assertTrue(doc["tela_caps"]["controlnet"])


class CatalogFacadeTests(unittest.TestCase):
    def test_catalog_and_model_registry_facade_parity(self):
        expected_public = [
            "MODEL_CATALOG",
            "NON_H3_MODEL_KEYWORDS",
            "H3_FILENAME_HINTS",
            "LEGAL_TELA_LORA_SUFFIXES",
            "build_bundle_model_ids",
            "is_h3_related_filename",
            "is_non_h3_safetensors",
            "inspect_h3_lora_header",
            "inspect_safetensors_header",
            "inspect_upscaler_header",
            "inspect_upscaler_vae_header",
            "inspect_latent_upscaler_header",
            "inspect_controlnet_header",
            "inspect_dial_header",
            "inspect_text_encoder_header",
            "flatten_subfolders_with_hardlinks",
            "resolve_model_cli_spec",
            "scan_models_directory",
        ]
        expected_underscore = [
            "_read_safetensors_header",
            "_parse_ver_tuple",
            "_tela_supports_ampere_nvfp4",
            "_collect_search_roots",
            "_iter_category_safetensors",
        ]
        for sym in expected_public:
            self.assertTrue(hasattr(catalog, sym), f"Missing {sym} on studio.catalog")
            self.assertTrue(hasattr(model_registry, sym), f"Missing {sym} on studio.model_registry")
            self.assertIs(getattr(catalog, sym), getattr(model_registry, sym))
        for sym in expected_underscore:
            self.assertTrue(hasattr(model_registry, sym), f"Missing {sym} on studio.model_registry")

        self.assertIs(model_registry.MODEL_CATALOG, cat_defs.MODEL_CATALOG)
        self.assertIs(model_registry._read_safetensors_header, cat_headers._read_safetensors_header)
        self.assertIs(model_registry.scan_models_directory, cat_scanner.scan_models_directory)


class Phase2AArchitectureTests(unittest.TestCase):
    def test_zero_top_level_studio_app_imports_and_acyclic_compiler_dag(self):
        studio_root = Path(__file__).resolve().parents[1] / "studio"
        target_files: list[Path] = [
            studio_root / "runtime.py",
            studio_root / "schemas.py",
        ]
        for pkg in ("core", "catalog", "compilers"):
            target_files.extend(
                sorted(
                    fp for fp in (studio_root / pkg).rglob("*.py")
                    if fp.is_file() and "__pycache__" not in fp.parts
                )
            )

        for fp in target_files:
            tree = ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(
                            alias.name,
                            "studio.app",
                            f"Forbidden top-level import of studio.app in {fp}",
                        )
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(
                        mod == "studio.app" or mod.startswith("studio.app."),
                        f"Forbidden top-level from studio.app import in {fp}",
                    )
                    if mod == "studio":
                        for alias in node.names:
                            self.assertNotEqual(
                                alias.name,
                                "app",
                                f"Forbidden `from studio import app` in {fp}",
                            )

        # Compiler submodules must form a strict unidirectional top-level DAG:
        # media_grid -> solver_guards -> specs_features -> pipelines
        rank = {
            "studio.compilers.media_grid": 0,
            "studio.compilers.solver_guards": 1,
            "studio.compilers.specs_features": 2,
            "studio.compilers.pipelines": 3,
        }
        for mod_name, my_rank in rank.items():
            rel = mod_name.split(".")[-1] + ".py"
            fp = studio_root / "compilers" / rel
            tree = ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and (node.module or "") in rank:
                    dep = node.module or ""
                    self.assertLess(
                        rank[dep],
                        my_rank,
                        f"DAG order violation in {mod_name}: top-level import from {dep}",
                    )

    def test_runtime_and_compilers_facade_parity_and_registry(self):
        for sym in runtime.__all__:
            self.assertTrue(hasattr(studio_app, sym), f"Missing {sym} on studio.app")
            self.assertIs(getattr(studio_app, sym), getattr(runtime, sym))
        for sym in compilers.__all__:
            self.assertTrue(hasattr(studio_app, sym), f"Missing {sym} on studio.app")
            self.assertIs(getattr(studio_app, sym), getattr(compilers, sym))

        self.assertEqual(
            set(compilers.TASK_COMPILER_REGISTRY.keys()),
            {"video", "swap", "image", "upscale"},
        )
        self.assertIs(compilers.TASK_COMPILER_REGISTRY["video"], pipelines.compile_video_plan)
        self.assertIs(compilers.TASK_COMPILER_REGISTRY["swap"], pipelines.compile_swap_plan)
        self.assertIs(compilers.TASK_COMPILER_REGISTRY["image"], pipelines.compile_image_plan)
        self.assertIs(compilers.TASK_COMPILER_REGISTRY["upscale"], pipelines.compile_upscale_plan)

        diag = solver_guards.PlanDiagnostics.from_conflicts([
            {"severity": "warn", "hard": False},
            {"severity": "error", "hard": True},
        ])
        self.assertFalse(diag.ok)
        self.assertTrue(diag.has_errors)
        self.assertTrue(diag.has_hard_errors)
        self.assertTrue(diag.has_warnings)

        chain = specs_features._compute_pipeline_stage_sizes("928x544")
        self.assertEqual(chain["final_size"], "928x544")

    def test_patch_object_on_studio_app_propagates_to_compilers_and_runtime(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            canvas = root / "canvas.mp4"
            canvas.write_bytes(b"mp4")
            fake_exe = root / "custom_bin" / "tela.exe"
            fake_exe.parent.mkdir(parents=True, exist_ok=True)
            fake_exe.write_bytes(b"MZ")

            req = schemas.VideoGenReq(
                video_submode="inpaint",
                canvas_path=str(canvas),
                mask_path="mask.png",
                prompt="fix hair",
                window_mode="off",
            )
            cfg = {"models_dir": "", "vram_policy": "auto"}
            doc = {"gpu_cc": 89, "vram_total_gb": 16.0, "vram_free_gb": 14.0, "tela_version": "0.5.20"}

            with patch.object(
                studio_app,
                "probe_media_file",
                return_value={"width": 720, "height": 1280, "duration": 5.0, "fps": 24.0, "nb_frames": 120},
            ) as mock_probe, patch.object(studio_app, "TELA_EXE", fake_exe):
                plan = compilers.compile_video_plan(req, cfg, doc, is_preview=True)

            self.assertGreaterEqual(mock_probe.call_count, 1)
            self.assertEqual(plan["cmd"][0], str(fake_exe))
            self.assertEqual(plan["effective"]["frames"], 107)

            # TaskManager resolves DEBUG_LOG_FILE and BEST_TELA_VERSION transparently via app_attr
            debug_log = root / "custom_debug.log"
            tm = runtime.TaskManager()
            with patch.object(studio_app, "DEBUG_LOG_FILE", debug_log), \
                 patch.object(studio_app, "BEST_TELA_VERSION", "0.5.99"):
                tm.log("tela: No mapping for the Unicode character exists")
                err = tm.last_tela_error()
            self.assertTrue(debug_log.is_file())
            self.assertIn("No mapping for the Unicode character", debug_log.read_text(encoding="utf-8"))
            self.assertIn("0.5.99", err)


def _iter_flattened_routes(route_list):
    for r in route_list:
        if hasattr(r, "original_router"):
            yield from _iter_flattened_routes(r.original_router.routes)
        else:
            yield r


class Phase2BArchitectureTests(unittest.TestCase):
    def test_slim_app_facade_and_zero_top_level_studio_app_imports(self):
        repo_root = Path(__file__).resolve().parents[1]
        studio_root = repo_root / "studio"
        app_lines = (studio_root / "app.py").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(app_lines), 350)

        target_files: list[Path] = [
            studio_root / "runtime.py",
            studio_root / "schemas.py",
        ]
        for pkg in ("core", "catalog", "compilers", "services", "routes"):
            target_files.extend(
                sorted(
                    fp for fp in (studio_root / pkg).rglob("*.py")
                    if fp.is_file() and "__pycache__" not in fp.parts
                )
            )

        for fp in target_files:
            tree = ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(alias.name, "studio.app", f"Forbidden import studio.app in {fp}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    self.assertFalse(
                        mod == "studio.app" or mod.startswith("studio.app."),
                        f"Forbidden from studio.app import in {fp}",
                    )
                    if mod == "studio":
                        for alias in node.names:
                            self.assertNotEqual(alias.name, "app", f"Forbidden `from studio import app` in {fp}")

        # Services must form a strict unidirectional top-level DAG:
        # comfy_llm -> media_gallery -> generation_runner -> model_env_ops
        svc_rank = {
            "studio.services.comfy_llm": 0,
            "studio.services.media_gallery": 1,
            "studio.services.generation_runner": 2,
            "studio.services.model_env_ops": 3,
        }
        for mod_name, my_rank in svc_rank.items():
            fp = studio_root / "services" / f"{mod_name.split('.')[-1]}.py"
            tree = ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and (node.module or "") in svc_rank:
                    dep = node.module or ""
                    self.assertLess(
                        svc_rank[dep],
                        my_rank,
                        f"Service DAG violation in {mod_name}: top-level import from {dep}",
                    )

    def test_all_http_routes_services_facade_and_task_registry(self):
        for sym in services.__all__:
            self.assertTrue(hasattr(studio_app, sym), f"Missing {sym} on studio.app")
            self.assertIs(getattr(studio_app, sym), getattr(services, sym))
        for sym in routes.__all__:
            self.assertTrue(hasattr(studio_app, sym), f"Missing {sym} on studio.app")
            self.assertIs(getattr(studio_app, sym), getattr(routes, sym))

        self.assertEqual(set(services.TASK_REGISTRY.keys()), {"image", "video", "swap", "upscale"})
        self.assertIs(services.TASK_REGISTRY["image"].request_model, schemas.ImageGenReq)
        self.assertIs(services.TASK_REGISTRY["video"].request_model, schemas.VideoGenReq)
        self.assertIs(services.TASK_REGISTRY["swap"].request_model, schemas.SwapGenReq)
        self.assertIs(services.TASK_REGISTRY["upscale"].request_model, schemas.UpscaleReq)

        flattened = list(_iter_flattened_routes(studio_app.app.routes))
        endpoint_sigs = {
            (tuple(sorted(getattr(r, "methods", []) or [])), getattr(r, "path", ""))
            for r in flattened
            if getattr(r, "methods", None)
            and getattr(r, "path", "") not in ("/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc")
        }
        self.assertGreaterEqual(len(endpoint_sigs), 73)
        for expected in (
            (("GET",), "/"),
            (("GET",), "/favicon.ico"),
            (("GET",), "/api/hw"),
            (("GET",), "/api/status"),
            (("POST",), "/api/generate/image"),
            (("POST",), "/api/generate/video"),
            (("POST",), "/api/generate/swap"),
            (("POST",), "/api/generate/upscale"),
            (("POST",), "/api/settings"),
            (("POST",), "/api/update/restart"),
            (("GET",), "/api/mcp/status"),
            (("POST",), "/api/quantize"),
            (("POST",), "/api/quantize-int4"),
        ):
            self.assertIn(expected, endpoint_sigs)

        client = TestClient(studio_app.app)
        schema_resp = client.get("/openapi.json")
        self.assertEqual(schema_resp.status_code, 200)
        self.assertGreaterEqual(len(schema_resp.json().get("paths", {})), 70)

    def test_end_to_end_monkeypatching_across_services_and_routes(self):
        # 1. studio_app.requests.post intercepts _post_chat_completion in studio.services.comfy_llm
        fake_resp = SimpleNamespace(status_code=200, ok=True, json=lambda: {"choices": [{"message": {"content": "OK"}}]})
        with patch.object(studio_app.requests, "post", return_value=fake_resp) as post_mock:
            r = studio_app._post_chat_completion(
                "https://example.test/v1/chat/completions",
                headers={"Authorization": "Bearer k"},
                payload={"model": "m", "messages": [{"role": "user", "content": "hi"}]},
                timeout=10,
            )
            self.assertIs(r, fake_resp)
            self.assertEqual(post_mock.call_count, 1)

        # 2. studio_app._post_chat_completion + load_config propagate through generation_routes -> comfy_llm
        polish_resp = SimpleNamespace(
            status_code=200,
            ok=True,
            text="",
            json=lambda: {"choices": [{"message": {"content": "A clean cinematic portrait in soft golden light."}}]},
        )
        with patch.object(
            studio_app,
            "load_config",
            return_value={"llm_api_base": "https://example.test/v1", "llm_api_key": "k", "llm_model": "gpt-test"},
        ), patch.object(studio_app, "_post_chat_completion", return_value=polish_resp) as chat_mock:
            polished = studio_app.api_polish_prompt(schemas.PolishPromptReq(mode="image", raw_text="golden portrait"))
        self.assertEqual(chat_mock.call_count, 1)
        self.assertIn("golden light", polished["prompt"])

        # 3. studio_app.OUTPUT_DIR propagates through workspace_routes -> media_gallery & generation_runner
        with TemporaryDirectory() as td:
            out_dir = Path(td) / "outputs"
            (out_dir / "images").mkdir(parents=True)
            img = out_dir / "images" / "sample_1024x1024.png"
            img.write_bytes(b"PNG")
            client = TestClient(studio_app.app)
            with patch.object(studio_app, "OUTPUT_DIR", out_dir):
                gal = client.get("/api/gallery?kind=image")
                self.assertEqual(gal.status_code, 200)
                self.assertEqual(len(gal.json()["items"]), 1)
                self.assertEqual(gal.json()["items"][0]["name"], "sample_1024x1024.png")
                with patch.object(studio_app.TASKS, "log"):
                    pfile = studio_app._write_utf8_prompt_file("p2b", "hello world")
                    self.assertTrue(pfile.is_file())
                    self.assertTrue(str(pfile).startswith(str(out_dir)))

        # 4. studio_app._EXIT_CODE_OVERRIDE syncs when _schedule_server_exit sets restart code 42
        prev_app_code = studio_app._EXIT_CODE_OVERRIDE
        prev_ctx_code = core_context._EXIT_CODE_OVERRIDE
        try:
            with patch("studio.services.model_env_ops.threading.Thread") as thread_cls:
                studio_app._schedule_server_exit(42, delay_sec=10.0)
            self.assertEqual(thread_cls.call_count, 1)
            self.assertEqual(studio_app._EXIT_CODE_OVERRIDE, 42)
            self.assertEqual(core_context._EXIT_CODE_OVERRIDE, 42)
        finally:
            studio_app._EXIT_CODE_OVERRIDE = prev_app_code
            core_context._EXIT_CODE_OVERRIDE = prev_ctx_code


class Phase4FrontendArchitectureTests(unittest.TestCase):
    def test_transitional_removed_and_importmap_matches_module_order(self):
        static_root = Path(__file__).resolve().parents[1] / "studio" / "static"
        js_root = static_root / "js"

        self.assertFalse(
            (js_root / "workspaces" / "_transitional.js").exists(),
            "studio/static/js/workspaces/_transitional.js must be deleted in Phase 4",
        )

        expected_order = [
            "js/core/store-schema.js",
            "js/core/binding-actions.js",
            "js/core/api-stream.js",
            "js/modals/system-modals.js",
            "js/modals/anti-resale.js",
            "js/components/shared-panels.js",
            "js/components/media-prompt.js",
            "js/workspaces/image-upscale.js",
            "js/workspaces/video-storyboard.js",
            "js/workspaces/video-swap.js",
            "js/workspaces/video-reframe.js",
            "js/components/stage-gallery.js",
            "js/workspaces/task-drawer.js",
            "js/workspaces/preflight-queue.js",
            "js/workspaces/workflow-draft.js",
            "js/workspaces/preset-workshop.js",
            "js/workspaces/preset-workshop-io.js",
            "js/workspaces/beginner-wizard.js",
            "js/main.js",
        ]
        order = json.loads((js_root / "module_order.json").read_text(encoding="utf-8"))
        self.assertEqual(order, expected_order)
        self.assertEqual(len(order), 19)

        disk_js = sorted(
            fp.relative_to(static_root).as_posix()
            for fp in js_root.rglob("*.js")
            if fp.is_file()
        )
        self.assertEqual(sorted(order), disk_js)

        for rel in order:
            fp = static_root / rel
            self.assertTrue(fp.is_file(), f"Missing module on disk: {rel}")
            line_count = len(fp.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(line_count, 1800, f"{rel} has {line_count} lines (> 1800)")

        html = (static_root / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("_transitional", html)
        im_match = re.search(
            r'<script\s+type="importmap"\s*>\s*(\{[\s\S]*?\})\s*</script>',
            html,
            re.IGNORECASE,
        )
        self.assertIsNotNone(im_match, "Missing <script type='importmap'> in index.html")
        import_map = json.loads(im_match.group(1)).get("imports", {})
        mapped_paths = set(import_map.values())
        for rel in order:
            self.assertIn(f"/static/{rel}", mapped_paths, f"{rel} missing from index.html importmap")

    def test_frontend_esm_dependency_graph_is_strictly_acyclic(self):
        static_root = Path(__file__).resolve().parents[1] / "studio" / "static"
        js_root = static_root / "js"
        order = json.loads((js_root / "module_order.json").read_text(encoding="utf-8"))
        rank = {rel: idx for idx, rel in enumerate(order)}

        import_re = re.compile(
            r"""^[ \t]*import[ \t]+(?:[^;'"()=\n]+|,\s*\{[^}]*\}|\{[^}]*\})*?\bfrom[ \t]+['"]([^'"]+)['"]""",
            re.MULTILINE,
        )
        side_effect_re = re.compile(r"""^[ \t]*import[ \t]+['"]([^'"]+)['"]""", re.MULTILINE)

        graph: dict[str, list[str]] = {}
        for rel in order:
            fp = static_root / rel
            src = fp.read_text(encoding="utf-8")
            specs = [*import_re.findall(src), *side_effect_re.findall(src)]
            deps: list[str] = []
            for spec in specs:
                self.assertTrue(spec.startswith("."), f"Non-relative import {spec!r} in {rel}")
                resolved = (fp.parent / spec).resolve().relative_to(static_root.resolve()).as_posix()
                self.assertTrue((static_root / resolved).is_file(), f"Broken import {spec!r} -> {resolved} in {rel}")
                self.assertIn(resolved, rank, f"Import target {resolved} missing from module_order.json")
                self.assertLess(rank[resolved], rank[rel], f"Upward import violation in {rel}: imports {resolved}")
                deps.append(resolved)
            graph[rel] = deps

        # Standard 3-color DFS cycle check on ESM dependency graph
        state_map: dict[str, int] = {}
        cycles: list[list[str]] = []

        def dfs(node: str, stack: list[str]) -> None:
            state_map[node] = 1
            for nxt in graph.get(node, []):
                st = state_map.get(nxt, 0)
                if st == 1:
                    cycles.append([*stack[stack.index(nxt):], nxt])
                elif st == 0:
                    dfs(nxt, [*stack, nxt])
            state_map[node] = 2

        for mod in order:
            if state_map.get(mod, 0) == 0:
                dfs(mod, [mod])
        self.assertEqual(cycles, [], f"Circular ESM imports detected: {cycles}")

        reachable: set[str] = set()
        queue: list[str] = ["js/main.js"]
        while queue:
            cur = queue.pop()
            if cur in reachable:
                continue
            reachable.add(cur)
            queue.extend(graph.get(cur, []))
        unreachable = sorted(set(order) - reachable)
        self.assertEqual(
            unreachable,
            [],
            f"Modules in module_order.json are unreachable from js/main.js in browsers: {unreachable}",
        )

        pq_src = (js_root / "workspaces" / "preflight-queue.js").read_text(encoding="utf-8")
        sg_src = (js_root / "components" / "stage-gallery.js").read_text(encoding="utf-8")
        self.assertIn("FRONTEND_TASK_REGISTRY", pq_src)
        for task_key in ("swap", "video", "image", "upscale"):
            self.assertIn(f"/api/generate/{task_key}", pq_src)
        self.assertIn("SchemaMigrator.migrateWorkspaceObject", pq_src)
        self.assertIn("SchemaMigrator.migrateWorkspaceObject", sg_src)

    def test_runpy_dunder_main_execution_serves_all_core_endpoints(self):
        repo_root = Path(__file__).resolve().parents[1]
        snippet = textwrap.dedent(
            f"""
            import os, runpy, sys
            from unittest.mock import patch
            import uvicorn

            sys.path.insert(0, {repr(str(repo_root))})
            from fastapi.testclient import TestClient

            assert "studio.app" not in sys.modules
            os.environ["TELA_NO_BROWSER"] = "1"
            with patch.object(uvicorn.Server, "run", return_value=None):
                ns = runpy.run_module("studio.app", run_name="__main__", alter_sys=True)

            assert "studio.app" in sys.modules
            from studio.core import context as core_ctx
            for key in ("TASKS", "TASK_HISTORY", "QUEUE_CTRL", "MCP_SERVER"):
                assert key in core_ctx.RUNTIME_SINGLETONS
                assert core_ctx.app_attr(key, None) is ns[key]

            client = TestClient(ns["app"])
            endpoints = [
                ("GET", "/", {{}}),
                ("GET", "/static/js/main.js", {{}}),
                ("GET", "/api/status", {{}}),
                ("GET", "/api/hw", {{}}),
                ("GET", "/api/recipes", {{}}),
                ("GET", "/api/prompts", {{}}),
                ("GET", "/api/gallery", {{}}),
                ("GET", "/api/task", {{}}),
                ("GET", "/api/logs/full", {{}}),
                ("GET", "/api/queue", {{}}),
                ("GET", "/api/history", {{}}),
                ("GET", "/api/mcp/status", {{}}),
                ("GET", "/api/update/status", {{}}),
                ("POST", "/api/preview-cmd", {{"json": {{"task": "video", "mode": "pro", "params": {{}}}}}}),
            ]
            for method, path, kw in endpoints:
                resp = client.request(method, path, **kw)
                assert resp.status_code == 200, f"{{method}} {{path}} returned {{resp.status_code}}: {{resp.text}}"
                if path in ("/", "/static/js/main.js", "/api/status"):
                    assert resp.headers.get("cache-control") == "no-cache", (
                        f"Missing Cache-Control: no-cache on {{path}}: {{resp.headers}}"
                    )
            """
        )
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = str(repo_root)
        proc = subprocess.run(
            [sys.executable, "-c", snippet],
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"runpy __main__ check failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )

    def test_all_html_and_dynamic_inline_handlers_registered_on_globalthis(self):
        static_root = Path(__file__).resolve().parents[1] / "studio" / "static"
        js_root = static_root / "js"

        ev_re = re.compile(
            r'\bon(?:click|change|input|blur|focus|keydown|keyup|submit|mouseenter|mouseleave|mousemove|touchmove|dragover|dragleave|drop|dblclick)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')',
            re.IGNORECASE,
        )
        js_str_re = re.compile(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`""")
        call_re = re.compile(r"(?<![.\w$])([A-Za-z_$][A-Za-z0-9_$]*)\s*\(")
        builtins = {
            "if", "for", "while", "switch", "catch", "function", "return", "new", "typeof", "void",
            "Boolean", "Number", "String", "Array", "Object", "Math", "JSON", "Date", "RegExp",
            "parseInt", "parseFloat", "isNaN", "isFinite", "encodeURIComponent", "decodeURIComponent",
            "confirm", "alert", "prompt", "setTimeout", "clearTimeout", "setInterval", "clearInterval",
        }

        reg_re = re.compile(r"registerActions\s*\(\s*\{([\s\S]*?)\}\s*\)")
        registered: set[str] = set()
        for fp in sorted(js_root.rglob("*.js")):
            src = fp.read_text(encoding="utf-8")
            for rm in reg_re.finditer(src):
                for tok in re.findall(r"([A-Za-z_$][A-Za-z0-9_$]*)(?=\s*[,:\}])", rm.group(1)):
                    registered.add(tok)

        called: dict[str, set[str]] = {}
        for fp in [static_root / "index.html", *sorted(js_root.rglob("*.js"))]:
            src = fp.read_text(encoding="utf-8")
            for m in ev_re.finditer(src):
                raw_body = m.group(1) if m.group(1) is not None else m.group(2)
                clean_body = js_str_re.sub('""', raw_body)
                for cm in call_re.finditer(clean_body):
                    fn = cm.group(1)
                    if fn in builtins:
                        continue
                    called.setdefault(fn, set()).add(fp.relative_to(static_root).as_posix())

        self.assertGreaterEqual(len(called), 150)
        missing = {fn: sorted(files) for fn, files in sorted(called.items()) if fn not in registered}
        self.assertEqual(
            missing,
            {},
            f"Inline handler functions missing from registerActions(): {missing}",
        )

        for action in ("resetWorkspacePrefs", "saveWorkspacePrefs", "restoreWorkspacePrefs", "captureWorkspacePrefs"):
            self.assertIn(action, registered, f"{action} must be registered via registerActions")

        main_src = (js_root / "main.js").read_text(encoding="utf-8")
        self.assertLess(
            main_src.index("mountStage()"),
            main_src.index("Promise.all"),
            "bootStudioApp() must pre-mount stage before awaiting network bootstrap",
        )


if __name__ == "__main__":
    unittest.main()
