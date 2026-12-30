import pytest
from datetime import datetime, timedelta

from app.DB import points as point_queries
from app.DB.schema import Events
from app.services import event_points
from tests.event_support import attend
from tests.factories import make_create_event_payload, make_event
from tests.utils import assert_2xx

pytestmark = pytest.mark.usefixtures("outbound")


def create_event(client, seed_refs, name="Points event", days=1):
    response = client.post(
        "/events",
        json=make_create_event_payload(
            seed_refs,
            event=make_event(
                name=name,
                status="published",
                end_datetime=(datetime(2026, 6, 29) + timedelta(days=days - 1)).isoformat(),
            ),
        ),
    )
    assert_2xx(response)
    return response.json()["id"]


@pytest.mark.parametrize("student_delta,department_delta", [(2, 100), (-1, -3), (0, 0), (-100, -100)])
def test_both_roles_use_shared_adjustments(admin_client, db_session, seed_refs, student_delta, department_delta):
    event_id = create_event(admin_client, seed_refs, days=3)
    other_id = create_event(admin_client, seed_refs, name="Unchanged event")
    event = db_session.get(Events, event_id)
    student, department = event_points.rates(db_session, event)
    other = db_session.get(Events, other_id)
    attend(db_session, event, seed_refs.ahmed.id)
    student.adjustment, department.adjustment = 5, -1
    db_session.flush()
    defaults = admin_client.get(f"/events/{event_id}/points").json()
    assert defaults["student"]["default_points"] == seed_refs.member_action.points
    assert defaults["student"]["adjustment"] == 5
    assert defaults["department"]["adjustment"] == -1
    assert defaults["student"]["award_count"] == defaults["department"]["award_count"] == 3
    payload = {"student_adjustment": student_delta, "department_adjustment": department_delta}
    body = {}
    for _ in range(2):
        response = admin_client.put(f"/events/{event_id}/points", json=payload)
        assert_2xx(response)
        body = response.json()
        for role, row, base, delta in [
            ("student", student, seed_refs.member_action.points, student_delta),
            ("department", department, seed_refs.dept_action.points, department_delta),
        ]:
            assert body[role] == dict(
                default_points=base,
                adjustment=delta,
                points_per_award=base + delta,
                award_count=3,
                event_total=(base + delta) * 3,
            )
            db_session.refresh(row)
            assert (row.base_points, row.adjustment) == (base, delta)
    assert admin_client.get(f"/events/{event_id}/points").json() == body
    assert event_points.snapshot(db_session, other).student.adjustment == 0
    assert event_points.snapshot(db_session, other).department.adjustment == 0
    existing = point_queries.get_member_points_by_id_semester(db_session, event.semester_id, seed_refs.ahmed.id)
    assert existing is not None
    assert existing["total_points"] == seed_refs.member_action.points + student_delta
    # A check-in added after the change is worth the same.
    attend(db_session, event, seed_refs.sara.id)
    future = point_queries.get_member_points_by_id_semester(db_session, event.semester_id, seed_refs.sara.id)
    assert future is not None
    assert future["total_points"] == seed_refs.member_action.points + student_delta
    department_points = point_queries.get_department_points_by_id_semester(
        db_session, event.semester_id, seed_refs.dept_business.id
    )
    assert department_points is not None
    department_total = department_points["total_points"]
    assert department_total == (seed_refs.dept_action.points + department_delta) * 3 + seed_refs.dept_action.points
    # An ordinary event edit must leave both adjustments alone.
    details = admin_client.get(f"/events/{event_id}/details").json()
    assert_2xx(admin_client.put(f"/events/{event_id}", json={"event": details["event"], "actions": details["actions"]}))
    assert admin_client.get(f"/events/{event_id}/points").json() == body
    history = admin_client.get(f"/events/{event_id}/history").json()["items"]
    adjustments = [
        item for item in history if item["action"] == "edited" and "student_adjustment" in (item["details"] or {})
    ]
    assert len(adjustments) == 1


@pytest.mark.parametrize("value", [1.5, "2", True, 2147483648, -2147483648, None])
def test_invalid_adjustment_cannot_partially_save(admin_client, seed_refs, value):
    event_id = create_event(admin_client, seed_refs)
    before = admin_client.get(f"/events/{event_id}/points").json()
    response = admin_client.put(
        f"/events/{event_id}/points", json={"student_adjustment": 10, "department_adjustment": value}
    )
    assert response.status_code == 422
    assert admin_client.get(f"/events/{event_id}/points").json() == before


def test_reset_removes_both_adjustments(admin_client, seed_refs):
    event_id = create_event(admin_client, seed_refs)
    url = f"/events/{event_id}/points"
    assert_2xx(admin_client.put(url, json={"student_adjustment": 2, "department_adjustment": 100}))
    response = admin_client.put(url, json={"student_adjustment": 0, "department_adjustment": 0})
    assert_2xx(response)
    for role in ("student", "department"):
        assert response.json()[role]["points_per_award"] == response.json()[role]["default_points"]


def test_points_permissions(admin_client, seed_refs):
    from app.main import app
    from app.services.permissions.access import Access
    from app.services.permissions.dependencies import get_access
    from tests.access_doubles import StaffEverywhere

    event_id = create_event(admin_client, seed_refs)
    url = f"/events/{event_id}/points"
    payload = {"student_adjustment": 2, "department_adjustment": 100}
    app.dependency_overrides[get_access] = lambda: StaffEverywhere()
    assert_2xx(admin_client.get(url))
    assert admin_client.put(url, json=payload).status_code == 403
    app.dependency_overrides[get_access] = lambda: Access()
    assert admin_client.get(url).status_code == 403


def test_points_not_found(admin_client):
    assert admin_client.get("/events/999999/points").status_code == 404
    assert (
        admin_client.put(
            "/events/999999/points", json={"student_adjustment": 2, "department_adjustment": 100}
        ).status_code
        == 404
    )


def test_an_older_event_without_points_says_so(admin_client, db_session, seed_refs):
    """61 production events were saved without a department or without what they pay. Opening one was a 500."""
    event_id = create_event(admin_client, seed_refs)
    db_session.get(Events, event_id).department_id = None
    db_session.flush()
    url = f"/events/{event_id}/points"
    for response in (
        admin_client.get(url),
        admin_client.put(url, json={"student_adjustment": 1, "department_adjustment": 1}),
    ):
        assert (response.status_code, response.json()["code"]) == (409, "event_has_no_points")
