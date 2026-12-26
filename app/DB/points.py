"""Points, calculated: nothing stores a total.

A member's points for an event are the days they attended times what a day
pays an attendee; a department's are the event's days times what a day pays
it (``event_points``). Bonuses are added to both.
"""

from collections.abc import Iterable
from datetime import date, datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.DB.schema import EventDays

# When each event starts and ends, from its days. Joined as ``span``.
_EVENT_SPANS = """
        event_spans AS (
            SELECT event_id, MIN(starts_at) AS start_datetime, MAX(ends_at) AS end_datetime
            FROM event_days
            GROUP BY event_id
        )"""


def _with_dates(session: Session, rows: Iterable) -> list[dict]:
    """Each history row with the days of the event it is about: some events skip days between start and end."""
    items = [dict(row._mapping) for row in rows]
    dates: dict[int, list[date]] = {}
    for day in session.scalars(
        select(EventDays)
        .where(EventDays.event_id.in_({item["event_id"] for item in items if item["event_id"]}))
        .order_by(EventDays.starts_at)
    ):
        dates.setdefault(day.event_id, []).append(day.starts_at.date())
    return [{**item, "dates": dates.get(item["event_id"])} for item in items]


def _month_bounds(month: str) -> tuple[datetime, datetime]:
    """Return [start, next_month_start) naive datetimes for a YYYY-MM string."""
    year_s, month_s = month.split("-")
    year, mon = int(year_s), int(month_s)
    start = datetime(year, mon, 1)
    end = datetime(year + 1, 1, 1) if mon == 12 else datetime(year, mon + 1, 1)
    return start, end


def _members_points_query(monthly: bool) -> str:
    event_month_filter = (
        " AND span.start_datetime >= :month_start AND span.start_datetime < :month_end" if monthly else ""
    )
    bonus_month_filter = (
        " AND COALESCE(span.start_datetime, b.given_at) >= :month_start"
        " AND COALESCE(span.start_datetime, b.given_at) < :month_end"
        if monthly
        else ""
    )
    return f"""
        WITH {_EVENT_SPANS.strip()},
        event_pts AS (
            SELECT
                a.member_id AS member_id,
                SUM(ep.base_points + ep.adjustment) AS pts
            FROM attendances a
            JOIN event_days d ON d.id = a.event_day_id
            JOIN events e ON e.id = d.event_id
            JOIN event_points ep ON ep.event_id = e.id AND ep.recipient = 'attendee'
            JOIN event_spans span ON span.event_id = e.id
            WHERE e.semester_id = :semester_id AND e.status = 'published'{event_month_filter}
            GROUP BY a.member_id
        ),
        bonus_pts AS (
            SELECT
                bgr.member_id AS member_id,
                SUM(bg.points) AS pts
            FROM bonus_grant_recipients bgr
            JOIN bonus_grants bg ON bg.id = bgr.bonus_grant_id
            JOIN bonuses b ON b.id = bg.bonus_id
            LEFT JOIN events e ON e.id = b.event_id
            LEFT JOIN event_spans span ON span.event_id = e.id
            WHERE bgr.member_id IS NOT NULL
              AND COALESCE(e.semester_id, b.semester_id) = :semester_id
              AND COALESCE(e.status, b.legacy_status) = 'published'{bonus_month_filter}
            GROUP BY bgr.member_id
        )
        SELECT
            m.id AS member_id,
            COALESCE(NULLIF(m.public_name, ''), 'Member') AS member_name,
            COALESCE(ep.pts, 0) + COALESCE(bp.pts, 0) AS total_points
        FROM members m
        LEFT JOIN event_pts ep ON ep.member_id = m.id
        LEFT JOIN bonus_pts bp ON bp.member_id = m.id
    """


