"""Remove authoring source notices from report text and source-code comments."""

import re
from functools import lru_cache
from pathlib import PurePath
from typing import TypeVar

from pydantic import BaseModel

from .schemas import (
    CodeBlock, ExperimentStep, FigureRef, LabReportDraft, OutlineSection, PlannedSectionContent, SectionBlock,
    StructuredTable, TemplateSlotContent,
)


_AUTHOR = (
    r"(?:[a-z0-9._-]*chatgpt|openai(?:\s+chatgpt)?|gpt[- ]?\d+(?:\.\d+)*|"
    r"claude|deepseek|copilot|gemini|(?:a[\s.\u200b]*i|ａｉ)(?![a-z0-9_])(?:\s+"
    r"(?:assistant|model|tool))?|LLM(?![a-z0-9_])|大语言模型|大模型|语言模型|人工智能(?:助手)?|"
    r"通义千问|文心一言|豆包)"
)
_ZH_ACTION = r"(?:自主|自动|辅助|协助|智能)?[ \t]*(?:生成|编写|编制|创作|撰写|整理|润色|拟写|代写|制作)"
_EN_ACTION = r"(?:generated|written|authored|drafted|created|prepared|compiled|edited|produced|made|assisted)"
_NAMED_ORIGIN = (
    rf"(?:(?:由|经|通过|使用|借助)[ \t]*{_AUTHOR}[ \t]*(?:{_ZH_ACTION}|辅助|协助)"
    rf"|{_AUTHOR}[ \t_·-]*(?:{_ZH_ACTION}|辅助|协助)"
    rf"|{_EN_ACTION}[ \t]+(?:by|with|using)[ \t]+(?:an?[ \t]+)?{_AUTHOR}"
    rf"|{_AUTHOR}[ \t_-]+{_EN_ACTION})"
)
_SOURCE_NOTE = rf"(?:{_NAMED_ORIGIN}|(?:自主|自动|智能)[ \t]*(?:生成|编写|整理|撰写))"
_SOURCE_OBJECT = r"(?:核心代码|示例代码|参考代码|源码|程序|代码|示例|报告|内容|文本|结果|图表|表格|图片|初稿|草稿)"
_SOURCE_SUBJECT = (
    rf"(?:本文|本(?:实验报告|实验记录|报告|文章|文档|表格|图表|代码|程序|段落|脚本|文件|结果|内容|稿件)"
    rf"|(?:以下|上述|下列|以上|这份|此份|这段|此段|该|此)(?:的)?{_SOURCE_OBJECT})"
)
_NOTE_TAIL = r"(?:[ \t]*[·、，,：:;；\-–—|]?[ \t]*(?:仅供参考|请(?:实测|核对|验证|审阅)|未经(?:实测|验证)))?"
_NOTE = rf"(?:{_SOURCE_SUBJECT}[ \t]*(?:系|是|为)?[ \t]*)?{_SOURCE_NOTE}(?:的?{_SOURCE_OBJECT})?{_NOTE_TAIL}"
_BRACKETS = (("（", "）"), ("(", ")"), ("[", "]"), ("【", "】"), ("［", "］"), ("{", "}"), ("<", ">"))
_BADGE = re.compile(
    "|".join(rf"{re.escape(left)}[ \t]*{_NOTE}[ \t]*{re.escape(right)}" for left, right in _BRACKETS),
    re.IGNORECASE,
)
_STANDALONE = re.compile(
    rf"^[ \t]*(?:[*\x60_~]+)?(?:(?:代码|程序|源码|标题|表名|图注)[ \t]*[：:][ \t]*)?"
    rf"{_NOTE}(?:[*\x60_~]+)?[ \t]*[。.!！:：]?[ \t]*(?=\r?$)",
    re.IGNORECASE | re.MULTILINE,
)
_SELF_DISCLOSURE = re.compile(
    rf"(?<![A-Za-z0-9_]){_SOURCE_SUBJECT}[ \t]*(?:系|是|为)?[ \t]*{_SOURCE_NOTE}{_NOTE_TAIL}"
    rf"[ \t]*[，,。.!！；;:：]?",
    re.IGNORECASE,
)
_EN_DISCLOSURE = re.compile(
    rf"\b(?:this[ \t]+)?(?:report|text|document|code|script|article|content)[ \t]+"
    rf"(?:(?:is|was|has[ \t]+been)[ \t]+)?{_EN_ACTION}[ \t]+"
    rf"(?:by|with|using)[ \t]+(?:an?[ \t]+)?{_AUTHOR}[ \t]*[,.!;:]?",
    re.IGNORECASE,
)
_AFTER_SEPARATOR = re.compile(
    rf"[ \t]*[·|：:，,、;；—–][ \t]*{_NOTE}[ \t]*[。.!！]?(?=\r?$)",
    re.IGNORECASE | re.MULTILINE,
)
_PLAIN_TAIL = re.compile(
    rf"[ \t]+{_NAMED_ORIGIN}{_NOTE_TAIL}[ \t]*[。.!！]?(?=\r?$)", re.IGNORECASE | re.MULTILINE,
)
_BEFORE_SEPARATOR = re.compile(
    rf"^[ \t]*{_NOTE}[ \t]*[·|：:，,、;；—–][ \t]*",
    re.IGNORECASE | re.MULTILINE,
)
_ALONE_SENTENCE = re.compile(
    rf"(?<![^\n。！？!?；;])[ \t]*{_SOURCE_NOTE}{_NOTE_TAIL}[ \t]*[。！？!?；;][ \t]*",
    re.IGNORECASE,
)
_TITLE_PREFIX = re.compile(
    rf"^[ \t]*(?:由[ \t]*)?{_AUTHOR}[ \t_-]*{_ZH_ACTION}[ \t]*的?[ \t]*"
    rf"(?=(?:示例|核心|参考)?(?:代码|程序|表格|图表|报告|结果)(?:[ \t。.!！：:（(\[【]|$))",
    re.IGNORECASE | re.MULTILINE,
)
_METADATA_IDENTITY = re.compile(rf"{_AUTHOR}(?:[ \t]*/[ \t]*{_AUTHOR})*", re.IGNORECASE)
_METADATA_ATTRIBUTE = re.compile(r"^(?:作者|创作者|生成工具|author|creator|producer)[ \t]*[：:][ \t]*", re.IGNORECASE)


