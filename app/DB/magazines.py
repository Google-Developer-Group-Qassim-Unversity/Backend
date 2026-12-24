"""Database queries and mutations for club magazines (GDG-23)."""

from datetime import date

from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from app.DB.schema import MagazineDirection, Magazines, MagazineFiles, MagazineFileStatus

# Each finished page updates the row, so a longer silence means the server
# restarted halfway and nothing is working on the file any more.
STALLED_AFTER_SECONDS = 5 * 60


def create_file(
    session: Session,
    *,
    file_id: str,
    file_name: str,
    base_url: str,
    page_count: int,
    page_width: int,
    page_height: int,
    created_by: int | None,
) -> MagazineFiles:
    file = MagazineFiles(
        id=file_id,
        file_name=file_name,
        base_url=base_url,
        status=MagazineFileStatus.PROCESSING,
        page_count=page_count,
        pages_ready=0,
        page_width=page_width,
        page_height=page_height,
        direction=MagazineDirection.RTL,
        created_by=created_by,
    )
    session.add(file)
    session.flush()
    return file


def get_file(session: Session, file_id: str) -> MagazineFiles | None:
    if not file_id.isascii():
        return None
    return session.get(MagazineFiles, file_id)


def is_file_stalled(session: Session, file: MagazineFiles) -> bool:
    if file.status != MagazineFileStatus.PROCESSING:
        return False
    # Compared by MySQL, whose clock wrote updated_at.
    silence = session.scalar(
        select(func.timestampdiff(text("SECOND"), MagazineFiles.updated_at, func.now())).where(
            MagazineFiles.id == file.id
        )
    )
    return silence is not None and silence > STALLED_AFTER_SECONDS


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
    file: MagazineFiles | None = None,
    cover_page: int | None = None,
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
        file=file,
        cover_page=cover_page,
        created_by=created_by,
    )
    session.add(magazine)
    session.flush()
    return magazine


def delete_magazine(session: Session, magazine: Magazines) -> None:
    session.delete(magazine)
    session.flush()
