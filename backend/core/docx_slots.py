"""Read and fill blank locations in an uploaded Word document in place."""

from __future__ import annotations

import re
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.image.exceptions import InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import CT_Tbl, OxmlElement
from docx.oxml.ns import nsmap, qn
from docx.shared import Mm, RGBColor
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from lxml import etree
from PIL import Image

from .docx_template import (
    _COVER_LABEL_PATTERN, _blank, _has_non_text_content, _label_field, _multiline_cover_label, _scan_docx,
    _SCALAR_FIELDS, _text, _text_segments,
)
from .errors import ApiError
from .export_cleaning import sanitize_docx_document
from .rich_text import SUBHEADING
from .sanitizer import strip_ai_markers
from .schemas import LabReportDraft, TemplateSlotContent, TemplateSlotSpec
from .slot_scope import resolve_slot_content
from .word_structure import (
    _ATTACH_IMAGE_GUIDE, HeadingSlot, ParagraphMark, has_slot_content, hierarchy_slots,
    legacy_summary_text, match_heading_slot, parent_heading, slot_payloads, slot_policy,
)

_P = qn("w:p")
_TC = qn("w:tc")
_TBL = qn("w:tbl")
_TWIPS_PER_MM = 1440 / 25.4
_BLANK_LINE = re.compile(r"[_＿]{2,}")
_INLINE_LABEL = re.compile(r"([^：:\n\t]+)[：:][ \u3000\xa0]*$")
_INLINE_COVER_LABEL = re.compile(rf"({_COVER_LABEL_PATTERN})\s*[：:]\s*$", re.IGNORECASE)
_GUIDANCE = re.compile(
    r"[（(【\[]?\s*(?:请?在?此处|请于此|请?在此|请在这里|待)"
    r"(?:填写|填入|粘贴|插入|输入|补充|记录|绘制|附上|放置|贴图|添加)"
    r"[^。！？!?（）()\[\]【】\r\n]{0,70}[）)】\]]?"
)


@dataclass(frozen=True)
class _WordSlot:
    spec: TemplateSlotSpec
    paragraph: Paragraph
    ppr: etree._Element | None
    rpr: etree._Element | None
    page_width_mm: float
    anchor: etree._Element | None = None
    span: tuple[int, int] | None = None
    cell: etree._Element | None = None
    fallback_style: bool = False
    prompt_nodes: tuple[etree._Element, ...] = ()


def _find(node, path):
    return node.find(path, namespaces=nsmap) if node is not None else None


def _attr(node, name, default=None):
    return node.get(qn("w:" + name), default) if node is not None else default


def _int_attr(node, name, default=0):
    try:
        return int(_attr(node, name, default))
    except ValueError:
        return default


def _flag(node):
    return node is not None and _attr(node, "val", "1") not in {"0", "false", "off"}


def _guidance(value):
    return bool(_GUIDANCE.fullmatch(value.strip()) or _ATTACH_IMAGE_GUIDE.fullmatch(value.strip()))


def _empty(paragraph):
    return (not _has_non_text_content(paragraph)
            and not _flag(_find(paragraph._p, "w:pPr/w:pageBreakBefore"))
            and not paragraph._p.xpath(".//m:oMath | .//m:oMathPara")
            and (_blank(_text(paragraph)) or _guidance(_text(paragraph))))


def _heading(paragraph):
    value = _text(paragraph).strip()
    if not value or _empty(paragraph) or _has_non_text_content(paragraph) or _BLANK_LINE.search(value):
        return False
    field = _label_field(value.rstrip("：:"))
    style = paragraph.style
    return bool((field and field not in _SCALAR_FIELDS)
                or (style is not None and (style.style_id.lower().startswith("heading")
                                           or style.name.startswith("标题")))
                or (len(value) <= 70 and value.endswith(("：", ":", "？", "?")))
                or _find(paragraph._p, "w:pPr/w:outlineLvl") is not None)


def _styled_runs(paragraph):
    return [run._element.rPr for run in paragraph.runs if run._element.rPr is not None]


def _colored_or_italic(rpr):
    color = _find(rpr, "w:color")
    return (_flag(_find(rpr, "w:i")) or _flag(_find(rpr, "w:iCs"))
            or _attr(color, "val", "auto").upper() not in {"000000", "AUTO"}
            or _attr(color, "themeColor", "text1") not in {"text1", "dark1"})