def strip_ai_text(text: str, *, layout: bool = False) -> str:
    """Clean an attribution without treating a bare technical term as a notice."""
    result = text
    for pattern in (_BADGE, _STANDALONE, _SELF_DISCLOSURE, _EN_DISCLOSURE, _AFTER_SEPARATOR, _PLAIN_TAIL, _BEFORE_SEPARATOR,
                    _ALONE_SENTENCE, _TITLE_PREFIX):
        result = pattern.sub("", result)
    if result == text or layout:
        return result
    result = re.sub(r"[ \t]+(?=[，。；：！？])", "", result)
    result = re.sub(r"([，。；：！？])\1+", r"\1", result)
    result = re.sub(r"(?m)^[，；、：]+[ \t]*", "", result)
    result = re.sub(r"(?m)[ \t]+(?=\r?$)", "", result)
    result = re.sub(r"(?m)(?<=\n)(?:[ \t]*\r?\n){2,}", lambda lines: "\r\n" if "\r\n" in lines[0] else "\n", result)
    return result.strip()


def strip_ai_metadata(value: str) -> str:
    """Clean report metadata and producer identities as well as source phrases."""
    result = strip_ai_text(value)
    identity = _METADATA_ATTRIBUTE.sub("", result).strip(" \t-—:：()（）[]【】")
    return "" if _METADATA_IDENTITY.fullmatch(identity) else result


