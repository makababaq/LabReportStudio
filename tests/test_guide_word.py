from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from docx import Document
from docx.enum.table import WD_ROW_HEIGHT_RULE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from PIL import Image

from backend.core.doc_converter import _registered_com_engines, convert_to_legacy_doc
from backend.core.schemas import LabReportDraft


def _wide_template(source: Path) -> None:
    document = Document()
    document.sections[0].header.paragraphs[0].add_run("Preserved template header")
    document.add_paragraph("Preserved cover")
    table = document.add_table(rows=2, cols=2)
    table.style = "Table Grid"
    table.autofit = False
    table.columns[0].width = Mm(20)
    table.columns[1].width = Mm(135)
    table.cell(0, 0).width = Mm(20)
    table.cell(0, 1).width = Mm(135)
    table.cell(1, 0).width = Mm(20)
    table.cell(1, 1).width = Mm(135)
    table.cell(0, 0).text = "Cover"
    table.cell(0, 1).text = "Keep this table line"
    table.cell(1, 0).text = "实验内容"
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    table.rows[1]._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    table.rows[1].height = Mm(28)
    table.rows[1].height_rule = WD_ROW_HEIGHT_RULE.EXACTLY
    document.add_paragraph("Preserved closing note")
    document.save(source)


def _draft(section_count: int) -> LabReportDraft:
    planned = []
    for index in range(section_count):
        planned.append({
            "section_id": f"section_{index}", "title": f"Run marker {index:02d}", "level": 1 + index % 2,
            "content": ("Measured signal remained stable throughout the stage. The input reading agreed with the repeated observation. "
                        "Voltage and current increased together within the measured range. The output trace showed no abrupt changes."),
            "figures": [{"img_id": f"trace_{index}", "caption": f"Recorded trace {index:02d}"}] if index < 3 else [],
            "tables": [{"table_id": "readings", "caption": "Readings", "headers": ["Channel", "Voltage"],
                        "rows": [["Input", "2.50 V"]]}] if index == 1 else [],
        })
    return LabReportDraft.model_validate({"draft_id": "draft_word_guide", "title": "Fixture", "mode": "guide_planned", "planned_sections": planned})


