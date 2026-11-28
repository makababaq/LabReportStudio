import json
import logging
from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import TypeVar
from uuid import uuid4

import yaml
from pydantic import BaseModel

from .catalog import list_templates, parse_skill, skill_files_by_id, split_skill_markdown
from .errors import ApiError
from .export_locations import EXPORT_FORMATS, external_export_formats
from .paths import CUSTOM_SKILLS_DIR, DRAFTS_DIR, OUTPUTS_DIR, PRESETS_DIR
from .sanitizer import strip_ai_markers, strip_ai_text
from .schemas import CoursePreset, DraftSummaryItem, LabReportDraft, SkillItem, SkillUpsertRequest
from .storage import atomic_write_bytes, lock_asset_directory, validate_id

logger = logging.getLogger(__name__)
Snapshot = TypeVar("Snapshot", LabReportDraft, CoursePreset)


def _list_snapshots(folder: Path, model: type[Snapshot], id_field: str) -> Iterator[Snapshot]:
    for path in sorted(folder.glob("*.json")):
        if path.is_symlink():
            continue
        try:
            snapshot = model.model_validate_json(path.read_bytes())
            validate_id(path.stem, id_field)
            if getattr(snapshot, id_field) != path.stem:
                raise ValueError("快照编号与文件名不一致")
        except (ApiError, OSError, ValueError) as error:
            logger.warning("跳过无法读取的快照 %s (%s)", path.name, type(error).__name__)
            continue
        yield snapshot


def _snapshot_path_conflicts(path: Path) -> bool:
    return path.is_symlink() or (path.exists() and path.resolve().name != path.name)


def _save_snapshot(path: Path, snapshot: BaseModel) -> None:
    if _snapshot_path_conflicts(path):
        raise ApiError(409, "SNAPSHOT_ID_CONFLICT", "该快照编号与本地文件冲突。", {"id": path.stem})
    atomic_write_bytes(path, snapshot.model_dump_json(indent=2).encode("utf-8"))


def _delete_snapshot(path: Path, missing: ApiError) -> None:
    if _snapshot_path_conflicts(path):
        raise missing
    try:
        path.unlink()
    except FileNotFoundError as error:
        raise missing from error


def _read_draft(path: Path) -> LabReportDraft:
    if _snapshot_path_conflicts(path):
        raise FileNotFoundError(path)
    try:
        draft = LabReportDraft.model_validate_json(path.read_bytes())
        if draft.draft_id != path.stem:
            raise ValueError("草稿编号与文件名不一致")
    except FileNotFoundError:
        raise
    except (OSError, ValueError) as error:
        raise ApiError(500, "INVALID_DRAFT_SNAPSHOT", "无法读取本地草稿。", {"draft_id": path.stem}) from error
    return draft


def _draft_not_found(draft_id: str) -> ApiError:
    return ApiError(404, "DRAFT_NOT_FOUND", "找不到指定草稿。", {"draft_id": draft_id})


def _export_formats(data_dir: Path) -> dict[str, set[str]]:
    grouped: dict[str, set[str]] = defaultdict(set)
    outputs = data_dir / OUTPUTS_DIR
    for folder in outputs.glob("export_*"):
        index = folder / ".export.json"
        if folder.is_symlink() or index.is_symlink():
            continue
        try:
            export = json.loads(index.read_bytes())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            logger.warning("跳过无法读取的导出索引 %s", folder.name)
            continue
        if not isinstance(export, dict):
            continue
        draft_id = export.get("draft_id")
        formats = export.get("formats")
        if isinstance(draft_id, str) and isinstance(formats, list):
            grouped[draft_id].update(extension for extension in EXPORT_FORMATS if extension in formats)
    for draft_id, formats in external_export_formats(outputs):
        grouped[draft_id].update(formats)
    return grouped


def _updated_time(draft: LabReportDraft) -> float:
    try:
        return datetime.fromisoformat(draft.updated_at).timestamp()
    except (ValueError, OSError, OverflowError):
        return float("-inf")


def list_drafts(data_dir: Path) -> list[DraftSummaryItem]:
    folder = data_dir / DRAFTS_DIR
    with lock_asset_directory(folder):
        drafts = sorted(_list_snapshots(folder, LabReportDraft, "draft_id"), key=_updated_time, reverse=True)
    template_names = {item.id: item.name for item in list_templates(data_dir)}
    formats = _export_formats(data_dir)
    return [
        DraftSummaryItem(
            draft_id=draft.draft_id,
            title=strip_ai_text(draft.title) or "实验报告",
            template_name=template_names.get(draft.template_id, draft.template_id),
            updated_at=draft.updated_at,
            img_count=_draft_image_count(draft),
            formats=[extension for extension in EXPORT_FORMATS if extension in formats.get(draft.draft_id, ())],
        )
        for draft in drafts
    ]


def _draft_image_count(draft: LabReportDraft) -> int:
    if draft.mode == "template_slots":
        blocks = [block for slot in draft.slots for block in (slot, *slot.sub_items)]
    else:
        blocks = draft.planned_sections if draft.mode == "guide_planned" else draft.steps
    return len({figure.img_id for block in blocks for figure in block.figures})


