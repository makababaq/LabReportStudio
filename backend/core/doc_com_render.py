"""Fill a working copy of a binary DOC through the Office object model."""

from contextlib import suppress
from dataclasses import dataclass
import logging
from pathlib import Path
import re
import shutil
import stat
from tempfile import TemporaryDirectory
from typing import Any, Callable
import unicodedata

from .doc_converter import _cancel_com_after, _valid_output
from .code_layout import add_native_code
from .errors import ApiError
from .export_cleaning import sanitize_native_document, sanitize_pdf_metadata
from .sanitizer import strip_ai_markers
from .schemas import LabReportDraft, StructuredTable, TemplateSlotContent, TemplateSlotSpec
from .slot_scope import resolve_slot_content
from .word_structure import (
    HeadingSlot, has_slot_content, heading_key, legacy_summary_text, match_heading_slot, slot_payloads,
)


_LOGGER = logging.getLogger(__name__)
_COLLAPSE_END = 0
_ALIGN_CENTER = 1
_HEIGHT_EXACTLY, _HEIGHT_AT_LEAST = 2, 1
_FORMAT_PDF, _FORMAT_DOCX = 17, 12
_AUTOFIT_WINDOW = 2
_WORD_2003_LAYOUT = 11
_WIDTH_POINTS = 3
_WITHIN_TABLE = 12
_HORIZONTAL_PAGE_POSITION = 5
_INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_BLANK_WITH_UNDERLINE = re.compile(r"[_＿\t \u3000\u00a0]+")


@dataclass(frozen=True, slots=True)
class _Target:
    value: TemplateSlotContent
    start: int
    end: int
    cell: Any = None
    inline: bool = False
    after_heading: bool = False
    max_image_width_mm: float | None = None
    prompt_ranges: tuple[tuple[int, int], ...] = ()
    summary_tail: int | None = None


def _invalid_slot(slot_id: str) -> ApiError:
    return ApiError(422, "INVALID_TEMPLATE_SLOT", "原生 DOC 的槽位位置或内容类型与模版不符。", {"slot_id": slot_id})


def _word_text(value: str, *, single_line: bool = False) -> str:
    clean = _INVALID_TEXT.sub("", value.replace("\r\n", "\n").replace("\r", "\n"))
    return " ".join(clean.splitlines()) if single_line else clean.replace("\n", "\r")


def _positive_locator_value(locator: dict, field: str, minimum: int = 1) -> int:
    result = locator.get(field)
    if type(result) is not int or result < minimum:
        raise ValueError(field)
    return result


def _cell_content(cell):
    content = cell.Range.Duplicate
    content.End = content.End - 1
    return content


def page_usable_width_pt(rng) -> float:
    setup = rng.Sections.Item(1).PageSetup
    return max(0, float(setup.PageWidth - setup.LeftMargin - setup.RightMargin - setup.Gutter))


