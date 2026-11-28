from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import ValidationError

from ..core.catalog import list_skills, list_templates, native_template_file, template_file, template_source_file
from ..core.code_storage import resolve_code_assets, save_uploaded_codes
from ..core.context_parser import load_context
from ..core.doc_com_engine import render_doc_native
from ..core.doc_converter import convert_to_legacy_doc
from ..core.docx_renderer import docx_to_pdf, render_docx
from ..core.errors import ApiError
from ..core.export_cleaning import sanitize_tex_file
from ..core.export_locations import external_download_path, publish_staged_export, require_output_root
from ..core.export_pipeline import renumber_figures_in_order
from ..core.guide_planner import generate_planned_draft, plan_outline, validate_outline
from ..core.image_storage import find_uploaded_image, resolve_image_input, save_uploaded_images
from ..core.latex_renderer import compile_latex, latex_to_docx, render_latex
from ..core.latex_repair import save_latex_failure
from ..core.latex_template import validate_latex_source
from ..core.model_routing import load_routed_settings
from ..core.prompt_builder import build_guide_prompt, build_prompt
from ..core.sanitizer import strip_ai_markers, strip_ai_outline
from ..core.schemas import (
    ApiErrorResponse,
    ExportFileItem,
    ExportRequest,
    ExportResponse,
    GenerateDraftRequest,
    GenerateDraftResponse,
    GuideUploadResponse,
    LatexErrorDetail,
    PlanOutlineRequest,
    PlanOutlineResponse,
    SkillItem,
    TemplateItem,
    TemplateSlotContent,
    TemplateSlotSpec,
    UploadedCodeInfo,
    UploadedImageInfo,
)
from ..core.slot_scope import (
    can_plan_in_slot, guide_slot_specs, inline_slot, resolve_slot_content, slot_permits_code, slot_permits_figures,
    slot_permits_tables,
)
from ..core.storage import atomic_write_bytes, read_settings, validate_id
from ..core.vlm_client import generate_draft

router = APIRouter(
    prefix="/api",
    responses={
        400: {"model": ApiErrorResponse},
        404: {"model": ApiErrorResponse},
        422: {"model": ApiErrorResponse},
        500: {"model": ApiErrorResponse},
        503: {"model": ApiErrorResponse},
    },
)


def data_path(request: Request) -> Path:
    return request.app.state.data_dir


def static_url(request: Request, path: str) -> str:
    return f"{str(request.base_url).rstrip('/')}/{path.lstrip('/')}"


def find_template(data_dir: Path, template_id: str) -> TemplateItem:
    for template in list_templates(data_dir):
        if template.id == template_id:
            return template
    raise ApiError(404, "INVALID_TEMPLATE", "找不到所选模版。", {"template_id": template_id})


def _guide_targets(template: TemplateItem) -> list[TemplateSlotSpec] | None:
    slots = guide_slot_specs(template)
    if slots is not None and not any(can_plan_in_slot(slot) for slot in slots):
        raise ApiError(422, "GUIDE_SLOT_TARGETS_REQUIRED", "该精细模版没有已启用的正文槽位，请先同步或启用槽位。")
    return slots


@router.post("/upload/image", response_model=list[UploadedImageInfo], tags=["Assets"])
def upload_images(request: Request, files: Annotated[list[UploadFile], File()]) -> list[UploadedImageInfo]:
    uploaded = save_uploaded_images(data_path(request), files)
    for image in uploaded:
        image.preview_url = static_url(request, image.preview_url)
    return uploaded


@router.post("/upload/code", response_model=list[UploadedCodeInfo], tags=["Assets"])
def upload_codes(request: Request, files: Annotated[list[UploadFile], File()]) -> list[UploadedCodeInfo]:
    return save_uploaded_codes(data_path(request), files)


@router.post("/guides/upload", response_model=GuideUploadResponse, tags=["Guides"])
def upload_guidance(request: Request, file: Annotated[UploadFile, File()]) -> GuideUploadResponse:
    from ..core.guide_parser import MAX_GUIDE_BYTES, upload_guide

    guide = upload_guide(data_path(request), file.filename or "", file.file.read(MAX_GUIDE_BYTES + 1))
    for page in guide.pages:
        page.thumbnail_url = static_url(request, page.thumbnail_url)
    return guide


@router.get("/skills", response_model=list[SkillItem], tags=["Skills"])
def get_skills(request: Request) -> list[SkillItem]:
    return list_skills(data_path(request))


