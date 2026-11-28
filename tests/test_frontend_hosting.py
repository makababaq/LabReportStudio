import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient


class FrontendHostingTests(unittest.TestCase):
    def setUp(self):
        from backend.main import create_app

        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dist = self.root / "dist"
        self.data = self.root / "data"
        self.app = create_app(self.data, self.root / "config.json", self.dist)
        self.client = self.enterContext(TestClient(self.app))

    def write_bundle(self):
        assets = self.dist / "assets"
        assets.mkdir(parents=True)
        (self.dist / "index.html").write_text("<title>LabReport Studio</title>", encoding="utf-8")
        (assets / "app-hash.js").write_text("console.log('packaged');", encoding="utf-8")

    def test_entry_assets_and_deep_links_are_served_from_the_production_build(self):
        self.write_bundle()
        for path in ("/", "/workspace/draft/42"):
            response = self.client.get(path, headers={"Accept": "text/html"})
            self.assertEqual(response.status_code, 200)
            self.assertIn("LabReport Studio", response.text)
            self.assertEqual(response.headers["cache-control"], "no-cache")
        script = self.client.get("/assets/app-hash.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn("javascript", script.headers["content-type"])
        self.assertEqual(self.client.head("/assets/app-hash.js").content, b"")

    def test_spa_does_not_replace_api_errors_or_missing_static_assets(self):
        self.write_bundle()
        self.assertEqual(self.client.get("/api/skills").status_code, 200)
        for path in ("/api/missing", "/static/missing.png", "/assets/missing", "/missing.js", "/assets/.private"):
            with self.subTest(path=path):
                response = self.client.get(path, headers={"Accept": "text/html"})
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json()["code"], "NOT_FOUND")
        self.assertEqual(self.client.get("/api/draft/generate").status_code, 405)
        self.assertEqual(self.client.get("/missing-view", headers={"Accept": "application/json"}).status_code, 404)

    def test_prebuilt_assets_mount_and_health_are_independent_of_spa_fallback(self):
        from backend.main import create_app

        self.write_bundle()
        (self.dist / "assets" / ".private").write_text("fixture", encoding="utf-8")
        app = create_app(self.data, self.root / "config.json", self.dist)
        self.assertTrue(any(getattr(route, "name", "") == "frontend-assets" for route in app.routes))
        client = TestClient(app)
        self.assertEqual(client.get("/api/health").json(), {"status": "ok"})
        self.assertEqual(client.get("/assets/.private").status_code, 404)
        self.assertEqual(client.get("/assets/app-hash.js").headers["cache-control"],
                         "public, max-age=31536000, immutable")

    def test_unbuilt_frontend_leaves_api_docs_available(self):
        self.assertEqual(self.client.get("/api/skills").status_code, 200)
        response = self.client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 307)
        self.assertTrue(response.headers["location"].endswith("/docs"))
