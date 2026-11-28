"""Select a safe main-story container for a guide-planned Word report."""

import re
from pathlib import Path

from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

from .doc_com_engine import (
    _ATTACH_IMAGE_GUIDE, _WD_WITHIN_TABLE, _font_snapshot, _measurement, _page_width_mm, clean_cell_text,
    clean_paragraph_text, iter_cells, native_slot_offsets, net_cell_width_pt, open_native_doc, slot_baseline,
)
from .docx_slots import (
    _body_style, _cell_net_width, _empty, _find, _heading, _int_attr, _paragraph_style_rpr, _read_slots,
    _section_width, _style_measurement,
)
from .docx_template import _HEADING_PREFIX, _SCALAR_FIELDS, _has_non_text_content, _label_field, _text
from .errors import ApiError
from .schemas import TemplateSlotSpec
from .slot_scope import structured_body_slot_count


_MM_PER_PT = 25.4 / 72
_MEGA_LABEL = re.compile(r"(?:实验|试验|测量)?(?:内容(?:与步骤)?|过程(?:与结果)?|结果(?:与分析)?|数据(?:与分析)?|记录)(?:区|栏)?")


def _main_label(text: str) -> bool:
    compact = re.sub(r"\s+", "", _HEADING_PREFIX.sub("", text.strip())).rstrip("：:")
    return bool(_MEGA_LABEL.fullmatch(compact))


def _neighbor_flags(left: str, above: str) -> tuple[bool, bool]:
    named = _main_label(left) or _main_label(above)
    cover = _label_field(left or above) in _SCALAR_FIELDS
    return named, cover and not named


def _docx_blank(paragraph: Paragraph) -> bool:
    if _empty(paragraph):
        return True
    return (not _has_non_text_content(paragraph) and _find(paragraph._p, "w:pPr/w:pageBreakBefore") is None
            and not paragraph._p.xpath(".//m:oMath | .//m:oMathPara")
            and bool(_ATTACH_IMAGE_GUIDE.fullmatch(_text(paragraph).strip())))


def docx_cell_paragraphs(document, cell) -> tuple[list[Paragraph], bool] | None:
    if cell.vMerge == "continue" or not cell.p_lst or cell.tbl_lst:
        return None
    paragraphs = [Paragraph(p, document) for p in cell.p_lst]
    first = paragraphs[0]
    keep_label = _main_label(_text(first)) and not _has_non_text_content(first)
    if not all(_docx_blank(p) for p in paragraphs[int(keep_label):]):
        return None
    return paragraphs, keep_label


def iter_docx_cells(document):
    for table_index, table in enumerate(document.tables, 1):
        above = {}
        for row_index, row in enumerate(table._tbl.tr_lst, 1):
            left = ""
            column = row.grid_before + 1
            current = {}
            for cell in row.tc_lst:
                if cell.vMerge != "continue":
                    nearby, cover = _neighbor_flags(left, above.get(column, ""))
                    locator = {"table_idx": table_index, "row": row_index, "col": column}
                    yield locator, cell, nearby, cover
                    left = _text(Paragraph(cell.p_lst[0], document)) if cell.p_lst else ""
                    for index in range(column, column + cell.grid_span):
                        current[index] = left
                column += cell.grid_span
            above = current


def outline_style(source, name: str) -> str | None:
    try:
        return source.styles[name].name
    except KeyError:
        return None


def _docx_heading_sample(document) -> dict:
    for paragraph in document.paragraphs:
        if _has_non_text_content(paragraph) or not 0 < len(_text(paragraph).strip()) <= 70:
            continue
        run = next((run for run in paragraph.runs if run.text.strip()), None)
        style_name = paragraph.style.name if paragraph.style is not None else ""
        if run is None or not (_heading(paragraph) or run.bold or style_name in {"Title", "标题"}):
            continue
        sampled = _style_measurement(None, _paragraph_style_rpr(paragraph), None)
        sampled.update(_style_measurement(None, run._r.rPr, None))
        if sampled:
            return sampled
    return {}


def _docx_anchors(document, *, get_mega: bool):
    sample_ppr, sample_rpr = _body_style(document)
    sample = _style_measurement(sample_ppr, sample_rpr, None)
    style = {
        "heading1_style": outline_style(document, "Heading 1"),
        "heading2_style": outline_style(document, "Heading 2"),
        "body_style": outline_style(document, "Normal"),
        "sample_style": sample,
    }
    if not style["heading1_style"] or not style["heading2_style"]:
        style["heading_sample"] = _docx_heading_sample(document)
    body = document._element.body
    paragraph_indexes = {paragraph._p: index for index, paragraph in enumerate(document.paragraphs, 1)}
    trailing = []
    for node in reversed(body):
        if node.tag == qn("w:sectPr"):
            continue
        index = paragraph_indexes.get(node)
        if index is None or not _docx_blank(Paragraph(node, document)):
            break
        trailing.append(index)
    open_locator = {"para_idx": trailing[-1]} if trailing else {"append": True}
    open_body = {"kind": "open_body", "locator": open_locator, **style}

    mega = []
    if get_mega:
        for locator, cell, nearby, cover in iter_docx_cells(document):
            if cover:
                continue
            validated = docx_cell_paragraphs(document, cell)
            if validated is None:
                continue
            paragraphs, keep_label = validated
            page_width = _section_width(body, body, paragraphs[0]._p, "body")
            width = _cell_net_width(cell, page_width)
            height = _int_attr(_find(cell.getparent(), "w:trPr/w:trHeight"), "val") * _MM_PER_PT / 20
            named = keep_label or nearby
            if width > 0:
                anchor = {"kind": "mega_cell", "locator": locator, "net_width_mm": round(width, 3), **style}
                mega.append((named, width, (width >= 114 or width >= page_width * 0.75 - 6) and (named or height >= 20), anchor))
    return open_body, trailing, mega


