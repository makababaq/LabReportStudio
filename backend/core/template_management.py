"""Inspect, reload and edit templates stored in the local catalog."""

from collections import defaultdict
import json
import logging
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

from .catalog import list_templates, native_template_file, template_file, template_source_file
from .doc_com_engine import scan_doc_slots
from .docx_slots import detect_docx_blank_slots
from .errors import ApiError
from .latex_renderer import _latex_error
from .latex_template import detect_latex_blank_slots
from .paths import BUILTIN_TEMPLATES_DIR, CUSTOM_TEMPLATES_DIR, TEMPLATE_IMPORTS_DIR, TEMPLATES_DIR
from .schemas import (
    TemplateCompileResponse, TemplateDiffSummary, TemplateImportResponse, TemplateItem, TemplateReloadResponse,
    TemplateLayoutMode, TemplateSlotRule, TemplateSlotSpec, TemplateSourceResponse, TemplateStatusResponse,
)
from .slot_scope import structured_body_slot_count
from .storage import atomic_write_bytes, lock_asset_directory, validate_id
from .system_tools import launch_output
from .template_cache import (
    PREVIEW_FILENAME, PREVIEW_STATE, read_preview_mtime, template_preview_directory, with_template_preview,
    write_preview_state,
)
from .template_previewer import generate_template_preview, latex_placeholders
from .word_structure import heading_key, legacy_summary_text

_LOGGER = logging.getLogger(__name__)
_TEMPLATE_BYTES = 32 * 1024 * 1024
_EDITOR_DRAFT = ".source-draft.tex.j2"
_SLOT_MIGRATION = ".slot-rules-v13"
_RULE_FIELDS = {"label", "enabled", "accepts_images", "allow_code", "code_only_hint", "max_image_width_mm", "slot_hint"}


def _custom(data_dir: Path) -> Path:
    root = data_dir.resolve() / CUSTOM_TEMPLATES_DIR
    if root.resolve() != root:
        raise ApiError(403, "INVALID_TEMPLATE_PATH", "自定义模板目录路径无效。")
    return root


def _lookup(data_dir: Path, template_id: str, *, editable: bool = False) -> TemplateItem:
    validate_id(template_id, "template_id")
    item = next((entry for entry in list_templates(data_dir) if entry.id == template_id), None)
    if item is None:
        raise ApiError(404, "TEMPLATE_NOT_FOUND", "找不到所选模板。", {"template_id": template_id})
    if editable and item.readonly:
        raise ApiError(403, "TEMPLATE_READONLY", "内置模板为只读，可先复制为自定义模板。")
    return item


def _managed_path(data_dir: Path, path: Path) -> Path:
    root = data_dir.resolve() / TEMPLATES_DIR
    try:
        if not path.is_relative_to(root) or path.resolve() != path:
            raise ValueError
    except (OSError, RuntimeError, ValueError) as error:
        raise ApiError(403, "INVALID_TEMPLATE_PATH", "模板路径超出了本应用管理的目录。") from error
    return path


def _source(data_dir: Path, template: TemplateItem) -> Path:
    path = _managed_path(data_dir, template_source_file(data_dir, template))
    if not path.is_file():
        raise ApiError(404, "TEMPLATE_SOURCE_NOT_FOUND", "找不到模板原件。")
    return path


def _preview_directory(data_dir: Path, template: TemplateItem) -> Path:
    return _managed_path(data_dir, template_preview_directory(data_dir, template))


def template_status(data_dir: Path, template_id: str) -> TemplateStatusResponse:
    template = _lookup(data_dir, template_id)
    path = _source(data_dir, template)
    try:
        modified = path.stat().st_mtime
    except OSError as error:
        raise ApiError(409, "TEMPLATE_FILE_BUSY", "模板原件暂时无法读取，请稍后重试。") from error
    synced = template.synced_mtime
    return TemplateStatusResponse(has_external_changes=synced > 0 and modified != synced, disk_mtime=modified,
                                  synced_mtime=synced, preview_url=template.preview_url)


