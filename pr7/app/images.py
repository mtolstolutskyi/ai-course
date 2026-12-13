import io
import os
from dataclasses import dataclass

from dotenv import load_dotenv
from PIL import Image, ImageOps, UnidentifiedImageError

load_dotenv()

UPLOAD_MAX_BYTES = int(float(os.getenv("UPLOAD_MAX_MB", "10")) * 1024 * 1024)
IMAGE_MAX_SIDE = int(os.getenv("IMAGE_MAX_SIDE", "1600"))
IMAGE_MIN_SIDE = int(os.getenv("IMAGE_MIN_SIDE", "300"))
IMAGE_FORMAT = os.getenv("IMAGE_FORMAT", "JPEG").upper()
JPEG_QUALITY = 90
MAX_PIXELS = 40_000_000


class ImageError(Exception):
    status = 400

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.message = message
        if status:
            self.status = status


@dataclass
class PreparedImage:
    data: bytes
    mime: str
    original: dict
    sent: dict


def prepare(content: bytes) -> PreparedImage:
    if not content:
        raise ImageError("Файл порожній.")
    if len(content) > UPLOAD_MAX_BYTES:
        raise ImageError(f"Файл завеликий: більше {UPLOAD_MAX_BYTES // (1024 * 1024)} МБ.", 413)
    try:
        probe = Image.open(io.BytesIO(content))
        probe.verify()
        img = Image.open(io.BytesIO(content))
        if img.width * img.height > MAX_PIXELS:
            raise ImageError("Зображення має забагато пікселів.", 413)
        img.load()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError):
        raise ImageError("Це не зображення або файл пошкоджено. Підтримуються PNG, JPEG, WEBP.", 415)

    original = {"width": img.width, "height": img.height, "bytes": len(content), "format": img.format}
    img = ImageOps.exif_transpose(img)
    if max(img.size) < IMAGE_MIN_SIDE:
        raise ImageError(
            f"Знімок замалий ({img.width}x{img.height}), цифри на ньому не прочитати. Перезніміть документ ближче.",
            422,
        )
    img = img.convert("RGB")
    img.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE), Image.Resampling.LANCZOS)

    out = io.BytesIO()
    if IMAGE_FORMAT == "PNG":
        img.save(out, "PNG", optimize=True)
        mime = "image/png"
    else:
        img.save(out, "JPEG", quality=JPEG_QUALITY)
        mime = "image/jpeg"
    data = out.getvalue()
    sent = {"width": img.width, "height": img.height, "bytes": len(data), "format": mime}
    return PreparedImage(data=data, mime=mime, original=original, sent=sent)
