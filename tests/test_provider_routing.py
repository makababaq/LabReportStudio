import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from backend.core.model_routing import load_routed_settings
from backend.core.schemas import AppConfig, TemplateItem
from backend.main import create_app


DASHSCOPE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEEPSEEK = "https://api.deepseek.com"
PRESET_IDS = {"deepseek", "dashscope", "zhipu", "siliconflow", "openai", "gemini", "openrouter", "ollama", "custom"}


def provider_config():
    return {
        "providers": [
            {"id": "dashscope", "name": "阿里云百炼", "base_url": DASHSCOPE, "api_key": "fixture-vision-key",
             "models": ["qwen-vl-max"], "supports_vision_models": ["qwen-vl-max"]},
            {"id": "deepseek", "name": "DeepSeek", "base_url": DEEPSEEK, "api_key": "fixture-text-key",
             "models": ["deepseek-flash", "deepseek-v4-pro"], "supports_vision_models": ["deepseek-flash"]},
        ],
        "routing": {
            "vision": {"provider_id": "dashscope", "model": "qwen-vl-max"},
            "text": {"provider_id": "deepseek", "model": "deepseek-flash"},
            "code": {"provider_id": "deepseek", "model": "deepseek-v4-pro"},
        },
    }


class ProviderRoutingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.config = self.root / "config.json"
        self.enterContext(patch("backend.core.storage.PROJECT_DIR", self.root))
        self.enterContext(patch.dict("os.environ", {
            "OPENAI_API_KEY": "", "LABREPORT_API_BASE_URL": "",
            "LABREPORT_VISION_MODEL": "", "LABREPORT_REFINE_MODEL": "",
        }))

    def client_for(self, config):
        self.config.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        return self.enterContext(TestClient(create_app(self.root / "data", self.config)))

    def test_shipped_example_matches_nine_empty_presets(self):
        example = Path(__file__).resolve().parents[1] / "backend" / "config.example.json"
        documented = AppConfig.model_validate_json(example.read_bytes())
        defaults = AppConfig()
        self.assertEqual({provider.id for provider in documented.providers}, PRESET_IDS)
        self.assertEqual(documented.providers, defaults.providers)
        self.assertEqual(documented.routing, defaults.routing)
        self.assertTrue(all(provider.api_key == "" for provider in documented.providers))

    def test_existing_official_deepseek_preset_offers_flash_images_and_retains_saved_routes(self):
        config = provider_config()
        deepseek = config["providers"][1]
        deepseek.update(base_url=f"{DEEPSEEK}/v1", models=["deepseek-chat", "deepseek-reasoner", "custom-model"],
                        supports_vision_models=[])
        config["routing"]["text"]["model"] = "deepseek-chat"
        config["routing"]["vision"] = {"provider_id": "deepseek", "model": "deepseek-flash"}
        client = self.client_for(config)
        public = client.get("/api/config").json()
        preset = next(item for item in public["providers"] if item["id"] == "deepseek")
        self.assertEqual(preset["base_url"], DEEPSEEK)
        self.assertEqual(preset["models"], ["deepseek-flash", "deepseek-v4-pro", "custom-model"])
        self.assertEqual(preset["supports_vision_models"], ["deepseek-flash"])
        self.assertEqual(public["routing"], config["routing"])
        self.assertNotIn(deepseek["api_key"], preset["api_key"])

        png = BytesIO()
        Image.new("RGB", (32, 32), "#cadfef").save(png, "PNG")
        uploaded = client.post("/api/upload/image", files={"files": ("snapshot.png", png.getvalue())})
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        with patch("backend.core.vlm_client.OpenAI") as sdk:
            complete = sdk.return_value.__enter__.return_value.chat.completions.create
            complete.return_value = self.sdk_response({"outline": [{"section_id": "task", "title": "观察波形"}]})
            planned = client.post("/api/draft/plan-outline", json={"title": "电压测量", "images": uploaded.json()})
            self.assertEqual(planned.status_code, 200, planned.text)
            self.assertEqual(sdk.call_args.kwargs["base_url"], DEEPSEEK)
            self.assertEqual(sdk.call_args.kwargs["api_key"], "fixture-text-key")
            self.assertEqual(complete.call_args.kwargs["model"], "deepseek-flash")
            self.assertIn("image_url", json.dumps(complete.call_args.kwargs["messages"]))

    @staticmethod
    def sdk_response(content):
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        message = SimpleNamespace(content=content, refusal=None, reasoning_content="INTERNAL_REASONING_MARKER")
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])

    def test_legacy_migration_and_masked_pool_roundtrip(self):
        legacy = {
            "api_base": "https://gateway.fixture.invalid/compatible/v1",
            "api_key": "fixture-legacy-private",
            "vlm_model": "legacy-vision",
            "light_model": "legacy-light",
            "code_model": "legacy-code",
            "custom_output_dir": "",
        }
        client = self.client_for(legacy)
        migrated = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(migrated["api_base"], legacy["api_base"])
        self.assertEqual(migrated["api_key"], legacy["api_key"])
        self.assertEqual(migrated["vlm_model"], legacy["vlm_model"])
        active = migrated["routing"]
        self.assertEqual([active[role]["model"] for role in ("vision", "text", "code")],
                         ["legacy-vision", "legacy-light", "legacy-code"])
        saved_provider = next(provider for provider in migrated["providers"] if provider["id"] == active["vision"]["provider_id"])
        self.assertEqual(saved_provider["base_url"], legacy["api_base"])
        self.assertEqual(saved_provider["api_key"], legacy["api_key"])
        public = client.get("/api/config")
        self.assertEqual(public.status_code, 200, public.text)
        self.assertNotIn(legacy["api_key"], public.text)
        self.assertTrue(PRESET_IDS <= {provider["id"] for provider in public.json()["providers"]})
        roundtrip = client.put("/api/config", json=public.json())
        self.assertEqual(roundtrip.status_code, 200, roundtrip.text)
        document = json.loads(self.config.read_text(encoding="utf-8"))
        provider = next(item for item in document["providers"] if item["id"] == active["vision"]["provider_id"])
        self.assertEqual(provider["api_key"], legacy["api_key"])

    def test_saving_unrelated_settings_preserves_legacy_environment_credentials(self):
        self.enterContext(patch.dict("os.environ", {
            "OPENAI_API_KEY": "fixture-environment-key",
            "LABREPORT_API_BASE_URL": "https://env.fixture.invalid/v1",
            "LABREPORT_VISION_MODEL": "env-vision",
        }))
        client = self.client_for({})
        settings = client.get("/api/config").json()
        settings["custom_output_dir"] = str(self.root / "alternate-outputs")
        saved = client.put("/api/config", json=settings)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertTrue(json.loads(self.config.read_text(encoding="utf-8"))["legacy_routing"])
        runtime, _ = load_routed_settings(self.config, "vision")
        self.assertEqual(runtime.api_key, "fixture-environment-key")
        self.assertEqual(runtime.base_url, "https://env.fixture.invalid/v1")
        self.assertEqual(runtime.vision_model, "env-vision")
        self.assertNotIn(runtime.api_key, self.config.read_text(encoding="utf-8"))

    def test_mixed_routes_use_distinct_credentials_and_discard_reasoning(self):
        client = self.client_for(provider_config())
        png = BytesIO()
        Image.new("RGB", (32, 32), "#cadfef").save(png, "PNG")
        attachment = client.post("/api/upload/image", files={"files": ("measurement.png", png.getvalue())})
        self.assertEqual(attachment.status_code, 200, attachment.text)
        images = attachment.json()
        guide = client.post("/api/guides/upload", files={"file": ("guide-image.png", png.getvalue())})
        self.assertEqual(guide.status_code, 200, guide.text)
        chat = {
            "target_id": "objective", "target_label": "实验目的", "original_text": "实测电压为 2 V。",
            "current_candidate_text": "实测电压为 2 V。", "generation_options": {},
            "messages": [{"role": "user", "content": "精简文字"}],
        }
        code = 'print("measurement <think>literal</think>")'
        replies = [
            {"outline": [{"section_id": "task", "title": "记录电压"}]},
            {"draft_id": "fixture", "title": "电压测量", "objective": {"content": "记录电压。"}},
            {"section_key": "objective", "revised_text": "实测电压 2 V。"},
            '<think>INTERNAL_REASONING_MARKER</think>{"assistant_reply":"已精简。","revised_text":"实测电压 2 V。"}',
            f"<think>INTERNAL_REASONING_MARKER</think><reply>已整理。</reply><code>\n{code}\n</code>",
        ]
        requests = [
            ("/api/draft/plan-outline", {"title": "电压测量", "images": images}),
            ("/api/draft/generate", {"title": "电压测量", "images": images}),
            ("/api/draft/refine", {"section_key": "objective", "original_text": chat["original_text"]}),
            ("/api/draft/refine/chat", chat),
            ("/api/draft/refine/chat", {**chat, "target_type": "code", "language": "python",
                                       "original_text": "", "current_candidate_text": "",
                                       "guides": [{"guide_id": guide.json()["guide_id"], "selected_pages": [1]}],
                                       "generation_options": {"allow_ai_write_code": True}}),
        ]
        with patch("backend.core.vlm_client.OpenAI") as sdk:
            complete = sdk.return_value.__enter__.return_value.chat.completions.create
            complete.side_effect = [self.sdk_response(reply) for reply in replies]
            responses = []
            for route, body in requests:
                result = client.post(route, json=body)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertNotIn("INTERNAL_REASONING_MARKER", result.text)
                if body.get("target_type") != "code":
                    self.assertNotIn("<think>", result.text)
                responses.append(result.json())
            self.assertEqual([call.kwargs["base_url"] for call in sdk.call_args_list],
                             [DASHSCOPE, DASHSCOPE, DEEPSEEK, DEEPSEEK, DEEPSEEK])
            self.assertEqual([call.kwargs["api_key"] for call in sdk.call_args_list],
                             ["fixture-vision-key"] * 2 + ["fixture-text-key"] * 3)
            self.assertEqual([call.kwargs["model"] for call in complete.call_args_list],
                             ["qwen-vl-max", "qwen-vl-max", "deepseek-flash", "deepseek-flash", "deepseek-v4-pro"])
            self.assertNotIn("temperature", complete.call_args.kwargs)
            code_request = json.dumps(complete.call_args.kwargs["messages"], ensure_ascii=False)
            self.assertIn("guide-image.png", code_request)
            self.assertNotIn("image_url", code_request)
        self.assertEqual(responses[-1]["revised_text"].strip(), code)
        self.assertEqual(responses[-1]["model_used"], "deepseek-v4-pro")
        self.assertEqual(responses[-1]["provider_used"], "DeepSeek")

    def test_image_requests_reject_text_only_models_without_contacting_provider(self):
        config = provider_config()
        config["routing"]["vision"] = config["routing"]["code"]
        client = self.client_for(config)
        png = BytesIO()
        Image.new("RGB", (32, 32), "#cadfef").save(png, "PNG")
        uploaded = client.post("/api/upload/image", files={"files": ("snapshot.png", png.getvalue())})
        self.assertEqual(uploaded.status_code, 200, uploaded.text)
        with patch("backend.core.vlm_client.OpenAI") as sdk:
            for route in ("/api/draft/plan-outline", "/api/draft/generate"):
                response = client.post(route, json={"title": "识图", "images": uploaded.json()})
                self.assertIn(response.status_code, (400, 422), response.text)
                self.assertIn("图片", response.json()["message"])
            sdk.assert_not_called()

    def test_saved_masks_do_not_reuse_a_key_at_a_new_service(self):
        client = self.client_for(provider_config())
        public = client.get("/api/config")
        self.assertEqual(public.status_code, 200, public.text)
        self.assertNotIn("fixture-vision-key", public.text)
        self.assertNotIn("fixture-text-key", public.text)
        payload = public.json()
        vision = next(item for item in payload["providers"] if item["id"] == "dashscope")
        original_bytes = self.config.read_bytes()
        old_url = vision["base_url"]
        vision["base_url"] = "https://different.fixture.invalid/v1"
        rejected = client.put("/api/config", json=payload)
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(self.config.read_bytes(), original_bytes)
        vision["base_url"] = old_url
        next(item for item in payload["providers"] if item["id"] == "deepseek")["api_key"] = ""
        cleared = client.put("/api/config", json=payload)
        self.assertEqual(cleared.status_code, 200, cleared.text)
        keys = {item["id"]: item["api_key"] for item in json.loads(self.config.read_text(encoding="utf-8"))["providers"]}
        self.assertEqual(keys["dashscope"], "fixture-vision-key")
        self.assertEqual(keys["deepseek"], "")

    def test_code_without_assignment_follows_the_resolved_text_fallback(self):
        config = provider_config()
        config["routing"]["code"] = None
        config["providers"][1]["api_key"] = ""
        client = self.client_for(config)
        chat = {
            "target_id": "program", "target_label": "程序", "target_type": "code", "language": "python",
            "original_text": "", "current_candidate_text": "", "generation_options": {"allow_ai_write_code": True},
            "messages": [{"role": "user", "content": "编写一行输出程序"}],
        }
        with patch("backend.core.vlm_client.OpenAI") as sdk:
            complete = sdk.return_value.__enter__.return_value.chat.completions.create
            complete.return_value = self.sdk_response('<reply>已整理。</reply><code>print("fixture")</code>')
            result = client.post("/api/draft/refine/chat", json=chat)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["model_used"], "qwen-vl-max")
        self.assertEqual(sdk.call_args.kwargs["base_url"], DASHSCOPE)
        self.assertEqual(sdk.call_args.kwargs["api_key"], "fixture-vision-key")

    def test_summary_backfill_uses_the_text_provider_credentials(self):
        client = self.client_for(provider_config())
        template = TemplateItem.model_validate({
            "id": "custom_measurement", "name": "实验记录", "engine": "docx", "readonly": False,
            "mode": "template_slots",
            "slots_schema": [
                {"slot_id": "result", "label": "实验一 > 实验结果", "parent_heading": "实验一",
                 "slot_type": "after_paragraph", "locator": {"para_idx": 1}, "accepts_images": True, "slot_role": "result"},
                {"slot_id": "summary", "label": "实验一 > 实验小结", "parent_heading": "实验一",
                 "slot_type": "after_paragraph", "locator": {"para_idx": 2}, "accepts_images": False, "slot_role": "summary"},
            ],
        })
        summary = "使用示波器检查传输通道。观察到输出电压为 2 V。"
        with patch("backend.api.m1.find_template", return_value=template), patch("backend.core.vlm_client.OpenAI") as sdk:
            complete = sdk.return_value.__enter__.return_value.chat.completions.create
            complete.side_effect = [
                self.sdk_response({"slots": [{"slot_id": "result", "content": "在示波器上检查通道。读数为 2 V。"}]}),
                self.sdk_response({"slot_summaries": [{"slot_id": "summary", "content": summary}]}),
            ]
            reply = client.post("/api/draft/generate", json={"title": "通道测试", "template_id": template.id})
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.json()["draft"]["slots"][1]["content"], summary)
        self.assertEqual([call.kwargs["base_url"] for call in sdk.call_args_list], [DASHSCOPE, DEEPSEEK])
        self.assertEqual([call.kwargs["api_key"] for call in sdk.call_args_list], ["fixture-vision-key", "fixture-text-key"])
