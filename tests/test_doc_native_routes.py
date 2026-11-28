import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.core.errors import ApiError
from backend.core.schemas import TemplateSlotSpec
from backend.main import create_app


class NativeDocRouteTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = root / "data"
        self.client = self.enterContext(TestClient(create_app(self.data, root / "config.json")))

    def test_environment_separates_com_and_fallback(self):
        result = self.client.get("/api/env/check").json()
        self.assertIn("doc_converter", result)
        self.assertIn("doc_native_com", result)
        self.assertIn("libreoffice_fallback", result)

    def test_native_import_persists_original_and_export_uses_com_batch(self):
        spec = TemplateSlotSpec(
            slot_id="native_1", label="实测波形", slot_type="table_cell",
            locator={"table_idx": 1, "row": 2, "col": 2}, accepts_images=True, width_mm=42, net_width_mm=42,
        )
        original = bytes.fromhex("d0cf11e0a1b11ae1") + b"native template fixture"
        with patch("backend.core.template_parser.scan_doc_slots", create=True, return_value=[spec]), \
             patch("backend.core.template_parser.convert_legacy_doc", side_effect=AssertionError("native import converted to DOCX")):
            import_response = self.client.post("/api/templates/import", data={"name": "旧版模板"}, files={
                "file": ("source.doc", original, "application/msword"),
            })
        self.assertEqual(import_response.status_code, 200, import_response.text)
        staged = import_response.json()
        self.assertEqual((staged["engine"], staged["parse_strategy"], staged["original_ext"]),
                         ("doc_native", "doc_native_scan", "doc"))
        with patch("backend.core.template_previewer.generate_template_preview", side_effect=ApiError(503, "TEST_NO_OFFICE", "fixture")):
            confirmed = self.client.post("/api/templates/confirm", json={"temp_id": staged["temp_id"], "name": "旧版模板"})
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        metadata = confirmed.json()
        folder = self.data / "templates" / "custom" / metadata["id"]
        self.assertEqual((folder / "source.doc").read_bytes(), original)
        self.assertEqual(list(folder.glob("*.docx")), [])
        self.assertIn(metadata["id"], [entry["id"] for entry in self.client.get("/api/templates").json()])

        def render(draft, source, output, images, formats, *, slots_schema):
            self.assertEqual(source, folder / "source.doc")
            self.assertEqual(slots_schema[0].locator, spec.locator)
            self.assertEqual(formats, ["doc", "pdf"])
            (output / "report.doc").write_bytes(original)
            (output / "report.pdf").write_bytes(b"%PDF-1.4")

        draft = {"draft_id": "draft_native", "title": "验证", "template_id": metadata["id"], "mode": "template_slots",
                 "slots": [{**spec.model_dump(), "content": "实测波形稳定。"}]}
        with patch("backend.api.m1.render_doc_native", create=True, side_effect=render), \
             patch("backend.api.m1.render_docx", side_effect=AssertionError("native render called DOCX engine")):
            for explicit in ({}, {"formats": ["doc", "pdf"]}):
                result = self.client.post("/api/export", json={"draft_id": "draft_native", "draft": draft,
                                          "template_id": metadata["id"], **explicit})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual([item["format"] for item in result.json()["files"]], ["doc", "pdf"])
