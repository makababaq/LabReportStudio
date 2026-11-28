import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.enum.table import WD_ROW_HEIGHT_RULE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from lxml import etree
from PIL import Image

from backend.core.errors import ApiError
from backend.core.schemas import LabReportDraft, TemplateSlotContent


def _run_font(run, latin, chinese, points):
    run.font.name = latin
    run.font.size = Pt(points)
    run._r.rPr.rFonts.set(qn("w:eastAsia"), chinese)
    return run


def _xml(element):
    return etree.tostring(element, method="c14n")


class DynamicWordSlotsTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.directory / "模版.docx"
        self.output = self.directory / "成稿.docx"
        self.image = self.directory / "photo.png"
        Image.new("RGB", (1000, 300), (40, 80, 180)).save(self.image)

    def _render(self, slots, by_label):
        from backend.core.docx_slots import render_docx_slots

        draft = LabReportDraft(draft_id="draft_test", title="频率试验", mode="template_slots", slots=[
            TemplateSlotContent(**slot.model_dump(), **by_label.get(slot.label, {})) for slot in slots
        ])
        render_docx_slots(draft, self.source, self.output, {"img_photo": self.image}, slots)
        return Document(self.output)

    def test_cover_fields_preserve_both_labels_and_inline_run_fonts(self):
        from backend.core.docx_slots import detect_docx_blank_slots

        document = Document()
        paragraph = document.add_paragraph()
        paragraph.paragraph_format.left_indent = Mm(3)
        _run_font(paragraph.add_run("姓名：______ 学号：______"), "Arial", "宋体", 11)
        document.add_paragraph("核对左侧设备序号。")
        document.save(self.source)

        slots = detect_docx_blank_slots(self.source)
        self.assertEqual([(slot.label, slot.slot_type, slot.required_fill) for slot in slots], [
            ("姓名", "inline_blank", True), ("学号", "inline_blank", True),
        ])
        result = self._render(slots, {"姓名": {"content": "示例学生"}, "学号": {"content": "20260000"}})
        cover = result.paragraphs[0]
        self.assertEqual(cover.text, "姓名：示例学生 学号：20260000")
        self.assertEqual(cover.paragraph_format.left_indent, Document(self.source).paragraphs[0].paragraph_format.left_indent)
        for value in ("示例学生", "20260000"):
            run = next(run for run in cover.runs if run.text == value)
            self.assertTrue(run.underline)
            self.assertEqual(run.font.name, "Arial")
            self.assertEqual(run._r.rPr.rFonts.get(qn("w:eastAsia")), "宋体")
            self.assertEqual(run.font.size, Pt(11))
        self.assertEqual(result.paragraphs[1].text, "核对左侧设备序号。")

    def test_merged_cell_preserves_properties_and_caps_picture_at_net_width(self):
        from backend.core.docx_slots import detect_docx_blank_slots

        document = Document()
        body = document.add_paragraph()
        _run_font(body.add_run("教研室保留原表。"), "Arial", "宋体", 11)
        document.sections[0].header.paragraphs[0].add_run("物理实验教学中心")
        table = document.add_table(rows=2, cols=3)
        table.style = "Table Grid"
        table.autofit = False
        for column in table.columns:
            column.width = Mm(20)
        table.cell(0, 0).paragraphs[0].add_run("示波器记录")
        target = table.cell(0, 1).merge(table.cell(0, 2))
        target.width = Mm(40)
        shade = OxmlElement("w:shd")
        shade.set(qn("w:fill"), "EBF1F7")
        target._tc.tcPr.append(shade)
        margins = OxmlElement("w:tcMar")
        for name in ("left", "right"):
            margin = OxmlElement("w:" + name)
            margin.set(qn("w:w"), "113")
            margin.set(qn("w:type"), "dxa")
            margins.append(margin)
        target._tc.tcPr.append(margins)
        guide = _run_font(target.paragraphs[0].add_run("（此处粘贴示波器波形）"), "Comic Sans MS", "黑体", 8)
        guide.font.color.rgb = RGBColor.from_string("8B0000")
        guide.italic = True
        table.cell(1, 0).paragraphs[0].add_run("固定题干")
        table.cell(1, 1).paragraphs[0].add_run("参考文字")
        table.cell(1, 2).paragraphs[0].add_run("原样保留")
        for row in table.rows:
            row.height_rule = WD_ROW_HEIGHT_RULE.EXACTLY
            row.height = Mm(9)
        document.save(self.source)
        before_tc_pr = _xml(Document(self.source).tables[0].cell(0, 1)._tc.tcPr)

        slots = detect_docx_blank_slots(self.source)
        self.assertEqual(len(slots), 1)
        self.assertEqual(slots[0].label, "示波器记录")
        self.assertAlmostEqual(slots[0].width_mm, 30, delta=0.08)
        result = self._render(slots, {"示波器记录": {"content": "波形稳定", "figures": [
            {"img_id": "img_photo", "caption": "示波器原始波形"},
        ]}})
        final_table = result.tables[0]
        cell = final_table.cell(0, 1)
        self.assertEqual(_xml(cell._tc.tcPr), before_tc_pr)
        self.assertFalse(final_table.autofit)
        self.assertEqual(final_table.rows[0].height_rule, WD_ROW_HEIGHT_RULE.AT_LEAST)
        self.assertEqual(final_table.rows[1].height_rule, WD_ROW_HEIGHT_RULE.EXACTLY)
        self.assertEqual(result.sections[0].header.paragraphs[0].text, "物理实验教学中心")
        self.assertEqual(final_table.cell(1, 0).text, "固定题干")
        self.assertEqual(cell.paragraphs[0].text, "波形稳定")
        run = cell.paragraphs[0].runs[0]
        self.assertEqual(run.font.name, "Arial")
        self.assertEqual(run._r.rPr.rFonts.get(qn("w:eastAsia")), "宋体")
        self.assertEqual(run.font.size, Pt(11))
        self.assertFalse(run.italic)
        self.assertEqual(cell.paragraphs[-1].text, "示波器原始波形")
        self.assertEqual(cell.paragraphs[-1].alignment, WD_ALIGN_PARAGRAPH.CENTER)
        self.assertAlmostEqual(result.inline_shapes[0].width.mm, 30, delta=0.08)

    def test_heading_blank_is_filled_before_existing_break_and_nonblank_section_is_untouched(self):
        from backend.core.docx_slots import detect_docx_blank_slots

        document = Document()
        document.add_heading("频谱读数", level=1)
        blank = document.add_paragraph()
        blank.paragraph_format.first_line_indent = Mm(8)
        document.add_page_break()
        document.add_heading("实验目的", level=1)
        document.add_paragraph("本题由教师统一说明，无需填写。")
        document.save(self.source)

        slots = detect_docx_blank_slots(self.source)
        self.assertEqual([(slot.label, slot.slot_type) for slot in slots], [("频谱读数", "after_paragraph")])
        result = self._render(slots, {"频谱读数": {
            "content": "主峰读取为 150 Hz。", "tables": [
                {"table_id": "table_frequency", "caption": "频谱读数", "headers": ["频率"], "rows": [["150 Hz"]]},
            ],
        }})
        self.assertEqual(result.paragraphs[1].text, "主峰读取为 150 Hz。")
        self.assertEqual(result.paragraphs[1].paragraph_format.first_line_indent,
                         Document(self.source).paragraphs[1].paragraph_format.first_line_indent)
        self.assertEqual(result.tables[0].cell(1, 0).text, "150 Hz")
        self.assertEqual(result.paragraphs[3]._p.find(".//" + qn("w:br")).get(qn("w:type")), "page")
        self.assertEqual(result.paragraphs[-1].text, "本题由教师统一说明，无需填写。")

    def test_renderer_rejects_a_slot_locator_that_does_not_match_the_template(self):
        from backend.core.docx_slots import detect_docx_blank_slots, render_docx_slots

        document = Document()
        document.add_paragraph("姓名：___")
        document.save(self.source)
        slot = detect_docx_blank_slots(self.source)[0]
        draft = LabReportDraft(draft_id="draft_test", title="报告", mode="template_slots", slots=[
            TemplateSlotContent(**slot.model_dump(), content="不应写入"),
        ])
        with self.assertRaises(ApiError):
            render_docx_slots(draft, self.source, self.output, {}, [slot.model_copy(update={"locator": "body/5"})])
        self.assertFalse(self.output.exists())

    def test_slots_follow_the_document_order_across_table_and_paragraph_boundaries(self):
        from backend.core.docx_slots import detect_docx_blank_slots

        document = Document()
        document.add_paragraph("姓名：___")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).paragraphs[0].add_run("仪器读数")
        document.add_heading("波形分析", level=1)
        document.add_paragraph()
        document.save(self.source)

        slots = detect_docx_blank_slots(self.source)
        self.assertEqual([slot.label for slot in slots], ["姓名", "仪器读数", "波形分析"])

    def test_inline_blank_preserves_other_run_styles_and_underlined_space_fields(self):
        from backend.core.docx_slots import detect_docx_blank_slots

        document = Document()
        cover = document.add_paragraph()
        cover.add_run("姓名：__").bold = True
        cover.add_run("__\t学号：").italic = True
        cover.add_run("    ").underline = True
        document.save(self.source)

        slots = detect_docx_blank_slots(self.source)
        self.assertEqual([slot.label for slot in slots], ["姓名", "学号"])
        result = self._render(slots, {"姓名": {"content": "示例学生"}, "学号": {"content": "0408"}})
        self.assertEqual(result.paragraphs[0].text, "姓名：示例学生\t学号：0408")
        self.assertTrue(next(run for run in result.paragraphs[0].runs if "姓名" in run.text).bold)
        self.assertTrue(next(run for run in result.paragraphs[0].runs if "学号" in run.text).italic)
