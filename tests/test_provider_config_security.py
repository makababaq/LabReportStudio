import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from backend.core.errors import ApiError
from backend.core.system_tools import API_KEY_MASK, resolve_provider_token
from backend.main import create_app


class ProviderConfigSecurityTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.config_file = directory / "config.json"
        self.config_file.write_text(json.dumps({
            "providers": [
                {"id": "one", "name": "One", "base_url": "https://one.fixture.invalid/v1", "api_key": "fixture-one"},
                {"id": "two", "name": "Two", "base_url": "https://one.fixture.invalid/other", "api_key": "fixture-two"},
            ],
            "routing": {
                "vision": {"provider_id": "one", "model": "first"},
                "text": {"provider_id": "two", "model": "second"},
            },
        }), encoding="utf-8")
        self.client = self.enterContext(TestClient(create_app(directory / "data", self.config_file)))

    def test_key_mask_is_scoped_to_its_provider_and_original_origin(self):
        original = self.config_file.read_bytes()
        response = self.client.get("/api/config")
        self.assertEqual(response.status_code, 200)
        providers = response.json()["providers"]
        saved = next(entry for entry in providers if entry["id"] == "one")
        self.assertEqual(saved["api_key"], API_KEY_MASK)
        self.assertNotIn("fixture-one", response.text)
        saved["base_url"] = "https://different.fixture.invalid/v1"
        rejected = self.client.put("/api/config", json={"providers": providers})
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertEqual(self.config_file.read_bytes(), original)
        with self.assertRaises(ApiError):
            resolve_provider_token(self.config_file, "unknown", "https://one.fixture.invalid/v1", API_KEY_MASK)
        with self.assertRaises(ApiError):
            resolve_provider_token(self.config_file, None, "https://one.fixture.invalid/v1", API_KEY_MASK)
        self.assertEqual(
            resolve_provider_token(self.config_file, "one", "https://one.fixture.invalid/v1/", "***"),
            "fixture-one",
        )

    def test_single_role_update_retains_other_role_assignments(self):
        response = self.client.put("/api/config", json={"routing": {"code": {"provider_id": "two", "model": "code"}}})
        self.assertEqual(response.status_code, 200, response.text)
        targets = response.json()["routing"]
        self.assertEqual(targets["vision"], {"provider_id": "one", "model": "first"})
        self.assertEqual(targets["text"], {"provider_id": "two", "model": "second"})
        self.assertEqual(targets["code"], {"provider_id": "two", "model": "code"})
