"""Scan legacy Word documents through an isolated native Office session."""

from __future__ import annotations

import logging
import re
from bisect import bisect_right
from collections.abc import Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .doc_converter import (
    OFFICE_COM_LOCK,
    _cancel_com_after,
    _com_runtime,
    _has_ole_signature,
    _registered_com_engines,
    _valid_output,
)
from .docx_slots import _guidance
from .docx_template import _COVER_LABEL_PATTERN, _SCALAR_FIELDS, _blank, _label_field
from .errors import ApiError
from .schemas import EnvToolStatus, LabReportDraft, TemplateSlotSpec
from .word_structure import _ATTACH_IMAGE_GUIDE, ParagraphMark, hierarchy_slots, parent_heading, slot_policy

_LOGGER = logging.getLogger(__name__)
_WD_WITHIN_TABLE = 12
_WD_FORMAT_PDF = 17
_POINT_TO_MM = 25.4 / 72
_MIN_SPACING = 2
_MAX_SLOTS = 250
COM_NOT_DEFINED = 9999999
_DEFAULT_BASELINE = {"font_east_asia": "宋体", "font_ascii": "Times New Roman", "font_size_pt": 11.0}
_INLINE_LABEL = re.compile(rf"(?P<label>{_COVER_LABEL_PATTERN}|[^\s:：＿_]{{1,40}})\s*[：:]", re.IGNORECASE)
_UNDERSCORES = re.compile(r"[\s\u3000\xa0]*([_＿]{2,})")
_COVER_SPACES = re.compile(r"[ \u3000\xa0]{2,}$")
_HEADING_QUALIFIER = re.compile(r"[（(][^（）()]{1,18}[）)]$")


class DocNativeUnavailable(ApiError):
    def __init__(self, detail: dict | None = None):
        super().__init__(503, "DOC_NATIVE_UNAVAILABLE", "未检测到可使用的本地 Word/WPS 原生 DOC 引擎。", detail)


class _BusyEditor(Exception):
    """COM returned a session already occupied by the user."""


class _DocumentOpenFailed(Exception):
    """The application accepted automation but could not open the source."""


def doc_native_status() -> EnvToolStatus:
    editors = _registered_com_engines()
    if editors and _com_runtime() is not None:
        return EnvToolStatus(ok=True, detail=f"DOC 原生读写优先使用 {editors[0][1]}（COM）。")
    return EnvToolStatus(
        ok=False, detail="未检测到本地 Word/WPS COM。", install_hint="在 Windows 安装 Microsoft Word 或启用 WPS 的 COM 接口。",
    )


def _close(document, errors, prog_id: str) -> None:
    try:
        with _cancel_com_after(5):
            try:
                document.Close(SaveChanges=False)
            except TypeError:
                document.Close(False)
    except errors as error:
        _LOGGER.warning("%s could not close the native document (%s)", prog_id, type(error).__name__)


@contextmanager
def _open_with_editor(dispatch, prog_id: str, path: Path, read_only: bool, errors):
    app = document = options = None
    changed_options = {}
    owned = True
    try:
        with _cancel_com_after(15):
            app = dispatch(prog_id)
            if app.Documents.Count or app.Visible:
                owned = False
                raise _BusyEditor(prog_id)
            app.Visible = False
            app.DisplayAlerts = 0
            app.ScreenUpdating = False
            app.AutomationSecurity = 3  # msoAutomationSecurityForceDisable
            options = getattr(app, "Options", None)
            if options is not None:
                for setting in ("UpdateLinksAtOpen", "UpdateLinksAtPrint", "UpdateFieldsAtPrint"):
                    try:
                        current = getattr(options, setting)
                        setattr(options, setting, False)
                    except (AttributeError, errors[0]):
                        continue  # WPS does not expose every Word application option.
                    changed_options[setting] = current

        arguments = {
            "ReadOnly": read_only, "ConfirmConversions": False,
            "AddToRecentFiles": False, "PasswordDocument": uuid4().hex,
        }
        if prog_id == "Word.Application" and path.suffix.lower() == ".doc":
            arguments["Format"] = 1  # wdOpenFormatDocument
        try:
            with _cancel_com_after(25):
                document = app.Documents.Open(str(path), **arguments)
                if bool(document.ReadOnly) != read_only:
                    raise _DocumentOpenFailed(prog_id)
        except errors as error:
            raise _DocumentOpenFailed(prog_id) from error
        yield app, document
    finally:
        try:
            if document is not None:
                _close(document, errors, prog_id)
                document = None
        finally:
            if app is not None and owned:
                try:
                    with _cancel_com_after(5):
                        try:
                            for name, value in changed_options.items():
                                setattr(options, name, value)
                        finally:
                            app.Quit()
                except errors as error:
                    _LOGGER.warning("%s could not quit the native Office session (%s)", prog_id, type(error).__name__)
            options = app = None


