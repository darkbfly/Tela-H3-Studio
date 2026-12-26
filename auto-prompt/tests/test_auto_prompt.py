"""Unit and FastAPI integration tests for Auto-Prompt."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import time
import unittest

from fastapi.testclient import TestClient
from PIL import Image

from auto_prompt.config import AppConfig, ConfigStore
from auto_prompt.project_store import ProjectStore
from auto_prompt.server import create_app
from auto_prompt.strata_client import (
    GenerationResult,
    StrataClient,
    compose_refine_instruction,
    compose_user_instruction,
    encode_image_data_url,
    parse_bilingual_output,
    strip_thinking_and_fences,
)


class MockStrataClient(StrataClient):
    """Deterministic in-memory StrataClient for fast, offline testing."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[dict] = []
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

    def generate_prompt(
        self,
        *,
        cfg: AppConfig,
        system_prompt: str,
        image_path: Path,
        user_text: str,
        model_override: str = "",
    ) -> GenerationResult:
        self.calls.append(
            {
                "image": image_path.name,
                "user_text": user_text,
                "system_prompt_len": len(system_prompt),
            }
        )
        is_refine = "Modification request:" in user_text
        tag = "REFINED" if is_refine else "GEN"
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

    def test_unclosed_think_block(self) -> None:
        self.assertEqual(strip_thinking_and_fences("hello <think>cut off"), "hello")

    def test_fallback_chinese_heading(self) -> None:
        raw = "integrated_multimodal_description: [Shot 1] Test.\n\n中文对照：\n这是一个测试。"
        en, zh = parse_bilingual_output(raw)
        self.assertTrue(en.startswith("integrated_multimodal_description"))
        self.assertEqual(zh, "这是一个测试。")

    def test_encode_image_data_url_rgba_resize(self) -> None:
        tmp_dir = Path(__file__).resolve().parent / "_tmp_img"
        tmp_dir.mkdir(exist_ok=True)
        try:
            img_path = tmp_dir / "big_rgba.png"
            _create_sample_image(img_path, size=(2000, 1000), mode="RGBA")
            data_url = encode_image_data_url(img_path, max_side=500, jpeg_quality=80)
            self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))
            self.assertGreater(len(data_url), 100)
        finally:
            for f in tmp_dir.glob("*"):
                f.unlink(missing_ok=True)
            tmp_dir.rmdir()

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

        refined = compose_refine_instruction(
            current_prompt_en="integrated_multimodal_description: [Shot 1] Fast pan.",
            refine_instruction="Slow down the camera pan.",
        )
        self.assertIn("Fast pan.", refined)
        self.assertIn("Slow down the camera pan.", refined)


class TestWebAppEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.img_dir = self.root / "frames"
        self.img_dir.mkdir()

        _create_sample_image(self.img_dir / "shot_1.png")
        _create_sample_image(self.img_dir / "shot_2.jpg")
        _create_sample_image(self.img_dir / "shot_10.webp")
        (self.img_dir / "shot_1.txt").write_text("镜头缓慢推进，人物微微微笑", encoding="utf-8")

        self.cfg_store = ConfigStore(config_path=self.root / "config.json")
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

    def test_full_workflow(self) -> None:
        # 1. Index & config
        self.assertEqual(self.client.get("/").status_code, 200)
        cfg = self.client.get("/api/config").json()
        self.assertEqual(cfg["strata_base_url"], "http://192.168.1.10:8080")

        # Enable auto-stop Strata after batch
        res_cfg = self.client.put(
            "/api/config",
            json={"global_user_prompt": "电影质感", "auto_stop_strata_after_batch": True},
        )
        self.assertEqual(res_cfg.status_code, 200)
        self.assertTrue(res_cfg.json()["auto_stop_strata_after_batch"])

        # 2. Load folder (natural sort: shot_1, shot_2, shot_10)
        load_res = self.client.post("/api/project/load", json={"input_dir": str(self.img_dir)})
        self.assertEqual(load_res.status_code, 200)
        summary = load_res.json()
        names = [i["filename"] for i in summary["items"]]
        self.assertEqual(names, ["shot_1.png", "shot_2.jpg", "shot_10.webp"])
        # Sidecar shot_1.txt should auto-populate custom_prompt
        self.assertEqual(summary["items"][0]["custom_prompt"], "镜头缓慢推进，人物微微微笑")

        # 3. Thumbnail & full image routes
        self.assertEqual(self.client.get("/api/thumb/shot_1.png").status_code, 200)
        self.assertEqual(self.client.get("/api/image/shot_1.png").status_code, 200)

        # 4. Lock shot_10.webp so batch skips it
        patch_res = self.client.patch(
            "/api/items/shot_10.webp",
            json={"locked": True, "custom_prompt": "保持静止"},
        )
        self.assertEqual(patch_res.status_code, 200)
        self.assertTrue(patch_res.json()["locked"])

        # 5. Run batch pending (should process shot_1.png and shot_2.jpg, skip shot_10.webp)
        batch_res = self.client.post(
            "/api/queue/start-batch",
            json={"mode": "pending", "skip_locked": True},
        )
        self.assertEqual(batch_res.status_code, 200)
        self.assertEqual(batch_res.json()["added"], ["shot_1.png", "shot_2.jpg"])
        self.assertEqual(batch_res.json()["skipped"], ["shot_10.webp"])

        q_done = self._wait_queue_idle()
        self.assertEqual(q_done["completed_in_run"], 2)
        self.assertEqual(q_done["failed_in_run"], 0)
        self.assertEqual(self.mock_strata.stop_calls, 1)

        # Verify per-image output folders (image copy + EN/ZH txt) & summary files on disk
        out_dir = self.img_dir / "_h3_prompts"
        shot1_dir = out_dir / "shot_1"
        shot2_dir = out_dir / "shot_2"
        self.assertTrue((shot1_dir / "shot_1.png").is_file())
        self.assertTrue((shot1_dir / "shot_1.txt").is_file())
        self.assertTrue((shot1_dir / "shot_1.zh.txt").is_file())
        self.assertTrue((shot2_dir / "shot_2.jpg").is_file())
        self.assertTrue((shot2_dir / "shot_2.txt").is_file())
        self.assertTrue((out_dir / "prompts.json").is_file())
        self.assertTrue((out_dir / "prompts.csv").is_file())

        en_text = (shot1_dir / "shot_1.txt").read_text(encoding="utf-8")
        self.assertIn("<Picture 1>", en_text)
        self.assertIn("(GEN)", en_text)

        # Verify CSV UTF-8 BOM & content
        with (out_dir / "prompts.csv").open("r", encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["status"], "done")
        self.assertEqual(rows[0]["output_folder"], str(shot1_dir))

        # 6. Single-image AI refinement on shot_1.png
        ref_res = self.client.post(
            "/api/queue/single",
            json={
                "filename": "shot_1.png",
                "action": "refine",
                "instruction": "镜头更慢，加强风声",
            },
        )
        self.assertEqual(ref_res.status_code, 200)
        self._wait_queue_idle()

        en_refined = (shot1_dir / "shot_1.txt").read_text(encoding="utf-8")
        self.assertIn("(REFINED)", en_refined)

        # 7. Manual edit on shot_1.png syncs to disk
        edit_res = self.client.patch(
            "/api/items/shot_1.png",
            json={"prompt_en": "MANUAL EN PROMPT", "prompt_zh": "手动中文翻译"},
        )
        self.assertEqual(edit_res.status_code, 200)
        self.assertEqual((shot1_dir / "shot_1.txt").read_text(encoding="utf-8").strip(), "MANUAL EN PROMPT")
        self.assertEqual((shot1_dir / "shot_1.zh.txt").read_text(encoding="utf-8").strip(), "手动中文翻译")

        # 8. Filter by locked
        locked_items = self.client.get("/api/items?status=locked").json()["items"]
        self.assertEqual([i["filename"] for i in locked_items], ["shot_10.webp"])


if __name__ == "__main__":
    unittest.main()
