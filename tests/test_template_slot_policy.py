from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from docx import Document
from PIL import Image

from backend.core.docx_slots import detect_docx_blank_slots, render_docx_slots
from backend.core.prompt_builder import build_prompt
from backend.core.schemas import FigureRef, GenerateDraftRequest, LabReportDraft, TemplateSlotContent, TemplateSlotSpec


class TemplateSlotPolicyTests(unittest.TestCase):
    def test_prompt_omits_disabled_slots_and_passes_enabled_hint(self):
        base = {"slot_type": "table_cell", "locator": "body/0/1", "accepts_images": True}
        disabled = TemplateSlotSpec.model_validate({**base, "slot_id": "slot_hidden", "label": "忽略此槽", "enabled": False})
        active = TemplateSlotSpec.model_validate({**base, "slot_id": "slot_visible", "label": "波形", "slot_hint": "记录峰峰值"})
        layers, _ = build_prompt(GenerateDraftRequest(title="测量"), [], [], [], slots_schema=[disabled, active])
        self.assertNotIn("slot_hidden", layers[0].content)
        self.assertIn("slot_visible", layers[0].content)
        self.assertIn("记录峰峰值", layers[0].content)

    def test_word_keeps_stable_slot_id_and_caps_width_without_rendering_disabled_slot(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            source = folder / "template.docx"
            target = folder / "report.docx"
            photo = folder / "wave.png"
            document = Document()
            document.add_heading("实验步骤", level=1)
            document.add_paragraph()
            document.add_heading("实验结论", level=1)
            document.add_paragraph()
            document.save(source)
            active, disabled = detect_docx_blank_slots(source)
            active = active.model_copy(update={"slot_id": "stable_after_reload", "max_image_width_mm": 18.0})
            disabled = disabled.model_copy(update={"enabled": False})
            Image.new("RGB", (1000, 400), "blue").save(photo)
            draft = LabReportDraft(draft_id="draft_policy", title="验收", mode="template_slots", slots=[
                TemplateSlotContent(**active.model_dump(), content="观察已记录", figures=[FigureRef(img_id="img_1", caption="波形")]),
                TemplateSlotContent(**disabled.model_dump(), content="旧草稿的禁用内容"),
            ])
            render_docx_slots(draft, source, target, {"img_1": photo}, [active, disabled])
            result = Document(target)
            self.assertEqual(len(result.inline_shapes), 1)
            self.assertAlmostEqual(result.inline_shapes[0].width.mm, 18, places=2)
            self.assertIn("观察已记录", [item.text for item in result.paragraphs])
            self.assertNotIn("旧草稿的禁用内容", [item.text for item in result.paragraphs])
