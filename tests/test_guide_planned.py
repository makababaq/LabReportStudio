import base64
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf
from fastapi.testclient import TestClient
from PIL import Image

from backend.core.schemas import AppSettings, LabReportDraft
from backend.main import create_app


class GuidePlannedTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = root / "data"
        self.config = root / "config.json"
        self.config.write_text(AppSettings(api_key="fixture-test-guide-key").model_dump_json(), encoding="utf-8")
        self.client = self.enterContext(TestClient(create_app(self.data, self.config)))

    def guide(self):
        with pymupdf.open() as document:
            for index in range(1, 6):
                document.new_page().insert_text((70, 70), f"GUIDE_PAGE_{index}_MARKER")
            content = document.tobytes()
        response = self.client.post("/api/guides/upload", files={"file": ("guide.pdf", content, "application/pdf")})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def images(self):
        images = []
        for color in ("red", "green", "blue"):
            source = io.BytesIO()
            Image.new("RGB", (1440, 650), color).save(source, "JPEG")
            response = self.client.post("/api/upload/image", files={"files": (f"{color}.jpg", source.getvalue(), "image/jpeg")})
            self.assertEqual(response.status_code, 200, response.text)
            images.append(response.json()[0])
        return images

    def test_three_selected_guide_pages_and_result_images_keep_distinct_boundaries(self):
        guide, results = self.guide(), self.images()
        self.assertEqual(guide["page_count"], 5)
        self.assertEqual(self.client.get(guide["pages"][1]["thumbnail_url"]).headers["content-type"], "image/jpeg")
        guide_ids = [{"guide_id": guide["guide_id"], "selected_pages": [2, 4, 5]}]
        request = {"title": "规划报告", "template_id": "builtin_latex_paper", "guides": guide_ids, "images": results}
        preview = self.client.post("/api/draft/plan-outline", json={**request, "dry_run": True})
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(len(preview.json()["assembled_prompt_layers"]), 5)
        joined = str(preview.json())
        for index in (2, 4, 5):
            self.assertIn(f"GUIDE_PAGE_{index}_MARKER", joined)
        for index in (1, 3):
            self.assertNotIn(f"GUIDE_PAGE_{index}_MARKER", joined)

        outline = [{"section_id": f"task_{index}", "title": label, "assigned_img_ids": [asset["img_id"]]}
                   for index, (label, asset) in enumerate(zip(("安装", "测量", "分析"), results, strict=True), 1)]
        with patch("backend.core.guide_planner.request_json_completion", return_value={"outline": outline}) as completion:
            planned = self.client.post("/api/draft/plan-outline", json=request)
        self.assertEqual(planned.status_code, 200, planned.text)
        multimodal = completion.call_args.args[2][1]["content"]
        images = [part["image_url"] for part in multimodal if part["type"] == "image_url"]
        self.assertEqual(len(images), 6)
        self.assertEqual([image["detail"] for image in images], ["high"] * 3 + ["low"] * 3)
        for image in images[-3:]:
            with Image.open(io.BytesIO(base64.b64decode(image["url"].split(",", 1)[1]))) as thumbnail:
                self.assertLessEqual(max(thumbnail.size), 512)

        accepted = planned.json()["outline"][:2]
        accepted[1]["title"] = "实测读数"
        accepted[1]["level"] = 2
        accepted[1]["assigned_img_ids"].append(results[2]["img_id"])
        accepted[1]["needs_table"] = True
        answers = [{"section_id": row["section_id"], "content": "已设置仪器量程。记录输出电压为 3.3 V。"}
                   for row in accepted]
        answers[1]["tables"] = [{"table_id": "tbl_1", "caption": "实测电压", "source": "image_extracted",
                                 "headers": ["量程", "电压"], "rows": [["5 V", "3.3 V"]]}]
        generation = {**request, "outline": accepted, "mode": "guide_planned", "verbosity": "concise"}
        with patch("backend.core.guide_planner.request_json_completion", return_value={"planned_sections": answers}):
            generated = self.client.post("/api/draft/generate", json=generation)
        self.assertEqual(generated.status_code, 200, generated.text)
        draft = generated.json()["draft"]
        self.assertEqual(draft["mode"], "guide_planned")
        self.assertEqual([(section["title"], section["level"]) for section in draft["planned_sections"]],
                         [("安装", 1), ("实测读数", 2)])
        self.assertEqual([[fig["img_id"] for fig in section["figures"]] for section in draft["planned_sections"]],
                         [row["assigned_img_ids"] for row in accepted])
        self.assertEqual(self.client.get("/api/drafts").json()[0]["img_count"], 3)

        output = self.client.post("/api/export", json={"draft_id": draft["draft_id"], "template_id": draft["template_id"],
                                                        "draft": draft, "formats": ["tex"]})
        self.assertEqual(output.status_code, 200, output.text)
        report = self.client.get(output.json()["files"][0]["download_url"]).text
        self.assertIn(r"\section{安装}", report)
        self.assertIn(r"\subsection{实测读数}", report)
        self.assertIn(r"\toprule", report)
        self.assertEqual(report.count(r"\includegraphics[width=0.85\linewidth, keepaspectratio]"), 3)
        self.assertNotIn("GUIDE_PAGE_", report)
        self.assertNotIn(r"\section{实验目的}", report)

        # A provider cannot add, move, or publish a teaching slide as a result figure.
        answers[0]["figures"] = [{"img_id": guide["guide_id"], "caption": "错误分配"}]
        with patch("backend.core.guide_planner.request_json_completion", return_value={"planned_sections": answers}):
            rejected = self.client.post("/api/draft/generate", json=generation)
        self.assertEqual(rejected.status_code, 502, rejected.text)
        self.assertEqual(rejected.json()["detail"]["reason"], "non_result_image_or_locked_assignment_changed")

    def test_manual_confirmed_outline_and_legacy_draft_defaults(self):
        self.assertEqual(LabReportDraft(draft_id="old", title="旧草稿").mode, "standard")
        req = {"title": "手动添加", "mode": "guide_planned", "outline": [{"section_id": "s1", "title": "测量"}]}
        reply = {"planned_sections": [{"section_id": "s1", "content": "只写一句。"}]}
        with patch("backend.core.guide_planner.request_json_completion", return_value=reply):
            response = self.client.post("/api/draft/generate", json=req)
        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(response.json()["detail"]["reason"], "concise_requires_two_to_four_sentences")
        with patch("backend.core.guide_planner.request_json_completion", return_value=reply):
            detailed = self.client.post("/api/draft/generate", json={**req, "verbosity": "detailed"})
        self.assertEqual(detailed.status_code, 200, detailed.text)
        self.assertEqual(detailed.json()["draft"]["verbosity"], "detailed")
