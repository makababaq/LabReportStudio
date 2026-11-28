"""Validate the native DOC path on Windows with a real template and one or two images."""

import argparse
import csv
import hashlib
import os
import subprocess
import time
from pathlib import Path
from tempfile import mkdtemp

import pymupdf

from backend.core.doc_com_engine import iter_cells, open_native_doc, render_doc_native, scan_doc_slots
from backend.core.doc_com_render import page_usable_width_pt
from backend.core.doc_converter import validate_legacy_doc
from backend.core.errors import ApiError
from backend.core.schemas import FigureRef, LabReportDraft, TemplateSlotContent, TemplateSlotSpec


_EDITOR_IMAGES = {"winword.exe", "wps.exe", "kwps.exe"}
_POINT_MM = 25.4 / 72
_CHECK_TEXT = "原生填写验收"


def _office_processes() -> set[tuple[str, int]]:
    table = subprocess.run(
        ["tasklist.exe", "/FO", "CSV", "/NH"], check=True, capture_output=True, text=True,
        errors="replace", timeout=12, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return {(row[0].casefold(), int(row[1])) for row in csv.reader(table.stdout.splitlines())
            if len(row) >= 2 and row[0].casefold() in _EDITOR_IMAGES and row[1].isdigit()}


def _wait_for_com_cleanup(before: set[tuple[str, int]]) -> None:
    deadline = time.monotonic() + 12
    while leaked := _office_processes() - before:
        if time.monotonic() >= deadline:
            raise RuntimeError(f"发现新增且仍运行的 Word/WPS 进程 {sorted(leaked)}")
        time.sleep(0.5)


def _read_shapes(collection):
    for index in range(1, collection.Count + 1):
        yield collection.Item(index)


def _verify_native_content(doc_path: Path, expected: dict[str, TemplateSlotSpec]) -> None:
    from pywintypes import com_error

    with open_native_doc(doc_path, read_only=True) as (_, document):
        text_slots = {slot.slot_id for slot in expected.values()}
        if document.Content.Text.count(_CHECK_TEXT) < len(text_slots):
            raise RuntimeError("原生成稿缺少写入的验收正文")
        found = set()
        for shape in _read_shapes(document.InlineShapes):
            try:
                caption = str(shape.AlternativeText or "")
            except (AttributeError, OSError, com_error):
                continue
            if caption not in expected:
                continue
            slot = expected[caption]
            ceiling = page_usable_width_pt(shape.Range) * 0.82
            if slot.net_width_mm is not None:
                ceiling = min(ceiling, slot.net_width_mm / _POINT_MM)
            if shape.Width > ceiling + 0.3:
                raise RuntimeError(f"{caption}超过槽位允许宽度")
            found.add(caption)

        remaining = set(expected) - found
        verified_cells = set()
        for caption in sorted(remaining):
            slot = expected[caption]
            locator = slot.locator
            if slot.slot_type != "table_cell" or not isinstance(locator, dict):
                raise RuntimeError(f"无法在原生成稿中定位{caption}")
            key = (locator["table_idx"], locator["row"], locator["col"])
            if key in verified_cells:
                continue
            table_idx, row, col = key
            cell = next((cell for cell in iter_cells(document.Tables.Item(table_idx))
                         if cell.RowIndex == row and cell.ColumnIndex == col), None)
            shapes = list(_read_shapes(cell.Range.InlineShapes)) if cell is not None else []
            needed = sum(other.slot_id == slot.slot_id for other in expected.values())
            net_width = slot.net_width_mm if slot.net_width_mm is not None else slot.width_mm
            if len(shapes) != needed or any(shape.Width > min(
                net_width / _POINT_MM, page_usable_width_pt(shape.Range) * 0.82,
            ) + 0.3 for shape in shapes):
                raise RuntimeError(f"{slot.label}的原生插图数量或宽度不符")
            verified_cells.add(key)


def verify(template: Path, images: list[Path], output: Path) -> None:
    before = _office_processes()
    original = hashlib.sha256(template.read_bytes()).digest()
    try:
        slots = scan_doc_slots(template)
        if not slots:
            raise RuntimeError("模板没有可填写的槽位")
        usable = sorted((slot for slot in slots if slot.accepts_images), key=lambda slot: slot.slot_type != "table_cell")
        if not usable:
            raise RuntimeError("模板没有可插入测试图片的槽位")
        print(f"只读扫描识别到 {len(slots)} 个槽位", flush=True)

        values = {}
        expected = {}
        assets = {}
        for index, path in enumerate(images):
            slot = usable[index % len(usable)]
            value = values.setdefault(slot.slot_id, TemplateSlotContent(**slot.model_dump(), content=_CHECK_TEXT))
            image_id = f"img_test_{index + 1}"
            caption = f"原生插图验收 {index + 1}"
            value.figures.append(FigureRef(img_id=image_id, caption=caption))
            assets[image_id] = path
            expected[caption] = slot
        if cover := next((slot for slot in slots if slot.slot_type == "inline_blank"), None):
            values[cover.slot_id] = TemplateSlotContent(**cover.model_dump(), content="验收")
        draft = LabReportDraft(draft_id="draft_doc_native_check", template_id="doc_native_check", title="原生验收",
                               mode="template_slots", slots=list(values.values()))
        render_doc_native(draft, template, output, assets, ["doc", "pdf"], slots_schema=slots)

        doc_path, pdf_path = output / "report.doc", output / "report.pdf"
        validate_legacy_doc(doc_path)
        with pymupdf.open(pdf_path) as pdf:
            if not pdf.is_pdf or not pdf.page_count:
                raise RuntimeError("原生 PDF 导出无可读页面")
        _verify_native_content(doc_path, expected)
        print(f"已确认写入正文和 {len(images)} 张插图的宽度，并生成 DOC 和 PDF", flush=True)
    finally:
        try:
            _wait_for_com_cleanup(before)
        finally:
            if hashlib.sha256(template.read_bytes()).digest() != original:
                raise RuntimeError("原始 DOC 内容发生变化")
    print("原件校验通过，Word/WPS 进程已恢复到验收前状态")
    print(output)


def main() -> None:
    parser = argparse.ArgumentParser(description="验证 Word/WPS COM 的原生 DOC 扫描、填写和导出。")
    parser.add_argument("template", type=Path, help="本机 Word 97–2003 DOC 模板")
    parser.add_argument("images", type=Path, nargs="+", help="一到两张本机测试图片")
    parser.add_argument("--output-dir", type=Path, help="输出目录。默认创建单独的临时目录")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("原生 COM 验收需要 Windows。")
    if not 1 <= len(args.images) <= 2:
        parser.error("请指定一到两张图片。")
    template = args.template.resolve()
    images = [path.resolve() for path in args.images]
    if template.suffix.lower() != ".doc" or not template.is_file() or any(not image.is_file() for image in images):
        parser.error("请指定存在的 DOC 模板和图片。")
    output = args.output_dir.resolve() if args.output_dir else Path(mkdtemp(prefix="labreport-doc-native-"))
    output.mkdir(parents=True, exist_ok=True)
    if any((output / name).exists() for name in ("report.doc", "report.pdf")):
        parser.error("输出目录已有 report.doc 或 report.pdf。请选择新目录。")
    try:
        verify(template, images, output)
    except ApiError as error:
        slot = error.detail.get("slot_id")
        context = f"（{slot}）" if slot else ""
        parser.exit(1, f"验收失败 {error.code}{context}  {error.message}\n")
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"验收失败  {error}\n")


if __name__ == "__main__":
    main()
