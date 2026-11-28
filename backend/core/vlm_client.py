"""Call a configured OpenAI-compatible model and validate its laboratory draft."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
from uuid import uuid4

from openai import APIConnectionError, APIError as OpenAIError, APIStatusError, APITimeoutError, Omit, OpenAI
from openai.types.chat import ChatCompletion, ChatCompletionMessageParam
from openai.types.chat.chat_completion_content_part_param import ChatCompletionContentPartParam
from pydantic import BaseModel, Field, ValidationError

from .code_blocks import CodeTarget, allows_slot_authoring, contains_prose_code_fragment, hydrate_code_blocks, is_brief_slot_text, requests_original_code
from .errors import ApiError
from .model_routing import has_provider_credentials, provider_sdk_key, require_image_support, resolve_route as resolve_route
from .prompt_builder import _image_data_url, build_slot_summary_messages, image_label
from .rich_text import Math, SUBHEADING, math_parts
from .schemas import (
    AppSettings, CodeBlock, FigureRef, GenerateDraftRequest, GenerationOptions, LabReportDraft, PlannedSectionContent,
    PromptLayerPreview, StructuredTable, TemplateSlotContent, TemplateSlotSpec,
)
from .slot_scope import cover_slot_value, inline_slot, is_cover_slot, slot_permits_code, slot_permits_figures, slot_permits_tables

_SECTION_NAMES = ("objective", "principle", "data_analysis", "conclusion_and_error")
_TABLE_DIVIDER = re.compile(r"\|?(?:[ \t]*:?-+:?[ \t]*\|)*[ \t]*:?-+:?[ \t]*\|?")
_PIPE_ROW = re.compile(r"\|[^|\n]+(?:\|[^|\n]+)+\|")
_BLOCKQUOTE_PREFIX = re.compile(r"^(?:>[ \t]*)+")
_HTML_TABLE = re.compile(r"<table(?:\s|>)", re.IGNORECASE)
_INLINE_IMAGE = re.compile(r"!\[[^\]\n]*\](?:\(|\[)|<img(?:\s|/?>)", re.IGNORECASE)
_ATX_HEADING = re.compile(r"^#+(?:\s|$)")
_BOLD_HEADING = re.compile(r"(?P<marker>\*\*|__)(?=\S).+?(?<=\S)(?P=marker)[：:\s]*")
_SETEXT_UNDERLINE = re.compile(r"=+|-+")
_HTML_HEADING = re.compile(r"<h[1-6](?:\s|>)", re.IGNORECASE)
_PROSE_CODE_FENCE = re.compile(r"`{3,}|^[ \t]*(?:>[ \t]*)*~{3,}", re.MULTILINE)
_PLACEHOLDER = re.compile(r"\[(待补充|待确认)\s*[:：]\s*([^\]\r\n]*)\]")
_UNWRAPPED_FORMULA = re.compile(
    r"\\(?:begin\s*\{(?:equation|align|gather|multline|displaymath|eqnarray|cases)\*?\}"
    r"|(?:frac|dfrac|tfrac|sqrt|mathrm|sum|int)(?![a-zA-Z]))"
    r"|(?<![a-zA-Z0-9_])(?:[a-zA-Z][a-zA-Z0-9_]{0,6}|[Α-Ωα-ω])\s*[=≈≠≤≥]\s*"
    r"(?=[a-zA-Z0-9Α-Ωα-ω({\[+\-−])"
)
_FENCED_JSON = re.compile(
    r"[ \t]*(?P<fence>`{3,}|~{3,})(?:[ \t]*json)?[ \t]*\r?\n(?P<body>.*?)\r?\n[ \t]*(?P=fence)[ \t]*",
    re.IGNORECASE | re.DOTALL,
)


def _messages(
    layers: list[PromptLayerPreview], req: GenerateDraftRequest, image_paths: list[Path]
) -> list[ChatCompletionMessageParam]:
    blocks = [f"{layer.title}\n{layer.content}" for layer in layers]
    payload: str | list[ChatCompletionContentPartParam]
    if image_paths:
        payload = [{"type": "text", "text": block} for block in blocks[2:]]
        for index, (image, path) in enumerate(zip(req.images, image_paths, strict=True), 1):
            payload.append({"type": "text", "text": image_label(index, image.img_id)})
            payload.append(
                {"type": "image_url", "image_url": {"url": _image_data_url(path, image.img_id), "detail": "high"}}
            )
    else:
        payload = "\n\n".join(blocks[2:])
    return [
        {"role": "system", "content": "\n\n".join(blocks[:2])},
        {"role": "user", "content": payload},
    ]


def _invalid_response(reason: str, field: str | None = None) -> ApiError:
    detail = {"reason": reason}
    if field is not None:
        detail["field"] = field
    return ApiError(502, "INVALID_VLM_RESPONSE", "视觉模型返回的草稿未通过结构校验。", detail)


def _validate_formula(
    text: str,
    path: str,
    options: GenerationOptions,
    invalid: Callable[[str, str], ApiError] = _invalid_response,
) -> None:
    if options.include_formulas:
        return
    if _UNWRAPPED_FORMULA.search(text) or any(isinstance(part, Math) for part in math_parts(text)):
        raise invalid("formulas_disabled", path)


def validate_text(
    text: str,
    path: str,
    options: GenerationOptions,
    *,
    section_content: bool = False,
    invalid: Callable[[str, str], ApiError] = _invalid_response,
) -> None:
    _validate_formula(text, path, options, invalid)
    if _INLINE_IMAGE.search(text):
        raise invalid("inline_image", path)
    if _HTML_TABLE.search(text):
        raise invalid("inline_table", path)
    if _HTML_HEADING.search(text):
        raise invalid("unsupported_heading", path)
    if _PROSE_CODE_FENCE.search(text) or contains_prose_code_fragment(text):
        raise invalid("code_block_outside_code_blocks", path)

    previous = ""
    for raw_line in text.splitlines():
        line = _BLOCKQUOTE_PREFIX.sub("", raw_line.strip())
        if ("|" in previous and _TABLE_DIVIDER.fullmatch(line)) or (
            _PIPE_ROW.fullmatch(previous) and _PIPE_ROW.fullmatch(line)
        ):
            raise invalid("inline_table", path)
        if _ATX_HEADING.match(line):
            if not (section_content and options.allow_subheadings and SUBHEADING.fullmatch(line)):
                raise invalid("unsupported_heading", path)
        elif _BOLD_HEADING.fullmatch(line) or (previous and _SETEXT_UNDERLINE.fullmatch(line)):
            raise invalid("unsupported_heading", path)
        previous = line


def validate_tables(
    tables: list[StructuredTable],
    path: str,
    options: GenerationOptions,
    *,
    has_images: bool,
    invalid: Callable[[str, str], ApiError] = _invalid_response,
) -> None:
    for index, table in enumerate(tables):
        field = f"{path}.{index}"
        if "source" not in table.model_fields_set:
            raise invalid("missing_table_source", field)
        if table.source == "image_extracted" and not (options.extract_image_data_to_table and has_images):
            raise invalid("image_extracted_table_disallowed", field)
        if table.source == "ai_generated" and not options.auto_generate_tables:
            raise invalid("ai_generated_table_disallowed", field)
        _validate_formula(table.caption, f"{field}.caption", options, invalid)
        for header in table.headers:
            _validate_formula(header, f"{field}.headers", options, invalid)
        for row in table.rows:
            for cell in row:
                _validate_formula(cell, f"{field}.rows", options, invalid)


def _validate_draft(draft: LabReportDraft, req: GenerateDraftRequest) -> None:
    if draft.mode != "standard" or draft.slots or draft.planned_sections:
        raise _invalid_response("unexpected_template_slots")
    allowed_images = {image.img_id for image in req.images}
    used_images: set[str] = set()
    options = req.generation_options
    for name in _SECTION_NAMES:
        section = getattr(draft, name)
        _validate_placeholders(section.content, f"{name}.content")
        validate_text(section.content, f"{name}.content", options, section_content=True)
        validate_tables(section.tables, f"{name}.tables", options, has_images=bool(allowed_images))

    for index, item in enumerate(draft.equipment):
        _validate_placeholders(item, f"equipment.{index}")
        validate_text(item, f"equipment.{index}", options)
    for index, step in enumerate(draft.steps):
        field = f"steps.{index}"
        _validate_placeholders(step.step_title, f"{field}.step_title")
        _validate_placeholders(step.description, f"{field}.description")
        validate_text(step.step_title, f"{field}.step_title", options)
        validate_text(step.description, f"{field}.description", options)
        validate_tables(step.tables, f"{field}.tables", options, has_images=bool(allowed_images))
        for position, figure in enumerate(step.figures):
            path = f"{field}.figures.{position}"
            if figure.img_id not in allowed_images:
                raise _invalid_response("unknown_image_reference", f"{path}.img_id")
            if figure.img_id in used_images:
                raise _invalid_response("duplicate_image_reference", f"{path}.img_id")
            used_images.add(figure.img_id)
            _validate_formula(figure.caption, f"{path}.caption", options)
    author_requested = requests_original_code(req)
    block_targets = [CodeTarget(name, getattr(draft, name), author_requested=author_requested) for name in _SECTION_NAMES]
    block_targets.extend(CodeTarget(step.step_id, step, author_requested=author_requested, source_label=step.step_title) for step in draft.steps)
    fallback_target = draft.steps[-1].step_id if draft.steps else "data_analysis"
    hydrate_code_blocks(req, block_targets, _invalid_response, fallback_target=fallback_target)


class _SlotFill(BaseModel, extra="forbid"):
    slot_id: str
    content: str = ""
    figures: list[FigureRef] = Field(default_factory=list)
    tables: list[StructuredTable] = Field(default_factory=list)
    code_blocks: list[CodeBlock] = Field(default_factory=list)


class _SlotReply(BaseModel, extra="forbid"):
    slots: list[_SlotFill]


class SlotSummaryFill(BaseModel, extra="forbid"):
    slot_id: str
    content: str


class _SlotSummaryReply(BaseModel, extra="forbid"):
    slot_summaries: list[SlotSummaryFill]


_SUMMARY_BOUNDARY = re.compile(r"(?<=[。！？!?])\s*|(?<=\.)\s+")
_SUMMARY_NUMBER = re.compile(r"(?<![a-zA-Z0-9_.])[-+−]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?(?![0-9_.])")
_LOGGER = logging.getLogger(__name__)


def _summary_record(slot: TemplateSlotContent) -> dict:
    def describe(block: TemplateSlotContent | PlannedSectionContent) -> dict:
        return {
            "content": _PLACEHOLDER.sub("", block.content).strip()[:1000],
            "figures": [figure.caption.strip()[:240] for figure in block.figures[:8] if figure.caption.strip()],
            "tables": [{"caption": table.caption[:200], "headers": table.headers[:10],
                        "rows": [[cell[:100] for cell in row[:10]] for row in table.rows[:8]]}
                       for table in block.tables[:4]],
            "code_titles": [(code.title or code.filename or code.language)[:200] for code in block.code_blocks[:8]],
        }

    body = describe(slot)
    return {"slot_role": slot.slot_role, "label": slot.label, **body,
            "sub_items": [{"title": part.title, **describe(part)} for part in slot.sub_items[:20]]}


def _has_summary_evidence(record: dict, *, result_only: bool = False) -> bool:
    fields = ("content", "figures", "tables") if result_only else ("content", "figures", "tables", "code_titles")
    return any(block[field] for block in (record, *record["sub_items"]) for field in fields)


def _summary_heading(slot: TemplateSlotSpec) -> str:
    parent, separator, _ = slot.label.partition(" > ")
    return " ".join((slot.parent_heading or (parent if separator else "")).split())


def _summary_sentences(text: str) -> list[str]:
    return [part.strip() for part in _SUMMARY_BOUNDARY.split(text) if any(char.isalnum() for char in part)]


def _summary_matches_record(
    text: str, records: list[dict], options: GenerationOptions, *, other_headings: set[str],
) -> bool:
    if not records or not 2 <= len(_summary_sentences(text)) <= 4 or _PLACEHOLDER.search(text):
        return False
    if any(heading in text for heading in other_headings):
        return False
    actual = set(_SUMMARY_NUMBER.findall(text))
    evidence = set(_SUMMARY_NUMBER.findall(json.dumps(records, ensure_ascii=False)))
    if actual - evidence:
        return False
    try:
        validate_text(text, "slot_summaries.content", options)
    except ApiError:
        return False
    return True


def _summary_from_record(records: list[dict]) -> str:
    results = [record for record in records if record["slot_role"] == "result"]
    methods = (sentence for record in records if record["slot_role"] != "result"
               for block in (record, *record["sub_items"]) for sentence in _summary_sentences(block["content"]))
    extracts = [method] if (method := next(methods, "")) else []
    for record in results:
        for block in (record, *record["sub_items"]):
            result = block["content"] or next(iter(block["figures"]), "") or next(
                (table["caption"] for table in block["tables"] if table["caption"]), "",
            )
            extracts.extend(_summary_sentences(result)[:2])
    if not results:
        extracts.append("本实验尚无可核对的结果记录。")
        if not method:
            extracts.append("现有材料不足以确认实验是否达到预期。")
    elif len(extracts) == bool(method):
        extracts.append("本实验的结果槽位列出了现有图表记录。")
    sentences = list(dict.fromkeys(extracts))[:4]
    if len(sentences) == 1:
        sentences.append("验证结论以当前结果记录可核对的内容为限。")
    return "".join(sentence if sentence.endswith(("。", "！", "？", "!", "?", ".")) else sentence + "。"
                   for sentence in sentences)


def complete_slot_summaries(
    slots: list[TemplateSlotContent], specs: list[TemplateSlotSpec], options: GenerationOptions,
    settings: AppSettings, model: str, *, complete: Callable[..., object] | None = None,
) -> None:
    """Keep valid summaries and send all missing, evidence-backed slots in one lightweight request."""
    active = {spec.slot_id: spec for spec in specs if spec.enabled and not is_cover_slot(spec)}
    scopes = {key: _summary_heading(spec) for key, spec in active.items()}
    explicit_headings = set(scopes.values()) - {""}
    tasks = []
    pending = {}
    for slot in slots:
        spec = active.get(slot.slot_id)
        if spec is None or spec.slot_role != "summary":
            continue
        heading = scopes[slot.slot_id]
        # A legacy template with no parent headings is one group. In a multi-experiment
        # template, an unscoped slot can't borrow evidence from a named experiment.
        records = [
            _summary_record(sibling) for sibling in slots
            if sibling.slot_id in active and scopes[sibling.slot_id] == heading
            and active[sibling.slot_id].slot_role != "summary"
        ] if heading or not explicit_headings else []
        records = [record for record in records if _has_summary_evidence(record)]
        other_headings = explicit_headings - {heading}
        if _summary_matches_record(slot.content, records, options, other_headings=other_headings):
            continue
        slot.content = _summary_from_record(records)
        if any(record["slot_role"] == "result" and _has_summary_evidence(record, result_only=True) for record in records):
            tasks.append({"slot_id": slot.slot_id, "label": slot.label, "parent_heading": heading, "records": records})
            pending[slot.slot_id] = (slot, records, other_headings)
    if not tasks or not model.strip():
        return

    try:
        response = (complete or request_json_completion)(
            settings, model, build_slot_summary_messages(tasks), refinement=True, allow_fenced_json=True,
        )
        reply = _SlotSummaryReply.model_validate(response, strict=True)
    except (ApiError, ValidationError) as error:
        _LOGGER.warning("Slot summary backfill failed (%s); using recorded results.", type(error).__name__)
        return
    seen = set()
    for summary in reply.slot_summaries:
        if summary.slot_id in pending and summary.slot_id not in seen:
            slot, records, other_headings = pending[summary.slot_id]
            if _summary_matches_record(summary.content, records, options, other_headings=other_headings):
                slot.content = summary.content.strip()
            seen.add(summary.slot_id)


def _validate_placeholders(text: str, field: str, *, allow_missing: bool = True) -> None:
    for item in _PLACEHOLDER.finditer(text):
        if not allow_missing and item[1] == "待补充":
            raise _invalid_response("placeholder_without_explicit_requirement", field)
        if not 0 < len(item[2].strip()) <= 12 or re.search(r"[、，；;,\[：:]", item[2]):
            raise _invalid_response("placeholder_exceeds_single_short_phrase", field)


def _validate_slot_reply(payload: object, req: GenerateDraftRequest, specs: list[TemplateSlotSpec]) -> list[TemplateSlotContent]:
    try:
        response = _SlotReply.model_validate(payload, strict=True)
    except ValidationError as error:
        field = ".".join(map(str, error.errors(include_input=False)[0]["loc"]))
        raise _invalid_response("invalid_slot_json", field or None) from None
    if payload != response.model_dump(mode="json", exclude_unset=True):
        raise _invalid_response("unexpected_slot_field")

    known = {item.slot_id: item for item in specs}
    inputs = {image.img_id: image for image in req.images}
    fills = {}
    used = set()
    for index, fill in enumerate(response.slots):
        field = f"slots.{index}"
        spec = known.get(fill.slot_id)
        if spec is None or fill.slot_id in fills:
            raise _invalid_response("unknown_or_duplicate_slot", f"{field}.slot_id")
        if inline_slot(spec) and (fill.tables or "\n" in fill.content or "\r" in fill.content):
            raise _invalid_response("inline_slot_requires_one_line", field)
        if fill.figures and not slot_permits_figures(spec):
            raise _invalid_response("images_not_allowed_in_slot", f"{field}.figures")
        if fill.tables and not slot_permits_tables(spec):
            raise _invalid_response("tables_not_allowed_in_slot", f"{field}.tables")
        _validate_placeholders(fill.content, f"{field}.content", allow_missing=spec.required_fill)
        validate_text(fill.content, f"{field}.content", req.generation_options)
        if (spec.slot_role == "code" or spec.code_only_hint) and not is_brief_slot_text(fill.content):
            raise _invalid_response("code_slot_requires_brief_text", f"{field}.content")
        validate_tables(fill.tables, f"{field}.tables", req.generation_options, has_images=bool(inputs))
        for figure in fill.figures:
            image = inputs.get(figure.img_id)
            if image is None or figure.img_id in used:
                raise _invalid_response("unknown_or_duplicate_image_reference", f"{field}.figures")
            if image.assigned_slot_id not in {None, spec.slot_id}:
                raise _invalid_response("manual_image_assignment_conflict", f"{field}.figures")
            used.add(figure.img_id)
            _validate_formula(figure.caption, f"{field}.figures.caption", req.generation_options)
        fills[fill.slot_id] = fill

    contents = {}
    for spec in specs:
        fill = fills.get(spec.slot_id, _SlotFill(slot_id=spec.slot_id))
        value = cover_slot_value(spec, req.title, req.cover_meta)
        if value is not None:
            fill = fill.model_copy(update={"content": value})
        contents[spec.slot_id] = TemplateSlotContent.model_validate({**spec.model_dump(), **fill.model_dump()})
    for image in req.images:
        if image.assigned_slot_id and image.img_id not in used:
            contents[image.assigned_slot_id].figures.append(FigureRef(img_id=image.img_id, caption="实验记录图"))
    code_targets = [CodeTarget(slot_id, content, allowed=slot_permits_code(known[slot_id]), author_requested=allows_slot_authoring(known[slot_id]),
                               source_label=known[slot_id].label) for slot_id, content in contents.items()]
    fallback = next((spec.slot_id for spec in specs if slot_permits_code(spec) and spec.code_only_hint), None)
    if fallback is None:
        code_slots = [spec.slot_id for spec in specs if allows_slot_authoring(spec)]
        if len(code_slots) == 1:
            fallback = code_slots[0]
    if fallback is None:
        fallback = next((spec.slot_id for spec in specs if slot_permits_code(spec)), None)
    hydrate_code_blocks(req, code_targets, _invalid_response, fallback_target=fallback)
    return list(contents.values())


_CODE_REPLY_MAX_TOKENS = 4096
_CODE_REPLY_ERRORS = {
    "empty_completion": "上游代码模型返回空响应。",
    "empty_message": "上游代码模型返回空响应。",
    "model_refusal": "上游代码模型拒绝了本轮请求。",
    "incomplete_completion": "上游代码模型未完整结束本轮输出。",
    "output_truncated": "代码模型输出疑似被 max_tokens 截断，请缩小本轮任务后重试。",
    "invalid_code_protocol": "代码回复的标签、JSON 和 Markdown 代码块均解析失败。",
    "invalid_code_json": "代码模型返回的 JSON 字段不符合回复协议。",
    "invalid_code_fence": "代码回复包含未闭合的外层 Markdown 代码围栏。",
    "empty_assistant_reply": "代码模型没有提供回复说明或澄清问题。",
    "invalid_authored_code": "代码内容校验失败，请检查是否含解释性正文、虚构运行结果或源码中的裸占位参数。",
    "source_code_changed": "润色结果改变了保留语句的逻辑、变量、寄存器或常量。",
}


def invalid_code_completion(
    reason: str,
    *,
    raw: object = None,
    api_key: str = "",
    field: str | None = None,
    finish_reason: str | None = None,
) -> ApiError:
    excerpt = raw if isinstance(raw, str) else ""
    if secret := api_key.strip():
        excerpt = excerpt.replace(secret, "[已隐藏]")
    detail = {"reason": reason, "raw_excerpt": excerpt[:200]}
    if field is not None:
        detail["field"] = field
    if finish_reason is not None:
        detail["finish_reason"] = finish_reason
    return ApiError(502, "INVALID_REFINE_RESPONSE", _CODE_REPLY_ERRORS[reason], detail)


_REASONING_MODEL = re.compile(
    r"(?:^|[/@:])(?:deepseek-(?:reasoner|r1|flash|v4-flash|v4-pro)|o1|o3)(?:$|[-:.])", re.IGNORECASE,
)
_THINK_TAG_PATTERN = r"<(?P<close>/)?think(?:\s+[^<>]*)?>"
_THINK_TAG = re.compile(_THINK_TAG_PATTERN, re.IGNORECASE)
_TAG_OR_LITERAL = re.compile(
    _THINK_TAG_PATTERN + r"""|(?P<literal>"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'|`(?:\\[\s\S]|[^`\\])*`)""",
    re.IGNORECASE,
)


