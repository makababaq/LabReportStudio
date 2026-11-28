"""Shared Word paragraph layout and inert TeX rendering for source code."""

import re
from contextlib import suppress
from typing import Callable

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from docx.text.paragraph import Paragraph

from .errors import ApiError
from .schemas import CodeBlock


_WORD_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_FONT = "Consolas"
_FALLBACK_FONT = "Courier New"
_CJK_FONT = "宋体"
_CODE_SIZE_PT = 9
_CODE_INDENT_MM = 5
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_TEX_ARGUMENTS = r"breaklines=true, breakanywhere=true, fontsize=\small"
_LEGACY_TEX_ARGUMENTS = r"breaklines=true, breakanywhere=true, frame=single, fontsize=\small"
_CODE_TERMINATOR = re.compile(r"\\end[ \t]*\{[ \t]*Verbatim[ \t]*\}")
_VERBATIM = re.compile(
    r"(?m)^\\begin\{Verbatim\}\[(?:" + re.escape(_TEX_ARGUMENTS) + "|" + re.escape(_LEGACY_TEX_ARGUMENTS) + ")"
    + r"(?P<numbered>, numbers=left(?:, firstnumber=(?P<first>[1-9][0-9]*))?)?\]\r?\n"
    + r"(?P<code>[\s\S]*?)^\\end\{Verbatim\}[ \t]*\r?$"
)
_TEX_CODE_TEXT = re.compile(
    r"(?m)^% labreport-code-(?P<kind>heading|literal)\r?\n"
    r"\\noindent\{(?:\\small\\bfseries|\\ttfamily\\small) (?P<body>[^\r\n]*)\}\\par\r?$"
)


def code_heading(block: CodeBlock, owner_title: str = "") -> str:
    title = " ".join(block.title.splitlines()).strip()
    title = re.sub(r"^代码\s*[：:]\s*", "", title)
    if not title or " ".join(title.split()).casefold() == " ".join(owner_title.split()).casefold():
        return ""
    filename = " ".join(block.filename.splitlines()).strip()
    return f"{title} ({filename})" if filename and filename != title else title


def _word_lines(block: CodeBlock, first_line: int) -> list[str]:
    normalized = block.code.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    lines = _WORD_CONTROLS.sub("\ufffd", normalized).split("\n")
    if block.show_line_numbers:
        width = len(str(first_line + len(lines) - 1))
        return [f"{index:>{width}} | {line}" for index, line in enumerate(lines, start=first_line)]
    return lines


def add_docx_code(new_paragraph: Callable, block: CodeBlock, *, first_line: int = 1, owner_title: str = ""):
    """Create a heading and one plain paragraph per logical line, with no code table."""
    rows = _word_lines(block, first_line)
    heading = code_heading(block, owner_title)
    if heading:
        _docx_line(new_paragraph(), _WORD_CONTROLS.sub("\ufffd", heading), heading=True)
    for value in rows:
        last = _docx_line(new_paragraph(), value)
    return last


def insert_docx_code(after, parent, block: CodeBlock, *, first_line: int = 1, owner_title: str = ""):
    def new_paragraph():
        nonlocal after
        paragraph = OxmlElement("w:p")
        after.addnext(paragraph)
        after = paragraph
        return Paragraph(paragraph, parent)

    return add_docx_code(new_paragraph, block, first_line=first_line, owner_title=owner_title)._p


def _docx_line(paragraph, value: str, *, heading: bool = False):
    paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
    fmt = paragraph.paragraph_format
    fmt.left_indent = Mm(_CODE_INDENT_MM)
    fmt.right_indent = fmt.first_line_indent = Pt(0)
    fmt.space_before = fmt.space_after = Pt(0)
    fmt.line_spacing = 1.0
    fmt.keep_with_next = heading
    fmt.keep_together = False
    fmt.page_break_before = False
    fmt.widow_control = False
    props = paragraph._p.get_or_add_pPr()
    for decoration in (props.find(qn("w:pBdr")), props.find(qn("w:shd"))):
        if decoration is not None:
            props.remove(decoration)
    run = paragraph.add_run(value)
    run.font.name = _FONT
    run.font.size = Pt(_CODE_SIZE_PT)
    run.font.bold = heading
    run.font.color.rgb = RGBColor(0, 0, 0)
    run.font.no_proof = True
    font_names = run._r.get_or_add_rPr().get_or_add_rFonts()
    font_names.set(qn("w:eastAsia"), _CJK_FONT)
    node = next(run._r.iterchildren(qn("w:t")), None)
    if node is None:
        node = OxmlElement("w:t")
        run._r.append(node)
    node.set(_XML_SPACE, "preserve")
    return paragraph


def is_docx_code_paragraph(paragraph) -> bool:
    """Recognize the source-body runs without adding visual settings as identifiers."""
    run = paragraph.find(qn("w:r"))
    props = run.find(qn("w:rPr")) if run is not None else None
    if props is None or props.find(qn("w:noProof")) is None:
        return False
    fonts, size, bold = (props.find(qn(name)) for name in ("w:rFonts", "w:sz", "w:b"))
    return (fonts is not None and fonts.get(qn("w:ascii")) in {_FONT, _FALLBACK_FONT}
            and size is not None and size.get(qn("w:val")) == str(_CODE_SIZE_PT * 2)
            and (bold is None or bold.get(qn("w:val")) in {"0", "false", "off"}))


