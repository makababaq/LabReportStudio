"""Authoritative capabilities and cover bindings for physical template slots."""

import re

from .schemas import CoverMeta, LabReportDraft, TemplateItem, TemplateSlotContent, TemplateSlotSpec


_UNSTRUCTURED_CELL_LABEL = re.compile(r"表格\s*\d+\s*第\d+行第\d+列")


def cover_slot_key(slot: TemplateSlotSpec) -> str | None:
    key = slot.cover_meta_key or slot.sample_style.get("cover_field")
    if isinstance(key, str):
        key = key.removeprefix("cover_meta.")
        if key == "title" or key in CoverMeta.model_fields:
            return key
    return None


def is_cover_slot(slot: TemplateSlotSpec) -> bool:
    return slot.slot_role == "cover_meta" or cover_slot_key(slot) is not None


def cover_slot_value(slot: TemplateSlotSpec, title: str, cover: CoverMeta) -> str | None:
    key = cover_slot_key(slot)
    if key is None:
        return None
    return " ".join((title if key == "title" else getattr(cover, key)).splitlines())


def resolve_slot_content(
    draft: LabReportDraft, slot: TemplateSlotSpec, saved: TemplateSlotContent | None = None,
) -> TemplateSlotContent | None:
    text = cover_slot_value(slot, draft.title, draft.cover_meta)
    if text is None:
        return saved
    if saved is not None:
        if not text and cover_slot_key(slot) not in draft.cover_meta.model_fields_set:
            text = saved.content
        return saved.model_copy(update={"content": text, "figures": [], "tables": [], "code_blocks": [], "sub_items": []})
    if text:
        return TemplateSlotContent.model_validate({**slot.model_dump(), "content": text})
    return None


def inline_slot(slot: TemplateSlotSpec) -> bool:
    return slot.slot_type == "inline_blank" or bool(slot.sample_style.get("inline"))


def can_plan_in_slot(slot: TemplateSlotSpec) -> bool:
    return slot.enabled and not (is_cover_slot(slot) or inline_slot(slot))


def slot_permits_figures(slot: TemplateSlotSpec) -> bool:
    return slot.accepts_images and slot_permits_tables(slot)


def slot_permits_tables(slot: TemplateSlotSpec) -> bool:
    return slot.slot_role in {"general", "result"} and not (is_cover_slot(slot) or inline_slot(slot))


def slot_permits_code(slot: TemplateSlotSpec) -> bool:
    return slot.allow_code and slot.slot_role in {"general", "code"} and not is_cover_slot(slot)


def structured_body_slot_count(slots: list[TemplateSlotSpec]) -> int:
    return sum(
        slot.slot_type in {"after_paragraph", "table_cell"} and not is_cover_slot(slot)
        and not _UNSTRUCTURED_CELL_LABEL.fullmatch((slot.detected_label or slot.label).rsplit(" > ", 1)[-1].strip())
        for slot in slots
    )


def guide_slot_specs(template: TemplateItem) -> list[TemplateSlotSpec] | None:
    if template.mode != "template_slots":
        return None
    fine = template.layout_mode == "fine_slots"
    stale_word_layout = template.engine in {"doc_native", "docx"} and structured_body_slot_count(template.slots_schema) >= 2
    return [slot for slot in template.slots_schema if slot.enabled] if fine or stale_word_layout else None