def _locate_target(doc, value: TemplateSlotContent, spec: TemplateSlotSpec, hierarchy: list[HeadingSlot], parents) -> _Target:
    from .doc_com_engine import _utf16_offset, clean_paragraph_text, editable_cell, iter_cells, nearest_parent_heading

    locator = spec.locator
    if (not isinstance(locator, dict) or value.slot_type != spec.slot_type
            or (any(item.figures for item in slot_payloads(value)) and not spec.accepts_images)):
        raise _invalid_slot(value.slot_id)
    try:
        if spec.slot_type == "table_cell":
            table_idx = _positive_locator_value(locator, "table_idx")
            row = _positive_locator_value(locator, "row")
            col = _positive_locator_value(locator, "col")
            if table_idx > doc.Tables.Count:
                raise ValueError("table_idx")
            table = doc.Tables.Item(table_idx)
            for cell in iter_cells(table):
                if (cell.RowIndex, cell.ColumnIndex) == (row, col):
                    editable = _cell_content(cell)
                    if (not editable_cell(cell) or "\x07" in editable.Text or spec.parent_heading
                            and heading_key(nearest_parent_heading(parents, editable.Start)) != heading_key(spec.parent_heading)):
                        break
                    return _Target(value, editable.Start, editable.End, cell=cell, max_image_width_mm=spec.max_image_width_mm)
            raise ValueError("cell")

        if spec.slot_type == "after_paragraph" and spec.parent_heading:
            heading = match_heading_slot(spec, hierarchy)
            paragraph = doc.Paragraphs.Item(heading.index).Range
            cleanup = [(prompt.Start, prompt.End - 1) for index in heading.prompt_indexes
                       if (prompt := doc.Paragraphs.Item(index).Range).End - prompt.Start > 1]
            summary_tail = None
            if locator.get("trim_legacy_summary_tail") and legacy_summary_text(heading.text) is not None:
                raw = paragraph.Text
                summary_tail = paragraph.Start + _utf16_offset(raw, raw.rfind("1"))
            return _Target(value, paragraph.End, paragraph.End, after_heading=True,
                           max_image_width_mm=spec.max_image_width_mm, prompt_ranges=tuple(cleanup), summary_tail=summary_tail)

        paragraph_idx = _positive_locator_value(locator, "para_idx")
        if paragraph_idx > doc.Paragraphs.Count:
            raise ValueError("para_idx")
        paragraph = doc.Paragraphs.Item(paragraph_idx).Range
        if spec.slot_type == "after_paragraph":
            if (paragraph_idx >= doc.Paragraphs.Count or
                    clean_paragraph_text(paragraph.Text) != locator.get("anchor_text") or
                    clean_paragraph_text(doc.Paragraphs.Item(paragraph_idx + 1).Range.Text)):
                raise ValueError("anchor_text")
            return _Target(value, paragraph.End, paragraph.End, after_heading=True,
                           max_image_width_mm=spec.max_image_width_mm)
        if spec.slot_type == "inline_blank" and not (value.figures or value.tables or value.sub_items):
            start = paragraph.Start + _positive_locator_value(locator, "start", 0)
            end = paragraph.Start + _positive_locator_value(locator, "end")
            prefix = locator.get("label_prefix")
            if not isinstance(prefix, str) or not prefix or not paragraph.Start <= start < end < paragraph.End:
                raise ValueError("inline_blank")
            before = doc.Range(paragraph.Start, start).Text.rstrip()
            if not before.endswith(prefix.rstrip()) or not _BLANK_WITH_UNDERLINE.fullmatch(doc.Range(start, end).Text):
                raise ValueError("label_prefix")
            cell = paragraph.Cells.Item(1) if paragraph.Information(_WITHIN_TABLE) else None
            return _Target(value, start, end, cell=cell, inline=True)
    except ValueError as error:
        raise _invalid_slot(value.slot_id) from error
    raise _invalid_slot(value.slot_id)


def _inline_width_pt(doc, target: _Target, rng, original: str, errors: tuple[type[Exception], ...]) -> float:
    with suppress(*errors):
        left = float(doc.Range(target.start, target.start).Information(_HORIZONTAL_PAGE_POSITION))
        right = float(doc.Range(target.end, target.end).Information(_HORIZONTAL_PAGE_POSITION))
        if left >= 0 and right > left:
            return right - left
    point_size = float(rng.Font.Size)
    if not 0 < point_size < 100:
        point_size = 11.0
    return max(1.0, point_size * sum(1.0 if unicodedata.east_asian_width(ch) in {"F", "W"} else 0.5 for ch in original))


def _write_inline(doc, target: _Target, errors: tuple[type[Exception], ...]) -> None:
    rng = doc.Range(target.start, target.end)
    original = rng.Text
    if not _BLANK_WITH_UNDERLINE.fullmatch(original):
        raise _invalid_slot(target.value.slot_id)
    width = _inline_width_pt(doc, target, rng, original, errors)
    underline = rng.Font.Underline
    search = rng.Paragraphs.Item(1).Range.Duplicate
    search.Start = target.start
    search.End = target.start
    finder = search.Find
    finder.ClearFormatting()
    found = finder.Execute(FindText=original, Forward=True, Wrap=0, MatchCase=True, MatchWholeWord=False,
                           MatchWildcards=False, Format=False)
    if found and (search.Start, search.End) == (target.start, target.end):
        rng = search
    # Search can skip a hit or consume adjacent spaces. In both cases retain the
    # original range, whose text and scanned offsets have already been checked.
    value = _word_text(target.value.content, single_line=True)
    rng.Text = value
    rng.Font.Underline = underline if 0 < underline < 100 else 1
    with suppress(*errors):
        rng.FitTextWidth = width


def _body_font(font, baseline: dict, *, caption: bool = False) -> None:
    font.NameFarEast = "宋体" if caption else baseline["font_east_asia"]
    font.NameAscii = baseline["font_ascii"]
    font.NameOther = baseline["font_ascii"]
    font.Size = 9 if caption else baseline["font_size_pt"]
    font.Color = 0
    font.Italic = 0
    font.Bold = 0