def open_external_template(data_dir: Path, template_id: str, action: str) -> float:
    with lock_asset_directory(_custom(data_dir)):
        template = _lookup(data_dir, template_id, editable=True)
        path = _source(data_dir, template)
        if template.engine not in {"docx", "doc_native"} or path.suffix.lower() not in {".doc", ".docx"}:
            raise ApiError(422, "TEMPLATE_NOT_WORD", "此操作适用于 Word 模板。")
        permissions = path.stat().st_mode
        if not stat.S_ISREG(permissions) or (os.name != "nt" and permissions & 0o111):
            raise ApiError(403, "INVALID_TEMPLATE_PATH", "模板原件不是普通文件。")
        folder = _preview_directory(data_dir, template)
        synced = read_preview_mtime(folder)
        if not synced and action == "open_file":
            synced = path.stat().st_mtime
            write_preview_state(folder, synced)
        try:
            launch_output(path, action)
        except (OSError, subprocess.SubprocessError) as error:
            raise ApiError(503, "SYSTEM_OPEN_FAILED", "无法用本机默认程序打开模板。") from error
        return synced


def _source_snapshot(source: Path, destination: Path) -> tuple[int, int, float]:
    deadline = monotonic() + 1.5
    while True:
        try:
            before = source.stat()
            if before.st_size > _TEMPLATE_BYTES:
                raise ApiError(413, "TEMPLATE_TOO_LARGE", "模板原件超过 32 MiB。")
            with source.open("rb") as handle:
                payload = handle.read(_TEMPLATE_BYTES + 1)
            after = source.stat()
            if len(payload) == before.st_size == after.st_size and before.st_mtime_ns == after.st_mtime_ns:
                destination.write_bytes(payload)
                return after.st_mtime_ns, after.st_size, after.st_mtime
        except OSError:
            if monotonic() >= deadline:
                raise ApiError(409, "TEMPLATE_FILE_BUSY", "模板仍在保存或被占用，请稍后再同步。") from None
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ApiError(409, "TEMPLATE_FILE_BUSY", "模板仍在保存或被占用，请稍后再同步。")
        sleep(min(0.1, remaining))


def _check_unchanged(source: Path, mtime_ns: int, size: int) -> None:
    try:
        latest = source.stat()
        if (latest.st_mtime_ns, latest.st_size) == (mtime_ns, size):
            return
    except OSError:
        _LOGGER.info("模板在刷新期间暂时无法读取。")
    raise ApiError(409, "TEMPLATE_CHANGED_DURING_RELOAD", "模板在生成预览时又有改动，请重新同步。")