def _paragraph_style_rpr(paragraph):
    style = paragraph.style
    return _find(style._element, "w:rPr") if style is not None else None


def _body_style(document):
    for paragraph in document.paragraphs:
        if _empty(paragraph) or _heading(paragraph) or _BLANK_LINE.search(_text(paragraph)):
            continue
        style = _paragraph_style_rpr(paragraph)
        if _colored_or_italic(style):
            continue
        for run in paragraph.runs:
            if not run.text.strip() or run.bold or _colored_or_italic(run._r.rPr):
                continue
            return paragraph._p.pPr, run._r.rPr if run._r.rPr is not None else style
    normal = document.styles.default(WD_STYLE_TYPE.PARAGRAPH)
    if normal is None:
        return None, None
    return _find(normal._element, "w:pPr"), _find(normal._element, "w:rPr")


def _style_measurement(ppr, rpr, legacy_key):
    fonts = _find(rpr, "w:rFonts")
    style = {key: val for key, val in {
        "paragraph_style": _attr(_find(ppr, "w:pStyle"), "val"),
        "alignment": _attr(_find(ppr, "w:jc"), "val"),
        "font_east_asia": _attr(fonts, "eastAsia"),
        "font_ascii": _attr(fonts, "ascii"),
        "font_size_half_point": _attr(_find(rpr, "w:sz"), "val"),
        "color": _attr(_find(rpr, "w:color"), "val"),
        "legacy_slot_key": legacy_key,
    }.items() if val is not None}
    for name in ("ind", "spacing"):
        node = _find(ppr, "w:" + name)
        if node is not None:
            style[name] = {etree.QName(key).localname: val for key, val in node.attrib.items()}
    return style


def _location(root, node, root_key):
    indices = []
    while node is not root:
        parent = node.getparent()
        indices.append(str(parent.index(node)))
        node = parent
    return "/".join([root_key, *reversed(indices)])


def _section_width(body, root, node, root_key):
    section = body.sectPr
    if root is body:
        while node.getparent() is not body:
            node = node.getparent()
        for candidate in (node, *node.itersiblings()):
            ending = _find(candidate, "w:pPr/w:sectPr")
            if ending is not None:
                section = ending
                break
    else:
        section = next((ending for ending in body.xpath(".//w:sectPr") if any(
            child.get(qn("r:id")) == root_key for child in ending
        )), section)
    margins = _find(section, "w:pgMar")
    size = _find(section, "w:pgSz")
    available = _int_attr(size, "w", 11906) - sum(
        _int_attr(margins, side, default) for side, default in (("left", 1440), ("right", 1440), ("gutter", 0))
    )
    return max(0, available / _TWIPS_PER_MM)


def _cell_net_width(cell, page_width):
    row, table = cell.getparent(), cell.getparent().getparent()
    column = row.grid_before + sum(previous.grid_span for previous in cell.itersiblings(preceding=True) if previous.tag == _TC)
    grid = table.findall("w:tblGrid/w:gridCol", namespaces=nsmap)
    grid_width = sum(_int_attr(grid_col, "w") for grid_col in grid[column:column + cell.grid_span])
    preferred = _find(cell, "w:tcPr/w:tcW")
    kind, width = _attr(preferred, "type"), _int_attr(preferred, "w")
    if kind == "pct":
        width = width * page_width * _TWIPS_PER_MM / 5000
    elif kind != "dxa":
        width = 0
    width = (min(width, grid_width) if width and grid_width and cell.grid_span > 1 else width) or grid_width
    if not width:
        width = cell.grid_span * page_width * _TWIPS_PER_MM / max(len(grid), 1)

    cell_margins = _find(cell, "w:tcPr/w:tcMar")
    table_margins = _find(table, "w:tblPr/w:tblCellMar")
    for names in (("start", "left"), ("end", "right")):
        margin = next((candidate for block in (cell_margins, table_margins) for name in names
                       if (candidate := _find(block, "w:" + name)) is not None), None)
        width -= _int_attr(margin, "w", 108)
    return max(0, width / _TWIPS_PER_MM - 6)


