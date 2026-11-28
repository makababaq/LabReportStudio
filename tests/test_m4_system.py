import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.core.system_tools import find_pandoc, find_xelatex
from backend.core.schemas import AppSettings, EnvToolStatus
from backend.core.storage import load_settings
from backend.main import create_app


MASK = "••••••••"


class MilestoneFourSystemTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = root / "data"
        self.config = root / "config.json"
        self.enterContext(patch("backend.core.storage.PROJECT_DIR", root))
        self.enterContext(patch.dict("os.environ", {
            "OPENAI_API_KEY": "", "LABREPORT_API_BASE_URL": "",
            "LABREPORT_VISION_MODEL": "", "LABREPORT_REFINE_MODEL": "",
        }))
        self.client = self.enterContext(TestClient(create_app(self.data, self.config)))

    def test_settings_round_trip_masks_keeps_and_clears_the_saved_key(self):
        original = self.client.get("/api/settings")
        self.assertEqual(original.status_code, 200)
        self.assertEqual(original.json(), AppSettings().model_dump())
        saved = self.client.put("/api/settings", json={
            **original.json(), "api_key": "fixture-local-key", "default_cover_meta": {"student_name": "示例学生"},
        })
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["api_key"], MASK)
        self.assertEqual(load_settings(self.config).api_key, "fixture-local-key")
        retained = self.client.put("/api/settings", json={**saved.json(), "vision_model": "example-vision"})
        self.assertEqual(retained.json()["api_key"], MASK)
        self.assertEqual(load_settings(self.config).api_key, "fixture-local-key")
        self.assertEqual(retained.json()["default_cover_meta"]["student_name"], "示例学生")
        cleared = self.client.put("/api/settings", json={**saved.json(), "api_key": ""})
        self.assertEqual(cleared.json()["api_key"], "")
        self.assertEqual(load_settings(self.config).api_key, "")

    def test_environment_overrides_are_effective_and_are_not_saved(self):
        self.config.write_text(AppSettings(api_key="fixture-local-key", vision_model="disk-model").model_dump_json(), encoding="utf-8")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "fixture-env-key", "LABREPORT_VISION_MODEL": "env-model"}):
            response = self.client.get("/api/settings")
            self.assertEqual(response.json()["api_key"], MASK)
            self.assertEqual(response.json()["vision_model"], "env-model")
            updated = self.client.put("/api/settings", json=response.json())
            self.assertEqual(updated.status_code, 200, updated.text)
            self.assertEqual(updated.json()["vision_model"], "env-model")
            self.assertEqual(load_settings(self.config).api_key, "fixture-env-key")
            cleared = self.client.put("/api/settings", json={**response.json(), "api_key": ""})
            self.assertEqual(cleared.json()["api_key"], MASK)
        disk = load_settings(self.config)
        self.assertEqual(disk.vision_model, "disk-model")
        self.assertEqual(disk.api_key, "")

    def test_masked_key_cannot_be_saved_for_or_tested_against_a_new_origin(self):
        self.config.write_text(AppSettings(api_key="fixture-local-key").model_dump_json(), encoding="utf-8")
        payload = {**AppSettings().model_dump(), "api_key": MASK, "base_url": "https://other.test/v1"}
        for request in (self.client.put, self.client.post):
            route = "/api/settings" if request == self.client.put else "/api/settings/test"
            response = request(route, json=payload)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(response.json()["code"], "SETTINGS_KEY_REENTRY_REQUIRED")
        self.assertEqual(load_settings(self.config).base_url, AppSettings().base_url)

    def test_connectivity_uses_models_list_and_never_saves_candidate_settings(self):
        def provider(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url), "https://provider.test/v1/models")
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-candidate-key")
            return httpx.Response(200, json={"object": "list", "data": [{"id": "sample"}]})

        outbound = httpx.Client(transport=httpx.MockTransport(provider))
        with patch("backend.core.system_tools.Client", return_value=outbound):
            response = self.client.post("/api/settings/test", json={
                "base_url": "https://provider.test/v1/", "api_key": "fixture-candidate-key",
            })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(response.json()), {"ok", "detail", "install_hint"})
        self.assertTrue(response.json()["ok"])
        self.assertEqual(load_settings(self.config), AppSettings())

    def test_connectivity_rejects_provider_errors_without_echoing_credentials(self):
        outbound = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(
            401, text="fixture-candidate-key echoed by the provider",
        )))
        with patch("backend.core.system_tools.Client", return_value=outbound):
            response = self.client.post("/api/settings/test", json={"api_key": "fixture-candidate-key"})
        self.assertEqual(response.status_code, 502, response.text)
        self.assertEqual(response.json()["detail"], {"status": 401})
        self.assertNotIn("fixture-candidate-key", response.text)

    def test_environment_check_reports_libreoffice_independently(self):
        with patch("backend.core.doc_converter._registered_com_engines", return_value=()), \
             patch("backend.core.doc_com_engine.doc_native_status", return_value=EnvToolStatus(ok=False, detail="未检测到本地 Word/WPS COM。")), \
             patch("backend.core.doc_converter.find_soffice", return_value="C:/LibreOffice/program/soffice.exe"), \
             patch("backend.core.system_tools.find_office_editors", return_value=(None, "C:/WPS/wps.exe")), \
             patch("backend.core.system_tools.find_soffice", return_value="C:/LibreOffice/program/soffice.exe"), \
             patch("backend.core.system_tools.find_xelatex", return_value=None), \
             patch("backend.core.system_tools.find_pandoc", return_value=None):
            response = self.client.get("/api/env/check")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(response.json()), {"word", "xelatex", "pandoc", "doc_converter", "doc_native_com", "libreoffice_fallback"})
        self.assertFalse(response.json()["doc_native_com"]["ok"])
        self.assertTrue(response.json()["libreoffice_fallback"]["ok"])
        self.assertTrue(response.json()["doc_converter"]["ok"])
        self.assertIn("LibreOffice", response.json()["doc_converter"]["detail"])
        word = response.json()["word"]
        self.assertTrue(word["ok"])
        self.assertIn("WPS", word["detail"])
        self.assertIn("LibreOffice", word["detail"])
        self.assertIn("PDF", word["detail"])
        self.assertFalse(response.json()["xelatex"]["ok"])

    @unittest.skipUnless(os.name == "nt", "Uses native Windows executable lookup")
    def test_windows_detection_uses_profile_fallback_when_appdata_is_redirected(self):
        profile = self.data.parent / "profile"
        local = profile / "AppData" / "Local"
        xelatex = local / "Programs/MiKTeX/miktex/bin/x64/xelatex.exe"
        pandoc = local / "Pandoc/pandoc.exe"
        for executable in (xelatex, pandoc):
            executable.parent.mkdir(parents=True)
            executable.touch()
        with patch("pathlib.Path.home", return_value=profile), \
             patch("backend.core.system_tools._windows_user_path", return_value=None, create=True), \
             patch.dict("os.environ", {"PATH": "", "LOCALAPPDATA": str(self.data / "redirected")}):
            self.assertEqual(find_xelatex(), str(xelatex))
            self.assertEqual(find_pandoc(), str(pandoc))

    def test_open_restricts_files_and_folders_to_outputs(self):
        outputs = self.data / "outputs"
        folder = outputs / "报告目录"
        folder.mkdir()
        report = folder / "实验 报告.pdf"
        report.touch()
        legacy_report = folder / "实验 报告.doc"
        legacy_report.touch()
        executable = folder / "program.exe"
        executable.touch()
        outside = self.data / "outside.pdf"
        outside.touch()
        with patch("backend.core.system_tools.launch_output") as launch:
            for target, action in ((report, "open_file"), (legacy_report, "open_file"), (folder, "reveal_in_folder")):
                result = self.client.post("/api/system/open", json={"path": str(target), "action": action})
                self.assertEqual(result.json(), {"ok": True})
                launch.assert_called_with(target.resolve(), action)
            for target in (outside, executable):
                result = self.client.post("/api/system/open", json={"path": str(target)})
                self.assertEqual(result.status_code, 403, result.text)
            self.assertEqual(launch.call_count, 3)

    def test_open_rejects_a_directory_link_to_an_external_path(self):
        outside = self.data / "external"
        outside.mkdir()
        (outside / "report.pdf").touch()
        link = self.data / "outputs" / "linked"
        if os.name == "nt":
            from _winapi import CreateJunction

            CreateJunction(str(outside), str(link))
        else:
            link.symlink_to(outside, target_is_directory=True)
        with patch("backend.core.system_tools.launch_output") as launch:
            response = self.client.post("/api/system/open", json={"path": str(link / "report.pdf")})
        self.assertEqual(response.status_code, 403, response.text)
        launch.assert_not_called()