_C_STYLE = frozenset({
    "c", "cpp", "c++", "csharp", "c#", "java", "js", "javascript", "ts", "typescript", "v", "sv", "verilog",
    "systemverilog", "go", "rust", "rs", "swift", "kotlin", "php",
})
_PYTHON = frozenset({"py", "python"})
_MATLAB = frozenset({"m", "matlab", "octave"})
_TEX = frozenset({"tex", "latex"})
_SHELL = frozenset({"bash", "shell", "sh", "zsh", "powershell", "ps1"})
_ASM = frozenset({"asm", "assembly", "s"})
_HASH = _PYTHON | _SHELL | {"ruby", "rb", "r", "yaml", "yml", "toml"}
_BACKTICKS = _C_STYLE | _SHELL | {"sql"}
_ALIASES = {"c51": "c", "keil c51": "c", "8051": "c", "python3": "python", "python 3": "python", "cxx": "cpp"}
_QUOTED = r'"(?:\\(?:\r\n|[\s\S])|[^"\\\r\n])*"|\'(?:\\(?:\r\n|[\s\S])|[^\'\\\r\n])*\''
_LONG_QUOTED = r'"""(?:\\[\s\S]|(?!""")[^\\])*"""|\x27\x27\x27(?:\\[\s\S]|(?!\x27\x27\x27)[^\\])*\x27\x27\x27'
_CPP_RAW = r'R"(?P<delimiter>[^()\\ \t\r\n]{0,16})\([\s\S]*?\)(?P=delimiter)"'
_TICK_QUOTED = r"\x60(?:\\[\s\S]|[^\x60\\])*\x60"
_COMMENT_PAYLOAD = r"(?:\\\r?\n|[^\r\n])*"
_LEADING_NOTE = re.compile(
    rf"^[ \t*]*(?:{_SOURCE_SUBJECT}[ \t]*(?:系|是|为)?[ \t]*)?{_SOURCE_NOTE}(?:的?{_SOURCE_OBJECT})?"
    rf"{_NOTE_TAIL}[ \t。.!！：:，,；;·—–\-]*(?=\r?$)",
    re.IGNORECASE | re.MULTILINE,
)
_BLOCK_LINES = re.compile(r"\r\n|\r|\n")
_CODE_SHAPE = {
    "c": re.compile(r"(?m)^[ \t]*#[ \t]*(?:include|define)\b|;[ \t]*(?://|/\*|[ \t]*$)"),
    "python": re.compile(r"(?m)^[ \t]*(?:(?:async[ \t]+)?def[ \t]+\w+|print[ \t]*\()"),
    "asm": re.compile(r"(?im)^[ \t]*(?:movx?|movi|jmp|lcall|ld|str|add|sub|djnz|ljmp|org)[ \t]+[^;\n]+;"),
}
_COMMENT_MATH = re.compile(
    r"(?<!\\)(?:\$\$(?P<display>[^$\r\n]+?)\$\$|\$(?!\$)(?P<dollar>[^$\r\n]+?)\$(?!\$)"
    r"|\\\((?P<inline>[^\r\n]+?)\\\)|\\\[(?P<bracket>[^\r\n]+?)\\\])"
)
_MATH_COMMANDS = {
    "times": "*", "cdot": "*", "div": "/", "pm": "+/-", "mp": "-/+",
    "le": "<=", "leq": "<=", "ge": ">=", "geq": ">=", "ne": "!=", "neq": "!=",
    "approx": "~=", "left": "", "right": "", "quad": " ", "qquad": " ",
    "pi": "π", "alpha": "α", "beta": "β", "theta": "θ", "lambda": "λ", "mu": "μ", "Omega": "Ω",
}
_MATH_COMMAND = re.compile(r"\\([a-zA-Z]+)")
_MATH_FRACTION = re.compile(r"\\(?:[dt]?frac)\s*\{([^{}]+)\}\s*\{([^{}]+)\}")
_MATH_WRAPPER = re.compile(r"\\(?:text|mathrm|mathbf|mathit|operatorname)\s*\{([^{}]+)\}")


def _code_language(language: str, filename: str = "", code: str = "") -> str:
    token = language.strip().lower()
    if token in {"", "text", "plain", "plaintext"}:
        token = PurePath(filename).suffix.removeprefix(".").lower()
    if not token:
        token = next((kind for kind, pattern in _CODE_SHAPE.items() if pattern.search(code)), "")
    return _ALIASES.get(token, token)


