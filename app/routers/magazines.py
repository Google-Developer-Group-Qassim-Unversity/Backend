"""Magazines public read and admin management routes (GDG-23)."""

import re
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import Field, field_validator

from app.DB import magazines as magazines_queries
from app.DB.schema import Magazines, new_id
from app.dependencies import DB
from app.helpers import CurrentMember
from app.routers.models import BaseClassModel
from app.routers.responses import MessageResponse
from app.services.permissions.catalogue import Perm
from app.services.permissions.dependencies import CurrentAccess
from app.services.permissions.guards import Require

router = APIRouter(prefix="/magazines", tags=["Magazines"])

SLUG_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"


def _slugify(title: str) -> str:
    ascii_part = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:100].strip("-")
    if ascii_part:
        return ascii_part
    return f"magazine-{new_id()[:8]}"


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
    created_by: int | None = None
    created_at: datetime
    updated_at: datetime


class CreateMagazineRequest(BaseClassModel):
    slug: str | None = Field(default=None, min_length=1, max_length=120, pattern=SLUG_PATTERN)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=5000)
    pdf_url: str = Field(min_length=1, max_length=500)
    download_url: str | None = Field(default=None, max_length=500)
    cover_image: str = Field(min_length=1, max_length=500)
    publish_date: date
    pages: int = Field(ge=1, le=5000)
    is_hidden: bool = False

    @field_validator("pdf_url")
    @classmethod
    def _validate_pdf_url(cls, value: str) -> str:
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
    def _validate_cover_image(cls, value: str) -> str:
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


class UpdateMagazineRequest(BaseClassModel):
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
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=MagazineResponse,
    dependencies=[Depends(Require(Perm.MAGAZINES_MANAGE))],
)
def create_magazine(payload: CreateMagazineRequest, actor: CurrentMember, session: DB):
    slug = payload.slug or _slugify(payload.title)
    if magazines_queries.get_magazine_by_slug(session, slug) is not None:
        if payload.slug is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Magazine slug '{slug}' already exists")
        slug = f"{slug[:108]}-{new_id()[:8]}"

    magazine = magazines_queries.create_magazine(
        session,
        slug=slug,
        title=payload.title,
        description=payload.description.strip(),
        pdf_url=payload.pdf_url,
        download_url=payload.download_url,
        cover_image=payload.cover_image,
        publish_date=payload.publish_date,
        pages=payload.pages,
        is_hidden=payload.is_hidden,
        created_by=actor.id,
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
    if payload.pdf_url is not None:
        magazine.pdf_url = payload.pdf_url
    if "download_url" in payload.model_fields_set:
        magazine.download_url = payload.download_url
    if payload.cover_image is not None:
        magazine.cover_image = payload.cover_image
    if payload.publish_date is not None:
        magazine.publish_date = payload.publish_date
    if payload.pages is not None:
        magazine.pages = payload.pages
    if payload.is_hidden is not None:
        magazine.is_hidden = 1 if payload.is_hidden else 0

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