def _needs_body_font(rng) -> bool:
    if not rng.Text.strip():
        return False
    font = rng.Font
    return font.Color not in (0, -16777216) or font.Italic != 0


def _relax_height(cell, errors: tuple[type[Exception], ...]) -> None:
    if cell is None:
        return
    try:
        row = cell.Row
        if row.HeightRule == _HEIGHT_EXACTLY:
            row.HeightRule = _HEIGHT_AT_LEAST
    except errors:
        _LOGGER.debug("无法访问合并单元格所在行的固定高度。", exc_info=True)


def _split_code_row(cell, errors: tuple[type[Exception], ...]) -> None:
    if cell is None:
        return
    try:
        try:
            row = cell.Row
        except errors:
            row = cell.Range.Rows
        row.AllowBreakAcrossPages = -1
        if row.HeightRule == _HEIGHT_EXACTLY:
            row.HeightRule = _HEIGHT_AT_LEAST
    except errors as error:
        raise ApiError(422, "TEMPLATE_BODY_ROW_CANNOT_SPLIT", "当前 Word 无法让代码所在行跨页，请选择可拆分的槽位。") from error


def _append_paragraph(doc, cursor: int) -> int:
    position = doc.Range(cursor, cursor)
    position.InsertAfter("\r")
    position.Collapse(_COLLAPSE_END)
    return position.Start


def _write_caption(doc, cursor: int, caption: str, baseline: dict) -> int:
    rng = doc.Range(cursor, cursor)
    rng.InsertAfter(_word_text(caption, single_line=True))
    rng.ParagraphFormat.Alignment = _ALIGN_CENTER
    _body_font(rng.Font, baseline, caption=True)
    return rng.End


def _add_figure(doc, cursor: int, path: Path, caption: str, available: float, baseline: dict,
                errors: tuple[type[Exception], ...], *, max_height_pt: float | None = None,
                reset_indents: bool = False) -> int:
    rng = doc.Range(cursor, cursor)
    inline = rng.InlineShapes.AddPicture(FileName=str(path.resolve()), LinkToFile=False, SaveWithDocument=True, Range=rng)
    inline.LockAspectRatio = -1
    if inline.Width > available:
        inline.Width = available
    if max_height_pt is not None and inline.Height > max_height_pt:
        inline.Height = max_height_pt
    paragraph = inline.Range.ParagraphFormat
    paragraph.Alignment = _ALIGN_CENTER
    if reset_indents:
        paragraph.LeftIndent = paragraph.RightIndent = paragraph.FirstLineIndent = 0
        paragraph.LineSpacingRule = 0  # wdLineSpaceSingle
        paragraph.KeepWithNext = 0
        paragraph.KeepTogether = 0
    with suppress(*errors):
        inline.AlternativeText = caption
    end = inline.Range.End
    return _write_caption(doc, _append_paragraph(doc, end), caption, baseline) if caption else end


def _add_table(doc, cursor: int, data: StructuredTable, baseline: dict) -> int:
    if data.caption:
        cursor = _append_paragraph(doc, _write_caption(doc, cursor, data.caption, baseline))
    rows = ([data.headers] if data.headers else []) + data.rows
    columns = max((len(row) for row in rows), default=0)
    if not columns:
        return cursor
    rng = doc.Range(cursor, cursor)
    table = doc.Tables.Add(Range=rng, NumRows=len(rows), NumColumns=columns, DefaultTableBehavior=1,
                           AutoFitBehavior=_AUTOFIT_WINDOW)
    for row_idx, row_values in enumerate(rows, 1):
        for column_idx, value in enumerate(row_values, 1):
            cell = _cell_content(table.Cell(row_idx, column_idx))  # Newly added and unmerged.
            cell.Text = _word_text(value, single_line=True)
            _body_font(cell.Font, baseline)
            if row_idx == 1 and data.headers:
                cell.Font.Bold = -1
    return table.Range.End


def _body_range_after_heading(doc, target: _Target, errors: tuple[type[Exception], ...]):
    start = target.start
    for left, right in reversed(target.prompt_ranges):
        doc.Range(left, right).Text = ""
    if target.summary_tail is not None:
        tail = doc.Range(target.summary_tail, target.summary_tail + 1)
        if tail.Text != "1":
            raise _invalid_slot(target.value.slot_id)
        tail.Text = ""
        start -= 1

    # Insert before the original heading terminator, leaving the heading's text intact.
    # The original terminator then belongs to the new empty paragraph at `start`.
    if start < 1 or doc.Range(start - 1, start).Text != "\r":
        raise _invalid_slot(target.value.slot_id)
    doc.Range(start - 1, start - 1).InsertAfter("\r")
    paragraph = doc.Range(start, start).Paragraphs.Item(1).Range
    if paragraph.Start != start or paragraph.Text != "\r":
        raise _invalid_slot(target.value.slot_id)
    paragraph.Style = -1  # wdStyleNormal
    with suppress(*errors):
        if paragraph.ListFormat.ListType:
            paragraph.ListFormat.RemoveNumbers()
    paragraph.ParagraphFormat.OutlineLevel = 10
    paragraph.ParagraphFormat.KeepWithNext = 0
    paragraph.ParagraphFormat.PageBreakBefore = 0
    return doc.Range(start, start)


