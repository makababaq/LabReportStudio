"""Storage and versioned URLs for generated template previews."""

import json
import math
from pathlib import Path

from .schemas import TemplateItem
from .paths import BUILTIN_TEMPLATES_DIR, CUSTOM_TEMPLATES_DIR
from .storage import atomic_write_bytes


PREVIEW_FILENAME = "preview.pdf"
PREVIEW_STATE = ".preview-state.json"


def template_preview_directory(data_dir: Path, template: TemplateItem) -> Path:
    return data_dir / (BUILTIN_TEMPLATES_DIR if template.readonly else CUSTOM_TEMPLATES_DIR) / template.id


def read_preview_mtime(folder: Path) -> float:
    try:
        state = folder / PREVIEW_STATE
        if state.is_symlink():
            return 0.0
        mtime = float(json.loads(state.read_bytes())["synced_mtime"])
        return mtime if math.isfinite(mtime) and mtime > 0 else 0.0
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return 0.0


def write_preview_state(folder: Path, mtime: float) -> None:
    atomic_write_bytes(folder / PREVIEW_STATE, json.dumps({"synced_mtime": mtime}, allow_nan=False).encode("utf-8"))


def preview_url(template: TemplateItem, mtime: float) -> str:
    collection = "builtin" if template.readonly else "custom"
    return f"/static/templates/{collection}/{template.id}/{PREVIEW_FILENAME}?v={mtime}"


def with_template_preview(data_dir: Path, template: TemplateItem) -> TemplateItem:
    folder = template_preview_directory(data_dir, template)
    preview = folder / PREVIEW_FILENAME
    mtime = read_preview_mtime(folder)
    ready = mtime > 0 and preview.is_file() and not preview.is_symlink()
    thumb = template.thumbnail_url
    if not thumb and not template.readonly and (folder / "preview.png").is_file():
        thumb = f"/static/templates/custom/{template.id}/preview.png"
    return template.model_copy(update={
        "synced_mtime": mtime,
        "preview_url": preview_url(template, mtime) if ready else "",
        "thumbnail_url": thumb,
    })
