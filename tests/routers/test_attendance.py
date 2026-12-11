"""
Tests for attendance endpoints.

NOTE: This module patches get_attendable_logs because the production code
hardcodes action IDs [76, 77, 78, 79, 87, 89, 108] instead of making them configurable.
This monkey-patching is a temporary workaround - the production code should be
refactored to use configurable action IDs (e.g., from config or database).
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.DB.schema import Events, MembersLogs, Members, MembersGender, Logs, Submissions
from app.DB import logs as log_queries
from app.helpers import get_effective_date
from tests.factories import make_create_event_payload
from tests.utils import assert_2xx, assert_forbidden, assert_not_found, assert_bad_request

JWT_SECRET = "test_jwt_secret_for_testing_only"

_original_get_attendable_logs = log_queries.get_attendable_logs


def _patched_get_attendable_logs(session, event_id):
    from app.DB.schema import Actions, ActionsActionType

    member_action_id = session.scalar(select(Actions.id).where(Actions.action_type == ActionsActionType.MEMBER))
    stmt = select(Logs).where(Logs.event_id == event_id, Logs.action_id == member_action_id)
    result = session.scalar(stmt)
    if result:
        return result
    stmt = select(Logs).where(Logs.event_id == event_id)
    return session.scalar(stmt)


@pytest.fixture(scope="module", autouse=True)
def patch_get_attendable_logs():
    log_queries.get_attendable_logs = _patched_get_attendable_logs
    yield
    log_queries.get_attendable_logs = _original_get_attendable_logs


def make_attendance_token(event_id: int, secret: str = JWT_SECRET, expires_in_hours: int = 1, **extra_claims) -> str:
    payload = {
        "eventId": event_id,
        "exp": datetime.now(timezone.utc) + timedelta(hours=expires_in_hours),
        **extra_claims,
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def create_attendance_ready_event(client: TestClient, form_type: str = "none", **event_overrides) -> int:
    payload = make_create_event_payload(form_type=form_type)
    if event_overrides:
        payload["event"].update(event_overrides)
    response = client.post("/events", json=payload)
    assert_2xx(response)
    event_id = response.json()["id"]
    status_response = client.put(f"/events/{event_id}/status", json={"status": "published"})
    assert_2xx(status_response)
    return event_id


def create_ongoing_event(client: TestClient, form_type: str = "none", days: int = 3) -> int:
    """Create an event that spans from yesterday to days from now, ensuring it includes today."""
    now = datetime.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    end = now.replace(hour=23, minute=59, second=59, microsecond=0) + timedelta(days=days)
    return create_attendance_ready_event(
        client, form_type=form_type, start_datetime=start.isoformat(), end_datetime=end.isoformat()
    )


def create_submission(
    db_session: Session, form_id: int, member_id: int, is_accepted: int = 0, submission_type: str = "registration"
):
    submission = Submissions(
        form_id=form_id, member_id=member_id, is_accepted=is_accepted, is_invited=0, submission_type=submission_type
    )
    db_session.add(submission)
    db_session.commit()
    db_session.refresh(submission)
    return submission


def get_form_id(client: TestClient, event_id: int) -> int:
    form_response = client.get(f"/events/{event_id}/form")
    assert_2xx(form_response)
    return form_response.json()["id"]


def create_test_member(db_session: Session) -> Members:
    member = Members(
        name="Test Member",
        email="test@example.com",
        phone_number="0501234567",
        uni_id="123456789",
        gender=MembersGender.MALE,
        uni_level=4,
        uni_college="Engineering",
    )
    db_session.add(member)
    db_session.commit()
    db_session.refresh(member)
    return member


def get_member_log_id(db_session: Session, event_id: int, member_action_id: int) -> int | None:
    logs = db_session.query(Logs).filter(Logs.event_id == event_id).all()
    for log in logs:
        if log.action_id == member_action_id:
            return log.id
    return logs[0].id if logs else None


# === get_event_attendance tests ===


@pytest.mark.parametrize("chosen", [0, 1, 25])
def test_edit_attendance_points_is_absolute_and_event_scoped(admin_client, db_session, seed_refs, monkeypatch, chosen):
    from app.DB import points as point_queries
    from app.DB.schema import Modifications

    refresh = Mock()
    monkeypatch.setattr("app.routers.events.refresh_attendance_points_cache", refresh)
    event_id = create_attendance_ready_event(admin_client)
    other_id = create_attendance_ready_event(admin_client, name="Other event")
    log = log_queries.get_attendable_logs(db_session, event_id)
    other_log = log_queries.get_attendable_logs(db_session, other_id)
    department_log = next(row for row in log_queries.get_logs_by_event_id(db_session, event_id) if row.id != log.id)
    base = seed_refs.member_action.points
    log_queries.create_member_log(db_session, seed_refs.ahmed.id, log.id)
    log_queries.create_member_log(db_session, seed_refs.ahmed.id, other_log.id)
    # Existing adjustments are replaced by the chosen total, not stacked.
    log_queries.create_modification(db_session, log.id, "bonus", 7)
    log_queries.create_modification(db_session, log.id, "discount", 2)
    db_session.flush()
    details = admin_client.get(f"/events/{event_id}/details").json()
    assert details["attendance_points"] == base + 5
    payload = {"event": details["event"], "actions": details["actions"], "attendance_points": chosen}
    for _ in range(2):
        assert_2xx(admin_client.put(f"/events/{event_id}", json=payload))
        assert admin_client.get(f"/events/{event_id}/details").json()["attendance_points"] == chosen
        modifications = list(db_session.scalars(select(Modifications).where(Modifications.log_id == log.id)))
        assert len(modifications) == (0 if chosen == base else 1)
    assert refresh.call_count == 2
    assert log_queries.get_log_points(db_session, other_log.id) == base
    assert log_queries.get_log_points(db_session, department_log.id) == seed_refs.dept_action.points
    semester_id = db_session.get(Events, event_id).semester_id
    assert (
        point_queries.get_member_points_by_id_semester(db_session, semester_id, seed_refs.ahmed.id)["total_points"]
        == chosen + base
    )
    # A later check-in reads the same adjusted log.
    log_queries.create_member_log(db_session, seed_refs.sara.id, log.id)
    assert (
        point_queries.get_member_points_by_id_semester(db_session, semester_id, seed_refs.sara.id)["total_points"]
        == chosen
    )
    payload.pop("attendance_points")
    assert_2xx(admin_client.put(f"/events/{event_id}", json=payload))
    assert log_queries.get_log_points(db_session, log.id) == chosen


def test_edit_attendance_points_back_to_base_removes_adjustment(admin_client, db_session, seed_refs, monkeypatch):
    from app.DB.schema import Modifications

    monkeypatch.setattr("app.routers.events.refresh_attendance_points_cache", lambda: None)
    event_id = create_attendance_ready_event(admin_client)
    details = admin_client.get(f"/events/{event_id}/details").json()
    payload = {"event": details["event"], "actions": details["actions"], "attendance_points": 25}
    assert_2xx(admin_client.put(f"/events/{event_id}", json=payload))
    payload["attendance_points"] = seed_refs.member_action.points
    assert_2xx(admin_client.put(f"/events/{event_id}", json=payload))
    log = log_queries.get_attendable_logs(db_session, event_id)
    assert not list(db_session.scalars(select(Modifications).where(Modifications.log_id == log.id)))


@pytest.mark.parametrize("value", [-1, 1.5, "5", True, 2147483648])
def test_edit_attendance_points_rejects_invalid_values(admin_client, value):
    event_id = create_attendance_ready_event(admin_client)
    details = admin_client.get(f"/events/{event_id}/details").json()
    payload = {"event": details["event"], "actions": details["actions"], "attendance_points": value}
    assert admin_client.put(f"/events/{event_id}", json=payload).status_code == 422


def test_member_cannot_edit_attendance_points(admin_client):
    from app.main import app
    from app.services.permissions.access import Access
    from app.services.permissions.dependencies import get_access

    event_id = create_attendance_ready_event(admin_client)
    details = admin_client.get(f"/events/{event_id}/details").json()
    payload = {"event": details["event"], "actions": details["actions"], "attendance_points": 25}
    app.dependency_overrides[get_access] = lambda: Access()
    assert_forbidden(admin_client.put(f"/events/{event_id}", json=payload))


def test_attendance_count_public(admin_client: TestClient):
    event_id = create_attendance_ready_event(admin_client)
    response = admin_client.get(f"/attendance/{event_id}?type=count")
    assert_2xx(response)
    data = response.json()
    assert "attendance_count" in data
    assert data["attendance_count"] == 0
    assert data["attendance"] is None


def test_attendance_detailed_forbidden_for_member(admin_client: TestClient):
    event_id = create_attendance_ready_event(admin_client)
    from app.main import app
    from app.services.permissions.access import Access
    from app.services.permissions.dependencies import get_access

    # A signed-in regular user: not on this semester's roster.
    app.dependency_overrides[get_access] = lambda: Access()
    response = admin_client.get(f"/attendance/{event_id}?type=detailed")
    assert_forbidden(response)


def test_attendance_me_authenticated(admin_client: TestClient, db_session: Session):
    event_id = create_attendance_ready_event(admin_client)
    create_test_member(db_session)
    response = admin_client.get(f"/attendance/{event_id}?type=me")
    assert_2xx(response)


def test_attendance_me_returns_own_attendance(admin_client: TestClient, db_session: Session, seed_refs):
    event_id = create_attendance_ready_event(admin_client)
    member = create_test_member(db_session)
    log_id = get_member_log_id(db_session, event_id, seed_refs.member_action.id)
    member_log = MembersLogs(member_id=member.id, log_id=log_id, date=datetime.now())
    db_session.add(member_log)
    db_session.commit()
    response = admin_client.get(f"/attendance/{event_id}?type=me")
    assert_2xx(response)
    data = response.json()
    assert data["attendance_count"] == 1
    assert len(data["attendance"]) == 1


def test_attendance_count_with_day_param(admin_client: TestClient):
    event_id = create_attendance_ready_event(admin_client)
    response = admin_client.get(f"/attendance/{event_id}?type=count&day=1")
    assert_2xx(response)
    assert response.json()["attendance_count"] == 0


def test_attendance_day_out_of_range(admin_client: TestClient):
    event_id = create_attendance_ready_event(admin_client)
    response = admin_client.get(f"/attendance/{event_id}?type=count&day=999")
    assert_not_found(response)


# === remove_attendance_manual tests ===


def test_remove_attendance_success(admin_client: TestClient, db_session: Session, seed_refs, outbound):
    event_id = create_attendance_ready_event(admin_client)
    log_id = get_member_log_id(db_session, event_id, seed_refs.member_action.id)
    event = db_session.query(Events).filter(Events.id == event_id).first()
    assert event is not None
    target_date = event.start_datetime
    member_log = MembersLogs(member_id=seed_refs.ahmed.id, log_id=log_id, date=target_date)
    db_session.add(member_log)
    db_session.commit()
    outbound.calls.clear()
    response = admin_client.request(
        "DELETE",
        f"/attendance/{event_id}/manual",
        content=json.dumps({"member_ids": [seed_refs.ahmed.id], "day": 1}),
        headers={"Content-Type": "application/json"},
    )
    assert_2xx(response)
    assert outbound.one("/api/revalidate").params["tag"] == "points"
    data = response.json()
    assert data["success"] == 1
    assert data["failed"] == 0


def test_remove_attendance_member_not_found(admin_client: TestClient):
    event_id = create_attendance_ready_event(admin_client)
    response = admin_client.request(
        "DELETE",
        f"/attendance/{event_id}/manual",
        content=json.dumps({"member_ids": [9999], "day": 1}),
        headers={"Content-Type": "application/json"},
    )
    assert_2xx(response)
    data = response.json()
    assert data["success"] == 0
    assert data["failed"] == 1


def test_remove_attendance_event_not_found(admin_client: TestClient):
    response = admin_client.request(
        "DELETE",
        "/attendance/9999/manual",
        content=json.dumps({"member_ids": [1], "day": 1}),
        headers={"Content-Type": "application/json"},
    )
    assert_not_found(response)


# === mark_attendance_manual tests ===


def test_manual_mark_success(admin_client: TestClient, db_session: Session, seed_refs, outbound):
    event_id = create_attendance_ready_event(admin_client)
    log_id = get_member_log_id(db_session, event_id, seed_refs.member_action.id)
    assert log_id is not None, "Event should have a member log"
    outbound.calls.clear()
    response = admin_client.post(
        f"/attendance/{event_id}/manual", json={"member_ids": [seed_refs.ahmed.id, seed_refs.sara.id], "day": 1}
    )
    assert_2xx(response)
    assert outbound.one("/api/revalidate").params["tag"] == "points"
    data = response.json()
    assert data["success"] == 2
    assert data["failed"] == 0


def test_failed_points_cache_reset_preserves_attendance(admin_client: TestClient, seed_refs, outbound, caplog):
    event_id = create_attendance_ready_event(admin_client)
    outbound.calls.clear()
    outbound.stub("/api/revalidate", status_code=503)

    response = admin_client.post(f"/attendance/{event_id}/manual", json={"member_ids": [seed_refs.ahmed.id], "day": 1})

    assert_2xx(response)
    assert response.json()["success"] == 1
    assert outbound.one("/api/revalidate").params["tag"] == "points"
    assert "Attendance points cache reset failed" in caplog.text
    attendance = admin_client.get(f"/attendance/{event_id}?type=count")
    assert attendance.json()["attendance_count"] == 1


def test_manual_mark_event_cancelled(admin_client: TestClient, seed_refs):
    event_id = create_attendance_ready_event(admin_client)
    close_response = admin_client.put(f"/events/{event_id}/status", json={"status": "cancelled"})
    assert_2xx(close_response)
    response = admin_client.post(f"/attendance/{event_id}/manual", json={"member_ids": [seed_refs.ahmed.id], "day": 1})
    assert_bad_request(response)
    assert response.json()["code"] == "event_not_published"


def test_manual_mark_member_not_found(admin_client: TestClient):
    event_id = create_attendance_ready_event(admin_client)
    response = admin_client.post(f"/attendance/{event_id}/manual", json={"member_ids": [9999], "day": 1})
    assert_2xx(response)
    data = response.json()
    assert data["success"] == 0
    assert data["failed"] == 1


def test_manual_mark_day_out_of_range(admin_client: TestClient, seed_refs):
    event_id = create_attendance_ready_event(admin_client)
    response = admin_client.post(
        f"/attendance/{event_id}/manual", json={"member_ids": [seed_refs.ahmed.id], "day": 999}
    )
    assert_2xx(response)
    data = response.json()
    assert data["success"] == 0
    assert data["failed"] == 1


# === backfill_attendance tests ===


def test_backfill_existing_members(admin_client: TestClient, seed_refs, outbound):
    event_id = create_attendance_ready_event(admin_client)
    members_payload = [
        {
            "name": "Test",
            "email": "test@test.com",
            "phone_number": "0501111111",
            "uni_id": seed_refs.ahmed.uni_id,
            "gender": "Male",
            "uni_level": 3,
            "uni_college": "Engineering",
        },
        {
            "name": "Test2",
            "email": "test2@test.com",
            "phone_number": "0502222222",
            "uni_id": seed_refs.sara.uni_id,
            "gender": "Female",
            "uni_level": 4,
            "uni_college": "Science",
        },
    ]
    outbound.calls.clear()
    response = admin_client.post(f"/attendance/{event_id}/backfill", json={"members": members_payload, "day": 1})
    assert_2xx(response)
    assert outbound.one("/api/revalidate").params["tag"] == "points"
    data = response.json()
    assert data["existing_count"] == 2
    assert data["created_count"] == 0
    assert data["marked_count"] == 2

    repeated = admin_client.post(f"/attendance/{event_id}/backfill", json={"members": members_payload, "day": 1})
    assert_2xx(repeated)
    assert repeated.json()["marked_count"] == 0
    assert len(outbound.to("/api/revalidate")) == 1


def test_backfill_creates_new_members(admin_client: TestClient):
    event_id = create_attendance_ready_event(admin_client)
    members_payload = [
        {
            "name": "New Member",
            "email": "new@test.com",
            "phone_number": "0503333333",
            "uni_id": "333333333",
            "gender": "Male",
            "uni_level": 2,
            "uni_college": "Business",
        }
    ]
    response = admin_client.post(f"/attendance/{event_id}/backfill", json={"members": members_payload, "day": 1})
    assert_2xx(response)
    data = response.json()
    assert data["existing_count"] == 0
    assert data["created_count"] == 1
    assert data["marked_count"] == 1


def test_backfill_day_out_of_range(admin_client: TestClient):
    event_id = create_attendance_ready_event(admin_client)
    response = admin_client.post(f"/attendance/{event_id}/backfill", json={"members": [], "day": 999})
    assert_bad_request(response)


def test_backfill_event_not_found(admin_client: TestClient):
    response = admin_client.post("/attendance/9999/backfill", json={"members": [], "day": 1})
    assert_not_found(response)


# === attendable actions ===


def test_tournament_participation_is_attendable(admin_client: TestClient, db_session: Session):
    """GDG-47: an event built on the tournament pair (105, 108) 500'd on every
    attendance route. Runs the real lookup, not the module's patched one."""
    from app.DB.schema import Actions, ActionsActionType

    db_session.add(
        Actions(
            id=108,
            action_name="tournament participation",
            points=5,
            action_type=ActionsActionType.BONUS,
            ar_action_name="مشاركة في بطولة",
        )
    )
    event_id = create_attendance_ready_event(admin_client, form_type="none")
    db_session.add(Logs(event_id=event_id, action_id=108, points=5))
    db_session.commit()

    log = _original_get_attendable_logs(db_session, event_id)
    assert log is not None
    assert log.action_id == 108


