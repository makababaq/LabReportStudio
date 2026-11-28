# SPDX-License-Identifier: AGPL-3.0-only

import logging
import re
import stat
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.routing import Match, Route

from .api.m1 import router as m1_router
from .api.m2 import router as m2_router
from .api.m3 import router as m3_router
from .api.m4 import router as m4_router
from .api.providers import router as providers_router
from .api.settings_paths import router as settings_paths_router
from .api.template_management import router as template_management_router
from .core.errors import ApiError
from .core.initialization import initialize_data
from .core.logging_setup import application_logging
from .core.paths import AppPaths, DRAFT_CODES_DIR, DRAFT_UPLOADS_DIR, GUIDES_DIR, OUTPUTS_DIR, TEMPLATES_DIR, is_reparse_point
from .core.schemas import ApiErrorResponse, AppSettings
from .core.storage import atomic_write_bytes, migrate_provider_settings

logger = logging.getLogger(__name__)
_PUBLIC_PATHS = (TEMPLATES_DIR, DRAFT_UPLOADS_DIR, DRAFT_CODES_DIR, GUIDES_DIR, OUTPUTS_DIR)
_GUIDE_THUMBNAIL = re.compile(r"guides/guide_[0-9a-f]{32}/page_[1-9][0-9]*\.jpg")


class PublicDataFiles(StaticFiles):
    def __init__(self, paths: AppPaths):
        super().__init__(directory=paths.data_root, check_dir=False)
        self.paths = paths

    async def get_response(self, path, scope):
        relative = Path(path)
        if (relative.is_absolute() or relative.drive or ":" in path or
                any(part.startswith(".") for part in relative.parts) or
                relative.suffix.lower() == ".json" or
                not any(relative != root and relative.is_relative_to(root) for root in _PUBLIC_PATHS)):
            raise HTTPException(status_code=404)
        try:
            return await super().get_response(path, scope)
        except HTTPException as error:
            if error.status_code != 404 or not _GUIDE_THUMBNAIL.fullmatch(relative.as_posix()):
                raise
            from .core.guide_parser import restore_guide_thumbnail

            if not await run_in_threadpool(restore_guide_thumbnail, self.paths.data_root, relative.as_posix()):
                raise
            return await super().get_response(path, scope)

    def lookup_path(self, path):
        full_path, info = super().lookup_path(path)
        if not full_path or info is None or not stat.S_ISREG(info.st_mode):
            return "", None
        target = self.paths.data_root / path
        try:
            if Path(full_path) == self.paths.config_file or Path(full_path) != target:
                return "", None
            for relative in (Path(path), *Path(path).parents):
                if relative != Path(".") and is_reparse_point((self.paths.data_root / relative).lstat()):
                    return "", None
            try:
                config_info = self.paths.config_file.stat()
            except FileNotFoundError:
                return full_path, info
            if stat.S_ISREG(config_info.st_mode) and (info.st_dev, info.st_ino) == (config_info.st_dev, config_info.st_ino):
                return "", None
        except OSError:
            return "", None
        return full_path, info


class FrontendAssets(StaticFiles):
    async def get_response(self, path, scope):
        if "\\" in path or ":" in path or any(part.startswith(".") for part in Path(path).parts):
            raise HTTPException(status_code=404)
        response = await super().get_response(path, scope)
        if response.status_code in (200, 206, 304):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


class FrontendRoute(Route):
    def matches(self, scope):
        match, child_scope = super().matches(scope)
        path = child_scope.get("path_params", {}).get("frontend_path", "")
        if path.split("/", 1)[0] in {"api", "static", "docs", "redoc", "openapi.json"}:
            return Match.NONE, {}
        return match, child_scope


