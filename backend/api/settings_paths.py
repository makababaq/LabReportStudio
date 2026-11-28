"""Typed local storage settings endpoints."""

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict

from ..core.path_inventory import (
    CacheClearResult, CacheTarget, LocalPathSnapshot, clear_cache, local_path_snapshot, open_path_key,
)
from ..core.schemas import ApiErrorResponse


router = APIRouter(
    prefix="/api/settings/paths",
    tags=["Local storage"],
    responses={status: {"model": ApiErrorResponse} for status in (403, 404, 422, 500, 503)},
)


class OpenLocalPathRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str


class ClearLocalCacheRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    targets: list[CacheTarget]


@router.get("", response_model=LocalPathSnapshot)
def get_local_paths(request: Request, response: Response) -> LocalPathSnapshot:
    response.headers["Cache-Control"] = "no-store"
    return local_path_snapshot(request.app.state.paths)


@router.post("/open")
def open_local_path(body: OpenLocalPathRequest, request: Request) -> dict[str, bool]:
    open_path_key(request.app.state.paths, body.key)
    return {"ok": True}


@router.post("/clear-cache", response_model=CacheClearResult)
def clear_local_cache(body: ClearLocalCacheRequest, request: Request, response: Response) -> CacheClearResult:
    response.headers["Cache-Control"] = "no-store"
    return clear_cache(request.app.state.paths, body.targets)
