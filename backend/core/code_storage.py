"""Persist original source bytes and resolve canonical code assets for generation."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import UploadFile

from .errors import ApiError
from .paths import DRAFT_CODES_DIR
from .schemas import CodeAssetInput, UploadedCodeInfo
from .storage import validate_id

CODE_LANGUAGES = {
    ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".py": "python", ".m": "matlab",
    ".v": "verilog", ".sv": "systemverilog", ".asm": "assembly", ".java": "java", ".js": "javascript",
    ".ts": "typescript", ".sh": "bash", ".sql": "sql", ".txt": "text",
}
MAX_CODE_BYTES = 2 * 1024 * 1024
MAX_ASSET_COUNT = 20
MAX_COMBINED_CHARS = 8 * 1024 * 1024
MAX_EXCERPT_CHARS = 96_000


def _directory(data_dir: Path) -> Path:
    return data_dir / DRAFT_CODES_DIR


def _decode_source(raw: bytes, filename: str) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\0" not in text:
            return text
        break
    raise ApiError(400, "INVALID_CODE_ENCODING", "无法读取源码。请使用 UTF-8 或 GBK 文本文件。", {"filename": filename})


def _asset_count(size: int) -> None:
    if size > MAX_ASSET_COUNT:
        raise ApiError(413, "TOO_MANY_CODE_ASSETS", f"一次最多可提供 {MAX_ASSET_COUNT} 项源码素材。")


def _check_code_size(size: int, filename: str) -> None:
    if size > MAX_CODE_BYTES:
        raise ApiError(413, "CODE_TOO_LARGE", "单份源码不能超过 2 MiB。", {"filename": filename})


def save_uploaded_codes(data_dir: Path, files: list[UploadFile]) -> list[UploadedCodeInfo]:
    _asset_count(len(files))
    directory = _directory(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    results = []
    with TemporaryDirectory(prefix=".upload-", dir=directory) as temporary:
        working = Path(temporary)
        for file in files:
            filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
            language = CODE_LANGUAGES.get(Path(filename).suffix.lower())
            if language is None or not filename.isprintable() or len(filename) > 255:
                raise ApiError(400, "UNSUPPORTED_CODE_FILE", "此文件不是受支持的源码类型。", {"filename": filename})
            raw = file.file.read(MAX_CODE_BYTES + 1)
            _check_code_size(len(raw), filename)
            text = _decode_source(raw, filename)
            code_id = f"code_{uuid4().hex}"
            asset_dir = working / code_id
            asset_dir.mkdir()
            (asset_dir / "source.bin").write_bytes(raw)
            metadata = json.dumps({"filename": filename, "language": language}, ensure_ascii=False)
            (asset_dir / "metadata.json").write_text(metadata, encoding="utf-8")
            results.append(UploadedCodeInfo(
                code_id=code_id, filename=filename, language=language, line_count=len(text.splitlines()), raw_code=text,
            ))
        published = []
        try:
            for asset in results:
                destination = directory / asset.code_id
                (working / asset.code_id).rename(destination)
                published.append(destination)
        except OSError:
            for destination in published:
                (destination / "source.bin").unlink(missing_ok=True)
                (destination / "metadata.json").unlink(missing_ok=True)
                destination.rmdir()
            raise
    return results


def resolve_code_assets(data_dir: Path, assets: list[CodeAssetInput]) -> list[CodeAssetInput]:
    """Uploaded IDs always use the stored bytes. Other IDs are in-memory pasted sources."""
    _asset_count(len(assets))
    seen = set()
    resolved = []
    directory = _directory(data_dir)
    for asset in assets:
        validate_id(asset.code_id, "code_id")
        if asset.code_id in seen:
            raise ApiError(422, "DUPLICATE_CODE_ID", "源码编号不能重复。", {"code_id": asset.code_id})
        seen.add(asset.code_id)
        path = directory / asset.code_id
        source_path = path / "source.bin"
        metadata_path = path / "metadata.json"
        if path.is_symlink() or source_path.is_symlink() or metadata_path.is_symlink():
            raise ApiError(422, "INVALID_CODE_ASSET_PATH", "源码素材路径无效。", {"code_id": asset.code_id})
        if path.exists():
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                filename, language = metadata["filename"], metadata["language"]
                if not isinstance(filename, str) or not isinstance(language, str):
                    raise ValueError("Invalid source metadata")
                source = _decode_source(source_path.read_bytes(), filename)
                asset = asset.model_copy(update={"filename": filename, "language": language, "raw_code": source})
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ApiError(500, "CODE_ASSET_UNREADABLE", "无法读取已上传的源码。", {"code_id": asset.code_id}) from exc
        else:
            try:
                size = len(asset.raw_code.encode("utf-8"))
            except UnicodeEncodeError as error:
                raise ApiError(422, "INVALID_CODE_TEXT", "源码必须是有效的 Unicode 文本。", {"code_id": asset.code_id}) from error
            _check_code_size(size, asset.filename)
            if "\0" in asset.raw_code:
                raise ApiError(422, "INVALID_CODE_TEXT", "源码不得包含空字符。", {"code_id": asset.code_id})
        resolved.append(asset)
    if sum(len(asset.raw_code) for asset in resolved) > MAX_COMBINED_CHARS:
        raise ApiError(413, "CODE_ASSETS_TOO_LARGE", "源码素材总量超过可处理的上限。")
    if sum(len(asset.raw_code) for asset in resolved if asset.insert_mode == "excerpt") > MAX_EXCERPT_CHARS:
        raise ApiError(413, "CODE_EXCERPT_TOO_LARGE", "送往 AI 摘取的源码过长，请分批处理或选用原样直插。")
    return resolved