def _underlined_spaces(paragraph):
    offset = 0
    for node, value in _text_segments(paragraph._p):
        if node is not None and len(value) >= 2 and not value.strip():
            underline = _find(node.getparent(), "w:rPr/w:u")
            if underline is not None and _attr(underline, "val") not in {"none", "0", "false"}:
                yield offset, offset + len(value)
        offset += len(value)


def _inline_fields(paragraph):
    value = _text(paragraph)
    if _has_non_text_content(paragraph):
        return
    # Offsets follow the same text stream at scan and render time.
    ranges = [(match.start(), match.end()) for match in _BLANK_LINE.finditer(value)]
    ranges.extend(_underlined_spaces(paragraph))
    offset = 0
    for start, end in sorted(ranges):
        if start < offset:
            continue
        preceding = value[offset:start]
        match = _INLINE_COVER_LABEL.search(preceding) or _INLINE_LABEL.search(preceding)
        offset = end
        if match and (label := match[1].strip()) and len(label) <= 70:
            yield label, (start, end)
        elif (label := preceding.strip()) and _label_field(label) in _SCALAR_FIELDS:
            yield label, (start, end)
    if not ranges and (trailing := re.search(r"[ \u3000\xa0]{6,}$", value)):
        label = value[:trailing.start()].rstrip("：: ")
        if _label_field(label) in _SCALAR_FIELDS:
            yield label, trailing.span()


def _run_for_span(paragraph, span):
    offset = 0
    for node, value in _text_segments(paragraph._p):
        if offset <= span[0] < offset + len(value) and node is not None:
            return _find(node.getparent(), "w:rPr")
        offset += len(value)
    return None


def _legacy_key(old, paragraph, label, span, anchor):
    matches = old[paragraph._p] + old[anchor]
    field = _label_field(label)
    return next((slot.description.slot_key for slot in matches if span is not None and slot.span == span),
                next((slot.description.slot_key for slot in matches if field and slot.description.mapped_field == field),
                     matches[0].description.slot_key if len(matches) == 1 and span is None else None))


def _cell_label(column, left, labels_above, table_number, row_number, content):
    if left and (_label_field(left.rstrip("：:")) or column not in labels_above):
        return left
    if column in labels_above:
        return labels_above[column]
    if _guidance(content):
        return content.strip("（）()【】[] ")
    return f"表格 {table_number} 第{row_number}行第{column + 1}列"


