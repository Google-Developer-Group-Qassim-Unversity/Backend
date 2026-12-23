"""Database queries and mutations for club magazines (GDG-23)."""

from datetime import date

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.DB.schema import Magazines


def list_magazines(session: Session, *, include_hidden: bool = False) -> list[Magazines]:
    stmt = select(Magazines)
    if not include_hidden:
        stmt = stmt.where(Magazines.is_hidden == 0)
    stmt = stmt.order_by(Magazines.publish_date.desc(), Magazines.created_at.desc(), Magazines.id.desc())
    return list(session.scalars(stmt).all())


def get_magazine_by_id_or_slug(session: Session, identifier: str) -> Magazines | None:
    if not identifier.isascii():
        return None
    return session.scalar(select(Magazines).where(or_(Magazines.id == identifier, Magazines.slug == identifier)))


def get_magazine_by_id(session: Session, magazine_id: str) -> Magazines | None:
    if not magazine_id.isascii():
        return None
    return session.get(Magazines, magazine_id)


def get_magazine_by_slug(session: Session, slug: str) -> Magazines | None:
    return session.scalar(select(Magazines).where(Magazines.slug == slug))


def create_magazine(
    session: Session,
    *,
    slug: str,
    title: str,
    description: str,
    pdf_url: str,
    download_url: str | None = None,
    cover_image: str,
    publish_date: date,
    pages: int,
    is_hidden: bool = False,
    created_by: int | None = None,
) -> Magazines:
    magazine = Magazines(
        slug=slug,
        title=title,
        description=description,
        pdf_url=pdf_url,
        download_url=download_url,
        cover_image=cover_image,
        publish_date=publish_date,
        pages=pages,
        is_hidden=1 if is_hidden else 0,
        created_by=created_by,
    )
    session.add(magazine)
    session.flush()
    return magazine


def delete_magazine(session: Session, magazine: Magazines) -> None:
    session.delete(magazine)
    session.flush()
