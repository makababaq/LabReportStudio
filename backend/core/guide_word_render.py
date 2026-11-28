"""Write planned sections inside a Word template's original content container."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.image.exceptions import InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from docx.text.paragraph import Paragraph
from lxml import etree
from PIL import Image

from .code_layout import add_native_code, insert_docx_code
from .doc_com_engine import _WD_WITHIN_TABLE, net_cell_width_pt, slot_baseline
from .doc_com_render import (
    _add_figure, _add_table, _append_paragraph, _body_font, _cell_content, _word_text, page_usable_width_pt,
    render_native_doc_copy,
)
from .docx_renderer import _add_text, _word_image, render_docx
from .docx_slots import _WordSlot, _body_style, _cell_net_width, _find, _insert_table, _section_width
from .docx_template import _validate_package
from .errors import ApiError
from .export_cleaning import sanitize_docx_document
from .guide_word_layout import (
    _docx_blank, _docx_heading_sample, _native_blank, docx_cell_paragraphs, iter_docx_cells, iter_native_cells, native_cell_label,
)
from .schemas import LabReportDraft, TemplateSlotSpec
from .sanitizer import strip_ai_markers


_PT_PER_MM = 72 / 25.4


def _invalid_anchor() -> ApiError:
    return ApiError(422, "INVALID_TEMPLATE_BODY_ANCHOR", "模版正文位置已变更，请刷新模版并重新选择版式。")


def _anchor(body_anchor: dict | None) -> tuple[str, dict, dict]:
    if body_anchor is None:
        return "open_body", {"append": True}, {}
    kind = body_anchor.get("kind")
    locator = body_anchor.get("locator")
    if kind not in {"mega_cell", "open_body"} or not isinstance(locator, dict):
        raise _invalid_anchor()
    return kind, locator, body_anchor


def _index(locator: dict, name: str) -> int:
    index = locator.get(name)
    if type(index) is not int or index <= 0:
        raise _invalid_anchor()
    return index


def _image_path(images, image_id: str) -> Path:
    source = images.get(image_id)
    if source is None or not source.is_file():
        raise ApiError(422, "IMAGE_NOT_FOUND", "找不到大纲所引用的实验图片。", {"img_id": image_id})
    return source


def _docx_row_split(cell) -> None:
    props = cell.getparent().get_or_add_trPr()
    for element in props.findall(qn("w:cantSplit")):
        props.remove(element)
    for height in props.findall(qn("w:trHeight")):
        if height.get(qn("w:hRule")) == "exact":
            height.set(qn("w:hRule"), "atLeast")


def _docx_target(document, kind, locator):
    body = document._element.body
    if kind == "mega_cell":
        expected = {name: _index(locator, name) for name in ("table_idx", "row", "col")}
        cell = next((cell for position, cell, _, cover in iter_docx_cells(document) if position == expected and not cover), None)
        validated = None if cell is None else docx_cell_paragraphs(document, cell)
        if validated is None:
            raise _invalid_anchor()
        paragraphs, keep_label = validated
        page = _section_width(body, body, paragraphs[0]._p, "body")
        width = _cell_net_width(cell, page)
        _docx_row_split(cell)
        marker = OxmlElement("w:p")
        cell.append(marker)
        for paragraph in paragraphs[int(keep_label):]:
            cell.remove(paragraph._p)
        return marker, cell, width, page

    if locator.get("append") is True:
        marker = OxmlElement("w:p")
        body.insert_element_before(marker, "w:sectPr")
    else:
        index = _index(locator, "para_idx")
        paragraphs = document.paragraphs
        if index > len(paragraphs) or not _docx_blank(paragraphs[index - 1]):
            raise _invalid_anchor()
        marker = paragraphs[index - 1]._p
    page = _section_width(body, body, marker, "body")
    return marker, None, page, page


def _docx_style(document, preferred: str | None):
    if preferred:
        try:
            return document.styles[preferred]
        except KeyError:
            return None
    return None


def _docx_paragraph(document, marker, ppr, rpr, *, style=None, text="", bold=False, fallback_heading=0,
                    heading_sample=None, center=False):
    element = OxmlElement("w:p")
    marker.addprevious(element)
    paragraph = Paragraph(element, document)
    if style is None and ppr is not None:
        clone = deepcopy(ppr)
        for name in ("sectPr", "pageBreakBefore", "numPr", "outlineLvl", "pStyle"):
            item = _find(clone, "w:" + name)
            if item is not None:
                clone.remove(item)
        element.insert(0, clone)
    elif style is not None:
        paragraph.style = style
    settings = paragraph.paragraph_format
    settings.keep_together = False
    settings.keep_with_next = False
    settings.page_break_before = False
    if fallback_heading:
        outline = OxmlElement("w:outlineLvl")
        outline.set(qn("w:val"), str(fallback_heading - 1))
        element.pPr.append(outline)
    if bold:
        settings.space_before = Pt(5)
    if center:
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        settings.left_indent = Mm(0)
        settings.right_indent = Mm(0)
        settings.first_line_indent = Mm(0)
        settings.line_spacing = 1.0
        settings.line_spacing_rule = WD_LINE_SPACING.SINGLE
    if text:
        _add_text(paragraph, text)
        for run in paragraph.runs:
            if style is None and rpr is not None:
                run._r.insert(0, deepcopy(rpr))
            if bold or fallback_heading:
                run.bold = True
            if fallback_heading:
                sampled = heading_sample or {}
                size = sampled.get("font_size_half_point")
                run.font.size = Pt(float(size) / 2 if size else (14 if fallback_heading == 1 else 12))
                if sampled.get("font_ascii"):
                    run.font.name = sampled["font_ascii"]
                if sampled.get("font_east_asia"):
                    fonts = run._r.get_or_add_rPr().get_or_add_rFonts()
                    fonts.set(qn("w:eastAsia"), sampled["font_east_asia"])
    return paragraph


def _write_docx(document, draft, body_anchor, images):
    kind, locator, styles = _anchor(body_anchor)
    ppr, rpr = _body_style(document)
    marker, cell, width, page_width = _docx_target(document, kind, locator)
    body_style = _docx_style(document, styles.get("body_style")) if ppr is None else None
    inside = cell is not None
    headings = {} if inside else {level: _docx_style(document, styles.get(f"heading{level}_style") or f"Heading {level}")
                                  for level in (1, 2)}
    heading_sample = styles.get("heading_sample")
    if heading_sample is None and None in headings.values():
        heading_sample = _docx_heading_sample(document)
    max_width = min(width, page_width * 0.8) if inside else page_width * 0.75
    section = document.sections[0]
    height = (section.page_height.mm - section.top_margin.mm - section.bottom_margin.mm) * 0.68
    block = _WordSlot(
        TemplateSlotSpec(slot_id="planned_body", label="正文", slot_type="table_cell" if inside else "after_paragraph",
                         locator="body", accepts_images=True, width_mm=width),
        Paragraph(marker, document), ppr, rpr, page_width, cell=cell,
    )

    for part in draft.planned_sections:
        heading = headings.get(part.level)
        _docx_paragraph(document, marker, ppr, rpr, style=heading, text=part.title, bold=inside,
                        fallback_heading=part.level if not inside and heading is None else 0,
                        heading_sample=heading_sample)
        for line in part.content.splitlines():
            if line.strip():
                _docx_paragraph(document, marker, ppr, rpr, style=body_style, text=line)
        for code in part.code_blocks:
            insert_docx_code(marker.getprevious(), document, code, owner_title=part.title)
        for figure in part.figures:
            if max_width <= 0:
                raise ApiError(422, "IMAGE_SLOT_TOO_NARROW", "正文容器没有足够的插图空间。")
            source = _image_path(images, figure.img_id)
            paragraph = _docx_paragraph(document, marker, ppr, rpr, center=True)
            try:
                image = paragraph.add_run().add_picture(_word_image(source), width=Mm(max_width))
            except (OSError, ValueError, Image.DecompressionBombError, InvalidImageStreamError,
                    UnexpectedEndOfFileError, UnrecognizedImageError) as error:
                raise ApiError(422, "INVALID_IMAGE", "无法读取报告引用的实验图片。", {"img_id": figure.img_id}) from error
            if image.height.mm > height > 0:
                ratio = Mm(height) / image.height
                image.width = round(image.width * ratio)
                image.height = Mm(height)
            if figure.caption:
                _docx_paragraph(document, marker, ppr, rpr, text=figure.caption, center=True)
        for table in part.tables:
            end = marker.getprevious()
            if end is not None:
                _insert_table(end, block, table, document)


def render_planned_docx(draft: LabReportDraft, template_path: Path, destination: Path, images: dict[str, Path],
                        *, body_anchor: dict | None) -> None:
    """Use the original package and fill only the selected content boundary."""
    draft = strip_ai_markers(draft)
    try:
        markers = _validate_package(template_path)
    except (BadZipFile, OSError, ValueError, etree.XMLSyntaxError) as error:
        raise ApiError(422, "INVALID_TEMPLATE", "无法读取 DOCX 模板。") from error
    if markers:
        with TemporaryDirectory(prefix="guide-word-") as work:
            prepared = Path(work) / "prepared.docx"
            render_docx(draft, template_path, prepared, {})
            document = Document(prepared)
    else:
        document = Document(template_path)
    _write_docx(document, draft, body_anchor, images)
    destination.parent.mkdir(parents=True, exist_ok=True)
    sanitize_docx_document(document)
    document.save(destination)


def _native_row_split(cell, errors):
    # Word's Cell.Row accessor avoids indexing the table's logical Rows collection.
    try:
        row = cell.Row
    except errors:
        row = cell.Range.Rows
    row.AllowBreakAcrossPages = -1
    if row.HeightRule == 2:
        row.HeightRule = 1


def _native_target(document, kind, locator, errors):
    if kind == "mega_cell":
        expected = {name: _index(locator, name) for name in ("table_idx", "row", "col")}
        cell = next((cell for position, cell, _, cover in iter_native_cells(document) if position == expected and not cover), None)
        keep_label = None if cell is None else native_cell_label(cell)
        if keep_label is None:
            raise _invalid_anchor()
        try:
            _native_row_split(cell, errors)
        except errors as error:
            raise ApiError(422, "TEMPLATE_BODY_ROW_CANNOT_SPLIT", "当前 Word 无法调整合并行的跨页设置，请选择可拆分的正文容器。") from error
        content = _cell_content(cell)
        if keep_label:
            label_end = cell.Range.Paragraphs.Item(1).Range.End
            if label_end > content.End:
                return _append_paragraph(document, content.End), cell
            content.Start = label_end
        cursor = content.Start
        content.Text = ""
        return cursor, cell

    if locator.get("append") is True:
        return _append_paragraph(document, document.Content.End - 1), None
    index = _index(locator, "para_idx")
    if index > document.Paragraphs.Count:
        raise _invalid_anchor()
    paragraph = document.Paragraphs.Item(index)
    rng = paragraph.Range
    content = rng.Text.strip("\r\t ")
    if rng.Information(_WD_WITHIN_TABLE) or paragraph.Format.PageBreakBefore == -1 or not _native_blank(rng, content):
        raise _invalid_anchor()
    return rng.Start, None


def _native_paragraph(document, cursor, text, style, baseline, errors, *, heading=0, in_cell=False, heading_sample=None):
    rng = document.Range(cursor, cursor)
    value = _word_text(text, single_line=True)
    rng.InsertAfter(value + "\r")
    end = rng.End
    content = document.Range(cursor, end - 1)
    styled = False
    if style is not None:
        try:
            content.Style = style
            styled = True
        except errors:
            styled = False
    if not styled or not heading or in_cell:
        _body_font(content.Font, baseline)
    if heading and (in_cell or not styled):
        if not in_cell and heading_sample:
            _body_font(content.Font, heading_sample)
        content.Font.Bold = -1
        if not in_cell and not heading_sample:
            content.Font.Size = 14 if heading == 1 else 12
    props = content.ParagraphFormat
    props.KeepWithNext = 0
    props.KeepTogether = 0
    props.PageBreakBefore = 0
    if in_cell and heading:
        props.OutlineLevel = 10
        props.SpaceBefore = 5
    return end


def _write_native(document, draft, body_anchor, images, errors):
    kind, locator, styles = _anchor(body_anchor)
    baseline = slot_baseline(document)
    cursor, cell = _native_target(document, kind, locator, errors)
    initial = document.Range(cursor, cursor)
    setup = initial.Sections.Item(1).PageSetup
    max_height = (setup.PageHeight - setup.TopMargin - setup.BottomMargin) * 0.68
    page_width = page_usable_width_pt(initial)
    if cell is None:
        max_width = page_width * 0.75
    else:
        width = net_cell_width_pt(cell) + 12 - 6 * _PT_PER_MM
        max_width = min(width, page_width * 0.8)
    body = styles.get("body_style") or -1

    for part in draft.planned_sections:
        heading = styles.get(f"heading{part.level}_style") or (-1 - part.level)
        cursor = _native_paragraph(document, cursor, part.title, body if cell is not None else heading, baseline,
                                   errors, heading=part.level, in_cell=cell is not None,
                                   heading_sample=styles.get("heading_sample"))
        for line in part.content.splitlines():
            if line.strip():
                cursor = _native_paragraph(document, cursor, line, body, baseline, errors, in_cell=cell is not None)
        for code in part.code_blocks:
            cursor = add_native_code(document, cursor, code, errors, owner_title=part.title)
        for figure in part.figures:
            if max_width <= 0:
                raise ApiError(422, "IMAGE_SLOT_TOO_NARROW", "正文容器没有足够的插图空间。")
            source = _image_path(images, figure.img_id)
            cursor = _add_figure(document, cursor, source, figure.caption, max_width, baseline, errors,
                                 max_height_pt=max_height if max_height > 0 else None, reset_indents=True)
            cursor = _append_paragraph(document, cursor)
        for table in part.tables:
            cursor = _add_table(document, cursor, table, baseline)


def render_planned_doc_native(draft: LabReportDraft, template_path: Path, staging: Path, images: dict[str, Path],
                              formats: list[str], *, body_anchor: dict | None) -> None:
    draft = strip_ai_markers(draft)

    def fill(document, errors):
        _write_native(document, draft, body_anchor, images, errors)

    render_native_doc_copy(template_path, staging, formats, fill)
