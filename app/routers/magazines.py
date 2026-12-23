"""Magazines public read and admin management routes (GDG-23)."""

import os
import re
import shutil
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile, status
from pydantic import Field, field_validator, model_validator

from app.clients import R2Client
from app.DB import magazines as magazines_queries
from app.DB.schema import MagazineDirection, Magazines, MagazineFiles, MagazineFileStatus, new_id
from app.dependencies import DB
from app.exceptions import MagazineFileRejected
from app.helpers import CurrentMember
from app.routers.models import BaseClassModel
from app.routers.responses import MessageResponse
from app.services import magazine_files
from app.services.permissions.catalogue import Perm
from app.services.permissions.dependencies import CurrentAccess
from app.services.permissions.guards import Require

router = APIRouter(prefix="/magazines", tags=["Magazines"])

SLUG_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"


def _slugify(title: str, publish_date: date) -> str:
    """The magazine's address on the website, from its title when that is in English.

    An Arabic title keeps only scraps such as "2026" or "pdf", so its month names it instead.
    """
    ascii_part = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:100].strip("-")
    if title.isascii() and ascii_part:
        return ascii_part
    return f"magazine-{publish_date:%Y-%m}"


class MagazineFileResponse(BaseClassModel):
    """An uploaded PDF and its pages. ``page_images`` and ``thumbnails`` list the pages that are ready so far."""

    id: str
    file_name: str
    status: Literal["processing", "ready", "failed"]
    page_count: int
    pages_ready: int
    page_width: int
    page_height: int
    direction: MagazineDirection
    pdf_url: str
    page_images: list[str]
    thumbnails: list[str]


class MagazineResponse(BaseClassModel):
    id: str
    slug: str
    title: str
    description: str
    pdf_url: str
    download_url: str | None = None
    cover_image: str
    publish_date: date
    pages: int
    is_hidden: bool
    # Null for a magazine that lives on an outside link: show `pdf_url` instead.
    file: MagazineFileResponse | None = None
    cover_page: int | None = None
    created_by: int | None = None
    created_at: datetime
    updated_at: datetime