class GuideWordTests(unittest.TestCase):
    def test_wide_docx_preserves_unfilled_rows_and_relaxes_target_pagination(self):
        from backend.core.guide_word_layout import detect_word_layout
        from backend.core.guide_word_render import render_planned_docx

        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, output, image = root / "master.docx", root / "out.docx", root / "trace.png"
            _wide_template(source)
            Image.new("RGB", (800, 200), "navy").save(image)
            layout, anchor = detect_word_layout(source, "docx")
            self.assertEqual(layout, "mega_cell")
            render_planned_docx(_draft(1), source, output, {"trace_0": image}, body_anchor=anchor)
            original = Document(source)
            rendered = Document(output)
            self.assertEqual(original.tables[0]._tbl.tblPr.xml, rendered.tables[0]._tbl.tblPr.xml)
            self.assertEqual(original.tables[0].rows[0]._tr.xml, rendered.tables[0].rows[0]._tr.xml)
            self.assertNotIn("w:cantSplit", rendered.tables[0].rows[1]._tr.trPr.xml)
            self.assertEqual(rendered.tables[0].rows[1].height_rule, WD_ROW_HEIGHT_RULE.AT_LEAST)
            target = rendered.tables[0].cell(1, 1)
            self.assertIn("Run marker 00", target.text)
            self.assertTrue(target.paragraphs[0].runs[0].bold)
            self.assertNotEqual(target.paragraphs[0].style.name, "Heading 1")
            self.assertLess(rendered.inline_shapes[0].width.mm, 129)
            self.assertEqual(rendered.sections[0].header.paragraphs[0].text, "Preserved template header")

    def test_open_body_selects_first_blank_and_keeps_heading_levels(self):
        from backend.core.guide_word_layout import detect_word_layout
        from backend.core.guide_word_render import render_planned_docx

        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "master.docx", root / "out.docx"
            document = Document()
            document.add_paragraph("Preserved cover")
            document.add_page_break()
            document.add_paragraph()
            document.add_paragraph()
            document.save(source)
            layout, anchor = detect_word_layout(source, "docx")
            self.assertEqual(layout, "open_body")
            self.assertEqual(anchor["locator"]["para_idx"], 3)
            draft = _draft(2)
            for section in draft.planned_sections:
                section.figures.clear()
            render_planned_docx(draft, source, output, {}, body_anchor=anchor)
            rendered = Document(output)
            self.assertEqual(rendered.paragraphs[0].text, "Preserved cover")
            self.assertIn(qn("w:br"), [node.tag for node in rendered.paragraphs[1]._p.iterdescendants()])
            headings = {paragraph.text: paragraph.style.name for paragraph in rendered.paragraphs if paragraph.text.startswith("Run marker")}
            self.assertEqual(headings, {"Run marker 00": "Heading 1", "Run marker 01": "Heading 2"})

    def test_open_body_samples_manual_heading_when_built_in_styles_are_missing(self):
        from backend.core.guide_word_layout import detect_word_layout
        from backend.core.guide_word_render import render_planned_docx

        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "master.docx", root / "out.docx"
            document = Document()
            document.styles["Heading 1"].delete()
            document.styles["Heading 2"].delete()
            heading = document.add_paragraph().add_run("Manual report heading")
            heading.bold = True
            heading.font.name = "Georgia"
            heading.font.size = Pt(18)
            heading._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "SimHei")
            document.add_page_break()
            document.add_paragraph()
            document.save(source)
            _, anchor = detect_word_layout(source, "docx", requested="open_body")
            draft = _draft(1)
            draft.planned_sections[0].figures.clear()
            render_planned_docx(draft, source, output, {}, body_anchor=anchor)
            written = next(p for p in Document(output).paragraphs if p.text == "Run marker 00").runs[0]
            self.assertEqual(written.font.name, "Georgia")
            self.assertEqual(written.font.size.pt, 18)
            self.assertTrue(written.bold)
            self.assertEqual(written._r.rPr.rFonts.get(qn("w:eastAsia")), "SimHei")

    @unittest.skipUnless(_registered_com_engines(), "requires Windows Word or WPS COM")
    def test_native_wide_cell_splits_across_pages_and_stays_inside_border(self):
        import pymupdf

        from backend.core.doc_com_engine import open_native_doc
        from backend.core.guide_word_layout import detect_word_layout
        from backend.core.guide_word_render import render_planned_doc_native

        with TemporaryDirectory() as directory:
            root = Path(directory)
            docx, source, image, staging = root / "fixture.docx", root / "master.doc", root / "trace.png", root / "out"
            _wide_template(docx)
            convert_to_legacy_doc(docx, source)
            before = source.read_bytes()
            Image.new("RGB", (1400, 520), "navy").save(image)
            layout, anchor = detect_word_layout(source, "doc_native")
            self.assertEqual(layout, "mega_cell")
            render_planned_doc_native(_draft(25), source, staging, {f"trace_{index}": image for index in range(3)},
                                      ["doc", "pdf"], body_anchor=anchor)
            self.assertEqual(before, source.read_bytes())
            with open_native_doc(staging / "report.doc", read_only=True) as session:
                document = session[1]
                target = document.Tables.Item(1).Cell(2, 2)
                self.assertEqual(target.Row.HeightRule, 1)
                self.assertTrue(target.Row.AllowBreakAcrossPages)
                self.assertEqual(target.Range.InlineShapes.Count, 3)
                self.assertIn("2.50 V", target.Range.Text)
                limit = target.Width - target.LeftPadding - target.RightPadding - 6 * 72 / 25.4
                self.assertTrue(all(shape.Width <= limit + 1 for shape in target.Range.InlineShapes))
                del target, document, session
            with pymupdf.open(staging / "report.pdf") as pdf:
                pages = [page.get_text() for page in pdf]
                self.assertGreater(len(pages), 1)
                self.assertIn("Run marker 00", pages[0])
                self.assertIn("Run marker 24", "\n".join(pages[1:]))
                for index in range(25):
                    self.assertIn(f"Run marker {index:02d}", "\n".join(pages))