def strip_reasoning_content(content: str) -> str:
    """Remove explicit scratchpad blocks before parsing or reporting provider text."""
    chunks = []
    position = 0
    depth = 0
    while tag := (_THINK_TAG if depth else _TAG_OR_LITERAL).search(content, position):
        if not depth and tag["literal"] is not None:
            chunks.append(content[position:tag.end()])
            position = tag.end()
            continue
        if not depth:
            chunks.append(content[position:tag.start()])
        if tag["close"]:
            if not depth:
                # A stray closing tag can follow a scratchpad whose opening tag was omitted.
                chunks.clear()
            depth = max(0, depth - 1)
        else:
            depth += 1
        position = tag.end()
    if not depth:
        chunks.append(content[position:])
    return "".join(chunks)


def completion_content(message) -> str:
    content = getattr(message, "content", None)
    # reasoning_content is intentionally never read or concatenated.
    return strip_reasoning_content(content) if isinstance(content, str) else ""


def _parameter_unsupported(error: APIStatusError, parameter: str) -> bool:
    if error.status_code not in {400, 422}:
        return False
    if error.param == parameter and error.code == "unsupported_parameter":
        return True
    message = str(error)
    return bool(re.search(rf"\b{parameter}\b", message, re.IGNORECASE)
                and re.search(r"unsupported|not support|unknown|unrecognized|extra forbidden", message, re.IGNORECASE))