def _write_payload(doc, target: _Target, item, rng, cell, images: dict[str, Path], baseline: dict,
                   errors: tuple[type[Exception], ...], *, body_font: bool = False) -> tuple[int, bool]:
    from .doc_com_engine import net_cell_width_pt

    reset_font = body_font or _needs_body_font(rng)
    value = _word_text(item.content)
    rng.Text = value
    if value and reset_font:
        _body_font(rng.Font, baseline)
    cursor = rng.End
    needs_break = bool(value)
    for block in item.code_blocks:
        if needs_break:
            cursor = _append_paragraph(doc, cursor)
        cursor = add_native_code(doc, cursor, block, errors, owner_title=getattr(item, "title", ""))
        needs_break = False
    if item.figures:
        available = page_usable_width_pt(rng) * 0.82
        if cell is not None:
            available = min(available, net_cell_width_pt(cell))
        if target.max_image_width_mm is not None:
            available = min(available, target.max_image_width_mm * 72 / 25.4)
        if available < 1:
            raise ApiError(422, "DOC_NATIVE_SLOT_TOO_NARROW", "模板槽位没有足够的插图空间。",
                           {"slot_id": target.value.slot_id})
        for figure in item.figures:
            if needs_break:
                cursor = _append_paragraph(doc, cursor)
            cursor = _add_figure(doc, cursor, images[figure.img_id], figure.caption, available, baseline, errors)
            needs_break = True
    for table in item.tables:
        if needs_break:
            cursor = _append_paragraph(doc, cursor)
        cursor = _add_table(doc, cursor, table, baseline)
        needs_break = False
    return cursor, needs_break


def _write_block(doc, target: _Target, images: dict[str, Path], baseline: dict,
                 errors: tuple[type[Exception], ...]) -> None:
    rng = _body_range_after_heading(doc, target, errors) if target.after_heading else doc.Range(target.start, target.end)
    cell = target.cell
    if cell is None and rng.Information(_WITHIN_TABLE):
        cell = rng.Cells.Item(1)
    cursor, needs_break = _write_payload(doc, target, target.value, rng, cell, images, baseline, errors,
                                         body_font=target.after_heading)
    for item in target.value.sub_items:
        if needs_break:
            cursor = _append_paragraph(doc, cursor)
        title = doc.Range(cursor, cursor)
        title.InsertAfter(_word_text(item.title, single_line=True))
        _body_font(title.Font, baseline)
        title.Font.Bold = -1
        cursor = title.End
        needs_break = True
        if item.content.strip() or item.code_blocks or item.figures or item.tables:
            cursor = _append_paragraph(doc, cursor)
            body = doc.Range(cursor, cursor)
            cursor, needs_break = _write_payload(doc, target, item, body, cell, images, baseline, errors, body_font=True)
    if any(item.code_blocks for item in slot_payloads(target.value)):
        _split_code_row(cell, errors)
    else:
        _relax_height(cell, errors)


