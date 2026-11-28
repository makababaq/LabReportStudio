import hashlib
import json
import logging
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from pydantic import ValidationError

from .catalog import native_template_file, template_file, template_source_file
from .doc_com_engine import DocNativeUnavailable, scan_doc_slots
from .doc_converter import convert_legacy_doc, try_pdf_to_docx_with_word, validate_legacy_doc
from .docx_renderer import render_docx
from .docx_template import (
    _label_field, calibrate_docx, detect_docx_slots, flatten_legacy_ole_previews, prepare_pdf, preview_docx,
    render_pdf_preview,
)
from .errors import ApiError
from .latex_renderer import compile_latex, render_latex
from .latex_template import calibrate_latex, detect_latex_blank_slots, detect_latex_slots, validate_latex_source
from .paths import CUSTOM_TEMPLATES_DIR, TEMPLATE_IMPORTS_DIR
from .schemas import (
    AppSettings, CoverMeta, LabReportDraft, LatexErrorDetail, TemplateConfirmRequest, TemplateImportResponse,
    TemplateItem, TemplateSlotContent, TemplateSlotSpec,
)
from .storage import atomic_write_bytes
from .system_tools import find_soffice
from .template_cache import PREVIEW_FILENAME, with_template_preview, write_preview_state

MAX_TEMPLATE_BYTES = 32 * 1024 * 1024
_LOGGER = logging.getLogger(__name__)
_DOC_FALLBACK_WARNING = "未检测到本地 Word/WPS，当前已降级为 LibreOffice 转换模式，复杂表格版式可能出现轻微偏移"
_TEMP_ID = re.compile(r"tmp_[0-9a-f]{32}")
_FIELDS = {
    "title", "objective", "principle", "equipment", "steps", "data_analysis",
    "conclusion_and_error", "ignore", *(f"cover_meta.{field}" for field in CoverMeta.model_fields),
}


def _preview_draft(name: str) -> LabReportDraft:
    return LabReportDraft.model_validate({
        "draft_id": "draft_preview",
        "title": name,
        "cover_meta": {"student_name": "学生姓名", "student_id": "学号", "course_name": "课程名称",
                       "class_name": "班级", "instructor": "教师姓名", "experiment_date": "实验日期"},
        "objective": {"content": "这里将填入实验目的。"},
        "principle": {"content": "这里将填入实验原理。"},
        "equipment": ["实验器材"],
        "steps": [{"step_id": "step_preview", "step_title": "实验步骤", "description": "这里将填入实验过程。"}],
        "data_analysis": {"content": "这里将填入测量结果和数据分析。"},
        "conclusion_and_error": {"content": "这里将填入结论与误差分析。"},
    })


def _latex_preview(
    template: Path, directory: Path, name: str, slots_schema: list[TemplateSlotSpec] | None = None,
) -> tuple[str, LatexErrorDetail | None]:
    with TemporaryDirectory(dir=directory) as workspace:
        work = Path(workspace)
        source, pdf = work / "report.tex", work / "report.pdf"
        sample = _preview_draft(name)
        if slots_schema is not None:
            sample.mode = "template_slots"
            sample.slots = [TemplateSlotContent(**slot.model_dump(), content="Sample") for slot in slots_schema]
        render_latex(sample, template, source, {}, slots_schema=slots_schema)
        validate_latex_source(source.read_text(encoding="utf-8"))
        try:
            error = compile_latex(source, pdf)
        except ApiError as error:
            if error.status_code == 503:
                return error.message, None
            raise
        if error is not None:
            return f"试编译失败（第 {error.error_line} 行）：{error.error_summary}", error
        render_pdf_preview(pdf, directory / "preview.png")
    return "", None


def _word_slots(source: Path):
    from .docx_slots import detect_docx_blank_slots

    legacy, layout = detect_docx_slots(source)
    blanks = detect_docx_blank_slots(source)
    for slot in blanks:
        field = f"cover_meta.{slot.cover_meta_key}" if slot.cover_meta_key else _label_field(slot.label)
        if field and (field == "title" or field.startswith("cover_meta.")):
            slot.sample_style["cover_field"] = field
    return legacy, layout, blanks


def _pdf_template(source: Path, skeleton: Path, preview: Path, settings: AppSettings | Callable[[], AppSettings]):
    render_pdf_preview(source, preview, template_upload=True)
    if try_pdf_to_docx_with_word(source, skeleton):
        try:
            legacy, layout, blanks = _word_slots(skeleton)
        except ApiError as error:
            if error.status_code != 422:
                raise
        else:
            if legacy or blanks:
                return "pdf_to_docx", [], legacy, layout, blanks
        skeleton.unlink(missing_ok=True)
    strategy, warnings = prepare_pdf(source, skeleton, preview, settings)
    legacy, layout, blanks = _word_slots(skeleton)
    return strategy, warnings, legacy, layout, blanks


