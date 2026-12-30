"""Tests for monthly best members and departments endpoints (GDG-42)."""

import random
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.DB import points as points_queries
from app.DB.schema import (
    Bonuses,
    BonusGrantRecipients,
    BonusGrants,
    BonusRecipientType,
    Departments,
    DepartmentsType,
    Events,
    EventsLocationType,
    EventsStatus,
    Members,
    MembersGender,
    SemesterDepartments,
)
from tests.utils import assert_2xx, count_reads, semester_id_on
from tests.event_support import attend, days, pay, pay_department


def _seed_monthly_points(db_session: Session, seed_refs) -> None:
    sem_id = semester_id_on(db_session, "2026-06-29")

    june_event = Events(
        name="June Workshop",
        location_type=EventsLocationType.ON_SITE,
        location="Hall 1",
        days=days(datetime(2026, 6, 29, 10, 0), datetime(2026, 6, 29, 12, 0)),
        status=EventsStatus.PUBLISHED,
        semester_id=sem_id,
    )
    july_event = Events(
        name="July Bootcamp",
        location_type=EventsLocationType.ONLINE,
        location="Meet",
        days=days(datetime(2026, 7, 10, 10, 0), datetime(2026, 7, 10, 12, 0)),
        status=EventsStatus.PUBLISHED,
        semester_id=sem_id,
    )
    draft_july = Events(
        name="Draft July Event",
        location_type=EventsLocationType.ONLINE,
        location="Meet",
        days=days(datetime(2026, 7, 12, 10, 0), datetime(2026, 7, 12, 12, 0)),
        status=EventsStatus.DRAFT,
        semester_id=sem_id,
    )
    db_session.add_all([june_event, july_event, draft_july])
    db_session.flush()

    # June: Ahmed gets 10 (event), Business gets 15 (event)
    pay(db_session, june_event, seed_refs.member_action, points=10)
    pay_department(db_session, june_event, seed_refs.dept_action, seed_refs.dept_business.id).base_points = 15
    attend(db_session, june_event, seed_refs.ahmed.id)
    # July: Sara gets 20 (event), Design gets 25 (event); draft should be excluded
    pay(db_session, july_event, seed_refs.member_action, points=20)
    pay_department(db_session, july_event, seed_refs.dept_action, seed_refs.dept_design.id).base_points = 25
    attend(db_session, july_event, seed_refs.sara.id)
    pay(db_session, draft_july, seed_refs.member_action, points=99)
    attend(db_session, draft_july, seed_refs.ahmed.id)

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


def seed_random_points(
    db_session: Session, seed_refs, *, members: int = 30, events: int = 40, per_event: int = 8
) -> str:
    """A semester and its neighbours with everything the monthly totals must tell apart, the same every time."""
    pick = random.Random(42)
    semester_id = semester_id_on(db_session, "2026-06-29")
    other_semester_id = semester_id_on(db_session, "2026-03-01")
    assert other_semester_id != semester_id
    people = [
        Members(
            name=f"Member {n}",
            public_name=pick.choice(["", f"Public {n}"]),
            gender=MembersGender.MALE,
            deleted_at=datetime(2026, 7, 1) if n % 7 == 0 else None,
        )
        for n in range(members)
    ]
    departments = [
        Departments(
            name=f"Department {n}",
            ar_name=f"قسم {n}",
            type=pick.choice(list(DepartmentsType)),
            show_in_leaderboard=int(n % 4 != 0),
        )
        for n in range(9)
    ]
    db_session.add_all([*people, *departments])
    db_session.flush()
    for department in departments[::2]:
        db_session.add(SemesterDepartments(semester_id=semester_id, department_id=department.id, name="Old name"))

    # From before the semester to after it, on month edges too, one to three days long.
    first = datetime(2026, 5, 25)
    saved: list[Events] = []
    for n in range(events):
        start = first + timedelta(days=pick.randrange(0, 110), hours=pick.choice([0, 10, 23]))
        event = Events(
            name=f"Event {n}",
            location_type=EventsLocationType.ONLINE,
            location="Meet",
            days=days(start, start + timedelta(days=pick.randrange(3), minutes=59)),
            status=EventsStatus.DRAFT if n % 9 == 0 else EventsStatus.PUBLISHED,
            semester_id=other_semester_id if n % 10 == 0 else semester_id,
        )
        db_session.add(event)
        db_session.flush()
        # Few different prices, so totals tie; some are zero or negative.
        pay(db_session, event, seed_refs.member_action, points=5, adjustment=pick.choice([0, 0, 5, -5, -8]))
        pay_department(
            db_session, event, seed_refs.dept_action, pick.choice(departments).id, adjustment=pick.choice([0, -10, 5])
        )
        for person in pick.sample(people, per_event):
            attend(db_session, event, person.id, day=pick.randint(1, len(event.days)))
        saved.append(event)

    for n in range(events // 2):
        event = pick.choice(saved) if n % 2 else None
        bonus = Bonuses(
            title=f"Bonus {n}",
            event_id=event.id if event else None,
            semester_id=semester_id,
            given_at=first + timedelta(days=pick.randrange(0, 110)),
            is_public=pick.choice([0, 1]),
            legacy_status=pick.choice([EventsStatus.PUBLISHED, EventsStatus.DRAFT]),
        )
        db_session.add(bonus)
        db_session.flush()
        for kind in (BonusRecipientType.MEMBER, BonusRecipientType.DEPARTMENT):
            grant = BonusGrants(bonus_id=bonus.id, recipient_type=kind, points=pick.choice([5, 10, -5, -20]))
            db_session.add(grant)
            db_session.flush()
            for owner in pick.sample(people if kind is BonusRecipientType.MEMBER else departments, 3):
                key = "member_id" if kind is BonusRecipientType.MEMBER else "department_id"
                db_session.add(
                    BonusGrantRecipients(bonus_grant_id=grant.id, given_at=bonus.given_at, **{key: owner.id})
                )
    db_session.commit()
    return semester_id


def test_all_months_together_equal_each_month_alone(client: TestClient, db_session: Session, seed_refs):
    semester_id = seed_random_points(db_session, seed_refs)
    months = client.get("/points/monthly").json()["months"]
    assert len(months) > 1

    for together, alone in (
        (points_queries.get_members_points_by_month, points_queries.get_members_points_semester),
        (points_queries.get_departments_points_by_month, points_queries.get_departments_points_semester),
    ):
        expected = {
            month: [row for row in alone(db_session, semester_id, month=month) if row["total_points"] > 0]
            for month in months
        }
        assert any(expected.values())
        assert together(db_session, semester_id, months) == expected


def test_a_longer_semester_does_not_take_more_queries(client: TestClient, db_session: Session, seed_refs):
    _seed_monthly_points(db_session, seed_refs)
    with count_reads(db_session) as one_month:
        assert len(client.get("/points/monthly?month=2026-07").json()["breakdown"]) == 1
    with count_reads(db_session) as every_month:
        assert len(client.get("/points/monthly").json()["breakdown"]) > 1
    assert len(every_month) == len(one_month)


def test_a_month_in_arabic_digits_is_the_same_month(client: TestClient, db_session: Session, seed_refs):
    _seed_monthly_points(db_session, seed_refs)
    latin = client.get("/points/monthly?month=2026-07").json()["breakdown"][0]
    arabic = client.get("/points/monthly", params={"month": "٢٠٢٦-07"}).json()["breakdown"][0]
    assert latin["top_members"]
    assert arabic == {**latin, "month": "٢٠٢٦-07"}
