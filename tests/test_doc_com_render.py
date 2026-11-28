from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from docx import Document
from docx.enum.table import WD_ROW_HEIGHT_RULE
from docx.shared import Inches, RGBColor
from PIL import Image

from backend.core.doc_converter import convert_to_legacy_doc, _registered_com_engines
from backend.core.schemas import LabReportDraft, TemplateSlotContent


@unittest.skipUnless(_registered_com_engines(), "requires Windows Word or WPS COM")
class NativeDocRenderTests(unittest.TestCase):
    def test_export_edits_copy_and_fits_picture_without_changing_unfilled_row(self):
        from backend.core.doc_com_engine import open_native_doc, scan_doc_slots
        from backend.core.doc_com_render import render_doc_native

        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "master.doc"
            modern = root / "fixture.docx"
            document = Document()
            document.sections[0].header.paragraphs[0].add_run("Original header")
            document.add_paragraph("姓名：________    学号：________")
            document.add_heading("实验结果", level=1)
            document.add_paragraph()
            document.add_paragraph("Keep the next paragraph.")
            host = document.add_table(rows=2, cols=3)
            host.autofit = False
            for row in host.rows:
                row.height = Inches(0.35)
                row.height_rule = WD_ROW_HEIGHT_RULE.EXACTLY
                for cell in row.cells:
                    cell.width = Inches(0.9)
            host.cell(0, 0).paragraphs[0].add_run("波形截图")
            wide_cell = host.cell(0, 1).merge(host.cell(0, 2))
            hint = wide_cell.paragraphs[0].add_run("（此处附截图）")
            hint.italic = True
            hint.font.color.rgb = RGBColor.from_string("FF0000")
            host.cell(1, 0).paragraphs[0].add_run("Fixed row")
            host.cell(1, 1).paragraphs[0].add_run("Keep me")
            host.cell(1, 2).paragraphs[0].add_run("Keep me too")
            document.save(modern)
            convert_to_legacy_doc(modern, source)
            original = source.read_bytes()

            specs = scan_doc_slots(source)
            shot = next(slot for slot in specs if slot.slot_type == "table_cell" and slot.accepts_images)
            image = root / "wave.png"
            Image.new("RGB", (1400, 350), "#fdf9e3").save(image)
            draft_slots = []
            for spec in specs:
                data = {**spec.model_dump(), "content": "实测数据"}
                if spec == shot:
                    data["figures"] = [{"img_id": "wave", "caption": "波形图"}]
                    data["tables"] = [{"table_id": "readings", "caption": "测量值", "headers": ["项目", "数值"], "rows": [["电压", "2.0 V"]]}]
                if spec.slot_type == "inline_blank":
                    data["content"] = "示例学生" if "姓名" in spec.label else "2026"
                draft_slots.append(TemplateSlotContent.model_validate(data))
            draft = LabReportDraft(draft_id="native_fixture", title="实测", mode="template_slots", slots=draft_slots)

            outputs = root / "out"
            render_doc_native(draft, source, outputs, {"wave": image}, ["doc", "pdf", "docx"], slots_schema=specs)
            self.assertEqual(original, source.read_bytes())
            self.assertTrue((outputs / "report.pdf").read_bytes().startswith(b"%PDF"))
            self.assertTrue((outputs / "report.docx").read_bytes().startswith(b"PK"))
            with open_native_doc(outputs / "report.doc", read_only=True) as (_owned, opened):
                self.assertIn("示例学生", opened.Paragraphs.Item(1).Range.Text)
                self.assertIn("2026", opened.Paragraphs.Item(1).Range.Text)
                self.assertIn("Keep the next paragraph.", opened.Content.Text)
                self.assertIn("Original header", opened.Sections.Item(1).Headers.Item(1).Range.Text)
                table = opened.Tables.Item(1)
                self.assertEqual(table.Rows.Item(1).HeightRule, 1)
                self.assertEqual(table.Rows.Item(2).HeightRule, 2)
                result = table.Cell(1, 2)
                self.assertAlmostEqual(result.Width, shot.width_mm * 72 / 25.4, delta=1)
                self.assertTrue(result.Range.Text.startswith("实测数据\r"), repr(result.Range.Text))
                self.assertEqual(result.Range.InlineShapes.Count, 1)
                self.assertLessEqual(result.Range.InlineShapes.Item(1).Width, result.Width - result.LeftPadding - result.RightPadding - 12 + 1)
                self.assertIn("2.0 V", result.Range.Text)
                prefix = opened.Range(result.Range.Start, result.Range.Start + len("实测数据"))
                self.assertEqual(prefix.Font.Color, 0)
                self.assertEqual(prefix.Font.Italic, 0)
