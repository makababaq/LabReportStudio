"""Identify and re-address the original containers of a multipart Word template."""

import re
from dataclasses import dataclass

from .errors import ApiError
from .schemas import TemplateSlotSpec


_NUMBER = r"[一二三四五六七八九十百零〇两壹贰叁肆伍陆柒捌玖拾0-9]+"
_PARENT = re.compile(rf"^(?:实验\s*(?:第\s*)?{_NUMBER}(?![0-9一二三四五六七八九十])(?!\s*(?:名称|题目|项目名|成绩|报告表|实验报告))|第\s*{_NUMBER}\s*章)")
_SUBTITLE = re.compile(rf"^(?:{_NUMBER}\s*[、.．:：]|[（(]\s*{_NUMBER}\s*[）)])\s*\S")
_SUMMARY_ARTIFACT = re.compile(rf"^({_NUMBER}[、.．]\s*实验小结)1$")
_ROLE = (
    ("code", re.compile(r"程序|代码|源码|算法\s*实现")),
    ("result", re.compile(r"结果|现象|波形|数据|仿真|截图")),
    ("summary", re.compile(r"小结|总结|体会|思考|讨论")),
)
_ATTACH_IMAGE_GUIDE = re.compile(r"[（(]\s*(?:请)?(?:在)?此处附(?:上)?(?:截图|图片|图表|照片|实验图)\s*[）)]")


def parent_heading(text: str) -> str:
    return text if 0 < len(text) <= 120 and _PARENT.match(text) and not re.search(r"[。！？]$", text) else ""


def is_subtitle(text: str) -> bool:
    return 0 < len(text) <= 80 and bool(_SUBTITLE.match(text)) and not re.search(r"[。！？；]$", text)


def heading_key(text: str) -> str:
    return re.sub(r"\s+", "", text).rstrip("：:").translate(str.maketrans("（）", "()"))


def legacy_summary_text(text: str) -> str | None:
    match = _SUMMARY_ARTIFACT.fullmatch(text)
    return match[1] if match else None


def slot_policy(label: str, *, field: str | None, image_room: bool) -> dict:
    if field and field.startswith("cover_meta."):
        return {"slot_role": "cover_meta", "cover_meta_key": field.removeprefix("cover_meta."),
                "accepts_images": False, "allow_code": False}
    role = next((role for role, pattern in _ROLE if pattern.search(label)), "general")
    return {
        "slot_role": role,
        "accepts_images": image_room and role not in {"code", "summary"},
        "allow_code": role not in {"result", "summary"} and field != "title",
        "code_only_hint": role == "code",
    }


def has_slot_content(value) -> bool:
    return bool(value.content.strip() or value.figures or value.tables or value.code_blocks or value.sub_items)


def slot_payloads(value):
    return (value, *value.sub_items)


@dataclass(frozen=True)
class ParagraphMark:
    index: int
    text: str
    replaceable: bool
    in_table: bool = False
    heading: bool = False
    prompt: bool = False


@dataclass(frozen=True)
class HeadingSlot:
    index: int
    text: str
    parent: str
    prompt_indexes: tuple[int, ...]


def hierarchy_slots(paragraphs: list[ParagraphMark]) -> tuple[list[HeadingSlot], set[int]]:
    """Return editable sections and headings whose complete body has been checked."""
    slots = []
    checked = set()
    parent = ""
    heading = None
    body = []

    def finish():
        if heading is not None and all(paragraph.replaceable for paragraph in body):
            slots.append(HeadingSlot(heading.index, heading.text, parent,
                                     tuple(paragraph.index for paragraph in body if paragraph.prompt)))

    for paragraph in paragraphs:
        if paragraph.in_table:
            if heading is not None:
                body.append(paragraph)
            continue
        if title := parent_heading(paragraph.text):
            finish()
            parent, heading, body = title, None, []
            checked.add(paragraph.index)
        elif parent and is_subtitle(paragraph.text):
            finish()
            heading, body = paragraph, []
            checked.add(paragraph.index)
        elif paragraph.heading and heading is not None and not paragraph.replaceable:
            # Another identifiable title bounds this subsection. Unstyled prose is retained below.
            finish()
            heading, body = None, []
        elif heading is not None:
            body.append(paragraph)
    finish()
    return slots, checked


def match_heading_slot(spec: TemplateSlotSpec, candidates: list[HeadingSlot]) -> HeadingSlot:
    locator = spec.locator
    assert isinstance(locator, dict)
    index, title = locator.get("para_idx"), locator.get("anchor_text")
    if type(index) is int and index >= 1 and isinstance(title, str) and title:
        matches = [slot for slot in candidates if heading_key(title) in heading_key(slot.text)
                   and heading_key(slot.parent) == heading_key(spec.parent_heading)]
        exact = next((slot for slot in matches if slot.index == index), None)
        nearby = [slot for slot in matches if abs(slot.index - index) <= 12]
        if exact or len(nearby) == 1:
            return exact or nearby[0]
    raise ApiError(422, "INVALID_TEMPLATE_SLOT", "找不到原实验标题下的可写槽位，请刷新模板。", {"slot_id": spec.slot_id})
