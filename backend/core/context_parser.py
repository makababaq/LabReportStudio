"""Extract reference material locally and store the selected text for prompt assembly."""

from __future__ import annotations

import codecs
import json
import re
from collections import defaultdict, deque
from collections.abc import Iterator
from io import BytesIO
from math import ceil
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
from zlib import error as DeflateError

import pymupdf
from docx import Document
from docx.opc.exceptions import OpcError
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph
from lxml import etree

from .doc_converter import convert_legacy_doc
from .errors import ApiError
from .paths import CONTEXTS_DIR
from .schemas import ContextDocInfo
from .storage import atomic_write_bytes, validate_id

MAX_CONTEXT_BYTES = 32 * 1024 * 1024
_MAX_DOCX_EXPANDED_BYTES = 64 * 1024 * 1024
_SUMMARY_CHARS = 4000
_PREVIEW_CHARS = 600
_OFFICE_CONTAINER = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_TEXT_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_MARKDOWN_HEADING = re.compile(r"^(#{1,6})\s+")
_SECTION_PREFIX = re.compile(r"^(?:第?[一二三四五六七八九十百]+[、.．章节]|[（(][一二三四五六七八九十百\d]+[）)]|\d+[、.．)）])\s*")
_SECTION = re.compile(
    r"(?P<objective>(?:(?:实验|试验)?(?:目的|目标)(?:与要求)?|(?:experiment )?(?:aims?|objectives?|purposes?)))|"
    r"(?P<principle>(?:(?:实验|试验|基本|工作)?原理(?:与方法)?|理论基础|(?:experiment )?(?:principles?|theory)))|"
    r"(?P<formula>(?:主要|关键|计算)?公式(?:与计算)?|equations?|formulas?)|"
    r"(?P<question>思考题|问题讨论|讨论题|课后问题|(?:review |discussion )?questions?)|"
    r"(?P<rubric>(?:实验)?评分(?:标准|要求|细则|说明)?|考核标准|分值分配|rubric|grading(?: criteria)?|marking scheme)|"
    r"(?P<other>(?:实验|试验)?(?:步骤|过程|内容|器材|器具|仪器|设备|材料|操作|结果|注意事项|背景|报告要求)|"
    r"结果记录|数据记录(?:与分析)?|数据分析|参考(?:资料|文献)|附录|目录|引言|小结|实验结论|"
    r"procedures?|materials?|equipment|(?:expected )?results?|appendix|references?|introduction)",
    re.IGNORECASE,
)
_EQUATION = re.compile(
    r"\${1,2}[^$\n]+\${1,2}|(?<![A-Za-z0-9_Α-ω])[A-Za-zΑ-ω][A-Za-z0-9_Α-ω]*"
    r"(?:\([^)]{1,20}\))?\s*[=≈≠≤≥]\s*(?=\S)"
)
_MATH_BLOCK_DELIMITERS = {"$$": "$$", "\\[": "\\]"}
_RUBRIC_POINTS = re.compile(r"\d\s*(?:分(?!钟)|points?\b)", re.IGNORECASE)
_WORD_MATH_NAMESPACE = qn("m:t").rsplit("}", 1)[0] + "}"
_WORD_MATH_CONTAINERS = {qn(f"m:{name}") for name in ("oMath", "oMathPara", "r", "e", "num", "den", "deg", "sub", "sup")}


def _plain_text(content: bytes) -> str:
    if content.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            text = content.decode(encoding)
        except UnicodeError:
            continue
        if not _TEXT_CONTROLS.search(text):
            return text
    raise ApiError(422, "INVALID_CONTEXT_DOCUMENT", "无法读取文本，请将参考文件另存为 UTF-8、UTF-16 或 GB18030。")


def _pdf_text(content: bytes) -> str:
    try:
        with pymupdf.open(stream=content, filetype="pdf") as document:
            if not document.is_pdf or document.page_count == 0:
                raise ApiError(422, "INVALID_CONTEXT_DOCUMENT", "PDF 文件无效或没有页面。")
            if document.needs_pass:
                raise ApiError(422, "ENCRYPTED_CONTEXT", "PDF 受密码保护，请另存为无需密码的副本后上传。")
            text = "\n\n".join(page.get_text(sort=True).strip() for page in document)
    except (RuntimeError, OSError, ValueError) as error:
        raise ApiError(422, "INVALID_CONTEXT_DOCUMENT", "无法读取 PDF，请检查文件是否损坏。") from error
    if not text.strip():
        raise ApiError(422, "EMPTY_CONTEXT", "PDF 中没有可提取的文字。若为扫描件，请先执行 OCR 或上传文字版。")
    return text


