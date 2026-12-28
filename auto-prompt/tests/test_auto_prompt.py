"""Unit and FastAPI integration tests for Auto-Prompt (two-stage optimizer + multi-variant)."""

from __future__ import annotations

import csv
from pathlib import Path
import shutil
import tempfile
import time
import unittest

from fastapi.testclient import TestClient
from PIL import Image

from auto_prompt.config import AppConfig, ConfigStore, PROMPTS_DIR
from auto_prompt.project_store import ProjectStore
from auto_prompt.server import create_app
from auto_prompt.strata_client import (
    GenerationResult,
    OptimizationResult,
    StrataClient,
    compose_optimizer_instruction,
    compose_refine_instruction,
    compose_user_instruction,
    encode_image_data_url,
    parse_bilingual_output,
    parse_optimized_ideas,
    strip_thinking_and_fences,
    validate_h3_prompt,
)


class MockStrataClient(StrataClient):
    """Deterministic in-memory StrataClient for fast, offline testing."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[dict] = []
        self.opt_calls: list[dict] = []
        self.stop_calls = 0

    def check_health(self, cfg: AppConfig, timeout: float = 3.0) -> dict:
        return {
            "online": True,
            "base_url": cfg.strata_base_url,
            "models": ["Huihui-UD-IQ3_XXS"],
            "active_model": "Huihui-UD-IQ3_XXS",
            "managed_pid": None,
            "error": "",
        }

    def ensure_ready(self, cfg: AppConfig, *, stop_event=None, on_status=None) -> dict:
        return self.check_health(cfg)

    def stop_strata(self, cfg: AppConfig) -> dict:
        self.stop_calls += 1
        return {"stopped": True, "killed_pids": []}

    def optimize_user_prompts(
        self,
        *,
        cfg: AppConfig,
        optimizer_system_prompt: str,
        image_path: Path,
        user_text: str,
        count: int = 1,
        model_override: str = "",
        on_progress=None,
        stop_event=None,
    ) -> OptimizationResult:
        self.opt_calls.append({"image": image_path.name, "count": count, "user_text": user_text})
        ideas = [f"[AI优化方案{i}] 针对 {image_path.stem} 的第 {i} 种运镜与光影构思。" for i in range(1, count + 1)]
        raw = "\n".join(f"===IDEA_{i}===\n{txt}" for i, txt in enumerate(ideas, start=1))
        if on_progress is not None:
            on_progress(f"===IDEA_1===\n{ideas[0][:8]}", [ideas[0][:8]])
            on_progress(raw, ideas)
        return OptimizationResult(
            ideas=ideas,
            raw_response=raw,
            model="Huihui-UD-IQ3_XXS",
            elapsed_sec=0.05,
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
        on_progress=None,
        stop_event=None,
    ) -> GenerationResult:
        self.calls.append(
            {
                "image": image_path.name,
                "user_text": user_text,
                "system_prompt_len": len(system_prompt),
                "max_tokens_override": max_tokens_override,
            }
        )
        if getattr(self, "fail_once_truncated", False):
            self.fail_once_truncated = False
            en_bad = "integrated_multimodal_description: [Shot 1] cut off..."
            return GenerationResult(
                prompt_en=en_bad,
                prompt_zh="",
                raw_response=en_bad,
                model="Huihui-UD-IQ3_XXS",
                elapsed_sec=0.05,
                finish_reason="length",
                warnings=validate_h3_prompt(en_bad, finish_reason="length"),
            )

        is_refine = ("Modification request:" in user_text) or ("修改意见：" in user_text)
        tag = "REFINED" if is_refine else f"GEN#{len(self.calls)}"
        en = (
            "For the target video, at 0.00 seconds into the target video, "
            "<Picture 1> (from [Shot 1]) is fully referenced.\n\n"
            f"integrated_multimodal_description: [Shot 1] ({tag}) Live-action cinematic shot of {image_path.stem}.\n\n"
            "overall_soundscape: Soft wind and distant ambience.\n\n"
            "non_diegetic_music: N/A"
        )
        zh = f"（{tag} 中文对照）{image_path.stem} 的 H3 提示词翻译。"
        return GenerationResult(
            prompt_en=en,
            prompt_zh=zh,
            raw_response=f"<think>internal</think>\n===H3_PROMPT_EN===\n{en}\n===TRANSLATION_ZH===\n{zh}",
            model="Huihui-UD-IQ3_XXS",
            elapsed_sec=0.12,
            finish_reason="stop",
            warnings=validate_h3_prompt(en, finish_reason="stop"),
        )


def _create_sample_image(path: Path, size=(640, 480), mode="RGB") -> None:
    img = Image.new(mode, size, color=(120, 180, 220, 255) if "A" in mode else (120, 180, 220))
    img.save(path)


class TestStrataParsingAndImage(unittest.TestCase):
    def test_strip_thinking_and_parse_bilingual(self) -> None:
        raw = (
            "<think>Let me analyze the image carefully...</think>\n"
            "===H3_PROMPT_EN===\n"
            "```text\n"
            "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n"
            "```\n"
            "===TRANSLATION_ZH===\n"
            "对于目标视频，在 0.00 秒处完整参考 <Picture 1>。\n"
        )
        en, zh = parse_bilingual_output(raw)
        self.assertIn("<Picture 1>", en)
        self.assertNotIn("```", en)
        self.assertNotIn("<think>", en)
        self.assertIn("0.00 秒", zh)

    def test_parse_optimized_ideas(self) -> None:
        raw = (
            "<think>brainstorming</think>\n"
            "===IDEA_1===\n缓慢推进镜头，人物轻眨眼微笑。\n"
            "===IDEA_2===\n轻微右移镜头，风吹动发丝，光影流动。\n"
        )
        ideas = parse_optimized_ideas(raw, expected_count=2)
        self.assertEqual(len(ideas), 2)
        self.assertIn("缓慢推进", ideas[0])
        self.assertIn("轻微右移", ideas[1])

    def test_parse_variant_zh_delimiter_and_validator(self) -> None:
        raw = (
            "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n\n"
            'integrated_multimodal_description: [Shot 1] A neon sign reads "营业中" and she (S1) says: <d>[Mandarin] 今天天气真不错，我们出去走走吧。</d>\n\n'
            "overall_soundscape: Soft wind.\n\n"
            "non_diegetic_music: N/A\n\n"
            "===H3_PROMPT_ZH===\n"
            "对于目标视频，在 0.00 秒处完整参考 <Picture 1>。"
        )
        en, zh = parse_bilingual_output(raw)
        self.assertNotIn("===H3_PROMPT_ZH===", en)
        self.assertIn("0.00 秒", zh)
        # Dialogue & quoted Chinese should NOT trigger false warning
        self.assertEqual(validate_h3_prompt(en, finish_reason="stop"), [])

        # Missing alignment + missing sections + truncation should report warnings
        bad_warns = validate_h3_prompt("integrated_multimodal_description: [Shot 1] 这是一段缺少首帧和段头的中文描述", finish_reason="length")
        self.assertTrue(any("截断" in w for w in bad_warns))
        self.assertTrue(any("首帧对齐" in w for w in bad_warns))
        self.assertTrue(any("overall_soundscape:" in w for w in bad_warns))

        # Pure Chinese H3 prompt with proper structure should pass with 0 warnings
        zh_only_valid = (
            "对于目标视频，在目标视频的 0.00 秒处，<Picture 1>（来自 [Shot 1]）被完全引用。\n\n"
            "integrated_multimodal_description: [Shot 1] 实拍电影质感，中景镜头缓慢推进。\n\n"
            "overall_soundscape: 轻微风声与柔和环境底噪。\n\n"
            "non_diegetic_music: N/A"
        )
        self.assertEqual(validate_h3_prompt(zh_only_valid, finish_reason="stop"), [])

    def test_unclosed_think_block(self) -> None:
        self.assertEqual(strip_thinking_and_fences("hello <think>cut off"), "hello")

    def test_fallback_chinese_heading(self) -> None:
        raw = "integrated_multimodal_description: [Shot 1] Test.\n\n中文对照：\n这是一个测试。"
        en, zh = parse_bilingual_output(raw)
        self.assertTrue(en.startswith("integrated_multimodal_description"))
        self.assertEqual(zh, "这是一个测试。")

    def test_encode_image_data_url_rgba_resize(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            img_path = Path(td) / "big_rgba.png"
            _create_sample_image(img_path, size=(2000, 1000), mode="RGBA")
            data_url = encode_image_data_url(img_path, max_side=500, jpeg_quality=80)
            self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))
            self.assertGreater(len(data_url), 100)

    def test_compose_instructions(self) -> None:
        appended = compose_user_instruction(
            global_prompt="Cinematic slow push in",
            custom_prompt="Character smiles gently",
            custom_mode="append",
        )
        self.assertIn("Cinematic slow push in", appended)
        self.assertIn("Character smiles gently", appended)

        overridden = compose_user_instruction(
            global_prompt="Cinematic slow push in",
            custom_prompt="Static shot only",
            custom_mode="override",
        )
        self.assertNotIn("Cinematic slow push in", overridden)
        self.assertIn("Static shot only", overridden)

        opt_msg = compose_optimizer_instruction(
            global_prompt="电影感",
            custom_prompt="微风吹发",
            count=2,
        )
        self.assertIn("===IDEA_1===", opt_msg)
        self.assertIn("===IDEA_2===", opt_msg)

        refined = compose_refine_instruction(
            current_prompt_en="integrated_multimodal_description: [Shot 1] Fast pan.",
            refine_instruction="Slow down the camera pan.",
        )
        self.assertIn("Fast pan.", refined)
        self.assertIn("Slow down the camera pan.", refined)


class TestWebAppEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.img_dir = self.root / "frames"
        self.img_dir.mkdir()
        self.prompts_dir = self.root / "prompts"
        shutil.copytree(PROMPTS_DIR, self.prompts_dir)

        _create_sample_image(self.img_dir / "shot_1.png")
        _create_sample_image(self.img_dir / "shot_2.jpg")
        _create_sample_image(self.img_dir / "shot_10.webp")
        (self.img_dir / "shot_1.txt").write_text("镜头缓慢推进，人物微微微笑", encoding="utf-8")

        self.cfg_store = ConfigStore(
            config_path=self.root / "config.json",
            prompts_dir=self.prompts_dir,
        )
        self.proj_store = ProjectStore()
        self.mock_strata = MockStrataClient()
        self.app = create_app(
            config_store=self.cfg_store,
            project_store=self.proj_store,
            strata_client=self.mock_strata,
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _wait_queue_idle(self, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st = self.client.get("/api/queue/status").json()
            if not st["running"]:
                return st
            time.sleep(0.05)
        raise AssertionError("Queue did not finish within timeout")

    def test_prompt_library_crud(self) -> None:
        lib = self.client.get("/api/system-prompts").json()
        names = [p["name"] for p in lib["prompts"]]
        self.assertIn("01_H3标准电影_I2VA.md", names)
        self.assertIn("02_H3台词叙事_I2VA.md", names)
        self.assertIn("03_H3极简纯环境音_I2VA.md", names)
        self.assertTrue(lib["optimizer_prompt"])

        # Create a custom template
        created = self.client.post(
            "/api/system-prompts",
            json={"name": "04_H3动漫", "content": "Custom anime H3 prompt"},
        )
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()["prompt"]["name"], "04_H3动漫.md")

        # Delete it
        deleted = self.client.delete("/api/system-prompts/04_H3动漫.md")
        self.assertEqual(deleted.status_code, 200)

    def test_two_stage_and_multi_variant_workflow(self) -> None:
        self.assertEqual(self.client.get("/").status_code, 200)

        # Load folder
        load_res = self.client.post("/api/project/load", json={"input_dir": str(self.img_dir)})
        self.assertEqual(load_res.status_code, 200)
        summary = load_res.json()
        self.assertEqual([i["filename"] for i in summary["items"]], ["shot_1.png", "shot_2.jpg", "shot_10.webp"])
        self.assertEqual(summary["items"][0]["custom_prompt"], "镜头缓慢推进，人物微微微笑")

        # Configure: 2 system prompts + AI optimize user prompt ON + 2 variants each => 4 variants per image!
        res_cfg = self.client.put(
            "/api/config",
            json={
                "global_user_prompt": "电影质感",
                "optimize_user_prompt": True,
                "variants_per_prompt": 2,
                "selected_system_prompts": ["01_H3标准电影_I2VA.md", "02_H3台词叙事_I2VA.md"],
                "auto_stop_strata_after_batch": True,
            },
        )
        self.assertEqual(res_cfg.status_code, 200)

        # Stage-1 only on shot_1.png
        opt_res = self.client.post(
            "/api/queue/single",
            json={"filename": "shot_1.png", "action": "optimize_only"},
        )
        self.assertEqual(opt_res.status_code, 200)
        self._wait_queue_idle()

        shot1 = self.client.get("/api/items/shot_1.png").json()
        self.assertEqual(shot1["status"], "pending")
        self.assertEqual(len(shot1["optimized_prompts"]), 2)

        # Edit optimized prompts manually, then generate using existing optimized prompts
        edited_opts = ["手改优化方向A：缓慢推近", "手改优化方向B：环绕运镜"]
        patch_opt = self.client.patch(
            "/api/items/shot_1.png",
            json={"optimized_prompts": edited_opts},
        )
        self.assertEqual(patch_opt.status_code, 200)

        gen_from_opt = self.client.post(
            "/api/queue/single",
            json={"filename": "shot_1.png", "action": "generate", "use_existing_optimized": True},
        )
        self.assertEqual(gen_from_opt.status_code, 200)
        self._wait_queue_idle()

        shot1_done = self.client.get("/api/items/shot_1.png").json()
        self.assertEqual(shot1_done["status"], "done")
        self.assertEqual(len(shot1_done["variants"]), 4)
        self.assertEqual(shot1_done["variants"][0]["optimized_user_prompt"], edited_opts[0])
        self.assertEqual(shot1_done["variants"][1]["optimized_user_prompt"], edited_opts[1])

        # Verify dedicated folder has image copy + 4 EN txt + 4 ZH txt + 4 USER txt
        out_dir = self.img_dir / "_h3_prompts"
        shot1_dir = out_dir / "shot_1"
        self.assertTrue((shot1_dir / "shot_1.png").is_file())
        en_files = [p for p in shot1_dir.glob("shot_1__*.txt") if not p.name.endswith((".zh.txt", ".user.txt"))]
        zh_files = list(shot1_dir.glob("shot_1__*.zh.txt"))
        user_files = list(shot1_dir.glob("shot_1__*.user.txt"))
        self.assertEqual(len(en_files), 4)
        self.assertEqual(len(zh_files), 4)
        self.assertEqual(len(user_files), 4)

        # Refine variant v2 specifically
        ref_res = self.client.post(
            "/api/queue/single",
            json={
                "filename": "shot_1.png",
                "action": "refine",
                "variant_id": "v2",
                "instruction": "镜头更慢一点",
            },
        )
        self.assertEqual(ref_res.status_code, 200)
        self._wait_queue_idle()

        shot1_ref = self.client.get("/api/items/shot_1.png").json()
        self.assertIn("(REFINED)", shot1_ref["variants"][1]["prompt_en"])
        self.assertNotIn("(REFINED)", shot1_ref["variants"][0]["prompt_en"])

        # Manual edit on specific variant v3
        patch_v3 = self.client.patch(
            "/api/items/shot_1.png/variants/v3",
            json={"prompt_en": "MANUAL V3 EN", "prompt_zh": "手动 V3 中文"},
        )
        self.assertEqual(patch_v3.status_code, 200)
        self.assertEqual(patch_v3.json()["variants"][2]["prompt_en"], "MANUAL V3 EN")

        # Verify CSV has variant_count == 4
        with (out_dir / "prompts.csv").open("r", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[0]["variant_count"], "4")
        self.assertEqual(rows[0]["optimized_prompt_1"], edited_opts[0])

    def test_auto_retry_on_truncation_and_warning_filter(self) -> None:
        self.client.post("/api/project/load", json={"input_dir": str(self.img_dir)})
        self.client.put(
            "/api/config",
            json={
                "optimize_user_prompt": False,
                "variants_per_prompt": 1,
                "selected_system_prompts": ["01_H3标准电影_I2VA.md"],
                "auto_retry_on_format_warning": True,
                "max_tokens": 4096,
            },
        )
        self.mock_strata.fail_once_truncated = True
        self.client.post(
            "/api/queue/single",
            json={"filename": "shot_2.jpg", "action": "generate"},
        )
        self._wait_queue_idle()

        # First call truncated -> auto-retried with higher max_tokens_override -> final result clean
        self.assertEqual(len(self.mock_strata.calls), 2)
        self.assertIsNotNone(self.mock_strata.calls[1]["max_tokens_override"])
        self.assertGreater(self.mock_strata.calls[1]["max_tokens_override"], 4096)

        item = self.client.get("/api/items/shot_2.jpg").json()
        self.assertEqual(item["warnings"], [])

        # Manually save malformed English prompt -> warning filter should detect it
        self.client.patch(
            "/api/items/shot_2.jpg/variants/v1",
            json={"prompt_en": "short broken prompt without headers"},
        )
        warn_items = self.client.get("/api/items?status=warning").json()["items"]
        self.assertEqual([i["filename"] for i in warn_items], ["shot_2.jpg"])

        # failed_or_warning batch mode should pick up shot_2.jpg
        batch = self.client.post(
            "/api/queue/start-batch",
            json={"mode": "failed_or_warning", "skip_locked": True},
        )
        self.assertEqual(batch.status_code, 200)
        self.assertEqual(batch.json()["added"], ["shot_2.jpg"])
        self._wait_queue_idle()
        self.assertEqual(self.client.get("/api/items/shot_2.jpg").json()["warnings"], [])

    def test_auto_optimize_custom_prompt_switch(self) -> None:
        self.client.post("/api/project/load", json={"input_dir": str(self.img_dir)})
        res = self.client.put(
            "/api/config",
            json={
                "optimize_user_prompt": False,
                "auto_optimize_custom_prompt": True,
                "variants_per_prompt": 1,
                "selected_system_prompts": ["01_H3标准电影_I2VA.md"],
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["auto_optimize_custom_prompt"])

        # Generating shot_1.png with auto_optimize_custom_prompt=True triggers Stage 1 automatically
        self.client.post(
            "/api/queue/single",
            json={"filename": "shot_1.png", "action": "generate"},
        )
        self._wait_queue_idle()
        self.assertEqual(len(self.mock_strata.opt_calls), 1)
        item = self.client.get("/api/items/shot_1.png").json()
        self.assertEqual(len(item["optimized_prompts"]), 1)
        self.assertEqual(item["variants"][0]["optimized_user_prompt"], item["optimized_prompts"][0])

    def test_move_outer_image_and_reload_from_output_dir(self) -> None:
        self.client.post("/api/project/load", json={"input_dir": str(self.img_dir)})
        self.client.put(
            "/api/config",
            json={
                "optimize_user_prompt": False,
                "auto_optimize_custom_prompt": False,
                "variants_per_prompt": 1,
                "selected_system_prompts": ["01_H3标准电影_I2VA.md"],
            },
        )
        self.client.post(
            "/api/queue/single",
            json={"filename": "shot_1.png", "action": "generate"},
        )
        self._wait_queue_idle()

        out_dir = self.img_dir / "_h3_prompts"
        moved_img = out_dir / "shot_1" / "shot_1.png"
        # Outer original image should be removed after verified move into per-image subfolder
        self.assertFalse((self.img_dir / "shot_1.png").exists())
        self.assertTrue(moved_img.is_file())
        self.assertTrue((out_dir / "shot_1" / "shot_1.txt").is_file())

        # Reloading outer input_dir still discovers moved shot_1.png + pending shot_2.jpg & shot_10.webp
        reloaded = self.client.post("/api/project/load", json={"input_dir": str(self.img_dir)}).json()
        self.assertEqual([i["filename"] for i in reloaded["items"]], ["shot_1.png", "shot_2.jpg", "shot_10.webp"])
        self.assertEqual(reloaded["items"][0]["image_path"], str(moved_img))
        self.assertEqual(self.client.get("/api/thumb/shot_1.png").status_code, 200)

        # Directly loading the _h3_prompts folder discovers shot_1.png and allows editing & regenerating in place
        direct = self.client.post("/api/project/load", json={"input_dir": str(out_dir)}).json()
        self.assertEqual(direct["output_dir"], str(out_dir))
        self.assertEqual([i["filename"] for i in direct["items"]], ["shot_1.png"])

        self.client.patch("/api/items/shot_1.png", json={"custom_prompt": "重新修改后的限定词"})
        self.client.post(
            "/api/queue/single",
            json={"filename": "shot_1.png", "action": "generate"},
        )
        self._wait_queue_idle()
        # Still inside the same folder (not nested), and image still intact
        self.assertTrue(moved_img.is_file())
        self.assertFalse((out_dir / "_h3_prompts").exists())

    def test_sort_by_generated_time_desc(self) -> None:
        self.client.post("/api/project/load", json={"input_dir": str(self.img_dir)})
        self.client.put(
            "/api/config",
            json={
                "optimize_user_prompt": False,
                "auto_optimize_custom_prompt": False,
                "variants_per_prompt": 1,
                "selected_system_prompts": ["01_H3标准电影_I2VA.md"],
            },
        )
        # Generate shot_1.png first, then shot_10.webp later -> shot_10.webp should appear first
        self.client.post("/api/queue/single", json={"filename": "shot_1.png", "action": "generate"})
        self._wait_queue_idle()
        # Set an earlier timestamp on shot_1.png deterministically to avoid 1-second clock ties
        with self.proj_store._lock:
            self.proj_store._items["shot_1.png"].generated_at = "2026-01-01 10:00:00"

        self.client.post("/api/queue/single", json={"filename": "shot_10.webp", "action": "generate"})
        self._wait_queue_idle()

        items = self.client.get("/api/items").json()["items"]
        self.assertEqual([i["filename"] for i in items], ["shot_10.webp", "shot_1.png", "shot_2.jpg"])

        # Refine (regenerate) shot_1.png -> shot_1.png must jump to the very front!
        with self.proj_store._lock:
            self.proj_store._items["shot_10.webp"].generated_at = "2026-01-01 11:00:00"
        self.client.post(
            "/api/queue/single",
            json={
                "filename": "shot_1.png",
                "action": "refine",
                "variant_id": "v1",
                "instruction": "镜头更慢",
            },
        )
        self._wait_queue_idle()
        items_after_refine = self.client.get("/api/items").json()["items"]
        self.assertEqual([i["filename"] for i in items_after_refine], ["shot_1.png", "shot_10.webp", "shot_2.jpg"])

        # Optimize-only on shot_1.png (which already had H3 prompt) -> clears old H3 prompt & moves to top!
        with self.proj_store._lock:
            self.proj_store._items["shot_1.png"].generated_at = "2026-01-01 12:00:00"
        self.client.post(
            "/api/queue/single",
            json={"filename": "shot_1.png", "action": "optimize_only"},
        )
        self._wait_queue_idle()
        shot1_after_opt = self.client.get("/api/items/shot_1.png").json()
        self.assertEqual(shot1_after_opt["status"], "pending")
        self.assertEqual(shot1_after_opt["prompt_en"], "")
        self.assertEqual(shot1_after_opt["variants"], [])
        self.assertTrue(len(shot1_after_opt["optimized_prompts"]) >= 1)
        items_after_opt = self.client.get("/api/items").json()["items"]
        self.assertEqual(items_after_opt[0]["filename"], "shot_1.png")


class TelaIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        from auto_prompt.tela_client import build_generation_payload

        self.build_generation_payload = build_generation_payload
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.img_dir = self.root / "images"
        self.img_dir.mkdir()
        Image.new("RGB", (64, 64), (120, 80, 40)).save(self.img_dir / "shot_1.png")

        self.cfg_store = ConfigStore(
            config_path=self.root / "config.json",
            prompts_dir=self.root / "prompts",
        )
        self.proj_store = ProjectStore()

        class FakeTelaClient:
            def __init__(self) -> None:
                self.calls: list[dict[str, object]] = []

            def check_status(self, base_url: str, *, timeout: float = 3.0) -> dict[str, object]:
                return {
                    "online": True,
                    "base_url": base_url.rstrip("/"),
                    "recipes": [{"id": "rec_h3_cinema", "name": "H3 电影配方", "badge": "自定义"}],
                    "error": "",
                }

            def list_recipes(self, base_url: str, *, timeout: float = 5.0) -> list[dict[str, object]]:
                return [
                    {
                        "id": "rec_h3_cinema",
                        "name": "H3 电影配方",
                        "badge": "自定义",
                        "source": "user",
                        "target_task": "video",
                        "params": {"steps": 12, "cfg": 1.0},
                    }
                ]

            def send_prompt_and_image(
                self,
                cfg,
                image_path: Path,
                prompt_en: str,
                *,
                mode: str = "",
                recipe_id: str | None = None,
                aspect: str = "",
                seconds: float | None = None,
            ) -> dict[str, object]:
                call = {
                    "base_url": cfg.tela_base_url,
                    "image_path": str(image_path),
                    "prompt_en": prompt_en,
                    "mode": mode or cfg.tela_target_mode,
                    "recipe_id": cfg.tela_recipe_id if recipe_id is None else recipe_id,
                    "aspect": aspect or cfg.tela_aspect,
                    "seconds": cfg.tela_seconds if seconds is None else seconds,
                }
                self.calls.append(call)
                return {
                    "ok": True,
                    "base_url": cfg.tela_base_url,
                    "endpoint": "/api/generate/video",
                    "mode": call["mode"],
                    "recipe_id": call["recipe_id"],
                    "recipe_name": "H3 电影配方" if call["recipe_id"] == "rec_h3_cinema" else "",
                    "upload_path": "/tmp/uploads/shot_1.png",
                    "queued": 1,
                    "task_ids": ["task-12345678"],
                }

        self.fake_tela = FakeTelaClient()
        self.app = create_app(
            config_store=self.cfg_store,
            project_store=self.proj_store,
            tela_client=self.fake_tela,  # type: ignore[arg-type]
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_build_generation_payload_modes_and_recipe_merge(self) -> None:
        ep, p = self.build_generation_payload(
            mode="video_fl2va",
            uploaded_path="/out/a.png",
            prompt_en="integrated_multimodal_description: test",
            aspect="16:9",
            seconds=6,
            recipe_params={"steps": 8, "first_frame": "/old.png", "prompt": "old"},
        )
        self.assertEqual(ep, "/api/generate/video")
        self.assertEqual(p["video_submode"], "fl2va")
        self.assertEqual(p["first_frame"], "/out/a.png")
        self.assertEqual(p["prompt"], "integrated_multimodal_description: test")
        self.assertEqual(p["steps"], 8)
        self.assertEqual(p["seconds"], 6.0)
        self.assertTrue(p["keep_raw"])

        ep2, p2 = self.build_generation_payload(
            mode="video_multiref",
            uploaded_path="/out/b.png",
            prompt_en="hello",
        )
        self.assertEqual(ep2, "/api/generate/video")
        self.assertEqual(p2["video_submode"], "multiref")
        self.assertEqual(p2["ref_items"], ["/out/b.png"])

        ep3, p3 = self.build_generation_payload(
            mode="image",
            uploaded_path="/out/c.png",
            prompt_en="still frame",
            aspect="9:16",
        )
        self.assertEqual(ep3, "/api/generate/image")
        self.assertEqual(p3["ref_images"], ["/out/c.png"])
        self.assertEqual(p3["aspect"], "9:16")

    def test_tela_config_status_recipes_and_send(self) -> None:
        self.client.put(
            "/api/config",
            json={
                "tela_base_url": "http://127.0.0.1:17860/",
                "tela_target_mode": "video_fl2va",
                "tela_recipe_id": "rec_h3_cinema",
                "tela_aspect": "9:16",
                "tela_seconds": 7.5,
            },
        )
        cfg = self.client.get("/api/config").json()
        self.assertEqual(cfg["tela_base_url"], "http://127.0.0.1:17860")
        self.assertEqual(cfg["tela_recipe_id"], "rec_h3_cinema")

        st = self.client.get("/api/tela/status").json()
        self.assertTrue(st["online"])
        self.assertEqual(len(st["recipes"]), 1)

        rec = self.client.get("/api/tela/recipes").json()
        self.assertEqual(rec["recipes"][0]["id"], "rec_h3_cinema")

        self.client.post("/api/project/load", json={"input_dir": str(self.img_dir)})
        # Empty prompt should return 400
        bad = self.client.post("/api/tela/send", json={"filename": "shot_1.png", "prompt_en": ""})
        self.assertEqual(bad.status_code, 400)

        ok = self.client.post(
            "/api/tela/send",
            json={
                "filename": "shot_1.png",
                "prompt_en": "integrated_multimodal_description: slow dolly in",
            },
        )
        self.assertEqual(ok.status_code, 200)
        data = ok.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["recipe_name"], "H3 电影配方")
        self.assertEqual(data["task_ids"], ["task-12345678"])
        self.assertEqual(len(self.fake_tela.calls), 1)
        self.assertEqual(self.fake_tela.calls[0]["prompt_en"], "integrated_multimodal_description: slow dolly in")
        self.assertEqual(self.fake_tela.calls[0]["recipe_id"], "rec_h3_cinema")
        self.assertEqual(self.fake_tela.calls[0]["aspect"], "9:16")

    def test_build_draft_payload_modes(self) -> None:
        from auto_prompt.tela_client import build_draft_payload

        ep, p = build_draft_payload(
            mode="video_fl2va",
            media={
                "path": "C:/out/uploads/a.png",
                "url": "/outputs/uploads/a.png",
                "thumb_url": "/api/thumb?path=a.png",
                "orig_name": "a.png",
                "media_type": "image",
            },
            prompt_en="slow dolly in",
            recipe_id="rec_h3",
            recipe_name="H3 配方",
            aspect="16:9",
            seconds=6.5,
        )
        self.assertEqual(ep, "/api/workflow/draft")
        self.assertEqual(p["mode"], "video_fl2va")
        self.assertEqual(p["prompt"], "slow dolly in")
        self.assertEqual(p["recipe_id"], "rec_h3")
        self.assertEqual(p["aspect"], "16:9")
        self.assertEqual(p["seconds"], 6.5)
        self.assertEqual(p["media"]["url"], "/outputs/uploads/a.png")

        ep_img, p_img = build_draft_payload(
            mode="image",
            media={"path": "C:/out/uploads/b.png", "orig_name": "b.png"},
            prompt_en="portrait",
            seconds=5.0,
        )
        self.assertEqual(ep_img, "/api/workflow/draft")
        self.assertEqual(p_img["mode"], "image")
        self.assertNotIn("seconds", p_img)

    def test_strata_stream_utf8_without_charset_header(self) -> None:
        from auto_prompt.strata_client import StrataClient

        client = StrataClient()
        cfg = AppConfig(strata_base_url="http://127.0.0.1:8080", strata_model="fake-model")

        class FakeStreamResp:
            status_code = 200
            headers = {"content-type": "text/event-stream"}
            encoding = "ISO-8859-1"

            def iter_lines(self, decode_unicode: bool = False):
                lines = [
                    'data: {"choices":[{"delta":{"content":"===IDEA_1===\\n"}}]}',
                    'data: {"choices":[{"delta":{"content":"镜头缓慢推进，"}}]}',
                    'data: {"choices":[{"delta":{"content":"微风吹动衣摆。"},"finish_reason":"stop"}]}',
                    "data: [DONE]",
                ]
                for ln in lines:
                    yield ln if decode_unicode else ln.encode("utf-8")

            def close(self) -> None:
                pass

        seen: list[list[str]] = []
        client._session.post = lambda *a, **kw: FakeStreamResp()  # type: ignore[method-assign]
        res = client.optimize_user_prompts(
            cfg=cfg,
            optimizer_system_prompt="sys",
            image_path=self.img_dir / "shot_1.png",
            user_text="user",
            count=1,
            on_progress=lambda _raw, ideas: seen.append(ideas),
        )
        self.assertEqual(res.ideas, ["镜头缓慢推进，微风吹动衣摆。"])
        self.assertTrue(len(seen) >= 2)
        self.assertEqual(seen[-1], ["镜头缓慢推进，微风吹动衣摆。"])

    def test_rerun_selected_force_reoptimizes_user_prompt(self) -> None:
        from auto_prompt.server import create_app

        fake = MockStrataClient()
        app = create_app(
            config_store=self.cfg_store,
            project_store=self.proj_store,
            strata_client=fake,  # type: ignore[arg-type]
            tela_client=self.fake_tela,  # type: ignore[arg-type]
        )
        tc = TestClient(app)
        tc.put(
            "/api/config",
            json={
                "optimize_user_prompt": False,
                "auto_optimize_custom_prompt": True,
                "variants_per_prompt": 1,
            },
        )
        tc.post("/api/project/load", json={"input_dir": str(self.img_dir)})
        tc.put(
            "/api/items/shot_1.png",
            json={"optimized_prompts": ["旧的优化用户词"]},
        )
        fake.opt_calls.clear()
        res = tc.post(
            "/api/queue/start-batch",
            json={"mode": "selected", "filenames": ["shot_1.png"], "skip_locked": True},
        )
        self.assertEqual(res.status_code, 200)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            st = tc.get("/api/queue/status").json()
            if not st["running"] and st["pending_count"] == 0:
                break
            time.sleep(0.05)
        self.assertEqual(len(fake.opt_calls), 1)
        self.assertEqual(fake.opt_calls[0]["image"], "shot_1.png")

    def test_rerun_resets_status_to_pending_and_persists_across_reload(self) -> None:
        from auto_prompt.project_store import ProjectStore
        from auto_prompt.queue_manager import QueueManager

        ps = ProjectStore()
        ps.load_folder(self.img_dir)
        ps.save_generation_result(
            "shot_1.png",
            prompt_en="For the target video, at 0.00 seconds <Picture 1>.",
            prompt_zh="中文",
            model="m",
            elapsed_sec=0.1,
        )
        self.assertEqual(ps.get_item("shot_1.png").status, "done")  # type: ignore[union-attr]

        qm = QueueManager(
            config_store=self.cfg_store,
            project_store=ps,
            strata_client=MockStrataClient(),
        )
        # Pause queue so enqueued rerun stays queued (not yet finished)
        qm.pause()
        res = qm.enqueue_batch(["shot_1.png"], skip_locked=True, reset_to_pending=True)
        self.assertEqual(res["added"], ["shot_1.png"])
        self.assertEqual(ps.get_item("shot_1.png").status, "pending")  # type: ignore[union-attr]

        # Reloading from disk must keep explicit status="pending" despite old prompt_en
        ps2 = ProjectStore()
        ps2.load_folder(self.img_dir)
        self.assertEqual(ps2.get_item("shot_1.png").status, "pending")  # type: ignore[union-attr]
        qm.stop()

    def test_reset_item_moves_image_back_to_outer_and_clears_prompts(self) -> None:
        from auto_prompt.project_store import ProjectStore

        ps = ProjectStore()
        ps.load_folder(self.img_dir)
        ps.save_generation_result(
            "shot_1.png",
            prompt_en="For the target video, at 0.00 seconds <Picture 1>.",
            prompt_zh="中文翻译",
            model="m",
            elapsed_sec=0.2,
        )
        inner_dir = self.img_dir / "_h3_prompts" / "shot_1"
        self.assertTrue((inner_dir / "shot_1.png").is_file())
        self.assertFalse((self.img_dir / "shot_1.png").is_file())

        info = ps.reset_item_to_outer("shot_1.png")
        self.assertTrue(info["moved"])
        self.assertTrue(info["removed_folder"])
        self.assertTrue((self.img_dir / "shot_1.png").is_file())
        self.assertFalse(inner_dir.exists())

        item = ps.get_item("shot_1.png")
        assert item is not None
        self.assertEqual(item.status, "pending")
        self.assertEqual(item.prompt_en, "")
        self.assertEqual(item.prompt_zh, "")
        self.assertEqual(item.output_folder, "")


class ConstraintSuggestionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.img_dir = self.root / "frames"
        self.img_dir.mkdir()
        _create_sample_image(self.img_dir / "shot_1.png")
        self.prompts_dir = self.root / "prompts"
        shutil.copytree(PROMPTS_DIR, self.prompts_dir)

        from auto_prompt.strata_client import ConstraintSuggestionsResult

        class MockSuggestStrata(MockStrataClient):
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
                on_progress=None,
                stop_event=None,
            ) -> ConstraintSuggestionsResult:
                self.last_suggest_prompts = {
                    "action_system_prompt": action_system_prompt,
                    "dialogue_system_prompt": dialogue_system_prompt,
                }
                actions = [f"动作方案{i}：主体大幅度转身并抬手" for i in range(1, count + 1)] if target in ("action", "both") else []
                dialogues = [f"台词方案{i}：「……别停，看着我。」（轻声挑逗）" for i in range(1, count + 1)] if target in ("dialogue", "both") else []
                if on_progress is not None:
                    on_progress("mock", actions, dialogues)
                return ConstraintSuggestionsResult(
                    actions=actions,
                    dialogues=dialogues,
                    raw_response="mock",
                    model="Huihui-UD-IQ3_XXS",
                    elapsed_sec=0.04,
                )

        self.cfg_store = ConfigStore(config_path=self.root / "config.json", prompts_dir=self.prompts_dir)
        self.proj_store = ProjectStore()
        self.mock_strata = MockSuggestStrata()
        self.app = create_app(
            config_store=self.cfg_store,
            project_store=self.proj_store,
            strata_client=self.mock_strata,
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _wait_idle(self) -> None:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if not self.client.get("/api/queue/status").json()["running"]:
                return
            time.sleep(0.05)
        raise AssertionError("Queue did not become idle")

    def test_parse_constraint_candidates(self) -> None:
        from auto_prompt.strata_client import parse_constraint_candidates

        raw = (
            "<think>plan</think>\n"
            "===ACTION_1===\n动作A\n"
            "===ACTION_2===\n动作B\n"
            "===ACTION_3===\n动作C\n"
            "===DIALOGUE_1===\n台词A\n"
            "===DIALOGUE_2===\n台词B\n"
            "===DIALOGUE_3===\n台词C\n"
        )
        actions, dialogues = parse_constraint_candidates(raw, target="both")
        self.assertEqual(actions, ["动作A", "动作B", "动作C"])
        self.assertEqual(dialogues, ["台词A", "台词B", "台词C"])

    def test_suggest_actions_dialogues_and_combined_generation(self) -> None:
        self.client.post("/api/project/load", json={"input_dir": str(self.img_dir)})
        self.client.put(
            "/api/config",
            json={
                "optimize_user_prompt": False,
                "auto_optimize_custom_prompt": False,
                "variants_per_prompt": 1,
                "selected_system_prompts": ["01_H3标准电影_I2VA.md"],
            },
        )

        # Generate both 4 action + 4 dialogue candidates
        res = self.client.post(
            "/api/queue/single",
            json={"filename": "shot_1.png", "action": "suggest_constraints"},
        )
        self.assertEqual(res.status_code, 200)
        self._wait_idle()

        item = self.client.get("/api/items/shot_1.png").json()
        self.assertEqual(item["status"], "pending")
        self.assertEqual(len(item["action_candidates"]), 4)
        self.assertEqual(len(item["dialogue_candidates"]), 4)

        # User picks candidate #1 for action and #2 for dialogue
        self.client.patch(
            "/api/items/shot_1.png",
            json={
                "action_prompt": item["action_candidates"][0],
                "dialogue_prompt": item["dialogue_candidates"][1],
                "custom_prompt": "缓慢推近",
            },
        )

        # Generate H3 -> combined constraint block must include action, dialogue, and other
        self.client.post(
            "/api/queue/single",
            json={"filename": "shot_1.png", "action": "generate"},
        )
        self._wait_idle()

        last_call = self.mock_strata.calls[-1]
        self.assertIn("【动作限定】", last_call["user_text"])
        self.assertIn("动作方案1", last_call["user_text"])
        self.assertIn("【台词限定】", last_call["user_text"])
        self.assertIn("台词方案2", last_call["user_text"])
        self.assertIn("【其他限定】", last_call["user_text"])

    def test_custom_action_and_dialogue_suggester_prompts_api(self) -> None:
        # Reserved helper prompts should not appear in H3 system prompt list
        lib = self.client.get("/api/system-prompts").json()
        names = [p["name"] for p in lib["prompts"]]
        self.assertNotIn("action_suggester.md", names)
        self.assertNotIn("dialogue_suggester.md", names)
        self.assertTrue(lib["action_suggester_prompt"])
        self.assertTrue(lib["dialogue_suggester_prompt"])

        # Update both custom prompts via API
        self.assertEqual(
            self.client.put("/api/action-suggester-prompt", json={"content": "自定义动作指令XYZ"}).status_code,
            200,
        )
        self.assertEqual(
            self.client.put("/api/dialogue-suggester-prompt", json={"content": "自定义台词指令ABC"}).status_code,
            200,
        )

        # Trigger suggest_constraints and verify custom prompts were passed in
        self.client.post("/api/project/load", json={"input_dir": str(self.img_dir)})
        self.client.post(
            "/api/queue/single",
            json={"filename": "shot_1.png", "action": "suggest_constraints"},
        )
        self._wait_idle()
        self.assertEqual(self.mock_strata.last_suggest_prompts["action_system_prompt"], "自定义动作指令XYZ")
        self.assertEqual(self.mock_strata.last_suggest_prompts["dialogue_system_prompt"], "自定义台词指令ABC")

        # Reset both back to defaults
        self.assertEqual(self.client.post("/api/action-suggester-prompt/reset").status_code, 200)
        self.assertEqual(self.client.post("/api/dialogue-suggester-prompt/reset").status_code, 200)


if __name__ == "__main__":
    unittest.main()