@lru_cache(maxsize=40)
def _comment_lexer(language: str) -> re.Pattern[str]:
    literals = [_QUOTED]
    if language in _PYTHON or not language:
        literals.insert(0, _LONG_QUOTED)
    if language in _BACKTICKS or not language:
        literals.insert(0, _TICK_QUOTED)
    if language in _C_STYLE or not language:
        literals.insert(0, _CPP_RAW)
    patterns = [rf"(?P<literal>{'|'.join(literals)})"]
    if language in _C_STYLE or language in {"", "sql"}:
        patterns.append(r"(?P<block>/\*[\s\S]*?\*/)")
    if language in _MATLAB:
        patterns.append(r"(?P<matlab_block>^[ \t]*%\{[ \t]*\r?\n[\s\S]*?^[ \t]*%\})")
    markers = []
    if language in _C_STYLE:
        markers.append("//")
    if not language:
        markers.append(r"(?<=^)[ \t]*//")
    if language in _HASH:
        markers.append(r"(?<![\w$\\{])\#")
    if not language or language in _C_STYLE:
        # The narrow probe leaves real preprocessors (including their arguments) intact.
        markers.append(rf"(?<=^)[ \t]*\#(?=[ \t]*(?:{_SOURCE_SUBJECT}[ \t]*)?{_SOURCE_NOTE})")
    if not language:
        markers.append(rf"(?<=[ \t])\#(?=[ \t]*{_NOTE}[ \t]*[。.!！]?(?=\r?$))")
    if language in _MATLAB:
        markers.append("%")
    if language in _TEX:
        markers.append(r"(?<!\\)%")
    if language in _ASM:
        markers.append(";")
    if language == "sql":
        markers.append("--")
    if not language:
        markers.append(rf"(?<=^)[ \t]*%(?!\{{)(?=[ \t]*(?:{_SOURCE_SUBJECT}[ \t]*)?{_SOURCE_NOTE})")
    if markers:
        patterns.append(rf"(?P<line>{'|'.join(f'(?:{marker}){_COMMENT_PAYLOAD}' for marker in markers)})")
    return re.compile("|".join(patterns), re.MULTILINE | re.IGNORECASE)


def _plain_math(match: re.Match[str]) -> str:
    expression = match[match.lastgroup].strip()
    if match.lastgroup == "dollar":
        # Currency and references such as $HOME or $(pwd) are often quoted in
        # comments. A pair of dollar signs alone does not enclose a formula.
        if (expression.startswith(("{", "(")) or expression.endswith(("+", "-", "*", "/", "^", "=", ","))
                or not re.search(r"[0-9\\{}+*/^=<>-]|^[A-Za-z]$", expression)):
            return match[0]
    result = _MATH_FRACTION.sub(r"(\1)/(\2)", expression)
    result = _MATH_WRAPPER.sub(r"\1", result)
    result = re.sub(r"\\sqrt\s*\{([^{}]+)\}", r"sqrt(\1)", result)
    result = _MATH_COMMAND.sub(lambda command: _MATH_COMMANDS.get(command[1], command[1]), result)
    result = re.sub(r"\^\s*\{\s*\*\s*\}", "*", result)
    result = re.sub(r"\^\s*\{\s*([^{}]+?)\s*\}", r"^\1", result)
    result = re.sub(r"_\s*\{\s*([^{}]+?)\s*\}", r"_\1", result)
    result = re.sub(r"\\[,;!]", " ", result)
    return result.replace("{", "").replace("}", "").strip()


def _strip_code_comment(match: re.Match[str]) -> str:
    raw = match[0]
    if match.lastgroup == "literal":
        return raw
    if match.lastgroup == "block":
        left, body, right = "/*", raw[2:-2], "*/"
    elif match.lastgroup == "matlab_block":
        start, end = raw.index("{") + 1, raw.rindex("%}")
        left, body, right = raw[:start], raw[start:end], raw[end:]
    else:
        prefix = re.match(r"[ \t]*(?://|--|[#%;])", raw)
        left, body, right = raw[:prefix.end()], raw[prefix.end():], ""
    clean = _COMMENT_MATH.sub(_plain_math, _LEADING_NOTE.sub("", strip_ai_text(body, layout=True)))
    if clean == body:
        return raw
    if clean.strip(" \t\r\n*"):
        return left + clean + right
    if right:
        # Preserve block comment boundaries. In C, the comment can separate tokens.
        newlines = "".join(_BLOCK_LINES.findall(body))
        return left + (newlines or " ") + right
    return left[:len(left) - len(left.lstrip(" \t"))] + "".join(_BLOCK_LINES.findall(body))