def _read_slots(source):
    document, legacy, _ = _scan_docx(source)
    old = defaultdict(list)
    for slot in legacy:
        old[slot.paragraph._p].append(slot)
    normal_ppr, normal_rpr = _body_style(document)
    body = document._element.body
    roots = [("body", body, document)]
    roots.extend((rel.rId, rel.target_part.element, rel.target_part) for rel in document.part.rels.values()
                 if rel.reltype in {RELATIONSHIP_TYPE.HEADER, RELATIONSHIP_TYPE.FOOTER})
    found = []

    def scan_root(root_key, root, owner):
        top_paragraphs = [node for node in root if node.tag == _P]
        indexes = {node: index for index, node in enumerate(top_paragraphs, 1)}
        marks = []
        for node in root:
            if node.tag == _TBL:
                marks.append(ParagraphMark(0, "", False, in_table=True))
            if node.tag != _P:
                continue
            paragraph = Paragraph(node, owner)
            raw = _text(paragraph).strip()
            style = paragraph.style
            heading_style = style is not None and style.style_id.lower().startswith("heading")
            structural_break = (not raw and not paragraph._p.xpath(".//w:drawing | .//w:pict | .//w:fldChar | .//m:oMath")
                                and not _empty(paragraph))
            replaceable = _empty(paragraph) or structural_break
            marks.append(ParagraphMark(indexes[node], raw, replaceable, heading=heading_style,
                                       prompt=replaceable and _guidance(raw)))
        hierarchy, checked = hierarchy_slots(marks) if root_key == "body" else ([], set())
        by_heading = {item.index: item for item in hierarchy}
        current_parent = ""

        def add(paragraph, label, kind, *, cell=None, anchor=None, span=None, heading=None):
            if len(found) >= 250:
                raise ApiError(422, "INVALID_TEMPLATE", "DOCX 模板的待填写位置超过处理数量限制。")
            destination = paragraph._p
            locator = _location(root, destination, root_key)
            if span is not None:
                locator += f"#{span[0]}:{span[1]}"
            page_width = _section_width(body, root, destination, root_key)
            width = _cell_net_width(cell, page_width) if cell is not None else page_width
            original_style_rpr = _paragraph_style_rpr(paragraph)
            candidates = _styled_runs(paragraph)
            original_rpr = _run_for_span(paragraph, span) if span is not None else (candidates[0] if candidates else None)
            use_normal = span is None and (any(map(_colored_or_italic, candidates)) or _colored_or_italic(original_style_rpr))
            ppr = normal_ppr if heading or destination.pPr is None else destination.pPr
            rpr = normal_rpr if heading or use_normal or original_rpr is None else original_rpr
            field = _label_field(label.rstrip("：:")) if not current_parent else None
            sample = _style_measurement(ppr, rpr, _legacy_key(old, paragraph, label, span, anchor))
            if field in _SCALAR_FIELDS:
                sample["cover_field"] = field
            parent = current_parent if kind in {"table_cell", "after_paragraph"} else ""
            prompt_nodes = ()
            if heading is not None:
                raw_locator = {"para_idx": heading.index, "anchor_text": heading.text}
                following = destination.getnext()
                if following is not None and following.tag == _P and _empty(Paragraph(following, owner)):
                    raw_locator["legacy_path"] = _location(root, following, root_key)
                locator = raw_locator
                prompt_nodes = tuple(top_paragraphs[index - 1] for index in heading.prompt_indexes)
            policy = slot_policy(label, field=field, image_room=span is None and field not in _SCALAR_FIELDS and width >= 2)
            spec = TemplateSlotSpec(
                slot_id=f"word_{len(found) + 1}", label=f"{parent} > {label}" if parent else label, slot_type=kind,
                locator=locator, parent_heading=parent, width_mm=round(width, 3), sample_style=sample,
                required_fill=span is not None or field in _SCALAR_FIELDS, **policy,
            )
            found.append(_WordSlot(spec, paragraph, ppr, rpr, page_width, anchor, span, cell, use_normal or heading is not None,
                                   prompt_nodes))

        def scan_paragraph(node, cell=None):
            paragraph = Paragraph(node, owner)
            for label, span in _inline_fields(paragraph):
                add(paragraph, label, "inline_blank", cell=cell, span=span)
            if (index := indexes.get(node)) in checked:
                if heading := by_heading.get(index):
                    add(paragraph, heading.text, "after_paragraph", anchor=node, heading=heading)
                return
            following = node.getnext()
            if following is not None and following.tag == _P and _heading(paragraph):
                response = Paragraph(following, owner)
                if _empty(response):
                    add(response, _text(paragraph).strip(), "after_paragraph", cell=cell, anchor=node)

        table_numbers = {table: index for index, table in enumerate(root.iter(_TBL), start=1)}

        def scan_table(table):
            table_number = table_numbers[table]
            labels_above = {}
            for row_number, row in enumerate(table.tr_lst, start=1):
                next_labels = {}
                column = row.grid_before
                left = ""
                for cell in row.tc_lst:
                    if cell.vMerge != "continue":
                        paragraphs = [Paragraph(node, owner) for node in cell.p_lst]
                        is_blank = paragraphs and not cell.tbl_lst and all(map(_empty, paragraphs))
                        if is_blank:
                            content = _text(paragraphs[0])
                            label = _cell_label(column, left, labels_above, table_number, row_number, content)
                            add(paragraphs[0], label, "table_cell", cell=cell)
                        else:
                            for node in cell:
                                if node.tag == _P:
                                    scan_paragraph(node, cell=cell)
                                elif node.tag == _TBL:
                                    scan_table(node)
                        left = _multiline_cover_label(paragraphs)
                        if not left and paragraphs and not _empty(paragraphs[0]):
                            left = _text(paragraphs[0]).strip()
                        if left and len(left) <= 80:
                            for each in range(column, column + cell.grid_span):
                                next_labels[each] = left
                    column += cell.grid_span
                for index, label in next_labels.items():
                    labels_above.setdefault(index, label)

        for node in root:
            if node.tag == _P:
                if title := parent_heading(_text(Paragraph(node, owner)).strip()):
                    current_parent = title
                scan_paragraph(node)
            elif node.tag == _TBL:
                scan_table(node)

    for root_key, root, owner in roots:
        scan_root(root_key, root, owner)
    return document, found


