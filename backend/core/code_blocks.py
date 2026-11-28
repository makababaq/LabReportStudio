"""Bind model code references to uploaded sources and enforce code placement."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from . import code_fidelity
from .errors import ApiError
from .schemas import CodeAssetInput, CodeBlock, ExperimentStep, GenerateDraftRequest, OutlineSection, PlannedSectionContent, SectionBlock, TemplateSlotContent, TemplateSlotSpec
from .slot_scope import slot_permits_code
from .storage import SAFE_ID, WINDOWS_DEVICE_NAMES

_SOURCE_LANGUAGES = r"(?:Keil\s+C51|C51|C\+\+|C语言|Python\s*3?|MATLAB|Octave|SystemVerilog|Verilog|VHDL|JavaScript|TypeScript|Java|Bash|Shell|SQL|Rust|Go|C)"
_CODE_REQUEST = re.compile(
    r"编程(?:实现|完成)|用[^。；!?\n]{0,14}(?:编程|编程实现)"
    rf"|(?:使用|采用|基于|用)\s*{_SOURCE_LANGUAGES}\s*(?:编程|实现)"
    r"|(?:编写|撰写|生成|实现|提供|给出|写出|写|提交)[^。；!?\n]{0,36}(?:代码|程序|脚本|函数|驱动)"
    r"|\b(?:write|generate|implement|provide|include|give|show)[^.!?\n]{0,45}\b(?:code|script|program|function|driver)\b"
    rf"|\b(?:implement|code)\b[^.!?\n]{{0,50}}\bin\s+{_SOURCE_LANGUAGES}(?![\w+])", re.IGNORECASE,
)
_CODE_PROHIBITION = re.compile(
    r"(?:严禁|禁止|不要|不必|无需|不得|不用)[^。；!?\n]{0,25}(?:代码|程序|脚本|函数|编程)"
    r"|\b(?:do not|don't|no|without)[^.!?\n]{0,28}\b(?:code|script|program|function)\b", re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[。！？!?]+|\.(?=[ \t\r\n]|$)")
_CODE_SLOT = re.compile(
    r"(?:核心代码|程序清单|源码清单|代码清单|程序代码|实现代码|实验代码|完整代码|代码实现|脚本源码|程序源码)"
    r"|^(?:源码|源代码|代码|程序|脚本|code|source code|program listing|script)\s*[:：]?\s*$", re.IGNORECASE,
)
_PROSE_CODE_FRAGMENT = re.compile(
    r"(?m)^\s*(?:\d+\s*(?:[|.)、]\s*|\s+))?(?:#\s*(?:include|define|ifdef|ifndef|endif|pragma)\b"
    r"|(?:unsigned\s+)?(?:int|void|char)\s+main\s*\(|using\s+namespace\s+\w+\s*;)"
)
_MALFORMED_INCLUDE = re.compile(
    r"(?m)^[ \t]*(?:\d+[ \t]*(?:[|.)、][ \t]*|[ \t]+)#[ \t]*include\b|#[ \t]*include[ \t]*$)"
)
_ONLY_INCLUDE = re.compile(r"#[ \t]*include\b.*")


def has_code_requirement(text: str) -> bool:
    return bool(_CODE_REQUEST.search(text) and not _CODE_PROHIBITION.search(text))


def requests_original_code(req: GenerateDraftRequest) -> bool:
    return has_code_requirement(f"{req.title}\n{req.extra_notes}\n{req.custom_instruction}")


def allows_slot_authoring(slot: TemplateSlotSpec) -> bool:
    text = f"{slot.label}\n{slot.slot_hint}"
    return slot_permits_code(slot) and slot.enabled and not _CODE_PROHIBITION.search(text) and (
        slot.code_only_hint or bool(_CODE_SLOT.search(slot.label.strip())) or has_code_requirement(text)
    )


def guide_item_requests_code(section: OutlineSection, slot: TemplateSlotSpec | None) -> bool:
    requested = has_code_requirement(f"{section.title}\n{section.requirement_summary}")
    return requested if slot is None else slot_permits_code(slot) and (requested or allows_slot_authoring(slot) or slot.slot_role == "code")


def contains_prose_code_fragment(text: str) -> bool:
    return bool(_PROSE_CODE_FRAGMENT.search(text))


def _incomplete_model_code(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith(("//", "/*", "*"))]
    return bool(_MALFORMED_INCLUDE.search(text) or lines and all(_ONLY_INCLUDE.fullmatch(line) for line in lines))


def is_brief_slot_text(text: str) -> bool:
    return sum(any(char.isalnum() for char in part) for part in _SENTENCE_END.split(text)) <= 1


@dataclass(slots=True)
class CodeTarget:
    id: str
    block: SectionBlock | ExperimentStep | PlannedSectionContent | TemplateSlotContent
    allowed: bool = True
    author_requested: bool = False
    source_label: str = ""


def _restore_code(asset: CodeAssetInput, label: str = "") -> CodeBlock:
    return CodeBlock(code_id=asset.code_id, title=label, code=asset.raw_code,
                     filename=asset.filename, language=asset.language)


def _resolved_code(block: CodeBlock, asset: CodeAssetInput, field: str, invalid: Callable[..., ApiError]) -> CodeBlock:
    if asset.insert_mode == "excerpt" and (
        not block.code.strip() or code_fidelity.is_wrapped_code_answer(block.code)
        or _incomplete_model_code(block.code)
        or not code_fidelity.is_code_excerpt(asset.raw_code, block.code, asset.language)
    ):
        raise invalid("excerpt_changed_source", field)
    return block.model_copy(update={
        "filename": asset.filename, "language": asset.language, "source_mode": asset.insert_mode,
        "code": asset.raw_code if asset.insert_mode == "verbatim" else block.code,
    })


def _matching_target(asset: CodeAssetInput, targets: dict[str, CodeTarget]) -> str | None:
    stem = PurePosixPath(asset.filename.replace("\\", "/")).stem.casefold().strip()
    note = asset.note.casefold().strip()
    matches = []
    for target in targets.values():
        label = target.source_label.casefold().strip()
        if len(label) >= 2 and (label in stem or label in note or (len(stem) >= 3 and stem in label)):
            matches.append(target.id)
    return matches[0] if len(matches) == 1 else None


def hydrate_code_blocks(
    req: GenerateDraftRequest,
    targets: list[CodeTarget],
    invalid: Callable[..., ApiError],
    *,
    fallback_target: str | None = None,
    locked: dict[str, list[str]] | None = None,
) -> None:
    """Resolve uploaded sources before permitting freshly written code in unoccupied targets."""
    if not req.code_assets and not any(target.block.code_blocks for target in targets):
        return
    if len({target.id for target in targets}) != len(targets):
        raise invalid("duplicate_code_target")
    allowed = {target.id: target for target in targets if target.allowed}
    assets = {asset.code_id: asset for asset in req.code_assets}
    lock_targets = ({code_id: key for key, order in locked.items() for code_id in order} if locked is not None else None)
    used: dict[str, CodeBlock] = {}
    seen: set[str] = set()
    authored: dict[str, list[tuple[str, CodeBlock]]] = {}
    matched = ({asset.code_id: _matching_target(asset, allowed) for asset in req.code_assets if not asset.assigned_target_id}
               if locked is None else {})
    restored: dict[str, list[CodeBlock]] = {target.id: [] for target in targets}
    for target in targets:
        if target.block.code_blocks and not target.allowed:
            raise invalid("code_not_allowed_in_target", target.id)
        for index, block in enumerate(target.block.code_blocks):
            field = f"{target.id}.code_blocks.{index}"
            if (block.code_id in seen or not SAFE_ID.fullmatch(block.code_id) or
                    block.code_id.upper() in WINDOWS_DEVICE_NAMES):
                raise invalid("invalid_or_duplicate_code_id", field)
            seen.add(block.code_id)
            asset = assets.get(block.code_id)
            if asset is None:
                if block.source_mode != "ai_generated":
                    raise invalid("unrequested_code", field)
                authored.setdefault(target.id, []).append((field, block))
                continue
            if lock_targets is not None and lock_targets.get(asset.code_id) != target.id:
                raise invalid("locked_code_assignment_changed", field)
            if lock_targets is None and asset.assigned_target_id not in {None, target.id}:
                raise invalid("manual_code_assignment_conflict", field)
            resolved = _resolved_code(block, asset, field, invalid)
            used[block.code_id] = resolved
            restored[matched.get(asset.code_id) or target.id].append(resolved)

    for asset in req.code_assets:
        code_id = asset.code_id
        if code_id in used:
            continue
        if lock_targets is not None and code_id not in lock_targets:
            continue
        target_id = lock_targets[code_id] if lock_targets is not None else asset.assigned_target_id or matched.get(code_id) or fallback_target
        if target_id not in allowed:
            raise invalid("missing_code_target", code_id)
        if asset.insert_mode == "excerpt":
            raise invalid("missing_code_excerpt", code_id)
        block = _restore_code(asset)
        restored[target_id].append(block)
        used[code_id] = block

    for target in targets:
        target.block.code_blocks[:] = (
            [used[code_id] for code_id in locked.get(target.id, ())] if locked is not None else restored[target.id]
        )

    options = req.generation_options
    authoring_enabled = options.allow_ai_write_code and not _CODE_PROHIBITION.search(f"{req.extra_notes}\n{req.custom_instruction}")
    for target_id, candidates in authored.items():
        target = allowed[target_id]
        if target.block.code_blocks:
            continue
        for field, block in candidates:
            if not authoring_enabled or not target.author_requested:
                raise invalid("unrequested_code", field)
            language = block.language.strip()
            if language.lower() in {"", "text"} and options.preferred_code_language.strip():
                language = options.preferred_code_language.strip()
            if _incomplete_model_code(block.code) or not code_fidelity.is_plain_authored_code(block.code, language):
                raise invalid("invalid_authored_code", field)
            target.block.code_blocks.append(block.model_copy(update={"language": language or "text"}))