def create_provider_completion(
    client, *, model: str, messages: list[ChatCompletionMessageParam], json_mode: bool = False,
    max_tokens: int | None = None, omit_auth: bool = False,
) -> ChatCompletion:
    """Use the advertised parameters, retrying only explicit compatibility rejections."""
    options = {}
    if omit_auth:
        options["extra_headers"] = {"Authorization": Omit()}
    if json_mode:
        options["response_format"] = {"type": "json_object"}
    if max_tokens is not None:
        options["max_tokens"] = max_tokens
    tried_token_alias = False
    while True:
        try:
            return client.chat.completions.create(model=model, messages=messages, **options)
        except APIStatusError as error:
            if "max_tokens" in options and not tried_token_alias and _parameter_unsupported(error, "max_tokens"):
                options["max_completion_tokens"] = options.pop("max_tokens")
                tried_token_alias = True
            elif ("response_format" in options and _REASONING_MODEL.search(model)
                  and _parameter_unsupported(error, "response_format")):
                options.pop("response_format")
            else:
                raise


def _request_completion(
    settings: AppSettings,
    model: str,
    messages: list[ChatCompletionMessageParam],
    *,
    refinement: bool,
    code_output: bool = False,
) -> ChatCompletion:
    code = "REFINE" if refinement else "VLM"
    label = "代码模型" if code_output else "润色模型" if refinement else "视觉模型"
    if any(
        isinstance(body, list) and any(item.get("type") == "image_url" for item in body)
        for message in messages if (body := message.get("content")) is not None
    ):
        require_image_support(settings, model)
    try:
        with OpenAI(
            base_url=settings.base_url,
            timeout=90.0,
            max_retries=0,
            api_key=provider_sdk_key(settings.api_key),
        ) as client:
            return create_provider_completion(
                client, model=model, messages=messages, json_mode=not code_output,
                max_tokens=_CODE_REPLY_MAX_TOKENS if code_output else None, omit_auth=not settings.api_key,
            )
    except APITimeoutError:
        raise ApiError(504, f"{code}_TIMEOUT", f"{label}请求超时。") from None
    except APIStatusError as exc:
        raise ApiError(502, f"{code}_REQUEST_FAILED", f"{label}服务拒绝了请求。", {"status": exc.status_code}) from None
    except APIConnectionError:
        raise ApiError(502, f"{code}_CONNECTION_ERROR", f"无法连接{label}服务。") from None
    except (OpenAIError, ValueError):
        raise ApiError(502, f"{code}_REQUEST_FAILED", f"{label}服务未能完成请求。") from None