def _word_math(element: etree._Element | None) -> str:
    if (element is None or not isinstance(element.tag, str)
            or not element.tag.startswith(_WORD_MATH_NAMESPACE) or element.tag.endswith("Pr")):
        return ""
    if element.tag == qn("m:t"):
        return element.text or ""
    if element.tag in _WORD_MATH_CONTAINERS:
        return "".join(_word_math(child) for child in element)
    if element.tag == qn("m:f"):
        numerator = _word_math(element.find(qn("m:num")))
        denominator = _word_math(element.find(qn("m:den")))
        return f"({numerator})/({denominator})"
    if element.tag == qn("m:rad"):
        degree = _word_math(element.find(qn("m:deg")))
        radicand = _word_math(element.find(qn("m:e")))
        return f"√[{degree}]({radicand})" if degree else f"√({radicand})"
    if element.tag in {qn("m:sSub"), qn("m:sSup"), qn("m:sSubSup")}:
        base = _word_math(element.find(qn("m:e")))
        subscript = _word_math(element.find(qn("m:sub")))
        superscript = _word_math(element.find(qn("m:sup")))
        if not base.isalnum():
            base = f"({base})"
        return base + (f"_{{{subscript}}}" if subscript else "") + (f"^{{{superscript}}}" if superscript else "")
    raise NotImplementedError("Unsupported Word equation structure")


def _word_paragraph(paragraph: Paragraph) -> str:
    pieces = []
    for element in paragraph._p:
        if element.tag in {qn("w:r"), qn("w:hyperlink")}:
            pieces.append(element.text or "")
        elif element.tag in {qn("m:oMath"), qn("m:oMathPara")}:
            try:
                pieces.append(_word_math(element))
            except NotImplementedError:
                pieces.append("[复杂 Word 公式请查看原文]")
    return "".join(pieces).strip()


def _word_blocks(element: etree._Element, parent) -> Iterator[str]:
    for child in element:
        if child.tag == qn("w:p"):
            yield _word_paragraph(Paragraph(child, parent))
        elif child.tag == qn("w:tbl"):
            table = Table(child, parent)
            for row in table.rows:
                # Use actual XML cells so a merged cell is read once at its original position.
                values = []
                for cell_element in row._tr.tc_lst:
                    cell = _Cell(cell_element, table)
                    values.append(" ".join(part for part in _word_blocks(cell_element, cell) if part))
                if any(values):
                    yield " | ".join(values)
        elif child.tag in {qn("w:sdt"), qn("w:sdtContent"), qn("w:ins")}:
            yield from _word_blocks(child, parent)


def _docx_text(content: bytes) -> str:
    encrypted = ApiError(422, "ENCRYPTED_CONTEXT", "无法打开此 DOCX。若原文件为 DOC，请保留 .doc 扩展名后上传；若受密码保护，请先另存为未加密副本。")
    if content.startswith(_OFFICE_CONTAINER):
        raise encrypted
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            names = {entry.filename.casefold() for entry in entries}
            if len(entries) > 2048 or sum(entry.file_size for entry in entries) > _MAX_DOCX_EXPANDED_BYTES:
                raise ApiError(422, "INVALID_CONTEXT_DOCUMENT", "DOCX 解压后的内容超过处理大小限制。")
            if len(entries) != len(names):
                raise BadZipFile("Duplicate DOCX parts")
            if any(entry.flag_bits & 1 for entry in entries):
                raise encrypted
        # python-docx reads the package in memory with entity expansion disabled.
        # External relationships remain addresses. We only read the visible body text.
        document = Document(BytesIO(content))
        body = document.element.body
        if body is None:
            raise ValueError("Missing DOCX body")
        return "\n".join(_word_blocks(body, document))
    except (BadZipFile, DeflateError, OpcError, etree.XMLSyntaxError,
            OSError, RuntimeError, ValueError, KeyError, AttributeError) as error:
        raise ApiError(422, "INVALID_CONTEXT_DOCUMENT", "无法读取 DOCX，请检查文件是否损坏或另存为标准 DOCX。") from error


def _doc_text(content: bytes) -> str:
    with TemporaryDirectory(prefix="labreport-context-") as directory:
        source = Path(directory) / "guide.doc"
        converted = source.with_suffix(".docx")
        source.write_bytes(content)
        convert_legacy_doc(source, converted)
        if converted.stat().st_size > _MAX_DOCX_EXPANDED_BYTES:
            raise ApiError(422, "INVALID_CONTEXT_DOCUMENT", "DOC 转换后的内容超过处理大小限制。")
        return _docx_text(converted.read_bytes())


def _summary_units(text: str) -> Iterator[str]:
    block = []
    for raw in text.splitlines():
        line = raw.strip()
        if block:
            if line == _MATH_BLOCK_DELIMITERS[block[0]]:
                block.append(line)
                yield "\n".join(block)
                block.clear()
            else:
                block.append(raw)
        elif line in _MATH_BLOCK_DELIMITERS:
            block.append(line)
        elif line:
            yield line
    yield from (raw.strip() for raw in block[1:] if raw.strip())


