"""Publish exports and resolve files in configured directories outside the public data tree."""

import json
import logging
import re
import shutil
import stat
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .errors import ApiError
from .paths import is_reparse_point
from .storage import atomic_write_bytes


EXPORT_FORMATS = ("pdf", "docx", "tex", "doc")
_EXPORT_ID = re.compile(r"export_[0-9a-f]{32}")
_FIGURE_PATH = re.compile(r"figures/img_[1-9][0-9]*\.jpg")
_INDEX_DIRECTORY = ".external-exports"
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExternalExport:
    root: Path
    export_id: str
    draft_id: str
    formats: tuple[str, ...]

    @property
    def folder(self) -> Path:
        return self.root / self.export_id

    @property
    def filenames(self) -> set[str]:
        return {f"report.{extension}" for extension in self.formats}


def _physical(path: Path, *, is_file: bool) -> bool:
    try:
        entry = path.lstat()
        kind = stat.S_ISREG if is_file else stat.S_ISDIR
        return kind(entry.st_mode) and not is_reparse_point(entry) and path.resolve(strict=True) == path
    except (OSError, RuntimeError, ValueError):
        return False


def require_output_root(path: Path) -> Path:
    if not _physical(path, is_file=False):
        raise ApiError(422, "OUTPUT_DIRECTORY_UNAVAILABLE", "成稿目录不存在、已被移动或是链接，请在设置中重新选择。")
    return path


def _index_folder(managed_outputs: Path) -> Path:
    return managed_outputs / _INDEX_DIRECTORY


def _load_entry(managed_outputs: Path, export_id: str) -> ExternalExport | None:
    if not _EXPORT_ID.fullmatch(export_id):
        return None
    index = _index_folder(managed_outputs) / f"{export_id}.json"
    if not _physical(index, is_file=True):
        return None
    try:
        document = json.loads(index.read_bytes())
        root_text, draft_id, formats = document["root"], document["draft_id"], document["formats"]
        if not isinstance(root_text, str) or not isinstance(draft_id, str) or not isinstance(formats, list):
            return None
        root = Path(root_text)
        if (not root.is_absolute() or root == Path(root.anchor) or root.as_posix().startswith("//")
                or not _physical(root, is_file=False)):
            return None
        if not formats or any(not isinstance(item, str) or item not in EXPORT_FORMATS for item in formats):
            return None
        return ExternalExport(root, export_id, draft_id, tuple(formats))
    except (OSError, ValueError, TypeError, KeyError):
        _LOGGER.warning("跳过无法读取的外部成稿索引 %s", export_id)
        return None


def publish_staged_export(
    managed_outputs: Path, destination_root: Path, staging: Path, formats: list[str], draft_id: str,
) -> tuple[Path, bool]:
    """Commit the rendered directory on the destination volume and keep its file-only registry."""
    require_output_root(managed_outputs)
    if destination_root != managed_outputs:
        require_output_root(destination_root)

    export_id = f"export_{uuid4().hex}"
    destination = destination_root / export_id
    external = destination_root != managed_outputs
    metadata = {"draft_id": draft_id, "formats": formats}
    index = None
    registered = False
    try:
        atomic_write_bytes(staging / ".export.json", json.dumps(metadata, ensure_ascii=False).encode("utf-8"))
        if not external:
            staging.replace(destination)
        else:
            index_dir = _index_folder(managed_outputs)
            index_dir.mkdir(exist_ok=True)
            if not _physical(index_dir, is_file=False):
                raise ApiError(422, "INVALID_EXPORT_INDEX", "外部导出的索引目录无效。")
            index = index_dir / f"{export_id}.json"
            with TemporaryDirectory(prefix=".labreport-export-", dir=destination_root) as temporary:
                candidate = Path(temporary) / export_id
                shutil.copytree(staging, candidate, symlinks=True)
                record = {**metadata, "root": str(destination_root)}
                atomic_write_bytes(index, json.dumps(record, ensure_ascii=False).encode("utf-8"))
                registered = True
                candidate.replace(destination)
    except OSError as error:
        if registered and index is not None and not destination.exists():
            with suppress(OSError):
                index.unlink(missing_ok=True)
        _LOGGER.warning("无法发布导出目录 %s (%s)", destination, type(error).__name__)
        raise ApiError(422, "OUTPUT_DIRECTORY_UNWRITABLE", "无法将成稿写入导出目录，请检查目录权限和剩余空间。") from error
    return destination, external


def external_download_path(managed_outputs: Path, export_id: str, asset: str) -> Path:
    entry = _load_entry(managed_outputs, export_id)
    if entry is not None and (asset in entry.filenames or ("tex" in entry.formats and _FIGURE_PATH.fullmatch(asset))):
        target = entry.folder.joinpath(*asset.split("/"))
        if _physical(target, is_file=True):
            return target
    raise ApiError(404, "OUTPUT_NOT_FOUND", "找不到对应的导出文件。")


def external_export_target(managed_outputs: Path, requested: Path) -> Path | None:
    export_id = requested.name if _EXPORT_ID.fullmatch(requested.name) else requested.parent.name
    entry = _load_entry(managed_outputs, export_id)
    if entry is None:
        return None
    if requested == entry.folder and _physical(entry.folder, is_file=False):
        return entry.folder
    if requested.parent == entry.folder and requested.name in entry.filenames and _physical(requested, is_file=True):
        return requested
    return None


def external_export_formats(managed_outputs: Path):
    folder = _index_folder(managed_outputs)
    if not _physical(folder, is_file=False):
        return
    for index in folder.glob("export_*.json"):
        entry = _load_entry(managed_outputs, index.stem)
        if entry is not None:
            formats = tuple(extension for extension in entry.formats
                            if _physical(entry.folder / f"report.{extension}", is_file=True))
            if formats:
                yield entry.draft_id, formats
