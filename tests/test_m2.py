import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document
from fastapi.testclient import TestClient
from PIL import Image


class MilestoneTwoTest(unittest.TestCase):
    def setUp(self):
        from backend.main import create_app

        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = directory / "data"
        self.config = directory / "config.json"
        self.client = self.enterContext(TestClient(create_app(self.data, self.config)))

    def import_docx(self):
        document = Document()
        document.add_paragraph("某大学实验中心")
        document.add_heading("实验目的", level=1)
        document.add_paragraph("待填写")
        original = io.BytesIO()
        document.save(original)

        def fake_preview(source, preview):
            Image.new("RGB", (64, 80), "white").save(preview)
            return []

        with patch("backend.core.template_parser.preview_docx", side_effect=fake_preview):
            result = self.client.post("/api/templates/import", data={"name": "学院报告"}, files={
                "file": ("学院模版.docx", original.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            })
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_import_confirm_and_export_reuse_custom_word_template(self):
        from backend.main import create_app

        upload = self.import_docx()
        self.assertEqual((upload["filename"], upload["parse_strategy"]), ("学院模版.docx", "docx_skeleton"))
        self.assertEqual(self.client.get(upload["preview_image_url"]).status_code, 200)
        slot = next(item for item in upload["detected_slots"] if item["mapped_field"] == "objective")
        calibration = {
            "temp_id": upload["temp_id"], "name": "校准后的学院报告", "layout_type": "paper",
            "slot_mappings": [{"slot_key": slot["slot_key"], "mapped_field": "data_analysis"}],
        }
        response = self.client.post("/api/templates/confirm", json=calibration)
        self.assertEqual(response.status_code, 200, response.text)
        template = response.json()
        self.assertFalse(template["readonly"])
        self.assertEqual(self.client.post("/api/templates/confirm", json=calibration).json(), template)
        with TestClient(create_app(self.data, self.config)) as restarted:
            self.assertIn(template, restarted.get("/api/templates").json())
        self.assertEqual(self.client.get(template["preview_url"]).status_code, 200)
        draft = {
            "draft_id": "draft_custom", "title": "定制实验报告",
            "objective": {"content": "此段未选入模版"}, "data_analysis": {"content": "测量结果已经核对。"},
        }
        exported = self.client.post("/api/export", json={
            "draft_id": draft["draft_id"], "draft": draft, "template_id": template["id"], "formats": ["docx"],
        })
        self.assertEqual(exported.status_code, 200, exported.text)
        asset = self.client.get(exported.json()["files"][0]["download_url"])
        report = Document(io.BytesIO(asset.content))
        paragraphs = [paragraph.text for paragraph in report.paragraphs]
        self.assertIn("某大学实验中心", paragraphs)
        self.assertIn("测量结果已经核对。", paragraphs)
        self.assertNotIn("此段未选入模版", paragraphs)

    def test_invalid_calibration_does_not_publish_a_template(self):
        upload = self.import_docx()
        response = self.client.post("/api/templates/confirm", json={
            "temp_id": upload["temp_id"], "name": "无效校准",
            "slot_mappings": [{"slot_key": "missing", "mapped_field": "objective"}],
        })
        self.assertEqual(response.status_code, 422)
        self.assertEqual(set(response.json()), {"code", "message", "detail"})
        self.assertTrue(all(item["readonly"] for item in self.client.get("/api/templates").json()))

    def test_libreoffice_fallback_can_be_calibrated_and_exported(self):
        from backend.core.doc_com_engine import DocNativeUnavailable
        from backend.core.system_tools import find_soffice

        soffice = find_soffice()
        if soffice is None:
            self.skipTest("LibreOffice is needed for the actual DOC conversion")
        root = self.data.parent
        modern = root / "fixture.docx"
        document = Document()
        document.add_paragraph("某大学实验中心")
        document.add_heading("实验目的", level=1)
        document.add_paragraph("待填写")
        document.save(modern)
        subprocess.run(
            [soffice, f"-env:UserInstallation={(root / 'profile').as_uri()}", "--headless",
             "--convert-to", "doc:MS Word 97", "--outdir", str(root), str(modern)],
            check=True, capture_output=True, timeout=90,
        )
        with patch("backend.core.template_parser.scan_doc_slots", side_effect=DocNativeUnavailable()):
            response = self.client.post("/api/templates/import", data={"name": "学院报告"}, files={
                "file": ("学院模板.DOC", modern.with_suffix(".doc").read_bytes(), "application/msword"),
            })
        self.assertEqual(response.status_code, 200, response.text)
        imported = response.json()
        self.assertEqual((imported["filename"], imported["engine"], imported["parse_strategy"]),
                         ("学院模板.DOC", "docx", "docx_skeleton"))
        self.assertTrue(any("降级为 LibreOffice" in warning for warning in imported["warnings"]))
        slot = next(item for item in imported["detected_slots"] if item["mapped_field"] == "objective")
        self.assertEqual(self.client.get(imported["preview_image_url"]).status_code, 200)
        confirmed = self.client.post("/api/templates/confirm", json={
            "temp_id": imported["temp_id"], "name": "校准模板", "layout_type": imported["layout_type"],
            "slot_mappings": [{"slot_key": slot["slot_key"], "mapped_field": "objective"}],
        })
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        draft = {"draft_id": "draft_legacy", "title": "试验", "objective": {"content": "测量输出电压。"}}
        exported = self.client.post("/api/export", json={
            "draft_id": draft["draft_id"], "draft": draft, "template_id": confirmed.json()["id"], "formats": ["docx"],
        })
        self.assertEqual(exported.status_code, 200, exported.text)
        asset = self.client.get(exported.json()["files"][0]["download_url"])
        paragraphs = [p.text for p in Document(io.BytesIO(asset.content)).paragraphs]
        self.assertIn("某大学实验中心", paragraphs)
        self.assertIn("测量输出电压。", paragraphs)

    def test_invalid_doc_returns_a_document_error_without_publishing_template(self):
        response = self.client.post("/api/templates/import", data={"name": "损坏模板"}, files={
            "file": ("损坏.doc", b"not a Word document", "application/msword"),
        })
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["code"], "INVALID_DOC")
        self.assertEqual(list((self.data / "templates" / "imports").iterdir()), [])

    def test_repair_state_is_unavailable_via_static_mount(self):
        folder = self.data / "drafts" / ".latex-repair" / "draft_test"
        folder.mkdir(parents=True)
        (folder / "state.json").write_text('{"private": true}', encoding="utf-8")
        response = self.client.get("/static/drafts/.latex-repair/draft_test/state.json")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["code"], "NOT_FOUND")
