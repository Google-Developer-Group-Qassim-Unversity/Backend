"""The public leaderboard endpoints, and the semester visibility rules on them.

Everything here is reachable without a token - the leaderboard app reads it -
so the interesting behaviour is which semester an anonymous caller is shown.
"""

from datetime import date

from fastapi.testclient import TestClient

import app.semesters
from app.DB.schema import (
    Actions,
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
    SemesterDepartments,
)
from app.DB.semesters import get_semester_by_hijri_code

from tests.utils import assert_2xx, assert_not_found, semester_id_on

PUBLIC_ENDPOINTS = ["/points/members/total", "/points/departments/total"]


def semesters(client: TestClient) -> dict:
    response = client.get("/points/semesters")
    assert_2xx(response)
    return response.json()


# ---------- shape ----------


def test_semesters_advertises_a_usable_default(client: TestClient):
    body = semesters(client)
    assert body["current_semester"] in body["semesters"]
    assert {d["id"] for d in body["details"]} == set(body["semesters"])


def test_member_totals_are_a_list(client: TestClient, seed_refs):
    response = client.get("/points/members/total")

    assert_2xx(response)
    assert isinstance(response.json(), list)


def test_department_totals_are_split_by_type(client: TestClient, seed_refs):
    response = client.get("/points/departments/total")

    assert_2xx(response)
    body = response.json()
    assert set(body) == {"administrative", "practical"}
    types = {d["department_type"] for d in body["administrative"]}
    assert types <= {"administrative"}


def test_member_history_has_member_and_events(client: TestClient, seed_refs):
    response = client.get(f"/points/members/{seed_refs.ahmed.id}")

    assert_2xx(response)
    body = response.json()
    assert body["member"]["member_id"] == seed_refs.ahmed.id
    assert isinstance(body["history"], list)
    assert isinstance(body["events"], list)


def test_department_history_has_department_and_events(client: TestClient, seed_refs):
    response = client.get(f"/points/departments/{seed_refs.dept_business.id}")

    assert_2xx(response)
    body = response.json()
    assert body["department"]["department_id"] == seed_refs.dept_business.id
    assert isinstance(body["history"], list)
    assert isinstance(body["events"], list)


def test_unknown_member_is_404(client: TestClient, seed_refs):
    assert_not_found(client.get("/points/members/999999"))


def test_unknown_department_is_404(client: TestClient, seed_refs):
    assert_not_found(client.get("/points/departments/999999"))


# ---------- access without a token ----------


def test_public_endpoints_need_no_token(client: TestClient, seed_refs):
    for endpoint in PUBLIC_ENDPOINTS:
        assert_2xx(client.get(endpoint))


def test_explicit_public_semester_is_allowed(client: TestClient, seed_refs):
    public_id = semesters(client)["semesters"][0]

    for endpoint in PUBLIC_ENDPOINTS:
        assert_2xx(client.get(f"{endpoint}?semester={public_id}"))


def test_private_semester_is_refused_without_a_token(client: TestClient, db_session, seed_refs):
    """The auth fixtures share one app and one overrides dict, so a private
    semester is created directly here rather than via super_admin_client - which
    would authenticate this request too."""
    from app.DB.semesters import get_semester_by_hijri_code

    semester = get_semester_by_hijri_code(db_session, 471)
    assert semester is not None
    semester.is_public = 0
    db_session.commit()

    response = client.get("/points/members/total?semester=471")

    assert response.status_code == 403
    assert "not publicly accessible" in response.json()["detail"]


def test_super_admin_sees_a_private_semester(super_admin_client: TestClient, db_session, seed_refs):
    from app.DB.semesters import get_semester_by_hijri_code

    semester = get_semester_by_hijri_code(db_session, 471)
    assert semester is not None
    semester.is_public = 0
    db_session.commit()

    assert_2xx(super_admin_client.get("/points/members/total?semester=471"))


def test_private_current_semester_does_not_break_anonymous_callers(
    client: TestClient, super_admin_client: TestClient, monkeypatch
):
    """Making the current semester private must not start 403ing the public
    leaderboard - it falls back to the newest public semester instead."""
    # A private Fall 2026 that has already started by the pinned day, so by the
    # calendar it - not 475 - is the current one.
    assert_2xx(
        super_admin_client.post(
            "/semesters",
            json={
                "term": "first",
                "hijri_year": 1448,
                "academic_year_start": 2026,
                "start_date": "2026-08-23",
                "end_date": "2026-12-17",
                "is_public": False,
            },
        )
    )
    monkeypatch.setattr(app.semesters, "today", lambda: date(2026, 9, 1))

    assert_2xx(client.get("/points/members/total"))
    body = semesters(client)
    assert body["current_semester"] == 475, "a private semester must not be advertised as the default"


def test_unknown_semester_is_rejected(client: TestClient, seed_refs):
    response = client.get("/points/members/total?semester=999999")
    assert response.status_code in (404, 409)


# ---------- which departments a semester's ranking lists ----------


