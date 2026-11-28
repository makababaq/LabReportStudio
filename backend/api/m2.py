from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile

from ..core.latex_repair import fix_latex_export
from ..core.model_routing import load_routed_settings
from ..core.schemas import FixLatexRequest, FixLatexResponse, TemplateConfirmRequest, TemplateImportResponse, TemplateItem
from ..core.template_parser import MAX_TEMPLATE_BYTES, confirm_template, import_template
from .m1 import data_path, publish_export, render_latex_outputs, router as m1_router, static_url

router = APIRouter(prefix=m1_router.prefix, responses=m1_router.responses)


@router.post("/templates/import", response_model=TemplateImportResponse, tags=["Templates"])
def import_uploaded_template(
    request: Request, file: Annotated[UploadFile, File()], name: Annotated[str, Form()],
) -> TemplateImportResponse:
    filename = file.filename or ""
    config_path = request.app.state.config_path
    result = import_template(
        data_path(request), filename, name, file.file.read(MAX_TEMPLATE_BYTES + 1),
        lambda: load_routed_settings(config_path, "vision")[0],
    )
    if result.preview_image_url:
        result.preview_image_url = static_url(request, result.preview_image_url)
    return result


@router.post("/templates/confirm", response_model=TemplateItem, tags=["Templates"])
def confirm_uploaded_template(request: Request, req: TemplateConfirmRequest) -> TemplateItem:
    result = confirm_template(data_path(request), req)
    if result.preview_url:
        result.preview_url = static_url(request, result.preview_url)
    if result.thumbnail_url:
        result.thumbnail_url = static_url(request, result.thumbnail_url)
    return result


@router.post("/export/fix-latex", response_model=FixLatexResponse, tags=["Export"])
def fix_latex(request: Request, req: FixLatexRequest) -> FixLatexResponse:
    return fix_latex_export(
        data_path(request), lambda: load_routed_settings(request.app.state.config_path, "text")[0], req,
        render_latex_outputs, lambda staging, formats: publish_export(request, staging, formats, req.draft_id),
    )