@contextmanager
def open_native_doc(path: Path, *, read_only: bool):
    """Open a standalone DOC COM session, serializing it with legacy conversion."""
    with _open_native_word_document(path, read_only=read_only, extension=".doc") as session:
        yield session


@contextmanager
def open_native_docx(path: Path):
    """Open a validated DOCX read-only in an isolated Office session."""
    with _open_native_word_document(path, read_only=True, extension=".docx") as session:
        yield session


@contextmanager
def _open_native_word_document(path: Path, *, read_only: bool, extension: str):
    try:
        path = path.resolve(strict=True)
        valid = path.is_file() and (_has_ole_signature(path) if extension == ".doc" else _valid_output(path))
    except OSError:
        valid = False
    format_name = extension[1:].upper()
    if not valid or path.suffix.lower() != extension:
        raise ApiError(422, f"INVALID_{format_name}", f"文件不是可读取的 Word {format_name} 文档。")

    editors = _registered_com_engines()
    runtime = _com_runtime() if editors else None
    if runtime is None:
        raise DocNativeUnavailable()
    pythoncom, dispatch, com_error = runtime
    errors = (com_error, AttributeError, TypeError, OSError)
    with OFFICE_COM_LOCK:
        try:
            pythoncom.CoInitialize()
        except errors as error:
            raise DocNativeUnavailable() from error
        try:
            open_failed = False
            with ExitStack() as session:
                for prog_id, _name in editors:
                    try:
                        app, document = session.enter_context(_open_with_editor(dispatch, prog_id, path, read_only, errors))
                    except _DocumentOpenFailed:
                        open_failed = True
                    except (*errors, _BusyEditor) as error:
                        _LOGGER.info("%s could not start DOC automation (%s)", prog_id, type(error).__name__)
                    else:
                        break
                else:
                    if open_failed:
                        raise ApiError(422, f"INVALID_{format_name}", f"本机 Word/WPS 无法打开 {format_name} 文件，请检查加密、损坏或锁定状态。")
                    raise DocNativeUnavailable()

                try:
                    yield app, document
                except com_error as error:
                    code = "DOC_NATIVE_SCAN_FAILED" if read_only else "DOC_NATIVE_RENDER_FAILED"
                    raise ApiError(422, code, f"本机 Word/WPS 无法完成原生 {format_name} 操作。") from error
                finally:
                    document = app = None
        finally:
            pythoncom.CoUninitialize()


def clean_cell_text(text: str) -> str:
    return text.rstrip("\r\x07\x0b ").strip()


def clean_paragraph_text(text: str) -> str:
    return text.strip("\r\x07\x0b \t")


def iter_cells(table):
    """Enumerate physical cells, avoiding Table.Cell and the logical Rows collection."""
    level = getattr(table, "NestingLevel", None)
    for cell in table.Range.Cells:
        if level is None or getattr(cell, "NestingLevel", level) == level:
            yield cell


def _measurement(value, default: float = 0) -> float:
    return float(value) if isinstance(value, (int, float)) and 0 <= value < COM_NOT_DEFINED else default


def net_cell_width_pt(cell) -> float:
    return max(0.0, _measurement(cell.Width) - _measurement(cell.LeftPadding) - _measurement(cell.RightPadding) - 12)


def _font_snapshot(font) -> dict:
    size = _measurement(font.Size, _DEFAULT_BASELINE["font_size_pt"])
    far_east = font.NameFarEast
    western = font.NameAscii
    return {
        "font_east_asia": far_east if isinstance(far_east, str) and far_east else _DEFAULT_BASELINE["font_east_asia"],
        "font_ascii": western if isinstance(western, str) and western else _DEFAULT_BASELINE["font_ascii"],
        "font_size_pt": size or _DEFAULT_BASELINE["font_size_pt"],
    }


def slot_baseline(doc) -> dict:
    """Find a normal body range, falling back to Word's Normal style."""
    for paragraph in doc.Paragraphs:
        rng = paragraph.Range
        text = clean_paragraph_text(rng.Text)
        if (len(text) >= 24 and paragraph.OutlineLevel == 10 and not rng.Information(_WD_WITHIN_TABLE)
                and not _UNDERSCORES.search(text) and rng.Font.Color in {0, -16777216} and not rng.Font.Italic):
            return _font_snapshot(rng.Font)
    try:
        return _font_snapshot(doc.Styles.Item(-1).Font)  # wdStyleNormal
    except (AttributeError, TypeError):
        return dict(_DEFAULT_BASELINE)


def _page_width_mm(rng) -> float:
    layout = rng.PageSetup
    usable = max(0.0, _measurement(layout.PageWidth) - _measurement(layout.LeftMargin) - _measurement(layout.RightMargin))
    return round(usable * _POINT_TO_MM, 3)


