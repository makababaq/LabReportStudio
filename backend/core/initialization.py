import argparse
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from .catalog import list_templates, template_source_file
from .errors import ApiError
from .paths import AppPaths, BUILTIN_SKILLS_DIR, BUILTIN_TEMPLATES_DIR, ensure_directories, resolve_data_root
from .storage import atomic_write_bytes
from .template_cache import PREVIEW_FILENAME, template_preview_directory, write_preview_state


BUILTIN_SOURCE = AppPaths.resolve().builtin_assets
INITIALIZATION_LOCK = Lock()
_LOGGER = logging.getLogger(__name__)
_WORD_SLOT_MIGRATION = ".word-slot-hierarchy-v17"


def _sync_asset(source: Path, destination: Path) -> None:
    content = source.read_bytes()
    if destination.is_file() and destination.read_bytes() == content:
        return
    try:
        atomic_write_bytes(destination, content)
    except PermissionError:
        # Windows may briefly lock a new file while a concurrent startup reads it.
        if not destination.is_file() or destination.read_bytes() != content:
            raise


def initialize_data(data_dir: Path | AppPaths) -> None:
    """Create the local data structure and sync the shipped read-only assets."""
    paths = data_dir if isinstance(data_dir, AppPaths) else AppPaths.resolve(data_dir)
    data_dir = paths.data_root
    with INITIALIZATION_LOCK:
        ensure_directories(paths)
        for folder, bundle in ((BUILTIN_SKILLS_DIR, paths.bundled_skills), (BUILTIN_TEMPLATES_DIR, paths.bundled_templates)):
            for source in sorted(bundle.iterdir()):
                if source.is_file():
                    _sync_asset(source, data_dir / folder / source.name)
        _upgrade_word_slot_layouts(data_dir)
        _initialize_template_previews(data_dir, paths.bundled_previews)


def _upgrade_word_slot_layouts(data_dir: Path) -> None:
    candidates = [item for item in list_templates(data_dir) if not item.readonly and item.mode == "template_slots"
                  and item.engine in {"doc_native", "docx"}]
    if not candidates:
        return
    from .template_management import migrate_word_slot_schema

    for template in candidates:
        folder = template_preview_directory(data_dir, template)
        marker = folder / _WORD_SLOT_MIGRATION
        if marker.is_file():
            continue
        try:
            if migrate_word_slot_schema(data_dir, template.id):
                atomic_write_bytes(marker, b"1")
        except (ApiError, OSError) as error:
            _LOGGER.info("Word template %s slot upgrade pending (%s)", template.id, type(error).__name__)


def _initialize_template_previews(data_dir: Path, bundled_previews: Path) -> None:
    for template in list_templates(data_dir):
        source = template_source_file(data_dir, template)
        folder = template_preview_directory(data_dir, template)
        preview = folder / PREVIEW_FILENAME
        ready = bundled_previews / f"{template.id}.pdf"
        try:
            mtime = source.stat().st_mtime
            if template.preview_url and (not template.readonly or template.synced_mtime == mtime):
                continue
            if not template.readonly and template.synced_mtime and template.synced_mtime != mtime:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            if template.readonly and ready.is_file():
                _sync_asset(ready, preview)
            else:
                from .template_previewer import generate_template_preview

                with TemporaryDirectory(prefix=".init-preview-", dir=folder) as stage:
                    candidate = Path(stage) / PREVIEW_FILENAME
                    error = generate_template_preview(data_dir, template, candidate)
                    if error is not None or not candidate.is_file():
                        _LOGGER.warning("Builtin template %s PDF preview unavailable", template.id)
                        continue
                    candidate.replace(preview)
            write_preview_state(folder, mtime)
        except (ApiError, OSError) as error:
            _LOGGER.info("Builtin template %s PDF preview unavailable (%s)", template.id, error)


def main() -> None:
    parser = argparse.ArgumentParser(description="初始化 LabReport Studio 本地数据和内置资产")
    parser.add_argument("--data-dir", type=Path, default=resolve_data_root())
    args = parser.parse_args()
    initialize_data(args.data_dir.resolve())


if __name__ == "__main__":
    main()
