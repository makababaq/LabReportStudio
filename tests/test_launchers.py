import asyncio
import socket
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

from fastapi import FastAPI


def session_app(stopped):
    @asynccontextmanager
    async def lifespan(app):
        await asyncio.sleep(0.05)
        app.state.ready = True
        try:
            yield
        finally:
            stopped.set()

    app = FastAPI(lifespan=lifespan)

    @app.get("/")
    def index():
        return {"ready": app.state.ready}

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    return app


def fetch(url):
    with build_opener(ProxyHandler({})).open(url, timeout=1) as response:
        return response.read()


class LauncherTest(unittest.TestCase):
    def test_occupied_port_rejects_launch_before_opening_browser(self):
        from backend import launcher

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            with (
                patch.object(launcher, "serve_local", partial(launcher.serve_local, port=port)),
                patch.object(launcher.webbrowser, "open", side_effect=AssertionError("opened occupied port")),
                patch("sys.stderr") as stderr,
            ):
                self.assertEqual(launcher.main(), 1)
                message = " ".join(call.args[0] for call in stderr.write.call_args_list)
                self.assertIn(f"127.0.0.1:{port}", message)
                self.assertIn("already in use", message)

    def test_browser_opens_after_startup_and_ctrl_c_stops_server(self):
        from backend import launcher

        stopped = threading.Event()
        browser_urls = []

        def open_browser(url):
            self.assertEqual(fetch(url), b'{"ready":true}')
            browser_urls.append(url)
            raise KeyboardInterrupt

        with (
            patch.object(launcher, "serve_local", partial(launcher.serve_local, session_app(stopped), port=0)),
            patch.object(launcher.webbrowser, "open", side_effect=open_browser),
        ):
            self.assertEqual(launcher.main(), 0)

        self.assertEqual(len(browser_urls), 1)
        self.assertTrue(stopped.is_set())
        port = urlsplit(browser_urls[0]).port
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=0.25)

    def test_startup_failure_never_opens_browser(self):
        from backend import launcher

        @asynccontextmanager
        async def lifespan(_app):
            raise RuntimeError("simulated startup failure")
            yield

        with (
            patch.object(launcher, "serve_local", partial(launcher.serve_local, FastAPI(lifespan=lifespan), port=0)),
            patch.object(launcher.webbrowser, "open", side_effect=AssertionError("opened after startup failed")),
        ):
            self.assertEqual(launcher.main(), 1)

    def test_desktop_opens_on_main_thread_and_joins_server_after_window_closes(self):
        import desktop
        from backend import main as backend_main
        from backend.core.paths import AppPaths

        stopped = threading.Event()
        window_urls = []

        def create_window(_title, url, *, text_select, width, height, min_size):
            self.assertEqual(fetch(url), b'{"ready":true}')
            self.assertEqual(fetch(url + "api/health"), b'{"status":"ok"}')
            self.assertEqual((width, height, min_size), (1380, 880, (1080, 720)))
            self.assertTrue(text_select)
            window_urls.append(url)

        def start(*, http_server, gui):
            self.assertIs(threading.current_thread(), threading.main_thread())
            self.assertFalse(http_server)
            self.assertEqual(gui, "edgechromium")
            self.assertTrue(webview.settings["ALLOW_DOWNLOADS"])
            self.assertFalse(stopped.is_set())

        webview = SimpleNamespace(create_window=create_window, settings={"ALLOW_DOWNLOADS": False}, start=start)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = AppPaths(root / "data", root / "data" / "config.json", bundle_root=root)
            paths.frontend_dist.mkdir(parents=True)
            (paths.frontend_dist / "index.html").touch()
            with (
                patch.dict("sys.modules", {"webview": webview}),
                patch("sys.frozen", True, create=True),
                patch("sys.platform", "win32"),
                patch.object(AppPaths, "resolve", return_value=paths),
                patch.object(backend_main, "create_app", return_value=session_app(stopped)),
            ):
                self.assertEqual(desktop.main([]), 0)
            log = (paths.logs / "app.log").read_text(encoding="utf-8")
            self.assertIn("Application startup complete", log)
            self.assertIn("Application shutdown complete", log)

        self.assertEqual(len(window_urls), 1)
        self.assertTrue(stopped.is_set())
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", urlsplit(window_urls[0]).port), timeout=0.25)

    def test_prebuilt_frontend_works_without_node_on_path(self):
        from backend import launcher

        with tempfile.TemporaryDirectory(dir=Path.cwd(), prefix="launcher with spaces ") as workspace:
            frontend = Path(workspace)
            index = frontend / "dist" / "index.html"
            index.parent.mkdir()
            index.write_text("<title>LabReport Studio</title>", encoding="utf-8")
            with patch.dict("os.environ", {"PATH": ""}, clear=True):
                launcher.build_frontend(frontend)

        self.assertFalse(frontend.exists())
