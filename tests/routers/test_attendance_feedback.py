"""Tests for member feedback on event attendance (GDG-26)."""

from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.DB.schema import Events, EventsLocationType, EventsStatus, Logs, Members, MembersGender, MembersLogs
from app.services.permissions.catalogue import Perm
from tests.access_doubles import ADMIN, StaffEverywhere
from tests.conftest import FAKE_ADMIN_CREDENTIALS, _as
from tests.utils import assert_2xx, assert_forbidden, assert_not_found, assert_unprocessable, semester_id_on


def _make_event(db_session: Session, seed_refs) -> tuple[Events, Logs]:
    sem_id = semester_id_on(db_session, "2026-07-15")
    event = Events(
        name="Feedback Workshop",
        location_type=EventsLocationType.ON_SITE,
        location="Room 101",
        start_datetime=datetime(2026, 7, 15, 10, 0),
        end_datetime=datetime(2026, 7, 15, 12, 0),
        status=EventsStatus.PUBLISHED,
        semester_id=sem_id,
    )
    db_session.add(event)
    db_session.flush()
    log = Logs(event_id=event.id, action_id=seed_refs.member_action.id, points=10)
    db_session.add(log)
    db_session.commit()
    return event, log


def _clerk_member(db_session: Session) -> Members:
    member = Members(
        name="Attending Member",
        email="attending@example.com",
        phone_number="0509998888",
        uni_id="123456789",
        gender=MembersGender.MALE,
        uni_level=5,
        uni_college="Computer",
    )
    db_session.add(member)
    db_session.commit()
    return member


def test_only_attendees_can_submit_and_update_feedback(clerk_client: TestClient, db_session: Session, seed_refs):
    event, log = _make_event(db_session, seed_refs)
    member = _clerk_member(db_session)

    # Not attended yet -> 403
    assert_forbidden(clerk_client.put(f"/attendance/{event.id}/feedback", json={"rating": 5, "comment": "Great"}))
    assert_not_found(clerk_client.get(f"/attendance/{event.id}/feedback/me"))

    # Mark attendance
    db_session.add(MembersLogs(member_id=member.id, log_id=log.id, date=datetime(2026, 7, 15, 10, 15)))
    db_session.commit()

    # Invalid rating -> 422
    assert_unprocessable(clerk_client.put(f"/attendance/{event.id}/feedback", json={"rating": 6}))
    assert_unprocessable(clerk_client.put(f"/attendance/{event.id}/feedback", json={"rating": 0}))

    # Submit feedback
    first = clerk_client.put(
        f"/attendance/{event.id}/feedback", json={"rating": 4, "comment": "  Really helpful session  "}
    )
    assert_2xx(first)
    body = first.json()
    assert body["rating"] == 4
    assert body["comment"] == "Really helpful session"
    assert body["member_id"] == member.id

    # Read own feedback
    me = clerk_client.get(f"/attendance/{event.id}/feedback/me")
    assert_2xx(me)
    assert me.json()["id"] == body["id"]

    # Update feedback (upsert keeps same row id)
    updated = clerk_client.put(f"/attendance/{event.id}/feedback", json={"rating": 5, "comment": "   "})
    assert_2xx(updated)
    assert updated.json()["id"] == body["id"]
    assert updated.json()["rating"] == 5
    assert updated.json()["comment"] is None


def test_staff_views_feedback_summary_with_permission(clerk_client: TestClient, db_session: Session, seed_refs):
    event, log = _make_event(db_session, seed_refs)
    member = _clerk_member(db_session)

    db_session.add_all(
        [
            MembersLogs(member_id=member.id, log_id=log.id, date=datetime(2026, 7, 15, 10, 15)),
            MembersLogs(member_id=seed_refs.sara.id, log_id=log.id, date=datetime(2026, 7, 15, 10, 20)),
        ]
    )
    db_session.commit()

    assert_2xx(clerk_client.put(f"/attendance/{event.id}/feedback", json={"rating": 5, "comment": "Loved it"}))

    # Add second feedback directly for Sara
    from app.DB.attendance_feedback import upsert_member_feedback

    upsert_member_feedback(db_session, event.id, seed_refs.sara.id, 3, "Good pace")
    db_session.commit()

    # Staff without ATTENDANCE_FEEDBACK_VIEW -> 403
    with _as(StaffEverywhere(granted=frozenset()), FAKE_ADMIN_CREDENTIALS):
        assert_forbidden(clerk_client.get(f"/attendance/{event.id}/feedback"))

    # Staff with ATTENDANCE_FEEDBACK_VIEW -> 200 with summary & items
    with _as(StaffEverywhere(granted=frozenset({Perm.ATTENDANCE_FEEDBACK_VIEW})), FAKE_ADMIN_CREDENTIALS):
        resp = clerk_client.get(f"/attendance/{event.id}/feedback")
        assert_2xx(resp)
        summary = resp.json()
        assert summary["event_id"] == event.id
        assert summary["count"] == 2
        assert summary["average_rating"] == 4.0
        assert summary["rating_distribution"] == {"1": 0, "2": 0, "3": 1, "4": 0, "5": 1}
        assert len(summary["items"]) == 2
        assert {item["member_name"] for item in summary["items"]} == {member.name, seed_refs.sara.name}

    # Empty event returns count=0 and average_rating=None
    empty_event, _ = _make_event(db_session, seed_refs)
    with _as(ADMIN, FAKE_ADMIN_CREDENTIALS):
        empty = clerk_client.get(f"/attendance/{empty_event.id}/feedback").json()
        assert empty["count"] == 0
        assert empty["average_rating"] is None
        assert empty["items"] == []


def test_anonymize_member_deletes_their_attendance_feedback(db_session: Session, seed_refs):
    from app.DB.attendance_feedback import list_event_feedback, upsert_member_feedback
    from app.DB.members import anonymize_member

    event, _ = _make_event(db_session, seed_refs)
    member = _clerk_member(db_session)
    upsert_member_feedback(db_session, event.id, member.id, 5, "My phone is 0501234567")
    upsert_member_feedback(db_session, event.id, seed_refs.sara.id, 4, "Keep this")
    db_session.commit()

    anonymize_member(db_session, member)
    db_session.commit()

    remaining = list_event_feedback(db_session, event.id)
    assert [r["member_id"] for r in remaining] == [seed_refs.sara.id]