@router.get("/templates", response_model=list[TemplateItem], tags=["Templates"])
def get_templates(request: Request) -> list[TemplateItem]:
    templates = list_templates(data_path(request))
    for template in templates:
        if template.preview_url:
            template.preview_url = static_url(request, template.preview_url)
        if template.thumbnail_url:
            template.thumbnail_url = static_url(request, template.thumbnail_url)
    return templates


@router.post("/draft/plan-outline", response_model=PlanOutlineResponse, tags=["Draft"])
def outline_for_guides(request: Request, req: PlanOutlineRequest) -> PlanOutlineResponse:
    from ..core.guide_parser import load_guide_pages

    data_dir = data_path(request)
    template = find_template(data_dir, req.template_id)
    slots_schema = _guide_targets(template)
    if req.code_assets:
        req = req.model_copy(update={"code_assets": resolve_code_assets(data_dir, req.code_assets)})
    images = [resolve_image_input(data_dir, image) for image in req.images]
    pages = load_guide_pages(data_dir, req.guides)
    layers, tokens = build_guide_prompt(req, pages, images, slots_schema=slots_schema)
    if req.dry_run:
        return PlanOutlineResponse(dry_run=True, estimated_tokens=tokens, assembled_prompt_layers=layers)
    settings, _ = load_routed_settings(request.app.state.config_path, "vision", require_vision=bool(pages or images))
    outline = plan_outline(settings, req, layers, pages, images, slots_schema=slots_schema)
    return PlanOutlineResponse(outline=[strip_ai_outline(section) for section in outline], estimated_tokens=tokens)


@router.post("/draft/generate", response_model=GenerateDraftResponse, tags=["Draft"])
def generate(request: Request, req: GenerateDraftRequest) -> GenerateDraftResponse:
    data_dir = data_path(request)
    template = find_template(data_dir, req.template_id)
    if req.code_assets:
        req = req.model_copy(update={"code_assets": resolve_code_assets(data_dir, req.code_assets)})
    mode = req.mode or template.mode
    guided = mode == "guide_planned" or (mode == "template_slots" and bool(req.guides or req.outline)
                                         and guide_slot_specs(template) is not None)
    if mode == "template_slots" and template.mode != "template_slots":
        raise ApiError(422, "TEMPLATE_SLOT_MODE_UNAVAILABLE", "该模板未提供精细槽位。")
    if mode == "standard" and template.engine == "doc_native":
        raise ApiError(422, "NATIVE_DOC_LAYOUT_REQUIRED", "DOC 原生模板请使用精细槽位或指导书规划模式。")
    slots_schema = _guide_targets(template) if guided else (
        [slot for slot in template.slots_schema if slot.enabled] if mode == "template_slots" else None
    )
    image_paths = [resolve_image_input(data_dir, image) for image in req.images]
    contexts = [load_context(data_dir, context_id) for context_id in req.context_ids]
    skills = list_skills(data_dir)
    if guided:
        from ..core.guide_parser import load_guide_pages

        if not req.outline:
            raise ApiError(422, "GUIDE_OUTLINE_REQUIRED", "请先确认至少一个大纲任务。")
        validate_outline(req.outline, {image.img_id for image in req.images}, {asset.code_id for asset in req.code_assets},
                         slots_schema=slots_schema)
        pages = load_guide_pages(data_dir, req.guides)
        layers, tokens = build_guide_prompt(req, pages, image_paths, skills=skills, contexts=contexts,
                                          slots_schema=slots_schema)
    else:
        layers, tokens = build_prompt(req, skills, contexts, image_paths, slots_schema=slots_schema)
    if req.dry_run:
        return GenerateDraftResponse(dry_run=True, estimated_tokens=tokens, assembled_prompt_layers=layers)

    config_path = request.app.state.config_path
    needs_vision = bool(image_paths or (guided and pages))
    settings, _ = load_routed_settings(config_path, "vision", require_vision=needs_vision)
    summary_settings = None
    if slots_schema is not None and any(slot.enabled and slot.slot_role == "summary" for slot in slots_schema):
        summary_settings, _ = load_routed_settings(config_path, "text", legacy_chat=True)
    if guided:
        draft = generate_planned_draft(settings, req, layers, pages, image_paths, slots_schema=slots_schema,
                                       summary_settings=summary_settings)
    elif slots_schema is not None:
        draft = generate_draft(settings, req, layers, image_paths, slots_schema=slots_schema,
                               summary_settings=summary_settings)
    else:
        draft = generate_draft(settings, req, layers, image_paths)
    draft = strip_ai_markers(draft)
    validate_id(draft.draft_id, "draft_id")
    atomic_write_bytes(request.app.state.paths.drafts / f"{draft.draft_id}.json", draft.model_dump_json(indent=2).encode("utf-8"))
    return GenerateDraftResponse(dry_run=False, estimated_tokens=tokens, draft=draft)