def _blank_cell(rng, text: str) -> bool:
    return (not re.search(r"[\x07\x0c]", text)
            and (_blank(text) or _guidance(text) or _ATTACH_IMAGE_GUIDE.fullmatch(text))
            and not (rng.InlineShapes.Count or rng.Fields.Count))


def editable_cell(cell) -> bool:
    rng = cell.Range
    return _blank_cell(rng, clean_cell_text(rng.Text))


def _make_slot(kind, label: str, locator: dict, width_mm: float, fonts: dict, *, net_width_mm=None, parent=""):
    field = _label_field(label) if not parent else None
    style = dict(fonts)
    if field in _SCALAR_FIELDS:
        style["cover_field"] = field
    usable_width = width_mm if net_width_mm is None else net_width_mm
    return TemplateSlotSpec(
        slot_id="pending", slot_type=kind, label=f"{parent} > {label}" if parent else label, locator=locator,
        width_mm=width_mm, net_width_mm=net_width_mm, sample_style=style, parent_heading=parent,
        required_fill=kind == "inline_blank" or field in _SCALAR_FIELDS,
        **slot_policy(label, field=field, image_room=kind != "inline_blank" and field not in _SCALAR_FIELDS and usable_width >= 2),
    )


def nearest_parent_heading(parents: Sequence[tuple[int, str]], position: int) -> str:
    index = bisect_right(parents, position, key=lambda entry: entry[0])
    return parents[index - 1][1] if index else ""


def _cell_slots(doc, style: dict, parents=()):
    for table_idx, table in enumerate(doc.Tables, 1):
        above = {}
        left_by_row = {}
        seen = set()
        for cell in iter_cells(table):
            rng = cell.Range
            row, col = int(cell.RowIndex), int(cell.ColumnIndex)
            if (row, col) in seen:
                continue
            seen.add((row, col))
            text = clean_cell_text(rng.Text)
            parent = nearest_parent_heading(parents, rng.Start)
            if _blank_cell(rng, text):
                label = left_by_row.get(row) or above.get(col)
                if label:
                    net_width = round(net_cell_width_pt(cell) * _POINT_TO_MM, 3)
                    yield rng.Start, _make_slot(
                        "table_cell", label, {"table_idx": table_idx, "row": row, "col": col},
                        round(_measurement(cell.Width) * _POINT_TO_MM, 3), style, net_width_mm=net_width,
                        parent=parent,
                    )
                left_by_row.pop(row, None)
            elif len(text) <= 80 and not re.search(r"[\x07\x0c]", text) and (
                not re.search(r"[\r\x0b]", text) or (not parent and _label_field(text) in _SCALAR_FIELDS)
            ):
                left_by_row[row] = text
                above[col] = text
            else:
                left_by_row.pop(row, None)


def _utf16_offset(text: str, offset: int) -> int:
    return len(text[:offset].encode("utf-16-le", errors="surrogatepass")) // 2


def _underlined_cover_spaces(doc, rng, text: str):
    match = _COVER_SPACES.search(text)
    if match is None:
        return None
    prefix = text[:match.start()].strip()
    if not prefix or len(prefix) > 35:
        return None
    field = _label_field(prefix)
    if field not in _SCALAR_FIELDS:
        return None
    first = rng.Start + _utf16_offset(text, match.start())
    last = rng.Start + _utf16_offset(text, match.end())
    underline = doc.Range(first, last).Font.Underline
    # Fixed-width cover lines in legacy templates may mix underlined and plain spaces.
    if underline not in {0, COM_NOT_DEFINED} or match.end() - match.start() >= 6:
        return prefix, prefix, match.start(), match.end()
    return None


def _inline_slots(text: str):
    labels = list(_INLINE_LABEL.finditer(text))
    for i, label in enumerate(labels):
        start = label.end()
        stop = labels[i + 1].start() if i + 1 < len(labels) else len(text)
        contents = text[start:stop]
        if blank := _UNDERSCORES.match(contents):
            left, right = start + blank.start(1), start + blank.end(1)
        elif len(contents) >= _MIN_SPACING and not contents.strip() and _label_field(label["label"]) in _SCALAR_FIELDS:
            trailing_alignment = 1 if i + 1 < len(labels) else 0
            left, right = start, stop - trailing_alignment
            if right - left < _MIN_SPACING:
                continue
        else:
            continue
        yield label["label"], label.group(), left, right


def _spaced_cover_underscores(text: str):
    if match := re.search(r"[_＿]{2,}\s*$", text):
        prefix = text[:match.start()].rstrip()
        if prefix and _label_field(prefix) in _SCALAR_FIELDS:
            return prefix.rstrip("：:"), prefix, match.start(), match.start() + len(match[0].rstrip())
    return None


@dataclass(frozen=True)
class _ParagraphCandidate:
    index: int
    text: str
    heading: bool