def _apply_answers(doc, draft: LabReportDraft, specs: list[TemplateSlotSpec], images: dict[str, Path],
                   errors: tuple[type[Exception], ...]) -> None:
    from .doc_com_engine import _native_hierarchy, slot_baseline

    schema = {spec.slot_id: spec for spec in specs}
    if len(draft.slots) != len({value.slot_id for value in draft.slots}) or any(value.slot_id not in schema for value in draft.slots):
        raise _invalid_slot("")
    answers = {value.slot_id: value for value in draft.slots}
    parents = []
    hierarchy = _native_hierarchy(doc, parents)[0] if any(spec.parent_heading for spec in specs) else []
    targets = []
    for spec in specs:
        value = resolve_slot_content(draft, spec, answers.get(spec.slot_id))
        if not spec.enabled or value is None or not has_slot_content(value):
            continue
        if any(item.code_blocks for item in slot_payloads(value)) and not spec.allow_code:
            raise _invalid_slot(value.slot_id)
        if any(ref.img_id not in images for item in slot_payloads(value) for ref in item.figures):
            raise ApiError(422, "IMAGE_NOT_FOUND", "找不到报告引用的实验图片。", {"slot_id": value.slot_id})
        targets.append(_locate_target(doc, value, spec, hierarchy, parents))
    baseline = slot_baseline(doc)
    for target in sorted(targets, key=lambda item: (item.start, item.end), reverse=True):
        if target.inline:
            if target.value.content:
                _write_inline(doc, target, errors)
            if target.value.code_blocks:
                paragraph = doc.Range(target.start, target.start).Paragraphs.Item(1).Range
                cursor = paragraph.End - (2 if paragraph.Text.endswith("\r\x07") else 1)
                cursor = _append_paragraph(doc, cursor)
                for block in target.value.code_blocks:
                    cursor = add_native_code(doc, cursor, block, errors)
                _split_code_row(target.cell, errors)
            else:
                _relax_height(target.cell, errors)
        else:
            _write_block(doc, target, images, baseline, errors)


def _save_as(doc, path: Path, options: dict) -> None:
    with _cancel_com_after(60):
        try:
            save_as = doc.SaveAs2
        except AttributeError:
            save_as = doc.SaveAs  # WPS versions that expose only the older COM method.
        save_as(str(path), **options)


def _save_selected(doc, work: Path, formats: list[str], original_copy: Path) -> None:
    with _cancel_com_after(60):
        doc.Save()
    if "doc" in formats:
        shutil.copy2(original_copy, work / "report.doc")
    if "pdf" in formats:
        _save_as(doc, work / "report.pdf", {"FileFormat": _FORMAT_PDF})
    if "docx" in formats:
        _save_as(doc, work / "report.docx", {"FileFormat": _FORMAT_DOCX, "CompatibilityMode": _WORD_2003_LAYOUT})


def _validate_export(directory: Path, formats: list[str]) -> None:
    for extension in formats:
        path = directory / f"report.{extension}"
        if extension == "pdf":
            valid = path.is_file()
            if valid:
                with path.open("rb") as output:
                    valid = output.read(5) == b"%PDF-"
        else:
            valid = _valid_output(path)
        if not valid:
            raise ApiError(503, "DOC_NATIVE_EXPORT_FAILED", "Word/WPS 没有生成有效的成稿。", {"format": extension})


def render_doc_native(
    draft: LabReportDraft, template_path: Path, destination_dir: Path, images: dict[str, Path], formats: list[str],
    *, slots_schema: list[TemplateSlotSpec],
) -> None:
    """Edit a copy, then produce all selected outputs in one COM session."""
    draft = strip_ai_markers(draft)

    def fill(document, errors):
        _apply_answers(document, draft, slots_schema, images, errors)

    render_native_doc_copy(template_path, destination_dir, formats, fill)


def render_native_doc_copy(
    template_path: Path, destination_dir: Path, formats: list[str],
    fill: Callable[[Any, tuple[type[Exception], ...]], None],
) -> None:
    from .doc_com_engine import open_native_doc

    if not formats or any(extension not in {"doc", "pdf", "docx"} for extension in formats):
        raise ApiError(422, "INVALID_EXPORT_FORMAT", "DOC 原生模版支持 DOC、DOCX 和 PDF。")
    destination_dir.mkdir(parents=True, exist_ok=True)
    formats = list(dict.fromkeys(formats))
    with TemporaryDirectory(prefix=".doc-native-", dir=destination_dir) as directory:
        work = Path(directory).resolve()
        original_copy = work / "working.doc"
        shutil.copy2(template_path, original_copy)
        original_copy.chmod(stat.S_IREAD | stat.S_IWRITE)
        with open_native_doc(original_copy, read_only=False) as session:
            from pywintypes import com_error

            try:
                errors = (AttributeError, com_error)
                fill(session[1], errors)
                sanitize_native_document(session[1], errors)
                _save_selected(session[1], work, formats, original_copy)
            except com_error as error:
                _LOGGER.warning("原生 DOC 写入或导出失败，COM HRESULT %s", error.hresult)
                raise ApiError(503, "DOC_NATIVE_RENDER_FAILED", "Word/WPS 无法原位写入或导出这份 DOC。") from error
            finally:
                del session
        _validate_export(work, formats)
        if "pdf" in formats:
            sanitize_pdf_metadata(work / "report.pdf")
        for extension in formats:
            filename = f"report.{extension}"
            (work / filename).replace(destination_dir / filename)