def _department_points(client: TestClient, semester: int) -> dict[int, dict]:
    response = client.get("/points/departments/total", params={"semester": semester})
    assert_2xx(response)
    body = response.json()
    return {d["department_id"]: d for d in body["administrative"] + body["practical"]}


def _award_department_points(db_session, seed_refs, department_id: int, day: str) -> None:
    event = Events(
        name="Ranked workshop",
        location_type=EventsLocationType.ON_SITE,
        location="Hall",
        start_datetime=f"{day} 10:00:00",
        end_datetime=f"{day} 12:00:00",
        status=EventsStatus.PUBLISHED,
        semester_id=semester_id_on(db_session, day),
    )
    db_session.add(event)
    db_session.flush()
    log = Logs(action_id=seed_refs.dept_action.id, event_id=event.id, points=seed_refs.dept_action.points)
    db_session.add(log)
    db_session.flush()
    db_session.add(DepartmentsLogs(department_id=department_id, log_id=log.id))
    db_session.flush()


def test_ranking_lists_the_semesters_departments_and_any_with_points(client, db_session, seed_refs):
    summer = get_semester_by_hijri_code(db_session, 475)
    db_session.add(SemesterDepartments(semester_id=summer.id, department_id=seed_refs.dept_design.id))
    db_session.flush()
    assert set(_department_points(client, 475)) == {seed_refs.dept_design.id}

    # Business is not part of 475, but points it earned there still show.
    _award_department_points(db_session, seed_refs, seed_refs.dept_business.id, "2026-07-01")
    ranking = _department_points(client, 475)
    assert set(ranking) == {seed_refs.dept_design.id, seed_refs.dept_business.id}
    assert ranking[seed_refs.dept_business.id]["total_points"] == seed_refs.dept_action.points
    # A semester the departments had nothing to do with lists neither.
    assert set(_department_points(client, 472)) == set()


def test_ranking_leaves_out_departments_not_shown_in_the_leaderboard(client, db_session, seed_refs):
    summer = get_semester_by_hijri_code(db_session, 475)
    db_session.add(SemesterDepartments(semester_id=summer.id, department_id=seed_refs.dept_design.id))
    seed_refs.dept_design.show_in_leaderboard = 0
    db_session.flush()
    _award_department_points(db_session, seed_refs, seed_refs.dept_design.id, "2026-07-01")
    # The Leadership department (part of 475 from the migration) is left out the same way.
    assert _department_points(client, 475) == {}


def test_ranking_uses_the_name_a_department_had_that_semester(client, db_session, seed_refs):
    spring = get_semester_by_hijri_code(db_session, 472)
    db_session.add(
        SemesterDepartments(
            semester_id=spring.id, department_id=seed_refs.dept_design.id, name="Old Design", ar_name="التصميم القديم"
        )
    )
    db_session.flush()
    ranking = _department_points(client, 472)[seed_refs.dept_design.id]
    assert (ranking["department_name"], ranking["ar_department_name"]) == ("Old Design", "التصميم القديم")
    assert _department_points(client, 475) == {}


# ---------- bonus rows and clickability on the history pages ----------


def _add_history_event(db_session, name: str, location_type: EventsLocationType) -> Events:
    event = Events(
        name=name,
        location_type=location_type,
        location="Hall",
        start_datetime="2026-07-01 10:00:00",
        end_datetime="2026-07-01 12:00:00",
        status=EventsStatus.PUBLISHED,
        semester_id=semester_id_on(db_session, "2026-07-01"),
    )
    db_session.add(event)
    db_session.flush()
    return event


def _add_log(db_session, seed_refs, event: Events, action: Actions, department_id: int | None, member_id: int | None):
    log = Logs(action_id=action.id, event_id=event.id, points=action.points)
    db_session.add(log)
    db_session.flush()
    if department_id is not None:
        db_session.add(DepartmentsLogs(department_id=department_id, log_id=log.id))
        db_session.flush()
    if member_id is not None:
        db_session.add(MembersLogs(member_id=member_id, log_id=log.id))
        db_session.flush()
    return log


def _add_bonus(
    db_session,
    *,
    title: str,
    points: int = 3,
    event: Events | None = None,
    is_public: bool = True,
    member_id: int | None = None,
    department_id: int | None = None,
    label_en: str | None = "Volunteering",
    label_ar: str | None = "تطوع",
) -> Bonuses:
    bonus = Bonuses(
        title=event.name if event is not None else title,
        event_id=event.id if event is not None else None,
        semester_id=event.semester_id if event is not None else semester_id_on(db_session, "2026-07-01"),
        given_at="2026-07-01 10:00:00",
        is_public=1 if is_public else 0,
    )
    db_session.add(bonus)
    db_session.flush()
    grant = BonusGrants(
        bonus_id=bonus.id,
        recipient_type=BonusRecipientType.MEMBER if member_id is not None else BonusRecipientType.DEPARTMENT,
        points=points,
        label_en=label_en,
        label_ar=label_ar,
    )
    db_session.add(grant)
    db_session.flush()
    db_session.add(BonusGrantRecipients(bonus_grant_id=grant.id, member_id=member_id, department_id=department_id))
    db_session.flush()
    return bonus