def get_draft(data_dir: Path, draft_id: str) -> LabReportDraft:
    validate_id(draft_id, "draft_id")
    folder = data_dir / DRAFTS_DIR
    with lock_asset_directory(folder):
        try:
            return strip_ai_markers(_read_draft(folder / f"{draft_id}.json"))
        except FileNotFoundError as error:
            raise _draft_not_found(draft_id) from error


def save_draft(data_dir: Path, draft_id: str, draft: LabReportDraft) -> LabReportDraft:
    validate_id(draft_id, "draft_id")
    if draft.draft_id != draft_id:
        raise ApiError(400, "DRAFT_ID_MISMATCH", "请求的草稿编号与草稿内容不一致。")
    folder = data_dir / DRAFTS_DIR
    path = folder / f"{draft_id}.json"
    with lock_asset_directory(folder):
        try:
            created_at = _read_draft(path).created_at
        except FileNotFoundError:
            created_at = draft.created_at
        saved = strip_ai_markers(draft).model_copy(update={
            "created_at": created_at, "updated_at": datetime.now().astimezone().isoformat(),
        })
        _save_snapshot(path, saved)
    return saved


def delete_draft(data_dir: Path, draft_id: str) -> None:
    validate_id(draft_id, "draft_id")
    folder = data_dir / DRAFTS_DIR
    with lock_asset_directory(folder):
        _delete_snapshot(folder / f"{draft_id}.json", _draft_not_found(draft_id))


def _write_skill(path: Path, skill_id: str, req: SkillUpsertRequest, *, update: bool = False) -> SkillItem:
    if update:
        metadata, body = split_skill_markdown(path.read_bytes().decode("utf-8-sig"))
    else:
        metadata, body = {"id": skill_id, "category": req.category, "priority": req.priority}, ""
    metadata.update(req.model_dump(exclude_unset=True, exclude={"id", "raw_markdown"}))
    if req.raw_markdown is not None:
        body = req.raw_markdown
    frontmatter = yaml.safe_dump(metadata, allow_unicode=True, sort_keys=False)
    markdown = f"---\n{frontmatter}---\n{body}"
    skill = parse_skill(markdown, readonly=False)
    atomic_write_bytes(path, markdown.encode("utf-8"))
    return skill


def create_skill(data_dir: Path, req: SkillUpsertRequest) -> SkillItem:
    skill_id = req.id if req.id is not None else f"custom_{uuid4().hex}"
    validate_id(skill_id, "skill_id")
    folder = data_dir / CUSTOM_SKILLS_DIR
    path = folder / f"{skill_id}.md"
    with lock_asset_directory(folder):
        if path.exists() or path.is_symlink() or skill_id in skill_files_by_id(data_dir):
            raise ApiError(409, "SKILL_ALREADY_EXISTS", "该 Skill 编号已存在。", {"skill_id": skill_id})
        return _write_skill(path, skill_id, req)


def _custom_skill_path(data_dir: Path, skill_id: str) -> Path:
    entry = skill_files_by_id(data_dir).get(skill_id)
    if entry is None:
        raise ApiError(404, "SKILL_NOT_FOUND", "找不到指定 Skill。", {"skill_id": skill_id})
    path, skill = entry
    if skill.readonly:
        raise ApiError(403, "SKILL_READONLY", "内置 Skill 为只读。", {"skill_id": skill_id})
    return path


def update_skill(data_dir: Path, skill_id: str, req: SkillUpsertRequest) -> SkillItem:
    validate_id(skill_id, "skill_id")
    with lock_asset_directory(data_dir / CUSTOM_SKILLS_DIR):
        path = _custom_skill_path(data_dir, skill_id)
        if req.id is not None and req.id != skill_id:
            raise ApiError(400, "SKILL_ID_MISMATCH", "不能修改 Skill 编号。", {"skill_id": skill_id})
        return _write_skill(path, skill_id, req, update=True)


def delete_skill(data_dir: Path, skill_id: str) -> None:
    validate_id(skill_id, "skill_id")
    with lock_asset_directory(data_dir / CUSTOM_SKILLS_DIR):
        _custom_skill_path(data_dir, skill_id).unlink()


def list_presets(data_dir: Path) -> list[CoursePreset]:
    folder = data_dir / PRESETS_DIR
    with lock_asset_directory(folder):
        return list(_list_snapshots(folder, CoursePreset, "preset_id"))


def save_preset(data_dir: Path, preset: CoursePreset) -> CoursePreset:
    validate_id(preset.preset_id, "preset_id")
    folder = data_dir / PRESETS_DIR
    with lock_asset_directory(folder):
        _save_snapshot(folder / f"{preset.preset_id}.json", preset)
    return preset


def delete_preset(data_dir: Path, preset_id: str) -> None:
    validate_id(preset_id, "preset_id")
    folder = data_dir / PRESETS_DIR
    with lock_asset_directory(folder):
        _delete_snapshot(
            folder / f"{preset_id}.json",
            ApiError(404, "PRESET_NOT_FOUND", "找不到指定课程预设。", {"preset_id": preset_id}),
        )
