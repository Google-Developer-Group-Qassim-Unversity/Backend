"""Queries for event applicant admin badges and event-scoped recommendations (GDG-41)."""

from collections import defaultdict
from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from app.DB.schema import (
    ClubMemberships,
    ClubRoles,
    Departments,
    EventRecommendations,
    Members,
    SemesterDepartments,
    SuperAdmins,
)


def get_applicant_admin_badges(
    session: Session, semester_id: str | None, member_ids: set[int]
) -> tuple[set[int], dict[int, list[dict]]]:
    """Return ``(admin_member_ids, departments_by_member)`` for the given applicants.

    A member gets the Admin badge if they are on the club roster in the event's
    semester or are a super admin. Department names use the semester override
    when recorded.
    """
    if not member_ids:
        return set(), {}

    admin_ids: set[int] = set(
        session.scalars(select(SuperAdmins.member_id).where(SuperAdmins.member_id.in_(member_ids))).all()
    )
    depts_by_member: dict[int, list[dict]] = defaultdict(list)

    if semester_id is not None:
        rows = session.execute(
            select(
                ClubMemberships.member_id,
                Departments.id.label("department_id"),
                SemesterDepartments.name.label("sem_name"),
                Departments.name.label("dept_name"),
                SemesterDepartments.ar_name.label("sem_ar_name"),
                Departments.ar_name.label("dept_ar_name"),
                ClubRoles.key.label("role_key"),
            )
            .join(Departments, Departments.id == ClubMemberships.department_id)
            .join(ClubRoles, ClubRoles.id == ClubMemberships.role_id)
            .outerjoin(
                SemesterDepartments,
                (SemesterDepartments.semester_id == ClubMemberships.semester_id)
                & (SemesterDepartments.department_id == ClubMemberships.department_id),
            )
            .where(ClubMemberships.semester_id == semester_id, ClubMemberships.member_id.in_(member_ids))
            .order_by(Departments.id, ClubRoles.sort_order)
        ).all()

        grouped: dict[tuple[int, int], dict] = {}
        for row in rows:
            admin_ids.add(row.member_id)
            key = (row.member_id, row.department_id)
            entry = grouped.get(key)
            if entry is None:
                entry = {
                    "department_id": row.department_id,
                    "department_name": row.sem_name or row.dept_name,
                    "ar_department_name": row.sem_ar_name or row.dept_ar_name,
                    "roles": [],
                }
                grouped[key] = entry
                depts_by_member[row.member_id].append(entry)
            if row.role_key not in entry["roles"]:
                entry["roles"].append(row.role_key)

    return admin_ids, dict(depts_by_member)


def get_event_recommendations(session: Session, event_id: int) -> list[dict]:
    """Every recommendation made for ``event_id``, oldest first."""
    Recommender = aliased(Members)
    rows = session.execute(
        select(
            EventRecommendations.id,
            EventRecommendations.event_id,
            EventRecommendations.member_id,
            Members.name.label("member_name"),
            EventRecommendations.recommended_by.label("recommended_by_id"),
            Recommender.name.label("recommended_by_name"),
            EventRecommendations.note,
            EventRecommendations.created_at,
        )
        .join(Members, Members.id == EventRecommendations.member_id)
        .join(Recommender, Recommender.id == EventRecommendations.recommended_by)
        .where(EventRecommendations.event_id == event_id)
        .order_by(EventRecommendations.created_at.asc(), EventRecommendations.id.asc())
    ).all()
    return [dict(row._mapping) for row in rows]


def get_event_recommendations_by_member(session: Session, event_id: int) -> dict[int, list[dict]]:
    grouped: dict[int, list[dict]] = defaultdict(list)
    for row in get_event_recommendations(session, event_id):
        grouped[row["member_id"]].append(
            {
                "id": row["id"],
                "recommended_by_id": row["recommended_by_id"],
                "recommended_by_name": row["recommended_by_name"],
                "note": row["note"],
                "created_at": row["created_at"],
            }
        )
    return dict(grouped)


def get_recommendation(
    session: Session, event_id: int, member_id: int, recommended_by_id: int
) -> EventRecommendations | None:
    return session.scalar(
        select(EventRecommendations).where(
            EventRecommendations.event_id == event_id,
            EventRecommendations.member_id == member_id,
            EventRecommendations.recommended_by == recommended_by_id,
        )
    )


def create_recommendation(
    session: Session, event_id: int, member_id: int, recommended_by_id: int, note: str | None = None
) -> EventRecommendations:
    rec = EventRecommendations(
        event_id=event_id,
        member_id=member_id,
        recommended_by=recommended_by_id,
        note=note.strip() if note and note.strip() else None,
    )
    session.add(rec)
    session.flush()
    return rec


def delete_recommendation(session: Session, rec: EventRecommendations) -> None:
    session.delete(rec)
    session.flush()
