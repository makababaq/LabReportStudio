import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pymupdf
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE
from PIL import Image

from backend.core.docx_renderer import render_docx
from backend.core.errors import ApiError
from backend.core.schemas import AppSettings, LabReportDraft


class DocxTemplateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "原始模版.docx"
        self.dest = self.root / "校准.docx"

    def test_word_form_preserves_header_styles_labels_and_merged_cells(self):
        from backend.core.docx_template import calibrate_docx, detect_docx_slots

        source = Document()
        source.sections[0].header.paragraphs[0].text = "材料学院实验中心"
        table = source.add_table(rows=3, cols=3)
        table.style = "Table Grid"
        table.cell(0, 0).text = "实验名称"
        title_cell = table.cell(0, 1).merge(table.cell(0, 2))
        title_cell.paragraphs[0].add_run("______").italic = True
        label = table.cell(1, 0).paragraphs[0].add_run("姓名：")
        label.bold = True
        table.cell(1, 0).paragraphs[0].add_run("____")
        table.cell(1, 1).text = "学号"
        table.cell(2, 0).text = "实验器材"
        table.cell(2, 1).merge(table.cell(2, 2))
        source.save(self.source)

        slots, layout = detect_docx_slots(self.source)
        keys = {slot.mapped_field: slot.slot_key for slot in slots if slot.mapped_field != "ignore"}
        self.assertEqual(layout, "table")
        self.assertEqual(keys, {
            "title": "T0_R1_C2", "cover_meta.student_name": "T0_R2_C1", "cover_meta.student_id": "T0_R2_C3",
            "equipment": "T0_R3_C2",
        })
        calibrate_docx(self.source, self.dest, {key: field for field, key in keys.items()})
        result = self.root / "成稿.docx"
        render_docx(LabReportDraft.model_validate({
            "draft_id": "demo", "title": "稳态传热", "equipment": ["热电偶", "温度计"],
            "cover_meta": {"student_name": "示例学生", "student_id": "006"},
        }), self.dest, result, {})
        document = Document(result)
        rendered = document.tables[0]
        self.assertEqual(document.sections[0].header.paragraphs[0].text, "材料学院实验中心")
        self.assertEqual(rendered.style.name, "Table Grid")
        self.assertEqual(rendered.cell(0, 1).paragraphs[0].runs[0].text, "稳态传热")
        self.assertTrue(rendered.cell(0, 2).paragraphs[0].runs[0].italic)
        self.assertEqual(rendered.cell(1, 0).text, "姓名：示例学生")
        self.assertTrue(rendered.cell(1, 0).paragraphs[0].runs[0].bold)
        self.assertEqual(rendered.cell(1, 2).text, "006")
        self.assertEqual(rendered.cell(2, 1).text, "热电偶\n温度计")

    def test_word_paper_uses_markers_headings_and_explicit_alignment(self):
        from backend.core.docx_template import calibrate_docx, detect_docx_slots

        source = Document()
        source.add_paragraph("学院实验报告")
        paragraph = source.add_paragraph("课程：")
        paragraph.add_run("{{ cover_meta.")
        paragraph.add_run("course_name }}")
        source.add_heading("一、实验目的", level=1)
        source.add_paragraph("待填写")
        source.add_heading("二、实验原理", level=1)
        source.add_paragraph("请按照设备说明书规范使用。")
        source.add_heading("三、实验步骤与波形", level=1)
        source.add_paragraph("{{p steps_blocks }}")
        source.add_heading("四、数据分析与讨论", level=1)
        source.add_paragraph("【data_analysis】")
        source.add_heading("五、实验结论与误差分析", level=1)
        source.add_paragraph()
        source.add_paragraph("教师：____")
        source.add_paragraph("班级：____")
        source.add_paragraph("实验日期：____")
        source.save(self.source)

        slots, layout = detect_docx_slots(self.source)
        self.assertEqual(layout, "paper")
        fields = {slot.mapped_field for slot in slots}
        self.assertTrue({"objective", "principle", "steps", "data_analysis", "conclusion_and_error",
                         "cover_meta.course_name", "cover_meta.class_name", "cover_meta.instructor",
                         "cover_meta.experiment_date"}.issubset(fields))
        mappings = {slot.slot_key: slot.mapped_field for slot in slots}
        calibrate_docx(self.source, self.dest, mappings)
        result = self.root / "成稿.docx"
        render_docx(LabReportDraft.model_validate({
            "draft_id": "demo", "title": "稳态传热",
            "cover_meta": {"course_name": "热力学", "class_name": "三班", "instructor": "示例教师",
                           "experiment_date": "2026-06-12"},
            "objective": {"content": "测定温度"}, "principle": {"content": "热传导模型"},
            "steps": [{"step_id": "s1", "step_title": "加热样品", "description": "等待稳态"}],
            "data_analysis": {"content": "拟合温度梯度", "tables": [
                {"table_id": "t1", "caption": "温度记录", "headers": ["温度"], "rows": [["36"]]},
            ]},
            "conclusion_and_error": {"content": "偏差来自热损失"},
        }), self.dest, result, {})
        report = Document(result)
        paragraphs = [paragraph.text for paragraph in report.paragraphs]
        self.assertEqual(paragraphs[:7], [
            "学院实验报告", "课程：热力学", "一、实验目的", "测定温度", "二、实验原理", "热传导模型", "请按照设备说明书规范使用。",
        ])
        self.assertIn("1. 加热样品", paragraphs)
        self.assertIn("拟合温度梯度", paragraphs)
        self.assertIn("偏差来自热损失", paragraphs)
        self.assertEqual(paragraphs[-3:], ["教师：示例教师", "班级：三班", "实验日期：2026-06-12"])
        self.assertEqual(report.tables[0].cell(1, 0).text, "36")

    def test_ignored_explicit_marker_leaves_its_fixed_text(self):
        from backend.core.docx_template import calibrate_docx, detect_docx_slots

        source = Document()
        source.add_paragraph("实验题目：{{ title }}")
        source.save(self.source)
        slots, _ = detect_docx_slots(self.source)
        calibrate_docx(self.source, self.dest, {slots[0].slot_key: "ignore"})
        self.assertEqual(Document(self.dest).paragraphs[0].text, "实验题目：")

    def test_tab_separated_metadata_fields_keep_the_cover_alignment(self):
        from backend.core.docx_template import calibrate_docx, detect_docx_slots

        source = Document()
        source.add_paragraph("姓名：____\t学号：____\t班级：____")
        source.save(self.source)
        slots, _ = detect_docx_slots(self.source)
        self.assertEqual([slot.mapped_field for slot in slots], [
            "cover_meta.student_name", "cover_meta.student_id", "cover_meta.class_name",
        ])
        calibrate_docx(self.source, self.dest, {slot.slot_key: slot.mapped_field for slot in slots})
        result = self.root / "成稿.docx"
        render_docx(LabReportDraft.model_validate({
            "draft_id": "demo", "title": "传热", "cover_meta": {
                "student_name": "示例学生", "student_id": "010", "class_name": "二班",
            },
        }), self.dest, result, {})
        self.assertEqual(Document(result).paragraphs[0].text, "姓名：示例学生\t学号：010\t班级：二班")

    def test_existing_page_break_is_preserved_when_inserting_section(self):
        from backend.core.docx_template import calibrate_docx, detect_docx_slots

        source = Document()
        source.add_heading("实验原理", level=1)
        source.add_page_break()
        source.add_paragraph("固定附录")
        source.save(self.source)
        slots, _ = detect_docx_slots(self.source)
        calibrate_docx(self.source, self.dest, {slot.slot_key: slot.mapped_field for slot in slots})
        result = self.root / "成稿.docx"
        render_docx(LabReportDraft.model_validate({
            "draft_id": "demo", "title": "传热", "principle": {"content": "热传导模型"},
        }), self.dest, result, {})
        paragraphs = Document(result).paragraphs
        self.assertEqual(paragraphs[1].text, "热传导模型")
        self.assertTrue(paragraphs[2]._p.xpath(".//w:br[@w:type='page']"))
        self.assertEqual(paragraphs[3].text, "固定附录")

    def test_minimal_styles_still_support_generated_steps_lists_and_tables(self):
        from backend.core.docx_template import calibrate_docx, detect_docx_slots

        source = Document()
        for style_name in ("Heading 3", "List Bullet", "Caption", "Table Grid"):
            source.styles[style_name].delete()
        source.add_paragraph("实验步骤")
        source.add_paragraph("实验器材")
        source.add_paragraph("数据分析")
        source.save(self.source)
        slots, _ = detect_docx_slots(self.source)
        calibrate_docx(self.source, self.dest, {slot.slot_key: slot.mapped_field for slot in slots})
        result = self.root / "成稿.docx"
        render_docx(LabReportDraft.model_validate({
            "draft_id": "demo", "title": "稳态传热", "equipment": ["温度计"],
            "steps": [{"step_id": "s1", "step_title": "加热样品", "description": "等待稳态"}],
            "data_analysis": {"tables": [{"table_id": "t1", "caption": "温度记录", "headers": ["温度"], "rows": [["36"]]}]},
        }), self.dest, result, {})
        document = Document(result)
        self.assertIn("温度计", [paragraph.text for paragraph in document.paragraphs])
        self.assertIn("1. 加热样品", [paragraph.text for paragraph in document.paragraphs])
        self.assertEqual(document.tables[0].cell(1, 0).text, "36")

    def test_unsafe_docx_never_reaches_word_rendering(self):
        from backend.core.docx_template import detect_docx_slots

        def disallowed_jinja(document):
            paragraph = document.add_paragraph()
            paragraph.add_run("{")
            paragraph.add_run("% include 'something' %}")

        def external_link(document):
            document.part.relate_to("https://example.invalid/a", RELATIONSHIP_TYPE.HYPERLINK, is_external=True)

        def office_field(document):
            instruction = OxmlElement("w:instrText")
            instruction.text = "INCLUDETEXT sample.docx"
            document.add_paragraph().add_run()._r.append(instruction)

        for insert in (disallowed_jinja, external_link, office_field):
            with self.subTest(insert=insert.__name__):
                source = Document()
                insert(source)
                source.save(self.source)
                with self.assertRaises(ApiError):
                    detect_docx_slots(self.source)

    def test_docx_unexpanded_zip_is_bounded(self):
        from backend.core.docx_template import detect_docx_slots

        with ZipFile(self.source, "w") as package:
            package.writestr("../invalid.xml", "<element/>")
        with self.assertRaises(ApiError):
            detect_docx_slots(self.source)

    def test_preview_reports_missing_word_or_libreoffice(self):
        from backend.core.docx_template import preview_docx

        Document().save(self.source)
        preview = self.root / "preview.png"
        with patch("backend.core.docx_template.docx_to_pdf", side_effect=ApiError(503, "unavailable", "缺少本机工具")):
            warnings = preview_docx(self.source, preview)
        self.assertTrue(warnings)
        self.assertFalse(preview.exists())


class PdfTemplateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / "PDF 模版.pdf"
        self.dest = self.root / "转换.docx"
        self.preview = self.root / "preview.png"

    def test_text_pdf_produces_an_editable_docx_and_a_real_preview(self):
        from backend.core.docx_template import detect_docx_slots, prepare_pdf

        with pymupdf.open() as original:
            page = original.new_page()
            for i, line in enumerate(["大学化学工程实验中心", "一、实验目的", "二、实验原理", "三、实验步骤"]):
                page.insert_text((100, 70 + 60 * i), line, fontname="china-s", fontsize=17)
            page.draw_rect(pymupdf.Rect(50, 250, 500, 500), color=(0.2, 0.2, 0.2))
            original.save(self.source)
        strategy, _ = prepare_pdf(self.source, self.dest, self.preview, AppSettings())
        self.assertEqual(strategy, "pdf_to_docx")
        slots, _ = detect_docx_slots(self.dest)
        self.assertIn("objective", {slot.mapped_field for slot in slots})
        with Image.open(self.preview) as preview:
            self.assertEqual(preview.format, "PNG")
            self.assertGreater(preview.width, 500)
            self.assertLess(preview.convert("L").getextrema()[0], 128)

    def test_pdf_soft_breaks_do_not_hide_individual_section_headings(self):
        from backend.core.docx_template import calibrate_docx, detect_docx_slots, prepare_pdf

        with pymupdf.open() as original:
            page = original.new_page()
            page.insert_text((72, 80), "Laboratory Report", fontsize=22)
            page.insert_text((72, 140), "Objective", fontsize=15)
            page.insert_text((72, 200), "Procedure", fontsize=15)
            original.save(self.source)
        prepare_pdf(self.source, self.dest, self.preview, AppSettings())
        slots, _ = detect_docx_slots(self.dest)
        self.assertEqual({slot.mapped_field for slot in slots}, {"objective", "steps"})
        calibrated = self.root / "calibrated.docx"
        calibrate_docx(self.dest, calibrated, {slot.slot_key: slot.mapped_field for slot in slots})
        output = self.root / "report.docx"
        render_docx(LabReportDraft.model_validate({
            "title": "Test", "draft_id": "demo", "objective": {"content": "Observe the output"},
            "steps": [{"step_id": "s1", "step_title": "Measure", "description": "Record the readings."}],
        }), calibrated, output, {})
        paragraphs = [paragraph.text.strip() for paragraph in Document(output).paragraphs]
        objective = paragraphs.index("Objective")
        self.assertEqual(paragraphs[objective + 1:objective + 4], ["Observe the output", "Procedure", "1. Measure"])

    def test_scanned_pdf_recreates_a_typed_skeleton_with_configured_vision(self):
        import json
        from types import SimpleNamespace
        from backend.core.docx_template import detect_docx_slots, prepare_pdf

        with pymupdf.open() as original:
            page = original.new_page()
            page.draw_rect(pymupdf.Rect(50, 50, 400, 500), fill=(0.4, 0.6, 0.3))
            original.save(self.source)
        reply = {"pages": [{"blocks": [
            {"kind": "paragraph", "style": "title", "text": "电子信息学院实验报告"},
            {"kind": "table", "rows": [["实验名称", ""], ["实验原理", ""]]},
        ]}]}
        choice = SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(reply)))
        with patch("backend.core.docx_template.OpenAI") as provider:
            provider.return_value.__enter__.return_value.chat.completions.create.return_value = SimpleNamespace(
                choices=[choice],
            )
            strategy, _ = prepare_pdf(self.source, self.dest, self.preview, AppSettings(api_key="fixture-test"))
        self.assertEqual(strategy, "pdf_vlm_recreate")
        self.assertTrue(self.preview.is_file())
        self.assertEqual(Document(self.dest).paragraphs[0].text, "电子信息学院实验报告")
        slots, _ = detect_docx_slots(self.dest)
        self.assertEqual({slot.mapped_field for slot in slots}, {"title", "principle"})

    def test_scanned_pdf_without_vision_is_not_published_as_an_empty_template(self):
        from backend.core.docx_template import prepare_pdf

        with pymupdf.open() as original:
            original.new_page()
            original.save(self.source)
        with self.assertRaises(ApiError) as error:
            prepare_pdf(self.source, self.dest, self.preview, AppSettings())
        self.assertEqual(error.exception.code, "VLM_NOT_CONFIGURED")
        self.assertFalse(self.dest.exists())

    def test_invalid_pdf_preview_reports_a_structured_error(self):
        from backend.core.docx_template import render_pdf_preview

        self.source.write_bytes(b"invalid")
        with self.assertRaises(ApiError):
            render_pdf_preview(self.source, self.preview)
        self.assertFalse(self.preview.exists())
