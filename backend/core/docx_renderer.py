import logging
import os
import re
import shutil
import subprocess
import tempfile
from io import BytesIO
from pathlib import Path

import mathml2omml
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.image.exceptions import InvalidImageStreamError, UnexpectedEndOfFileError, UnrecognizedImageError
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, nsmap, qn
from docx.shared import Mm
from docxtpl import DocxTemplate, InlineImage
from jinja2 import StrictUndefined, TemplateError
from jinja2.sandbox import SandboxedEnvironment
from latex2mathml.converter import convert as to_mathml
from lxml import etree
from PIL import Image, ImageOps

from .code_layout import add_docx_code, split_docx_code_rows
from .doc_converter import OFFICE_COM_LOCK, convert_with_libreoffice
from .errors import ApiError
from .export_cleaning import sanitize_docx_document, sanitize_pdf_metadata
from .render_context import SECTION_KEYS, report_context
from .rich_text import Math, SUBHEADING, math_parts, safe_formula
from .sanitizer import strip_ai_markers
from .schemas import CodeBlock, LabReportDraft, TemplateSlotSpec
from .system_tools import find_soffice

_LOGGER = logging.getLogger(__name__)
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_FIGURE_WIDTH = Mm(125)
_DATA_TABLE_STYLE = "LabReport Data Table"


def _layout_nested_table(table) -> None:
    host_cell = next(table.iterancestors(qn("w:tc")), None)
    if host_cell is None:
        return
    host_row = next(host_cell.iterancestors(qn("w:tr")))
    row_properties = host_row.find(qn("w:trPr"))
    if row_properties is None:
        row_properties = OxmlElement("w:trPr")
        host_row.find(qn("w:tc")).addprevious(row_properties)
    if row_properties.find(qn("w:cantSplit")) is None:
        # Word applies pagination at the enclosing row before considering nested table rows.
        row_properties.append(OxmlElement("w:cantSplit"))
    host_width = host_cell.find("w:tcPr/w:tcW", namespaces=nsmap)
    if host_width is None or host_width.get(qn("w:type")) != "dxa":
        return
    host_table = next(host_cell.iterancestors(qn("w:tbl")))
    margins = host_cell.find("w:tcPr/w:tcMar", namespaces=nsmap)
    if margins is None:
        margins = host_table.find("w:tblPr/w:tblCellMar", namespaces=nsmap)
    padding = 0
    for side, alternate in (("start", "left"), ("end", "right")):
        margin = margins.find(qn("w:" + side)) if margins is not None else None
        if margin is None and margins is not None:
            margin = margins.find(qn("w:" + alternate))
        padding += int(margin.get(qn("w:w"), 0)) if margin is not None else 108

    columns = table.findall("w:tblGrid/w:gridCol", namespaces=nsmap)
    width_attr = qn("w:w")
    grid_width = sum(int(column.get(width_attr, 0)) for column in columns)
    available = int(host_width.get(width_attr)) - padding
    if not 0 < available < grid_width:
        return

    cell_widths = table.findall("w:tr/w:tc/w:tcPr/w:tcW", namespaces=nsmap)
    for element in columns + cell_widths:
        if element.get(qn("w:type"), "dxa") == "dxa":
            element.set(width_attr, str(int(int(element.get(width_attr, 0)) * available / grid_width)))
    preferred_width = table.find("w:tblPr/w:tblW", namespaces=nsmap)
    if preferred_width is not None:
        preferred_width.set(qn("w:type"), "dxa")
        preferred_width.set(width_attr, str(available))


class _ReportTemplate(DocxTemplate):
    def fix_tables(self, xml):
        fixed = super().fix_tables(xml)
        table_tag, grid_tag = qn("w:tbl"), qn("w:tblGrid")
        fixed_tables = list(fixed.iter(table_tag))
        if any(next(table.iterdescendants(table_tag), None) is not None for table in fixed_tables):
            original = etree.fromstring(xml, parser=etree.XMLParser(recover=True))
            for before, after in zip(original.iter(table_tag), fixed_tables):
                if next(before.iterdescendants(table_tag), None) is not None:
                    # docxtpl includes descendant rows when sizing the enclosing table.
                    after.replace(after.find(grid_tag), before.find(grid_tag))
            for table in fixed_tables:
                _layout_nested_table(table)
        return fixed


