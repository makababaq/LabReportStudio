import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from docx import Document
from fastapi.testclient import TestClient

from backend.core.schemas import AppSettings
from backend.main import create_app


class CodeAssetTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.data = root / "data"
        config = root / "config.json"
        config.write_text(AppSettings(api_key="fixture-fixture").model_dump_json(), encoding="utf-8")
        self.client = self.enterContext(TestClient(create_app(self.data, config)))

    def test_gbk_upload_keeps_raw_bytes_and_verbatim_generation_overrides_models(self):
        source = "// 实验板中文注释\r\n" + "\t// 前二十行\r\n" * 19 + "#define GBK_LAST_LINE 0x90\r\n"
        raw = source.encode("gbk")
        response = self.client.post("/api/upload/code", files={"files": ("main.c", raw, "text/plain")})
        self.assertEqual(response.status_code, 200, response.text)
        asset = response.json()[0]
        self.assertEqual(asset["line_count"], 21)
        self.assertEqual(asset["language"], "c")
        self.assertEqual(asset["raw_code"], source)
        self.assertEqual(set(asset), {"code_id", "filename", "language", "line_count", "raw_code"})
        source_file = self.data / "drafts" / "codes" / asset["code_id"] / "source.bin"
        self.assertEqual(source_file.read_bytes(), raw)
        self.assertEqual(self.client.get(f"/static/drafts/codes/{asset['code_id']}/source.bin").content, raw)
        request = {"title": "消抖实验", "code_assets": [{**asset, "raw_code": "被改写的客户端内容"}]}
        dry_run = self.client.post("/api/draft/generate", json={**request, "dry_run": True})
        self.assertEqual(dry_run.status_code, 200, dry_run.text)
        prompt = "\n".join(layer["content"] for layer in dry_run.json()["assembled_prompt_layers"])
        self.assertIn("实验板中文注释", prompt)
        self.assertNotIn("GBK_LAST_LINE", prompt)
        self.assertNotIn("被改写", prompt)
        answer = {"draft_id": "draft", "title": "消抖实验", "data_analysis": {"code_blocks": [
            {"code_id": asset["code_id"], "title": "主程序", "code": "模型重写的内容", "source_mode": "verbatim"},
        ]}}
        with patch("backend.core.vlm_client.request_json_completion", return_value=answer):
            result = self.client.post("/api/draft/generate", json=request)
        self.assertEqual(result.status_code, 200, result.text)
        block = result.json()["draft"]["data_analysis"]["code_blocks"][0]
        self.assertEqual(block["code"], source)
        self.assertEqual(block["code"].encode("gbk"), raw)
        self.assertEqual(block["filename"], "main.c")

    def test_planned_code_ids_are_from_assets_and_locked(self):
        request = {"title": "消抖实验", "code_assets": [self.pasted("code_paste", "int read_key(void) { return 7; }\n")]}
        plan = {"outline": [{"section_id": "task", "title": "读取输入", "assigned_code_ids": ["code_paste"]}]}
        with patch("backend.core.guide_planner.request_json_completion", return_value=plan):
            projected = self.client.post("/api/draft/plan-outline", json=request)
        self.assertEqual(projected.status_code, 200, projected.text)
        self.assertEqual(projected.json()["outline"][0]["assigned_code_ids"], ["code_paste"])
        request.update(mode="guide_planned", outline=projected.json()["outline"])
        answer = {"planned_sections": [{"section_id": "task", "content": "读取输入电平。记录消抖结果。"}]}
        with patch("backend.core.guide_planner.request_json_completion", return_value=answer):
            generated = self.client.post("/api/draft/generate", json=request)
        self.assertEqual(generated.status_code, 200, generated.text)
        self.assertEqual(generated.json()["draft"]["planned_sections"][0]["code_blocks"][0]["code_id"], "code_paste")
        answer["planned_sections"][0]["code_blocks"] = [{"code_id": "foreign", "code": "", "source_mode": "verbatim"}]
        with patch("backend.core.guide_planner.request_json_completion", return_value=answer):
            invalid = self.client.post("/api/draft/generate", json=request)
        self.assertEqual(invalid.status_code, 502, invalid.text)

    def test_fenced_prose_and_unsolicited_manual_code_are_rejected(self):
        for content in [{"content": "代码如下：\n```c\nx = 1;\n```"}, {
            "code_blocks": [{"code_id": "code_unknown", "code": "int x = 1;", "source_mode": "manual"}],
        }]:
            answer = {"draft_id": "draft", "title": "任务", "principle": content}
            with patch("backend.core.vlm_client.request_json_completion", return_value=answer):
                result = self.client.post("/api/draft/generate", json={"title": "任务"})
            self.assertEqual(result.status_code, 502, result.text)

    def test_explicit_authoring_requires_the_switch_and_ai_source_mode(self):
        answer = {"draft_id": "draft", "title": "任务", "principle": {"code_blocks": [
            {"code_id": "code_example", "code": "# [待补充: 实验 CSV 路径]\nfilename = input('CSV path: ')\n", "source_mode": "ai_generated"},
        ]}}
        request = {"title": "任务", "custom_instruction": "编写读取数据的 Python 脚本"}
        options = {"allow_ai_write_code": True, "preferred_code_language": "Python"}
        for payload in (request, {"title": "任务", "generation_options": options}):
            with self.subTest(payload=payload), patch("backend.core.vlm_client.request_json_completion", return_value=answer):
                denied = self.client.post("/api/draft/generate", json=payload)
                self.assertEqual(denied.status_code, 502, denied.text)
        request["generation_options"] = options
        with patch("backend.core.vlm_client.request_json_completion", return_value=answer):
            result = self.client.post("/api/draft/generate", json=request)
        self.assertEqual(result.status_code, 200, result.text)
        block = result.json()["draft"]["principle"]["code_blocks"][0]
        self.assertEqual((block["source_mode"], block["language"]), ("ai_generated", "Python"))
        answer["principle"]["code_blocks"][0]["source_mode"] = "manual"
        with patch("backend.core.vlm_client.request_json_completion", return_value=answer):
            denied = self.client.post("/api/draft/generate", json=request)
        self.assertEqual(denied.status_code, 502, denied.text)

    def test_existing_source_wins_in_a_matching_code_slot(self):
        template_id = self.word_template("d", [
            {"slot_id": "results", "label": "观测结果"},
            {"slot_id": "core", "label": "核心代码"},
            {"slot_id": "denied", "label": "程序清单", "allow_code": False},
        ])
        request = {"title": "读取 GPIO", "template_id": template_id,
                   "generation_options": {"allow_ai_write_code": True, "preferred_code_language": "C51"}}
        candidate = {"code_id": "authored_gpio", "code": "int read_gpio(void) { return 0; }", "source_mode": "ai_generated"}
        answer = {"slots": [{"slot_id": "core", "code_blocks": [candidate]}]}
        with patch("backend.core.vlm_client.request_json_completion", return_value=answer):
            valid = self.client.post("/api/draft/generate", json=request)
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(valid.json()["draft"]["slots"][1]["code_blocks"][0]["source_mode"], "ai_generated")
        for slot_id in ("results", "denied"):
            with self.subTest(slot_id=slot_id), patch("backend.core.vlm_client.request_json_completion",
                                                    return_value={"slots": [{"slot_id": slot_id, "code_blocks": [candidate]}]}):
                denied = self.client.post("/api/draft/generate", json=request)
                self.assertEqual(denied.status_code, 502, denied.text)
        source = {**self.pasted("code_real", "int read_gpio(void) { return P1_0; }"), "note": "用于核心代码"}
        request["code_assets"] = [source]
        wrong_slot = {"slot_id": "results", "code_blocks": [{"code_id": "code_real", "code": "替换过的内容"}]}
        for model_slots in (answer["slots"], [wrong_slot, *answer["slots"]]):
            with self.subTest(model_slots=model_slots), patch("backend.core.vlm_client.request_json_completion", return_value={"slots": model_slots}):
                generated = self.client.post("/api/draft/generate", json=request)
                self.assertEqual(generated.status_code, 200, generated.text)
                results, core, _ = generated.json()["draft"]["slots"]
                self.assertEqual(results["code_blocks"], [])
                restored, = core["code_blocks"]
                self.assertEqual((restored["source_mode"], restored["code"]), ("verbatim", source["raw_code"]))

    def test_confirmed_guide_requirement_controls_authoring_without_disturbing_uploads(self):
        request = {"title": "GPIO 实验", "mode": "guide_planned", "generation_options": {"allow_ai_write_code": True},
                   "code_assets": [self.pasted("code_locked", "void init(void) { setup(); }")], "outline": [
                       {"section_id": "init", "title": "编写初始化程序", "assigned_code_ids": ["code_locked"]},
                       {"section_id": "plot", "title": "绘图", "requirement_summary": "使用 MATLAB 实现实验曲线绘图"},
                   ]}
        reserved = {"code_id": "new_init", "code": "int unrelated(void) { return 0; }", "source_mode": "ai_generated"}
        generated = {"code_id": "new_plot", "code": "data = readmatrix(input('CSV path: ', 's'));\nplot(data);", "source_mode": "ai_generated", "language": "matlab"}
        answer = {"planned_sections": [
            {"section_id": "init", "content": "运行初始化。记录初始化状态。", "code_blocks": [reserved]},
            {"section_id": "plot", "content": "读取实验数据。绘制实验曲线。", "code_blocks": [generated]},
        ]}
        with patch("backend.core.guide_planner.request_json_completion", return_value=answer):
            valid = self.client.post("/api/draft/generate", json=request)
            self.assertEqual(valid.status_code, 200, valid.text)
            init, plot = valid.json()["draft"]["planned_sections"]
            self.assertEqual([block["code_id"] for block in init["code_blocks"]], ["code_locked"])
            self.assertEqual([block["code_id"] for block in plot["code_blocks"]], ["new_plot"])
            request["outline"][1]["requirement_summary"] = "使用 MATLAB 绘图并记录图表"
            denied = self.client.post("/api/draft/generate", json=request)
            self.assertEqual(denied.status_code, 502, denied.text)

    def test_excerpt_allows_removal_and_comments_but_blocks_address_changes(self):
        source = "void debug(void) { printf(\"debug\"); }\nint load_addr(void) { return 0x4004; }\n"
        request = {"title": "读取寄存器", "code_assets": [self.pasted("code_extract", source, "excerpt")]}
        excerpt = "// 读取原始寄存器\nint load_addr(void) { return 0x4004; }"
        for code, status in [(excerpt, 200), (excerpt.replace("0x4004", "0x4008"), 502)]:
            with self.subTest(code=code):
                answer = {"draft_id": "draft", "title": "读取寄存器", "steps": [{
                    "step_id": "step_1", "step_title": "读取", "description": "读取寄存器。",
                    "code_blocks": [{"code_id": "code_extract", "source_mode": "excerpt", "code": code}],
                }]}
                with patch("backend.core.vlm_client.request_json_completion", return_value=answer):
                    generated = self.client.post("/api/draft/generate", json=request)
                self.assertEqual(generated.status_code, status, generated.text)
                if status == 200:
                    self.assertEqual(generated.json()["draft"]["steps"][0]["code_blocks"][0]["code"], excerpt)

    def test_slot_policy_persists_and_allows_short_code_only_content(self):
        template_id = self.word_template("a", [{"slot_id": name, "label": name} for name in ("result", "source")])
        folder = self.data / "templates" / "custom" / template_id
        endpoint = f"/api/templates/{template_id}/slots"
        changes = {"slots_schema": [{"slot_id": "result", "allow_code": False}, {"slot_id": "source", "code_only_hint": True}]}
        saved = self.client.put(endpoint, json=changes)
        self.assertEqual(saved.status_code, 200, saved.text)
        first, second = json.loads((folder / "slots_schema.json").read_bytes())
        self.assertFalse(first["allow_code"])
        self.assertTrue(second["code_only_hint"])
        asset = self.pasted("code_slot", "int main(void) { return 0; }")
        request = {"title": "源码记录", "template_id": template_id, "code_assets": [{**asset, "assigned_target_id": "result"}]}
        denied = self.client.post("/api/draft/generate", json={**request, "dry_run": True})
        self.assertEqual(denied.status_code, 422, denied.text)
        request["code_assets"][0]["assigned_target_id"] = "source"
        for content, status in [("", 200), ("代码见下。补充另一段。", 502)]:
            with self.subTest(content=content):
                reply = {"slots": [{"slot_id": "source", "content": content}]}
                with patch("backend.core.vlm_client.request_json_completion", return_value=reply):
                    result = self.client.post("/api/draft/generate", json=request)
                self.assertEqual(result.status_code, status, result.text)
                if status == 200:
                    source = result.json()["draft"]["slots"][1]
                    self.assertEqual(source["code_blocks"][0]["code"], asset["raw_code"])
                    self.assertEqual(source["content"], "")

    def test_custom_latex_slot_accepts_code_policy_updates(self):
        template_id = "custom_" + "b" * 32
        folder = self.data / "templates" / "custom" / template_id
        folder.mkdir()
        (folder / "template.json").write_text(json.dumps({
            "id": template_id, "name": "LaTeX 源码模板", "engine": "latex", "mode": "template_slots", "readonly": False,
        }), encoding="utf-8")
        tex = "\\documentclass{ctexart}\n\\begin{document}\n\\end{document}"
        for filename in ("source.tex", "template.tex.j2"):
            (folder / filename).write_text(tex, encoding="utf-8")
        (folder / "slots_schema.json").write_text(json.dumps([{
            "slot_id": "code_slot", "label": "代码", "slot_type": "latex_anchor", "locator": "SOURCE", "accepts_images": False,
        }]), encoding="utf-8")
        response = self.client.put(f"/api/templates/{template_id}/slots", json={"slots_schema": [{
            "slot_id": "code_slot", "allow_code": True, "code_only_hint": True,
        }]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["slots_schema"][0]["code_only_hint"])

    def word_template(self, char, slots):
        template_id = "custom_" + char * 32
        folder = self.data / "templates" / "custom" / template_id
        folder.mkdir()
        template = Document()
        for filename in ("template.docx", "source.docx"):
            template.save(folder / filename)
        (folder / "template.json").write_text(json.dumps({
            "id": template_id, "name": "源码记录模版", "engine": "docx", "mode": "template_slots", "readonly": False,
        }), encoding="utf-8")
        specs = [{"slot_type": "table_cell", "locator": f"T0_R{index}_C1", "accepts_images": False, **slot}
                 for index, slot in enumerate(slots)]
        (folder / "slots_schema.json").write_text(json.dumps(specs), encoding="utf-8")
        return template_id

    @staticmethod
    def pasted(code_id, source, mode="verbatim"):
        return {"code_id": code_id, "filename": "main.c", "raw_code": source, "language": "c", "insert_mode": mode}
