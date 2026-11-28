import base64
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from backend.core.errors import ApiError
from backend.core.schemas import AppSettings, GenerateDraftRequest, ImageInputRef, SkillItem


class PromptBuilderTests(unittest.TestCase):
    def test_preview_orders_skills_and_keeps_one_tone(self):
        from backend.core.prompt_builder import build_prompt

        skills = [
            SkillItem(id="relaxed", name="宽松语调", category="tone", priority=30),
            SkillItem(id="formal", name="正式语调", category="tone", priority=20),
            SkillItem(id="faithful", name="数据保真", category="fidelity", priority=10),
            SkillItem(id="later", name="仅用于润色", category="formatting", stage=["refine"]),
        ]
        request = GenerateDraftRequest(title="光电效应", skill_ids=[s.id for s in skills])
        layers, estimate = build_prompt(request, skills, [], [])

        self.assertEqual(len(layers), 5)
        self.assertIn("LabReportDraft", layers[0].content)
        skill_prompt = layers[2].content
        self.assertLess(skill_prompt.index("数据保真"), skill_prompt.index("正式语调"))
        self.assertNotIn("宽松语调", skill_prompt)
        self.assertNotIn("仅用于润色", skill_prompt)
        self.assertGreater(estimate, 0)

    def test_preview_estimates_images_and_includes_selected_context(self):
        from backend.core.prompt_builder import build_prompt

        request = GenerateDraftRequest(
            title="光电效应",
            context_ids=["ctx_1"],
            images=[{"img_id": "img_7", "file_path": "untrusted", "note": "仪器读数"}],
        )
        context = {
            "context_id": "ctx_1",
            "filename": "指导书.txt",
            "extract_mode": "summary",
            "text": "实验目的与光电效应原理",
        }
        with TemporaryDirectory() as temp:
            image_path = Path(temp) / "image.png"
            Image.new("RGB", (1800, 900)).save(image_path)
            layers, estimate = build_prompt(request, [], [context], [image_path])
        _, text_only_estimate = build_prompt(request.model_copy(update={"images": []}), [], [context], [])

        self.assertIn("实验目的与光电效应原理", layers[3].content)
        self.assertIn("严禁将指导书预期现象冒充本次实测结果", layers[3].content)
        self.assertIn("img_7", layers[4].content)
        self.assertIn("仪器读数", layers[4].content)
        self.assertGreater(estimate, text_only_estimate + 100)

    def test_explicit_empty_skills_disables_builtin_defaults(self):
        from backend.core.prompt_builder import build_prompt

        skill = SkillItem(
            id="default", name="内置默认技能", category="fidelity", default_enabled=True, readonly=True
        )
        default_layers, _ = build_prompt(GenerateDraftRequest(title="测试"), [skill], [], [])
        empty_layers, _ = build_prompt(GenerateDraftRequest(title="测试", skill_ids=[]), [skill], [], [])

        self.assertIn(skill.name, default_layers[2].content)
        self.assertNotIn(skill.name, empty_layers[2].content)

    def test_builtin_formula_skill_keeps_only_plain_units_and_precision_when_disabled(self):
        from backend.core.prompt_builder import build_prompt

        skill = SkillItem(
            id="stem-symbol-unit",
            name="理工科符号与公式规范",
            category="formatting",
            readonly=True,
            raw_markdown="行内符号用 $...$，变量斜体，数值与单位间保留空格，3～4 位有效数字。",
        )
        request = GenerateDraftRequest(
            title="实验", skill_ids=[skill.id], generation_options={"include_formulas": False}
        )
        layers, _ = build_prompt(request, [skill], [], [])
        self.assertIn("有效数字", layers[2].content)
        self.assertIn("单位", layers[2].content)
        self.assertNotIn("$", layers[2].content)