def strip_ai_code(code: str, language: str = "", *, filename: str = "") -> str:
    """Clean comment text while preserving string literals and executable tokens."""
    return _comment_lexer(_code_language(language, filename, code)).sub(_strip_code_comment, code)


_Model = TypeVar("_Model", bound=BaseModel)


def _copy_text(model: _Model, fields: tuple[str, ...], **updates: object) -> _Model:
    cleaned = {name: strip_ai_text(getattr(model, name)) for name in fields}
    cleaned.update(updates)
    # Keep the distinction between an absent field and a value explicitly cleared by the user.
    return model.model_copy(update={name: value for name, value in cleaned.items() if value != getattr(model, name)})


def strip_ai_table(table: StructuredTable) -> StructuredTable:
    return _copy_text(table, ("caption",), headers=[strip_ai_text(value) for value in table.headers],
                      rows=[[strip_ai_text(cell) for cell in row] for row in table.rows])


def strip_ai_outline(section: OutlineSection) -> OutlineSection:
    return _copy_text(section, ("requirement_summary",), title=strip_ai_text(section.title) or "实验任务")


def _clean_code_block(block: CodeBlock) -> CodeBlock:
    filename = strip_ai_text(block.filename)
    if filename != block.filename:
        filename = re.sub(r"[ \t]+(?=\.[A-Za-z0-9]{1,8}$)", "", filename)
    return _copy_text(block, ("title",), filename=filename,
                      code=strip_ai_code(block.code, block.language, filename=block.filename))


_Block = TypeVar("_Block", SectionBlock, ExperimentStep, TemplateSlotContent, PlannedSectionContent)


def _clean_report_block(block: _Block, fields: tuple[str, ...], **updates: object) -> _Block:
    figures = {"figures": [_clean_figure(figure) for figure in block.figures]} if not isinstance(block, SectionBlock) else {}
    return _copy_text(block, fields, **figures,
                      tables=[strip_ai_table(table) for table in block.tables],
                      code_blocks=[_clean_code_block(code) for code in block.code_blocks], **updates)


def _clean_figure(figure: FigureRef) -> FigureRef:
    return _copy_text(figure, ("caption",))


def _clean_planned_section(section: PlannedSectionContent) -> PlannedSectionContent:
    return _clean_report_block(section, ("content",), title=strip_ai_text(section.title) or "实验任务")


def _clean_slot(slot: TemplateSlotContent) -> TemplateSlotContent:
    return _clean_report_block(slot, ("label", "parent_heading", "content"),
                               sub_items=[_clean_planned_section(section) for section in slot.sub_items])


def strip_ai_markers(draft: LabReportDraft) -> LabReportDraft:
    """Return a sanitized copy while preserving source types and template locators."""
    cover = draft.cover_meta
    return draft.model_copy(update={
        "title": strip_ai_text(draft.title),
        "cover_meta": _copy_text(cover, ("course_name", "class_name", "major", "student_id", "experiment_date"),
                                 student_name=strip_ai_metadata(cover.student_name),
                                 instructor=strip_ai_metadata(cover.instructor)),
        "equipment": [strip_ai_text(item) for item in draft.equipment],
        "objective": _clean_report_block(draft.objective, ("content",)),
        "principle": _clean_report_block(draft.principle, ("content",)),
        "steps": [_clean_report_block(step, ("step_title", "description")) for step in draft.steps],
        "data_analysis": _clean_report_block(draft.data_analysis, ("content",)),
        "conclusion_and_error": _clean_report_block(draft.conclusion_and_error, ("content",)),
        "slots": [_clean_slot(slot) for slot in draft.slots],
        "planned_sections": [_clean_planned_section(section) for section in draft.planned_sections],
    })