def get_members_points_semester(session: Session, semester_id: str, *, month: str | None = None) -> list[dict]:
    """Every member's total points for the semester (or one YYYY-MM month inside it), ordered highest first.

    Deleted accounts are left out.
    """
    params: dict = {"semester_id": semester_id}
    if month is not None:
        params["month_start"], params["month_end"] = _month_bounds(month)
    query = (
        _members_points_query(monthly=month is not None)
        + """WHERE m.deleted_at IS NULL
        ORDER BY total_points DESC, m.id ASC
    """
    )
    result = session.execute(text(query), params)
    return [dict(row._mapping) for row in result]


def get_member_points_by_id_semester(session: Session, semester_id: str, member_id: int) -> dict | None:
    """One member's total points for the semester, or None if they do not exist or deleted their account."""
    query = (
        _members_points_query(monthly=False)
        + """WHERE m.id = :member_id AND m.deleted_at IS NULL
    """
    )
    row = session.execute(text(query), {"semester_id": semester_id, "member_id": member_id}).first()
    return dict(row._mapping) if row else None


def get_member_points_history_semester(session: Session, semester_id: str, member_id: int) -> list[dict]:
    """Unified chronological history of published event attendance and public bonuses for one member."""
    statement = text(f"""
        WITH {_EVENT_SPANS.strip()},
        event_rows AS (
            SELECT
                'event' AS kind,
                CAST(CONCAT('event:', e.id) AS CHAR(64)) COLLATE utf8mb4_0900_ai_ci AS id,
                e.name AS title,
                ac.action_name AS label_en,
                ac.ar_action_name AS label_ar,
                SUM(ep.base_points + ep.adjustment) AS points,
                span.start_datetime AS occurred_at,
                span.end_datetime AS end_datetime,
                e.id AS event_id,
                e.id AS legacy_event_id,
                CAST(NULL AS CHAR(36)) COLLATE utf8mb4_0900_ai_ci AS bonus_id,
                CAST(e.location_type AS CHAR(16)) COLLATE utf8mb4_0900_ai_ci AS location_type
            FROM members m
            JOIN attendances a ON a.member_id = m.id
            JOIN event_days d ON d.id = a.event_day_id
            JOIN events e ON e.id = d.event_id
            JOIN event_points ep ON ep.event_id = e.id AND ep.recipient = 'attendee'
            JOIN actions ac ON ac.id = ep.action_id
            JOIN event_spans span ON span.event_id = e.id
            WHERE m.id = :member_id
                AND m.deleted_at IS NULL
                AND e.semester_id = :semester_id
                AND e.status = 'published'
            GROUP BY e.id, e.name, span.start_datetime, span.end_datetime, e.location_type, ac.action_name, ac.ar_action_name
        ),
        bonus_rows AS (
            SELECT
                'bonus' AS kind,
                CONVERT(CONCAT('bonus:', bg.id) USING utf8mb4) COLLATE utf8mb4_0900_ai_ci AS id,
                COALESCE(e.name, b.title) AS title,
                bg.label_en AS label_en,
                bg.label_ar AS label_ar,
                bg.points AS points,
                COALESCE(span.start_datetime, b.given_at) AS occurred_at,
                COALESCE(span.end_datetime, b.legacy_end_datetime) AS end_datetime,
                b.event_id AS event_id,
                COALESCE(b.event_id, b.legacy_id) AS legacy_event_id,
                CONVERT(b.id USING utf8mb4) COLLATE utf8mb4_0900_ai_ci AS bonus_id,
                CAST(e.location_type AS CHAR(16)) COLLATE utf8mb4_0900_ai_ci AS location_type
            FROM members m
            JOIN bonus_grant_recipients bgr ON bgr.member_id = m.id
            JOIN bonus_grants bg ON bg.id = bgr.bonus_grant_id
            JOIN bonuses b ON b.id = bg.bonus_id
            LEFT JOIN events e ON e.id = b.event_id
            LEFT JOIN event_spans span ON span.event_id = e.id
            WHERE m.id = :member_id
                AND m.deleted_at IS NULL
                AND COALESCE(e.semester_id, b.semester_id) = :semester_id
                AND b.is_public = 1
                AND COALESCE(e.status, b.legacy_status) = 'published'
        )
        SELECT *
        FROM (
            SELECT * FROM event_rows
            UNION ALL
            SELECT * FROM bonus_rows
        ) combined
        ORDER BY occurred_at DESC, id DESC
    """)
    return _with_dates(session, session.execute(statement, {"member_id": member_id, "semester_id": semester_id}))


