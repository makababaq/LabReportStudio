from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, Request, UploadFile

from ..core import asset_store
from ..core.catalog import list_skills
from ..core.context_parser import MAX_CONTEXT_BYTES, load_context, parse_context
from ..core.model_routing import load_routed_settings
from ..core.schemas import (
    ApiErrorResponse,
    ContextDocInfo,
    CoursePreset,
    DraftSummaryItem,
    LabReportDraft,
    RefineChatRequest,
    RefineChatResponse,
    RefineSectionRequest,
    RefineSectionResponse,
    SkillItem,
    SkillUpsertRequest,
)
from ..core.section_refiner import refine_chat, refine_section
from .m1 import data_path, router as m1_router

router = APIRouter(prefix=m1_router.prefix, responses=m1_router.responses)


@router.post("/context/parse", response_model=ContextDocInfo, tags=["Context"])
def parse_reference(
    request: Request,
    file: Annotated[UploadFile, File()],
    extract_mode: Annotated[Literal["full", "summary"], Form()] = "full",
) -> ContextDocInfo:
    return parse_context(data_path(request), file.filename or "", file.file.read(MAX_CONTEXT_BYTES + 1), extract_mode)


@router.post("/draft/refine", response_model=RefineSectionResponse, tags=["Draft"])
def run_refinement(request: Request, req: RefineSectionRequest) -> RefineSectionResponse:
    settings, _ = load_routed_settings(request.app.state.config_path, "text")
    return refine_section(settings, req, list_skills(data_path(request)))


@router.post("/draft/refine/chat", response_model=RefineChatResponse, response_model_exclude_unset=True, tags=["Draft"],
             responses={status: {"model": ApiErrorResponse} for status in (502, 504)})
def run_refine_chat(request: Request, req: RefineChatRequest) -> RefineChatResponse:
    data_dir = data_path(request)
    code_authoring = req.target_type == "code" and req.original_text == ""
    role = "code" if req.target_type == "code" else "text"
    settings, provider = load_routed_settings(
        request.app.state.config_path, role, legacy_chat=True, legacy_code_authoring=code_authoring,
    )
    skills = list_skills(data_dir)
    pages = []
    if req.guides:
        from ..core.guide_parser import load_guide_pages

        pages = load_guide_pages(data_dir, req.guides)
    contexts = [load_context(data_dir, context_id) for context_id in dict.fromkeys(req.context_ids)]
    result = refine_chat(settings, settings.refine_model, req, skills, guide_pages=pages, contexts=contexts)
    if provider is not None:
        result.provider_used = provider
    return result


@router.get("/drafts", response_model=list[DraftSummaryItem], tags=["Draft"])
def list_draft_snapshots(request: Request) -> list[DraftSummaryItem]:
    return asset_store.list_drafts(data_path(request))


@router.get("/drafts/{draft_id}", response_model=LabReportDraft, tags=["Draft"])
def get_draft_snapshot(request: Request, draft_id: str) -> LabReportDraft:
    return asset_store.get_draft(data_path(request), draft_id)


@router.put("/drafts/{draft_id}", response_model=LabReportDraft, tags=["Draft"])
def save_draft_snapshot(request: Request, draft_id: str, draft: LabReportDraft) -> LabReportDraft:
    return asset_store.save_draft(data_path(request), draft_id, draft)


@router.delete("/drafts/{draft_id}", tags=["Draft"])
def delete_draft_snapshot(request: Request, draft_id: str) -> dict[str, bool]:
    asset_store.delete_draft(data_path(request), draft_id)
    return {"deleted": True}


@router.post("/skills", response_model=SkillItem, tags=["Skills"])
def create_custom_skill(request: Request, req: SkillUpsertRequest) -> SkillItem:
    return asset_store.create_skill(data_path(request), req)


@router.put("/skills/{skill_id}", response_model=SkillItem, tags=["Skills"])
def update_custom_skill(request: Request, skill_id: str, req: SkillUpsertRequest) -> SkillItem:
    return asset_store.update_skill(data_path(request), skill_id, req)


@router.delete("/skills/{skill_id}", tags=["Skills"])
def delete_custom_skill(request: Request, skill_id: str) -> dict[str, bool]:
    asset_store.delete_skill(data_path(request), skill_id)
    return {"deleted": True}


@router.get("/presets", response_model=list[CoursePreset], tags=["Presets"])
def list_course_presets(request: Request) -> list[CoursePreset]:
    return asset_store.list_presets(data_path(request))


@router.post("/presets", response_model=CoursePreset, tags=["Presets"])
def save_course_preset(request: Request, preset: CoursePreset) -> CoursePreset:
    return asset_store.save_preset(data_path(request), preset)


@router.delete("/presets/{preset_id}", tags=["Presets"])
def delete_course_preset(request: Request, preset_id: str) -> dict[str, bool]:
    asset_store.delete_preset(data_path(request), preset_id)
    return {"deleted": True}