# === mark_attendance tests ===


def test_mark_attendance_success(admin_client: TestClient, clerk_client: TestClient, db_session: Session, outbound):
    event_id = create_ongoing_event(admin_client, form_type="none")
    create_test_member(db_session)
    token = make_attendance_token(event_id)
    outbound.calls.clear()
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_2xx(response)
    assert outbound.one("/api/revalidate").params["tag"] == "points"
    attendance_response = clerk_client.get(f"/attendance/{event_id}?type=me")
    assert_2xx(attendance_response)
    assert attendance_response.json()["attendance_count"] == 1


def test_mark_attendance_no_token(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    event_id = create_attendance_ready_event(admin_client, form_type="none")
    create_test_member(db_session)
    response = clerk_client.post(f"/attendance/{event_id}")
    assert_bad_request(response)


def test_mark_attendance_invalid_token(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    event_id = create_attendance_ready_event(admin_client, form_type="none")
    create_test_member(db_session)
    response = clerk_client.post(f"/attendance/{event_id}?token=invalid_token")
    assert response.status_code == 400


def test_mark_attendance_wrong_event_in_token(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    event_id = create_attendance_ready_event(admin_client, form_type="none")
    create_test_member(db_session)
    token = make_attendance_token(9999)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_bad_request(response)


def test_mark_attendance_expired_token(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    event_id = create_attendance_ready_event(admin_client, form_type="none")
    create_test_member(db_session)
    token = make_attendance_token(event_id, expires_in_hours=-1)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert response.status_code == 401


def test_mark_attendance_already_marked_today(
    clerk_client: TestClient, admin_client: TestClient, db_session: Session, seed_refs
):
    event_id = create_ongoing_event(admin_client, form_type="none")
    member = create_test_member(db_session)
    log_id = get_member_log_id(db_session, event_id, seed_refs.member_action.id)
    existing_log = MembersLogs(member_id=member.id, log_id=log_id, date=datetime.now())
    db_session.add(existing_log)
    db_session.commit()
    token = make_attendance_token(event_id)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_bad_request(response)
    assert response.json() == {"detail": "!انت سجلت حضورك لهذا الحدث اليوم", "code": "already_checked_in"}


def test_mark_attendance_duplicate_guard_disabled_allows_second_mark(
    clerk_client: TestClient, admin_client: TestClient, db_session: Session, seed_refs
):
    event_id = create_ongoing_event(admin_client, form_type="none")
    member = create_test_member(db_session)
    log_id = get_member_log_id(db_session, event_id, seed_refs.member_action.id)
    # Same calendar day but a distinct second, since `members_logs` has a unique
    # index on the raw (member_id, log_id, date) tuple at second precision -
    # marking "now" would collide with the endpoint's own insert.
    existing_log = MembersLogs(member_id=member.id, log_id=log_id, date=datetime.now() - timedelta(minutes=1))
    db_session.add(existing_log)
    db_session.commit()
    token = make_attendance_token(event_id, preventDuplicateDailyAttendance=False)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_2xx(response)


def test_mark_attendance_event_not_found(clerk_client: TestClient):
    token = make_attendance_token(9999)
    response = clerk_client.post(f"/attendance/9999?token={token}")
    assert_not_found(response)


# === mark_attendance form type tests ===


def test_mark_form_registration_not_submitted(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    event_id = create_ongoing_event(admin_client, form_type="registration")
    create_test_member(db_session)
    token = make_attendance_token(event_id)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_bad_request(response)
    assert "ما عبيت فورم الحدث" in response.json()["detail"]
    assert response.json()["code"] == "not_registered"


def test_mark_form_registration_guard_disabled_allows_unsubmitted(
    clerk_client: TestClient, admin_client: TestClient, db_session: Session
):
    event_id = create_ongoing_event(admin_client, form_type="registration")
    create_test_member(db_session)
    token = make_attendance_token(event_id, requireAttendanceRegistration=False)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_2xx(response)


def test_mark_form_registration_not_accepted(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    event_id = create_ongoing_event(admin_client, form_type="registration")
    member = create_test_member(db_session)
    form_id = get_form_id(admin_client, event_id)
    create_submission(db_session, form_id=form_id, member_id=member.id, is_accepted=0)
    token = make_attendance_token(event_id)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_bad_request(response)
    assert "ما انقبلت في الحدث" in response.json()["detail"]
    assert response.json()["code"] == "not_accepted"


def test_mark_form_registration_accepted(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    event_id = create_ongoing_event(admin_client, form_type="registration")
    member = create_test_member(db_session)
    form_id = get_form_id(admin_client, event_id)
    create_submission(db_session, form_id=form_id, member_id=member.id, is_accepted=1)
    token = make_attendance_token(event_id)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_2xx(response)
    attendance_response = clerk_client.get(f"/attendance/{event_id}?type=me")
    assert_2xx(attendance_response)
    assert attendance_response.json()["attendance_count"] == 1


def test_mark_form_google_not_submitted(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    event_id = create_ongoing_event(admin_client, form_type="google")
    create_test_member(db_session)
    token = make_attendance_token(event_id)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_bad_request(response)
    assert "ما عبيت فورم الحدث" in response.json()["detail"]
    assert response.json()["code"] == "not_registered"


def test_mark_form_google_not_accepted(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    event_id = create_ongoing_event(admin_client, form_type="google")
    member = create_test_member(db_session)
    form_id = get_form_id(admin_client, event_id)
    create_submission(db_session, form_id=form_id, member_id=member.id, is_accepted=0, submission_type="google")
    token = make_attendance_token(event_id)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_bad_request(response)
    assert "ما انقبلت في الحدث" in response.json()["detail"]
    assert response.json()["code"] == "not_accepted"


def test_mark_form_google_accepted(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    event_id = create_ongoing_event(admin_client, form_type="google")
    member = create_test_member(db_session)
    form_id = get_form_id(admin_client, event_id)
    create_submission(db_session, form_id=form_id, member_id=member.id, is_accepted=1, submission_type="google")
    token = make_attendance_token(event_id)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_2xx(response)
    attendance_response = clerk_client.get(f"/attendance/{event_id}?type=me")
    assert_2xx(attendance_response)
    assert attendance_response.json()["attendance_count"] == 1


# === mark_attendance event date validation tests ===


def test_mark_attendance_event_in_progress(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    now = datetime.now()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    end = now.replace(hour=23, minute=59, second=59, microsecond=0) + timedelta(days=1)
    event_id = create_attendance_ready_event(
        admin_client, form_type="none", start_datetime=start.isoformat(), end_datetime=end.isoformat()
    )
    create_test_member(db_session)
    token = make_attendance_token(event_id)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_2xx(response)


def test_mark_attendance_event_ended_yesterday(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    start = "2025-09-01T00:00:00"
    end = "2025-09-02T23:59:59"
    event_id = create_attendance_ready_event(admin_client, form_type="none", start_datetime=start, end_datetime=end)
    create_test_member(db_session)
    token = make_attendance_token(event_id)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_bad_request(response)
    assert response.json() == {"detail": "لا يمكنك تسجيل الحضور خارج فترة الحدث", "code": "outside_event_dates"}


def test_mark_attendance_time_window_guard_disabled_allows_ended_event(
    clerk_client: TestClient, admin_client: TestClient, db_session: Session
):
    start = "2025-09-01T00:00:00"
    end = "2025-09-02T23:59:59"
    event_id = create_attendance_ready_event(admin_client, form_type="none", start_datetime=start, end_datetime=end)
    create_test_member(db_session)
    token = make_attendance_token(event_id, requireAttendanceTimeWindow=False)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_2xx(response)


def test_mark_attendance_event_starts_tomorrow(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    now = datetime.now()
    start = (now + timedelta(days=2)).isoformat()
    end = (now + timedelta(days=3)).isoformat()
    event_id = create_attendance_ready_event(admin_client, form_type="none", start_datetime=start, end_datetime=end)
    create_test_member(db_session)
    token = make_attendance_token(event_id)
    response = clerk_client.post(f"/attendance/{event_id}?token={token}")
    assert_bad_request(response)
    assert response.json() == {"detail": "لا يمكنك تسجيل الحضور خارج فترة الحدث", "code": "outside_event_dates"}


def test_mark_attendance_early_hours_last_day(clerk_client: TestClient, admin_client: TestClient, db_session: Session):
    now = datetime.now()
    event_start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=2)
    event_end = now.replace(hour=23, minute=59, second=59, microsecond=0)
    event_id = create_attendance_ready_event(
        admin_client, form_type="none", start_datetime=event_start.isoformat(), end_datetime=event_end.isoformat()
    )
    create_test_member(db_session)
    # Simulate marking at 2 AM - the effective date should still be yesterday (last day of event)
    early_am = datetime(now.year, now.month, now.day, 2, 0, 0)
    with patch("app.routers.attendance.datetime") as mock_dt:
        mock_dt.now.return_value = early_am
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        token = make_attendance_token(event_id)
        response = clerk_client.post(f"/attendance/{event_id}?token={token}")
        assert_2xx(response)


def test_mark_attendance_early_hours_past_event(
    clerk_client: TestClient, admin_client: TestClient, db_session: Session
):
    now = datetime.now()
    event_start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=3)
    event_end = now.replace(hour=23, minute=59, second=59, microsecond=0) - timedelta(days=1)
    event_id = create_attendance_ready_event(
        admin_client, form_type="none", start_datetime=event_start.isoformat(), end_datetime=event_end.isoformat()
    )
    create_test_member(db_session)
    # Simulate marking at 2 AM today when event ended yesterday
    # Effective date via threshold (2 AM → yesterday) = last day of event → should succeed
    early_am_today = datetime(now.year, now.month, now.day, 2, 0, 0)
    with patch("app.routers.attendance.datetime") as mock_dt:
        mock_dt.now.return_value = early_am_today
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        token = make_attendance_token(event_id)
        response = clerk_client.post(f"/attendance/{event_id}?token={token}")
        assert_2xx(response)


def test_attendance_an_admin_takes_or_removes_is_in_the_event_history(admin_client: TestClient, seed_refs):
    event_id = create_attendance_ready_event(admin_client)
    admin_client.post(f"/attendance/{event_id}/manual", json={"member_ids": [seed_refs.ahmed.id], "day": 1})
    admin_client.request(
        "DELETE", f"/attendance/{event_id}/manual", json={"member_ids": [seed_refs.ahmed.id], "day": 1}
    )
    items = admin_client.get(f"/events/{event_id}/history").json()["items"]
    ahmed = {"member_id": seed_refs.ahmed.id, "name": seed_refs.ahmed.name}
    assert [(i["action"], i["details"]) for i in items[-2:]] == [
        ("attendance_marked", {"days": [1], "members": [ahmed]}),
        ("attendance_removed", {"day": 1, "members": [ahmed]}),
    ]


# === the check-in's answer (the member app shows it) ===


def test_a_check_in_answers_with_the_day_and_the_points(clerk_client: TestClient, admin_client: TestClient, db_session):
    event_id = create_ongoing_event(admin_client, form_type="none", days=3)
    create_test_member(db_session)

    response = clerk_client.post(f"/attendance/{event_id}?token={make_attendance_token(event_id)}")

    assert_2xx(response)
    # The event started yesterday and runs three more days: today is day 2 of 5
    # (day 1 before 06:00, which still counts as yesterday). The seeded member
    # action is worth 5 points.
    yesterday = (datetime.now() - timedelta(days=1)).date()
    day = (get_effective_date(datetime.now(), 6) - yesterday).days + 1
    assert response.json() == {"status": "marked", "event_id": event_id, "day": day, "total_days": 5, "points": 5}


def test_a_check_in_counts_the_logs_bonus_and_discount(
    clerk_client: TestClient, admin_client: TestClient, db_session, seed_refs
):
    event_id = create_ongoing_event(admin_client, form_type="none")
    create_test_member(db_session)
    log_id = get_member_log_id(db_session, event_id, seed_refs.member_action.id)
    assert log_id is not None
    log_queries.create_modification(db_session, log_id, "bonus", 3)
    log_queries.create_modification(db_session, log_id, "discount", 1)
    db_session.commit()

    response = clerk_client.post(f"/attendance/{event_id}?token={make_attendance_token(event_id)}")

    assert_2xx(response)
    assert response.json()["points"] == 5 + 3 - 1


def test_a_check_in_outside_the_dates_allowed_by_the_token_has_no_day(
    clerk_client: TestClient, admin_client: TestClient, db_session
):
    event_id = create_attendance_ready_event(
        admin_client, form_type="none", start_datetime="2025-09-01T00:00:00", end_datetime="2025-09-02T23:59:59"
    )
    create_test_member(db_session)
    token = make_attendance_token(event_id, requireAttendanceTimeWindow=False)

    response = clerk_client.post(f"/attendance/{event_id}?token={token}")

    assert_2xx(response)
    assert (response.json()["day"], response.json()["total_days"]) == (None, 2)


def test_a_check_in_at_2am_counts_for_the_day_before(clerk_client: TestClient, admin_client: TestClient, db_session):
    now = datetime.now()
    event_start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=2)
    event_end = now.replace(hour=23, minute=59, second=59, microsecond=0)
    event_id = create_attendance_ready_event(
        admin_client, form_type="none", start_datetime=event_start.isoformat(), end_datetime=event_end.isoformat()
    )
    create_test_member(db_session)
    with patch("app.routers.attendance.datetime") as mock_dt:
        mock_dt.now.return_value = datetime(now.year, now.month, now.day, 2, 0, 0)
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        response = clerk_client.post(f"/attendance/{event_id}?token={make_attendance_token(event_id)}")

    assert_2xx(response)
    assert (response.json()["day"], response.json()["total_days"]) == (2, 3)


def test_token_refusals_keep_their_codes(clerk_client: TestClient, admin_client: TestClient, db_session):
    """401 token codes are not session errors: the app must not sign the member out on them."""
    event_id = create_ongoing_event(admin_client, form_type="none")
    create_test_member(db_session)

    expired = clerk_client.post(f"/attendance/{event_id}?token={make_attendance_token(event_id, expires_in_hours=-1)}")
    absent = clerk_client.post(f"/attendance/{event_id}")

    assert (expired.status_code, expired.json()["code"]) == (401, "token_expired")
    assert (absent.status_code, absent.json()["code"]) == (400, "token_absent")


# === staff card scans and the card QR's signature ===

CARD_QR_SECRET = "test-card-qr-secret-0123456789abcdef"


def scannable_member(db_session: Session) -> str:
    """A member with a card; returns the card's uuid."""
    from app.DB.wallet import get_or_create_member_profile

    member = create_test_member(db_session)
    profile = get_or_create_member_profile(db_session, member.id)
    db_session.commit()
    return profile.uuid


def scan(client: TestClient, event_id: int, uuid: str, **body):
    return client.post(f"/attendance/{event_id}/scan", json={"uuid": uuid, "day": 1, **body})


def test_a_signed_card_scans(admin_client: TestClient, db_session, monkeypatch, outbound):
    from app.services.card_qr import card_signature

    monkeypatch.setenv("CARD_QR_SECRET", CARD_QR_SECRET)
    event_id = create_attendance_ready_event(admin_client)
    uuid = scannable_member(db_session)

    outbound.calls.clear()
    response = scan(admin_client, event_id, uuid, sig=card_signature(uuid))

    assert_2xx(response)
    assert outbound.one("/api/revalidate").params["tag"] == "points"
    assert response.json()["status"] == "marked"


def test_a_wrong_signature_is_refused_even_while_signatures_are_optional(
    admin_client: TestClient, db_session, monkeypatch
):
    """A QR made from someone's public /p/ link with a made-up s= never passes."""
    monkeypatch.setenv("CARD_QR_SECRET", CARD_QR_SECRET)
    event_id = create_attendance_ready_event(admin_client)
    uuid = scannable_member(db_session)

    response = scan(admin_client, event_id, uuid, sig="AAAAAAAAAAAAAAAA")

    assert response.status_code == 403
    assert response.json()["code"] == "card_signature_invalid"
    attendance = admin_client.get(f"/attendance/{event_id}?type=count").json()
    assert attendance["attendance_count"] == 0


def test_an_unsigned_card_scans_until_signatures_are_required(admin_client: TestClient, db_session, monkeypatch):
    monkeypatch.setenv("CARD_QR_SECRET", CARD_QR_SECRET)
    event_id = create_attendance_ready_event(admin_client)
    uuid = scannable_member(db_session)

    assert_2xx(scan(admin_client, event_id, uuid))


def test_an_unsigned_card_is_refused_once_signatures_are_required(admin_client: TestClient, db_session, monkeypatch):
    monkeypatch.setenv("CARD_QR_SECRET", CARD_QR_SECRET)
    monkeypatch.setenv("ATTENDANCE_REQUIRE_CARD_SIGNATURE", "true")
    event_id = create_attendance_ready_event(admin_client)
    uuid = scannable_member(db_session)

    response = scan(admin_client, event_id, uuid)

    assert response.status_code == 403
    assert response.json()["code"] == "card_signature_required"


def test_without_a_secret_signatures_are_not_checked(admin_client: TestClient, db_session, monkeypatch):
    """No secret: nothing can be verified, so the scan behaves as before - even if enforcement was switched on."""
    monkeypatch.delenv("CARD_QR_SECRET", raising=False)
    monkeypatch.setenv("ATTENDANCE_REQUIRE_CARD_SIGNATURE", "true")
    event_id = create_attendance_ready_event(admin_client)
    uuid = scannable_member(db_session)

    assert_2xx(scan(admin_client, event_id, uuid, sig="AAAAAAAAAAAAAAAA"))
    assert scan(admin_client, event_id, uuid).json()["status"] == "already_marked"


def test_an_old_scanner_without_sig_still_works(admin_client: TestClient, db_session, monkeypatch):
    monkeypatch.delenv("CARD_QR_SECRET", raising=False)
    event_id = create_attendance_ready_event(admin_client)
    uuid = scannable_member(db_session)

    response = admin_client.post(f"/attendance/{event_id}/scan", json={"uuid": uuid, "day": 1})

    assert_2xx(response)
    assert response.json()["status"] == "marked"
