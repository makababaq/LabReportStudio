import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pymupdf
from fastapi.testclient import TestClient
from openai import BadRequestError
from PIL import Image

from backend.main import create_app


class RefineChatTests(unittest.TestCase):
    route = "/api/draft/refine/chat"

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.config = root / "config.json"
        self.enterContext(patch("backend.core.storage.PROJECT_DIR", root))
        self.enterContext(patch.dict("os.environ", {
            "OPENAI_API_KEY": "", "LABREPORT_API_BASE_URL": "",
            "LABREPORT_VISION_MODEL": "", "LABREPORT_REFINE_MODEL": "",
        }))
        self.write_config(vision_model="existing-vision", refine_model="existing-refine")
        self.client = self.enterContext(TestClient(create_app(root / "data", self.config)))
        sdk = self.enterContext(patch("backend.core.vlm_client.OpenAI"))
        self.complete = sdk.return_value.__enter__.return_value.chat.completions.create
        self.payload = {
            "target_id": "step_1", "target_label": "步骤一", "scope": "selection",
            "original_text": "电压为 3.00 V",
            "current_candidate_text": "手动注明：电压实测为 3.00 V",
            "surrounding_context": "在常温下，电压为 3.00 V，重复测量后现象一致。",
            "messages": [
                {"role": "user", "content": "补充实测语气。"},
                {"role": "assistant", "content": "区分理论值与测量值。"},
                {"role": "user", "content": "更简明一点。"},
            ],
            "skill_ids": ["strict-data-fidelity"],
            "generation_options": {"include_formulas": False, "allow_subheadings": False},
        }

    def write_config(self, **fields):
        self.config.write_text(json.dumps({"api_key": "fixture-only", **fields}), encoding="utf-8")

    def completion(self, revised_text="实测电压为 3.00 V", *, fenced=False):
        content = json.dumps({"assistant_reply": "改为简明的测量表述。", "revised_text": revised_text}, ensure_ascii=False)
        if fenced:
            content = f"```json\n{content}\n```"
        self.raw_completion(content)

    def raw_completion(self, content, *, finish_reason="stop"):
        self.complete.return_value = SimpleNamespace(choices=[SimpleNamespace(
            finish_reason=finish_reason, message=SimpleNamespace(content=content, refusal=None),
        )])

    def code_request(self, **fields):
        return {
            **self.payload,
            "scope": "block",
            "target_type": "code",
            "language": "c",
            "original_text": "",
            "current_candidate_text": "",
            "generation_options": {"allow_ai_write_code": True, "include_formulas": False, "allow_subheadings": False},
            "messages": [{"role": "user", "content": "按指导书任务写完整脚本"}],
            **fields,
        }

    def test_code_authoring_preserves_reg51_and_quoted_literals_with_guide_context(self):
        self.write_config(vlm_model="main-writing", light_model="light-refine")
        with pymupdf.open() as guide:
            guide.new_page().insert_text((72, 72), "UNSELECTED_GUIDE_PAGE")
            guide.new_page().insert_text((72, 72), "SELECTED_GUIDE_PAGE: write a C51 serial-output routine.")
            guide_pdf = guide.tobytes()
        pdf_response = self.client.post("/api/guides/upload", files={"file": ("C51.pdf", guide_pdf)})
        self.assertEqual(pdf_response.status_code, 200, pdf_response.text)
        image = BytesIO()
        Image.new("RGB", (300, 120), "white").save(image, "PNG")
        image_response = self.client.post("/api/guides/upload", files={"file": ("C51-diagram.png", image.getvalue())})
        self.assertEqual(image_response.status_code, 200, image_response.text)
        reference = self.client.post("/api/context/parse", files={"file": ("参考.txt", b"REFERENCE_SERIAL_UART")})
        self.assertEqual(reference.status_code, 200, reference.text)

        code = ('#include <reg51.h>\nstatic const char banner[] = "UART ready\\n</code>";\n'
                'void main(void) {\n    SBUF = banner[0];\n}')
        self.raw_completion(f"<reply>按指导书输出串口提示。</reply>\n<code>\n{code}\n</code>")
        response = self.client.post(self.route, json=self.code_request(
            draft_id="draft_reg51",
            guides=[{"guide_id": pdf_response.json()["guide_id"], "selected_pages": [2]},
                    {"guide_id": image_response.json()["guide_id"], "selected_pages": [1]}],
            context_ids=[reference.json()["context_id"]],
            section_context="实验一 > 串口发送任务，已有结果：观察发送寄存器。",
        ))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["revised_text"].rstrip("\r\n"), code)
        self.assertEqual(response.json()["model_used"], "main-writing")
        call = self.complete.call_args.kwargs
        self.assertGreaterEqual(call.get("max_tokens", call.get("max_completion_tokens", 0)), 4096)
        self.assertNotEqual(call.get("response_format"), {"type": "json_object"})
        serialized = json.dumps(call["messages"], ensure_ascii=False)
        self.assertIn("SELECTED_GUIDE_PAGE: write a C51", serialized)
        self.assertNotIn("UNSELECTED_GUIDE_PAGE", serialized)
        self.assertIn("data:image/jpeg;base64,", serialized)
        self.assertIn("REFERENCE_SERIAL_UART", serialized)
        self.assertIn("实验一 > 串口发送任务", serialized)

    def test_code_chat_fallbacks_and_clarification(self):
        code = '#include <reg51.h>\nvoid main(void) {\n    char c = "UART"[0];\n    SBUF = c;\n}'
        reply = "可继续确认晶振频率。"
        for raw in (
            f"<reply>{reply}</reply>\n<code>\n```c\n{code}\n```\n</code>",
            json.dumps({"assistant_reply": reply, "revised_text": code}, ensure_ascii=False),
            f"{reply}\n```c\n{code}\n```\n请使用 Keil 编译。",
            f"<reply>{reply}</reply>\n<code></code>",
        ):
            with self.subTest(raw=raw):
                self.raw_completion(raw)
                response = self.client.post(self.route, json=self.code_request())
                self.assertEqual(response.status_code, 200, response.text)
                answer = response.json()
                self.assertIn(reply, answer["assistant_reply"])
                self.assertEqual(answer["revised_text"].rstrip("\r\n"), "" if "<code></code>" in raw else code)

    def test_code_chat_returns_actionable_upstream_failures(self):
        cases = [
            ("invalid-provider-output " * 22, "stop", "解析"),
            ("", "stop", "空"),
            ("<reply>代码</reply>\n<code>\n" + "#include <reg51.h>\n" * 22, "length", "截断"),
        ]
        for raw, finish_reason, expected in cases:
            with self.subTest(finish_reason=finish_reason, expected=expected):
                self.raw_completion(raw, finish_reason=finish_reason)
                response = self.client.post(self.route, json=self.code_request())
                self.assertEqual(response.status_code, 502, response.text)
                failure = response.json()
                self.assertEqual(set(failure), {"code", "message", "detail"})
                self.assertIn(expected, failure["message"])
                self.assertTrue(failure["detail"]["reason"])
                if raw:
                    self.assertEqual(failure["detail"]["raw_excerpt"], raw[:200])

    def test_code_chat_retries_only_the_explicit_token_parameter_mismatch(self):
        self.raw_completion("<reply>请确认开发板型号。</reply>\n<code></code>")
        reason = "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."
        reply = httpx.Response(400, request=httpx.Request("POST", "https://fixture.invalid/v1/chat/completions"))
        self.complete.side_effect = [
            BadRequestError(reason, response=reply, body={"message": reason, "param": "max_tokens"}),
            self.complete.return_value,
        ]
        response = self.client.post(self.route, json=self.code_request())
        self.assertEqual(response.status_code, 200, response.text)
        initial, retry = [call.kwargs for call in self.complete.call_args_list]
        self.assertGreaterEqual(initial["max_tokens"], 4096)
        self.assertGreaterEqual(retry["max_completion_tokens"], 4096)
        self.assertNotIn("max_tokens", retry)

    def test_code_chat_does_not_apply_report_filters_to_python_literals(self):
        code = (
            '# Python comment\nreport = """### 标题\n| 参数 | 数值 |\n| --- | --- |\n$$x=1$$\n'
            '```text\nexample\n```\n"""\nprint(report)'
        )
        self.raw_completion(f"<reply>生成包含 Markdown 样例的源码。</reply>\n<code>\n{code}\n</code>")
        response = self.client.post(self.route, json=self.code_request(language="python"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["revised_text"].rstrip("\r\n"), code)

    def test_empty_experiment_summary_uses_three_sibling_results(self):
        with pymupdf.open() as guide:
            guide.new_page().insert_text((72, 72), "UNSELECTED_SUMMARY_GUIDE")
            guide.new_page().insert_text((72, 72), "SELECTED_KEIL_GUIDE: use the simulator to check the accumulator.")
            guide_pdf = guide.tobytes()
        guide = self.client.post("/api/guides/upload", files={"file": ("Keil实验.pdf", guide_pdf)})
        reference = self.client.post("/api/context/parse", files={"file": ("仿真参考.txt", b"KEIL_REFERENCE 9.90 V expected")})
        self.assertEqual(guide.status_code, 200, guide.text)
        self.assertEqual(reference.status_code, 200, reference.text)
        evidence = (
            "实验一 > 二、实验内容（程序）：在 Keil 仿真器中逐项检查三个子程序。\n"
            "实验一 > 三、实验结果\n"
            "题1 加法：累加器得到 12，图注：加法仿真。\n"
            "题2 数据传送：目标地址收到 34，图注：传送仿真。\n"
            "题3 循环：逐次减计数后退出，图注：循环结束画面。"
        )
        request = {
            **self.payload, "target_id": "exp1_summary", "target_label": "实验一 > 四、实验小结",
            "target_type": "text", "scope": "block", "original_text": "", "current_candidate_text": " ",
            "section_context": evidence,
            "guides": [{"guide_id": guide.json()["guide_id"], "selected_pages": [2]}],
            "context_ids": [reference.json()["context_id"]],
            "messages": [{"role": "user", "content": "写一下实验一小结"}],
        }
        expected = "在 Keil 中逐项验证了加法、数据传送和循环三个子程序。加法结果为 12，传送后的目标值为 34，循环在计数减完后退出。"
        self.completion(expected)
        response = self.client.post(self.route, json=request)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["revised_text"], expected)
        messages = self.complete.call_args.kwargs["messages"]
        self.assertIn("起草", messages[0]["content"])
        serialized = json.dumps(messages, ensure_ascii=False)
        for marker in ("本实验已有记录", "加法仿真", "传送仿真", "循环结束画面", "SELECTED_KEIL_GUIDE", "KEIL_REFERENCE"):
            self.assertIn(marker, serialized)
        self.assertNotIn("UNSELECTED_SUMMARY_GUIDE", serialized)
        self.completion(expected.replace("为 34", "为 9.90"))
        unsupported = self.client.post(self.route, json=request)
        self.assertEqual(unsupported.status_code, 502, unsupported.text)

    def test_fenced_response_and_selection_history_preserve_edited_baseline(self):
        self.write_config(light_model="chat-model", refine_model="existing-refine", vlm_model="main-model")
        self.completion(fenced=True)
        response = self.client.post(self.route, json=self.payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(response.json()), {"assistant_reply", "revised_text", "model_used", "estimated_tokens"})
        self.assertEqual(response.json()["revised_text"], "实测电压为 3.00 V")
        self.assertEqual(response.json()["model_used"], "chat-model")
        self.assertGreater(response.json()["estimated_tokens"], 0)
        call = self.complete.call_args.kwargs
        self.assertEqual(call["model"], "chat-model")
        self.assertEqual(call["response_format"], {"type": "json_object"})
        system, *messages = call["messages"]
        self.assertEqual(system["role"], "system")
        self.assertIn("include_formulas = false", system["content"])
        self.assertIn("allow_subheadings = false", system["content"])
        self.assertIn("strict-data-fidelity", system["content"])
        self.assertEqual(messages[:-1], self.payload["messages"][:-1])
        self.assertEqual(messages[-1]["role"], "user")
        final_instruction = json.loads(messages[-1]["content"])
        for key in ("original_text", "current_candidate_text", "surrounding_context", "scope"):
            self.assertEqual(final_instruction[key], self.payload[key])
        self.assertEqual(final_instruction["instruction"], self.payload["messages"][-1]["content"])

    def test_model_fallback_legacy_compatibility_and_settings_roundtrip(self):
        self.completion()
        for config, model in [
            ({"light_model": " ", "refine_model": "existing-refine", "vlm_model": "main-model"}, "main-model"),
            ({"vlm_model": "main-model"}, "main-model"),
            ({"refine_model": "existing-refine", "vlm_model": "main-model"}, "main-model"),
            ({"vision_model": "existing-vision", "refine_model": "existing-refine"}, "existing-refine"),
            ({"vision_model": "existing-vision", "refine_model": ""}, "existing-vision"),
        ]:
            with self.subTest(config=config):
                self.write_config(**config)
                response = self.client.post(self.route, json=self.payload)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["model_used"], model)

        self.write_config(light_model="chat-model", vlm_model="main-model", refine_model="existing-refine")
        settings = self.client.get("/api/settings").json()
        self.assertNotIn("light_model", settings)
        self.assertEqual(settings["refine_model"], "existing-refine")
        response = self.client.put("/api/settings", json=settings)
        self.assertEqual(response.status_code, 200, response.text)
        document = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(document["light_model"], "chat-model")
        self.assertEqual(document["vlm_model"], "main-model")

        self.complete.return_value.choices[0].message.content = json.dumps({
            "section_key": "objective", "revised_text": "电压为 3.00 V",
        })
        legacy = self.client.post("/api/draft/refine", json={"section_key": "objective", "original_text": "电压为 3.00 V"})
        self.assertEqual(legacy.status_code, 200, legacy.text)
        self.assertEqual(set(legacy.json()), {"section_key", "revised_text", "extracted_tables"})
        self.assertEqual(self.complete.call_args.kwargs["model"], "existing-refine")

    def test_rejects_wrong_history_or_blank_instruction_before_provider_call(self):
        for messages in ([], [{"role": "assistant", "content": "已修改"}], [{"role": "user", "content": "  "}]):
            with self.subTest(messages=messages):
                response = self.client.post(self.route, json={**self.payload, "messages": messages})
                self.assertEqual(response.status_code, 422, response.text)
        self.complete.assert_not_called()

    def test_layer_two_and_plain_output_guards(self):
        invalid = (
            ("实测电压为 $$U=3.00$$ V", "formulas_disabled"),
            ("### 电压\n实测为 3.00 V", "unsupported_heading"),
            ("|指标|读数|\n|---|---|\n|电压|3.00 V|", "inline_table"),
            ("好的，以下是修改内容：实测电压为 3.00 V", "unwanted_revised_text_wrapper"),
            ("```text\n实测电压为 3.00 V\n```", "unwanted_revised_text_wrapper"),
            ("“实测电压为 3.00 V”", "unwanted_revised_text_wrapper"),
        )
        payload = {**self.payload, "scope": "block", "messages": [{"role": "user", "content": "写得专业一点，加公式"}]}
        for text, reason in invalid:
            with self.subTest(reason=reason):
                self.completion(text)
                response = self.client.post(self.route, json=payload)
                self.assertEqual(response.status_code, 502, response.text)
                self.assertEqual(response.json()["detail"]["reason"], reason)

    def test_retains_measured_value_including_explicit_candidate_corrections(self):
        edited = {**self.payload, "current_candidate_text": "校准后实测电压为 3.05 V"}
        for text, status in [("实测电压经校准后为 3.05 V", 200), ("实测电压经校准后为 3.03 V", 502)]:
            with self.subTest(status=status):
                self.completion(text)
                response = self.client.post(self.route, json=edited)
                self.assertEqual(response.status_code, status, response.text)

    def test_respects_candidate_text_cleared_by_the_user(self):
        edited = {**self.payload, "current_candidate_text": ""}
        self.completion("")
        response = self.client.post(self.route, json=edited)
        self.assertEqual(response.status_code, 200, response.text)
        final_prompt = json.loads(self.complete.call_args.kwargs["messages"][-1]["content"])
        self.assertEqual(final_prompt["current_candidate_text"], "")
        self.assertEqual(final_prompt["original_text"], self.payload["original_text"])

    def test_code_turn_uses_current_candidate_and_returns_only_source(self):
        original = '#include <stdio.h>\nint main(void) {\n    P1 = 0x10;\n    printf("debug");\n    return 0;\n}\n'
        current = original.replace('0x10', '0x20')
        revised = current.replace('    printf("debug");\n', '    // 保留输出脚电平\n')
        payload = {**self.payload, "scope": "block", "target_type": "code", "language": "c",
                   "original_text": original, "current_candidate_text": current}
        for code, status, expected_source in [
            (revised, 200, revised),
            (revised.replace('0x20', '0x21'), 502, None),
            (f'```c\n{revised}```', 200, revised),
        ]:
            with self.subTest(status=status, code=code):
                self.completion(code, fenced=True)
                response = self.client.post(self.route, json=payload)
                self.assertEqual(response.status_code, status, response.text)
                if status == 200:
                    self.assertEqual(response.json()["revised_text"].rstrip("\r\n"), expected_source.rstrip("\r\n"))
                    system, *messages = self.complete.call_args.kwargs["messages"]
                    self.assertIn("寄存器", system["content"])
                    latest = json.loads(messages[-1]["content"])
                    self.assertEqual(latest["target_type"], "code")
                    self.assertEqual(latest["language"], "c")
                    self.assertEqual(latest["current_candidate_text"], current)
                else:
                    self.assertEqual(response.json()["detail"]["reason"], "source_code_changed")

    def test_empty_original_can_author_and_revise_using_main_or_configured_code_model(self):
        self.write_config(light_model="light-refine", vlm_model="main-writing")
        payload = {**self.payload, "original_text": "", "current_candidate_text": "", "scope": "block",
                   "target_type": "code", "generation_options": {"allow_ai_write_code": True, "preferred_code_language": "Python"}}
        first = '# [待补充: 实验数据 CSV 路径]\ndef read_data(path):\n    return path.read_text()\n'
        self.completion(first, fenced=True)
        response = self.client.post(self.route, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["model_used"], "main-writing")
        self.assertEqual(response.json()["revised_text"], first)
        call = self.complete.call_args.kwargs
        self.assertIn("[待补充:", call["messages"][0]["content"])
        self.assertIn("伪造", call["messages"][0]["content"])
        self.assertEqual(json.loads(call["messages"][-1]["content"])["preferred_code_language"], "Python")

        self.write_config(light_model="light-refine", vlm_model="main-writing", code_model="specialist-writing")
        revised = first.replace("path.read_text()", "path.read_text(encoding='utf-8').strip()")
        self.completion(revised)
        response = self.client.post(self.route, json={**payload, "current_candidate_text": first})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["model_used"], "specialist-writing")
        self.assertEqual(response.json()["revised_text"], revised)
        settings = self.client.get("/api/settings").json()
        saved = self.client.put("/api/settings", json=settings)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["code_model"], "specialist-writing")

    def test_empty_code_original_requires_opt_in_and_rejects_prose_or_naked_parameters(self):
        payload = {**self.payload, "original_text": "", "current_candidate_text": "", "scope": "block", "target_type": "code"}
        disabled = self.client.post(self.route, json=payload)
        self.assertEqual(disabled.status_code, 422, disabled.text)
        self.assertEqual(disabled.json()["code"], "AI_CODE_WRITING_DISABLED")
        self.complete.assert_not_called()

        payload["generation_options"] = {"allow_ai_write_code": True}
        for text in ("好的，代码如下：\nprint(1)", "运行结果如下：42",
                     'path = "[待补充: 文件路径]"\nprint(path)'):
            with self.subTest(text=text):
                self.completion(text)
                rejected = self.client.post(self.route, json=payload)
                self.assertEqual(rejected.status_code, 502, rejected.text)