def _native_doc_template(source: Path, preview: Path) -> tuple[list[TemplateSlotSpec], list[str]]:
    validate_legacy_doc(source)
    pdf = source.with_suffix(".pdf")
    slots = scan_doc_slots(source, preview_pdf=pdf)
    warnings = []
    if pdf.is_file():
        try:
            render_pdf_preview(pdf, preview)
        except (ApiError, OSError):
            warnings.append("原生 Word/WPS 未能生成模板首页预览。")
        finally:
            pdf.unlink(missing_ok=True)
    else:
        warnings.append("当前 Word/WPS 未提供模板首页预览。")
    return slots, warnings


def _converted_doc_template(original: Path, skeleton: Path, preview: Path):
    convert_legacy_doc(original, skeleton, allow_com=False)
    static_copy = original.with_name("static-preview.docx")
    static_previews = flatten_legacy_ole_previews(skeleton, static_copy)
    if static_previews:
        static_copy.replace(skeleton)
    original.unlink()
    slots, layout, blanks = _word_slots(skeleton)
    warnings = [_DOC_FALLBACK_WARNING, *preview_docx(skeleton, preview)]
    if static_previews:
        warnings.append(f"已保留 {static_previews} 个旧式对象的静态外观，去除其嵌入数据。")
    return slots, layout, blanks, warnings


def import_template(
    data_dir: Path, filename: str, name: str, content: bytes, settings: AppSettings | Callable[[], AppSettings],
) -> TemplateImportResponse:
    filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    suffix = Path(filename).suffix.lower()
    name = _checked_name(name)
    if suffix not in {".doc", ".docx", ".pdf", ".tex"}:
        raise ApiError(422, "UNSUPPORTED_TEMPLATE", "请选择 DOC、DOCX、PDF 或 TEX 模版。")
    if not content:
        raise ApiError(422, "EMPTY_TEMPLATE", "模版文件为空。")
    if len(content) > MAX_TEMPLATE_BYTES:
        raise ApiError(413, "TEMPLATE_TOO_LARGE", "模版文件不能超过 32 MiB。")

    imports = data_dir / TEMPLATE_IMPORTS_DIR
    temp_id = "tmp_" + uuid4().hex
    with TemporaryDirectory(prefix=".import-", dir=imports) as workspace:
        pending = Path(workspace) / "template"
        pending.mkdir()
        original = pending / f"original{suffix}"
        original.write_bytes(content)
        preview = pending / "preview.png"
        layout_mode, body_anchor = "fine_slots", None
        if suffix == ".tex":
            engine, layout, strategy = "latex", "paper", "latex_j2_convert"
            blanks = detect_latex_blank_slots(original)
            try:
                slots, warnings = detect_latex_slots(original)
            except ApiError as error:
                if error.code != "LATEX_TEMPLATE_NO_SLOTS":
                    raise
                slots, warnings = [], []
            if not (slots or blanks) or re.search(r"(?m)^\s*%\s*labreport-body(?:-start)?\s*$", original.read_text(encoding="utf-8-sig")):
                layout_mode, body_anchor = "open_body", {"kind": "open_body"}
            if blanks:
                warning, _ = _latex_preview(original, pending, name, blanks)
                if warning:
                    warnings.append(warning)
                if any(not slot.sample_style.get("inline") for slot in blanks) and not any(slot.accepts_images for slot in blanks):
                    warnings.append("原导言区未加载 graphicx，槽位可填文字和表格。添加该宏包后可插图。")
            elif slots:
                candidate = pending / "preview.tex.j2"
                calibrate_latex(original, candidate, {slot.slot_key: slot.mapped_field for slot in slots})
                warning, _ = _latex_preview(candidate, pending, name)
                candidate.unlink()
                if warning:
                    warnings.append(warning)
        else:
            engine, strategy = "docx", "docx_skeleton"
            skeleton = pending / "source.docx"
            if suffix == ".pdf":
                strategy, warnings, slots, layout, blanks = _pdf_template(original, skeleton, preview, settings)
            elif suffix == ".doc":
                try:
                    blanks, warnings = _native_doc_template(original, preview)
                except DocNativeUnavailable as error:
                    if find_soffice() is None:
                        raise ApiError(503, "DOC_NATIVE_UNAVAILABLE", "未检测到本地 Word/WPS，LibreOffice 也不可用。") from error
                    slots, layout, blanks, warnings = _converted_doc_template(original, skeleton, preview)
                else:
                    engine, strategy = "doc_native", "doc_native_scan"
                    layout = "table" if any(slot.slot_type == "table_cell" for slot in blanks) else "paper"
                    slots = []
                    original.replace(pending / "source.doc")
            else:
                original.replace(skeleton)
                slots, layout, blanks = _word_slots(skeleton)
                warnings = preview_docx(skeleton, preview)
            if suffix in {".doc", ".docx"}:
                from .guide_word_layout import detect_word_layout

                word_source = pending / "source.doc" if engine == "doc_native" else skeleton
                try:
                    layout_mode, body_anchor = detect_word_layout(word_source, engine, slots_schema=blanks)
                except (ApiError, OSError) as error:
                    _LOGGER.info("Could not detect template body layout (%s)", error)
        if not slots and not blanks and layout_mode == "fine_slots":
            raise ApiError(422, "NO_TEMPLATE_SLOTS", "没有识别到可校准槽位。请添加实验题目或章节标题后重新上传。")
        if not blanks and layout_mode == "fine_slots":
            warnings.append("未识别到真正的空白槽位，本模版沿用 V1 章节校准。")
        mode = "template_slots" if blanks or engine == "doc_native" or (
            engine == "docx" and layout_mode != "fine_slots"
        ) else "standard"
        result = TemplateImportResponse(
            temp_id=temp_id, filename=filename, engine=engine, layout_type=layout, parse_strategy=strategy,
            detected_slots=slots, warnings=warnings,
            preview_image_url=f"/static/templates/imports/{temp_id}/preview.png" if preview.is_file() else "",
            mode=mode, original_ext=suffix[1:], slots_schema=blanks, layout_mode=layout_mode, body_anchor=body_anchor,
        )
        atomic_write_bytes(pending / "import.json", result.model_dump_json(indent=2).encode("utf-8"))
        pending.replace(imports / temp_id)
    return result