def request_code_completion(
    settings: AppSettings, model: str, messages: list[ChatCompletionMessageParam],
) -> str:
    completion = _request_completion(settings, model, messages, refinement=True, code_output=True)
    choices = getattr(completion, "choices", None)
    if not choices:
        raise invalid_code_completion("empty_completion")
    choice = choices[0]
    finish_reason = getattr(choice, "finish_reason", None)
    message = getattr(choice, "message", None)
    content = completion_content(message)
    if finish_reason == "length":
        reason = "output_truncated"
    elif getattr(message, "refusal", None):
        reason = "model_refusal"
    elif not isinstance(content, str) or not content.strip():
        reason = "empty_message"
    elif finish_reason != "stop":
        reason = "incomplete_completion"
    else:
        return content
    raise invalid_code_completion(reason, raw=content, api_key=settings.api_key, finish_reason=finish_reason)


def decode_completion_json(content: str, *, allow_fenced_json: bool = False) -> object:
    if allow_fenced_json and (wrapped := _FENCED_JSON.fullmatch(content.strip())):
        content = wrapped["body"]
    return json.loads(content)


def request_json_completion(
    settings: AppSettings,
    model: str,
    messages: list[ChatCompletionMessageParam],
    *,
    invalid: Callable[[str], ApiError] = _invalid_response,
    refinement: bool = False,
    allow_fenced_json: bool = False,
) -> object:
    completion = _request_completion(settings, model, messages, refinement=refinement)
    choices = getattr(completion, "choices", None)
    if not choices:
        raise invalid("empty_completion")
    choice = choices[0]
    if getattr(choice, "finish_reason", None) != "stop":
        raise invalid("incomplete_completion")
    message = getattr(choice, "message", None)
    content = completion_content(message)
    if getattr(message, "refusal", None):
        raise invalid("model_refusal")
    if not isinstance(content, str) or not content.strip():
        raise invalid("empty_message")
    try:
        return decode_completion_json(content, allow_fenced_json=allow_fenced_json or bool(_REASONING_MODEL.search(model)))
    except (ValueError, RecursionError):
        raise invalid("invalid_refine_json" if refinement else "invalid_draft_json") from None