def _clean_text(text: str) -> str:
    return _INVALID_XML.sub("\ufffd", text)


def _add_math(paragraph, math: Math) -> None:
    if safe_formula(math.formula):
        try:
            omml = mathml2omml.convert(to_mathml(math.formula))
            equation = parse_xml(f"<equation {nsdecls('m')}>{omml}</equation>")[0]
        except Exception as error:
            _LOGGER.debug("Word equation conversion failed: %s", error)
        else:
            if math.display:
                wrapper = OxmlElement("m:oMathPara")
                wrapper.append(equation)
                paragraph._p.append(wrapper)
            else:
                paragraph._p.append(equation)
            return
    paragraph.add_run(_clean_text(math.source))


def _add_text(paragraph, text: str) -> None:
    for part in math_parts(text):
        if isinstance(part, Math):
            _add_math(paragraph, part)
        elif part:
            paragraph.add_run(_clean_text(part))


def _add_rich_text(document, text: str) -> None:
    parts = []

    def flush():
        line = "".join(parts).strip()
        parts.clear()
        if line:
            heading = SUBHEADING.fullmatch(line)
            if heading:
                _add_text(document.add_paragraph(style="Heading 3"), heading[1].strip())
            else:
                _add_text(document.add_paragraph(), line)

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    for part in math_parts(text):
        if isinstance(part, Math):
            if part.display:
                flush()
                _add_math(document.add_paragraph(), part)
            else:
                parts.append(part.source)
        else:
            lines = part.split("\n")
            for line in lines[:-1]:
                parts.append(line)
                flush()
            parts.append(lines[-1])
    flush()


def _add_caption(document, text: str, keep_with_next: bool = False) -> None:
    if text:
        paragraph = document.add_paragraph(style="Caption")
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.paragraph_format.keep_with_next = keep_with_next
        _add_text(paragraph, text)


def _add_tables(document, tables: list[dict]) -> None:
    for data in tables:
        _add_caption(document, data["caption"], keep_with_next=True)
        table = document.add_table(rows=0, cols=len(data["headers"]))
        table.style = _DATA_TABLE_STYLE if _DATA_TABLE_STYLE in document.styles else "Table Grid"
        table.autofit = False
        for index, entries in enumerate([data["headers"], *data["rows"]]):
            row = table.add_row()
            row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
            if index == 0:
                row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            for cell, value in zip(row.cells, entries):
                paragraph = cell.paragraphs[0]
                if index == 0 and data["rows"]:
                    paragraph.paragraph_format.keep_with_next = True
                _add_text(paragraph, value)
        # A structural placeholder can be the final paragraph inside an enclosing table cell.
        document.add_paragraph()


def _add_section(template: DocxTemplate, section: dict) -> None:
    blocks = template.new_subdoc()
    _add_rich_text(blocks, section["content"])
    for data in section["code_blocks"]:
        add_docx_code(blocks.add_paragraph, CodeBlock.model_validate(data))
    _add_tables(blocks, section["tables"])
    if not blocks.paragraphs:
        blocks.add_paragraph()
    section["rendered_blocks"] = blocks


def _add_equipment(template: DocxTemplate, context: dict) -> None:
    blocks = template.new_subdoc()
    for item in context["equipment"]:
        _add_text(blocks.add_paragraph(style="List Bullet"), item)
    if not blocks.paragraphs:
        blocks.add_paragraph()
    context["equipment_blocks"] = blocks


def _word_image(source: Path) -> str | BytesIO:
    with Image.open(source) as original:
        orientation = original.getexif().get(274, 1)
        if original.format in {"JPEG", "PNG"} and orientation == 1:
            return str(source)

        # Word accepts PNG and JPEG. Normalize other uploads to an upright first frame.
        image = ImageOps.exif_transpose(original).convert("RGBA")
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        return buffer


