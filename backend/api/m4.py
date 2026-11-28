from fastapi import APIRouter, Request, Response

from ..core.schemas import ApiErrorResponse, AppConfig, AppSettings, EnvCheckResponse, EnvToolStatus, SystemOpenRequest
from ..core.system_tools import (
    check_environment, open_export, public_provider_config, public_settings, save_provider_config, save_settings,
    test_provider_connection,
)


router = APIRouter(
    prefix="/api",
    tags=["System"],
    responses={status: {"model": ApiErrorResponse} for status in (403, 404, 422, 500, 502, 503, 504)},
)


@router.get("/settings", response_model=AppSettings)
def get_settings(request: Request, response: Response) -> AppSettings:
    response.headers["Cache-Control"] = "no-store"
    return public_settings(request.app.state.config_path)


@router.put("/settings", response_model=AppSettings)
def update_settings(settings: AppSettings, request: Request, response: Response) -> AppSettings:
    response.headers["Cache-Control"] = "no-store"
    return save_settings(request.app.state.config_path, settings, paths=request.app.state.paths)


@router.get("/config", response_model=AppConfig)
def get_provider_config(request: Request, response: Response) -> AppConfig:
    response.headers["Cache-Control"] = "no-store"
    return public_provider_config(request.app.state.config_path)


@router.post("/config", response_model=AppConfig)
@router.put("/config", response_model=AppConfig)
def update_provider_config(settings: AppConfig, request: Request, response: Response) -> AppConfig:
    response.headers["Cache-Control"] = "no-store"
    return save_provider_config(request.app.state.config_path, settings, paths=request.app.state.paths)


@router.post("/settings/test", response_model=EnvToolStatus)
def test_settings(settings: AppSettings, request: Request) -> EnvToolStatus:
    return test_provider_connection(request.app.state.config_path, settings)


@router.get("/env/check", response_model=EnvCheckResponse)
def check_env() -> EnvCheckResponse:
    return check_environment()


@router.post("/system/open")
def open_system_path(settings: SystemOpenRequest, request: Request) -> dict[str, bool]:
    open_export(request.app.state.data_dir, settings)
    return {"ok": True}