def frontend_response(request: Request, dist: Path):
    path = request.path_params.get("frontend_path", "")
    parts = path.split("/")
    if "\\" in path or ":" in path or any(part.startswith(".") for part in parts):
        raise HTTPException(status_code=404)
    try:
        asset = (dist / path).resolve()
        index = (dist / "index.html").resolve()
        if not asset.is_relative_to(dist) or not index.is_relative_to(dist):
            raise HTTPException(status_code=404)
    except (OSError, RuntimeError, ValueError) as error:
        raise HTTPException(status_code=404) from error

    if asset.is_file():
        cache = "public, max-age=31536000, immutable" if parts[0] == "assets" else "no-cache"
        return FileResponse(asset, headers={"Cache-Control": cache})

    accept = request.headers.get("accept", "*/*")
    if parts[0] == "assets" or Path(path).suffix or ("text/html" not in accept and "*/*" not in accept):
        raise HTTPException(status_code=404)
    if index.is_file():
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    if not path:
        return RedirectResponse(request.url_for("swagger_ui_html"))
    raise HTTPException(status_code=404)


def error_response(status_code: int, code: str, message: str, detail: dict | None = None, headers=None) -> JSONResponse:
    error = ApiErrorResponse(code=code, message=message, detail=detail or {})
    return JSONResponse(error.model_dump(mode="json"), status_code=status_code, headers=headers)


def create_app(
    data_dir: Path | None = None, config_path: Path | None = None, frontend_dir: Path | None = None,
    *, manage_logging: bool = True,
) -> FastAPI:
    paths = AppPaths.resolve(data_dir, config_path)
    dist = (frontend_dir if frontend_dir is not None else paths.frontend_dist).resolve()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        with application_logging(paths.logs) if manage_logging else nullcontext():
            try:
                initialize_data(paths)
                if not paths.config_file.exists():
                    atomic_write_bytes(paths.config_file, AppSettings().model_dump_json(indent=2).encode("utf-8"))
            except (ApiError, OSError):
                logger.exception("Cannot initialize LabReport Studio data")
                raise
            try:
                migrate_provider_settings(paths.config_file)
            except (ApiError, OSError) as error:
                logger.warning("Model configuration migration deferred (%s)", type(error).__name__)
            logger.info("LabReport Studio data initialized")
            yield

    app = FastAPI(title="LabReport Studio Local Backend", version="1.8.0", lifespan=lifespan)
    app.state.paths = paths
    app.state.data_dir = paths.data_root
    app.state.config_path = paths.config_file
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, error: ApiError):
        return error_response(error.status_code, error.code, error.message, error.detail)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, error: RequestValidationError):
        issues = [{"location": list(issue["loc"]), "type": issue["type"]} for issue in error.errors()]
        return error_response(422, "VALIDATION_ERROR", "请求字段校验失败。", {"errors": issues})

    @app.exception_handler(HTTPException)
    async def handle_http_error(_request: Request, error: HTTPException):
        code, message = {
            400: ("BAD_REQUEST", "无法读取请求内容。"),
            404: ("NOT_FOUND", "找不到请求的资源。"),
            405: ("METHOD_NOT_ALLOWED", "该资源不支持此请求方法。"),
        }.get(error.status_code, ("HTTP_ERROR", "请求处理失败。"))
        return error_response(error.status_code, code, message, headers=error.headers)

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, error: Exception):
        logger.error("Unexpected local backend error", exc_info=error)
        return error_response(500, "INTERNAL_ERROR", "本地服务处理失败，请查看后端日志。")

    app.include_router(m1_router)
    app.include_router(m2_router)
    app.include_router(m3_router)
    app.include_router(m4_router)
    app.include_router(providers_router)
    app.include_router(settings_paths_router)
    app.include_router(template_management_router)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.mount("/static", PublicDataFiles(paths), name="static")
    assets = dist / "assets"
    if (dist / "index.html").is_file() and assets.is_dir() and assets.resolve().is_relative_to(dist):
        app.mount("/assets", FrontendAssets(directory=assets), name="frontend-assets")

    def serve_frontend(request: Request):
        return frontend_response(request, dist)

    app.routes.append(Route("/", serve_frontend, methods=["GET"]))
    app.routes.append(FrontendRoute("/{frontend_path:path}", serve_frontend, methods=["GET"]))
    return app


app = create_app()
