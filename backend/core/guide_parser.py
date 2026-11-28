"""Prepare separate, page-addressable guide assets for visual planning."""

import io
import json
import logging
import math
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from threading import Lock, RLock
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
from zlib import error as DeflateError

import pymupdf
from lxml import etree
from PIL import Image, ImageOps

from .doc_converter import _cancel_com_after, _com_runtime, _has_ole_signature, convert_with_libreoffice
from .errors import ApiError
from .paths import GUIDES_DIR, is_reparse_point
from .schemas import GuideSelection, GuideUploadResponse
from .system_tools import find_soffice


MAX_GUIDE_BYTES = 64 * 1024 * 1024
_MAX_PAGE_COUNT = 200
_MAX_PAGE_TEXT = 16_000
_PREVIEW_TEXT = 600
_PREVIEW_EDGE = 1024
_GUIDE_TYPES = {"ppt", "pptx", "pdf", "jpg", "jpeg", "png"}
_GUIDE_ID = re.compile(r"guide_[0-9a-f]{32}")
_DERIVED_PAGE = re.compile(r"(?:page_[1-9][0-9]{0,2}\.jpg|\.page_[1-9][0-9]{0,2}\.txt)")
_PUBLIC_PREVIEW = re.compile(r"guides/(guide_[0-9a-f]{32})/page_([1-9][0-9]{0,2})\.jpg")
_CONTROLS = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")
_POWERPOINT_CLASSES = ("PowerPoint.Application", "KWPP.Application", "WPP.Application")
_POWERPOINT_COM_LOCK = Lock()
guide_cache_lock = RLock()
_LIBREOFFICE_WARNING = "无法使用 PowerPoint/WPS 导出指导书，已使用 LibreOffice 生成预览，个别页面的版式可能有偏移。"
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class GuidePageInput:
    guide_id: str
    filename: str
    page_num: int
    image_path: Path
    text: str


def _within_guides(data_dir: Path) -> Path:
    data_root = data_dir.resolve()
    guides = data_root / GUIDES_DIR
    if guides.resolve() != guides:
        raise ApiError(403, "INVALID_GUIDE_PATH", "指导书缓存目录不可用。")
    return guides


def _checked_page_file(folder: Path, name: str) -> Path:
    path = folder / name
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or is_reparse_point(info) or path.resolve() != path:
        raise OSError("Invalid guide cache file")
    return path


def guide_cache_files(guides: Path):
    """Yield generated page files without following links or selecting uploaded originals."""
    try:
        if is_reparse_point(guides.lstat()) or guides.resolve() != guides:
            return
        folders = tuple(guides.iterdir())
    except OSError:
        return
    for folder in folders:
        if not _GUIDE_ID.fullmatch(folder.name):
            continue
        try:
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode) or is_reparse_point(info):
                continue
            for item in folder.iterdir():
                if _DERIVED_PAGE.fullmatch(item.name):
                    yield item
        except OSError:
            continue


