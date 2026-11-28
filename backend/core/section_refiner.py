"""Revise report text with the configured refinement model."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from openai.types.chat import ChatCompletionMessageParam
from pydantic import BaseModel, ValidationError

from .code_fidelity import is_code_excerpt, is_plain_authored_code, is_wrapped_code_answer
from .errors import ApiError
from .model_routing import has_provider_credentials, supports_image_input
from .prompt_builder import (
    REFINE_GUIDE_IMAGE_EDGE, _estimate_image_tokens, build_refine_chat_messages, build_refine_prompt,
    estimate_text_tokens, is_text_drafting_turn,
)
from .rich_text import Math, math_parts
from .sanitizer import strip_ai_code, strip_ai_table, strip_ai_text
from .schemas import AppSettings, RefineChatRequest, RefineChatResponse, RefineSectionRequest, RefineSectionResponse, SkillItem
from .vlm_client import (
    decode_completion_json, invalid_code_completion, request_code_completion, request_json_completion, validate_tables, validate_text,
)

if TYPE_CHECKING:
    from .guide_parser import GuidePageInput

_READING = re.compile(
    r"(?:([+-])[ \t]*)?((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE]([+-]?\d+))?"
)
_MULTIPLICATION_EXPONENT = re.compile(
    r"(\d+(?:\.\d+)?|\.\d+)\s*(?:\\,\s*)?(?:×|\\times\b|\\cdot\b)\s*10"
    r"\s*\^\s*(?:\{\s*([+-]?\d+)\s*\}|([+-]?\d+))"
)
_MATH_INDEX = re.compile(r"[_^]\s*(?:\{\s*[+-]?\d+\s*\}|[+-]?\d+)")
_STRUCTURAL_NUMBER = re.compile(
    r"^[ \t]*(?:>[ \t]*)*(?:[(（]?[0-9]{1,9}[)）、][ \t]*|[0-9]{1,9}\.[ \t]+)"
    r"|(?:图(?:片)?|表|Fig(?:ure)?\.?|Table)[ \t]*\d+(?:[-.]\d+)*(?![\d.])",
    re.IGNORECASE | re.MULTILINE,
)
_NUMERIC_CHARACTERS = str.maketrans("０１２３４５６７８９．−－＋", "0123456789.--+")
_CODE_FENCE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})", re.MULTILINE)
_CHAT_PREAMBLE = re.compile(
    r"^(?:好的|当然(?:可以)?)(?=$|[\s，,。！!：:])"
    r"|^以下是[^\n。！？]{0,24}(?:[：:]|\r?\n)"
    r"|^(?:修改|润色|改写)(?:如下|后(?:的)?(?:版本|结果|内容|文本))(?=$|[\s：:])"
)
_WRAPPING_QUOTES = frozenset({('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’"), ("「", "」"), ("『", "』")})
_CODE_CHAT_TAGS = re.compile(r"<reply>(?P<reply>.*?)</reply>\s*<code>(?P<source>.*)</code>", re.DOTALL)
_CODE_CHAT_REPLY_ONLY = re.compile(r"<reply>(?P<reply>.*?)</reply>", re.DOTALL)
_CODE_CHAT_FENCE = re.compile(
    r"^[ \t]*(?P<fence>`{3,}|~{3,})(?:[ \t]*[\w+.-]+)?[ \t]*\r?\n"
    r"(?P<source>.*?)^[ \t]*(?P=fence)[ \t]*(?=\r?$)",
    re.MULTILINE | re.DOTALL,
)


class _RefineChatReply(BaseModel, extra="forbid"):
    assistant_reply: str
    revised_text: str


def _invalid_refinement(reason: str, field: str | None = None) -> ApiError:
    detail = {"reason": reason}
    if field is not None:
        detail["field"] = field
    return ApiError(502, "INVALID_REFINE_RESPONSE", "润色模型返回的章节未通过校验。", detail)


def _numeric_literals(text: str) -> set[str]:
    def scientific_notation(match: re.Match[str]) -> str:
        coefficient, braced_exponent, exponent = match.groups()
        return f"{coefficient}e{braced_exponent or exponent}"

    clean = _MULTIPLICATION_EXPONENT.sub(scientific_notation, text.translate(_NUMERIC_CHARACTERS))
    # List and figure/table numbers and math indices label structure. Numeric
    # readings inside math delimiters, including scientific notation, still count.
    parts = [
        _MATH_INDEX.sub("", part.formula) if isinstance(part, Math) else _STRUCTURAL_NUMBER.sub("", part)
        for part in math_parts(clean)
    ]
    values = set()
    for part in parts:
        for sign, mantissa, exponent in _READING.findall(part):
            digits = mantissa.replace(",", "")
            if digits.startswith("."):
                digits = "0" + digits
            if exponent:
                magnitude = exponent.lstrip("+-").lstrip("0") or "0"
                exponent_sign = "-" if magnitude != "0" and exponent.startswith("-") else ""
                exponent = f"e{exponent_sign}{magnitude}"
            values.add(f"{sign}{digits}{exponent}")
    return values


def _validate_source_numbers(req: RefineSectionRequest, result: RefineSectionResponse) -> None:
    original = _numeric_literals(strip_ai_text(req.original_text))
    revised = _numeric_literals(result.revised_text)
    for table in result.extracted_tables:
        revised.update(_numeric_literals(table.caption))
        for header in table.headers:
            revised.update(_numeric_literals(header))
        for row in table.rows:
            for cell in row:
                revised.update(_numeric_literals(cell))
    if original != revised:
        raise _invalid_refinement("source_numbers_changed")


def refine_section(
    settings: AppSettings, req: RefineSectionRequest, skills: list[SkillItem]
) -> RefineSectionResponse:
    model = settings.refine_model.strip()
    if not (has_provider_credentials(settings) and model):
        raise ApiError(503, "REFINE_NOT_CONFIGURED", "请在设置中填写 API Key 和润色模型。")
    system, user = build_refine_prompt(req, skills)
    payload = request_json_completion(
        settings, model,
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        invalid=_invalid_refinement,
        refinement=True,
    )
    try:
        result = RefineSectionResponse.model_validate(payload, strict=True)
    except ValidationError as exc:
        field = ".".join(map(str, exc.errors(include_input=False)[0]["loc"]))
        raise _invalid_refinement("invalid_refine_json", field or None) from None
    if payload != result.model_dump(mode="json", exclude_unset=True):
        raise _invalid_refinement("unexpected_refine_field")
    if result.section_key != req.section_key:
        raise _invalid_refinement("unexpected_section_key", "section_key")
    result = result.model_copy(update={
        "revised_text": strip_ai_text(result.revised_text),
        "extracted_tables": [strip_ai_table(table) for table in result.extracted_tables],
    })
    if strip_ai_text(req.original_text).strip() and not result.revised_text.strip():
        raise _invalid_refinement("empty_revised_text", "revised_text")

    options = req.generation_options
    validate_text(result.revised_text, "revised_text", options, section_content=True, invalid=_invalid_refinement)
    validate_tables(result.extracted_tables, "extracted_tables", options, has_images=False, invalid=_invalid_refinement)
    _validate_source_numbers(req, result)
    return result


def _validate_chat_revision(req: RefineChatRequest, revised_text: str) -> None:
    source = strip_ai_text(req.current_candidate_text).strip()
    text = revised_text.strip()
    if source and not text:
        raise _invalid_refinement("empty_revised_text", "revised_text")
    quotes = (text[:1], text[-1:])
    has_added_quotes = quotes in _WRAPPING_QUOTES and quotes != (source[:1], source[-1:])
    if _CODE_FENCE.search(text) or _CHAT_PREAMBLE.match(text) or has_added_quotes:
        raise _invalid_refinement("unwanted_revised_text_wrapper", "revised_text")
    validate_text(revised_text, "revised_text", req.generation_options,
                  section_content=req.scope == "block", invalid=_invalid_refinement)
    new_numbers = _numeric_literals(revised_text)
    if is_text_drafting_turn(req):
        if not new_numbers <= _numeric_literals(strip_ai_text(req.section_context or "")):
            raise _invalid_refinement("unsupported_drafted_numbers", "revised_text")
    elif _numeric_literals(source) != new_numbers:
        raise _invalid_refinement("source_numbers_changed", "revised_text")


def _parse_code_chat_reply(raw: str, api_key: str) -> _RefineChatReply:
    clean = raw.strip()
    if tags := _CODE_CHAT_TAGS.fullmatch(clean):
        source = tags["source"]
        # Remove at most one delimiter line break at each end and keep source indentation.
        source = source.removeprefix("\r\n") if source.startswith("\r\n") else source.removeprefix("\n")
        source = source.removesuffix("\r\n") if source.endswith("\r\n") else source.removesuffix("\n")
        result = _RefineChatReply(assistant_reply=tags["reply"], revised_text=source)
    elif question := _CODE_CHAT_REPLY_ONLY.fullmatch(clean):
        result = _RefineChatReply(assistant_reply=question["reply"], revised_text="")
    else:
        try:
            payload = decode_completion_json(raw, allow_fenced_json=True)
        except (ValueError, RecursionError):
            markdown = _CODE_CHAT_FENCE.search(raw)
            if markdown is None:
                raise invalid_code_completion("invalid_code_protocol", raw=raw, api_key=api_key) from None
            reply = "\n\n".join(part.strip() for part in (raw[:markdown.start()], raw[markdown.end():]) if part.strip())
            result = _RefineChatReply(assistant_reply=reply or "已返回代码。", revised_text=markdown["source"])
        else:
            try:
                result = _RefineChatReply.model_validate(payload, strict=True)
            except ValidationError as error:
                field = ".".join(map(str, error.errors(include_input=False)[0]["loc"]))
                raise invalid_code_completion("invalid_code_json", raw=raw, api_key=api_key, field=field or None) from None

    code = result.revised_text
    if wrapped := _CODE_CHAT_FENCE.fullmatch(code.strip("\r\n")):
        code = wrapped["source"]
    elif is_wrapped_code_answer(code):
        raise invalid_code_completion("invalid_code_fence", raw=raw, api_key=api_key, field="revised_text")
    reply = result.assistant_reply.strip()
    if not reply:
        raise invalid_code_completion("empty_assistant_reply", raw=raw, api_key=api_key, field="assistant_reply")
    return _RefineChatReply(assistant_reply=reply, revised_text=code if code.strip() else "")


def _validate_code_chat_revision(req: RefineChatRequest, code: str, *, raw: str, api_key: str) -> None:
    if not code:
        return
    if req.original_text == "":
        language = req.language if req.language and req.language != "text" else req.generation_options.preferred_code_language
        if not is_plain_authored_code(code, language, check_markdown_fences=False):
            raise invalid_code_completion("invalid_authored_code", raw=raw, api_key=api_key, field="revised_text")
    elif not is_code_excerpt(strip_ai_code(req.current_candidate_text, req.language or ""), code, req.language or "text"):
        raise invalid_code_completion("source_code_changed", raw=raw, api_key=api_key, field="revised_text")


def _chat_input_tokens(messages: list[ChatCompletionMessageParam], pages: list[GuidePageInput]) -> int:
    text_messages = []
    for message in messages:
        body = message["content"]
        if isinstance(body, list):
            body = [part for part in body if part["type"] == "text"]
        text_messages.append({"role": message["role"], "content": body})
    image_tokens = sum(_estimate_image_tokens(page.image_path, page.guide_id, max_edge=REFINE_GUIDE_IMAGE_EDGE)
                       for page in pages if not page.text.strip())
    return estimate_text_tokens(json.dumps(text_messages, ensure_ascii=False)) + image_tokens


def _request_text_refinement(
    settings: AppSettings, model: str, req: RefineChatRequest, messages: list[ChatCompletionMessageParam],
) -> _RefineChatReply:
    payload = request_json_completion(
        settings, model, messages, invalid=_invalid_refinement, refinement=True, allow_fenced_json=True,
    )
    try:
        result = _RefineChatReply.model_validate(payload, strict=True)
    except ValidationError as exc:
        field = ".".join(map(str, exc.errors(include_input=False)[0]["loc"]))
        raise _invalid_refinement("invalid_refine_json", field or None) from None
    revised_text = strip_ai_text(result.revised_text)
    _validate_chat_revision(req, revised_text)
    reply = result.assistant_reply.strip()
    if not reply:
        raise _invalid_refinement("empty_assistant_reply", "assistant_reply")
    return _RefineChatReply(assistant_reply=reply, revised_text=revised_text)


def refine_chat(
    settings: AppSettings,
    model: str,
    req: RefineChatRequest,
    skills: list[SkillItem],
    *,
    guide_pages: list[GuidePageInput] | None = None,
    contexts: list[dict] | None = None,
) -> RefineChatResponse:
    if req.target_type == "code" and req.original_text == "" and not req.generation_options.allow_ai_write_code:
        raise ApiError(422, "AI_CODE_WRITING_DISABLED", "请先启用代码编写，或使用校对台的「编写代码」。")
    if not (has_provider_credentials(settings) and model):
        label = "代码模型" if req.target_type == "code" else "润色模型"
        raise ApiError(503, "REFINE_NOT_CONFIGURED", f"请在设置中填写 API Key 和{label}。")
    include_guide_images = req.target_type == "code" and supports_image_input(settings, model)
    messages = build_refine_chat_messages(
        req, skills, guide_pages=guide_pages, contexts=contexts, include_guide_images=include_guide_images,
    )
    if req.target_type == "code":
        raw = request_code_completion(settings, model, messages)
        result = _parse_code_chat_reply(raw, settings.api_key)
        language = req.language or ""
        if language in {"", "text"} and req.original_text == "":
            language = req.generation_options.preferred_code_language
        result.revised_text = strip_ai_code(result.revised_text, language)
        _validate_code_chat_revision(req, result.revised_text, raw=raw, api_key=settings.api_key)
    else:
        result = _request_text_refinement(settings, model, req, messages)
    return RefineChatResponse(
        assistant_reply=strip_ai_text(result.assistant_reply).strip() or "已整理内容。", revised_text=result.revised_text,
        model_used=model, estimated_tokens=_chat_input_tokens(
            messages, (guide_pages or []) if include_guide_images else [],
        ),
    )