class CreateMagazineRequest(BaseClassModel):
    """Either ``file_id``, an uploaded PDF that fills in the rest, or the links and page count by hand."""

    file_id: str | None = Field(default=None, min_length=1, max_length=36)
    cover_page: int | None = Field(default=None, ge=1)
    # Which way an uploaded magazine's pages turn. Worked out from the PDF when left out.
    direction: MagazineDirection | None = None
    slug: str | None = Field(default=None, min_length=1, max_length=120, pattern=SLUG_PATTERN)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    pdf_url: str | None = Field(default=None, min_length=1, max_length=500)
    download_url: str | None = Field(default=None, max_length=500)
    cover_image: str | None = Field(default=None, min_length=1, max_length=500)
    publish_date: date
    pages: int | None = Field(default=None, ge=1, le=5000)
    is_hidden: bool = False

    @field_validator("pdf_url")
    @classmethod
    def _validate_pdf_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped.startswith(("https://", "http://")):
            raise ValueError("pdf_url must start with http:// or https://")
        return stripped

    @field_validator("download_url")
    @classmethod
    def _validate_download_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        if not stripped.startswith(("https://", "http://")):
            raise ValueError("download_url must start with http:// or https://")
        return stripped

    @field_validator("cover_image")
    @classmethod
    def _validate_cover_image(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped.startswith(("https://", "http://", "/")):
            raise ValueError("cover_image must start with http://, https://, or /")
        return stripped

    @field_validator("title")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be empty")
        return stripped

    @model_validator(mode="after")
    def _file_or_links(self) -> "CreateMagazineRequest":
        links = (self.pdf_url, self.cover_image, self.pages)
        if self.file_id is not None:
            if any(value is not None for value in (*links, self.download_url)):
                raise ValueError("send either file_id, or pdf_url with cover_image and pages")
        elif any(value is None for value in links):
            raise ValueError("pdf_url, cover_image and pages are required without file_id")
        elif self.cover_page is not None or self.direction is not None:
            raise ValueError("cover_page and direction need file_id")
        return self


class UpdateMagazineRequest(BaseClassModel):
    file_id: str | None = Field(default=None, min_length=1, max_length=36)
    cover_page: int | None = Field(default=None, ge=1)
    direction: MagazineDirection | None = None
    slug: str | None = Field(default=None, min_length=1, max_length=120, pattern=SLUG_PATTERN)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    pdf_url: str | None = Field(default=None, min_length=1, max_length=500)
    download_url: str | None = Field(default=None, max_length=500)
    cover_image: str | None = Field(default=None, min_length=1, max_length=500)
    publish_date: date | None = None
    pages: int | None = Field(default=None, ge=1, le=5000)
    is_hidden: bool | None = None

    @field_validator("pdf_url")
    @classmethod
    def _validate_optional_pdf_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped.startswith(("https://", "http://")):
            raise ValueError("pdf_url must start with http:// or https://")
        return stripped

    @field_validator("download_url")
    @classmethod
    def _validate_optional_download_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            return None
        if not stripped.startswith(("https://", "http://")):
            raise ValueError("download_url must start with http:// or https://")
        return stripped

    @field_validator("cover_image")
    @classmethod
    def _validate_optional_cover_image(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped.startswith(("https://", "http://", "/")):
            raise ValueError("cover_image must start with http://, https://, or /")
        return stripped

    @field_validator("title")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be empty")
        return stripped


def _serialize_file(file: MagazineFiles, *, stalled: bool = False) -> MagazineFileResponse:
    ready = range(1, file.pages_ready + 1)
    return MagazineFileResponse(
        id=file.id,
        file_name=file.file_name,
        status="failed" if stalled else file.status.value,
        page_count=file.page_count,
        pages_ready=file.pages_ready,
        page_width=file.page_width,
        page_height=file.page_height,
        direction=file.direction,
        pdf_url=magazine_files.pdf_url(file),
        page_images=[magazine_files.page_url(file, page) for page in ready],
        thumbnails=[magazine_files.thumb_url(file, page) for page in ready],
    )


def _ready_file(session: DB, file_id: str) -> MagazineFiles:
    file = magazines_queries.get_file(session, file_id)
    if file is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Magazine file not found")
    if file.status != MagazineFileStatus.READY:
        raise MagazineFileRejected("file_not_ready", "The PDF's pages are not ready yet", status.HTTP_409_CONFLICT)
    return file


def _cover_url(file: MagazineFiles, cover_page: int) -> str:
    if cover_page > file.page_count:
        raise MagazineFileRejected("no_such_page", f"The magazine has {file.page_count} pages")
    return magazine_files.page_url(file, cover_page)


def _serialize(magazine: Magazines) -> MagazineResponse:
    return MagazineResponse(
        id=magazine.id,
        slug=magazine.slug,
        title=magazine.title,
        description=magazine.description or "",
        pdf_url=magazine.pdf_url,
        download_url=magazine.download_url,
        cover_image=magazine.cover_image,
        publish_date=magazine.publish_date,
        pages=magazine.pages,
        is_hidden=bool(magazine.is_hidden),
        file=_serialize_file(magazine.file) if magazine.file else None,
        cover_page=magazine.cover_page,
        created_by=magazine.created_by,
        created_at=magazine.created_at,
        updated_at=magazine.updated_at,
    )


@router.get("", status_code=status.HTTP_200_OK, response_model=list[MagazineResponse])
def list_magazines(session: DB, access: CurrentAccess, include_hidden: Annotated[bool, Query()] = False):
    if include_hidden and not access.can(Perm.MAGAZINES_MANAGE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Permission required to view hidden magazines"
        )
    rows = magazines_queries.list_magazines(session, include_hidden=include_hidden)
    return [_serialize(row) for row in rows]


@router.get("/{identifier}", status_code=status.HTTP_200_OK, response_model=MagazineResponse)
def get_magazine(identifier: str, session: DB, access: CurrentAccess):
    magazine = magazines_queries.get_magazine_by_id_or_slug(session, identifier)
    if magazine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Magazine not found")
    if magazine.is_hidden and not access.can(Perm.MAGAZINES_MANAGE):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Magazine not found")
    return _serialize(magazine)


@router.post(
    "/files",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=MagazineFileResponse,
    dependencies=[Depends(Require(Perm.MAGAZINES_MANAGE))],
)
def upload_magazine_file(
    file: Annotated[UploadFile, File()],
    actor: CurrentMember,
    session: DB,
    client: R2Client,
    background_tasks: BackgroundTasks,
):
    """Take a magazine PDF. Its pages are made after the response: poll ``GET /magazines/files/{file_id}``."""
    if (file.size or 0) > magazine_files.MAX_FILE_SIZE_BYTES:
        limit = magazine_files.MAX_FILE_SIZE_BYTES // (1024 * 1024)
        raise MagazineFileRejected(
            "file_too_large", f"The PDF is larger than {limit} MB", status.HTTP_413_CONTENT_TOO_LARGE
        )

    # The upload's own temporary file closes with the request, before the background task runs.
    with tempfile.NamedTemporaryFile(prefix="magazine-", suffix=".pdf", delete=False) as copy:
        path = Path(copy.name)
        shutil.copyfileobj(file.file, copy)
    try:
        page_count, page_width, page_height = magazine_files.inspect(path)
        file_id = new_id()
        file_name = os.path.basename(file.filename or "")[-255:] or "magazine.pdf"
        row = magazines_queries.create_file(
            session,
            file_id=file_id,
            file_name=file_name,
            base_url=magazine_files.base_url(file_id),
            page_count=page_count,
            page_width=page_width,
            page_height=page_height,
            created_by=actor.id,
        )
        session.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    background_tasks.add_task(magazine_files.process, client, file_id, file_name, path)
    return _serialize_file(row)


@router.get(
    "/files/{file_id}",
    status_code=status.HTTP_200_OK,
    response_model=MagazineFileResponse,
    dependencies=[Depends(Require(Perm.MAGAZINES_MANAGE))],
)
def get_magazine_file(file_id: str, session: DB):
    file = magazines_queries.get_file(session, file_id)
    if file is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Magazine file not found")
    return _serialize_file(file, stalled=magazines_queries.is_file_stalled(session, file))


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=MagazineResponse,
    dependencies=[Depends(Require(Perm.MAGAZINES_MANAGE))],
)
def create_magazine(payload: CreateMagazineRequest, actor: CurrentMember, session: DB):
    slug = payload.slug or _slugify(payload.title, payload.publish_date)
    if magazines_queries.get_magazine_by_slug(session, slug) is not None:
        if payload.slug is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Magazine slug '{slug}' already exists")
        slug = f"{slug[:108]}-{new_id()[:8]}"

    file = _ready_file(session, payload.file_id) if payload.file_id is not None else None
    if file is not None:
        cover_page = payload.cover_page or 1
        file.direction = payload.direction or file.direction
        content = {
            "file": file,
            "cover_page": cover_page,
            "pdf_url": magazine_files.pdf_url(file),
            "download_url": magazine_files.pdf_url(file),
            "cover_image": _cover_url(file, cover_page),
            "pages": file.page_count,
        }
    else:
        content = payload.model_dump(include={"pdf_url", "download_url", "cover_image", "pages"})

    magazine = magazines_queries.create_magazine(
        session,
        slug=slug,
        title=payload.title,
        description=payload.description.strip(),
        publish_date=payload.publish_date,
        is_hidden=payload.is_hidden,
        created_by=actor.id,
        **content,
    )
    session.commit()
    session.refresh(magazine)
    return _serialize(magazine)


@router.patch(
    "/{magazine_id}",
    status_code=status.HTTP_200_OK,
    response_model=MagazineResponse,
    dependencies=[Depends(Require(Perm.MAGAZINES_MANAGE))],
)
def update_magazine(magazine_id: str, payload: UpdateMagazineRequest, session: DB):
    magazine = magazines_queries.get_magazine_by_id(session, magazine_id)
    if magazine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Magazine not found")

    if payload.slug is not None and payload.slug != magazine.slug:
        existing = magazines_queries.get_magazine_by_slug(session, payload.slug)
        if existing is not None and existing.id != magazine.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=f"Magazine slug '{payload.slug}' already exists"
            )
        magazine.slug = payload.slug

    if payload.title is not None:
        magazine.title = payload.title
    if payload.description is not None:
        magazine.description = payload.description.strip()
    if payload.pdf_url is not None and payload.pdf_url != magazine.pdf_url:
        # A new outside link replaces the uploaded PDF.
        magazine.pdf_url = payload.pdf_url
        magazine.file = None
        magazine.cover_page = None
    if "download_url" in payload.model_fields_set:
        magazine.download_url = payload.download_url
    if payload.cover_image is not None and payload.cover_image != magazine.cover_image:
        magazine.cover_image = payload.cover_image
        magazine.cover_page = None
    if payload.publish_date is not None:
        magazine.publish_date = payload.publish_date
    if payload.pages is not None:
        magazine.pages = payload.pages
    if payload.is_hidden is not None:
        magazine.is_hidden = 1 if payload.is_hidden else 0
    if payload.file_id is not None and payload.file_id != magazine.file_id:
        file = _ready_file(session, payload.file_id)
        magazine.file = file
        magazine.pdf_url = magazine.download_url = magazine_files.pdf_url(file)
        magazine.pages = file.page_count
        magazine.cover_page = 1
        magazine.cover_image = _cover_url(file, 1)
    if payload.cover_page is not None:
        if magazine.file is None:
            raise MagazineFileRejected("no_uploaded_pdf", "Only an uploaded PDF has pages to pick a cover from")
        magazine.cover_page = payload.cover_page
        magazine.cover_image = _cover_url(magazine.file, payload.cover_page)
    if payload.direction is not None:
        if magazine.file is None:
            raise MagazineFileRejected("no_uploaded_pdf", "Only an uploaded PDF has pages that turn")
        magazine.file.direction = payload.direction

    session.commit()
    session.refresh(magazine)
    return _serialize(magazine)


@router.delete(
    "/{magazine_id}",
    status_code=status.HTTP_200_OK,
    response_model=MessageResponse,
    dependencies=[Depends(Require(Perm.MAGAZINES_MANAGE))],
)
def delete_magazine(magazine_id: str, session: DB):
    magazine = magazines_queries.get_magazine_by_id(session, magazine_id)
    if magazine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Magazine not found")
    magazines_queries.delete_magazine(session, magazine)
    session.commit()
    return {"message": "Magazine deleted"}