def _normalized(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\v", "\n")
    return "\n".join(line.strip() for line in _CONTROLS.sub(" ", text).splitlines() if line.strip())


def _merge_text(pdf_text: str, slide_text: str) -> str:
    primary = _normalized(pdf_text)
    lines = dict.fromkeys(primary.splitlines())
    for line in _normalized(slide_text).splitlines():
        if line not in primary:
            lines[line] = None
    return "\n".join(lines)[:_MAX_PAGE_TEXT]


def _shape_text(shapes):
    for shape in shapes:
        if hasattr(shape, "shapes"):
            yield from _shape_text(shape.shapes)
        elif shape.has_text_frame:
            yield shape.text
        elif shape.has_table:
            for row in shape.table.rows:
                yield " | ".join(cell.text for cell in row.cells if not cell.is_spanned)


def _inspect_presentation(source: Path) -> list[tuple[str, bool]]:
    if source.suffix == ".ppt":
        if not _has_ole_signature(source):
            raise ApiError(422, "INVALID_GUIDE_PRESENTATION", "文件不是有效的 PPT 演示文稿。")
        return []

    from pptx import Presentation
    from pptx.exc import PythonPptxError

    try:
        with ZipFile(source) as package:
            parts = package.infolist()
            names = {part.filename.casefold() for part in parts}
            if (len(parts) != len(names) or len(parts) > 4096
                    or sum(part.file_size for part in parts) > 192 * 1024 * 1024
                    or not {"[content_types].xml", "ppt/presentation.xml"} <= names):
                raise ValueError("Unsupported slide package")
            parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
            for part in parts:
                name = part.filename.casefold()
                member = PurePosixPath(name)
                if (member.is_absolute() or ".." in member.parts or ":" in name or "\\" in name
                        or part.flag_bits & 1 or "vbaproject" in member.name):
                    raise ValueError("Invalid or active slide package part")
                if name != "[content_types].xml" and not name.endswith(".rels"):
                    continue
                root = etree.fromstring(package.read(part), parser)
                if root.getroottree().docinfo.doctype:
                    raise ValueError("Invalid slide XML")
                if any("macroenabled" in item.get("ContentType", "").casefold() for item in root):
                    raise ValueError("The presentation contains macros")
                if any(item.get("TargetMode", "").casefold() == "external"
                       and not item.get("Type", "").endswith("/hyperlink") for item in root):
                    raise ApiError(422, "GUIDE_EXTERNAL_CONTENT", "演示文稿链接了外部资源，请嵌入所需素材后重试。")

        presentation = Presentation(source)
        if not 1 <= len(presentation.slides) <= _MAX_PAGE_COUNT:
            raise ApiError(422, "GUIDE_PAGE_COUNT", f"指导书须包含 1 至 {_MAX_PAGE_COUNT} 页。")
        return [("\n".join(_shape_text(slide.shapes))[:_MAX_PAGE_TEXT],
                 slide._element.get("show") not in {"0", "false", "off"}) for slide in presentation.slides]
    except (BadZipFile, DeflateError, etree.XMLSyntaxError, PythonPptxError, AttributeError,
            KeyError, OSError, ValueError, RuntimeError) as error:
        raise ApiError(422, "INVALID_GUIDE_PRESENTATION", "无法读取 PPTX，请另存为标准、未加密的 PPTX 文件。") from error


def _valid_pdf(path: Path) -> bool:
    try:
        with path.open("rb") as pdf:
            return pdf.read(5) == b"%PDF-"
    except OSError:
        return False


def _powerpoint_pdf(dispatch, prog_id: str, source: Path, destination: Path, errors) -> bool:
    app = presentation = original_security = None
    previous_count = None
    try:
        with _cancel_com_after(15):
            app = dispatch(prog_id)
            previous_count = app.Presentations.Count
            original_security = app.AutomationSecurity
            app.AutomationSecurity = 3
        with _cancel_com_after(30):
            presentation = app.Presentations.Open(str(source.resolve()), ReadOnly=-1, WithWindow=0)
        try:
            with _cancel_com_after(45):
                presentation.ExportAsFixedFormat(str(destination), 2)
        except errors:
            _LOGGER.debug("PowerPoint fixed-format export unavailable for %s", prog_id)
        if not _valid_pdf(destination):
            destination.unlink(missing_ok=True)
            with _cancel_com_after(45):
                presentation.SaveAs(str(destination), 32)
        return _valid_pdf(destination)
    finally:
        if presentation is not None:
            try:
                with _cancel_com_after(5):
                    presentation.Close()
            except errors:
                _LOGGER.warning("Could not close the imported guide in %s", prog_id)
        if app is not None and original_security is not None:
            try:
                with _cancel_com_after(5):
                    app.AutomationSecurity = original_security
            except errors:
                _LOGGER.warning("Could not restore automation security in %s", prog_id)
        if app is not None and previous_count == 0:
            try:
                with _cancel_com_after(5):
                    if app.Presentations.Count == 0:
                        app.Quit()
            except errors:
                _LOGGER.warning("Could not close the empty %s instance", prog_id)


def _convert_powerpoint(source: Path, destination: Path) -> bool:
    runtime = _com_runtime() if os.name == "nt" else None
    if runtime is None:
        return False
    pythoncom, dispatch, com_error = runtime
    errors = (com_error, AttributeError, TypeError, OSError)
    with _POWERPOINT_COM_LOCK:
        try:
            pythoncom.CoInitialize()
        except errors:
            return False
        try:
            for prog_id in _POWERPOINT_CLASSES:
                try:
                    if _powerpoint_pdf(dispatch, prog_id, source, destination, errors):
                        return True
                except errors as error:
                    _LOGGER.info("Guide conversion failed via %s (%s)", prog_id, type(error).__name__)
                destination.unlink(missing_ok=True)
        finally:
            pythoncom.CoUninitialize()
    return False


def _convert_presentation(source: Path, workspace: Path) -> tuple[Path, list[str]]:
    com_pdf = workspace / "PowerPoint.pdf"
    if _convert_powerpoint(source, com_pdf):
        return com_pdf, []
    soffice = find_soffice()
    if not soffice:
        raise ApiError(503, "GUIDE_PRESENTATION_ENGINE_UNAVAILABLE", "请安装 PowerPoint、WPS 或 LibreOffice，再上传演示文稿。")
    try:
        result = convert_with_libreoffice(soffice, source, workspace, "pdf:impress_pdf_Export")
    except (OSError, subprocess.SubprocessError) as error:
        raise ApiError(503, "GUIDE_PRESENTATION_CONVERSION_FAILED", "LibreOffice 未能完成演示文稿转换。") from error
    pdf = workspace / source.with_suffix(".pdf").name
    if result.returncode != 0 or not _valid_pdf(pdf):
        raise ApiError(422, "GUIDE_PRESENTATION_CONVERSION_FAILED", "无法转换演示文稿，请检查文件或先导出为 PDF。")
    return pdf, [_LIBREOFFICE_WARNING]


def _page_image(source: Path, output: Path, kind: str) -> None:
    try:
        with Image.open(source) as image:
            if image.format != ("PNG" if kind == "png" else "JPEG"):
                raise ValueError("Image type does not match the file extension")
            oriented = ImageOps.exif_transpose(image)
            oriented.thumbnail((_PREVIEW_EDGE, _PREVIEW_EDGE), Image.Resampling.LANCZOS)
            pixels = oriented.convert("RGBA")
            flattened = Image.new("RGB", pixels.size, "white")
            flattened.paste(pixels, mask=pixels.getchannel("A"))
            flattened.save(output, "JPEG", quality=86, optimize=True)
    except (Image.DecompressionBombError, OSError, ValueError) as error:
        raise ApiError(422, "INVALID_GUIDE_IMAGE", "无法读取图片，请检查文件是否损坏或另存为 JPG/PNG。") from error


def _render_pdf(pdf: Path, folder: Path, slides: list[tuple[str, bool]]) -> list[str]:
    try:
        if pdf.stat().st_size > 128 * 1024 * 1024:
            raise ApiError(413, "GUIDE_TOO_LARGE", "转换后的指导书超过 128 MiB。")
        # An invalid PDF can retain its native path handle on Windows when opening fails.
        with pymupdf.open(stream=pdf.read_bytes(), filetype="pdf") as document:
            if not document.is_pdf or document.needs_pass:
                raise ApiError(422, "INVALID_GUIDE_PDF", "PDF 无效或受密码保护。")
            if not 1 <= document.page_count <= _MAX_PAGE_COUNT:
                raise ApiError(422, "GUIDE_PAGE_COUNT", f"指导书须包含 1 至 {_MAX_PAGE_COUNT} 页。")
            visible = [text for text, shown in slides if shown]
            if document.page_count == len(slides):
                slide_texts = [text for text, _ in slides]
            else:
                slide_texts = visible if document.page_count == len(visible) else [""] * document.page_count
            texts = []
            for page_number, (page, slide_text) in enumerate(zip(document, slide_texts, strict=True), 1):
                bounds = page.rect
                edge = max(bounds.width, bounds.height)
                if not math.isfinite(edge) or bounds.is_empty or bounds.is_infinite:
                    raise ValueError("Invalid PDF page geometry")
                scale = _PREVIEW_EDGE / edge
                pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
                pixmap.save(folder / f"page_{page_number}.jpg", jpg_quality=86)
                texts.append(_merge_text(page.get_text(sort=True), slide_text))
            return texts
    except (RuntimeError, OSError, ValueError, OverflowError) as error:
        raise ApiError(422, "INVALID_GUIDE_PDF", "无法读出 PDF 页面，请检查文件是否损坏。") from error


def _generate_pages(source: Path, workspace: Path, folder: Path, file_type: str) -> tuple[list[str], list[str]]:
    if file_type in {"ppt", "pptx"}:
        slide_texts = _inspect_presentation(source)
        pdf, warnings = _convert_presentation(source, workspace)
        return _render_pdf(pdf, folder, slide_texts), warnings
    if file_type == "pdf":
        return _render_pdf(source, folder, []), []
    _page_image(source, folder / "page_1.jpg", file_type)
    return [""], []


def upload_guide(data_dir: Path, filename: str, content: bytes) -> GuideUploadResponse:
    filename = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    file_type = Path(filename).suffix.lower().lstrip(".")
    if file_type not in _GUIDE_TYPES or not filename.isprintable():
        raise ApiError(422, "UNSUPPORTED_GUIDE", "请选择 PPT、PPTX、PDF、JPG 或 PNG 指导书。")
    if not content:
        raise ApiError(422, "EMPTY_GUIDE", "指导书文件为空。")
    if len(content) > MAX_GUIDE_BYTES:
        raise ApiError(413, "GUIDE_TOO_LARGE", "指导书不能超过 64 MiB。")

    guides = _within_guides(data_dir)
    guides.mkdir(parents=True, exist_ok=True)
    guide_id = f"guide_{uuid4().hex}"
    with TemporaryDirectory(prefix=".guide-upload-", dir=guides) as directory:
        workspace = Path(directory).resolve()
        folder = workspace / "record"
        folder.mkdir()
        source = folder / f".source.{file_type}"
        source.write_bytes(content)
        texts, warnings = _generate_pages(source, workspace, folder, file_type)
        pages = []
        for number, text in enumerate(texts, 1):
            (folder / f".page_{number}.txt").write_text(text, encoding="utf-8")
            pages.append({"page_num": number, "thumbnail_url": f"/static/guides/{guide_id}/page_{number}.jpg",
                          "text_excerpt": text[:_PREVIEW_TEXT]})
        metadata = {"filename": filename, "file_type": file_type, "page_count": len(pages)}
        response = GuideUploadResponse(guide_id=guide_id, pages=pages, warnings=warnings, **metadata)
        (folder / ".metadata.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
        with guide_cache_lock:
            folder.replace(_within_guides(data_dir) / guide_id)
    return response


def _read_metadata(folder: Path) -> dict:
    if folder.resolve() != folder or is_reparse_point(folder.lstat()):
        raise OSError("Invalid guide cache directory")
    metadata_file = _checked_page_file(folder, ".metadata.json")
    with metadata_file.open("rb") as handle:
        metadata = json.loads(handle.read(65_536))
    filename, count = metadata["filename"], metadata["page_count"]
    if not isinstance(filename, str) or type(count) is not int or not 1 <= count <= _MAX_PAGE_COUNT:
        raise ValueError("Invalid guide metadata")
    return metadata


def _ensure_cached_page(folder: Path, number: int, metadata: dict) -> tuple[Path, Path]:
    names = (f"page_{number}.jpg", f".page_{number}.txt")
    try:
        return _checked_page_file(folder, names[0]), _checked_page_file(folder, names[1])
    except FileNotFoundError:
        file_type = metadata.get("file_type")
        if file_type not in _GUIDE_TYPES:
            raise OSError("Invalid cached guide format") from None
        source = _checked_page_file(folder, f".source.{file_type}")
        if source.stat().st_size > MAX_GUIDE_BYTES:
            raise OSError("Cached guide source exceeds maximum upload size") from None
        with TemporaryDirectory(prefix=".guide-restore-", dir=folder.parent) as directory:
            workspace = Path(directory)
            texts, _ = _generate_pages(source, workspace, workspace, file_type)
            if len(texts) != metadata["page_count"]:
                raise OSError("Guide page count has changed")
            if folder.resolve() != folder or is_reparse_point(folder.lstat()):
                raise OSError("Guide cache changed during restoration")
            for index, text in enumerate(texts, 1):
                rendered = workspace / f"page_{index}.jpg"
                extracted = workspace / f".page_{index}.txt"
                extracted.write_text(text, encoding="utf-8")
                for item in (rendered, extracted):
                    try:
                        _checked_page_file(folder, item.name)
                    except FileNotFoundError:
                        item.replace(folder / item.name)
    return _checked_page_file(folder, names[0]), _checked_page_file(folder, names[1])


def restore_guide_thumbnail(data_dir: Path, public_path: str) -> bool:
    """Recreate a previously published thumbnail after page-cache cleanup."""
    match = _PUBLIC_PREVIEW.fullmatch(public_path)
    if match is None:
        return False
    guide_id, number = match[1], int(match[2])
    with guide_cache_lock:
        try:
            folder = _within_guides(data_dir) / guide_id
            metadata = _read_metadata(folder)
            if number > metadata["page_count"]:
                return False
            _ensure_cached_page(folder, number, metadata)
        except (ApiError, OSError, KeyError, TypeError, ValueError):
            return False
    return True


def load_guide_pages(data_dir: Path, selections: list[GuideSelection]) -> list[GuidePageInput]:
    with guide_cache_lock:
        return _load_guide_pages(data_dir, selections)


def _load_guide_pages(data_dir: Path, selections: list[GuideSelection]) -> list[GuidePageInput]:
    guides = _within_guides(data_dir)
    result = []
    seen = set()
    for selection in selections:
        guide_id = selection.guide_id
        if not _GUIDE_ID.fullmatch(guide_id):
            raise ApiError(422, "INVALID_GUIDE_ID", "指导书编号无效。")
        folder = guides / guide_id
        if not selection.selected_pages:
            continue
        try:
            metadata = _read_metadata(folder)
            filename, count = metadata["filename"], metadata["page_count"]
        except FileNotFoundError as error:
            raise ApiError(404, "GUIDE_NOT_FOUND", "找不到所选的指导书。", {"guide_id": guide_id}) from error
        except (OSError, KeyError, ValueError, TypeError) as error:
            raise ApiError(422, "INVALID_CACHED_GUIDE", "指导书缓存无法读取，请重新上传。") from error
        for number in selection.selected_pages:
            key = guide_id, number
            if type(number) is not int or not 1 <= number <= count:
                raise ApiError(422, "INVALID_GUIDE_PAGE", "选择的页码超出了指导书范围。", {"guide_id": guide_id, "page_num": number})
            if key in seen:
                continue
            seen.add(key)
            try:
                image, text_path = _ensure_cached_page(folder, number, metadata)
                with text_path.open(encoding="utf-8") as handle:
                    text = handle.read(_MAX_PAGE_TEXT)
            except (ApiError, OSError, UnicodeError) as error:
                raise ApiError(422, "INVALID_CACHED_GUIDE_PAGE", "所选页面无法读取，请重新上传指导书。",
                               {"guide_id": guide_id, "page_num": number}) from error
            result.append(GuidePageInput(guide_id, filename, number, image, text))
    return result
