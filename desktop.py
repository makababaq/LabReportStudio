# SPDX-License-Identifier: AGPL-3.0-only

"""Open the bundled editor in a native pywebview window."""

import argparse
import json
import logging
import os
import re
import sys
from urllib.parse import urlsplit

from backend.launcher import LaunchError, build_frontend, fetch_local, install_requirements, serve_local


TITLE = "LabReport Studio"
logger = logging.getLogger(__name__)


def prepare_standard_streams() -> None:
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def report_failure(error: Exception, *, show_dialog: bool) -> None:
    message = f"LabReport Studio could not start. {error}\nSee logs/app.log in the local data directory."
    print(message, file=sys.stderr)
    if show_dialog and sys.platform == "win32":
        from ctypes import windll

        windll.user32.MessageBoxW(None, message, TITLE, 0x10)


def verify_bundled_editor(url: str) -> None:
    index = fetch_local(url, "").decode("utf-8")
    script = re.search(r"<script\b[^>]*\bsrc=[\"'](/assets/[^\"']+)", index)
    if 'id="root"' not in index or script is None or not fetch_local(url, script.group(1)):
        raise LaunchError("The production editor or its bundled JavaScript could not be loaded.")

    templates = json.loads(fetch_local(url, "api/templates"))
    builtins = {item["id"]: item for item in templates if item["readonly"]}
    if not {"builtin_docx_table", "builtin_latex_paper"}.issubset(builtins):
        raise LaunchError("The built-in template catalog could not be loaded.")
    thumbnail_path = urlsplit(builtins["builtin_docx_table"]["thumbnail_url"]).path
    if not thumbnail_path.startswith("/static/templates/builtin/") or not fetch_local(url, thumbnail_path):
        raise LaunchError("The built-in template thumbnail could not be loaded.")

    skills = json.loads(fetch_local(url, "api/skills"))
    if not any(item["readonly"] and item["id"] == "strict-data-fidelity" for item in skills):
        raise LaunchError("The bundled writing skills could not be loaded.")
    logger.info("Desktop smoke test passed for health, production editor assets, and built-in templates and skills")


def run_desktop(paths, *, smoke_test: bool) -> None:
    try:
        import webview
    except ImportError as error:
        raise LaunchError("Install the desktop dependencies with python -m pip install -r requirements-desktop.txt.") from error

    if not getattr(sys, "frozen", False):
        install_requirements()
        build_frontend(paths.frontend_dist.parent)
    if not (paths.frontend_dist / "index.html").is_file():
        raise LaunchError("The production frontend is missing its index.html.")

    from backend.main import create_app

    # FastAPI's lifespan initializes the writable directories and syncs the bundled assets.
    app = create_app(data_dir=paths.data_root, config_path=paths.config_file, manage_logging=False)
    with serve_local(app, port=0, startup_timeout=15, health_check=True, configure_logging=False) as (url, _stopped):
        if smoke_test:
            verify_bundled_editor(url)
            return

        webview.settings["ALLOW_DOWNLOADS"] = True
        webview.create_window(TITLE, url, width=1380, height=880, min_size=(1080, 720), text_select=True)
        if sys.platform == "win32":
            webview.start(gui="edgechromium", http_server=False)
        else:
            webview.start(http_server=False)


def main(argv=None) -> int:
    prepare_standard_streams()
    parser = argparse.ArgumentParser(description="Run the LabReport Studio desktop editor")
    parser.add_argument("--smoke-test", action="store_true", help="Verify the local server and bundled assets, then exit")
    args = parser.parse_args(argv)

    try:
        from backend.core.logging_setup import application_logging
        from backend.core.paths import AppPaths

        paths = AppPaths.resolve()
        with application_logging(paths.logs):
            try:
                run_desktop(paths, smoke_test=args.smoke_test)
            except Exception:
                logger.exception("Desktop startup or runtime failure")
                raise
    except KeyboardInterrupt:
        return 0
    except Exception as error:
        report_failure(error, show_dialog=not args.smoke_test)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