def _checked_name(value: str) -> str:
    name = value.strip()
    if not name or any(ord(character) < 32 for character in name):
        raise ApiError(422, "INVALID_TEMPLATE_NAME", "请输入有效的模版名称。")
    return name


def _load_import(data_dir: Path, temp_id: str) -> tuple[Path, TemplateImportResponse]:
    if not _TEMP_ID.fullmatch(temp_id):
        raise ApiError(422, "INVALID_TEMPLATE_IMPORT_ID", "模版导入编号格式无效。")
    folder = data_dir / TEMPLATE_IMPORTS_DIR / temp_id
    try:
        if folder.is_symlink():
            raise FileNotFoundError(folder)
        cached = TemplateImportResponse.model_validate_json((folder / "import.json").read_bytes())
        if cached.temp_id != temp_id:
            raise ValueError("Template import ID mismatch")
    except FileNotFoundError as error:
        raise ApiError(404, "TEMPLATE_IMPORT_NOT_FOUND", "找不到暂存的模版，请重新导入。") from error
    except (OSError, ValueError) as error:
        raise ApiError(500, "INVALID_TEMPLATE_IMPORT", "无法读取暂存模版。") from error
    return folder, cached


def _resolve_mappings(
    request: TemplateConfirmRequest, imported: TemplateImportResponse,
) -> tuple[dict[str, str], list[TemplateSlotSpec]]:
    mappings = {slot.slot_key: slot.mapped_field for slot in imported.detected_slots}
    native_ids = {slot.slot_id for slot in imported.slots_schema}
    ignored = set()
    requested = set()
    for update in request.slot_mappings:
        key = update.slot_key
        if key in native_ids and key not in requested and update.mapped_field == "ignore":
            ignored.add(key)
            requested.add(key)
            continue
        if key not in mappings or key in requested or update.mapped_field not in _FIELDS:
            raise ApiError(422, "INVALID_TEMPLATE_MAPPING", "槽位不存在、重复校准或目标字段无效。", {"slot_key": key})
        requested.add(key)
        mappings[key] = update.mapped_field
    if not all(field in _FIELDS for field in mappings.values()):
        raise ApiError(500, "INVALID_TEMPLATE_IMPORT", "暂存模版包含无效的槽位。")
    ignored_legacy = {key for key in requested if mappings.get(key) == "ignore"}
    blanks = [slot.model_copy(update={
        "detected_label": slot.detected_label or slot.label,
        "enabled": slot.enabled and slot.slot_id not in ignored and
        slot.sample_style.get("legacy_slot_key") not in ignored_legacy,
    }) for slot in imported.slots_schema]
    if imported.layout_mode == "fine_slots" and (
        (native_ids and not any(slot.enabled for slot in blanks)) or (not blanks and not any(field != "ignore" for field in mappings.values()))
    ):
        raise ApiError(422, "EMPTY_TEMPLATE_MAPPING", "请至少设置一个可填充的槽位。")
    return mappings, blanks


