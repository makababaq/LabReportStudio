import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.core.schemas import LatexErrorDetail, TemplateSlotSpec
from backend.main import create_app


class TemplateManagementTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = root / "data"
        self.enterContext(patch("backend.core.guide_word_layout.detect_word_layout", return_value=("fine_slots", None)))
        with patch("backend.core.initialization._initialize_template_previews"):
            self.api = self.enterContext(TestClient(create_app(self.data, root / "config.json")))

    def _add_word(self, slots):
        self.name = "custom_" + "1" * 32
        self.folder = self.data / "templates" / "custom" / self.name
        self.folder.mkdir()
        self.source = self.folder / "source.doc"
        self.source.write_bytes(bytes.fromhex("d0cf11e0a1b11ae1") + b"test fixture")
        (self.folder / "template.json").write_text(json.dumps({
            "id": self.name, "engine": "doc_native", "mode": "template_slots", "readonly": False,
            "name": "临时模版", "original_ext": "doc", "layout_type": "table",
        }, ensure_ascii=False), encoding="utf-8")
        (self.folder / "slots_schema.json").write_text(json.dumps(slots, ensure_ascii=False), encoding="utf-8")
        return f"/api/templates/{self.name}"

    def test_status_exposes_real_source_timestamp(self):
        address = self._add_word([_slot("native_1", "结果", 1)])
        result = self.api.get(address + "/status")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["disk_mtime"], self.source.stat().st_mtime)
        self.assertEqual(set(result.json()), {"disk_mtime", "synced_mtime", "has_external_changes", "preview_url"})

    def test_external_save_updates_pdf_and_preserves_ignored_and_renamed_slots(self):
        address = self._add_word([
            _slot("native_1", "保留已有命名", 1, enabled=False, detected_label="结果", slot_hint="仅抄录实测", max_image_width_mm=35),
            _slot("native_2", "数据", 2, accepts_images=False),
            _slot("native_3", "将删除", 3),
        ])
        with patch("backend.core.template_management.launch_output") as launch:
            opened = self.api.post(address + "/open-external")
        self.assertEqual(opened.status_code, 200, opened.text)
        launch.assert_called_once_with(self.source, "open_file")
        self.assertEqual(opened.json()["synced_mtime"], self.source.stat().st_mtime)
        timestamp = self.source.stat().st_mtime_ns + 2_000_000_000
        self.source.write_bytes(self.source.read_bytes() + b" external change")
        os.utime(self.source, ns=(timestamp, timestamp))
        self.assertTrue(self.api.get(address + "/status").json()["has_external_changes"])
        scanned = [TemplateSlotSpec.model_validate(slot) for slot in [
            _slot("native_1", "结果", 1), _slot("native_2", "新项目", 5), _slot("native_3", "数据", 4),
        ]]
        with patch("backend.core.template_management.scan_doc_slots", return_value=scanned) as scan, \
             patch("backend.core.template_management.generate_template_preview", side_effect=_pdf):
            result = self.api.post(address + "/reload")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertNotEqual(scan.call_args.args[0], self.source)
        self.assertEqual(result.json()["diff_summary"], {"added": 1, "kept": 2, "removed": 1})
        item = result.json()["template"]
        first, added, moved = item["slots_schema"]
        self.assertEqual((first["label"], first["enabled"], first["slot_hint"], first["max_image_width_mm"]),
                         ("保留已有命名", False, "仅抄录实测", 35))
        self.assertEqual((moved["slot_id"], moved["locator"]["row"], moved["accepts_images"]), ("native_2", 4, False))
        self.assertNotIn(added["slot_id"], {"native_1", "native_2", "native_3"})
        self.assertIn("preview.pdf?v=", item["preview_url"])
        self.assertEqual(self.api.get(item["preview_url"]).content, b"%PDF-1.4 fixture")
        self.assertFalse(self.api.get(address + "/status").json()["has_external_changes"])

    def test_slot_save_persists_rules_without_allowing_client_locator_changes(self):
        address = self._add_word([_slot("native_1", "结果", 1)])
        response = self.api.put(address + "/slots", json={"slots_schema": [{
            "slot_id": "native_1", "label": "实测波形", "enabled": False, "accepts_images": False,
            "slot_hint": "优先显示单位", "max_image_width_mm": 72.5,
            "locator": {"table_idx": 8, "row": 99, "col": 2},
        }]})
        self.assertEqual(response.status_code, 200, response.text)
        slot = json.loads((self.folder / "slots_schema.json").read_bytes())[0]
        self.assertEqual((slot["label"], slot["detected_label"], slot["enabled"], slot["max_image_width_mm"], slot["slot_hint"]),
                         ("实测波形", "结果", False, 72.5, "优先显示单位"))
        self.assertEqual(slot["locator"], {"table_idx": 1, "row": 1, "col": 2})

    def test_latex_clone_and_failed_edit_keep_last_good_preview(self):
        builtin = "/api/templates/builtin_latex_paper"
        original = self.api.get(builtin + "/source").json()
        self.assertTrue(original["readonly"] and original["placeholders"])
        self.assertEqual(self.api.put(builtin + "/source", json={"source": "modified"}).status_code, 403)
        with patch("backend.core.template_management.generate_template_preview", side_effect=_pdf):
            cloned = self.api.post(builtin + "/duplicate", json={"name": "分屏编辑"})
        self.assertEqual(cloned.status_code, 200, cloned.text)
        template = cloned.json()
        address = "/api/templates/" + template["id"]
        self.assertFalse(template["readonly"])
        folder = self.data / "templates" / "custom" / template["id"]
        last_good = (folder / "template.tex.j2").read_bytes()
        problem = LatexErrorDetail(error_line=2, error_summary="Missing brace", log_tail="sample error", broken_tex="invalid")
        with patch("backend.core.template_management.generate_template_preview", return_value=problem):
            failed = self.api.put(address + "/source", json={"source": "invalid source"})
        self.assertEqual(failed.json()["status"], "error")
        self.assertEqual(failed.json()["latex_error"]["error_line"], 2)
        self.assertEqual(failed.json()["preview_url"], template["preview_url"])
        self.assertEqual(self.api.get(address + "/source").json()["source"], "invalid source")
        self.assertEqual((folder / "template.tex.j2").read_bytes(), last_good)
        with patch("backend.core.template_management.generate_template_preview", side_effect=_pdf):
            success = self.api.put(address + "/source", json={"source": "corrected source"})
        self.assertEqual(success.json()["status"], "success")
        self.assertNotEqual(success.json()["preview_url"], template["preview_url"])
        self.assertEqual(self.api.get(address + "/source").json()["source"], "corrected source")
        self.assertFalse(self.api.get(address + "/status").json()["has_external_changes"])
        self.assertEqual(self.api.get(builtin + "/source").json()["source"], original["source"])

    def test_delete_rejects_referenced_template_and_removes_unused_from_catalog(self):
        address = self._add_word([_slot("native_1", "结果", 1)])
        draft = self.data / "drafts" / "draft_123.json"
        draft.write_text(json.dumps({"template_id": self.name}), encoding="utf-8")
        blocked = self.api.delete(address)
        self.assertEqual(blocked.status_code, 409, blocked.text)
        draft.unlink()
        deleted = self.api.delete(address)
        self.assertEqual(deleted.json(), {"deleted": True})
        self.assertEqual(self.api.get(address + "/status").status_code, 404)

    def test_clone_keeps_native_and_calibrated_word_sources_separate(self):
        address = self._add_word([_slot("native_1", "结果", 1, enabled=False, max_image_width_mm=25)])
        with patch("backend.core.template_management.generate_template_preview", side_effect=_pdf):
            native = self.api.post(address + "/duplicate", json={"name": "DOC 副本"})
            self.assertEqual(native.status_code, 200, native.text)
            clone_folder = self.folder.parent / native.json()["id"]
            self.assertEqual((clone_folder / "source.doc").read_bytes(), self.source.read_bytes())
            self.assertFalse(native.json()["slots_schema"][0]["enabled"])

            metadata_path = self.folder / "template.json"
            metadata = json.loads(metadata_path.read_bytes())
            metadata.update(engine="docx", original_ext="docx")
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            (self.folder / "source.docx").write_bytes(b"verified original")
            (self.folder / "template.docx").write_bytes(b"previously calibrated")
            docx = self.api.post(address + "/duplicate", json={"name": "DOCX 副本"})
            self.assertEqual(docx.status_code, 200, docx.text)
            clone_folder = self.folder.parent / docx.json()["id"]
            self.assertEqual((clone_folder / "source.docx").read_bytes(), b"verified original")
            self.assertEqual((clone_folder / "template.docx").read_bytes(), b"previously calibrated")
            self.assertEqual(docx.json()["slots_schema"][0]["max_image_width_mm"], 25)

    def test_reload_does_not_publish_if_word_saves_again_mid_render(self):
        slot = _slot("native_1", "结果", 1)
        address = self._add_word([slot])
        original_schema = (self.folder / "slots_schema.json").read_bytes()

        def update_during_render(data, template, destination, *, source):
            _pdf(data, template, destination, source=source)
            self.source.write_bytes(self.source.read_bytes() + b" another modification")

        with patch("backend.core.template_management.scan_doc_slots", return_value=[TemplateSlotSpec.model_validate(slot)]), \
             patch("backend.core.template_management.generate_template_preview", side_effect=update_during_render):
            rejected = self.api.post(address + "/reload")
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual(rejected.json()["code"], "TEMPLATE_CHANGED_DURING_RELOAD")
        self.assertEqual((self.folder / "slots_schema.json").read_bytes(), original_schema)
        self.assertFalse((self.folder / "preview.pdf").exists())

    def test_removed_legacy_ignored_slot_migrates_only_once(self):
        present = _slot("native_1", "结果", 1)
        removed = _slot("native_2", "之前忽略", 2)
        address = self._add_word([present])
        temp_id = "tmp_" + "2" * 32
        import_folder = self.data / "templates" / "imports" / temp_id
        import_folder.mkdir()
        (import_folder / "import.json").write_text(json.dumps({
            "temp_id": temp_id, "filename": "sample.doc", "engine": "doc_native", "layout_type": "table",
            "parse_strategy": "doc_native_scan", "mode": "template_slots", "slots_schema": [present, removed],
        }), encoding="utf-8")
        (self.folder / "calibration.json").write_text(json.dumps({"temp_id": temp_id, "slot_ids": ["native_1"]}), encoding="utf-8")
        with patch("backend.core.template_management.scan_doc_slots", return_value=[TemplateSlotSpec.model_validate(present)]), \
             patch("backend.core.template_management.generate_template_preview", side_effect=_pdf):
            first = self.api.post(address + "/reload")
            second = self.api.post(address + "/reload")
        self.assertEqual(first.json()["diff_summary"], {"added": 0, "kept": 1, "removed": 1})
        self.assertEqual(second.json()["diff_summary"], {"added": 0, "kept": 1, "removed": 0})


def _slot(slot_id, label, row, **rules):
    return {"slot_id": slot_id, "label": label, "slot_type": "table_cell", "accepts_images": True,
            "locator": {"table_idx": 1, "row": row, "col": 2}, **rules}


def _pdf(_data, _template, destination, *, source):
    if not source.is_file():
        raise AssertionError("Preview must use a staged copy of the source")
    destination.write_bytes(b"%PDF-1.4 fixture")
