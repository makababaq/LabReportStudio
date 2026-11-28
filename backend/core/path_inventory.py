"""Inspect and maintain only the local paths owned by LabReport Studio."""

import logging
import os
import platform
import stat
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .doc_com_engine import doc_native_status
from .doc_converter import _registered_com_engines
from .errors import ApiError
from .guide_parser import guide_cache_files, guide_cache_lock
from .paths import AppPaths, is_reparse_point
from .storage import read_settings
from .system_tools import find_office_editors, find_pandoc, find_soffice, find_xelatex


PathGroup = Literal["core", "assets", "cache"]
CacheTarget = Literal["guides_cache", "drafts_temp", "logs_old"]

_LOG = logging.getLogger(__name__)
_OLD_LOG_NAMES = tuple(f"app.log.{index}" for index in range(1, 4))


class LocalPathItem(BaseModel):
    key: str
    group: PathGroup
    label: str
    description: str
    abs_path: str
    exists: bool
    is_file: bool
    readonly: bool
    can_clear: bool
    size_bytes: int
    file_count: int


class ExternalToolPath(BaseModel):
    key: str
    label: str
    path: str | None = None
    ok: bool
    detail: str


class LocalPathSnapshot(BaseModel):
    items: list[LocalPathItem]
    external_tools: list[ExternalToolPath]
    default_output_dir: str


class CacheClearResult(LocalPathSnapshot):
    freed_bytes: int


@dataclass(frozen=True)
class _Entry:
    group: PathGroup
    label: str
    description: str
    path: Path
    is_file: bool = False
    readonly: bool = False


class _UnsafePath(OSError):
    """Managed storage may not cross a symbolic link or Windows reparse point."""