def split_docx_code_rows(document) -> None:
    """Permit code-containing rows to grow and continue across pages."""
    for paragraph in document.iter(qn("w:p")):
        if not is_docx_code_paragraph(paragraph):
            continue
        row = next(paragraph.iterancestors(qn("w:tr")), None)
        if row is None or row.trPr is None:
            continue
        row_props = row.trPr
        for fixed in row_props.findall(qn("w:cantSplit")):
            row_props.remove(fixed)
        for height in row_props.findall(qn("w:trHeight")):
            if height.get(qn("w:hRule")) == "exact":
                height.set(qn("w:hRule"), "atLeast")


def add_native_code(doc, cursor: int, block: CodeBlock, errors: tuple[type[Exception], ...], *, owner_title: str = "") -> int:
    """Insert native Word paragraphs and return the next empty paragraph position."""
    heading = code_heading(block, owner_title)
    if heading:
        title = doc.Range(cursor, cursor)
        title.InsertAfter(_WORD_CONTROLS.sub("\ufffd", heading) + "\r")
        cursor = title.End
        _format_native(doc.Range(title.Start, cursor - 1), errors, heading=True)
    code_range = doc.Range(cursor, cursor)
    code_range.InsertAfter("\r".join(_word_lines(block, 1)) + "\r")
    end = code_range.End
    _format_native(doc.Range(cursor, end - 1), errors)
    return end


def _format_native(rng, errors: tuple[type[Exception], ...], *, heading: bool = False) -> None:
    with suppress(*errors):
        rng.Style = -1  # wdStyleNormal
    rng.NoProofing = True
    font = rng.Font
    try:
        font.Name = _FONT
    except errors:
        font.Name = _FALLBACK_FONT
    font.NameFarEast = _CJK_FONT
    font.Size = _CODE_SIZE_PT
    font.Bold = -1 if heading else 0
    font.Italic = 0
    font.Underline = 0
    font.Color = 0
    fmt = rng.ParagraphFormat
    fmt.Alignment = 0
    fmt.LeftIndent = Mm(_CODE_INDENT_MM).pt
    fmt.RightIndent = fmt.FirstLineIndent = 0
    fmt.SpaceBefore = fmt.SpaceAfter = 0
    fmt.LineSpacingRule = 0
    fmt.KeepWithNext = -1 if heading else 0
    fmt.KeepTogether = fmt.PageBreakBefore = fmt.WidowControl = 0
    with suppress(*errors):
        fmt.Borders.Enable = 0
    with suppress(*errors):
        rng.Shading.Texture = 0  # wdTextureNone
        rng.Shading.BackgroundPatternColor = -16777216  # wdColorAutomatic
        rng.Shading.ForegroundPatternColor = -16777216


def is_native_code_range(rng) -> bool:
    return rng.NoProofing in (-1, 1) and rng.Font.Name in (_FONT, _FALLBACK_FONT) and (
        rng.Font.Size == _CODE_SIZE_PT and rng.Font.Bold == 0
    )


def latex_code(block: CodeBlock, escape: Callable[[str], str], *, owner_title: str = "") -> str:
    fragments = []
    heading = code_heading(block, owner_title)
    if heading:
        fragments.append("% labreport-code-heading\n" + r"\noindent{\small\bfseries " + escape(heading) + "}\\par\n")
    pending = []
    first = 1
    lines = re.findall(r"[^\r\n]*(?:\r\n|\r|\n|$)", block.code)

    def flush() -> None:
        if pending:
            options = _TEX_ARGUMENTS
            if block.show_line_numbers:
                options += ", numbers=left"
                if first > 1:
                    options += f", firstnumber={first}"
            text = "".join(pending)
            if not text.endswith(("\r", "\n")):
                text += "\n"
            fragments.append(f"\\begin{{Verbatim}}[{options}]\n{text}\\end{{Verbatim}}\n")
            pending.clear()

    for number, line in enumerate(lines, start=1):
        if not line:
            continue
        if _CODE_TERMINATOR.search(line) or "^^" in line:
            flush()
            text = line.rstrip("\r\n").replace("\t", "    ")
            if block.show_line_numbers:
                text = f"{number} | {text}"
            # An isolated boundary-like line is rendered as escaped, monospaced text.
            fragments.append("% labreport-code-literal\n" + r"\noindent{\ttfamily\small " + escape(text).replace(" ", r"\ ") + "}\\par\n")
            first = number + 1
        else:
            pending.append(line)
    flush()
    return "".join(fragments)


def mask_latex_code(text: str) -> str:
    """Hide only the fixed, non-executable Verbatim form emitted by this renderer."""
    def mask(match: re.Match[str]) -> str:
        if _CODE_TERMINATOR.search(match["code"]) or "^^" in match["code"]:
            raise ApiError(422, "UNSUPPORTED_LATEX_SOURCE", "LaTeX 代码块包含无效的结束标记。")
        return re.sub(r"[^\r\n]", " ", match[0])

    return _VERBATIM.sub(mask, text)


def is_rendered_latex_code(text: str) -> bool:
    return _VERBATIM.fullmatch(text) is not None


def latex_word_code_regions(source: str) -> list[tuple[int, int, str, str, int, bool]]:
    """Recover the display lines before Pandoc can interpret or normalize their source."""
    regions = []
    for block in _VERBATIM.finditer(source):
        code = re.sub(r"(?:\r\n|\r|\n)\Z", "", block["code"], count=1)
        regions.append((block.start(), block.end(), "code", code, int(block["first"] or 1), bool(block["numbered"])))
    for paragraph in _TEX_CODE_TEXT.finditer(mask_latex_code(source)):
        regions.append((paragraph.start(), paragraph.end(), paragraph["kind"], paragraph["body"], 1, False))
    return sorted(regions)
