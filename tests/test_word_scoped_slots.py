import json
import tempfile
import unittest
from pathlib import Path

from docx import Document
from PIL import Image

from backend.core.docx_slots import detect_docx_blank_slots, render_docx_slots
from backend.core.guide_word_layout import detect_word_layout
from backend.core.schemas import (
    CodeBlock, CoverMeta, FigureRef, LabReportDraft, PlannedSectionContent, TemplateItem, TemplateSlotContent,
    TemplateSlotSpec,
)
from backend.core.template_management import _merge_scanned_slots


class WordScopedSlotsTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.directory / "multi.docx"
        document = Document()
        document.add_paragraph("实验一名称：封面信息")
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "专　　业"
        table.cell(1, 0).text = "学生班级"
        document.add_paragraph("学  生  学  号：______")
        document.add_paragraph("学生姓名：______")
        for number in "一二三":
            document.add_paragraph(f"实验{number}  电路实验")
            document.add_paragraph("一、实验目的")
            document.add_paragraph(f"原有固定实验目的 {number}")
            document.add_paragraph("二、实验内容（程序）")
            document.add_paragraph("（此处填写程序）")
            document.add_paragraph("三、实验结果")
            document.add_paragraph("四、实验小结")
        document.save(self.path)

    def test_detects_nine_body_slots_and_cover_and_prevents_broad_override(self):
        slots = detect_docx_blank_slots(self.path)
        self.assertEqual({slot.cover_meta_key for slot in slots if slot.slot_role == "cover_meta"},
                         {"major", "class_name", "student_id", "student_name"})
        body = [slot for slot in slots if slot.parent_heading]
        self.assertEqual([slot.slot_role for slot in body], ["code", "result", "summary"] * 3)
        self.assertTrue(all(slot.label.startswith(slot.parent_heading + " > ") for slot in body))
        self.assertTrue(all(isinstance(slot.locator, dict) and slot.locator["anchor_text"] for slot in body))
        self.assertEqual(detect_word_layout(self.path, "docx", requested="open_body"), ("fine_slots", None))

    def test_relocates_drifted_anchor_and_renders_nested_subitems_between_headings(self):
        slots = detect_docx_blank_slots(self.path)
        picture = self.directory / "result.png"
        Image.new("RGB", (300, 180), "navy").save(picture)
        images = {slot.slot_id: picture for slot in slots if slot.slot_role == "result"}
        draft = LabReportDraft(draft_id="test", title="实验", template_id="multi", mode="template_slots",
            cover_meta=CoverMeta(major="自动化", class_name="控制1班", student_id="123", student_name="示例学生"),
            slots=[TemplateSlotContent.model_validate({**slot.model_dump(), "sub_items": [PlannedSectionContent(
                section_id=slot.slot_id, title=f"子题 {slot.slot_id}", content=f"填入 {slot.slot_id}",
                code_blocks=[CodeBlock(code_id=slot.slot_id, code=f"kernel_{slot.slot_id}()",
                                       show_line_numbers=False)] if slot.slot_role == "code" else [],
                figures=[FigureRef(img_id=slot.slot_id, caption=f"结果图 {slot.slot_id}")] if slot.slot_role == "result" else [],
                )] if slot.parent_heading else []}) for slot in slots])
        # Shift both absolute paragraph indexes and paths, while keeping the original title and parent.
        document = Document(self.path)
        first_heading = next(p for p in document.paragraphs if p.text.startswith("实验一  "))
        first_heading.insert_paragraph_before("新增封面附注")
        document.save(self.path)
        output = self.directory / "output.docx"
        render_docx_slots(draft, self.path, output, images, slots)
        rendered = Document(output)
        self.assertEqual(rendered.tables[0].cell(0, 1).text, "自动化")
        self.assertEqual(rendered.tables[0].cell(1, 1).text, "控制1班")
        self.assertEqual(len(rendered.inline_shapes), 3)
        lines = [p.text for p in rendered.paragraphs]
        self.assertIn("学  生  学  号：123", lines)
        self.assertIn("学生姓名：示例学生", lines)
        for number in "一二三":
            self.assertEqual(lines.count(f"原有固定实验目的 {number}"), 1)
        for slot in draft.slots:
            if not slot.sub_items:
                continue
            index = lines.index(f"子题 {slot.slot_id}")
            self.assertEqual(lines[index - 1], slot.locator["anchor_text"])
            self.assertEqual(lines[index + 1], f"填入 {slot.slot_id}")
            if slot.slot_role == "code":
                self.assertIn(f"kernel_{slot.slot_id}()", lines[index + 2])
            if slot.slot_role == "result":
                self.assertEqual(lines[index + 3], f"结果图 {slot.slot_id}")
        self.assertNotIn("（此处填写程序）", lines)

    def test_repeated_table_labels_inherit_their_nearest_experiment_heading(self):
        document = Document()
        for number in "一二":
            document.add_paragraph(f"实验{number}")
            table = document.add_table(rows=1, cols=2)
            table.cell(0, 0).text = "仿真结果"
        document.save(self.path)
        slots = detect_docx_blank_slots(self.path)
        self.assertEqual([(slot.label, slot.parent_heading, slot.slot_role) for slot in slots], [
            ("实验一 > 仿真结果", "实验一", "result"), ("实验二 > 仿真结果", "实验二", "result"),
        ])

    def test_cover_table_labels_split_across_paragraphs_fill_without_rewriting_labels(self):
        document = Document()
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "专"
        table.cell(0, 0).add_paragraph("业 ：")
        table.cell(1, 0).text = "学 生：班　级"
        document.add_paragraph("学生\n学 号：______")
        document.save(self.path)
        slots = detect_docx_blank_slots(self.path)
        self.assertEqual({slot.cover_meta_key for slot in slots},
                         {"major", "class_name", "student_id"})
        major = next(slot for slot in slots if slot.cover_meta_key == "major")
        self.assertEqual(major.label, "专\n业 ：")
        report = LabReportDraft(draft_id="cover", title="实验", mode="template_slots",
                                cover_meta=CoverMeta(major="自动化", class_name="控制1班", student_id="123"))
        output = self.directory / "filled.docx"
        render_docx_slots(report, self.path, output, {}, slots)
        rendered = Document(output)
        self.assertEqual(rendered.tables[0].cell(0, 0).text, "专\n业 ：")
        self.assertEqual(rendered.tables[0].cell(0, 1).text, "自动化")
        self.assertEqual(rendered.tables[0].cell(1, 1).text, "控制1班")
        self.assertEqual(rendered.paragraphs[0].text, "学生\n学 号：123")

    def test_migration_restores_summary_id_only_with_exact_legacy_anchor_evidence(self):
        root = self.directory.resolve()
        folder = root / "templates" / "custom" / "custom_word"
        folder.mkdir(parents=True)
        previous = TemplateSlotSpec(
            slot_id="native_13", label="四、实验小结", slot_type="after_paragraph",
            locator={"para_idx": 119, "anchor_text": "四、实验小结"}, accepts_images=True,
        )
        metadata = TemplateItem(id="custom_word", name="实验报告", engine="doc_native", readonly=False,
                                mode="template_slots", slots_schema=[previous])
        (folder / "template.json").write_text(metadata.model_dump_json(), encoding="utf-8")
        (folder / "slots_schema.json").write_text(json.dumps([]), encoding="utf-8")
        (folder / ".slot-rules-v13").touch()
        scanned = TemplateSlotSpec(
            slot_id="new", parent_heading="实验三", label="实验三 > 四、实验小结1", slot_type="after_paragraph",
            slot_role="summary", locator={"para_idx": 119, "anchor_text": "四、实验小结1"},
            accepts_images=False, allow_code=False,
        )
        template = metadata.model_copy(update={"slots_schema": []})
        result, diff = _merge_scanned_slots(root, folder, template, [scanned])
        self.assertEqual((diff.added, diff.kept, diff.removed), (0, 1, 0))
        self.assertEqual(result[0].slot_id, previous.slot_id)
        self.assertEqual(result[0].label, "实验三 > 四、实验小结")
        self.assertEqual(result[0].locator["anchor_text"], "四、实验小结1")
        self.assertTrue(result[0].locator["trim_legacy_summary_tail"])
        self.assertFalse(result[0].accepts_images)
        moved = scanned.model_copy(update={"locator": {**scanned.locator, "para_idx": 120}})
        uncoupled, _ = _merge_scanned_slots(root, folder, template, [moved])
        self.assertNotEqual(uncoupled[0].slot_id, previous.slot_id)
        self.assertNotIn("trim_legacy_summary_tail", uncoupled[0].locator)


if __name__ == "__main__":
    unittest.main()
