import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from backend.core.schemas import AppSettings, TemplateItem, TemplateSlotSpec
from backend.main import create_app


def _slot(slot_id, label, role, *, parent="实验一", accepts_images=True, allow_code=True, **fields):
    return TemplateSlotSpec(slot_id=slot_id, label=label, slot_type="after_paragraph",
                            locator={"para_idx": 4, "anchor_text": label}, accepts_images=accepts_images,
                            allow_code=allow_code, slot_role=role, parent_heading=parent, **fields)


class GuideSlotScopeTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = root / "data"
        config = root / "config.json"
        self.config = config
        config.write_text(AppSettings(api_key="fixture-only").model_dump_json(), encoding="utf-8")
        self.client = self.enterContext(TestClient(create_app(self.data, config)))
        self.slots = [
            _slot("major", "专业", "cover_meta", parent="", cover_meta_key="major"),
            _slot("code_one", "实验一 > 二、实验内容（程序）", "code"),
            _slot("result_one", "实验一 > 三、实验结果", "result"),
            _slot("summary_one", "实验一 > 四、实验小结", "summary"),
            _slot("code_two", "实验二 > 二、实验内容（程序）", "code", parent="实验二"),
            _slot("disabled", "实验二 > 四、实验小结", "summary", parent="实验二", enabled=False),
        ]
        self.template = TemplateItem(id="native_fine", name="多实验模板", engine="doc_native", readonly=False,
                                     mode="template_slots", layout_mode="fine_slots", slots_schema=self.slots)
        self.enterContext(patch("backend.api.m1.find_template", return_value=self.template))

    @staticmethod
    def outline(section_id, slot_id, **fields):
        return {"section_id": section_id, "title": f"子题 {section_id}", "target_slot_id": slot_id, **fields}

    def generate(self, outline, answers, **fields):
        request = {"title": "验证", "template_id": self.template.id, "mode": "guide_planned", "outline": outline, **fields}
        with patch("backend.core.guide_planner.request_json_completion", return_value={"planned_sections": answers}) as completion:
            response = self.client.post("/api/draft/generate", json=request)
        return response, completion

    def upload_image(self):
        data = io.BytesIO()
        Image.new("RGB", (96, 64), "red").save(data, "PNG")
        return self.client.post("/api/upload/image", files={"files": ("result.png", data.getvalue(), "image/png")}).json()[0]

    def test_plan_passes_enabled_canonical_slots_and_rejects_floating_sections(self):
        payload = {"title": "多实验计划", "template_id": self.template.id}
        dry = self.client.post("/api/draft/plan-outline", json={**payload, "dry_run": True})
        self.assertEqual(dry.status_code, 200, dry.text)
        prompt = str(dry.json()["assembled_prompt_layers"])
        for token in ("code_one", "result_one", "summary_one", "code_two", "cover_meta", "实验二", "target_slot_id"):
            self.assertIn(token, prompt)
        self.assertNotIn("disabled", prompt)
        for target, status in [(None, 502), ("disabled", 502), ("major", 502), ("code_two", 200)]:
            with self.subTest(target=target), patch("backend.core.guide_planner.request_json_completion", return_value={
                "outline": [self.outline("task", target)],
            }):
                response = self.client.post("/api/draft/plan-outline", json=payload)
                self.assertEqual(response.status_code, status, response.text)

    def test_groups_sub_items_preserves_bindings_and_fills_cover_at_export(self):
        image = self.upload_image()
        raw_code = '#include <stdio.h>\r\nint main(void) {\r\n    return 0;\r\n}\r\n'
        asset = {"code_id": "source_1", "filename": "main.c", "raw_code": raw_code, "language": "c"}
        outline = [self.outline("two", "code_two", assigned_code_ids=["source_1"]),
                   self.outline("result", "result_one", assigned_img_ids=[image["img_id"]]),
                   self.outline("first", "summary_one"), self.outline("second", "summary_one")]
        answers = [{"section_id": "two", "content": ""}, {"section_id": "result", "content": "记录两路电压。观察到波形持续稳定。"},
                   {"section_id": "first", "content": "完成接线。核对仪器设置。"}, {"section_id": "second", "content": "保存记录。复核测试步骤。"}]
        generated, _ = self.generate(outline, answers, images=[image], code_assets=[asset], cover_meta={"major": "电子工程"})
        self.assertEqual(generated.status_code, 200, generated.text)
        draft = generated.json()["draft"]
        self.assertEqual(draft["mode"], "template_slots")
        self.assertFalse(draft["planned_sections"])
        self.assertEqual([slot["slot_id"] for slot in draft["slots"]], ["major", "code_one", "result_one", "summary_one", "code_two"])
        self.assertEqual(draft["slots"][0]["content"], "电子工程")
        self.assertEqual(draft["slots"][2]["sub_items"][0]["figures"][0]["img_id"], image["img_id"])
        self.assertEqual([item["section_id"] for item in draft["slots"][3]["sub_items"]], ["first", "second"])
        self.assertEqual(draft["slots"][4]["sub_items"][0]["code_blocks"][0]["code"], raw_code)
        draft["cover_meta"]["major"] = "更新的专业"
        draft["slots"] = draft["slots"][1:]

        def render(draft, source, output, images, formats, *, slots_schema):
            self.assertEqual(draft.slots[0].slot_id, "major")
            self.assertEqual(draft.slots[0].content, "更新的专业")
            self.assertIn(image["img_id"], images)
            (output / "report.doc").write_bytes(b"synthetic native report")

        with patch("backend.api.m1.render_doc_native", side_effect=render) as rendered:
            exported = self.client.post("/api/export", json={"draft_id": draft["draft_id"], "template_id": self.template.id,
                                                               "draft": draft, "formats": ["doc"]})
        self.assertEqual(exported.status_code, 200, exported.text)
        rendered.assert_called_once()

    def test_export_uses_current_cover_and_preserves_older_manual_cover_slots(self):
        slot = self.slots[0].model_dump(mode="json")
        for cover, expected in [({}, "旧封面专业"), ({"major": "新封面专业"}, "新封面专业"), ({"major": ""}, "")]:
            with self.subTest(cover=cover):
                draft = {"draft_id": "draft_cover", "template_id": self.template.id, "title": "封面",
                         "mode": "template_slots", "slots": [{**slot, "content": "旧封面专业"}], "cover_meta": cover}

                def render(value, source, output, images, formats, *, slots_schema):
                    self.assertEqual(value.slots[0].content, expected)
                    (output / "report.doc").write_bytes(b"synthetic native report")

                with patch("backend.api.m1.render_doc_native", side_effect=render) as rendered:
                    response = self.client.post("/api/export", json={"draft_id": draft["draft_id"],
                                                                    "template_id": self.template.id, "draft": draft,
                                                                    "formats": ["doc"]})
                    self.assertEqual(response.status_code, 200, response.text)
                    rendered.assert_called_once()

    def test_fills_three_experiment_summaries_without_outline_tasks(self):
        self.enterContext(patch("backend.core.storage.PROJECT_DIR", self.config.parent))
        self.enterContext(patch.dict("os.environ", {
            "OPENAI_API_KEY": "", "LABREPORT_API_BASE_URL": "",
            "LABREPORT_VISION_MODEL": "", "LABREPORT_REFINE_MODEL": "",
        }))
        self.config.write_text(json.dumps({
            "api_key": "fixture-only", "vision_model": "fixture-vision", "light_model": "fixture-light",
        }), encoding="utf-8")
        parents = ("实验一 加法", "实验二 传送", "实验三 循环")
        subjects = ("加法累加器", "传送目的地址", "循环计数器")
        readings = ("12", "34", "56")
        results = [
            f"在 Keil 中单步运行程序。{subject}记录的数值为 {reading}。"
            for subject, reading in zip(subjects, readings, strict=True)
        ]
        summaries = [
            f"使用 Keil 对本实验程序执行单步仿真。{subject}的核对结果为 {reading}。"
            for subject, reading in zip(subjects, readings, strict=True)
        ]
        self.template.slots_schema = [
            slot for index, parent in enumerate(parents, 1) for slot in (
                _slot(f"result_{index}", f"{parent} > 三、实验结果", "result", parent=parent),
                _slot(f"summary_{index}", f"{parent} > 四、实验小结", "summary", parent=parent,
                      accepts_images=False, allow_code=False),
            )
        ] + [_slot("summary_disabled", "实验四 > 四、实验小结", "summary", parent="实验四", enabled=False)]
        outline = [self.outline(f"task_{index}", f"result_{index}") for index in range(1, 4)]

        def completion(payload):
            return SimpleNamespace(choices=[SimpleNamespace(
                finish_reason="stop",
                message=SimpleNamespace(content=json.dumps(payload, ensure_ascii=False), refusal=None),
            )])

        for mode, initially_filled in (("guide_planned", 0), ("guide_planned", 1), ("template_slots", 0), ("template_slots", 3)):
            with self.subTest(mode=mode, initially_filled=initially_filled), patch("backend.core.vlm_client.OpenAI") as sdk:
                first_summaries = [{"slot_id": f"summary_{index}", "content": text}
                                   for index, text in enumerate(summaries[:initially_filled], 1)]
                if mode == "guide_planned":
                    initial = {"planned_sections": [{"section_id": f"task_{index}", "content": text}
                                                    for index, text in enumerate(results, 1)]}
                    if first_summaries:
                        initial["slot_summaries"] = first_summaries
                else:
                    initial = {"slots": [
                        *({"slot_id": f"result_{index}", "content": text} for index, text in enumerate(results, 1)),
                        *first_summaries,
                    ]}
                backfill = {"slot_summaries": [{"slot_id": f"summary_{index}", "content": text}
                                               for index, text in enumerate(summaries, 1) if index > initially_filled]}
                provider = sdk.return_value.__enter__.return_value.chat.completions.create
                answers = [completion(initial)]
                expected_models = ["fixture-vision"]
                if backfill["slot_summaries"]:
                    answers.append(completion(backfill))
                    expected_models.append("fixture-light")
                provider.side_effect = answers
                payload = {"title": "三实验小结", "mode": mode, "template_id": self.template.id,
                           "outline": outline if mode == "guide_planned" else []}
                response = self.client.post("/api/draft/generate", json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                draft = response.json()["draft"]
                actual = {slot["slot_id"]: slot["content"] for slot in draft["slots"] if slot["slot_role"] == "summary"}
                self.assertEqual(actual, {f"summary_{index}": text for index, text in enumerate(summaries, 1)})
                self.assertEqual([call.kwargs["model"] for call in provider.call_args_list], expected_models)
                for call in provider.call_args_list:
                    serialized = json.dumps(call.kwargs["messages"], ensure_ascii=False)
                    self.assertIn("小结", serialized)
                    self.assertNotIn("summary_disabled", serialized)
                if len(expected_models) > 1:
                    fallback_prompt = json.loads(provider.call_args.kwargs["messages"][-1]["content"])
                    tasks = fallback_prompt["tasks"]
                    expected_indices = list(range(initially_filled, 3))
                    self.assertEqual([task["slot_id"] for task in tasks],
                                     [f"summary_{index + 1}" for index in expected_indices])
                    for task, index in zip(tasks, expected_indices, strict=True):
                        self.assertEqual(task["parent_heading"], parents[index])
                        scoped = json.dumps(task["records"], ensure_ascii=False)
                        for other_index, subject in enumerate(subjects):
                            self.assertEqual(subject in scoped, other_index == index, scoped)
                saved = self.client.get(f"/api/drafts/{draft['draft_id']}")
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertEqual(saved.json()["slots"], draft["slots"])

    def test_blocks_wrong_assets_source_fragments_and_stale_flat_exports(self):
        image = self.upload_image()
        wrong = self.outline("task", "code_one", assigned_img_ids=[image["img_id"]])
        response, completion = self.generate([wrong], [], images=[image])
        self.assertEqual(response.status_code, 422, response.text)
        completion.assert_not_called()
        for snippet in ("1 #include", "#include"):
            with self.subTest(snippet=snippet):
                response, _ = self.generate([self.outline("task", "code_one")], [{"section_id": "task", "content": snippet}])
                self.assertEqual(response.status_code, 502, response.text)
        for snippet in ("1 #include", "#include", "#include<stdio.h>", "1 #include <stdio.h>\nint main(void) { return 0; }"):
            with self.subTest(snippet=snippet):
                response, _ = self.generate([self.outline("task", "code_one")], [{"section_id": "task", "content": "", "code_blocks": [
                    {"code_id": "new_code", "language": "c", "source_mode": "ai_generated", "code": snippet},
                ]}], generation_options={"allow_ai_write_code": True})
                self.assertEqual(response.status_code, 502, response.text)
        missing, _ = self.generate([self.outline("task", "code_one")], [{"section_id": "task", "content": ""}])
        self.assertEqual(missing.status_code, 200, missing.text)
        code = missing.json()["draft"]["slots"][1]["sub_items"][0]
        self.assertEqual(code["code_blocks"], [])
        self.assertEqual(code["content"], "[待补充: 核心代码]")

        stale = {"draft_id": "draft_stale", "template_id": self.template.id, "title": "旧草稿", "mode": "guide_planned",
                 "planned_sections": [{"section_id": "task", "title": "旧标题", "content": "正文"}]}
        for layout in ("fine_slots", "open_body"):
            self.template.layout_mode = layout
            with self.subTest(layout=layout), patch("backend.core.guide_word_render.render_planned_doc_native") as rendered:
                response = self.client.post("/api/export", json={"draft_id": stale["draft_id"], "template_id": self.template.id,
                                                                   "draft": stale, "formats": ["doc"]})
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(response.json()["code"], "SLOT_GUIDE_REPLAN_REQUIRED")
                rendered.assert_not_called()