def _replace_files(updates: dict[Path, bytes | None], *, mtimes: dict[Path, int] | None = None) -> None:
    originals = {}
    written = []
    try:
        originals = {path: (path.read_bytes(), path.stat()) if path.exists() else None for path in updates}
        for path, content in updates.items():
            if content is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write_bytes(path, content)
            written.append(path)
            if mtimes and path in mtimes:
                os.utime(path, ns=(mtimes[path], mtimes[path]))
    except OSError as error:
        for path in reversed(written):
            try:
                if originals[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    content, original_stat = originals[path]
                    atomic_write_bytes(path, content)
                    os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
            except OSError:
                _LOGGER.exception("无法回滚模板资源 %s", path.name)
        raise ApiError(409, "TEMPLATE_FILE_BUSY", "模板资源暂时无法保存，请稍后再试。") from error


def _serialized_slots(slots: list[TemplateSlotSpec]) -> bytes:
    return json.dumps([slot.model_dump(mode="json") for slot in slots], ensure_ascii=False, indent=2).encode("utf-8")


def _slot_updates(folder: Path, template: TemplateItem) -> dict[Path, bytes]:
    return {folder / "slots_schema.json": _serialized_slots(template.slots_schema)} if template.mode == "template_slots" else {}


def _preview_updates(folder: Path, staged_pdf: Path, mtime: float) -> dict[Path, bytes]:
    if not staged_pdf.is_file():
        raise ApiError(503, "TEMPLATE_PREVIEW_UNAVAILABLE", "本次未生成模板预览。")
    write_preview_state(staged_pdf.parent, mtime)
    return {folder / PREVIEW_FILENAME: staged_pdf.read_bytes(), folder / PREVIEW_STATE: (
        staged_pdf.parent / PREVIEW_STATE
    ).read_bytes()}


def _safe_updates(data_dir: Path, updates: dict[Path, bytes | None], *, mtimes: dict[Path, int] | None = None) -> None:
    for path in updates:
        _managed_path(data_dir, path)
    _replace_files(updates, mtimes=mtimes)


def _loc_key(slot: TemplateSlotSpec) -> tuple[str, str]:
    locator = slot.locator
    if slot.slot_type == "after_paragraph" and isinstance(locator, dict):
        if path := locator.get("legacy_path"):
            locator = path
        elif isinstance(anchor := locator.get("anchor_text"), str):
            locator = {"para_idx": locator.get("para_idx"), "anchor_text": heading_key(legacy_summary_text(anchor) or anchor)}
    return slot.slot_type, json.dumps(locator, sort_keys=True, ensure_ascii=False)


def _label_key(slot: TemplateSlotSpec) -> tuple[str, str]:
    return slot.slot_type, (slot.detected_label or slot.label).strip()


def _same_group(previous: TemplateSlotSpec, current: TemplateSlotSpec) -> bool:
    return (not previous.parent_heading or not current.parent_heading
            or heading_key(previous.parent_heading) == heading_key(current.parent_heading))


def _legacy_summary_locator(previous: TemplateSlotSpec, current: TemplateSlotSpec) -> str | None:
    if (current.slot_type != "after_paragraph" or not isinstance(previous.locator, dict)
            or not isinstance(current.locator, dict)):
        return None
    old_anchor = previous.locator.get("anchor_text")
    anchor = current.locator.get("anchor_text")
    if not isinstance(old_anchor, str) or not isinstance(anchor, str):
        return None
    normal = legacy_summary_text(anchor)
    if normal is None:
        return None
    old_normal = heading_key(legacy_summary_text(old_anchor) or old_anchor)
    if old_normal == heading_key(normal) and (previous.locator.get("trim_legacy_summary_tail") or not legacy_summary_text(old_anchor)):
        return normal
    return None


def merge_slot_schema(old: list[TemplateSlotSpec], scanned: list[TemplateSlotSpec]) -> tuple[list[TemplateSlotSpec], TemplateDiffSummary]:
    matches = {}
    unused = {slot.slot_id for slot in old}
    for key_function in (_loc_key, _label_key, lambda slot: (slot.slot_type, slot.label.strip())):
        old_by_key = defaultdict(list)
        for slot in old:
            if slot.slot_id in unused:
                old_by_key[key_function(slot)].append(slot)
        for index, slot in enumerate(scanned):
            pool = old_by_key[key_function(slot)]
            if index in matches:
                continue
            previous = next((candidate for candidate in pool if _same_group(candidate, slot)), None)
            if previous:
                pool.remove(previous)
                matches[index] = previous
                unused.remove(previous.slot_id)

    result = []
    for index, slot in enumerate(scanned):
        label = slot.label
        update = {}
        if previous := matches.get(index):
            update = previous.model_dump(include=_RULE_FIELDS - {"label"})
            update["slot_id"] = previous.slot_id
            if previous.slot_role != slot.slot_role:
                update.update(
                    accepts_images=slot.accepts_images and (previous.slot_role != "general" or previous.accepts_images),
                    allow_code=slot.allow_code and (previous.slot_role != "general" or previous.allow_code),
                    code_only_hint=slot.code_only_hint,
                )
            if normal := _legacy_summary_locator(previous, slot):
                update["locator"] = {**slot.locator, "trim_legacy_summary_tail": 1}
                label = f"{slot.parent_heading} > {normal}" if slot.parent_heading else normal
            if previous.label != (previous.detected_label or previous.label):
                update["label"] = previous.label
            elif previous.detected_label is None and previous.label != slot.label:
                # The initial V1.1 catalog used the detected name in label alone. Preserve a
                # legacy custom name if the scanner still cannot account for the difference.
                bare = label.rsplit(" > ", 1)[-1]
                if heading_key(previous.label) != heading_key(bare):
                    update["label"] = previous.label
        else:
            update["slot_id"] = f"slot_{uuid4().hex}"
        result.append(slot.model_copy(update={"label": label, "detected_label": label, **update}))
    kept = len(matches)
    return result, TemplateDiffSummary(added=len(scanned) - kept, kept=kept, removed=len(old) - kept)


def _old_slots(data_dir: Path, folder: Path, template: TemplateItem) -> list[TemplateSlotSpec]:
    slots = list(template.slots_schema)
    if _managed_path(data_dir, folder / _SLOT_MIGRATION).is_file():
        return slots
    try:
        calibration_file = _managed_path(data_dir, folder / "calibration.json")
        calibration = json.loads(calibration_file.read_bytes())
        temp_id = calibration.get("temp_id")
        if not isinstance(temp_id, str) or not re.fullmatch(r"tmp_[0-9a-f]{32}", temp_id):
            return slots
        source_file = _managed_path(data_dir, data_dir / TEMPLATE_IMPORTS_DIR / temp_id / "import.json")
        initial = TemplateImportResponse.model_validate_json(source_file.read_bytes())
        kept = set(calibration.get("slot_ids", [])) | {slot.slot_id for slot in slots}
        slots.extend(slot.model_copy(update={"enabled": False}) for slot in initial.slots_schema if slot.slot_id not in kept)
    except (ApiError, OSError, TypeError, ValueError, AttributeError):
        return slots
    return slots


def _merge_scanned_slots(data_dir: Path, folder: Path, template: TemplateItem,
                         scanned: list[TemplateSlotSpec]) -> tuple[list[TemplateSlotSpec], TemplateDiffSummary]:
    old = _old_slots(data_dir, folder, template)
    summary_artifacts = {_loc_key(slot): slot for slot in scanned if isinstance(slot.locator, dict)
                         and isinstance(anchor := slot.locator.get("anchor_text"), str) and legacy_summary_text(anchor)}
    if summary_artifacts and template.engine in {"doc_native", "docx"}:
        try:
            metadata = _managed_path(data_dir, folder / "template.json")
            imported = TemplateItem.model_validate_json(metadata.read_bytes())
        except (ApiError, OSError, ValueError):
            imported = None
        if imported:
            existing = {slot.slot_id for slot in old}
            for slot in imported.slots_schema:
                if (slot.slot_id not in existing and (current := summary_artifacts.get(_loc_key(slot)))
                        and _same_group(slot, current) and _legacy_summary_locator(slot, current)):
                    # Older rescans removed this ID after a text append touched the stored
                    # heading. The initial import can still prove its original text and location.
                    old.append(slot)
                    existing.add(slot.slot_id)
    return merge_slot_schema(old, scanned)


def migrate_word_slot_schema(data_dir: Path, template_id: str) -> bool:
    """Rescan a stored Word template snapshot without writing to its original or preview."""
    collection = _custom(data_dir)
    with lock_asset_directory(collection):
        template = _lookup(data_dir, template_id)
        if template.readonly or template.mode != "template_slots" or template.engine not in {"doc_native", "docx"}:
            return False
        source = _source(data_dir, template)
        folder = _preview_directory(data_dir, template)
        scanner = scan_doc_slots if template.engine == "doc_native" else detect_docx_blank_slots
        with TemporaryDirectory(prefix=".template-slot-schema-", dir=collection) as directory:
            snapshot = Path(directory) / source.name
            mtime_ns, size, _ = _source_snapshot(source, snapshot)
            scanned = scanner(snapshot)
            slots, _ = _merge_scanned_slots(data_dir, folder, template, scanned)
            update = {"slots_schema": slots}
            if structured_body_slot_count(scanned) >= 2:
                update.update(layout_mode="fine_slots", body_anchor=None, layout_mode_manual=False)
            _check_unchanged(source, mtime_ns, size)
            template = template.model_copy(update=update)
            _safe_updates(data_dir, {
                **_slot_updates(folder, template),
                folder / "template.json": template.model_dump_json(indent=2).encode("utf-8"),
                folder / _SLOT_MIGRATION: b"1",
            })
        return True


def reload_template(data_dir: Path, template_id: str) -> TemplateReloadResponse:
    collection = _custom(data_dir)
    with lock_asset_directory(collection):
        template = _lookup(data_dir, template_id)
        source = _source(data_dir, template)
        folder = _preview_directory(data_dir, template)
        folder.mkdir(parents=True, exist_ok=True)
        diff = TemplateDiffSummary(added=0, kept=len(template.slots_schema), removed=0)
        slots_changed = not template.readonly and template.mode == "template_slots"
        with TemporaryDirectory(prefix=".template-reload-", dir=collection) as tmp:
            staged = Path(tmp)
            snapshot = staged / source.name
            mtime_ns, size, mtime = _source_snapshot(source, snapshot)
            if slots_changed:
                scanner = {"doc_native": scan_doc_slots, "docx": detect_docx_blank_slots,
                           "latex": detect_latex_blank_slots}[template.engine]
                slots, diff = _merge_scanned_slots(data_dir, folder, template, scanner(snapshot))
                template = template.model_copy(update={"slots_schema": slots})
            word_layout = not template.readonly and template.engine in {"docx", "doc_native"}
            if word_layout:
                from .guide_word_layout import detect_word_layout

                requested = template.layout_mode if template.layout_mode_manual else None
                try:
                    layout, anchor = detect_word_layout(
                        snapshot, template.engine, requested=requested,
                        slots_schema=template.slots_schema if slots_changed else None,
                    )
                except ApiError:
                    if requested or template.layout_mode != "fine_slots":
                        raise
                    _LOGGER.info("该模板的自动正文版式未能识别，继续同步精细槽位。")
                else:
                    template = template.model_copy(update={
                        "layout_mode": layout, "body_anchor": anchor,
                        "layout_mode_manual": template.layout_mode_manual and layout == requested,
                    })
            pdf = staged / PREVIEW_FILENAME
            error = generate_template_preview(data_dir, template, pdf, source=snapshot)
            if error:
                raise ApiError(422, "TEMPLATE_PREVIEW_COMPILE_ERROR", "模板预览编译失败。", {
                    "latex_error": error.model_dump(mode="json"),
                })
            _check_unchanged(source, mtime_ns, size)
            updates = _slot_updates(folder, template) if slots_changed else {}
            if slots_changed:
                updates[folder / _SLOT_MIGRATION] = b"1"
            if word_layout:
                updates[folder / "template.json"] = template.model_dump_json(indent=2).encode("utf-8")
            _safe_updates(data_dir, {**updates, **_preview_updates(folder, pdf, mtime)})
        return TemplateReloadResponse(template=with_template_preview(data_dir, template), diff_summary=diff)


def save_template_layout(data_dir: Path, template_id: str, requested: TemplateLayoutMode) -> TemplateItem:
    from .guide_word_layout import detect_word_layout

    collection = _custom(data_dir)
    with lock_asset_directory(collection):
        template = _lookup(data_dir, template_id, editable=True)
        if template.engine not in {"docx", "doc_native"}:
            raise ApiError(422, "WORD_LAYOUT_REQUIRED", "该版式设置适用于自定义 Word 模板。")
        source = _source(data_dir, template)
        folder = _preview_directory(data_dir, template)
        with TemporaryDirectory(prefix=".template-layout-", dir=collection) as directory:
            snapshot = Path(directory) / source.name
            mtime_ns, size, _ = _source_snapshot(source, snapshot)
            layout, anchor = detect_word_layout(snapshot, template.engine, requested=requested)
            if layout != requested:
                raise ApiError(422, "TEMPLATE_LAYOUT_FINE_SLOTS_REQUIRED", "此模板包含多个独立正文位置，请使用精细槽位。")
            _check_unchanged(source, mtime_ns, size)
            template = template.model_copy(update={"layout_mode": layout, "body_anchor": anchor, "layout_mode_manual": True})
            _safe_updates(data_dir, {folder / "template.json": template.model_dump_json(indent=2).encode("utf-8")})
        return template


def save_template_slots(data_dir: Path, template_id: str, rules: list[TemplateSlotRule]) -> TemplateItem:
    with lock_asset_directory(_custom(data_dir)):
        template = _lookup(data_dir, template_id, editable=True)
        if template.mode != "template_slots":
            raise ApiError(422, "TEMPLATE_SLOTS_UNAVAILABLE", "该模板使用固定字段，请选择带动态槽位的自定义模板。")
        changes = {rule.slot_id: rule for rule in rules}
        known = {slot.slot_id for slot in template.slots_schema}
        if len(changes) != len(rules) or not changes.keys() <= known:
            raise ApiError(422, "INVALID_TEMPLATE_SLOT", "部分槽位不存在或重复，请先刷新模板。")
        slots = []
        for slot in template.slots_schema:
            rule = changes.get(slot.slot_id)
            if rule is None:
                slots.append(slot)
                continue
            label = rule.label.strip() if "label" in rule.model_fields_set else slot.label
            if not label or not label.isprintable():
                raise ApiError(422, "INVALID_SLOT_LABEL", "请输入有效的槽位名称。", {"slot_id": slot.slot_id})
            if rule.accepts_images and (slot.slot_type == "inline_blank" or slot.sample_style.get("inline")):
                raise ApiError(422, "INLINE_SLOT_IMAGES_UNSUPPORTED", "行内空位不支持插图。", {"slot_id": slot.slot_id})
            update = rule.model_dump(include=_RULE_FIELDS, exclude_unset=True)
            update.update(label=label, detected_label=slot.detected_label or slot.label)
            slots.append(slot.model_copy(update=update))
        template = template.model_copy(update={"slots_schema": slots})
        _safe_updates(data_dir, _slot_updates(_preview_directory(data_dir, template), template))
        return template


def _duplicate_preview(data_dir: Path, original: TemplateItem, clone: TemplateItem, copy: Path, source_mtime: float) -> None:
    original_folder = _preview_directory(data_dir, original)
    cached = _managed_path(data_dir, original_folder / PREVIEW_FILENAME)
    current = copy.parent / PREVIEW_FILENAME
    if cached.is_file() and source_mtime == read_preview_mtime(original_folder):
        shutil.copyfile(cached, current)
    else:
        try:
            problem = generate_template_preview(data_dir, clone, current, source=copy)
        except (ApiError, OSError) as error:
            _LOGGER.info("已复制模板，预览稍后可生成 %s", type(error).__name__)
            current.unlink(missing_ok=True)
            return
        if problem:
            current.unlink(missing_ok=True)
            return
    if current.is_file():
        write_preview_state(copy.parent, copy.stat().st_mtime)


def duplicate_template(data_dir: Path, template_id: str, name: str | None) -> TemplateItem:
    collection = _custom(data_dir)
    with lock_asset_directory(collection):
        original = _lookup(data_dir, template_id)
        name = name.strip() if name is not None else f"{original.name[:110]}（副本）"
        if not name or not name.isprintable():
            raise ApiError(422, "INVALID_TEMPLATE_NAME", "请输入有效的模版名称。")
        clone = original.model_copy(update={"id": f"custom_{uuid4().hex}", "name": name, "readonly": False,
                                            "preview_url": "", "thumbnail_url": "", "synced_mtime": 0})
        source = _source(data_dir, original)
        original_folder = _preview_directory(data_dir, original)
        destination = _preview_directory(data_dir, clone)
        with TemporaryDirectory(prefix=".template-duplicate-", dir=collection) as tmp:
            pending = Path(tmp) / "template"
            pending.mkdir()
            copied_source = pending / template_source_file(data_dir, clone).name
            mtime_ns, size, source_mtime = _source_snapshot(source, copied_source)
            previous_renderer = _managed_path(data_dir, template_file(data_dir, original))
            if previous_renderer != source:
                _source_snapshot(previous_renderer, pending / template_file(data_dir, clone).name)
            thumb = (data_dir / BUILTIN_TEMPLATES_DIR / f"{original.id}.png") if original.readonly else original_folder / "preview.png"
            copies = [(thumb, "preview.png")]
            if not original.readonly:
                copies.extend((original_folder / filename, filename) for filename in ("calibration.json", _EDITOR_DRAFT, _SLOT_MIGRATION))
            for path, filename in copies:
                if _managed_path(data_dir, path).is_file():
                    shutil.copyfile(path, pending / filename)
            if clone.mode == "template_slots":
                (pending / "slots_schema.json").write_bytes(_serialized_slots(clone.slots_schema))
            _duplicate_preview(data_dir, original, clone, copied_source, source_mtime)
            _check_unchanged(source, mtime_ns, size)
            (pending / "template.json").write_text(clone.model_dump_json(indent=2), encoding="utf-8")
            pending.replace(destination)
        return with_template_preview(data_dir, clone)


def _referenced_template(data_dir: Path, template_id: str) -> bool:
    for kind in ("drafts", "presets"):
        directory = data_dir.resolve() / kind
        if directory.resolve() != directory:
            raise ApiError(403, "INVALID_TEMPLATE_PATH", "草稿或预设目录路径无效。")
        for path in directory.glob("*.json"):
            if path.is_symlink():
                continue
            try:
                snapshot = json.loads(path.read_bytes())
            except OSError as error:
                raise ApiError(409, "TEMPLATE_REFERENCE_BUSY", "草稿或预设正在使用，请稍后再试。") from error
            except ValueError:
                _LOGGER.warning("无法检查模板的快照引用 %s", path.name)
                continue
            if isinstance(snapshot, dict) and snapshot.get("template_id") == template_id:
                return True
    return False


def delete_template(data_dir: Path, template_id: str) -> None:
    collection = _custom(data_dir)
    with lock_asset_directory(collection):
        template = _lookup(data_dir, template_id, editable=True)
        folder = _preview_directory(data_dir, template)
        if folder.parent != collection or not folder.is_dir():
            raise ApiError(403, "INVALID_TEMPLATE_PATH", "只能删除本应用管理的自定义模板。")
        if _referenced_template(data_dir, template_id):
            raise ApiError(409, "TEMPLATE_IN_USE", "该模板正在被草稿或预设使用，请先清除引用。")
        # Move it out of the catalog atomically without traversing files or directory links.
        removed = _managed_path(data_dir, collection / f".deleted-{template_id}-{uuid4().hex}")
        try:
            folder.replace(removed)
        except OSError as error:
            raise ApiError(409, "TEMPLATE_FILE_BUSY", "模板原件可能仍在外部程序中打开。") from error


def _latex_template(data_dir: Path, template_id: str, *, editable: bool = False) -> TemplateItem:
    template = _lookup(data_dir, template_id, editable=editable)
    if template.engine != "latex":
        raise ApiError(422, "TEMPLATE_NOT_LATEX", "此操作适用于 LaTeX 模板。")
    return template


def read_template_source(data_dir: Path, template_id: str) -> TemplateSourceResponse:
    template = _latex_template(data_dir, template_id)
    source = _source(data_dir, template)
    draft = _managed_path(data_dir, _preview_directory(data_dir, template) / _EDITOR_DRAFT)
    if not template.readonly and draft.is_file():
        source = draft
    try:
        with source.open("rb") as handle:
            payload = handle.read(_TEMPLATE_BYTES + 1)
        if len(payload) > _TEMPLATE_BYTES:
            raise ApiError(413, "TEMPLATE_TOO_LARGE", "模板源码超过 32 MiB。")
        content = payload.decode("utf-8-sig")
    except (OSError, UnicodeError) as error:
        raise ApiError(422, "INVALID_TEMPLATE_SOURCE", "无法读取模板的 UTF-8 源码。") from error
    return TemplateSourceResponse(source=content, readonly=template.readonly, placeholders=latex_placeholders(template))


def save_template_source(data_dir: Path, template_id: str, source_text: str) -> TemplateCompileResponse:
    collection = _custom(data_dir)
    try:
        payload = source_text.encode("utf-8")
    except UnicodeError as error:
        raise ApiError(422, "INVALID_TEMPLATE_SOURCE", "模板源码包含无效的 Unicode 字符。") from error
    if len(payload) > _TEMPLATE_BYTES:
        raise ApiError(413, "TEMPLATE_TOO_LARGE", "模板源码超过 32 MiB。")
    with lock_asset_directory(collection):
        template = _latex_template(data_dir, template_id, editable=True)
        source = _source(data_dir, template)
        before = source.stat()
        folder = _preview_directory(data_dir, template)
        draft_path = _managed_path(data_dir, folder / _EDITOR_DRAFT)
        start = monotonic()
        with TemporaryDirectory(prefix=".template-compile-", dir=collection) as tmp:
            staged = Path(tmp)
            candidate = staged / source.name
            candidate.write_bytes(payload)
            pdf = staged / PREVIEW_FILENAME
            try:
                if template.mode == "template_slots":
                    slots, _ = merge_slot_schema(_old_slots(data_dir, folder, template), detect_latex_blank_slots(candidate))
                    template = template.model_copy(update={"slots_schema": slots})
                error = generate_template_preview(data_dir, template, pdf, source=candidate)
            except ApiError as rejected:
                line = rejected.detail.get("line", 0)
                context = f"report.tex:{line}: {rejected.message}" if isinstance(line, int) and line > 0 else rejected.message
                error = _latex_error(source_text, context, rejected.message)
            elapsed = round((monotonic() - start) * 1000)
            if error:
                _safe_updates(data_dir, {draft_path: payload})
                return TemplateCompileResponse(status="error", preview_url=template.preview_url,
                                               compile_time_ms=elapsed, latex_error=error)
            _check_unchanged(source, before.st_mtime_ns, before.st_size)
            revision = candidate.stat()
            if revision.st_mtime_ns <= before.st_mtime_ns:
                revision_ns = before.st_mtime_ns + 1_000_000
                os.utime(candidate, ns=(revision_ns, revision_ns))
                revision = candidate.stat()
            updates = _slot_updates(folder, template)
            if template.mode == "template_slots":
                updates[folder / _SLOT_MIGRATION] = b"1"
            _safe_updates(data_dir, {source: payload, **updates, draft_path: None,
                                     **_preview_updates(folder, pdf, revision.st_mtime)},
                          mtimes={source: revision.st_mtime_ns})
        return TemplateCompileResponse(status="success", compile_time_ms=elapsed,
                                       preview_url=with_template_preview(data_dir, template).preview_url)
