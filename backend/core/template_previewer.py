"""Render a representative template to PDF in a private working directory."""

from difflib import SequenceMatcher
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from zipfile import BadZipFile

import pymupdf
from lxml.etree import XMLSyntaxError
from PIL import Image

from .catalog import template_source_file
from .doc_com_engine import open_native_doc, open_native_docx
from .doc_com_render import _save_as
from .doc_converter import convert_with_libreoffice
from .docx_renderer import render_docx
from .docx_template import _validate_package
from .errors import ApiError
from .latex_renderer import compile_latex, render_latex
from .latex_template import validate_latex_source
from .schemas import CodeSnippetLine, LabReportDraft, LatexErrorDetail, TemplateItem, TemplateSlotContent
from .system_tools import find_soffice


def _sample_draft(template: TemplateItem) -> LabReportDraft:
    return LabReportDraft.model_validate({
        "draft_id": "draft_template_preview", "template_id": template.id, "title": template.name,
        "mode": template.mode,
        "cover_meta": {"student_name": "示例学生", "student_id": "20260000", "course_name": "某通用工科实验",
                       "class_name": "示例班级", "major": "电子信息工程", "instructor": "示例教师", "experiment_date": "2026-01-01"},
        "objective": {"content": "测量典型电路的输入与输出，记录并分析实验结果。"},
        "principle": {"content": r"比较输入与输出电压，验证 $A=U_\mathrm{out}/U_\mathrm{in}$。"},
        "equipment": ["信号发生器", "示波器", "数字万用表"],
        "steps": [
            {"step_id": "preview_connect", "step_title": "连接仪器", "description": "按电路图接线，并检查电源和测量端口。"},
            {"step_id": "preview_measure", "step_title": "记录测量值", "description": "逐项记录测量值，并核对量程与单位。"},
        ],
        "data_analysis": {
            "content": "示例表格用于核对列宽、图文间距和表头位置。",
            "tables": [{"table_id": "preview_values", "caption": "表 1  示例数据",
                        "headers": ["测量项目", "记录值", "单位"], "rows": [["输入电压", "1.00", "V"], ["输出电压", "2.00", "V"]]}],
        },
        "conclusion_and_error": {"content": "归纳实验现象，说明仪器精度和接线误差对结果的影响。"},
        "slots": [TemplateSlotContent(**slot.model_dump(), content=f"{slot.label}示例")
                  for slot in template.slots_schema if slot.enabled],
    })


def latex_placeholders(template: TemplateItem) -> list[dict[str, str]]:
    if template.mode == "template_slots":
        return [
            {"label": "原位填写锚点", "snippet": "% labreport-slot: 数据记录\n",
             "description": "在需要原位填充的 LaTeX 正文中指定槽位。"},
            {"label": "行内题目变量", "snippet": r"\VAR{title | tex}", "description": "在正文中标出报告题目槽位。"},
        ]
    return [
        {"label": "报告题目", "snippet": r"\VAR{title | tex}", "description": "报告标题。"},
        {"label": "学生姓名", "snippet": r"\VAR{cover_meta.student_name | tex}", "description": "封面姓名。"},
        {"label": "学生学号", "snippet": r"\VAR{cover_meta.student_id | tex}", "description": "封面学号。"},
        {"label": "课程名称", "snippet": r"\VAR{cover_meta.course_name | tex}", "description": "封面课程。"},
        {"label": "班级", "snippet": r"\VAR{cover_meta.class_name | tex}", "description": "封面班级。"},
        {"label": "专业", "snippet": r"\VAR{cover_meta.major | tex}", "description": "封面专业。"},
        {"label": "指导教师", "snippet": r"\VAR{cover_meta.instructor | tex}", "description": "封面指导教师。"},
        {"label": "实验日期", "snippet": r"\VAR{cover_meta.experiment_date | tex}", "description": "封面日期。"},
        {"label": "实验目的", "snippet": r"\VAR{objective.content | tex_rich}", "description": "支持公式和三级小标题的正文。"},
        {"label": "实验原理", "snippet": r"\VAR{principle.content | tex_rich}", "description": "实验原理正文。"},
        {"label": "实验器材", "snippet": r'\BLOCK{import "report_blocks.tex.j2" as blocks}' + "\n" + r"\VAR{blocks.equipment_list(equipment)}",
         "description": "使用内置宏输出器材列表。"},
        {"label": "实验步骤循环", "snippet": "\n".join((r"\BLOCK{for step in steps}", r"\subsection{\VAR{step.step_title | tex}}",
            r"\VAR{step.description | tex_rich}", r"\BLOCK{endfor}")), "description": "依次输出步骤标题和描述。"},
        {"label": "三线表宏", "snippet": r'\BLOCK{import "report_blocks.tex.j2" as blocks}' + "\n" + r"\VAR{blocks.tables(data_analysis.tables)}",
         "description": "使用内置宏输出数据分析中的三线表。"},
        {"label": "数据分析", "snippet": r"\VAR{data_analysis.content | tex_rich}", "description": "数据分析正文。"},
        {"label": "结论与误差", "snippet": r"\VAR{conclusion_and_error.content | tex_rich}", "description": "结论和误差正文。"},
    ]


