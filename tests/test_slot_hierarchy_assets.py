import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.core.asset_store import list_drafts, save_draft
from backend.core.latex_renderer import render_latex
from backend.core.latex_template import detect_latex_blank_slots
from backend.core.schemas import LabReportDraft, TemplateSlotContent, TemplateSlotSpec


class SlotHierarchyAssetsTests(unittest.TestCase):
    def test_history_counts_images_inside_sub_items(self):
        slot = TemplateSlotContent(
            slot_id="results", label="实验一 > 三、实验结果", slot_type="after_paragraph", locator="fixture",
            accepts_images=True, sub_items=[{
                "section_id": "part1", "title": "子题", "figures": [{"img_id": "result_1", "caption": "结果图"}],
            }],
        )
        draft = LabReportDraft(draft_id="draft_slot_history", title="多实验", mode="template_slots", slots=[slot])
        with TemporaryDirectory() as directory:
            data = Path(directory)
            save_draft(data, draft.draft_id, draft)
            self.assertEqual(list_drafts(data)[0].img_count, 1)

    def test_latex_nested_slots_preserve_original_heading_order(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            template = root / "source.tex"
            output = root / "report.tex"
            template.write_text("\\documentclass{ctexart}\n\\begin{document}\n\\section{实验一}\n"
                                "% labreport-slot: 记录\n\\section{实验二}\n\\end{document}\n", encoding="utf-8")
            slot: TemplateSlotSpec = detect_latex_blank_slots(template)[0]
            content = TemplateSlotContent.model_validate({**slot.model_dump(), "sub_items": [
                {"section_id": "first", "title": "题一", "content": "第一项正文"},
                {"section_id": "second", "title": "题二", "content": "第二项正文", "code_blocks": [{
                    "code_id": "source_example", "code": "return 0;", "language": "c",
                }]},
            ]})
            draft = LabReportDraft(draft_id="draft_tex_hierarchy", title="多实验", mode="template_slots", slots=[content])
            render_latex(draft, template, output, {}, slots_schema=[slot])
            text = output.read_text(encoding="utf-8")
            markers = (r"\section{实验一}", "题一", "第一项正文", "题二", "第二项正文", "return 0;", r"\section{实验二}")
            positions = [text.index(marker) for marker in markers]
            self.assertEqual(positions, sorted(positions))
            self.assertIn(r"\usepackage{fvextra}", text)