class VlmClientTests(unittest.TestCase):
    def setUp(self):
        self.settings = AppSettings(api_key="fixture-test-key")
        self.request = GenerateDraftRequest(
            title="光电效应",
            generation_options={
                "extract_image_data_to_table": False,
                "auto_generate_tables": False,
                "include_formulas": False,
                "allow_subheadings": False,
            },
        )

    def generate(self, result, images=(), finish_reason="stop"):
        from backend.core.prompt_builder import build_prompt
        from backend.core.vlm_client import generate_draft

        layers, _ = build_prompt(self.request, [], [], list(images))
        with patch("backend.core.vlm_client.OpenAI") as sdk:
            client = sdk.return_value.__enter__.return_value
            client.chat.completions.create.return_value = SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason=finish_reason,
                        message=SimpleNamespace(content=json.dumps(result), refusal=None),
                    )
                ]
            )
            draft = generate_draft(self.settings, self.request, layers, list(images))
            return draft, client.chat.completions.create.call_args.kwargs

    def test_sends_compressed_jpeg_with_system_priority_and_uses_request_metadata(self):
        self.request.images = [ImageInputRef(img_id="img_7", file_path="ignored", note="仪器读数")]
        with TemporaryDirectory() as temp:
            path = Path(temp) / "large.png"
            Image.new("RGBA", (2000, 1000), (255, 0, 0, 100)).save(path)
            draft, request_payload = self.generate({"draft_id": "model-picked", "title": "改过的标题"}, [path])

        self.assertEqual(draft.title, "光电效应")
        self.assertNotEqual(draft.draft_id, "model-picked")
        self.assertFalse(draft.generation_options.include_formulas)
        system, user = request_payload["messages"]
        self.assertEqual(system["role"], "system")
        self.assertIn("LabReportDraft", system["content"])
        self.assertIn("include_formulas", system["content"])
        self.assertEqual(user["role"], "user")
        image_part = next(part for part in user["content"] if part["type"] == "image_url")
        prefix, data = image_part["image_url"]["url"].split(",", 1)
        self.assertEqual(prefix, "data:image/jpeg;base64")
        with Image.open(BytesIO(base64.b64decode(data))) as encoded:
            self.assertEqual(encoded.format, "JPEG")
            self.assertEqual(encoded.size, (1600, 800))

    def test_rejects_structures_disabled_by_the_request(self):
        for section in [
            {"content": "### 自创小标题"},
            {"content": "**自创小标题**"},
            {"content": r"根据公式 \(U=IR\) 计算"},
            {"content": "U=IR"},
            {"content": "A | B\n--- | ---\n1 | 2"},
            {"tables": [{"table_id": "tbl_1", "caption": "实测数据", "source": "image_extracted"}]},
            {"tables": [{"table_id": "tbl_1", "caption": "工况对比", "source": "ai_generated"}]},
        ]:
            with self.subTest(section=section), self.assertRaises(ApiError):
                self.generate({"draft_id": "draft_1", "title": "测试", "principle": section})

    def test_rejects_unknown_figure_refs(self):
        response = {
            "draft_id": "draft_1",
            "title": "测试",
            "steps": [
                {
                    "step_id": "step_1",
                    "step_title": "观察仪器",
                    "description": "记录仪器读数。",
                    "figures": [{"img_id": "img_missing", "caption": "仪器读数"}],
                }
            ],
        }
        with self.assertRaises(ApiError):
            self.generate(response)

    def test_rejects_duplicate_figure_refs_across_steps(self):
        self.request.images = [ImageInputRef(img_id="img_7", file_path="ignored")]
        figure = {"img_id": "img_7", "caption": "仪器读数"}
        steps = [
            {"step_id": f"step_{number}", "step_title": "观察仪器", "description": "记录读数。", "figures": [figure]}
            for number in (1, 2)
        ]
        with TemporaryDirectory() as temp:
            path = Path(temp) / "input.jpeg"
            Image.new("RGB", (8, 8)).save(path)
            with self.assertRaises(ApiError) as failure:
                self.generate({"draft_id": "draft_1", "title": "测试", "steps": steps}, [path])
        self.assertEqual(failure.exception.detail["reason"], "duplicate_image_reference")

    def test_allows_the_structures_enabled_by_the_request(self):
        self.request.generation_options.auto_generate_tables = True
        self.request.generation_options.include_formulas = True
        self.request.generation_options.allow_subheadings = True
        content = "### 定量关系\n由 $U=IR$ 得出。"
        table = {
            "table_id": "tbl_1",
            "caption": "工况对照",
            "source": "ai_generated",
            "headers": ["电压", "电流"],
            "rows": [["3.0 V", "10 mA"]],
        }
        draft, _ = self.generate(
            {"draft_id": "draft_1", "title": "实验", "principle": {"content": content, "tables": [table]}}
        )
        self.assertEqual(draft.principle.content, content)
        self.assertEqual(draft.principle.tables[0].rows, [["3.0 V", "10 mA"]])

    def test_rejects_other_heading_levels_when_subheadings_are_enabled(self):
        self.request.generation_options.allow_subheadings = True
        with self.assertRaises(ApiError) as failure:
            self.generate({"draft_id": "draft_1", "title": "测试", "principle": {"content": "#### 四级标题"}})
        self.assertEqual(failure.exception.detail["reason"], "unsupported_heading")

    def test_rejects_truncated_completions(self):
        with self.assertRaises(ApiError):
            self.generate({"draft_id": "draft_1", "title": "测试"}, finish_reason="length")

    def test_rejects_unknown_keys_in_nested_model_output(self):
        response = {"draft_id": "draft_1", "title": "测试", "principle": {"content": "观察", "unexpected": 1}}
        with self.assertRaises(ApiError) as failure:
            self.generate(response)
        self.assertEqual(failure.exception.detail["reason"], "unexpected_draft_field")