def _pdf_valid(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        with pymupdf.open(path) as document:
            return document.is_pdf and document.page_count > 0
    except (RuntimeError, ValueError, OSError):
        return False


def _docx_to_pdf(source: Path, work: Path) -> Path:
    candidate = work / "office.pdf"
    failure = ""
    try:
        with open_native_docx(source) as session:
            try:
                _save_as(session[1], candidate, {"FileFormat": 17})
            finally:
                del session
        if _pdf_valid(candidate):
            return candidate
        failure = "Word/WPS 未输出有效 PDF。"
    except (ApiError, OSError, AttributeError, TypeError) as error:
        failure = str(error)

    soffice = find_soffice()
    if soffice is None:
        raise ApiError(503, "TEMPLATE_PREVIEW_UNAVAILABLE", "找不到可生成预览的 Word、WPS 或 LibreOffice。", {"reason": failure})
    try:
        result = convert_with_libreoffice(soffice, source, work, "pdf:writer_pdf_Export")
    except (OSError, TimeoutExpired) as error:
        raise ApiError(503, "TEMPLATE_PREVIEW_FAILED", "无法启动 LibreOffice 生成预览。") from error
    candidate = work / f"{source.stem}.pdf"
    if result.returncode or not _pdf_valid(candidate):
        raise ApiError(422, "TEMPLATE_PREVIEW_FAILED", "LibreOffice 未能生成模板预览。")
    return candidate


def _raw_line(source: str, rendered: str, line: int) -> int:
    raw, output = source.splitlines(), rendered.splitlines()
    if not raw or not line:
        return 0
    if len(raw) + len(output) > 20_000:
        return min(len(raw), line)
    for tag, raw_start, _, out_start, out_end in SequenceMatcher(None, raw, output).get_opcodes():
        if out_start <= line - 1 < out_end:
            return min(len(raw), raw_start + 1 + (line - 1 - out_start if tag == "equal" else 0))
    return len(raw)


def _source_error(source: str, line: int, message: str, log: str) -> LatexErrorDetail:
    lines = source.splitlines()
    line = min(max(0, line), len(lines))
    return LatexErrorDetail(
        error_line=line, error_summary=message, log_tail=log[-6000:], broken_tex=source,
        code_snippet=[CodeSnippetLine(line=i, text=lines[i - 1], highlight=i == line)
                      for i in range(max(1, line - 3), min(len(lines), line + 3) + 1)] if line else [],
    )


def _latex_preview(template: TemplateItem, source: Path, work: Path, output: Path) -> LatexErrorDetail | None:
    rendered = work / "report.tex"
    try:
        raw = source.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise ApiError(422, "INVALID_TEMPLATE", "无法读取 UTF-8 LaTeX 源码。") from error
    slots = template.slots_schema if template.mode == "template_slots" else None
    try:
        render_latex(_sample_draft(template), source, rendered, {}, slots_schema=slots)
        validate_latex_source(rendered.read_text(encoding="utf-8"))
    except ApiError as error:
        line = int(error.detail.get("line", 0))
        if line and rendered.is_file():
            line = _raw_line(raw, rendered.read_text(encoding="utf-8"), line)
        return _source_error(raw, line, error.detail.get("reason", error.message), error.message)
    try:
        error = compile_latex(rendered, output)
    except ApiError as error:
        return _source_error(raw, 0, error.message, str(error.detail.get("reason", "")))
    if error is not None:
        return _source_error(raw, _raw_line(raw, error.broken_tex, error.error_line), error.error_summary, error.log_tail)
    if not _pdf_valid(output):
        raise ApiError(500, "TEMPLATE_PREVIEW_FAILED", "XeLaTeX 未输出可读的 PDF。")
    return None


def generate_template_preview(
    data_dir: Path, template: TemplateItem, destination: Path, *, source: Path | None = None,
) -> LatexErrorDetail | None:
    """Generate a PDF from a stable source or a caller's staged source candidate."""
    if source is None:
        source = template_source_file(data_dir, template)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".template-preview-", dir=destination.parent) as directory:
        work = Path(directory).resolve()
        pdf = work / "preview.pdf"
        if template.engine == "latex":
            error = _latex_preview(template, source, work, pdf)
            if error is not None:
                return error
        elif template.engine == "doc_native":
            with open_native_doc(source, read_only=True) as session:
                try:
                    _save_as(session[1], pdf, {"FileFormat": 17})
                finally:
                    del session
            if not _pdf_valid(pdf):
                raise ApiError(503, "TEMPLATE_PREVIEW_FAILED", "Word/WPS 未能导出原生 DOC 预览。")
        else:
            try:
                _validate_package(source)
            except (BadZipFile, OSError, ValueError, KeyError, XMLSyntaxError, Image.DecompressionBombError) as error:
                raise ApiError(422, "INVALID_TEMPLATE", "无法读取 DOCX 模板。") from error
            prepared = work / "sample.docx"
            if template.mode == "template_slots":
                prepared = source
            else:
                render_docx(_sample_draft(template), source, prepared, {})
            pdf = _docx_to_pdf(prepared, work)
        pdf.replace(destination.resolve())
    return None
