# -*- coding: utf-8 -*-
"""Tests for workflow draft inbox endpoints (prefill UI without enqueuing)."""

from __future__ import annotations

import unittest

from fastapi import HTTPException

from studio.routes.workspace_routes import (
    WorkflowDraftMedia,
    WorkflowDraftReq,
    api_ack_workflow_draft,
    api_create_workflow_draft,
    api_list_workflow_drafts,
    clear_workflow_drafts,
)


class WorkflowDraftRoutesTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_workflow_drafts()

    def tearDown(self) -> None:
        clear_workflow_drafts()

    def test_create_list_and_ack_draft(self) -> None:
        res = api_create_workflow_draft(
            WorkflowDraftReq(
                source="auto-prompt",
                mode="video_fl2va",
                prompt="slow dolly in on a neon street",
                recipe_id="builtin_lightx2v8",
                recipe_name="LightX2V 8步",
                aspect="16:9",
                seconds=5.0,
                media=WorkflowDraftMedia(
                    path="E:/out/uploads/shot.png",
                    url="/outputs/uploads/shot.png",
                    orig_name="shot.png",
                    media_type="image",
                ),
            )
        )
        self.assertTrue(res["ok"])
        draft_id = res["draft_id"]
        self.assertEqual(res["pending_count"], 1)
        self.assertEqual(res["draft"]["mode"], "video_fl2va")
        self.assertEqual(res["draft"]["media"]["url"], "/outputs/uploads/shot.png")

        listed = api_list_workflow_drafts(since_id=0)
        self.assertEqual(len(listed["drafts"]), 1)
        self.assertEqual(listed["drafts"][0]["id"], draft_id)

        listed_after = api_list_workflow_drafts(since_id=draft_id)
        self.assertEqual(listed_after["drafts"], [])

        acked = api_ack_workflow_draft(draft_id)
        self.assertTrue(acked["ok"])
        self.assertTrue(acked["removed"])
        self.assertEqual(acked["pending_count"], 0)

    def test_empty_draft_rejected(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            api_create_workflow_draft(WorkflowDraftReq(prompt="   "))
        self.assertEqual(ctx.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
