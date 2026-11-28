import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from httpx import Client, MockTransport, Request, Response
from openai import OpenAI

from backend.core.model_routing import provider_sdk_key, supports_vision_model
from backend.core.schemas import ProviderConfig
from backend.core.system_tools import API_KEY_MASK
from backend.core.vlm_client import create_provider_completion, strip_reasoning_content
from backend.main import create_app


class ProviderProbeTests(unittest.TestCase):
    endpoint = "https://deepseek.fixture.invalid/v1"

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.config = root / "config.json"
        self.config.write_text(json.dumps({
            "providers": [{"id": "deepseek", "name": "DeepSeek", "base_url": self.endpoint,
                           "api_key": "only-fixture", "models": ["deepseek-chat", "deepseek-reasoner"]}],
            "routing": {"vision": {"provider_id": "deepseek", "model": "deepseek-chat"}},
        }), encoding="utf-8")
        self.client = self.enterContext(TestClient(create_app(root / "data", self.config)))
        self.payload = {"provider_id": "deepseek", "base_url": self.endpoint, "model": "deepseek-reasoner",
                        "api_key": API_KEY_MASK, "requires_api_key": True}

    def test_ping_uses_the_saved_token_without_saving_candidate_settings(self):
        before = self.config.read_bytes()
        with patch("backend.api.providers.OpenAI") as sdk:
            create = sdk.return_value.__enter__.return_value.chat.completions.create
            create.return_value = SimpleNamespace(choices=[SimpleNamespace()])
            result = self.client.post("/api/settings/providers/test", json=self.payload)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertTrue(result.json()["ok"])
            self.assertNotIn("only-fixture", result.text)
            self.assertEqual(sdk.call_args.kwargs["api_key"], "only-fixture")
            self.assertEqual(sdk.call_args.kwargs["base_url"], self.endpoint)
            create.assert_called_once_with(
                model="deepseek-reasoner", messages=[{"role": "user", "content": "ping"}], max_tokens=16,
            )
        self.assertEqual(self.config.read_bytes(), before)

    def test_masked_token_cannot_be_forwarded_to_another_origin(self):
        with patch("backend.api.providers.OpenAI") as sdk:
            result = self.client.post("/api/settings/providers/test", json={
                **self.payload, "base_url": "https://another.fixture.invalid/v1",
            })
            self.assertFalse(result.json()["ok"])
            sdk.assert_not_called()
        self.assertNotIn("only-fixture", result.text)

    def test_models_results_are_deduplicated_and_failed_fetch_keeps_the_saved_list(self):
        with patch("backend.api.providers.Client") as transport:
            get = transport.return_value.__enter__.return_value.get
            request = Request("GET", f"{self.endpoint}/models")
            get.side_effect = [
                Response(200, json={"data": [{"id": "model-x"}, {"id": "model-x"}, {"id": "model-y"}]}, request=request),
                Response(401, json={"error": "credential text must not surface"}, request=request),
            ]
            discovered = self.client.post("/api/settings/providers/models", json=self.payload)
            self.assertEqual(discovered.json(), {"models": ["model-x", "model-y"]})
            fallback = self.client.post("/api/settings/providers/models", json=self.payload)
            self.assertEqual(fallback.json(), {"models": ["deepseek-chat", "deepseek-reasoner"]})
            get.assert_called_with(f"{self.endpoint}/models", headers={"Authorization": "Bearer only-fixture"})

    def test_reasoning_tags_inside_executable_string_literals_are_not_scratchpads(self):
        text = '<think>private "notes" <think>inner</think> more</think><code>print("<think>literal</think>")</code>'
        self.assertEqual(strip_reasoning_content(text), '<code>print("<think>literal</think>")</code>')
        self.assertEqual(strip_reasoning_content("<think>incomplete private thoughts"), "")

    def test_no_key_provider_sends_no_authorization_header(self):
        def respond(request: Request) -> Response:
            self.assertNotIn("Authorization", request.headers)
            return Response(200, json={"choices": [{"message": {"role": "assistant", "content": "pong"}}]})

        with Client(transport=MockTransport(respond)) as transport:
            with OpenAI(base_url="http://127.0.0.1:11434/v1", http_client=transport,
                        api_key=provider_sdk_key("")) as client:
                reply = create_provider_completion(client, model="qwen2.5:14b", messages=[
                    {"role": "user", "content": "ping"},
                ], omit_auth=True)
        self.assertEqual(reply.choices[0].message.content, "pong")

    def test_text_only_deepseek_model_is_rejected_even_with_wildcard_vision_allowlist(self):
        provider = ProviderConfig(id="custom", name="Fixture", base_url=self.endpoint,
                                  supports_vision_models=["*"])
        self.assertFalse(supports_vision_model(provider, "deepseek-ai/DeepSeek-R1"))
        self.assertTrue(supports_vision_model(provider, "deepseek-ai/deepseek-vl2"))