def _departments_points_query(monthly: bool) -> str:
    event_month_filter = (
        " AND span.start_datetime >= :month_start AND span.start_datetime < :month_end" if monthly else ""
    )
    bonus_month_filter = (
        " AND COALESCE(span.start_datetime, b.given_at) >= :month_start"
        " AND COALESCE(span.start_datetime, b.given_at) < :month_end"
        if monthly
        else ""
    )
    return f"""
        WITH {_EVENT_SPANS.strip()},
        event_pts AS (
            SELECT
                e.department_id AS department_id,
                SUM(ep.base_points + ep.adjustment) AS pts
            FROM events e
            JOIN event_days d ON d.event_id = e.id
            JOIN event_points ep ON ep.event_id = e.id AND ep.recipient = 'department'
            JOIN event_spans span ON span.event_id = e.id
            WHERE e.semester_id = :semester_id AND e.status = 'published'
              AND e.department_id IS NOT NULL{event_month_filter}
            GROUP BY e.department_id
        ),
        bonus_pts AS (
            SELECT
                bgr.department_id AS department_id,
                SUM(bg.points) AS pts
            FROM bonus_grant_recipients bgr
            JOIN bonus_grants bg ON bg.id = bgr.bonus_grant_id
            JOIN bonuses b ON b.id = bg.bonus_id
            LEFT JOIN events e ON e.id = b.event_id
            LEFT JOIN event_spans span ON span.event_id = e.id
            WHERE bgr.department_id IS NOT NULL
              AND COALESCE(e.semester_id, b.semester_id) = :semester_id
              AND COALESCE(e.status, b.legacy_status) = 'published'{bonus_month_filter}
            GROUP BY bgr.department_id
        )
        SELECT
            d.id AS department_id,
            COALESCE(sd.name, d.name) AS department_name,
            d.type AS department_type,
            COALESCE(sd.ar_name, d.ar_name) AS ar_department_name,
            COALESCE(ep.pts, 0) + COALESCE(bp.pts, 0) AS total_points
        FROM departments d
        LEFT JOIN semester_departments sd ON sd.department_id = d.id AND sd.semester_id = :semester_id
        LEFT JOIN event_pts ep ON ep.department_id = d.id
        LEFT JOIN bonus_pts bp ON bp.department_id = d.id
    """


def get_departments_points_semester(session: Session, semester_id: str, *, month: str | None = None) -> list[dict]:
    """The semester's departments and their total points (or for one YYYY-MM month inside it), highest first.

    A department is listed when it is part of the semester (``semester_departments``)
    or earned points in it (via events or bonuses), so points are never hidden by
    a missing row. Departments with ``show_in_leaderboard = 0`` (the Board,
    Leadership) are left out. Names are the ones the department had that
    semester, when recorded.
    """
    params: dict = {"semester_id": semester_id}
    if month is not None:
        params["month_start"], params["month_end"] = _month_bounds(month)
    query = (
        _departments_points_query(monthly=month is not None)
        + """WHERE d.show_in_leaderboard = 1
          AND (sd.department_id IS NOT NULL OR ep.department_id IS NOT NULL OR bp.department_id IS NOT NULL)
        ORDER BY total_points DESC, d.id ASC
    """
    )
    result = session.execute(text(query), params)
    return [dict(row._mapping) for row in result]


