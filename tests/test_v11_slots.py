import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document
from docx.enum.table import WD_ROW_HEIGHT_RULE
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from fastapi.testclient import TestClient
from PIL import Image

from backend.core.doc_com_engine import DocNativeUnavailable
from backend.core.doc_converter import convert_to_legacy_doc
from backend.core.system_tools import find_soffice
from backend.main import create_app


class SlotModeApiTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = root / "data"
        self.config = root / "settings.json"
        self.client = self.enterContext(TestClient(create_app(self.data, self.config)))

    def test_builtin_has_standard_mode_and_doc_is_an_export_format(self):
        catalog = self.client.get("/api/templates").json()
        self.assertTrue(all(item.get("mode") == "standard" for item in catalog))
        self.assertIn("doc", self.client.get("/openapi.json").json()["components"]["schemas"]["ExportFileItem"]["properties"]["format"]["enum"])

    def test_latex_slot_preserves_preamble_fixed_body_and_following_page_break(self):
        preamble = "\\documentclass{ctexart}\n\\usepackage{graphicx,fancyhdr}\n\\pagestyle{fancy}\n\\lhead{课程实验}\n"
        source = (preamble + "\\begin{document}\n\\section{固定须知}\n注意测量范围。\n\\section{输出波形}\n\n"
                  "\\clearpage\n\\subsection{备用位置}\n\\VAR{objective.content}\n\\end{document}\n")
        response = self.client.post("/api/templates/import", files={"file": ("guide.tex", source.encode(), "text/plain")}, data={"name": "波形模板"})
        self.assertEqual(response.status_code, 200, response.text)
        imported = response.json()
        self.assertEqual(imported["mode"], "template_slots")
        self.assertEqual(imported["original_ext"], "tex")
        self.assertEqual([slot["label"] for slot in imported["slots_schema"]], ["输出波形", "objective.content"])
        slot, inactive = imported["slots_schema"]
        confirmed = self.client.post("/api/templates/confirm", json={
            "temp_id": imported["temp_id"], "name": "波形模板", "layout_type": "paper",
            "slot_mappings": [{"slot_key": inactive["slot_id"], "mapped_field": "ignore"}],
        })
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        template = confirmed.json()
        self.assertTrue((self.data / "templates" / "custom" / template["id"] / "slots_schema.json").is_file())
        image = io.BytesIO()
        Image.new("RGB", (50, 25), "white").save(image, "PNG")
        photo = self.client.post("/api/upload/image", files={"files": ("waveform.png", image.getvalue(), "image/png")}).json()[0]
        draft = {"draft_id": "draft_slots", "title": "验收", "template_id": template["id"], "mode": "template_slots",
                 "slots": [{**slot, "content": "观测到周期信号。", "figures": [{"img_id": photo["img_id"], "caption": "输出波形"}]}]}
        exported = self.client.post("/api/export", json={"draft_id": draft["draft_id"], "draft": draft, "template_id": template["id"], "formats": ["tex"]})
        self.assertEqual(exported.status_code, 200, exported.text)
        result = self.client.get(exported.json()["files"][0]["download_url"]).content.decode()
        self.assertTrue(result.startswith(preamble))
        self.assertIn("\\section{固定须知}\n注意测量范围。", result)
        self.assertIn("观测到周期信号。", result.split("\\clearpage")[0])
        self.assertIn(r"\includegraphics[width=0.85\linewidth, keepaspectratio]{figures/img_1.jpg}", result)
        self.assertIn(r"\subsection{备用位置}", result)
        self.assertNotIn(r"\VAR{", result)

    def test_pdf_import_uses_word_skeleton_before_local_or_model_fallback(self):
        import pymupdf

        with pymupdf.open() as document:
            document.new_page().insert_text((40, 40), "Original PDF")
            pdf = document.tobytes()

        def converted_by_word(_, skeleton):
            document = Document()
            document.add_heading("原位填写", level=1)
            document.add_paragraph()
            document.save(skeleton)
            return True

        with patch("backend.core.template_parser.try_pdf_to_docx_with_word", side_effect=converted_by_word), \
             patch("backend.core.template_parser.prepare_pdf", side_effect=AssertionError("prioritized Word already converted")):
            imported = self.client.post("/api/templates/import", files={"file": ("source.pdf", pdf, "application/pdf")}, data={"name": "PDF 模版"})
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertEqual(imported.json()["parse_strategy"], "pdf_to_docx")
        self.assertEqual([slot["label"] for slot in imported.json()["slots_schema"]], ["原位填写"])

    def test_converted_doc_roundtrip_keeps_cover_and_table_with_locked_image(self):
        if not find_soffice():
            self.skipTest("LibreOffice is needed to verify the converted-template fallback")
        root = self.data.parent
        modern, legacy = root / "sample.docx", root / "sample.doc"
        source = Document()
        source.sections[0].header.paragraphs[0].add_run("实验教学中心")
        body = source.add_paragraph().add_run("原封面说明保持不变。")
        body.font.size = Pt(12)
        body.font.name = "Times New Roman"
        body._r.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
        source.add_paragraph().add_run("姓名：______ 学号：______")
        table = source.add_table(rows=1, cols=2)
        table.style = "Table Grid"
        table.autofit = False
        table.columns[0].width = table.cell(0, 0).width = Mm(38)
        table.columns[1].width = table.cell(0, 1).width = Mm(84)
        table.cell(0, 0).paragraphs[0].add_run("波形截图")
        hint = table.cell(0, 1).paragraphs[0].add_run("（此处粘贴示波器波形）")
        hint.italic = True
        hint.font.color.rgb = RGBColor.from_string("AA0000")
        table.rows[0].height_rule = WD_ROW_HEIGHT_RULE.EXACTLY
        table.rows[0].height = Mm(20)
        source.save(modern)
        convert_to_legacy_doc(modern, legacy)

        with patch("backend.core.template_parser.scan_doc_slots", side_effect=DocNativeUnavailable()):
            uploaded = self.client.post("/api/templates/import", files={"file": ("学校实验.doc", legacy.read_bytes(), "application/msword")}, data={"name": "学校实验"})
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        report_template = uploaded.json()
        self.assertEqual((report_template["mode"], report_template["original_ext"]), ("template_slots", "doc"))
        expected_slots = {slot["label"]: slot for slot in report_template["slots_schema"]}
        self.assertTrue({"姓名", "学号", "波形截图"} <= expected_slots.keys(), expected_slots)
        image_slot = expected_slots["波形截图"]
        self.assertTrue(image_slot["accepts_images"])
        confirmed = self.client.post("/api/templates/confirm", json={"temp_id": report_template["temp_id"], "name": "学校实验"})
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        item = confirmed.json()
        image = io.BytesIO()
        Image.new("RGB", (1200, 700), "white").save(image, "JPEG")
        photo = self.client.post("/api/upload/image", files={"files": ("波形.jpg", image.getvalue(), "image/jpeg")}).json()[0]
        generation = {"title": "传感器实验", "template_id": item["id"], "cover_meta": {"student_name": "示例学生", "student_id": "20260000"},
                      "images": [{**photo, "assigned_slot_id": image_slot["slot_id"]}], "dry_run": True}
        preview = self.client.post("/api/draft/generate", json=generation)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertIn(image_slot["slot_id"], preview.json()["assembled_prompt_layers"][0]["content"])
        bad = {**generation, "images": [{**photo, "assigned_slot_id": expected_slots["姓名"]["slot_id"]}]}
        self.assertEqual(self.client.post("/api/draft/generate", json=bad).json()["code"], "INVALID_IMAGE_SLOT")

        self.config.write_text('{"api_key":"fixture-test-key"}', encoding="utf-8")
        reply = {"slots": [{"slot_id": image_slot["slot_id"], "content": "波形周期稳定。"}]}
        with patch("backend.core.vlm_client.request_json_completion", return_value=reply):
            generated = self.client.post("/api/draft/generate", json={**generation, "dry_run": False})
        self.assertEqual(generated.status_code, 200, generated.text)
        draft = generated.json()["draft"]
        request = {"draft_id": draft["draft_id"], "draft": draft, "template_id": item["id"], "formats": ["docx", "doc", "pdf"]}
        exported = self.client.post("/api/export", json=request)
        self.assertEqual(exported.status_code, 200, exported.text)
        files = {asset["format"]: self.client.get(asset["download_url"]).content for asset in exported.json()["files"]}
        self.assertTrue(files["doc"].startswith(bytes.fromhex("d0cf11e0a1b11ae1")))
        self.assertTrue(files["pdf"].startswith(b"%PDF"))
        master = Document(self.data / "templates" / "custom" / item["id"] / "source.docx")
        finished = Document(io.BytesIO(files["docx"]))
        self.assertEqual(finished.sections[0].header.paragraphs[0].text, master.sections[0].header.paragraphs[0].text)
        self.assertEqual(finished.paragraphs[0]._p.xml, master.paragraphs[0]._p.xml)
        self.assertIn("示例学生", finished.paragraphs[1].text)
        self.assertIn("20260000", finished.paragraphs[1].text)
        self.assertEqual(finished.tables[0]._tbl.tblGrid.xml, master.tables[0]._tbl.tblGrid.xml)
        self.assertEqual(finished.tables[0].cell(0, 1)._tc.tcPr.xml, master.tables[0].cell(0, 1)._tc.tcPr.xml)
        self.assertEqual(finished.tables[0].rows[0].height_rule, WD_ROW_HEIGHT_RULE.AT_LEAST)
        self.assertIn("波形周期稳定。", finished.tables[0].cell(0, 1).text)
        self.assertNotIn("此处粘贴", finished.tables[0].cell(0, 1).text)
        self.assertEqual(len(finished.inline_shapes), 1)
        self.assertLessEqual(finished.inline_shapes[0].width.mm, image_slot["width_mm"] + 0.05)
        self.assertEqual(self.client.get("/api/drafts").json()[0]["img_count"], 1)