def detect_docx_blank_slots(source: Path) -> list[TemplateSlotSpec]:
    _, slots = _read_slots(source)
    return [slot.spec for slot in slots]


def _write_rpr(run, slot):
    if slot.rpr is not None:
        run._r.insert(0, deepcopy(slot.rpr))
    if slot.fallback_style:
        run.font.color.rgb = RGBColor(0, 0, 0)
        run.italic = False


def _apply_paragraph_style(node, slot):
    if node.pPr is None and slot.ppr is not None:
        properties = deepcopy(slot.ppr)
        for name in ("sectPr", "pageBreakBefore", "numPr"):
            item = _find(properties, "w:" + name)
            if item is not None:
                properties.remove(item)
        node.insert(0, properties)


def _new_paragraph(after, slot, *, center=False):
    node = OxmlElement("w:p")
    after.addnext(node)
    _apply_paragraph_style(node, slot)
    paragraph = Paragraph(node, slot.paragraph._parent)
    if center:
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.paragraph_format.first_line_indent = 0
    return paragraph


def _styled_text(paragraph, value, slot):
    from .docx_renderer import _add_text

    existing = len(paragraph.runs)
    _add_text(paragraph, value)
    for run in paragraph.runs[existing:]:
        _write_rpr(run, slot)


def _clear_placeholder(paragraph):
    guide_tags = {qn("w:t"), qn("w:tab"), qn("w:br"), qn("w:cr")}
    for node in list(paragraph._p.iterdescendants()):
        if node.tag in guide_tags:
            run = node.getparent()
            run.remove(node)
            if run.tag == qn("w:r") and not any(child.tag != qn("w:rPr") for child in run):
                run.getparent().remove(run)


def _split_text_node(node, left, right, inserted):
    run = node.getparent()
    tail = list(node.itersiblings())
    run.remove(node)
    if inserted is None:
        for child in tail:
            run.remove(child)
        if left or right:
            run.add_t(left + right)
        run.extend(tail)
        return
    right_run = OxmlElement("w:r")
    right_run.attrib.update(run.attrib)
    if run.rPr is not None:
        right_run.append(deepcopy(run.rPr))
    if right:
        right_run.add_t(right)
    right_run.extend(tail)
    if left:
        run.add_t(left)
    run.addnext(inserted)
    if right or tail:
        inserted.addnext(right_run)
    if not any(child.tag != qn("w:rPr") for child in run):
        run.getparent().remove(run)


def _write_inline(slot, value):
    from .docx_renderer import _clean_text

    start, stop = slot.span
    value = _clean_text(" ".join(value.split()))
    inserted = OxmlElement("w:r")
    run = Run(inserted, slot.paragraph)
    _write_rpr(run, slot)
    if not run.underline:
        run.underline = True
    inserted.add_t(value)
    trailing = _text(slot.paragraph)[stop:]
    if trailing.strip() and "\t" not in trailing.split("\n", 1)[0]:
        # Keep the following label on its existing line when both fields share a run.
        rpr = inserted.get_or_add_rPr()
        if _find(rpr, "w:fitText") is None:
            width = OxmlElement("w:fitText")
            half_points = _int_attr(_find(rpr, "w:sz"), "val", 22)
            width.set(qn("w:id"), slot.spec.slot_id.removeprefix("word_"))
            width.set(qn("w:val"), str(max(1, round((stop - start) * half_points * 5.5))))
            rpr.insert_element_before(width, "w:vertAlign", "w:rtl", "w:cs", "w:em", "w:lang", "w:eastAsianLayout", "w:specVanish", "w:oMath")

    offset = 0
    touched = []
    for node, original in _text_segments(slot.paragraph._p):
        end = offset + len(original)
        if node is not None and offset < stop and end > start:
            if node.getparent().tag != qn("w:r"):
                raise ApiError(422, "INVALID_TEMPLATE_SLOT", "该 Word 行内空位的字符结构无法填充。")
            touched.append((node, original[:max(0, start - offset)], original[min(len(original), stop - offset):]))
        offset = end
    for index in range(len(touched) - 1, -1, -1):
        _split_text_node(*touched[index], inserted if index == 0 else None)


