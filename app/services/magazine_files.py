"""Turn an uploaded magazine PDF into page images the Website can flip through.

The request only checks the PDF and records it. `process` then runs after the
response: it stores the PDF, renders every page and counts them off in
`magazine_files.pages_ready`, which is the progress Admin shows.
"""

import io
import logging
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pypdfium2 as pdfium
from PIL import Image

from app.config import config
from app.DB import magazines as magazines_queries
from app.DB.main import db_session
from app.DB.schema import MagazineDirection, MagazineFiles, MagazineFileStatus
from app.exceptions import MagazineFileRejected
from app.services import magazine_direction

logger = logging.getLogger(__name__)

MAX_FILE_SIZE_BYTES = 100 * 1024 * 1024  # 100 MB, half of what the proxy in front of us accepts
MAX_PAGES = 300
# An A4 page comes out 1600 px wide: sharp when zoomed in on a phone, around 150 KB.
PAGE_LONG_SIDE = 2264
THUMB_LONG_SIDE = 480
PAGE_QUALITY = 82

# PDFium is not thread-safe, and uploads run on different threads. Held for one
# page at a time, so a long magazine does not hold up the next upload's check.
_pdfium_lock = threading.Lock()


def _file_url(file: MagazineFiles, name: str) -> str:
    return f"{file.base_url}/{name}"


def pdf_url(file: MagazineFiles) -> str:
    return _file_url(file, "magazine.pdf")


def page_url(file: MagazineFiles, page: int) -> str:
    return _file_url(file, f"page-{page:03d}.webp")


def thumb_url(file: MagazineFiles, page: int) -> str:
    return _file_url(file, f"thumb-{page:03d}.webp")


def base_url(file_id: str) -> str:
    return f"{config.R2_PUBLIC_URL.rstrip('/')}/magazines/{file_id}"


def _scaled(width: float, height: float, long_side: int) -> float:
    return long_side / max(width, height)


def inspect(path: Path) -> tuple[int, int, int]:
    """Page count, and the first page's image size. Refuses a file that is not a usable PDF."""
    with _pdfium_lock:
        try:
            document = pdfium.PdfDocument(path)
        except pdfium.PdfiumError as error:
            if error.err_code == pdfium.raw.FPDF_ERR_PASSWORD:
                raise MagazineFileRejected("pdf_locked", "The PDF is protected with a password") from error
            raise MagazineFileRejected("not_a_pdf", "The file is not a PDF, or it is damaged") from error
        try:
            pages = len(document)
            if pages == 0:
                raise MagazineFileRejected("not_a_pdf", "The PDF has no pages")
            if pages > MAX_PAGES:
                raise MagazineFileRejected("too_many_pages", f"A magazine can have at most {MAX_PAGES} pages")
            width, height = document.get_page_size(0)
        finally:
            document.close()
    scale = _scaled(width, height, PAGE_LONG_SIDE)
    return pages, max(1, round(width * scale)), max(1, round(height * scale))


def _render_page(document: pdfium.PdfDocument, index: int) -> tuple[Image.Image, str]:
    """The page as a picture, and its text."""
    with _pdfium_lock:
        page = document[index]
        try:
            # The parameter is annotated int, but documented and used as a float.
            bitmap = page.render(scale=_scaled(*page.get_size(), PAGE_LONG_SIDE))  # pyright: ignore[reportArgumentType]
            # Copied out of PDFium's own memory, which goes away with the bitmap.
            image = bitmap.to_pil().convert("RGB")
            bitmap.close()
            textpage = page.get_textpage()
            text = textpage.get_text_range()
            textpage.close()
            return image, text
        finally:
            page.close()


def _webp(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "WEBP", quality=PAGE_QUALITY, method=4)
    return out.getvalue()


def _content_disposition(file_name: str) -> str:
    """Download under the name it was uploaded with, instead of opening in the browser."""
    return f"attachment; filename=\"magazine.pdf\"; filename*=UTF-8''{quote(file_name, safe='')}"


def _store(client: Any, file_id: str, name: str, body: Any, content_type: str, **extra: str) -> None:
    client.put_object(
        Bucket=config.R2_BUCKET_NAME,
        Key=f"magazines/{file_id}/{name}",
        Body=body,
        ContentType=content_type,
        CacheControl="public, max-age=31536000, immutable",
        **extra,
    )


def _render_and_store(client: Any, file_id: str, file_name: str, path: Path) -> MagazineDirection:
    """Store everything, and say which way the pages turn."""
    with path.open("rb") as pdf:
        _store(
            client, file_id, "magazine.pdf", pdf, "application/pdf", ContentDisposition=_content_disposition(file_name)
        )

    with _pdfium_lock:
        document = pdfium.PdfDocument(path)
        pages = len(document)
    edges: list[magazine_direction.Edges] = []
    text = ""
    try:
        for number in range(1, pages + 1):
            image, page_text = _render_page(document, number - 1)
            _store(client, file_id, f"page-{number:03d}.webp", _webp(image), "image/webp")
            image.thumbnail((THUMB_LONG_SIDE, THUMB_LONG_SIDE))
            edges.append(magazine_direction.edges(image))
            text += page_text
            _store(client, file_id, f"thumb-{number:03d}.webp", _webp(image), "image/webp")
            _record(file_id, pages_ready=number)
    finally:
        with _pdfium_lock:
            document.close()
    return magazine_direction.detect(edges, text)


def _record(
    file_id: str,
    *,
    pages_ready: int | None = None,
    status: MagazineFileStatus | None = None,
    direction: MagazineDirection | None = None,
) -> None:
    with db_session() as session:
        file = magazines_queries.get_file(session, file_id)
        if file is None:
            return
        if pages_ready is not None:
            file.pages_ready = pages_ready
        if status is not None:
            file.status = status
        if direction is not None:
            file.direction = direction
        session.commit()


def process(client: Any, file_id: str, file_name: str, path: Path) -> None:
    """Background task: store the PDF and its pages. Removes the temporary copy at ``path``."""
    try:
        direction = _render_and_store(client, file_id, file_name, path)
        _record(file_id, status=MagazineFileStatus.READY, direction=direction)
    except Exception:
        logger.exception("Magazine file %s could not be processed", file_id)
        _record(file_id, status=MagazineFileStatus.FAILED)
    finally:
        path.unlink(missing_ok=True)