def _checked_info(path: Path) -> os.stat_result | None:
    for parent in reversed(path.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            return None
        if is_reparse_point(info) or not stat.S_ISDIR(info.st_mode):
            raise _UnsafePath(str(parent))
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if is_reparse_point(info):
        raise _UnsafePath(str(path))
    return info


def _directory_files(root: Path) -> Iterator[tuple[Path, os.stat_result]]:
    pending = [root]
    while pending:
        folder = pending.pop()
        try:
            info = _checked_info(folder)
            if info is None or not stat.S_ISDIR(info.st_mode):
                continue
            with os.scandir(folder) as children:
                for child in children:
                    try:
                        info = child.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_reparse_point(info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(Path(child.path))
                    elif stat.S_ISREG(info.st_mode):
                        yield Path(child.path), info
        except OSError:
            continue


def _selected_files(paths: Iterator[Path]) -> Iterator[tuple[Path, os.stat_result]]:
    for path in paths:
        try:
            info = _checked_info(path)
        except OSError:
            continue
        if info is not None and stat.S_ISREG(info.st_mode):
            yield path, info


def _entries(paths: AppPaths) -> dict[str, _Entry]:
    custom_output_dir = read_settings(paths.config_file).custom_output_dir
    return {
        "data_root": _Entry("core", "本地数据根目录", "应用的可写数据和运行文件。", paths.data_root),
        "config_file": _Entry("core", "配置文件", "保存模型、API 和导出设置。", paths.config_file, is_file=True),
        "outputs": _Entry("core", "成稿导出目录", "当前生效的报告导出位置。", paths.effective_output_dir(custom_output_dir)),
        "builtin_assets": _Entry("assets", "内置模版与写作规则", "随应用提供的原始资产。", paths.builtin_assets, readonly=True),
        "custom_templates": _Entry("assets", "自定义模版", "已导入的模版、槽位设置和预览。", paths.custom_templates),
        "custom_skills": _Entry("assets", "自定义写作规则", "自行创建的写作规则。", paths.custom_skills),
        "presets": _Entry("assets", "课程预设", "保存的课程配置。", paths.presets),
        "drafts": _Entry("cache", "草稿与素材", "报告草稿、上传的图片与代码。", paths.drafts),
        "drafts_temp": _Entry("cache", "草稿临时文件", "应用专用的草稿临时目录。", paths.drafts_temp),
        "guides": _Entry("cache", "指导书素材", "原始指导书和已生成的页面预览。", paths.guides),
        "guides_cache": _Entry("cache", "指导书页面缓存", "可重新生成的页面图片与提取文字。", paths.guides),
        "contexts": _Entry("cache", "参考资料", "已上传参考资料的解析结果。", paths.contexts),
        "logs": _Entry("cache", "运行日志", "当前日志及其轮转备份。", paths.logs),
        "logs_old": _Entry("cache", "旧轮转日志", "只包含轮转后的 app.log.1 至 app.log.3。", paths.logs),
    }


def _entry_files(key: str, entry: _Entry) -> Iterator[tuple[Path, os.stat_result]]:
    if key == "logs_old":
        yield from _selected_files(entry.path / name for name in _OLD_LOG_NAMES)
    elif key == "guides_cache":
        yield from _selected_files(guide_cache_files(entry.path))
    elif entry.is_file:
        yield from _selected_files(iter((entry.path,)))
    else:
        yield from _directory_files(entry.path)


def _inventory_item(key: str, entry: _Entry) -> LocalPathItem:
    try:
        info = _checked_info(entry.path)
    except OSError:
        info = None
    type_check = stat.S_ISREG if entry.is_file else stat.S_ISDIR
    exists = info is not None and type_check(info.st_mode)
    size_bytes, file_count = 0, 0
    if exists:
        for _, file_info in _entry_files(key, entry):
            size_bytes += file_info.st_size
            file_count += 1
    return LocalPathItem(
        key=key, group=entry.group, label=entry.label, description=entry.description, abs_path=str(entry.path),
        exists=exists, is_file=entry.is_file, readonly=entry.readonly,
        can_clear=key in {"drafts_temp", "guides_cache", "logs_old"}, size_bytes=size_bytes, file_count=file_count,
    )


def _tool_paths() -> list[ExternalToolPath]:
    tools = []
    for key, label, path in (
        ("xelatex", "XeLaTeX", find_xelatex()),
        ("soffice", "LibreOffice", find_soffice()),
        ("pandoc", "Pandoc", find_pandoc()),
    ):
        tools.append(ExternalToolPath(
            key=key, label=label, path=os.path.abspath(path) if path else None, ok=bool(path),
            detail=f"已检测到 {label}。" if path else f"未检测到 {label}。",
        ))
    native = doc_native_status()
    registered = _registered_com_engines()
    native_path = None
    if native.ok and registered:
        word, wps = find_office_editors()
        native_path = word if registered[0][0] == "Word.Application" else wps
    tools.append(ExternalToolPath(
        key="doc_native_com", label="Word / WPS COM", path=os.path.abspath(native_path) if native_path else None,
        ok=native.ok, detail=native.detail,
    ))
    return tools


def local_path_snapshot(paths: AppPaths) -> LocalPathSnapshot:
    return LocalPathSnapshot(
        items=[_inventory_item(key, entry) for key, entry in _entries(paths).items()],
        external_tools=_tool_paths(),
        default_output_dir=str(paths.outputs),
    )


def _launch_location(path: Path, is_file: bool) -> None:
    system = platform.system()
    streams = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if system == "Windows":
        if not is_file:
            os.startfile(str(path))
            return
        explorer = Path(os.environ.get("SystemRoot", "C:/Windows")) / "explorer.exe"
        subprocess.Popen([str(explorer), f"/select,{path}"], **streams)
    elif system == "Darwin":
        command = [
            "/usr/bin/open", *(("-R",) if is_file else ("-b", "com.apple.finder")), str(path),
        ]
        subprocess.run(command, timeout=8, check=True, **streams)
    else:
        command = ["xdg-open", str(path.parent if is_file else path)]
        process = subprocess.Popen(command, **streams)
        try:
            status = process.wait(timeout=0.4)
        except subprocess.TimeoutExpired:
            return
        if status:
            raise subprocess.CalledProcessError(status, command)


def open_path_key(paths: AppPaths, key: str) -> None:
    entry = _entries(paths).get(key)
    if entry is None:
        raise ApiError(422, "UNKNOWN_PATH_KEY", "只能打开路径清单中的位置。")
    try:
        info = _checked_info(entry.path)
        if info is None and not (entry.readonly or entry.is_file):
            entry.path.mkdir(parents=True, exist_ok=True)
            info = _checked_info(entry.path)
    except _UnsafePath:
        raise ApiError(403, "UNSAFE_LOCAL_PATH", "该位置经过链接或目录联接，无法安全打开。") from None
    except OSError:
        raise ApiError(422, "LOCAL_PATH_UNAVAILABLE", "无法访问或创建该位置，请检查路径和目录权限。") from None
    if info is None:
        raise ApiError(404, "LOCAL_PATH_NOT_FOUND", "找不到该位置。")
    expected = stat.S_ISREG if entry.is_file else stat.S_ISDIR
    if not expected(info.st_mode):
        raise ApiError(422, "INVALID_LOCAL_PATH_TYPE", "该位置的文件类型已变化。")
    try:
        _launch_location(entry.path, entry.is_file)
    except (OSError, subprocess.SubprocessError):
        raise ApiError(503, "LOCAL_PATH_OPEN_FAILED", "无法启动本机文件管理器。") from None


def _unlink_cache_file(path: Path, root: Path) -> int:
    if not path.is_relative_to(root) or path == root:
        return 0
    try:
        info = _checked_info(path)
        if info is None or not stat.S_ISREG(info.st_mode):
            return 0
        path.unlink()
    except OSError:
        # A running converter or log rotation may temporarily own the file.
        _LOG.info("Skipped a locked or unsafe local cache file")
        return 0
    return info.st_size if info.st_nlink <= 1 else 0


def _clear_draft_temp(root: Path) -> int:
    freed = 0
    parents = set()
    for path, _ in _directory_files(root):
        freed += _unlink_cache_file(path, root)
        parents.update(parent for parent in path.parents if parent.is_relative_to(root) and parent != root)
    for folder in sorted(parents, key=lambda path: len(path.parts), reverse=True):
        try:
            info = _checked_info(folder)
            if info is not None and stat.S_ISDIR(info.st_mode):
                folder.rmdir()
        except OSError:
            continue
    return freed


def clear_cache(paths: AppPaths, targets: list[CacheTarget]) -> CacheClearResult:
    roots = {"guides_cache": paths.guides, "drafts_temp": paths.drafts_temp, "logs_old": paths.logs}
    selected = tuple(dict.fromkeys(targets))
    for target in selected:
        try:
            info = _checked_info(roots[target])
        except OSError:
            raise ApiError(403, "UNSAFE_CACHE_PATH", "缓存位置经过链接、不可读或已更改，未执行清理。") from None
        if info is not None and not stat.S_ISDIR(info.st_mode):
            raise ApiError(422, "INVALID_CACHE_PATH", "缓存位置已不是目录，未执行清理。")

    freed_bytes = 0
    for target in selected:
        root = roots[target]
        if target == "guides_cache":
            with guide_cache_lock:
                freed_bytes += sum(_unlink_cache_file(path, root) for path in guide_cache_files(root))
        elif target == "drafts_temp":
            freed_bytes += _clear_draft_temp(root)
        else:
            freed_bytes += sum(_unlink_cache_file(root / name, root) for name in _OLD_LOG_NAMES)
    snapshot = local_path_snapshot(paths)
    return CacheClearResult(**snapshot.model_dump(), freed_bytes=freed_bytes)