def _export_slot_assets(req: ExportRequest, template: TemplateItem) -> dict[str, None]:
    if req.draft.template_id != template.id or template.mode != "template_slots":
        raise ApiError(422, "SLOT_TEMPLATE_MISMATCH", "槽位草稿必须使用生成时的自定义模版导出。")
    known = {slot.slot_id: slot for slot in template.slots_schema}
    keys = set()
    sub_item_ids = set()
    images = {}
    for slot in req.draft.slots:
        spec = known.get(slot.slot_id)
        if spec is not None and not spec.enabled:
            continue
        if spec is None or slot.slot_id in keys:
            raise ApiError(422, "INVALID_DRAFT_SLOT", "草稿槽位不存在或重复。", {"slot_id": slot.slot_id})
        keys.add(slot.slot_id)
        if inline_slot(spec) and (slot.tables or "\n" in slot.content or "\r" in slot.content):
            raise ApiError(422, "INVALID_DRAFT_SLOT", "行内空位仅支持单行文字。", {"slot_id": slot.slot_id})
        if slot.sub_items and not can_plan_in_slot(spec):
            raise ApiError(422, "INVALID_DRAFT_SLOT", "封面及行内槽位不能包含子题。", {"slot_id": slot.slot_id})
        for item in slot.sub_items:
            if item.section_id in sub_item_ids:
                raise ApiError(422, "INVALID_DRAFT_SLOT", "子题编号不能重复。", {"section_id": item.section_id})
            sub_item_ids.add(item.section_id)
        for block in (slot, *slot.sub_items):
            if block.code_blocks and not slot_permits_code(spec):
                raise ApiError(422, "INVALID_DRAFT_SLOT", "当前模板槽位不允许插入代码。", {"slot_id": slot.slot_id})
            if block.tables and not slot_permits_tables(spec):
                raise ApiError(422, "INVALID_DRAFT_SLOT", "当前模板槽位不允许插入表格。", {"slot_id": slot.slot_id})
            for figure in block.figures:
                if not slot_permits_figures(spec) or figure.img_id in images:
                    raise ApiError(422, "INVALID_DRAFT_SLOT", "图片槽位不可用或图片重复。", {"slot_id": slot.slot_id})
                images[figure.img_id] = None
    return images


def _slots_with_export_cover(req: ExportRequest, active_slots: list[TemplateSlotSpec]) -> list[TemplateSlotContent]:
    by_id = {slot.slot_id: slot for slot in req.draft.slots}
    filled = []
    for spec in active_slots:
        slot = resolve_slot_content(req.draft, spec, by_id.get(spec.slot_id))
        if slot is not None:
            filled.append(slot)
    return filled


def _export_planned_assets(req: ExportRequest) -> dict[str, None]:
    sections = req.draft.planned_sections
    if not sections or len({section.section_id for section in sections}) != len(sections):
        raise ApiError(422, "INVALID_PLANNED_DRAFT", "规划草稿至少需要一个任务，任务编号不得重复。")
    images: dict[str, None] = {}
    for section in sections:
        for figure in section.figures:
            if figure.img_id in images:
                raise ApiError(422, "INVALID_PLANNED_DRAFT", "规划草稿含重复绑定的结果图片。", {"img_id": figure.img_id})
            images[figure.img_id] = None
    return images