def _summary(text: str) -> str:
    groups = defaultdict(deque)
    group_sizes = defaultdict(int)
    section = None
    depth = 0
    for index, line in enumerate(_summary_units(text)):
        markdown = _MARKDOWN_HEADING.match(line)
        level = len(markdown[1]) if markdown else 0
        label = _SECTION_PREFIX.sub("", line[markdown.end():] if markdown else line).strip(" *#")
        label = re.split(r"[:：]", label, maxsplit=1)[0].strip(" *")
        heading = _SECTION.fullmatch(label)
        if heading:
            section = None if heading.lastgroup == "other" else heading.lastgroup
            depth = level
        elif level and (not depth or level <= depth):
            section, depth = None, 0

        group = section
        if line.startswith("$$\n") or ("\\[" in line and "\\]" in line) or _EQUATION.search(line):
            group = "formula"
        elif line.endswith(("?", "？")):
            group = "question"
        elif _RUBRIC_POINTS.search(line):
            group = "rubric"
        if group and group_sizes[group] < _SUMMARY_CHARS:
            if group != "formula":
                line = line[:800].rstrip()
            if len(line) > _SUMMARY_CHARS:
                continue
            groups[group].append((index, line))
            group_sizes[group] += len(line) + 1

    if not groups:
        return text.lstrip()[:1200].rstrip()

    # Give each topic space even when an earlier section is very long.
    selected = []
    remaining = _SUMMARY_CHARS
    while groups and remaining > 1:
        for group, excerpts in list(groups.items()):
            index, line = excerpts.popleft()
            separator_length = 1 if selected else 0
            room = remaining - separator_length
            if group != "formula":
                line = line[:max(0, room)].rstrip()
            if line and len(line) <= room:
                selected.append((index, line))
                remaining -= len(line) + separator_length
            if not excerpts:
                del groups[group]
    return "\n".join(line for _, line in sorted(selected))


def parse_context(
    data_dir: Path, filename: str, content: bytes, extract_mode: Literal["full", "summary"]
) -> ContextDocInfo:
    filename = PureWindowsPath(filename).name.strip()
    extension = Path(filename).suffix.lower()
    extractors = {".pdf": _pdf_text, ".doc": _doc_text, ".docx": _docx_text, ".txt": _plain_text, ".md": _plain_text}
    if extension not in extractors or not filename.isprintable():
        raise ApiError(422, "UNSUPPORTED_CONTEXT", "请选择有效的 PDF、DOC、DOCX、TXT 或 MD 参考文件。")
    if not content:
        raise ApiError(422, "EMPTY_CONTEXT", "参考文件为空。")
    if len(content) > MAX_CONTEXT_BYTES:
        raise ApiError(413, "CONTEXT_TOO_LARGE", "参考文件不能超过 32 MiB。")

    text = extractors[extension](content).replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not text.strip():
        raise ApiError(422, "EMPTY_CONTEXT", "参考文件中没有可提取的文字。")
    if extract_mode == "summary":
        text = _summary(text)
    ascii_count = sum(character.isascii() for character in text)
    result = ContextDocInfo(
        context_id=f"ctx_{uuid4().hex}", filename=filename, char_count=len(text),
        estimated_tokens=ceil(ascii_count / 4) + len(text) - ascii_count,
        extract_mode=extract_mode, preview_text=text[:_PREVIEW_CHARS],
    )
    cache = {"filename": filename, "extract_mode": extract_mode, "text": text}
    folder = data_dir / CONTEXTS_DIR
    folder.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(folder / f"{result.context_id}.json", json.dumps(cache, ensure_ascii=False).encode("utf-8"))
    return result


def load_context(data_dir: Path, context_id: str) -> dict[str, str]:
    validate_id(context_id, "context_id")
    path = data_dir / CONTEXTS_DIR / f"{context_id}.json"
    try:
        context = json.loads(path.read_text(encoding="utf-8"))
        selected_mode = context.get("extract_mode", "full")
        if selected_mode not in {"full", "summary"} or not isinstance(context["text"], str):
            raise ValueError("Invalid context cache")
        filename = context.get("filename") or context_id
        if not isinstance(filename, str):
            raise ValueError("Invalid context filename")
    except FileNotFoundError as error:
        raise ApiError(404, "CONTEXT_NOT_FOUND", "找不到参考上下文。", {"context_id": context_id}) from error
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        raise ApiError(500, "INVALID_CONTEXT", "无法读取参考上下文。", {"context_id": context_id}) from error
    return {"context_id": context_id, "filename": filename, "extract_mode": selected_mode, "text": context["text"]}
