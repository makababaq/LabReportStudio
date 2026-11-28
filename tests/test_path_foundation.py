import logging
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.main import create_app


class PathFoundationTests(unittest.TestCase):
    def test_data_root_config_and_rotating_log_are_initialized(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            data = root / "data"
            app = create_app(data_dir=data)
            self.assertEqual(app.state.paths.config_file, data / "config.json")
            with TestClient(app):
                self.assertTrue((data / "config.json").is_file())
                logger = logging.getLogger()
                handler, = [handle for handle in logger.handlers
                            if getattr(handle, "baseFilename", "") == str(data / "logs" / "app.log")]
                self.assertEqual((handler.maxBytes, handler.backupCount, handler.encoding), (5 * 1024 * 1024, 3, "utf-8"))
                logging.getLogger("backend.path_test").warning("路径与日志验收")
                self.assertIn("路径与日志验收", (data / "logs" / "app.log").read_text(encoding="utf-8"))
                self.assertTrue((data / "drafts" / "temp").is_dir())
            self.assertNotIn(handler, logger.handlers)

    def test_frozen_data_root_defaults_to_executable_and_honors_override(self):
        from backend.core.paths import resolve_data_root

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            executable = root / "portable" / "studio.exe"
            with patch("sys.frozen", True, create=True), patch("sys.executable", str(executable)), \
                    patch.dict(os.environ, {"LABREPORT_DATA_DIR": ""}):
                self.assertEqual(resolve_data_root(), executable.parent / "data")
                with patch.dict(os.environ, {"LABREPORT_DATA_DIR": str(root / "override")}):
                    self.assertEqual(resolve_data_root(), root / "override")

    def test_legacy_settings_omission_retains_output_path_and_bad_path_preserves_config(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            app = create_app(data_dir=root / "data")
            with TestClient(app) as client:
                old_payload = client.get("/api/settings").json()
                old_payload.pop("custom_output_dir")
                destination = root / "成稿"
                saved = client.post("/api/config", json={**old_payload, "custom_output_dir": str(destination)})
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertTrue(destination.is_dir())
                response = client.put("/api/settings", json=old_payload)
                self.assertEqual(response.json()["custom_output_dir"], str(destination))
                previous = app.state.paths.config_file.read_bytes()
                for bad in ("../../example", str(app.state.paths.guides / "protected")):
                    rejected = client.put("/api/config", json={**old_payload, "custom_output_dir": bad})
                    self.assertEqual(rejected.status_code, 422, rejected.text)
                self.assertEqual(app.state.paths.config_file.read_bytes(), previous)
                self.assertFalse((app.state.paths.guides / "protected").exists())

    def test_static_preserves_public_media_while_protecting_private_files_and_aliases(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            data = root / "data"
            app = create_app(data_dir=data)
            with TestClient(app) as client:
                public = data / "drafts" / "uploads"
                (public / "fixture.png").write_bytes(b"public media")
                self.assertEqual(client.get("/static/drafts/uploads/fixture.png").content, b"public media")
                for url in ("/static/config.json", "/static/logs/app.log", "/static/drafts/local.json"):
                    self.assertEqual(client.get(url).status_code, 404)
                os.link(app.state.paths.config_file, public / "alias.png")
                self.assertEqual(client.get("/static/drafts/uploads/alias.png").status_code, 404)
