import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend.core.errors import ApiError
from backend.core.schemas import AppSettings, RefineSectionRequest, SkillItem


class SectionRefinerTests(unittest.TestCase):
    def setUp(self):
        self.settings = AppSettings(api_key="fixture-test-key", vision_model="vision-model", refine_model="section-model")
        self.req = RefineSectionRequest(
            section_key="data_analysis",
            original_text="输入电压为 3.00 V，输出电压为 1.20 V。",
            context_summary="指导书给出的理论电压是 5.00 V。",
            instruction="压缩句子。",
        )
        sdk = self.enterContext(patch("backend.core.vlm_client.OpenAI"))
        self.complete = sdk.return_value.__enter__.return_value.chat.completions.create

    def refine(self, payload, skills=(), *, finish_reason="stop"):
        from backend.core.section_refiner import refine_section

        self.complete.return_value = SimpleNamespace(choices=[SimpleNamespace(
            finish_reason=finish_reason, message=SimpleNamespace(content=json.dumps(payload), refusal=None),
        )])
        return refine_section(self.settings, self.req, list(skills))

    def test_refine_sends_text_to_configured_model_with_skill_precedence(self):
        self.req.skill_ids = ["formal", "casual", "fidelity", "draft-only", "fidelity"]
        skills = [
            SkillItem(id="formal", name="学术语调", category="tone", priority=20),
            SkillItem(id="casual", name="随意语调", category="tone", priority=30),
            SkillItem(id="fidelity", name="实测保真", category="fidelity", priority=10, stage=["refine"]),
            SkillItem(id="draft-only", name="只用于生成", category="formatting", stage=["generate"]),
        ]
        self.req.generation_options.include_formulas = False
        self.req.generation_options.allow_subheadings = False
        revised_text = "实测输入、输出电压分别为 3.00 V 和 1.20 V。"
        result = self.refine({"section_key": "data_analysis", "revised_text": revised_text}, skills)

        self.assertEqual(result.model_dump(), {
            "section_key": "data_analysis", "revised_text": revised_text, "extracted_tables": [],
        })
        request = self.complete.call_args.kwargs
        self.assertEqual(request["model"], "section-model")
        self.assertEqual(request["response_format"], {"type": "json_object"})
        system, user = request["messages"]
        self.assertEqual(system["role"], "system")
        self.assertIn("RefineSectionResponse", system["content"])
        self.assertIn("include_formulas = false", system["content"])
        self.assertIn("allow_subheadings = false", system["content"])
        self.assertEqual(user["role"], "user")
        body = user["content"]
        self.assertLess(body.index("实测保真"), body.index("学术语调"))
        self.assertEqual(body.count("实测保真"), 1)
        self.assertNotIn("随意语调", body)
        self.assertNotIn("只用于生成", body)
        self.assertIn(self.req.original_text, body)
        self.assertIn(self.req.context_summary, body)
        self.assertIn(self.req.instruction, body)

    def test_refine_rejects_structures_incompatible_with_text_only_input_and_options(self):
        self.req.generation_options.include_formulas = False
        self.req.generation_options.allow_subheadings = False
        for text, reason in [
            ("### 测量结果", "unsupported_heading"),
            ("**测量结果**", "unsupported_heading"),
            ("输入电压为 $3.00\\,\\mathrm{V}$。", "formulas_disabled"),
            ("| A | B |\n| --- | --- |\n| 3.00 | 1.20 |", "inline_table"),
            ("| A | B |\n| 3.00 | 1.20 |", "inline_table"),
            ("> | A | B |\n> | --- | --- |\n> | 3.00 | 1.20 |", "inline_table"),
        ]:
            with self.subTest(text=text), self.assertRaises(ApiError) as failure:
                self.refine({"section_key": "data_analysis", "revised_text": text})
            self.assertEqual(failure.exception.detail["reason"], reason)

        for source in ("image_extracted", "ai_generated"):
            with self.subTest(source=source), self.assertRaises(ApiError) as failure:
                self.refine({
                    "section_key": "data_analysis", "revised_text": self.req.original_text,
                    "extracted_tables": [{"table_id": "tbl_1", "caption": "测量结果", "source": source}],
                })
            self.assertEqual(failure.exception.detail["reason"], f"{source}_table_disallowed")

    def test_refine_can_move_source_numbers_to_a_structured_table_when_enabled(self):
        self.req.generation_options.auto_generate_tables = True
        self.req.generation_options.allow_subheadings = True
        result = self.refine({
            "section_key": "data_analysis",
            "revised_text": "### 测量结果\n实测电压列于表 1。",
            "extracted_tables": [{
                "table_id": "tbl_1", "caption": "表 1 实测电压", "source": "ai_generated",
                "headers": ["输入电压", "输出电压"], "rows": [["3.00 V", "1.20 V"]],
            }],
        })
        self.assertEqual(result.extracted_tables[0].rows, [["3.00 V", "1.20 V"]])

    def test_refine_rejects_source_value_changes_drops_and_new_measurements(self):
        for revised in (
            "输入电压为 3.01 V，输出电压为 1.20 V。",
            "输出电压为 1.20 V。",
            "输入电压为 3.0 V，输出电压为 1.20 V。",
            "输入电压为 3.00 V，输出电压为 1.20 V，又测得 5.00 V。",
        ):
            with self.subTest(revised=revised), self.assertRaises(ApiError) as failure:
                self.refine({"section_key": "data_analysis", "revised_text": revised})
            self.assertEqual(failure.exception.detail["reason"], "source_numbers_changed")

    def test_refine_rejects_new_measurements_in_table_cells(self):
        self.req.generation_options.auto_generate_tables = True
        with self.assertRaises(ApiError) as failure:
            self.refine({
                "section_key": "data_analysis", "revised_text": self.req.original_text,
                "extracted_tables": [{
                    "table_id": "tbl_1", "caption": "电压读数", "source": "ai_generated",
                    "headers": ["实测电压"], "rows": [["9 V"]],
                }],
            })
        self.assertEqual(failure.exception.detail["reason"], "source_numbers_changed")

    def test_refine_can_convert_formula_exponents_and_preserve_inline_readings(self):
        self.req.original_text = "量程内读数为 $-3.00\\,\\mathrm{V}$。功率正比于 $U^{2}$。"
        self.req.generation_options.include_formulas = False
        revised = "1. 量程内读数为 −3.00 V。\n2. 功率与电压的平方成正比。"
        self.assertEqual(
            self.refine({"section_key": "data_analysis", "revised_text": revised}).revised_text,
            revised,
        )
        with self.assertRaises(ApiError) as failure:
            self.refine({"section_key": "data_analysis", "revised_text": "功率与电压的平方成正比。"})
        self.assertEqual(failure.exception.detail["reason"], "source_numbers_changed")

    def test_refine_preserves_scientific_notation_exponents(self):
        self.req.original_text = r"测得电流为 $2.50\times 10^{-3}\,\mathrm{A}$。"
        self.req.generation_options.include_formulas = False
        revised = "1、实测电流为 2.50e-3 A。"
        self.assertEqual(
            self.refine({"section_key": "data_analysis", "revised_text": revised}).revised_text,
            revised,
        )
        with self.assertRaises(ApiError) as failure:
            self.refine({"section_key": "data_analysis", "revised_text": "实测电流为 2.50e-2 A。"})
        self.assertEqual(failure.exception.detail["reason"], "source_numbers_changed")

    def test_refine_rejects_malformed_or_mismatched_response(self):
        valid = {"section_key": "data_analysis", "revised_text": self.req.original_text}
        for payload in (
            valid | {"section_key": "principle"},
            valid | {"title": "无权修改"},
            valid | {"revised_text": " \n"},
            valid | {"extracted_tables": [{"table_id": "tbl_1", "caption": "缺少来源"}]},
        ):
            with self.subTest(payload=payload), self.assertRaises(ApiError) as failure:
                self.refine(payload)
            self.assertEqual(failure.exception.status_code, 502)
        with self.assertRaises(ApiError) as failure:
            self.refine(valid, finish_reason="length")
        self.assertEqual(failure.exception.detail["reason"], "incomplete_completion")

    def test_refine_requires_a_configured_model(self):
        self.settings.refine_model = " "
        with self.assertRaises(ApiError) as failure:
            self.refine({})
        self.assertEqual(failure.exception.status_code, 503)
        self.complete.assert_not_called()

    def test_refine_rejects_missing_selected_skill(self):
        self.req.skill_ids = ["missing"]
        with self.assertRaises(ApiError) as failure:
            self.refine({})
        self.assertEqual(failure.exception.code, "SKILL_NOT_FOUND")
        self.complete.assert_not_called()