def _member_history(client: TestClient, member_id: int) -> dict:
    response = client.get(f"/points/members/{member_id}", params={"semester": 475})
    assert_2xx(response)
    return response.json()


def _department_history(client: TestClient, department_id: int) -> dict:
    response = client.get(f"/points/departments/{department_id}", params={"semester": 475})
    assert_2xx(response)
    return response.json()


def test_member_history_real_event_row_is_clickable_and_not_bonus(client, db_session, seed_refs):
    event = _add_history_event(db_session, "Real on-site event", EventsLocationType.ON_SITE)
    _add_log(db_session, seed_refs, event, seed_refs.member_action, None, seed_refs.ahmed.id)

    payload = _member_history(client, seed_refs.ahmed.id)
    h_rows = [row for row in payload["history"] if row["event_id"] == event.id]
    assert len(h_rows) == 1
    assert h_rows[0]["kind"] == "event"
    assert h_rows[0]["location_type"] == "on-site"

    legacy = [row for row in payload["events"] if row["event_id"] == event.id]
    assert len(legacy) == 1
    assert legacy[0]["location_type"] == "on-site"
    assert legacy[0]["bonus_row"] is False


def test_member_history_bonus_on_a_real_event_is_bonus_and_clickable(client, db_session, seed_refs):
    event = _add_history_event(db_session, "Real online event", EventsLocationType.ONLINE)
    bonus = _add_bonus(db_session, title=event.name, event=event, member_id=seed_refs.ahmed.id)

    payload = _member_history(client, seed_refs.ahmed.id)
    row = next(row for row in payload["history"] if row["bonus_id"] == bonus.id)
    assert row["kind"] == "bonus"
    assert row["event_id"] == event.id
    assert row["location_type"] == "online"

    legacy = next(row for row in payload["events"] if row["event_id"] == event.id)
    assert legacy["location_type"] == "online"
    assert legacy["bonus_row"] is True


def test_member_history_standalone_bonus_is_bonus_and_not_clickable(client, db_session, seed_refs):
    bonus = _add_bonus(db_session, title="Standalone competition", member_id=seed_refs.ahmed.id)

    payload = _member_history(client, seed_refs.ahmed.id)
    row = next(row for row in payload["history"] if row["bonus_id"] == bonus.id)
    assert row["kind"] == "bonus"
    assert row["event_id"] is None
    assert row["location_type"] is None

    legacy = next(row for row in payload["events"] if row["event_name"] == "Standalone competition")
    assert legacy["location_type"] == "none"
    assert legacy["bonus_row"] is True


def test_member_history_attendance_and_event_bonus_appear_as_distinct_rows(client, db_session, seed_refs):
    event = _add_history_event(db_session, "Real event with both", EventsLocationType.ONLINE)
    _add_log(db_session, seed_refs, event, seed_refs.member_action, None, seed_refs.ahmed.id)
    _add_bonus(db_session, title=event.name, points=3, event=event, member_id=seed_refs.ahmed.id)

    payload = _member_history(client, seed_refs.ahmed.id)
    event_rows = [row for row in payload["history"] if row["event_id"] == event.id]
    assert {r["kind"] for r in event_rows} == {"event", "bonus"}
    assert sum(r["points"] for r in event_rows) == seed_refs.member_action.points + 3


def test_department_history_real_event_row_is_clickable_and_not_bonus(client, db_session, seed_refs):
    event = _add_history_event(db_session, "Real on-site event", EventsLocationType.ON_SITE)
    _add_log(db_session, seed_refs, event, seed_refs.dept_action, seed_refs.dept_business.id, None)

    payload = _department_history(client, seed_refs.dept_business.id)
    row = next(row for row in payload["history"] if row["event_id"] == event.id)
    assert row["kind"] == "event"
    assert row["location_type"] == "on-site"


def test_department_history_bonus_on_a_real_event_is_bonus_and_clickable(client, db_session, seed_refs):
    event = _add_history_event(db_session, "Real online event", EventsLocationType.ONLINE)
    bonus = _add_bonus(db_session, title=event.name, event=event, department_id=seed_refs.dept_business.id)

    payload = _department_history(client, seed_refs.dept_business.id)
    row = next(row for row in payload["history"] if row["bonus_id"] == bonus.id)
    assert row["kind"] == "bonus"
    assert row["event_id"] == event.id
    assert row["location_type"] == "online"


def test_department_history_standalone_bonus_is_bonus_and_not_clickable(client, db_session, seed_refs):
    bonus = _add_bonus(db_session, title="Department recognition", department_id=seed_refs.dept_business.id)

    payload = _department_history(client, seed_refs.dept_business.id)
    row = next(row for row in payload["history"] if row["bonus_id"] == bonus.id)
    assert row["kind"] == "bonus"
    assert row["event_id"] is None
    assert row["location_type"] is None

    legacy = next(row for row in payload["events"] if row["event_name"] == "Department recognition")
    assert legacy["location_type"] == "none"
    assert legacy["bonus_row"] is True
