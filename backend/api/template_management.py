from fastapi import APIRouter, Request

from ..core import template_management as manage
from ..core.schemas import (
    TemplateCompileResponse, TemplateDuplicateRequest, TemplateExternalOpenRequest, TemplateExternalOpenResponse,
    TemplateItem, TemplateLayoutUpdate, TemplateReloadResponse, TemplateSlotChanges, TemplateSourceResponse, TemplateSourceUpdate,
    TemplateStatusResponse,
)
from .m1 import data_path, router as m1_router, static_url

router = APIRouter(prefix=f"{m1_router.prefix}/templates", tags=["Templates"], responses=m1_router.responses)


def _public_urls(request: Request, item: TemplateItem) -> TemplateItem:
    updates = {key: static_url(request, url) for key in ("preview_url", "thumbnail_url") if (url := getattr(item, key))}
    return item.model_copy(update=updates)


@router.post("/{template_id}/open-external", response_model=TemplateExternalOpenResponse)
def open_external(request: Request, template_id: str, body: TemplateExternalOpenRequest | None = None):
    synced = manage.open_external_template(data_path(request), template_id, (body or TemplateExternalOpenRequest()).action)
    return TemplateExternalOpenResponse(synced_mtime=synced)


@router.get("/{template_id}/status", response_model=TemplateStatusResponse)
def status(request: Request, template_id: str):
    result = manage.template_status(data_path(request), template_id)
    if result.preview_url:
        result.preview_url = static_url(request, result.preview_url)
    return result


@router.post("/{template_id}/reload", response_model=TemplateReloadResponse)
def reload(request: Request, template_id: str):
    result = manage.reload_template(data_path(request), template_id)
    result.template = _public_urls(request, result.template)
    return result


@router.put("/{template_id}/slots", response_model=TemplateItem)
def save_slots(request: Request, template_id: str, body: TemplateSlotChanges):
    return _public_urls(request, manage.save_template_slots(data_path(request), template_id, body.slots_schema))


@router.put("/{template_id}/layout", response_model=TemplateItem)
def save_layout(request: Request, template_id: str, body: TemplateLayoutUpdate):
    return _public_urls(request, manage.save_template_layout(data_path(request), template_id, body.layout_mode))


@router.post("/{template_id}/duplicate", response_model=TemplateItem)
def duplicate(request: Request, template_id: str, body: TemplateDuplicateRequest | None = None):
    return _public_urls(request, manage.duplicate_template(data_path(request), template_id, body.name if body else None))


@router.delete("/{template_id}")
def delete(request: Request, template_id: str) -> dict[str, bool]:
    manage.delete_template(data_path(request), template_id)
    return {"deleted": True}


@router.get("/{template_id}/source", response_model=TemplateSourceResponse)
def get_source(request: Request, template_id: str):
    return manage.read_template_source(data_path(request), template_id)


@router.put("/{template_id}/source", response_model=TemplateCompileResponse)
def put_source(request: Request, template_id: str, body: TemplateSourceUpdate):
    result = manage.save_template_source(data_path(request), template_id, body.source)
    if result.preview_url:
        result.preview_url = static_url(request, result.preview_url)
    return result