def generate_draft(
    settings: AppSettings,
    req: GenerateDraftRequest,
    layers: list[PromptLayerPreview],
    image_paths: list[Path],
    *,
    slots_schema: list[TemplateSlotSpec] | None = None,
    summary_model: str | None = None,
    summary_settings: AppSettings | None = None,
) -> LabReportDraft:
    if req.dry_run:
        raise ValueError("dry run requests must not call the model")
    if len(req.images) != len(image_paths):
        raise ValueError("image paths must correspond to request images")
    if not (has_provider_credentials(settings) and settings.vision_model.strip()):
        raise ApiError(503, "VLM_NOT_CONFIGURED", "请在设置中填写 API Key 和视觉模型。")

    payload = request_json_completion(settings, settings.vision_model, _messages(layers, req, image_paths))
    if slots_schema is not None:
        slots = _validate_slot_reply(payload, req, [slot for slot in slots_schema if slot.enabled])
        summary_client = summary_settings or settings
        complete_slot_summaries(slots, slots_schema, req.generation_options,
                                summary_client, summary_model or summary_client.refine_model)
        draft = LabReportDraft(draft_id="draft", title=req.title, mode="template_slots",
                               slots=slots)
    else:
        try:
            draft = LabReportDraft.model_validate(payload, strict=True)
        except ValidationError as exc:
            field = ".".join(map(str, exc.errors(include_input=False)[0]["loc"]))
            raise _invalid_response("invalid_draft_json", field or None) from None
        if payload != draft.model_dump(mode="json", exclude_unset=True):
            raise _invalid_response("unexpected_draft_field")
        _validate_draft(draft, req)
    timestamp = datetime.now(timezone.utc).isoformat()
    return draft.model_copy(
        update={
            "draft_id": f"draft_{uuid4().hex}",
            "created_at": timestamp,
            "updated_at": timestamp,
            "title": req.title,
            "template_id": req.template_id,
            "generation_options": req.generation_options,
            "cover_meta": req.cover_meta,
        }
    )
