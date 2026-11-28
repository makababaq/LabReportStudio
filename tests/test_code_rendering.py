import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from docx.enum.table import WD_ROW_HEIGHT_RULE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm

from backend.core.doc_converter import _registered_com_engines, convert_to_legacy_doc
from backend.core.docx_renderer import render_docx
from backend.core.docx_slots import detect_docx_blank_slots
from backend.core.errors import ApiError
from backend.core.initialization import BUILTIN_SOURCE
from backend.core.latex_renderer import compile_latex, latex_to_docx, render_latex
from backend.core.latex_template import detect_latex_blank_slots, validate_latex_source
from backend.core.schemas import LabReportDraft
from backend.core.system_tools import find_pandoc, find_xelatex


CODE = "\r\n".join(f"\tset_pin({i});  // 中文注释 L{i:02d}" for i in range(1, 81))


def _block(code=CODE, *, numbers=True):
    return {"code_id": "code_fixture", "title": "控制引脚", "filename": "main.c", "language": "c", "code": code,
            "show_line_numbers": numbers}


def _draft(**blocks):
    return LabReportDraft(draft_id="code_fixture", title="代码报告", **blocks)


def _table_template(path):
    document = Document()
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "源码"
    table.cell(0, 1).width = Mm(124)
    table.rows[0].height = Mm(15)
    table.rows[0].height_rule = WD_ROW_HEIGHT_RULE.EXACTLY
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    document.save(path)


class CodeRenderingTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def _slot_draft(self, slot, code=CODE):
        return _draft(mode="template_slots", slots=[{
            "slot_id": slot.slot_id, "label": slot.label, "slot_type": slot.slot_type, "locator": slot.locator,
            "accepts_images": slot.accepts_images, "code_blocks": [_block(code)],
        }])

    def test_docx_code_is_a_splittable_plain_paragraph_series(self):
        template = self.directory / "template.docx"
        destination = self.directory / "report.docx"
        _table_template(template)
        slot = next(item for item in detect_docx_blank_slots(template) if item.slot_type == "table_cell")
        render_docx(self._slot_draft(slot), template, destination, {}, slots_schema=[slot])
        rendered = Document(destination).tables[0]
        row = rendered.rows[0]
        cell = row.cells[1]
        self.assertFalse(cell.tables)
        self.assertEqual(row.height_rule, WD_ROW_HEIGHT_RULE.AT_LEAST)
        self.assertNotIn("w:cantSplit", row._tr.trPr.xml)
        self.assertIn("控制引脚 (main.c)", cell.text)
        self.assertNotIn("代码：", cell.text)
        code_lines = [paragraph for paragraph in cell.paragraphs if "set_pin(" in paragraph.text]
        self.assertEqual(len(code_lines), 80)
        first = code_lines[0]
        self.assertEqual(first.text, " 1 |     set_pin(1);  // 中文注释 L01")
        self.assertNotIn("w:shd", first._p.xml)
        self.assertNotIn("w:pBdr", first._p.xml)
        self.assertIn("w:noProof", first._p.xml)
        self.assertIn('xml:space="preserve"', first._p.xml)
        self.assertEqual(first.runs[0].font.size.pt, 9)
        self.assertEqual(first.runs[0].font.name, "Consolas")
        self.assertEqual(first.runs[0]._r.rPr.rFonts.get(qn("w:eastAsia")), "宋体")
        self.assertAlmostEqual(first.paragraph_format.left_indent.mm, 5, places=1)
        self.assertEqual(first.paragraph_format.space_before.pt, 0)
        self.assertEqual(first.paragraph_format.space_after.pt, 0)
        self.assertEqual(first.paragraph_format.line_spacing, 1.0)

    def test_builtin_word_uses_code_in_each_prose_block_and_step(self):
        code = _block("if (x < 8 && y > 3) { return 0; }", numbers=False)
        draft = _draft(objective={"code_blocks": [code]}, principle={"code_blocks": [code]},
                       data_analysis={"code_blocks": [code]}, conclusion_and_error={"code_blocks": [code]},
                       steps=[{"step_id": "part", "step_title": "步骤", "description": "", "code_blocks": [code]}])
        destination = self.directory / "report.docx"
        render_docx(draft, BUILTIN_SOURCE / "templates" / "builtin_docx_table.docx", destination, {})
        document = Document(destination)
        paragraphs = [paragraph for table in document.tables for row in table.rows for cell in row.cells for paragraph in cell.paragraphs]
        found = {paragraph._p for paragraph in paragraphs if paragraph.text == code["code"]}
        self.assertEqual(len(found), 5)

    def test_latex_slot_code_requires_only_safe_fvextra_and_preserves_symbols(self):
        template = self.directory / "template.tex"
        destination = self.directory / "report.tex"
        template.write_text("\\documentclass{ctexart}\n\\begin{document}\n\\section{源码}\n{{ objective }}\n\\end{document}\n", encoding="utf-8")
        spec = next(item for item in detect_latex_blank_slots(template) if not item.sample_style.get("inline"))
        code = "int a = 3 % 2;\r\n\t// 中文注释 & # { _ } $\r\n"
        render_latex(self._slot_draft(spec, code), template, destination, {}, slots_schema=[spec])
        output = destination.read_bytes().decode("utf-8")
        self.assertIn("\\usepackage{fvextra}\n\\begin{document}", output)
        self.assertIn(r"\begin{Verbatim}[breaklines=true, breakanywhere=true, fontsize=\small, numbers=left]", output)
        self.assertNotIn("frame=", output)
        self.assertIn(code, output)
        validate_latex_source(output)
        with self.assertRaises(ApiError):
            validate_latex_source(output.replace("\\end{Verbatim}", "\\end{Verbatim}\n\\input{secret.txt}"))

    @unittest.skipUnless(find_pandoc(), "requires Pandoc for the LaTeX to Word export")
    def test_latex_to_docx_preserves_code_layout_and_exact_text(self):
        code = "  int a = 3; // 中文注释\n" + r'  const char *term = "\\end{Verbatim}";' + "\n\treturn a;"
        draft = _draft(objective={"code_blocks": [_block(code)]})
        source, destination = self.directory / "report.tex", self.directory / "report.docx"
        render_latex(draft, BUILTIN_SOURCE / "templates" / "builtin_latex_paper.tex.j2", source, {})
        latex_to_docx(source, destination)
        paragraphs = {paragraph.text: paragraph for paragraph in Document(destination).paragraphs}
        self.assertEqual(paragraphs["控制引脚 (main.c)"].runs[0].font.size.pt, 9)
        for line in ["1 |   int a = 3; // 中文注释", r'2 |   const char *term = "\\end{Verbatim}";', "3 |     return a;"]:
            self.assertIn(line, paragraphs)
            self.assertNotIn("w:shd", paragraphs[line]._p.xml)
            self.assertNotIn("w:pBdr", paragraphs[line]._p.xml)
            self.assertIn("w:noProof", paragraphs[line]._p.xml)

    @unittest.skipUnless(find_xelatex(), "requires XeLaTeX with fvextra")
    def test_builtin_tex_compiles_cjk_and_literal_verbatim_terminators(self):
        unsafe = ('int a = 3 % 2; // 中文注释\n' + r'const char *literal = "\\end{Verbatim}";' + '\n'
                  + r'\end{Verbatim}' + '\n' + r'\input{not-a-file.txt}' + '\n')
        draft = _draft(objective={"code_blocks": [_block(unsafe, numbers=False)]})
        source, destination = self.directory / "report.tex", self.directory / "report.pdf"
        render_latex(draft, BUILTIN_SOURCE / "templates" / "builtin_latex_paper.tex.j2", source, {})
        validate_latex_source(source.read_text(encoding="utf-8"))
        self.assertIsNone(compile_latex(source, destination))
        import pymupdf

        with pymupdf.open(destination) as document:
            text = " ".join(page.get_text() for page in document)
            self.assertIn("中文注释", text)
            self.assertIn(r"\end{Verbatim}", text)
            self.assertIn("not-a-file.txt", text)

    @unittest.skipUnless(_registered_com_engines(), "requires Windows Word or WPS COM")
    def test_native_code_crosses_pages_without_nested_table(self):
        from backend.core.doc_com_engine import open_native_doc, scan_doc_slots
        from backend.core.doc_com_render import render_doc_native
        import pymupdf

        source, template = self.directory / "template.docx", self.directory / "template.doc"
        _table_template(source)
        convert_to_legacy_doc(source, template)
        spec = next(item for item in scan_doc_slots(template) if item.slot_type == "table_cell")
        output = self.directory / "result"
        render_doc_native(self._slot_draft(spec), template, output, {}, ["doc", "pdf"], slots_schema=[spec])
        with open_native_doc(output / "report.doc", read_only=True) as session:
            document = session[1]
            cell = document.Tables.Item(1).Cell(1, 2)
            paragraph = next(item for item in cell.Range.Paragraphs if "set_pin(1)" in item.Range.Text)
            self.assertTrue(cell.Row.AllowBreakAcrossPages)
            self.assertEqual(cell.Row.HeightRule, 1)
            self.assertEqual(document.Tables.Count, 1)
            self.assertTrue(paragraph.Range.NoProofing)
            self.assertEqual(paragraph.Range.Font.Size, 9)
            layout = paragraph.Range.ParagraphFormat
            self.assertAlmostEqual(layout.LeftIndent, Mm(5).pt, places=1)
            self.assertEqual(layout.SpaceBefore, 0)
            self.assertEqual(layout.SpaceAfter, 0)
            self.assertEqual(layout.LineSpacingRule, 0)
            self.assertEqual(layout.Borders.Enable, 0)
            self.assertEqual(paragraph.Range.Shading.Texture, 0)
            del layout
            del paragraph, cell, document, session
        with pymupdf.open(output / "report.pdf") as document:
            self.assertGreater(len(document), 1)
            self.assertIn("L01", document[0].get_text())
            self.assertIn("L80", document[-1].get_text())
