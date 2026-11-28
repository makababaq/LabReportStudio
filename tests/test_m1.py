import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from fastapi.testclient import TestClient
from PIL import Image


class MilestoneOneTest(unittest.TestCase):
    def setUp(self):
        from backend.main import create_app

        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.data = Path(workspace) / "data"
        config = Path(workspace) / "config.json"
        self.client = self.enterContext(TestClient(create_app(self.data, config)))

    def upload(self):
        photo = io.BytesIO()
        Image.new("RGB", (28, 16), "blue").save(photo, format="PNG")
        response = self.client.post(
            "/api/upload/image",
            files=[("files", ("实测.png", photo.getvalue(), "image/png"))],
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()[0]

    def test_catalogs_use_contract_fields_and_cors(self):
        response = self.client.get("/api/templates", headers={"Origin": "http://localhost:5173"})
        self.assertEqual(response.headers.get("access-control-allow-origin"), "http://localhost:5173")
        self.assertEqual(
            {t["id"]: (t["engine"], t["layout_type"], t["readonly"]) for t in response.json()},
            {"builtin_docx_table": ("docx", "table", True), "builtin_latex_paper": ("latex", "paper", True)},
        )
        for template in response.json():
            preview = self.client.get(template["preview_url"])
            self.assertEqual((preview.status_code, preview.headers["content-type"]), (200, "application/pdf"))
            self.assertIn("preview.pdf?v=", template["preview_url"])
        skills = self.client.get("/api/skills").json()
        self.assertEqual([skill["priority"] for skill in skills], [10, 20, 30, 40, 50])
        self.assertTrue(all(skill["readonly"] and skill["raw_markdown"] for skill in skills))

    def test_image_preview_and_zero_cost_prompt(self):
        image = self.upload()
        self.assertEqual(set(image), {"img_id", "filename", "file_path", "preview_url", "width", "height", "note"})
        self.assertEqual((image["width"], image["height"]), (28, 16))
        preview = self.client.get(image["preview_url"])
        self.assertEqual((preview.status_code, preview.headers["content-type"]), (200, "image/png"))
        with patch("backend.api.m1.generate_draft", side_effect=AssertionError("dry run called VLM")):
            response = self.client.post(
                "/api/draft/generate",
                json={
                    "title": "RC 实验",
                    "images": [{"img_id": image["img_id"], "file_path": image["file_path"], "note": "实测波形"}],
                    "generation_options": {"include_formulas": False},
                    "skill_ids": ["stem-symbol-unit"],
                    "dry_run": True,
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(set(result), {"dry_run", "estimated_tokens", "assembled_prompt_layers", "draft"})
        self.assertIsNone(result["draft"])
        self.assertTrue(result["dry_run"])
        self.assertGreater(result["estimated_tokens"], 0)
        layers = result["assembled_prompt_layers"]
        self.assertEqual([layer["title"].split()[1] for layer in layers], list("12345"))
        self.assertIn("实测波形", layers[-1]["content"])
        self.assertIn(image["img_id"], layers[-1]["content"])

    def test_generate_then_export_word_and_latex_source(self):
        from backend.core.schemas import LabReportDraft

        image = self.upload()
        draft = LabReportDraft.model_validate({
            "draft_id": "draft_test",
            "title": "RC 与 50% & 验收",
            "principle": {"content": r"理论值为 $f_c = \frac{1}{2\pi RC}$。"},
            "steps": [{
                "step_id": "step_1", "step_title": "测量", "description": "如图 1 所示。",
                "figures": [{"img_id": image["img_id"], "caption": "图 1 测量过程与仪器"}],
            }],
            "data_analysis": {"tables": [{
                "table_id": "tbl_1", "caption": "表 1 读数", "source": "image_extracted",
                "headers": ["频率", "幅度"], "rows": [["10 kHz", "0.78 V"]],
            }]},
        })
        with patch("backend.api.m1.generate_draft", return_value=draft):
            response = self.client.post("/api/draft/generate", json={
                "title": draft.title, "images": [image], "dry_run": False,
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["draft"], draft.model_dump())
        self.assertEqual(json.loads((self.data / "drafts" / "draft_test.json").read_text(encoding="utf-8")), draft.model_dump())

        for template, extension in (("builtin_docx_table", "docx"), ("builtin_latex_paper", "tex")):
            with self.subTest(extension=extension):
                export = self.client.post("/api/export", json={
                    "draft_id": draft.draft_id, "draft": draft.model_dump(), "template_id": template, "formats": [extension],
                })
                self.assertEqual(export.status_code, 200, export.text)
                self.assertEqual(export.json()["status"], "success")
                item = export.json()["files"][0]
                self.assertEqual(set(item), {"format", "filename", "path", "size_bytes", "download_url"})
                download = self.client.get(item["download_url"])
                self.assertEqual(download.status_code, 200)
                self.assertEqual(len(download.content), item["size_bytes"])
                if extension == "docx":
                    with ZipFile(io.BytesIO(download.content)) as docx:
                        document = docx.read("word/document.xml").decode()
                        self.assertIn("0.78 V", document)
                        self.assertIn("m:oMath", document)
                        self.assertTrue(any(name.startswith("word/media/") for name in docx.namelist()))
                else:
                    source = download.content.decode()
                    self.assertIn(r"$f_c = \frac{1}{2\pi RC}$", source)
                    self.assertIn(r"50\% \&", source)
                    self.assertIn(r"\toprule", source)
                    figure = self.client.get(item["download_url"].rsplit("/", 1)[0] + "/figures/img_1.jpg")
                    self.assertEqual(figure.status_code, 200)

    def test_validation_errors_and_invalid_assets_use_the_same_envelope(self):
        validation = self.client.post("/api/draft/generate", json={"title": ""})
        upload = self.client.post("/api/upload/image", files={"files": ("fake.png", b"text", "image/png")})
        bad_path = self.client.post("/api/draft/generate", json={
            "title": "RC", "dry_run": True,
            "images": [{"img_id": "img_1", "file_path": "../../backend/config.json"}],
        })
        for response, status in ((validation, 422), (upload, 400), (bad_path, 400)):
            with self.subTest(response=response.text):
                self.assertEqual(response.status_code, status)
                self.assertEqual(set(response.json()), {"code", "message", "detail"})
        self.assertEqual(list((self.data / "drafts" / "uploads").iterdir()), [])

    def test_latex_compile_failure_uses_export_contract_and_leaves_no_partial_output(self):
        from backend.core.schemas import LatexErrorDetail

        error = LatexErrorDetail(
            error_line=12,
            error_summary="Missing $ inserted",
            code_snippet=[{"line": 12, "text": "f_c", "highlight": True}],
            log_tail="! Missing $ inserted.",
            broken_tex="f_c",
        )
        with patch("backend.api.m1.compile_latex", return_value=error):
            response = self.client.post("/api/export", json={
                "draft_id": "draft_test",
                "draft": {"draft_id": "draft_test", "title": "RC"},
                "template_id": "builtin_latex_paper",
                "formats": ["tex", "pdf"],
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"status": "error", "files": [], "latex_error": error.model_dump()})
        self.assertEqual(list((self.data / "outputs").iterdir()), [])
