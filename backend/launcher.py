"""Install the local app on first launch and serve it on the loopback interface."""

import errno
import hashlib
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from .core.paths import SOURCE_ROOT


PROJECT_DIR = SOURCE_ROOT
HOST = "127.0.0.1"
PORT = 8000
logger = logging.getLogger(__name__)


class LaunchError(RuntimeError):
    """The local application could not start or continue running."""


def install_requirements():
    if sys.prefix == sys.base_prefix:
        raise LaunchError("Run start.bat or start.command to create and use the project .venv.")

    requirements = PROJECT_DIR / "requirements.txt"
    fingerprint = hashlib.sha256(requirements.read_bytes()).hexdigest()
    stamp = Path(sys.prefix) / ".labreport-requirements"
    if stamp.is_file() and stamp.read_text(encoding="ascii").strip() == fingerprint:
        return

    print("Installing LabReport Studio's Python dependencies...", flush=True)
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(requirements)],
            check=True,
        )
    except subprocess.CalledProcessError as error:
        raise LaunchError("Python dependency installation failed. Check the pip output above and try again.") from error
    stamp.write_text(fingerprint + "\n", encoding="ascii")


def build_frontend(frontend: Path):
    index = frontend / "dist" / "index.html"
    if index.is_file():
        return

    node = shutil.which("node")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    node_required = "Building the editor requires Node.js 20.19+ (20.x) or 22.12+ and npm on PATH."
    if not node or not npm:
        raise LaunchError(node_required)

    node_version = subprocess.run([node, "--version"], capture_output=True, text=True)
    match = re.fullmatch(r"v(\d+)\.(\d+)\.\d+", node_version.stdout.strip())
    if node_version.returncode or not match:
        raise LaunchError(node_required)
    major, minor = map(int, match.groups())
    if not ((major == 20 and minor >= 19) or (major, minor) >= (22, 12)):
        raise LaunchError(node_required)

    print("Building the LabReport Studio editor...", flush=True)
    try:
        subprocess.run([npm, "ci"], cwd=frontend, check=True)
        subprocess.run([npm, "run", "build"], cwd=frontend, check=True)
    except subprocess.CalledProcessError as error:
        raise LaunchError("Editor build failed. Check the npm output above and try again.") from error
    if not index.is_file():
        raise LaunchError("The editor build did not produce frontend/dist/index.html.")


def bind_loopback(port: int) -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((HOST, port))
        listener.listen()
    except OSError as error:
        listener.close()
        if error.errno == errno.EADDRINUSE or getattr(error, "winerror", None) in {10013, 10048}:
            raise LaunchError(f"Port {HOST}:{port} is already in use or reserved. Free the port and try again.") from error
        raise
    return listener


def fetch_local(url: str, path: str, *, timeout: float = 1) -> bytes:
    with build_opener(ProxyHandler({})).open(f"{url}{path.lstrip('/')}", timeout=timeout) as response:
        return response.read()


def local_health_ok(url: str, timeout: float) -> bool:
    try:
        return json.loads(fetch_local(url, "api/health", timeout=timeout)) == {"status": "ok"}
    except (OSError, ValueError):
        return False


@contextmanager
def serve_local(
    app=None, *, port: int = PORT, startup_timeout: float = 30, health_check: bool = False,
    configure_logging: bool = True,
):
    with bind_loopback(port) as listener:
        if app is None:
            if getattr(sys, "frozen", False):
                from .main import app
            else:
                install_requirements()
                build_frontend(PROJECT_DIR / "frontend")
                app = "backend.main:app"

        import uvicorn

        port = listener.getsockname()[1]
        options = {} if configure_logging else {"log_config": None}
        config = uvicorn.Config(app, host=HOST, port=port, workers=1, timeout_graceful_shutdown=5, **options)
        server = uvicorn.Server(config)
        stopped = threading.Event()

        def run():
            try:
                server.run(sockets=[listener])
            except SystemExit:
                logger.error("Uvicorn exited before the local server could run")
            except Exception:
                logger.exception("Uvicorn local server failed")
            finally:
                stopped.set()

        thread = threading.Thread(target=run, name="labreport-uvicorn", daemon=True)
        thread.start()
        try:
            url = f"http://{HOST}:{port}/"
            deadline = time.monotonic() + startup_timeout
            while True:
                if stopped.is_set():
                    raise LaunchError("The local server failed to start. Check the output above.")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise LaunchError("Timed out waiting for the local server to start.")
                if server.started and (not health_check or local_health_ok(url, min(remaining, 0.5))):
                    break
                stopped.wait(min(remaining, 0.05))
            if stopped.is_set():
                raise LaunchError("The local server stopped during startup. Check the output above.")
            yield url, stopped
        finally:
            server.should_exit = True
            join_timeout = 8 if server.started or not health_check else 0
            thread.join(timeout=join_timeout)
            if join_timeout and thread.is_alive():
                logger.error("The local server did not shut down within eight seconds.")


def main() -> int:
    try:
        with serve_local() as (url, stopped):
            print(f"LabReport Studio is ready at {url} (Ctrl+C to stop).", flush=True)
            try:
                opened = webbrowser.open(url)
            except webbrowser.Error:
                opened = False
            if not opened:
                print(f"Open {url} in your browser.", flush=True)
            while not stopped.is_set():
                stopped.wait(0.25)
            raise LaunchError("The local server stopped unexpectedly. Check the output above.")
    except KeyboardInterrupt:
        return 0
    except (LaunchError, OSError) as error:
        print(f"LabReport Studio could not start. {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