def _lock_host_table(cell):
    row = cell.getparent()
    height = _find(row, "w:trPr")
    if height is not None:
        for element in height.findall(qn("w:trHeight")):
            if _attr(element, "hRule") == "exact":
                element.set(qn("w:hRule"), "atLeast")
    row.getparent().tblPr.autofit = False


def _insert_figure(after, slot, figure, images, max_width_mm):
    from .docx_renderer import _word_image

    width = min(slot.spec.width_mm, slot.page_width_mm * 0.8)
    if max_width_mm is not None:
        width = min(width, max_width_mm)
    if width <= 0:
        raise ApiError(422, "IMAGE_SLOT_TOO_NARROW", "模版槽位没有足够的插图空间。")
    image = images.get(figure.img_id)
    if image is None or not image.is_file():
        raise ApiError(422, "IMAGE_NOT_FOUND", "找不到报告引用的实验图片。", {"img_id": figure.img_id})
    paragraph = _new_paragraph(after, slot, center=True)
    paragraph.paragraph_format.left_indent = 0
    paragraph.paragraph_format.right_indent = 0
    paragraph.paragraph_format.line_spacing = 1.0
    paragraph.paragraph_format.keep_with_next = bool(figure.caption)
    try:
        paragraph.add_run().add_picture(_word_image(image), width=Mm(width))
    except (OSError, ValueError, Image.DecompressionBombError, InvalidImageStreamError,
            UnexpectedEndOfFileError, UnrecognizedImageError) as error:
        raise ApiError(422, "INVALID_IMAGE", "无法读取报告引用的实验图片。", {"img_id": figure.img_id}) from error
    if not figure.caption:
        return paragraph._p
    caption = _new_paragraph(paragraph._p, slot, center=True)
    _styled_text(caption, figure.caption, slot)
    return caption._p


def _insert_table(after, slot, data, document):
    if data.caption:
        caption = _new_paragraph(after, slot, center=True)
        caption.paragraph_format.keep_with_next = True
        _styled_text(caption, data.caption, slot)
        after = caption._p
    rows = [data.headers, *data.rows]
    width = Mm(max(1, slot.spec.width_mm))
    node = CT_Tbl.new_tbl(len(rows), max(1, max(map(len, rows), default=0)), width)
    after.addnext(node)
    table = Table(node, slot.paragraph._parent)
    table.autofit = False
    if "Table Grid" in document.styles:
        table.style = "Table Grid"
    for row, values in zip(table.rows, rows, strict=True):
        for cell, value in zip(row.cells, values):
            _styled_text(cell.paragraphs[0], value, slot)
    if slot.cell is not None and node.getnext() is None:
        return _new_paragraph(node, slot)._p
    return node


def _fill_payload(slot, value, paragraph, document, images, allow_subheadings, max_width_mm):
    from .code_layout import insert_docx_code

    text = value.content.replace("\r\n", "\n").replace("\r", "\n")
    if not allow_subheadings:
        text = SUBHEADING.sub(r"\1", text)
    if text:
        _styled_text(paragraph, text, slot)
    last = paragraph._p
    for block in value.code_blocks:
        last = insert_docx_code(last, paragraph._parent, block, owner_title=getattr(value, "title", ""))
    for figure in value.figures:
        last = _insert_figure(last, slot, figure, images, max_width_mm)
    for table in value.tables:
        last = _insert_table(last, slot, table, document)
    return last


def _clean_legacy_summary(slot, spec):
    if not isinstance(spec.locator, dict) or not spec.locator.get("trim_legacy_summary_tail"):
        return
    if legacy_summary_text(_text(slot.paragraph).strip()) is None:
        return
    for node, text in reversed(list(_text_segments(slot.paragraph._p))):
        if node is not None and text.strip():
            digit = text.rstrip().rfind("1")
            if digit >= 0:
                node.text = text[:digit] + text[digit + 1:]
            break


