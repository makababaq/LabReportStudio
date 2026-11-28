import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.privacy_audit import audit


class PrivacyAuditTests(unittest.TestCase):
    def test_recursively_rejects_provider_keys_without_printing_values(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "portable" / "data"
            profile.mkdir(parents=True)
            document = profile / "settings.json"
            document.write_text(json.dumps({
                "settings": {"providers": [
                    {"id": "deepseek", "api_key": ""},
                    {"id": "ollama", "api_key": ""},
                    {"id": "custom", "api_key": "fixture-private-secret"},
                ]},
            }, indent=2), encoding="utf-8")
            script = Path(__file__).resolve().parents[1] / "scripts" / "privacy_audit.py"
            run = subprocess.run(
                [sys.executable, str(script), str(root)], capture_output=True, encoding="utf-8",
                env={**os.environ, "PYTHONUTF8": "1"},
            )
            self.assertEqual(run.returncode, 1)
            self.assertIn("portable/data/settings.json:14", run.stdout)
            self.assertIn("$.settings.providers[2].api_key", run.stdout)
            self.assertNotIn("fixture-private-secret", run.stdout + run.stderr)
            document.write_text(document.read_text(encoding="utf-8").replace("fixture-private-secret", ""), encoding="utf-8")
            self.assertEqual(audit(root), [])

    @unittest.skipUnless(shutil.which("git"), "requires git to inspect the staging area")
    def test_rejects_a_staged_key_after_the_working_copy_has_been_cleared(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            environment = dict(os.environ)
            subprocess.run(["git", "-C", str(root), "init", "--quiet"], check=True, env=environment)
            sample = root / "pool.json"
            sample.write_text('{"providers":[{"api_key":"fixture-staged-only"}]}', encoding="utf-8")
            subprocess.run(["git", "-C", str(root), "add", "pool.json"], check=True, env=environment)
            sample.write_text('{"providers":[{"api_key":""}]}', encoding="utf-8")
            self.assertEqual(audit(root), ["pool.json（暂存区）:1 $.providers[0].api_key 含非空 API Key"])

    @unittest.skipUnless(shutil.which("git"), "requires git to inspect the staging area")
    def test_clean_source_audit_covers_forced_staging_but_not_ignored_local_data(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            environment = dict(os.environ)
            git = ["git", "-C", str(root)]
            subprocess.run([*git, "init", "--quiet"], check=True, env=environment)
            (root / ".gitignore").write_text("data/templates/custom/\n", encoding="utf-8")
            data = root / "data" / "templates" / "custom"
            data.mkdir(parents=True)
            file = data / "report.doc"
            file.write_bytes(b"\0fixture data")
            self.assertEqual(audit(root), ["data/templates/custom/report.doc:1 私有配置或运行数据"])
            self.assertEqual(audit(root, source_only=True), [])
            subprocess.run([*git, "add", "--force", "data/templates/custom/report.doc"], check=True, env=environment)
            file.unlink()
            self.assertEqual(audit(root, source_only=True),
                             ["data/templates/custom/report.doc（暂存区）:1 私有配置或运行数据"])

    def test_reports_text_markers_with_lines_and_ignores_documented_placeholders(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            details = [
                "sample label", "sk-" + "fixtureSecret123", "Bearer " + "fakeBearerToken123",
                "C:/" + "Users/fixture/asset.doc", "student_id = " + "'2026111234'",
                "mail = 'audit@school." + "edu'", "school: " + "'石桥大学'",
                "student_id = '20260000'", "mail = 'student@example.com'",
            ]
            (root / "fixture.txt").write_text("\n".join(details), encoding="utf-8")
            (root / "node_modules").mkdir()
            (root / "node_modules" / "ignore.txt").write_text(details[1], encoding="utf-8")
            report = audit(root)
            self.assertEqual([row.split()[0] for row in report], [f"fixture.txt:{i}" for i in range(2, 8)])
            self.assertNotIn("fakeBearerToken123", "\n".join(report))

    def test_checkout_cannot_pass_without_reading_git_metadata(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / ".git").mkdir()
            with self.assertRaisesRegex(OSError, "暂存区未完成审计"):
                audit(root)