def _native_hierarchy(doc, parents=None):
    marks = []
    for index, paragraph in enumerate(doc.Paragraphs, 1):
        rng = paragraph.Range
        text = clean_paragraph_text(rng.Text)
        in_table = bool(rng.Information(_WD_WITHIN_TABLE))
        if parents is not None and not in_table and (title := parent_heading(text)):
            parents.append((rng.Start, title))
        has_payload = bool(rng.InlineShapes.Count or rng.Fields.Count)
        replaceable = not in_table and not has_payload and (_blank(text.strip("\x0c")) or _guidance(text))
        marks.append(ParagraphMark(index, text, replaceable, in_table=in_table,
                                   heading=not has_payload and paragraph.OutlineLevel in {1, 2},
                                   prompt=replaceable and _guidance(text)))
    return hierarchy_slots(marks)


def _paragraph_slots(doc, style: dict, structure=None):
    hierarchy, checked = structure if structure is not None else _native_hierarchy(doc)
    headings = {slot.index: slot for slot in hierarchy}
    previous = None
    for index, paragraph in enumerate(doc.Paragraphs, 1):
        rng = paragraph.Range
        text = rng.Text.rstrip("\r\x07\x0b")
        if not (rng.InlineShapes.Count or rng.Fields.Count):
            inline_slots = list(_inline_slots(text))
            if not inline_slots and (cover_space := _spaced_cover_underscores(text) or _underlined_cover_spaces(doc, rng, text)):
                inline_slots.append(cover_space)
            for label, prefix, start, end in inline_slots:
                offset = _utf16_offset(text, start)
                locator = {"para_idx": index, "label_prefix": prefix, "start": offset, "end": _utf16_offset(text, end)}
                yield rng.Start + offset, _make_slot("inline_blank", label, locator, _page_width_mm(rng), style)

        if rng.Information(_WD_WITHIN_TABLE):
            previous = None
            continue
        clean = clean_paragraph_text(text)
        if index in checked:
            if heading := headings.get(index):
                locator = {"para_idx": index, "anchor_text": heading.text}
                yield rng.End, _make_slot("after_paragraph", heading.text, locator, _page_width_mm(rng), style,
                                          parent=heading.parent)
            previous = None
            continue
        if (previous and previous.heading and not clean and not rng.InlineShapes.Count and not rng.Fields.Count
                and paragraph.Format.PageBreakBefore != -1):
            locator = {"para_idx": previous.index, "anchor_text": previous.text}
            yield rng.Start, _make_slot("after_paragraph", previous.text, locator, _page_width_mm(rng), style)

        plain_heading = clean.rstrip(":：")
        label = _label_field(plain_heading) or _label_field(_HEADING_QUALIFIER.sub("", plain_heading))
        heading = bool(clean and not rng.InlineShapes.Count and not rng.Fields.Count and (
            paragraph.OutlineLevel in {1, 2} or label and label not in _SCALAR_FIELDS
            or len(clean) <= 70 and clean.endswith((":", "：", "？", "?"))
        ))
        previous = _ParagraphCandidate(index, clean, heading)


def native_slot_offsets(doc, style: dict):
    parents = []
    structure = _native_hierarchy(doc, parents)
    yield from _cell_slots(doc, style, parents)
    yield from _paragraph_slots(doc, style, structure)


def scan_doc_slots(doc_path: Path, *, preview_pdf: Path | None = None) -> list[TemplateSlotSpec]:
    """Scan a DOC in its original format, optionally rendering a PDF preview."""
    with open_native_doc(doc_path, read_only=True) as (_, doc):
        style = slot_baseline(doc)
        located = []
        for item in native_slot_offsets(doc, style):
            located.append(item)
            if len(located) > _MAX_SLOTS:
                raise ApiError(422, "INVALID_TEMPLATE", "DOC 模版的待填写位置超过处理数量限制。")

        if preview_pdf is not None and located:
            preview_pdf.parent.mkdir(parents=True, exist_ok=True)
            try:
                with _cancel_com_after(30):
                    doc.ExportAsFixedFormat(str(preview_pdf.resolve()), _WD_FORMAT_PDF, OpenAfterExport=False)
            except Exception as error:
                preview_pdf.unlink(missing_ok=True)
                _LOGGER.info("Native DOC preview unavailable (%s)", type(error).__name__)

        return [slot.model_copy(update={"slot_id": f"native_{index}"})
                for index, (_, slot) in enumerate(sorted(located, key=lambda item: item[0]), 1)]


def render_doc_native(
    draft: LabReportDraft, template_path: Path, staging: Path, images: dict[str, Path],
    formats: list[str], *, slots_schema: list[TemplateSlotSpec],
) -> None:
    from .doc_com_render import render_doc_native as render

    render(draft, template_path, staging, images, formats, slots_schema=slots_schema)