def _native_blank(rng, text: str) -> bool:
    from .doc_com_engine import _blank_cell

    return _blank_cell(rng, text)


def native_cell_label(cell) -> bool | None:
    window = cell.Range
    text = clean_cell_text(window.Text)
    if not text:
        return False if _native_blank(window, text) else None
    lines = text.split("\r")
    keep_label = _main_label(lines[0])
    if _native_blank(window, "\r".join(lines[int(keep_label):]).strip()):
        return keep_label
    return None


def iter_native_cells(document):
    for table_index, table in enumerate(document.Tables, 1):
        if table.NestingLevel != 1:
            continue
        left_by_row = {}
        above = {}
        for cell in iter_cells(table):
            row, column = int(cell.RowIndex), int(cell.ColumnIndex)
            nearby, cover = _neighbor_flags(left_by_row.get(row, ""), above.get(column, ""))
            yield {"table_idx": table_index, "row": row, "col": column}, cell, nearby, cover
            text = clean_cell_text(cell.Range.Text)
            left_by_row[row] = text
            if text:
                above[column] = text


def _native_anchors(document, *, get_mega: bool):
    from pywintypes import com_error

    def style_name(index: int) -> str | None:
        try:
            return str(document.Styles.Item(index).NameLocal)
        except (AttributeError, com_error):
            return None

    style = {
        "heading1_style": style_name(-2), "heading2_style": style_name(-3), "body_style": style_name(-1),
        "sample_style": slot_baseline(document),
    }
    sample_heading = not style["heading1_style"] or not style["heading2_style"]
    trailing = []
    for index, paragraph in enumerate(document.Paragraphs, 1):
        rng = paragraph.Range
        in_table = rng.Information(_WD_WITHIN_TABLE)
        if not in_table and paragraph.Format.PageBreakBefore != -1 and _native_blank(rng, rng.Text.strip("\r\t ")):
            trailing.append(index)
        else:
            trailing.clear()
        if sample_heading and not in_table and 0 < len(clean_paragraph_text(rng.Text)) <= 70:
            if paragraph.OutlineLevel in {1, 2} or rng.Font.Bold == -1:
                style["heading_sample"] = _font_snapshot(rng.Font)
                sample_heading = False
    open_locator = {"para_idx": trailing[0]} if trailing else {"append": True}
    open_body = {"kind": "open_body", "locator": open_locator, **style}

    mega = []
    if get_mega:
        for locator, cell, nearby, cover in iter_native_cells(document):
            keep_label = native_cell_label(cell)
            if keep_label is None or cover:
                continue
            named = keep_label or nearby
            width = max(0.0, net_cell_width_pt(cell) * _MM_PER_PT - (6 - 12 * _MM_PER_PT))
            page_width = _page_width_mm(cell.Range)
            try:
                height = _measurement(cell.Height) * _MM_PER_PT
            except (AttributeError, com_error):
                height = 0
            if width > 0:
                anchor = {"kind": "mega_cell", "locator": locator, "net_width_mm": round(width, 3), **style}
                mega.append((named, width, (width >= 114 or width >= page_width * 0.75 - 6) and (named or height >= 20), anchor))
    return open_body, trailing, mega


def detect_word_layout(source: Path, engine: str, *, requested: str | None = None,
                       slots_schema: list[TemplateSlotSpec] | None = None) -> tuple[str, dict | None]:
    if requested == "fine_slots":
        return "fine_slots", None
    if requested not in {None, "open_body", "mega_cell"} or engine not in {"docx", "doc_native"}:
        raise ApiError(422, "INVALID_TEMPLATE_LAYOUT", "该模板不支持所选 Word 版式。")
    if slots_schema is not None and structured_body_slot_count(slots_schema) >= 2:
        return "fine_slots", None

    if engine == "docx":
        document, scanned = _read_slots(source)
        fine = structured_body_slot_count([slot.spec for slot in scanned])
        if fine >= 2:
            return "fine_slots", None
        open_body, trailing, mega = _docx_anchors(document, get_mega=requested != "open_body")
    else:
        with open_native_doc(source, read_only=True) as session:
            document = session[1]
            slots = slots_schema if slots_schema is not None else [slot for _, slot in native_slot_offsets(document, {})]
            fine = structured_body_slot_count(slots)
            if fine >= 2:
                del document, session
                return "fine_slots", None
            open_body, trailing, mega = _native_anchors(document, get_mega=requested != "open_body")
            del document, session

    if requested == "open_body":
        return "open_body", open_body
    candidates = [item for item in mega if requested == "mega_cell" or item[2]]
    if candidates:
        return "mega_cell", max(candidates, key=lambda item: item[:2])[3]
    if requested == "mega_cell":
        raise ApiError(422, "TEMPLATE_BODY_CELL_NOT_FOUND", "模板中没有可以安全填充的空白单元格。")
    if trailing and fine == 0:
        return "open_body", open_body
    return "fine_slots", None