@router.post("/export", response_model=ExportResponse, tags=["Export"])
def export_report(request: Request, req: ExportRequest) -> ExportResponse:
    data_dir = data_path(request)
    template = find_template(data_dir, req.template_id)
    validate_id(req.draft_id, "draft_id")
    if req.draft.draft_id != req.draft_id:
        raise ApiError(400, "DRAFT_ID_MISMATCH", "请求的草稿编号与草稿内容不一致。")
    requested = ["doc", "pdf"] if template.engine == "doc_native" and "formats" not in req.model_fields_set else req.formats
    formats = list(dict.fromkeys(requested))
    if not formats:
        raise ApiError(400, "EMPTY_EXPORT_FORMATS", "请至少选择一种输出格式。")
    if template.engine != "latex" and "tex" in formats:
        raise ApiError(400, "UNSUPPORTED_EXPORT_FORMAT", "Word 模版支持 DOC、DOCX 和 PDF 导出。")

    native = req.draft.mode == "template_slots"
    planned = req.draft.mode == "guide_planned"
    if planned and guide_slot_specs(template) is not None:
        raise ApiError(422, "SLOT_GUIDE_REPLAN_REQUIRED", "该模版需要按精细槽位重新规划大纲后导出。")
    if template.engine == "doc_native" and not (native or planned):
        raise ApiError(422, "NATIVE_DOC_SLOT_DRAFT_REQUIRED", "DOC 原生模板需要使用它生成的槽位草稿。")
    image_ids = (_export_slot_assets(req, template) if native else _export_planned_assets(req) if planned else
                 dict.fromkeys(figure.img_id for step in req.draft.steps for figure in step.figures))
    images = {img_id: find_uploaded_image(data_dir, img_id) for img_id in image_ids}
    template_path = (template_source_file(data_dir, template) if planned else
                     native_template_file(data_dir, template) if native else template_file(data_dir, template))
    active_slots = [slot for slot in template.slots_schema if slot.enabled]
    draft = req.draft
    if native:
        draft = draft.model_copy(update={"slots": _slots_with_export_cover(req, active_slots)})
    draft = renumber_figures_in_order(strip_ai_markers(draft))
    render_options = {"slots_schema": active_slots} if native else {}
    outputs = require_output_root(request.app.state.paths.outputs)

    with TemporaryDirectory(prefix=".export-", dir=outputs) as working:
        staging = Path(working) / "report"
        staging.mkdir()
        try:
            if template.engine == "doc_native":
                if planned:
                    from ..core.guide_word_render import render_planned_doc_native

                    render_planned_doc_native(draft, template_path, staging, images, formats, body_anchor=template.body_anchor)
                else:
                    render_doc_native(draft, template_path, staging, images, formats, slots_schema=active_slots)
            elif template.engine == "docx":
                source = staging / "report.docx"
                if planned:
                    from ..core.guide_word_render import render_planned_docx

                    render_planned_docx(draft, template_path, source, images, body_anchor=template.body_anchor)
                else:
                    render_docx(draft, template_path, source, images, **render_options)
                if "pdf" in formats:
                    docx_to_pdf(source, staging / "report.pdf")
                if "doc" in formats:
                    convert_to_legacy_doc(source, staging / "report.doc")
                if "docx" not in formats:
                    source.unlink()
            else:
                source = staging / "report.tex"
                if planned:
                    render_latex(draft, template_path, source, images, slots_schema=template.slots_schema if template.mode == "template_slots" else None)
                else:
                    render_latex(draft, template_path, source, images, **render_options)
                if not template.readonly:
                    validate_latex_source(source.read_text(encoding="utf-8"))
                latex_error = render_latex_outputs(staging, formats)
                if latex_error is not None:
                    save_latex_failure(data_dir, req.draft_id, staging, formats, latex_error)
                    return ExportResponse(status="error", latex_error=latex_error)
            return publish_export(request, staging, formats, req.draft_id)
        except ValidationError as error:
            raise ApiError(422, "INVALID_RENDER_DATA", "草稿包含无效的渲染数据。") from error


def render_latex_outputs(staging: Path, formats: list[str]) -> LatexErrorDetail | None:
    source = staging / "report.tex"
    sanitize_tex_file(source)
    if "pdf" in formats:
        error = compile_latex(source, staging / "report.pdf")
        if error is not None:
            return error
    if "docx" in formats or "doc" in formats:
        docx = staging / "report.docx"
        latex_to_docx(source, docx)
        if "doc" in formats:
            convert_to_legacy_doc(docx, staging / "report.doc")
        if "docx" not in formats:
            docx.unlink()
    if "tex" not in formats:
        source.unlink()
    return None


@router.get("/exports/{export_id}/{asset:path}", response_class=FileResponse, tags=["Export"])
def download_external_export(request: Request, export_id: str, asset: str) -> FileResponse:
    path = external_download_path(request.app.state.paths.outputs, export_id, asset)
    return FileResponse(path)


def publish_export(request: Request, staging: Path, formats: list[str], draft_id: str) -> ExportResponse:
    paths = request.app.state.paths
    settings = read_settings(paths.config_file)
    sizes = {extension: (staging / f"report.{extension}").stat().st_size for extension in formats}
    destination_dir, external = publish_staged_export(
        paths.outputs, paths.effective_output_dir(settings.custom_output_dir), staging, formats, draft_id,
    )
    prefix = "/api/exports" if external else "/static/outputs"
    files = []
    for extension in formats:
        path = destination_dir / f"report.{extension}"
        files.append(ExportFileItem(
            format=extension,
            filename=path.name,
            path=str(path),
            size_bytes=sizes[extension],
            download_url=static_url(request, f"{prefix}/{destination_dir.name}/{path.name}"),
        ))
    return ExportResponse(status="success", files=files)