def _fill_block(slot, value, document, images, allow_subheadings, spec):
    paragraph = slot.paragraph
    if slot.anchor is not None and isinstance(slot.spec.locator, dict):
        _clean_legacy_summary(slot, spec)
        paragraph = _new_paragraph(slot.anchor, slot)
        for marker in slot.prompt_nodes:
            _clear_placeholder(Paragraph(marker, paragraph._parent))
    else:
        if slot.anchor is not None:
            # Move the existing blank directly after its heading.
            slot.anchor.addnext(paragraph._p)
        _apply_paragraph_style(paragraph._p, slot)
        _clear_placeholder(paragraph)
    if slot.spec.slot_type == "table_cell":
        for sibling in paragraph._p.itersiblings():
            if sibling.tag == _P:
                _clear_placeholder(Paragraph(sibling, paragraph._parent))

    last = _fill_payload(slot, value, paragraph, document, images, allow_subheadings, spec.max_image_width_mm)
    for index, item in enumerate(value.sub_items):
        title = paragraph if index == 0 and last is paragraph._p and not paragraph.text else _new_paragraph(last, slot)
        _styled_text(title, " ".join(item.title.splitlines()).strip(), slot)
        for run in title.runs:
            run.bold = True
        last = title._p
        if item.content.strip() or item.code_blocks or item.figures or item.tables:
            body = _new_paragraph(last, slot)
            last = _fill_payload(slot, item, body, document, images, allow_subheadings, spec.max_image_width_mm)


def render_docx_slots(
    draft: LabReportDraft, template_path: Path, destination: Path, images: dict[str, Path],
    slots_schema: list[TemplateSlotSpec],
) -> None:
    from .code_layout import insert_docx_code, split_docx_code_rows

    draft = strip_ai_markers(draft)
    document, discovered = _read_slots(template_path)
    locations = {}
    headings = {}
    for slot in discovered:
        locator = slot.spec.locator
        if isinstance(locator, str):
            locations[(locator, slot.spec.slot_type)] = slot
        elif slot.spec.slot_type == "after_paragraph" and slot.spec.parent_heading:
            mark = HeadingSlot(locator["para_idx"], locator["anchor_text"], slot.spec.parent_heading, ())
            headings[mark] = slot
            if previous := locator.get("legacy_path"):
                locations[(previous, slot.spec.slot_type)] = slot
    allowed = {spec.slot_id: spec for spec in slots_schema}
    if len(draft.slots) != len({value.slot_id for value in draft.slots}) or any(value.slot_id not in allowed for value in draft.slots):
        raise ApiError(422, "INVALID_TEMPLATE_SLOT", "草稿中的 Word 槽位编号无效。")
    answers = {value.slot_id: value for value in draft.slots}
    values: dict[str, tuple[TemplateSlotContent, TemplateSlotSpec]] = {}
    for spec in slots_schema:
        value = resolve_slot_content(draft, spec, answers.get(spec.slot_id))
        if not spec.enabled or value is None or not has_slot_content(value):
            continue
        if spec.slot_type == "after_paragraph" and isinstance(spec.locator, dict):
            target = headings[match_heading_slot(spec, list(headings))]
        else:
            target = locations.get((spec.locator, spec.slot_type)) if isinstance(spec.locator, str) else None
        if (target is None or target.spec.slot_id in values
                or (any(item.figures for item in slot_payloads(value)) and not (spec.accepts_images and target.span is None and target.spec.width_mm > 0))
                or (any(item.code_blocks for item in slot_payloads(value)) and not spec.allow_code)
                or (target.span is not None and (value.tables or value.sub_items))):
            raise ApiError(422, "INVALID_TEMPLATE_SLOT", "草稿中的 Word 槽位编号、位置或内容类型无效。", {"slot_id": value.slot_id})
        values[target.spec.slot_id] = (value, spec)

    # Multiple inline blanks in one paragraph retain their original offsets when processed right to left.
    for slot in reversed(discovered):
        matched = values.get(slot.spec.slot_id)
        if matched is None:
            continue
        value, spec = matched
        if slot.cell is not None:
            _lock_host_table(slot.cell)
        if slot.span is not None:
            if value.content:
                _write_inline(slot, value.content)
            last = slot.paragraph._p
            for block in value.code_blocks:
                last = insert_docx_code(last, slot.paragraph._parent, block)
        else:
            _fill_block(slot, value, document, images, draft.generation_options.allow_subheadings, spec)
    if any(item.code_blocks for value, _ in values.values() for item in slot_payloads(value)):
        split_docx_code_rows(document._element)
    destination.parent.mkdir(parents=True, exist_ok=True)
    sanitize_docx_document(document)
    document.save(destination)
