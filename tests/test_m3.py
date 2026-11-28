import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.core.schemas import RefineSectionResponse


class MilestoneThreeTest(unittest.TestCase):
    def setUp(self):
        from backend.main import create_app

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = root / "data"
        self.client = self.enterContext(TestClient(create_app(self.data, root / "config.json")))

    def test_context_parse_injects_the_selected_extract_into_dry_run(self):
        guide = "# 实验目的\n测量截止频率。\n\n# 实验原理\n计算 RC 常数。\n\n# 思考题\n误差来自哪里？\n"
        result = self.client.post(
            "/api/context/parse", data={"extract_mode": "summary"},
            files={"file": ("指导书.md", guide.encode("utf-8"), "text/markdown")},
        )
        self.assertEqual(result.status_code, 200, result.text)
        document = result.json()
        self.assertEqual(document["extract_mode"], "summary")
        self.assertGreater(document["estimated_tokens"], 0)
        response = self.client.post("/api/draft/generate", json={
            "title": "RC 实验", "context_ids": [document["context_id"]], "dry_run": True,
        })
        self.assertEqual(response.status_code, 200, response.text)
        context_layer = response.json()["assembled_prompt_layers"][3]["content"]
        self.assertIn("截止频率", context_layer)
        self.assertIn("严禁将指导书预期现象冒充本次实测结果", context_layer)

    def test_draft_snapshot_lists_formats_and_deletion_preserves_the_output(self):
        draft_id = "draft_saved"
        self.assertEqual(self.client.get(f"/api/drafts/{draft_id}").status_code, 404)
        original = {"draft_id": draft_id, "title": "采样测试", "created_at": "2026-01-01T00:00:00Z"}
        stored = self.client.put(f"/api/drafts/{draft_id}", json=original)
        self.assertEqual(stored.status_code, 200, stored.text)
        body = stored.json()
        exported = self.client.post("/api/export", json={
            "draft_id": draft_id, "draft": body, "template_id": "builtin_docx_table", "formats": ["docx"],
        })
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertEqual(self.client.get(f"/api/drafts/{draft_id}").json(), body)
        row, = self.client.get("/api/drafts").json()
        self.assertEqual(row["formats"], ["docx"])
        self.assertEqual(row["draft_id"], draft_id)
        download = exported.json()["files"][0]["download_url"]
        self.assertEqual(self.client.delete(f"/api/drafts/{draft_id}").json(), {"deleted": True})
        self.assertEqual(self.client.get("/api/drafts").json(), [])
        self.assertEqual(self.client.get(download).status_code, 200)

    def test_skills_and_presets_follow_the_handoff_routes(self):
        skill = {"id": "measurement-notes", "name": "保留测量顺序", "raw_markdown": "## 核心原则\n- 保留实验记录顺序。"}
        readonly = self.client.put("/api/skills/strict-data-fidelity", json=skill)
        self.assertEqual(readonly.status_code, 403)
        created = self.client.post("/api/skills", json=skill)
        self.assertEqual(created.status_code, 200, created.text)
        updated = self.client.put("/api/skills/measurement-notes", json=skill | {"name": "复核测量记录"})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["name"], "复核测量记录")
        preset = {"preset_id": "course_test", "name": "电路实验", "template_id": "builtin_docx_table",
                  "skill_ids": ["measurement-notes"]}
        saved = self.client.post("/api/presets", json=preset)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(self.client.get("/api/presets").json(), [saved.json()])
        self.assertEqual(self.client.delete("/api/presets/course_test").json(), {"deleted": True})
        self.assertEqual(self.client.delete("/api/skills/measurement-notes").json(), {"deleted": True})

    def test_section_refinement_uses_the_locked_response_envelope(self):
        example = RefineSectionResponse(section_key="principle", revised_text="根据实测值进行说明。")
        with patch("backend.api.m3.refine_section", return_value=example) as refine:
            response = self.client.post("/api/draft/refine", json={
                "section_key": "principle", "original_text": "根据实测数据进行分析说明。",
                "generation_options": {"include_formulas": False}, "skill_ids": ["strict-data-fidelity"],
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), example.model_dump())
        request = refine.call_args.args[1]
        self.assertFalse(request.generation_options.include_formulas)
