import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.core.export_pipeline import renumber_figures_in_order
from backend.core.schemas import LabReportDraft
from backend.main import create_app


def figure(number):
    return {"img_id": f"image_{number}", "caption": f"图{number} 仿真记录"}


class ExportFigureTests(unittest.TestCase):
    def test_template_experiments_generate_contiguous_numbers_without_reference_cascades(self):
        def slot(key, parent, items=(), content=""):
            return {
                "slot_id": key, "parent_heading": parent, "label": f"{parent} > {key}",
                "slot_type": "after_paragraph", "locator": key, "accepts_images": True,
                "content": content, "sub_items": items,
            }

        def item(key, old_numbers, content=""):
            return {"section_id": key, "title": key, "content": content, "figures": [figure(num) for num in old_numbers]}

        draft = LabReportDraft.model_validate({
            "draft_id": "ordered", "title": "三次试验", "mode": "template_slots",
            "slots": [
                slot("记录一", "实验一", [item("记录", range(1, 12))]),
                slot("记录二", "实验二", [item("中断", (15, 16), "如图 15、图16所示。")]),
                slot("小结二", "实验二", content="如图15所示，对比图12。图120与图12-1保持原号。"),
                slot("记录三", "实验三", [item("定时", (12, 13), "见图12及图13。"), item("循环", (14,), "如图14所示。")]),
                slot("小结三", "实验三", content="如图 12、图13及图14所示，并参考图 16。"),
            ],
        })
        result = renumber_figures_in_order(draft)
        figures = [fig for position in result.slots for step in position.sub_items for fig in step.figures]
        self.assertEqual([fig.fig_num for fig in figures], list(range(1, 17)))
        self.assertEqual([fig.caption for fig in figures[-5:]], [f"图{num} 仿真记录" for num in range(12, 17)])
        self.assertEqual(result.slots[1].sub_items[0].content, "如图 12、图13所示。")
        self.assertEqual(result.slots[2].content, "如图12所示，对比图14。图120与图12-1保持原号。")
        self.assertEqual(result.slots[3].sub_items[0].content, "见图14及图15。")
        self.assertEqual(result.slots[3].sub_items[1].content, "如图16所示。")
        self.assertEqual(result.slots[4].content, "如图 14、图15及图16所示，并参考图 13。")
        self.assertEqual(draft.slots[1].sub_items[0].figures[0].caption, "图15 仿真记录")
        self.assertEqual(renumber_figures_in_order(result), result)

    def test_guided_export_formats_captions_with_explicit_previous_numbers(self):
        draft = LabReportDraft.model_validate({
            "draft_id": "guide", "title": "定时器", "mode": "guide_planned",
            "planned_sections": [
                {"section_id": "measure", "title": "计数", "content": "如图 9 所示，参考图 4。",
                 "figures": [{"img_id": "input", "caption": "计数记录", "fig_num": 9}]},
                {"section_id": "summary", "title": "小结", "content": "如图4所示。",
                 "figures": [figure(4)]},
            ],
        })
        result = renumber_figures_in_order(draft)
        self.assertEqual(result.planned_sections[0].figures[0].caption, "图 1 计数记录")
        self.assertEqual(result.planned_sections[0].content, "如图 1 所示，参考图 2。")
        self.assertEqual(result.planned_sections[1].content, "如图2所示。")

    def test_standard_export_renumbers_before_downstream_rendering(self):
        draft = LabReportDraft.model_validate({
            "draft_id": "draft_export_numbering", "title": "通道",
            "objective": {"content": "核对图2和图1。"},
            "steps": [
                {"step_id": "step_a", "step_title": "第二组", "description": "如图2所示。", "figures": [figure(2)]},
                {"step_id": "step_b", "step_title": "第一组", "description": "如图1所示。", "figures": [figure(1)]},
            ],
        })
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def render(final, template, target, images, **kwargs):
                self.assertEqual(final.objective.content, "核对图1和图2。")
                self.assertEqual([step.figures[0].fig_num for step in final.steps], [1, 2])
                self.assertEqual([step.description for step in final.steps], ["如图1所示。", "如图2所示。"])
                target.write_bytes(b"fixture")

            with TestClient(create_app(root / "data", root / "app.json")) as client, \
                    patch("backend.api.m1.find_uploaded_image", return_value=root / "fixture.png"), \
                    patch("backend.api.m1.render_docx", side_effect=render) as performed:
                response = client.post("/api/export", json={
                    "draft_id": draft.draft_id, "draft": draft.model_dump(mode="json"),
                    "template_id": draft.template_id, "formats": ["docx"],
                })
            self.assertEqual(response.status_code, 200, response.text)
            performed.assert_called_once()
