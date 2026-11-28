from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import UploadFile
from PIL import Image, UnidentifiedImageError

from .errors import ApiError
from .paths import DRAFT_UPLOADS_DIR
from .schemas import ImageInputRef, UploadedImageInfo
from .storage import validate_id

FORMATS = {"JPEG": ".jpg", "PNG": ".png", "GIF": ".gif", "WEBP": ".webp", "BMP": ".bmp", "TIFF": ".tiff"}
MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000


def upload_directory(data_dir: Path) -> Path:
    return data_dir / DRAFT_UPLOADS_DIR


def save_uploaded_images(data_dir: Path, files: list[UploadFile]) -> list[UploadedImageInfo]:
    uploads = upload_directory(data_dir)
    images = []
    with TemporaryDirectory(prefix=".upload-", dir=uploads) as working:
        working_dir = Path(working)
        for file in files:
            filename = (file.filename or "image").replace("\\", "/").rsplit("/", 1)[-1]
            raw = file.file.read(MAX_IMAGE_BYTES + 1)
            if len(raw) > MAX_IMAGE_BYTES:
                raise ApiError(413, "IMAGE_TOO_LARGE", "单张图片大小不能超过 32 MiB。", {"filename": filename})
            try:
                with Image.open(BytesIO(raw), formats=list(FORMATS)) as image:
                    width, height = image.size
                    if width * height > MAX_IMAGE_PIXELS:
                        raise Image.DecompressionBombError("Image exceeds application pixel limit")
                    suffix = FORMATS[image.format]
                    image.load()
                    image_id = "img_" + uuid4().hex[:12]
                    source = working_dir / f"{image_id}{suffix}"
                    source.write_bytes(raw)
                    preview = source
                    if image.format == "TIFF":
                        preview = working_dir / f"{image_id}_preview.png"
                        image.thumbnail((1600, 1600))
                        image.convert("RGB").save(preview)
            except Image.DecompressionBombError as error:
                raise ApiError(413, "IMAGE_TOO_LARGE", "单张图片不能超过 4000 万像素。", {"filename": filename}) from error
            except (UnidentifiedImageError, OSError, ValueError) as error:
                raise ApiError(400, "INVALID_IMAGE", "请上传可读取的 JPEG、PNG、GIF、WebP、BMP 或 TIFF 图片。", {"filename": filename}) from error

            images.append(UploadedImageInfo(
                img_id=image_id,
                filename=filename,
                file_path=f"data/drafts/uploads/{source.name}",
                preview_url=f"/static/drafts/uploads/{preview.name}",
                width=width,
                height=height,
            ))

        published = []
        try:
            for source in working_dir.iterdir():
                target = uploads / source.name
                source.replace(target)
                published.append(target)
        except OSError:
            for target in published:
                target.unlink(missing_ok=True)
            raise
    return images


def find_uploaded_image(data_dir: Path, img_id: str) -> Path:
    validate_id(img_id, "img_id")
    uploads = upload_directory(data_dir)
    for suffix in FORMATS.values():
        candidate = uploads / (img_id + suffix)
        if candidate.is_file() and candidate.resolve().parent == uploads.resolve():
            return candidate
    raise ApiError(404, "IMAGE_NOT_FOUND", "找不到实验图片，请重新上传。", {"img_id": img_id})


def resolve_image_input(data_dir: Path, image: ImageInputRef) -> Path:
    requested = image.file_path.replace("\\", "/")
    validate_id(image.img_id, "img_id")
    relative_prefix = f"data/drafts/uploads/{image.img_id}"
    absolute_prefix = (upload_directory(data_dir) / image.img_id).as_posix()
    if requested not in {prefix + suffix for prefix in (relative_prefix, absolute_prefix) for suffix in FORMATS.values()}:
        raise ApiError(400, "INVALID_IMAGE_PATH", "图片路径必须来自该图片的上传响应。", {"img_id": image.img_id})
    local_path = find_uploaded_image(data_dir, image.img_id)
    if requested.rsplit("/", 1)[-1] != local_path.name:
        raise ApiError(400, "INVALID_IMAGE_PATH", "图片路径与已上传文件不一致。", {"img_id": image.img_id})
    return local_path
