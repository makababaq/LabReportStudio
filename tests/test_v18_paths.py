import os
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from PIL import Image

from backend.core.guide_parser import load_guide_pages
from backend.core.schemas import GuideSelection
from backend.main import create_app


class LocalStorageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.data = self.root / "data"
        self.config = self.data / "config.json"
        self.client = self.enterContext(TestClient(create_app(self.data, self.config)))

    def inventory(self):
        response = self.client.get("/api/settings/paths")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json(), {item["key"]: item for item in response.json()["items"]}

    def test_inventory_reports_actual_absolute_paths_and_sizes(self):
        assets = self.data / "templates" / "custom"
        (assets / "size-fixture.bin").write_bytes(b"123456789")
        snapshot, items = self.inventory()
        self.assertEqual(snapshot["default_output_dir"], str(self.data / "outputs"))
        self.assertEqual(Path(items["config_file"]["abs_path"]), self.config)
        self.assertEqual(items["config_file"]["size_bytes"], self.config.stat().st_size)
        self.assertEqual(items["config_file"]["file_count"], 1)
        self.assertTrue(items["config_file"]["is_file"])
        self.assertEqual(items["custom_templates"]["abs_path"], str(assets))
        self.assertEqual(items["custom_templates"]["size_bytes"], 9)
        self.assertEqual(items["custom_templates"]["file_count"], 1)
        self.assertTrue(items["builtin_assets"]["readonly"])
        for name in ("outputs", "custom_skills", "drafts", "guides_cache", "logs", "drafts_temp", "logs_old"):
            self.assertTrue(Path(items[name]["abs_path"]).is_absolute())
        self.assertTrue((self.data / "logs" / "app.log").exists())
        self.assertEqual(self.client.get("/static/config.json").status_code, 404)

    def test_open_accepts_then_only_resolves_whitelisted_keys(self):
        for key in ("../../Windows", str(self.config), "unknown"):
            with self.subTest(key=key):
                response = self.client.post("/api/settings/paths/open", json={"key": key})
                self.assertIn(response.status_code, (400, 422), response.text)

    def test_config_alias_checks_writability_and_legacy_update_retains_custom_output(self):
        settings = self.client.get("/api/config").json()
        chosen = self.root / "selected"
        saved = self.client.post("/api/config", json={**settings, "custom_output_dir": str(chosen)})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["custom_output_dir"], str(chosen))
        older_payload = {name: value for name, value in saved.json().items() if name != "custom_output_dir"}
        legacy = self.client.put("/api/settings", json=older_payload)
        self.assertEqual(legacy.status_code, 200, legacy.text)
        self.assertEqual(legacy.json()["custom_output_dir"], str(chosen))
        saved_bytes = self.config.read_bytes()
        for forbidden in ("relative/path", str(self.config), str(self.data / "drafts" / "temp" / "export")):
            with self.subTest(forbidden=forbidden):
                result = self.client.put("/api/config", json={**settings, "custom_output_dir": forbidden})
                self.assertEqual(result.status_code, 422, result.text)
                self.assertEqual(self.config.read_bytes(), saved_bytes)

    def test_custom_output_directory_keeps_download_and_system_open_after_reset(self):
        output = self.root / "成稿 目录"
        settings = self.client.get("/api/settings").json()
        self.assertEqual(settings["custom_output_dir"], "")
        saved = self.client.put("/api/settings", json={**settings, "custom_output_dir": str(output)})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["custom_output_dir"], str(output))
        draft = {"draft_id": "draft_output", "title": "路径验收", "objective": {"content": "保留已导出文件。"}}
        self.assertEqual(self.client.put("/api/drafts/draft_output", json=draft).status_code, 200)
        response = self.client.post("/api/export", json={
            "draft_id": "draft_output", "template_id": "builtin_docx_table", "formats": ["docx"], "draft": draft,
        })
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["files"][0]
        file = Path(result["path"])
        self.assertEqual(file.parent.parent, output)
        download = urlsplit(result["download_url"]).path
        self.assertEqual(self.client.get(download).content, file.read_bytes())
        self.assertEqual(self.client.get("/api/drafts").json()[0]["formats"], ["docx"])
        reset = self.client.put("/api/settings", json={**settings, "custom_output_dir": ""})
        self.assertEqual(reset.status_code, 200, reset.text)
        self.assertEqual(self.client.get(download).content, file.read_bytes())
        unrelated = file.parent / "private.pdf"
        unrelated.write_bytes(b"private fixture")
        self.assertEqual(self.client.get(download.replace("report.docx", unrelated.name)).status_code, 404)
        with patch("backend.core.system_tools.launch_output") as launch:
            opened = self.client.post("/api/system/open", json={"path": str(file), "action": "open_file"})
            self.assertEqual(opened.status_code, 200, opened.text)
            launch.assert_called_once_with(file, "open_file")
            forbidden = self.client.post("/api/system/open", json={"path": str(unrelated), "action": "open_file"})
            self.assertEqual(forbidden.status_code, 403)
            launch.assert_called_once()

    def test_cache_clear_releases_only_documented_cache_files(self):
        _, items = self.inventory()
        in_memory = BytesIO()
        Image.new("RGB", (32, 32), "blue").save(in_memory, "PNG")
        guide = self.client.post("/api/guides/upload", files={"file": ("cache-test.png", in_memory.getvalue())})
        self.assertEqual(guide.status_code, 200, guide.text)
        guide_folder = self.data / "guides" / guide.json()["guide_id"]
        generated_pages = list(guide_folder.glob("page_*.jpg")) + list(guide_folder.glob(".page_*.txt"))
        source_files = {path: path.read_bytes() for path in guide_folder.glob(".source.*")}
        self.assertTrue(source_files)
        temporary = Path(items["drafts_temp"]["abs_path"]) / "preview.tmp"
        temporary.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(b"temporary content")
        rotated = self.data / "logs" / "app.log.1"
        rotated.write_bytes(b"old log content")
        protected = [
            self.data / "templates" / "custom" / "keep.docx",
            self.data / "skills" / "custom" / "keep.md",
            self.data / "presets" / "keep.json",
            self.data / "drafts" / "keep.json",
            self.data / "drafts" / "uploads" / "keep.png",
            self.data / "outputs" / "export_saved" / "report.pdf",
        ]
        for path in protected:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"user file")
        before = self.config.read_bytes()
        released = temporary.stat().st_size + rotated.stat().st_size
        released += sum(path.stat().st_size for path in generated_pages)
        response = self.client.post("/api/settings/paths/clear-cache", json={
            "targets": ["guides_cache", "drafts_temp", "logs_old"],
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["freed_bytes"], released)
        for disposable in (*generated_pages, temporary, rotated):
            self.assertFalse(disposable.exists())
        for path in protected:
            self.assertEqual(path.read_bytes(), b"user file")
        self.assertEqual(self.config.read_bytes(), before)
        self.assertTrue((self.data / "logs" / "app.log").is_file())
        for source, content in source_files.items():
            self.assertEqual(source.read_bytes(), content)
        rebuilt = load_guide_pages(self.data, [GuideSelection(guide_id=guide.json()["guide_id"], selected_pages=[1])])
        self.assertTrue(rebuilt[0].image_path.is_file())

    def test_cache_clear_does_not_follow_directory_links(self):
        _, items = self.inventory()
        cache = Path(items["drafts_temp"]["abs_path"])
        outside = self.root / "user-files"
        outside.mkdir()
        original = outside / "artifacts.bin"
        original.write_bytes(b"keep")
        link = cache / "linked-output"
        if os.name == "nt":
            from _winapi import CreateJunction

            CreateJunction(str(outside), str(link))
        else:
            link.symlink_to(outside, target_is_directory=True)
        result = self.client.post("/api/settings/paths/clear-cache", json={"targets": ["drafts_temp"]})
        self.assertIn(result.status_code, (200, 403), result.text)
        self.assertEqual(original.read_bytes(), b"keep")