def _add_steps(template: DocxTemplate, context: dict) -> None:
    blocks = template.new_subdoc()
    images = {}
    for step in context["steps"]:
        heading = blocks.add_paragraph(style="Heading 3")
        _add_text(heading, f"{step['index']}. {step['step_title']}")
        _add_rich_text(blocks, step["description"])
        for data in step["code_blocks"]:
            add_docx_code(blocks.add_paragraph, CodeBlock.model_validate(data), owner_title=step["step_title"])
        for figure in step["figures"]:
            paragraph = blocks.add_paragraph()
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            paragraph.paragraph_format.keep_with_next = bool(figure["caption"])
            img_id = figure["img_id"]
            try:
                if img_id not in images:
                    images[img_id] = _word_image(figure["source"])
                paragraph.add_run().add_picture(images[img_id], width=_FIGURE_WIDTH)
            except (
                OSError, ValueError, Image.DecompressionBombError, InvalidImageStreamError,
                UnexpectedEndOfFileError, UnrecognizedImageError,
            ) as error:
                raise ApiError(422, "INVALID_IMAGE", "无法读取报告引用的实验图片", {"img_id": img_id}) from error
            _add_caption(blocks, figure["caption"])
            figure["image"] = InlineImage(template, images[img_id], width=_FIGURE_WIDTH)
        _add_tables(blocks, step["tables"])
    if not blocks.paragraphs:
        blocks.add_paragraph()
    context["steps_blocks"] = blocks


def render_docx(
    draft: LabReportDraft, template_path: Path, destination: Path, images: dict[str, Path],
    *, slots_schema: list[TemplateSlotSpec] | None = None,
) -> None:
    if draft.mode == "template_slots" and slots_schema is not None:
        from .docx_slots import render_docx_slots

        render_docx_slots(draft, template_path, destination, images, slots_schema)
        return
    draft = strip_ai_markers(draft)
    context = report_context(draft, images)
    context["title"] = _clean_text(context["title"])
    context["cover_meta"] = {key: _clean_text(value) for key, value in context["cover_meta"].items()}
    template = _ReportTemplate(template_path)
    environment = SandboxedEnvironment(undefined=StrictUndefined, autoescape=True)
    try:
        for section in SECTION_KEYS:
            _add_section(template, context[section])
        _add_equipment(template, context)
        _add_steps(template, context)
        template.render(context, jinja_env=environment)
        if any(context[key]["code_blocks"] for key in SECTION_KEYS) or any(step["code_blocks"] for step in context["steps"]):
            split_docx_code_rows(template.docx._element)
    except (OSError, TemplateError, ValueError) as error:
        raise ApiError(422, "DOCX_TEMPLATE_ERROR", "无法渲染 Word 模板", {"reason": str(error)}) from error
    destination.parent.mkdir(parents=True, exist_ok=True)
    sanitize_docx_document(template.docx)
    template.save(destination)


def _word_to_pdf(source: Path, destination: Path) -> None:
    import pythoncom
    from docx2pdf import convert

    with OFFICE_COM_LOCK:
        pythoncom.CoInitialize()
        try:
            # docx2pdf may reuse an existing Word session.
            convert(str(source.resolve()), str(destination.resolve()), keep_active=True)
        finally:
            pythoncom.CoUninitialize()


def docx_to_pdf(source: Path, destination: Path) -> None:
    failure = ""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="labreport-word-") as temporary_dir:
        workdir = Path(temporary_dir)
        output = workdir / f"{source.stem}.pdf"
        if os.name == "nt":
            try:
                _word_to_pdf(source, output)
            except Exception as error:
                failure = str(error)
            else:
                if output.is_file() and output.stat().st_size:
                    sanitize_pdf_metadata(output)
                    shutil.copyfile(output, destination)
                    return
                failure = "Microsoft Word 未生成 PDF"
        soffice = find_soffice()
        if soffice is None:
            raise ApiError(
                503, "DOCX_PDF_UNAVAILABLE", "无法启动 Microsoft Word 或 LibreOffice 转换 PDF",
                {"reason": failure} if failure else None,
            )
        output.unlink(missing_ok=True)
        try:
            result = convert_with_libreoffice(soffice, source, workdir, "pdf:writer_pdf_Export")
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ApiError(503, "DOCX_PDF_CONVERSION_FAILED", "LibreOffice 转换 PDF 失败", {"reason": str(error)}) from error
        if result.returncode != 0 or not output.is_file() or not output.stat().st_size:
            raise ApiError(
                422, "DOCX_PDF_CONVERSION_FAILED", "LibreOffice 转换 PDF 失败",
                {"reason": (result.stderr or result.stdout)[-2000:]},
            )
        sanitize_pdf_metadata(output)
        shutil.copyfile(output, destination)
