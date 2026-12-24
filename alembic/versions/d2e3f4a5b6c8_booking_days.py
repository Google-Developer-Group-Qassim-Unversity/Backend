"""A booking is a list of days, not a first and a last one.

``event_requests.dates`` holds the days and ``start_date``/``end_date`` become columns calculated from it.
``booking_exceptions.dates`` replaces its two columns.

Every booking gets each day from its start to its end, which is what it meant. The one exception is a
published request whose event was edited to separate days: it held the days between as well, and now holds
the event's own.

Revision ID: d2e3f4a5b6c8
Revises: c1d2e3f4a5b7
Create Date: 2026-12-24 17:00:00.000000

"""

import json
from datetime import date, timedelta
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "d2e3f4a5b6c8"
down_revision: Union[str, Sequence[str], None] = "c1d2e3f4a5b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = ("event_requests", "booking_exceptions")
FIRST = "CAST(JSON_UNQUOTE(JSON_EXTRACT(dates, '$[0]')) AS DATE)"
LAST = "CAST(JSON_UNQUOTE(JSON_EXTRACT(dates, '$[last]')) AS DATE)"


def _between(first: date, last: date) -> list[str]:
    return [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]


def _check(conn) -> None:
    for table in TABLES:
        bad = (
            conn.execute(
                sa.text(
                    f"SELECT id FROM {table} WHERE (start_date IS NULL) <> (end_date IS NULL) "
                    "OR end_date < start_date OR DATEDIFF(end_date, start_date) > 366"
                )
            )
            .scalars()
            .all()
        )
        if bad:
            raise RuntimeError(f"{table} rows whose first and last day make no sense: {bad}")


def _event_days(conn) -> dict[int, list[str]]:
    days: dict[int, list[str]] = {}
    for event_id, day in conn.execute(
        sa.text(
            "SELECT d.event_id, DATE(d.starts_at) FROM event_days d "
            "JOIN event_requests r ON r.event_id = d.event_id ORDER BY d.event_id, d.starts_at"
        )
    ):
        days.setdefault(event_id, []).append(day.isoformat())
    return days


def _only(modes: dict | None, days: list[str]) -> dict | None:
    return {day: mode for day, mode in (modes or {}).items() if day in days} or None


def _fill_requests(conn) -> None:
    event_days = _event_days(conn)
    rows = conn.execute(
        sa.text("SELECT id, start_date, end_date, event_id, day_modes FROM event_requests WHERE start_date IS NOT NULL")
    ).all()
    separate = 0
    for request_id, first, last, event_id, day_modes in rows:
        days = _between(first, last)
        own = event_days.get(event_id, [])
        if own and own != days and (own[0], own[-1]) == (days[0], days[-1]):
            separate += 1
            days = own
            modes = _only(json.loads(day_modes) if day_modes else None, days)
            conn.execute(
                sa.text("UPDATE event_requests SET day_modes = :modes, updated_at = updated_at WHERE id = :id"),
                {"modes": json.dumps(modes) if modes else None, "id": request_id},
            )
            _fill_confirmation(conn, request_id, days)
        conn.execute(
            sa.text("UPDATE event_requests SET dates = :dates, updated_at = updated_at WHERE id = :id"),
            {"dates": json.dumps(days), "id": request_id},
        )
    print(f"booking days: {len(rows)} request(s) filled, {separate} of them on their event's separate days")


def _fill_confirmation(conn, request_id: str, days: list[str]) -> None:
    """What Logistics confirmed for a request on separate days: the same days, and modes only for them."""
    row = conn.execute(
        sa.text("SELECT id, deliverable FROM event_request_tasks WHERE request_id = :id AND team = 'logistics'"),
        {"id": request_id},
    ).first()
    if row is None or not row.deliverable:
        return
    confirmed = json.loads(row.deliverable)
    if not confirmed or (confirmed.get("start_date"), confirmed.get("end_date")) != (days[0], days[-1]):
        return
    confirmed |= {"dates": days, "day_modes": _only(confirmed.get("day_modes"), days)}
    conn.execute(
        sa.text("UPDATE event_request_tasks SET deliverable = :deliverable WHERE id = :id"),
        {"deliverable": json.dumps(confirmed), "id": row.id},
    )


def _fill_exceptions(conn) -> None:
    rows = conn.execute(sa.text("SELECT id, start_date, end_date FROM booking_exceptions")).all()
    for item_id, first, last in rows:
        conn.execute(
            sa.text("UPDATE booking_exceptions SET dates = :dates WHERE id = :id"),
            {"dates": json.dumps(_between(first, last)), "id": item_id},
        )
    print(f"booking days: {len(rows)} exception(s) filled")


def upgrade() -> None:
    conn = op.get_bind()
    _check(conn)

    op.add_column("event_requests", sa.Column("dates", sa.JSON(), nullable=True))
    _fill_requests(conn)
    op.execute(
        f"ALTER TABLE event_requests MODIFY start_date DATE GENERATED ALWAYS AS ({FIRST}) STORED, "
        f"MODIFY end_date DATE GENERATED ALWAYS AS ({LAST}) STORED"
    )

    op.add_column("booking_exceptions", sa.Column("dates", sa.JSON(), nullable=True))
    _fill_exceptions(conn)
    op.execute("ALTER TABLE booking_exceptions MODIFY dates JSON NOT NULL")
    op.drop_constraint("ck_booking_exceptions_dates", "booking_exceptions", type_="check")
    op.drop_column("booking_exceptions", "start_date")
    op.drop_column("booking_exceptions", "end_date")


def downgrade() -> None:
    """Back to a first and a last day. Which days between them were free is lost."""
    op.add_column("booking_exceptions", sa.Column("start_date", sa.Date(), nullable=True))
    op.add_column("booking_exceptions", sa.Column("end_date", sa.Date(), nullable=True))
    op.execute(f"UPDATE booking_exceptions SET start_date = {FIRST}, end_date = {LAST}")
    op.execute("ALTER TABLE booking_exceptions MODIFY start_date DATE NOT NULL, MODIFY end_date DATE NOT NULL")
    op.create_check_constraint("ck_booking_exceptions_dates", "booking_exceptions", "end_date >= start_date")
    op.drop_column("booking_exceptions", "dates")

    op.execute("ALTER TABLE event_requests MODIFY start_date DATE NULL, MODIFY end_date DATE NULL")
    op.drop_column("event_requests", "dates")