def _by_month_query(owner: str, event_points: str) -> str:
    """``by_month``: what each ``owner`` (``member_id`` or ``department_id``) earned in each month, as 202609."""
    return f"""
        WITH {_EVENT_SPANS.strip()},
        earned AS (
            {event_points}
            JOIN event_spans span ON span.event_id = e.id
            WHERE e.semester_id = :semester_id AND e.status = 'published'
              AND span.start_datetime >= :start AND span.start_datetime < :end
            UNION ALL
            SELECT bgr.{owner}, COALESCE(span.start_datetime, b.given_at), bg.points
            FROM bonus_grant_recipients bgr
            JOIN bonus_grants bg ON bg.id = bgr.bonus_grant_id
            JOIN bonuses b ON b.id = bg.bonus_id
            LEFT JOIN events e ON e.id = b.event_id
            LEFT JOIN event_spans span ON span.event_id = e.id
            WHERE COALESCE(e.semester_id, b.semester_id) = :semester_id
              AND COALESCE(e.status, b.legacy_status) = 'published'
              AND COALESCE(span.start_datetime, b.given_at) >= :start
              AND COALESCE(span.start_datetime, b.given_at) < :end
        ),
        by_month AS (
            SELECT owner_id, EXTRACT(YEAR_MONTH FROM earned_at) AS month, SUM(pts) AS total_points
            FROM earned
            WHERE owner_id IS NOT NULL
            GROUP BY owner_id, month
            HAVING total_points > 0
        )"""


_MEMBERS_BY_MONTH = f"""{
    _by_month_query(
        "member_id",
        """SELECT a.member_id AS owner_id, span.start_datetime AS earned_at, ep.base_points + ep.adjustment AS pts
            FROM attendances a
            JOIN event_days d ON d.id = a.event_day_id
            JOIN events e ON e.id = d.event_id
            JOIN event_points ep ON ep.event_id = e.id AND ep.recipient = 'attendee'""",
    )
}
        SELECT
            bm.month,
            m.id AS member_id,
            COALESCE(NULLIF(m.public_name, ''), 'Member') AS member_name,
            bm.total_points
        FROM by_month bm
        JOIN members m ON m.id = bm.owner_id
        WHERE m.deleted_at IS NULL
        ORDER BY bm.total_points DESC, m.id ASC
    """

_DEPARTMENTS_BY_MONTH = f"""{
    _by_month_query(
        "department_id",
        """SELECT e.department_id AS owner_id, span.start_datetime AS earned_at, ep.base_points + ep.adjustment AS pts
            FROM events e
            JOIN event_days d ON d.event_id = e.id
            JOIN event_points ep ON ep.event_id = e.id AND ep.recipient = 'department'""",
    )
}
        SELECT
            bm.month,
            d.id AS department_id,
            COALESCE(sd.name, d.name) AS department_name,
            d.type AS department_type,
            COALESCE(sd.ar_name, d.ar_name) AS ar_department_name,
            bm.total_points
        FROM by_month bm
        JOIN departments d ON d.id = bm.owner_id
        LEFT JOIN semester_departments sd ON sd.department_id = d.id AND sd.semester_id = :semester_id
        WHERE d.show_in_leaderboard = 1
        ORDER BY bm.total_points DESC, d.id ASC
    """


def _in_months(session: Session, query: str, semester_id: str, months: list[str]) -> dict[str, list[dict]]:
    if not months:
        return {}
    # Matched as numbers: a caller may write the month in Arabic digits, and gets it back as written.
    by_number: dict[int, list[dict]] = {int(month.replace("-", "")): [] for month in months}
    params = {"semester_id": semester_id, "start": _month_bounds(months[0])[0], "end": _month_bounds(months[-1])[1]}
    for row in session.execute(text(query), params):
        item = dict(row._mapping)
        by_number[item.pop("month")].append(item)
    return dict(zip(months, by_number.values(), strict=True))


def get_members_points_by_month(session: Session, semester_id: str, months: list[str]) -> dict[str, list[dict]]:
    """Who earned points in each of ``months`` (YYYY-MM, in a row), highest first. In one query for all of them."""
    return _in_months(session, _MEMBERS_BY_MONTH, semester_id, months)