def _existing_template(item_path: Path) -> TemplateItem:
    try:
        return TemplateItem.model_validate_json(item_path.read_bytes())
    except (OSError, ValidationError) as error:
        raise ApiError(500, "INVALID_TEMPLATE", "无法读取已确认的模版。") from error


def confirm_template(data_dir: Path, request: TemplateConfirmRequest) -> TemplateItem:
    name = _checked_name(request.name)
    folder, imported = _load_import(data_dir, request.temp_id)
    mappings, blanks = _resolve_mappings(request, imported)
    calibration = {
        "temp_id": request.temp_id, "name": name, "layout_type": request.layout_type,
        "slot_mappings": mappings,
    }
    if imported.slots_schema:
        calibration["slot_ids"] = [slot.slot_id for slot in blanks if slot.enabled]
    serialized = json.dumps(calibration, ensure_ascii=False, sort_keys=True).encode("utf-8")
    template_id = "custom_" + hashlib.sha256(serialized).hexdigest()[:32]
    custom_dir = data_dir / CUSTOM_TEMPLATES_DIR
    saved = custom_dir / template_id
    if saved.exists():
        return with_template_preview(data_dir, _existing_template(saved / "template.json"))

    with TemporaryDirectory(prefix=".confirm-", dir=custom_dir) as workspace:
        pending = Path(workspace) / "template"
        pending.mkdir()
        preview = pending / "preview.png"
        item = TemplateItem(
            id=template_id, name=name, engine=imported.engine, layout_type=request.layout_type, readonly=False,
            desc=f"由 {imported.filename} 导入并校准。", slots=list(dict.fromkeys(
                field for field in mappings.values() if field != "ignore"
            )),
            mode=imported.mode, original_ext=imported.original_ext or Path(imported.filename).suffix.lower()[1:],
            slots_schema=blanks, layout_mode=imported.layout_mode, body_anchor=imported.body_anchor,
        )
        destination = pending / template_file(data_dir, item).name
        if imported.engine == "doc_native":
            original = folder / "source.doc"
        elif imported.engine == "docx":
            original = folder / "source.docx"
            if mappings:
                calibrate_docx(original, destination, mappings)
                sample = Path(workspace) / "sample.docx"
                render_docx(_preview_draft(name), destination, sample, {})
            else:
                shutil.copyfile(original, destination)
        else:
            original = folder / "original.tex"
            if mappings:
                calibrate_latex(original, destination, mappings)
            else:
                shutil.copyfile(original, destination)
            if not blanks:
                warning, compile_error = _latex_preview(destination, pending, name)
                if compile_error is not None:
                    raise ApiError(422, "LATEX_TEMPLATE_COMPILE_ERROR", "校准后的 LaTeX 模版试编译失败。", {
                        "reason": warning, "error_line": compile_error.error_line,
                    })
        if item.mode == "template_slots":
            shutil.copy2(original, pending / native_template_file(data_dir, item).name)
            atomic_write_bytes(pending / "slots_schema.json", json.dumps(
                [slot.model_dump(mode="json") for slot in blanks], ensure_ascii=False, indent=2,
            ).encode("utf-8"))
        original_preview = folder / "preview.png"
        if not preview.is_file() and original_preview.is_file():
            shutil.copyfile(original_preview, preview)
        if preview.is_file():
            item.thumbnail_url = f"/static/templates/custom/{template_id}/preview.png"
        _seed_pdf_preview(data_dir, item, pending)
        atomic_write_bytes(pending / "template.json", item.model_dump_json(indent=2).encode("utf-8"))
        atomic_write_bytes(pending / "calibration.json", serialized)
        try:
            pending.replace(saved)
        except OSError:
            if not saved.is_dir():
                raise
            return with_template_preview(data_dir, _existing_template(saved / "template.json"))
    return with_template_preview(data_dir, item)


def _seed_pdf_preview(data_dir: Path, item: TemplateItem, pending: Path) -> None:
    from .template_previewer import generate_template_preview

    source = pending / template_source_file(data_dir, item).name
    target = pending / PREVIEW_FILENAME
    try:
        error = generate_template_preview(data_dir, item, target, source=source)
        if error is None and target.is_file():
            write_preview_state(pending, source.stat().st_mtime)
            return
    except (ApiError, OSError) as error:
        _LOGGER.info("Template %s PDF preview unavailable (%s)", item.id, error)
    target.unlink(missing_ok=True)
