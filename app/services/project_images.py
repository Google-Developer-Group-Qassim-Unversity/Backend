"""Pictures of a project. What we store is always our own re-encoded copy, never the file that was uploaded."""

import io
import logging
from collections.abc import Iterable
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from app.config import config
from app.DB.schema import ProjectImages
from app.exceptions import ProjectRefused

logger = logging.getLogger(__name__)

MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000
LONG_SIDE = 2000


def key(image: ProjectImages) -> str:
    return f"projects/{image.project_id}/{image.id}.webp"


def url(image: ProjectImages) -> str:
    return f"{config.R2_PUBLIC_URL.rstrip('/')}/{key(image)}"


def to_webp(data: bytes) -> tuple[bytes, int, int]:
    """The picture as a WebP without its metadata (a phone photo carries where it was taken), and its size."""
    if len(data) > MAX_BYTES:
        raise ProjectRefused("image_too_large", "An image can be at most 8 MB", 413)
    try:
        # Only the formats named here are tried, whatever the file says it is.
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            if source.width * source.height > MAX_PIXELS:
                raise ProjectRefused("image_too_large", "The image has too many pixels", 413)
            image = ImageOps.exif_transpose(source)
            image = image.convert("RGBA" if image.has_transparency_data else "RGB")
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        raise ProjectRefused("image_invalid", "The file is not a JPEG, PNG or WebP image", 422) from error
    image.thumbnail((LONG_SIDE, LONG_SIDE))
    out = io.BytesIO()
    image.save(out, "WEBP", quality=84, method=4)
    return out.getvalue(), image.width, image.height


def store(client: Any, image: ProjectImages, body: bytes) -> None:
    client.put_object(
        Bucket=config.R2_BUCKET_NAME,
        Key=key(image),
        Body=body,
        ContentType="image/webp",
        CacheControl="public, max-age=31536000, immutable",
    )


def delete(client: Any, keys: Iterable[str]) -> None:
    """After the rows are gone. A file left behind costs little, so a failure is only logged."""
    for name in keys:
        try:
            client.delete_object(Bucket=config.R2_BUCKET_NAME, Key=name)
        except Exception:
            logger.exception("Could not delete the project image %s", name)