def get_departments_points_by_month(session: Session, semester_id: str, months: list[str]) -> dict[str, list[dict]]:
    """The same for the departments on the leaderboard."""
    return _in_months(session, _DEPARTMENTS_BY_MONTH, semester_id, months)


def get_department_points_by_id_semester(session: Session, semester_id: str, department_id: int) -> dict | None:
    """One department's total points for the semester, or None if it does not exist.

    Unlike the "all departments" query above, this is not limited to the
    semester's departments - an admin can look any department up by id.
    """
    query = (
        _departments_points_query(monthly=False)
        + """WHERE d.id = :department_id
    """
    )
    row = session.execute(text(query), {"semester_id": semester_id, "department_id": department_id}).first()
    return dict(row._mapping) if row else None


def get_department_points_history_semester(session: Session, semester_id: str, department_id: int) -> list[dict]:
    """Unified chronological history of published event actions and public bonuses for one department."""
    statement = text(f"""
        WITH {_EVENT_SPANS.strip()},
        event_rows AS (
            SELECT
                'event' AS kind,
                CAST(CONCAT('event:', e.id, ':', ep.action_id) AS CHAR(64)) COLLATE utf8mb4_0900_ai_ci AS id,
                e.name AS title,
                ac.action_name AS label_en,
                ac.ar_action_name AS label_ar,
                SUM(ep.base_points + ep.adjustment) AS points,
                span.start_datetime AS occurred_at,
                span.end_datetime AS end_datetime,
                e.id AS event_id,
                e.id AS legacy_event_id,
                CAST(NULL AS CHAR(36)) COLLATE utf8mb4_0900_ai_ci AS bonus_id,
                CAST(e.location_type AS CHAR(16)) COLLATE utf8mb4_0900_ai_ci AS location_type
            FROM events e
            JOIN event_days d ON d.event_id = e.id
            JOIN event_points ep ON ep.event_id = e.id AND ep.recipient = 'department'
            JOIN actions ac ON ac.id = ep.action_id
            JOIN event_spans span ON span.event_id = e.id
            WHERE e.department_id = :department_id
                AND e.semester_id = :semester_id
                AND e.status = 'published'
            GROUP BY e.id, e.name, span.start_datetime, span.end_datetime, e.location_type, ep.action_id, ac.action_name, ac.ar_action_name
        ),
        bonus_rows AS (
            SELECT
                'bonus' AS kind,
                CONVERT(CONCAT('bonus:', bg.id) USING utf8mb4) COLLATE utf8mb4_0900_ai_ci AS id,
                COALESCE(e.name, b.title) AS title,
                bg.label_en AS label_en,
                bg.label_ar AS label_ar,
                bg.points AS points,
                COALESCE(span.start_datetime, b.given_at) AS occurred_at,
                COALESCE(span.end_datetime, b.legacy_end_datetime) AS end_datetime,
                b.event_id AS event_id,
                COALESCE(b.event_id, b.legacy_id) AS legacy_event_id,
                CONVERT(b.id USING utf8mb4) COLLATE utf8mb4_0900_ai_ci AS bonus_id,
                CAST(e.location_type AS CHAR(16)) COLLATE utf8mb4_0900_ai_ci AS location_type
            FROM bonus_grant_recipients bgr
            JOIN bonus_grants bg ON bg.id = bgr.bonus_grant_id
            JOIN bonuses b ON b.id = bg.bonus_id
            LEFT JOIN events e ON e.id = b.event_id
            LEFT JOIN event_spans span ON span.event_id = e.id
            WHERE bgr.department_id = :department_id
                AND COALESCE(e.semester_id, b.semester_id) = :semester_id
                AND b.is_public = 1
                AND COALESCE(e.status, b.legacy_status) = 'published'
        )
        SELECT *
        FROM (
            SELECT * FROM event_rows
            UNION ALL
            SELECT * FROM bonus_rows
        ) combined
        ORDER BY occurred_at DESC, id DESC
    """)
    return _with_dates(
        session, session.execute(statement, {"department_id": department_id, "semester_id": semester_id})
    )
