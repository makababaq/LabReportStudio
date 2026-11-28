"""Two-stage guide planning with server-owned outline identity and figure bindings."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from openai.types.chat import ChatCompletionMessageParam
from openai.types.chat.chat_completion_content_part_param import ChatCompletionContentPartParam
from pydantic import BaseModel, Field, ValidationError

from .code_blocks import CodeTarget, contains_prose_code_fragment, guide_item_requests_code, hydrate_code_blocks, is_brief_slot_text
from .errors import ApiError
from .model_routing import has_provider_credentials
from .prompt_builder import image_label
from .schemas import (
    AppSettings, CodeBlock, FigureRef, GenerateDraftRequest, LabReportDraft, OutlineSection, PlannedSectionContent,
    PlanOutlineRequest, PromptLayerPreview, StructuredTable,
    TemplateSlotContent, TemplateSlotSpec,
)
from .slot_scope import can_plan_in_slot, cover_slot_value, slot_permits_code, slot_permits_figures, slot_permits_tables
from .storage import SAFE_ID
from .vlm_client import SlotSummaryFill, _image_data_url, complete_slot_summaries, request_json_completion, validate_tables, validate_text

if TYPE_CHECKING:
    from .guide_parser import GuidePageInput


_MARKER = re.compile(r"\[(待补充|待确认)\s*[:：]\s*([^\]\r\n]*)\]")
_SENTENCE_END = re.compile(r"[。！？!?]+|(?<!\d)\.|\.(?!\d)")


class _OutlineReply(BaseModel, extra="forbid"):
    outline: list[OutlineSection]


class _SectionReply(BaseModel, extra="forbid"):
    section_id: str
    title: str | None = None
    level: Literal[1, 2] | None = None
    target_slot_id: str | None = None
    content: str
    figures: list[FigureRef] = Field(default_factory=list)
    tables: list[StructuredTable] = Field(default_factory=list)
    code_blocks: list[CodeBlock] = Field(default_factory=list)


class _DraftReply(BaseModel, extra="forbid"):
    planned_sections: list[_SectionReply]
    slot_summaries: list[SlotSummaryFill] = Field(default_factory=list)


def _invalid_guide_reply(reason: str, field: str | None = None) -> ApiError:
    detail = {"reason": reason}
    if field:
        detail["field"] = field
    return ApiError(502, "INVALID_GUIDE_RESPONSE", "模型返回的指导书规划或正文未通过校验。", detail)


def validate_outline(sections: list[OutlineSection], result_ids: set[str], code_ids: set[str] | None = None,
                     *, from_model: bool = False, slots_schema: list[TemplateSlotSpec] | None = None) -> None:
    used_ids: set[str] = set()
    used_images: set[str] = set()
    used_code: set[str] = set()
    available_code = code_ids or set()
    targets = {slot.slot_id: slot for slot in slots_schema or () if can_plan_in_slot(slot)}
    for section in sections:
        reason = ""
        slot = targets.get(section.target_slot_id)
        if (not SAFE_ID.fullmatch(section.section_id) or section.section_id in used_ids or
                not section.title.strip() or not section.title.isprintable() or contains_prose_code_fragment(section.title)):
            reason = "invalid_or_duplicate_section"
        elif slots_schema is not None and slot is None:
            reason = "missing_or_unavailable_target_slot"
        elif slots_schema is None and section.target_slot_id is not None:
            reason = "unexpected_target_slot"
        elif slot and section.assigned_img_ids and not slot_permits_figures(slot):
            reason = "target_slot_rejects_images"
        elif slot and section.assigned_code_ids and not slot_permits_code(slot):
            reason = "target_slot_rejects_code"
        elif slot and section.needs_table and not slot_permits_tables(slot):
            reason = "target_slot_rejects_tables"
        elif len(section.assigned_img_ids) != len(set(section.assigned_img_ids)) or (
            set(section.assigned_img_ids) - result_ids or used_images.intersection(section.assigned_img_ids)
        ):
            reason = "unknown_or_duplicate_result_image"
        elif len(section.assigned_code_ids) != len(set(section.assigned_code_ids)) or (
            set(section.assigned_code_ids) - available_code or used_code.intersection(section.assigned_code_ids)
        ):
            reason = "unknown_or_duplicate_code_assignment"
        if reason:
            if from_model:
                raise _invalid_guide_reply(reason, section.section_id)
            raise ApiError(422, "INVALID_GUIDE_OUTLINE", "大纲子题、模版槽位或素材分配无效。",
                           {"section_id": section.section_id, "target_slot_id": section.target_slot_id, "reason": reason})
        used_ids.add(section.section_id)
        used_images.update(section.assigned_img_ids)
        used_code.update(section.assigned_code_ids)


def _structured_reply(model, payload):
    try:
        result = model.model_validate(payload, strict=True)
    except ValidationError as error:
        field = ".".join(map(str, error.errors(include_input=False)[0]["loc"]))
        raise _invalid_guide_reply("invalid_structure", field) from None
    if result.model_dump(mode="json", exclude_unset=True) != payload:
        raise _invalid_guide_reply("unexpected_field")
    return result


def _messages(
    req: PlanOutlineRequest | GenerateDraftRequest,
    layers: list[PromptLayerPreview], pages: list[GuidePageInput], image_paths: list[Path],
) -> list[ChatCompletionMessageParam]:
    blocks = [f"{layer.title}\n{layer.content}" for layer in layers]
    parts: list[ChatCompletionContentPartParam] = [{"type": "text", "text": block} for block in blocks[2:]]
    planning = isinstance(req, PlanOutlineRequest)
    for page in pages:
        parts.append({"type": "text", "text": f"仅供参考的指导书 {page.filename} 第 {page.page_num} 页。"})
        parts.append({"type": "image_url", "image_url": {
            "url": _image_data_url(page.image_path, "guide", max_edge=1024), "detail": "high",
        }})
    for index, (image, path) in enumerate(zip(req.images, image_paths, strict=True), 1):
        parts.append({"type": "text", "text": "实验结果" + image_label(index, image.img_id)})
        parts.append({"type": "image_url", "image_url": {
            "url": _image_data_url(path, image.img_id, max_edge=512 if planning else 1600),
            "detail": "low" if planning else "high",
        }})
    return [{"role": "system", "content": "\n\n".join(blocks[:2])}, {"role": "user", "content": parts}]


def _complete(settings, req, layers, pages, image_paths):
    if not has_provider_credentials(settings) or not settings.vision_model.strip():
        raise ApiError(503, "VLM_NOT_CONFIGURED", "请在设置中填写 API Key 和视觉模型。")
    return request_json_completion(settings, settings.vision_model, _messages(req, layers, pages, image_paths),
                                   invalid=_invalid_guide_reply)


def plan_outline(
    settings: AppSettings, req: PlanOutlineRequest, layers: list[PromptLayerPreview],
    pages: list[GuidePageInput], image_paths: list[Path],
    *, slots_schema: list[TemplateSlotSpec] | None = None,
) -> list[OutlineSection]:
    reply = _structured_reply(_OutlineReply, _complete(settings, req, layers, pages, image_paths))
    validate_outline(reply.outline, {image.img_id for image in req.images}, {asset.code_id for asset in req.code_assets},
                     from_model=True, slots_schema=slots_schema)
    return [item.model_copy(update={"level": 2}) for item in reply.outline] if slots_schema is not None else reply.outline


def _validate_content(req: GenerateDraftRequest, section: OutlineSection, answer: _SectionReply, slot: TemplateSlotSpec | None) -> None:
    field = f"planned_sections.{section.section_id}.content"
    validate_text(answer.content, field, req.generation_options, invalid=_invalid_guide_reply)
    for marker in _MARKER.finditer(answer.content):
        if not 0 < len(marker[2].strip()) <= 12 or re.search(r"[、，；;,\[：:]", marker[2]):
            raise _invalid_guide_reply("invalid_short_placeholder", field)
        if marker[1] == "待补充" and not section.requirement_summary.strip() and not (slot and slot.slot_role == "code"):
            raise _invalid_guide_reply("placeholder_without_requirement", field)
    meaningful = _MARKER.sub("", answer.content)
    if slot:
        if slot.slot_role == "code" or slot.code_only_hint:
            if not is_brief_slot_text(meaningful):
                raise _invalid_guide_reply("code_slot_requires_brief_text", field)
            return
        if not answer.content.strip() and (section.assigned_img_ids or section.assigned_code_ids or answer.tables or answer.code_blocks):
            return
    if not answer.content.strip():
        raise _invalid_guide_reply("empty_section", field)
    count = sum(any(character.isalnum() for character in part) for part in _SENTENCE_END.split(meaningful))
    if req.verbosity == "concise" and not (1 if slot else 2) <= count <= 4:
        reason = "concise_requires_one_to_four_sentences" if slot else "concise_requires_two_to_four_sentences"
        raise _invalid_guide_reply(reason, field)


def generate_planned_draft(
    settings: AppSettings, req: GenerateDraftRequest, layers: list[PromptLayerPreview],
    pages: list[GuidePageInput], image_paths: list[Path],
    *, slots_schema: list[TemplateSlotSpec] | None = None, summary_model: str | None = None,
    summary_settings: AppSettings | None = None,
) -> LabReportDraft:
    targets_by_id = {slot.slot_id: slot for slot in slots_schema or () if can_plan_in_slot(slot)}
    reply = _structured_reply(_DraftReply, _complete(settings, req, layers, pages, image_paths))
    if slots_schema is None and reply.slot_summaries:
        raise _invalid_guide_reply("unexpected_slot_summary")
    if [answer.section_id for answer in reply.planned_sections] != [section.section_id for section in req.outline]:
        raise _invalid_guide_reply("outline_order_or_membership_changed")
    filled: list[PlannedSectionContent] = []
    code_targets = []
    for section, answer in zip(req.outline, reply.planned_sections, strict=True):
        slot = targets_by_id.get(section.target_slot_id)
        if slots_schema is not None and slot is None:
            raise _invalid_guide_reply("missing_or_unavailable_target_slot", section.section_id)
        level = 2 if slot else section.level
        if answer.title not in {None, section.title} or answer.level not in {None, section.level, level}:
            raise _invalid_guide_reply("outline_title_or_level_changed", section.section_id)
        if answer.target_slot_id not in {None, section.target_slot_id}:
            raise _invalid_guide_reply("locked_target_slot_changed", section.section_id)
        _validate_content(req, section, answer, slot)
        figures = {figure.img_id: figure for figure in answer.figures}
        if len(figures) != len(answer.figures) or figures.keys() - set(section.assigned_img_ids) or (
            slot and answer.figures and not slot_permits_figures(slot)
        ):
            raise _invalid_guide_reply("non_result_image_or_locked_assignment_changed", section.section_id)
        for figure in answer.figures:
            validate_text(figure.caption, f"planned_sections.{section.section_id}.caption", req.generation_options,
                          invalid=_invalid_guide_reply)
        if answer.tables and (not section.needs_table or (slot and not slot_permits_tables(slot))):
            raise _invalid_guide_reply("table_outside_outline", section.section_id)
        validate_tables(answer.tables, f"planned_sections.{section.section_id}.tables", req.generation_options,
                        has_images=bool(section.assigned_img_ids), invalid=_invalid_guide_reply)
        part = PlannedSectionContent(
            section_id=section.section_id, title=section.title, level=level, content=answer.content,
            figures=[figures.get(key, FigureRef(img_id=key, caption="实验结果")) for key in section.assigned_img_ids],
            tables=answer.tables, code_blocks=answer.code_blocks,
        )
        filled.append(part)
        code_targets.append(CodeTarget(section.section_id, part, allowed=not slot or slot_permits_code(slot),
                                       author_requested=guide_item_requests_code(section, slot)))
    hydrate_code_blocks(req, code_targets, _invalid_guide_reply,
                        locked={section.section_id: section.assigned_code_ids for section in req.outline})
    slots = []
    if slots_schema is not None:
        summary_ids = {slot.slot_id for slot in slots_schema if slot.enabled and slot.slot_role == "summary"}
        summaries = {}
        for summary in reply.slot_summaries:
            if summary.slot_id not in summary_ids or summary.slot_id in summaries:
                raise _invalid_guide_reply("unknown_or_duplicate_summary_slot", summary.slot_id)
            summaries[summary.slot_id] = summary.content
        grouped: dict[str, list[PlannedSectionContent]] = {}
        for section, part in zip(req.outline, filled, strict=True):
            slot = targets_by_id[section.target_slot_id]
            if slot.slot_role == "code" and not (part.content.strip() or part.code_blocks or req.generation_options.allow_ai_write_code):
                part.content = "[待补充: 核心代码]"
            grouped.setdefault(slot.slot_id, []).append(part)
        slots = [TemplateSlotContent.model_validate({
            **slot.model_dump(), "sub_items": grouped.get(slot.slot_id, []),
            "content": cover_slot_value(slot, req.title, req.cover_meta) or summaries.get(slot.slot_id, ""),
            "accepts_images": slot_permits_figures(slot), "allow_code": slot_permits_code(slot),
        }) for slot in slots_schema if slot.enabled]
        summary_client = summary_settings or settings
        complete_slot_summaries(slots, slots_schema, req.generation_options,
                                summary_client, summary_model or summary_client.refine_model, complete=request_json_completion)
    stamp = datetime.now(timezone.utc).isoformat()
    return LabReportDraft(
        draft_id=f"draft_{uuid4().hex}", title=req.title, created_at=stamp, updated_at=stamp, template_id=req.template_id,
        mode="template_slots" if slots_schema is not None else "guide_planned", verbosity=req.verbosity,
        planned_sections=filled if slots_schema is None else [], slots=slots, cover_meta=req.cover_meta,
        generation_options=req.generation_options,
    )
