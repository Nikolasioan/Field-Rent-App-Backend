"""Image storage.

Uploaded images are never stored as-is: they are decoded with Pillow, size-limited, stripped of all
metadata (EXIF GPS etc.) and re-encoded as WebP under a random name. That neutralises polyglot files,
oversized "decompression bombs" and path tricks in client-supplied filenames.

LocalStorage writes under MEDIA_ROOT; swapping in an S3/GCS implementation only requires another
class with the same interface.
"""

import io
import secrets
from pathlib import Path
from typing import Protocol

import anyio
from fastapi import UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.config import get_settings
from app.core.errors import ValidationFailed

ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "MPO"}
MAX_PIXELS = 40_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class Storage(Protocol):
    async def save(self, data: bytes, folder: str, extension: str) -> str: ...
    async def delete(self, path: str) -> None: ...
    def url(self, path: str) -> str: ...


class LocalStorage:
    def __init__(self, root: str, base_url: str):
        self.root = Path(root).resolve()
        self.base_url = base_url.rstrip("/")

    def _resolve(self, path: str) -> Path:
        target = (self.root / path).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("Path escapes media root")
        return target

    async def save(self, data: bytes, folder: str, extension: str) -> str:
        relative = f"{folder}/{secrets.token_urlsafe(16)}.{extension}"
        target = self._resolve(relative)

        def _write() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        await anyio.to_thread.run_sync(_write)
        return relative

    async def delete(self, path: str) -> None:
        target = self._resolve(path)
        await anyio.to_thread.run_sync(lambda: target.unlink(missing_ok=True))

    def url(self, path: str) -> str:
        return f"{self.base_url}/{path}"


_storage: Storage | None = None


def get_storage() -> Storage:
    global _storage
    if _storage is None:
        settings = get_settings()
        _storage = LocalStorage(settings.media_root, settings.public_base_url + settings.media_url_path)
    return _storage


def media_url(path: str | None) -> str | None:
    return get_storage().url(path) if path else None


def _process_image(raw: bytes, max_side: int) -> bytes:
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if img.format not in ALLOWED_FORMATS:
                raise ValidationFailed("Unsupported image format. Use JPEG, PNG or WebP.", code="invalid_image")
            img.load()
            image: Image.Image = ImageOps.exif_transpose(img)  # honour orientation, then drop EXIF
            image = image.convert("RGBA" if image.mode in ("RGBA", "LA", "P") else "RGB")
            image.thumbnail((max_side, max_side))
            out = io.BytesIO()
            image.save(out, format="WEBP", quality=85, method=4)
            return out.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValidationFailed("The file is not a valid image", code="invalid_image") from exc


async def save_image(upload: UploadFile, folder: str, *, max_side: int = 1600) -> str:
    settings = get_settings()
    raw = await upload.read(settings.max_upload_bytes + 1)
    if len(raw) > settings.max_upload_bytes:
        raise ValidationFailed("Image is too large (max 8 MB)", code="image_too_large")
    if not raw:
        raise ValidationFailed("Empty file", code="invalid_image")
    processed = await anyio.to_thread.run_sync(_process_image, raw, max_side)
    return await get_storage().save(processed, folder, "webp")


async def delete_image(path: str | None) -> None:
    if path:
        await get_storage().delete(path)
