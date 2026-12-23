"""Tests for monthly best members and departments endpoints (GDG-42)."""

from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.DB.schema import (
    Bonuses,
    BonusGrantRecipients,
    BonusGrants,
    BonusRecipientType,
    DepartmentsLogs,
    Events,
    EventsLocationType,
    EventsStatus,
    Logs,
    MembersLogs,
)
from tests.utils import assert_2xx, semester_id_on


def _seed_monthly_points(db_session: Session, seed_refs) -> None:
    sem_id = semester_id_on(db_session, "2026-06-29")

    june_event = Events(
        name="June Workshop",
        location_type=EventsLocationType.ON_SITE,
        location="Hall 1",
        start_datetime=datetime(2026, 6, 29, 10, 0),
        end_datetime=datetime(2026, 6, 29, 12, 0),
        status=EventsStatus.PUBLISHED,
        semester_id=sem_id,
    )
    july_event = Events(
        name="July Bootcamp",
        location_type=EventsLocationType.ONLINE,
        location="Meet",
        start_datetime=datetime(2026, 7, 10, 10, 0),
        end_datetime=datetime(2026, 7, 10, 12, 0),
        status=EventsStatus.PUBLISHED,
        semester_id=sem_id,
    )
    draft_july = Events(
        name="Draft July Event",
        location_type=EventsLocationType.ONLINE,
        location="Meet",
        start_datetime=datetime(2026, 7, 12, 10, 0),
        end_datetime=datetime(2026, 7, 12, 12, 0),
        status=EventsStatus.DRAFT,
        semester_id=sem_id,
    )
    db_session.add_all([june_event, july_event, draft_july])
    db_session.flush()

    # June: Ahmed gets 10 (event), Business gets 15 (event)
    june_mem_log = Logs(event_id=june_event.id, action_id=seed_refs.member_action.id, points=10)
    june_dept_log = Logs(event_id=june_event.id, action_id=seed_refs.dept_action.id, points=15)
    # July: Sara gets 20 (event), Design gets 25 (event); draft should be excluded
    july_mem_log = Logs(event_id=july_event.id, action_id=seed_refs.member_action.id, points=20)
    july_dept_log = Logs(event_id=july_event.id, action_id=seed_refs.dept_action.id, points=25)
    draft_mem_log = Logs(event_id=draft_july.id, action_id=seed_refs.member_action.id, points=99)
    db_session.add_all([june_mem_log, june_dept_log, july_mem_log, july_dept_log, draft_mem_log])
    db_session.flush()

    db_session.add_all(
        [
            MembersLogs(member_id=seed_refs.ahmed.id, log_id=june_mem_log.id, date=datetime(2026, 6, 29, 10, 30)),
            DepartmentsLogs(department_id=seed_refs.dept_business.id, log_id=june_dept_log.id),
            MembersLogs(member_id=seed_refs.sara.id, log_id=july_mem_log.id, date=datetime(2026, 7, 10, 10, 30)),
            DepartmentsLogs(department_id=seed_refs.dept_design.id, log_id=july_dept_log.id),
            MembersLogs(member_id=seed_refs.ahmed.id, log_id=draft_mem_log.id, date=datetime(2026, 7, 12, 10, 30)),
        ]
    )

    # Standalone bonus in July for Ahmed (+7) and Business (+12)
    bonus = Bonuses(
        title="July Star Bonus",
        semester_id=sem_id,
        given_at=datetime(2026, 7, 20, 12, 0),
        is_public=1,
        legacy_status=EventsStatus.PUBLISHED,
    )
    db_session.add(bonus)
    db_session.flush()
    m_grant = BonusGrants(bonus_id=bonus.id, recipient_type=BonusRecipientType.MEMBER, points=7)
    d_grant = BonusGrants(bonus_id=bonus.id, recipient_type=BonusRecipientType.DEPARTMENT, points=12)
    db_session.add_all([m_grant, d_grant])
    db_session.flush()
    db_session.add_all(
        [
            BonusGrantRecipients(bonus_grant_id=m_grant.id, member_id=seed_refs.ahmed.id, given_at=bonus.given_at),
            BonusGrantRecipients(
                bonus_grant_id=d_grant.id, department_id=seed_refs.dept_business.id, given_at=bonus.given_at
            ),
        ]
    )
    db_session.commit()


def test_monthly_breakdown_splits_members_and_departments_by_month(client: TestClient, db_session: Session, seed_refs):
    _seed_monthly_points(db_session, seed_refs)

    resp = client.get("/points/monthly")
    assert_2xx(resp)
    body = resp.json()
    assert body["semester"] == 475
    assert "2026-06" in body["months"]
    assert "2026-07" in body["months"]

    by_month = {entry["month"]: entry for entry in body["breakdown"]}

    june = by_month["2026-06"]
    assert [(m["member_id"], m["total_points"]) for m in june["top_members"]] == [(seed_refs.ahmed.id, 10)]
    assert [(d["department_id"], d["total_points"]) for d in june["top_departments"]["practical"]] == [
        (seed_refs.dept_business.id, 15)
    ]
    assert june["top_departments"]["administrative"] == []

    july = by_month["2026-07"]
    assert [(m["member_id"], m["total_points"]) for m in july["top_members"]] == [
        (seed_refs.sara.id, 20),
        (seed_refs.ahmed.id, 7),
    ]
    assert [(d["department_id"], d["total_points"]) for d in july["top_departments"]["administrative"]] == [
        (seed_refs.dept_design.id, 25)
    ]
    assert [(d["department_id"], d["total_points"]) for d in july["top_departments"]["practical"]] == [
        (seed_refs.dept_business.id, 12)
    ]


def test_monthly_query_filters_single_month_and_caps_top(client: TestClient, db_session: Session, seed_refs):
    _seed_monthly_points(db_session, seed_refs)

    resp = client.get("/points/monthly?month=2026-07&top=1")
    assert_2xx(resp)
    body = resp.json()
    assert len(body["breakdown"]) == 1
    assert body["breakdown"][0]["month"] == "2026-07"
    assert [(m["member_id"], m["total_points"]) for m in body["breakdown"][0]["top_members"]] == [
        (seed_refs.sara.id, 20)
    ]


def test_total_endpoints_accept_optional_month_filter(client: TestClient, db_session: Session, seed_refs):
    _seed_monthly_points(db_session, seed_refs)

    members_july = {
        row["member_id"]: row["total_points"] for row in client.get("/points/members/total?month=2026-07").json()
    }
    assert members_july[seed_refs.sara.id] == 20
    assert members_july[seed_refs.ahmed.id] == 7

    depts_june = client.get("/points/departments/total?month=2026-06").json()
    practical = {d["department_id"]: d["total_points"] for d in depts_june["practical"]}
    assert practical[seed_refs.dept_business.id] == 15
    admin = {d["department_id"]: d["total_points"] for d in depts_june["administrative"]}
    assert admin.get(seed_refs.dept_design.id, 0) == 0


def test_invalid_month_format_returns_422(client: TestClient):
    assert client.get("/points/monthly?month=2026-13").status_code == 422
    assert client.get("/points/members/total?month=not-a-month").status_code == 422
    assert client.get("/points/departments/total?month=2026-00").status_code == 422
