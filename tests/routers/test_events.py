import pytest
from datetime import datetime

from fastapi.testclient import TestClient
from tests.factories import make_create_event_payload, make_event
from tests.utils import (
    assert_2xx,
    assert_forbidden,
    assert_not_found,
    assert_bad_request,
    link_google_form,
    semester_id_on,
)
from app.DB.schema import Events, Submissions
from app.main import app
from app.services.permissions.access import Access
from app.services.permissions.dependencies import get_access
from tests.event_support import attend, days


def test_authorized_create_event(admin_client: TestClient):
    response = admin_client.post("/events", json=make_create_event_payload())
    assert_2xx(response)
    body = response.json()
    assert body["name"] == "my event", f"Expected event name 'my event' but got '{body['name']}'"


def test_creating_an_event_records_the_caller_as_responsible_and_creator(admin_client: TestClient, db_session):
    event_id = admin_client.post("/events", json=make_create_event_payload()).json()["id"]
    me = admin_client.get("/members/me").json()

    details = admin_client.get(f"/events/{event_id}/details").json()
    person = {"member_id": me["id"], "name": me["name"]}
    assert details["responsible"] == person
    assert details["created_by"] == person
    # The public event route, which the leaderboard app reads, names nobody.
    assert "responsible" not in admin_client.get(f"/events/{event_id}").json()


def test_an_event_without_a_recorded_creator_shows_nobody(admin_client: TestClient, db_session):
    event_id = admin_client.post("/events", json=make_create_event_payload()).json()["id"]
    event = db_session.get(Events, event_id)
    event.responsible_member_id = event.created_by = None
    db_session.flush()

    details = admin_client.get(f"/events/{event_id}/details").json()
    assert details["responsible"] is None
    assert details["created_by"] is None


def test_unauthorized_create_event(clerk_client: TestClient):
    response = clerk_client.post("/events", json=make_create_event_payload())
    assert_forbidden(response)


def test_update_event_status(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload()).json()
    update_response = admin_client.put(f"/events/{event['id']}/status", json={"status": "published"})
    assert_2xx(update_response)
    body = update_response.json()
    assert body["status"] == "published"
    assert body["published_at"] is not None
    assert body["cancelled_at"] is None


def test_publishing_event_publishes_its_attached_google_form(admin_client: TestClient, db_session, monkeypatch):
    """Copying a form does not carry over "accepting responses" - publishing the
    event with open_registration=True must also publish the Google Form, or members hit a dead form."""
    from app.routers import events as events_router

    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        events_router,
        "set_form_publish_state",
        lambda google_form_id, is_published: calls.append((google_form_id, is_published)),
    )

    event = admin_client.post("/events", json=make_create_event_payload(form_type="google")).json()
    form_id = admin_client.get(f"/events/{event['id']}/form").json()["id"]
    link_google_form(db_session, form_id, "gform-123")

    open_response = admin_client.put(
        f"/events/{event['id']}/status", json={"status": "published", "open_registration": True}
    )
    assert_2xx(open_response)
    assert calls == [("gform-123", True)]

    draft_response = admin_client.put(f"/events/{event['id']}/status", json={"status": "draft"})
    assert_2xx(draft_response)
    assert calls == [("gform-123", True), ("gform-123", False)]


def test_publishing_event_without_google_form_does_not_call_forms_api(admin_client: TestClient, monkeypatch):
    from app.routers import events as events_router

    calls: list[tuple] = []
    monkeypatch.setattr(events_router, "set_form_publish_state", lambda *args, **kwargs: calls.append((args, kwargs)))

    event = admin_client.post("/events", json=make_create_event_payload(form_type="registration")).json()
    response = admin_client.put(
        f"/events/{event['id']}/status", json={"status": "published", "open_registration": True}
    )
    assert_2xx(response)
    assert calls == []


def test_google_publish_failure_does_not_block_the_status_change(admin_client: TestClient, db_session, monkeypatch):
    """The Forms API call is best-effort: the event's own status is the source of truth,
    so a Google API failure must not stop the admin from opening/closing the event."""
    from app.routers import events as events_router

    def failing_publish(google_form_id, is_published):
        raise RuntimeError("Google API unavailable")

    monkeypatch.setattr(events_router, "set_form_publish_state", failing_publish)

    event = admin_client.post("/events", json=make_create_event_payload(form_type="google")).json()
    form_id = admin_client.get(f"/events/{event['id']}/form").json()["id"]
    link_google_form(db_session, form_id, "gform-789")

    open_response = admin_client.put(
        f"/events/{event['id']}/status", json={"status": "published", "open_registration": True}
    )
    assert_2xx(open_response)

    changed = admin_client.get(f"/events/{event['id']}")
    assert changed.json()["status"] == "published"


def test_transitions_among_non_open_statuses_do_not_touch_the_form(admin_client: TestClient, db_session, monkeypatch):
    """Once registration is already closed, cancelling must not call the Forms API again."""
    from app.routers import events as events_router

    calls: list[tuple] = []
    monkeypatch.setattr(events_router, "set_form_publish_state", lambda *args, **kwargs: calls.append((args, kwargs)))

    event = admin_client.post("/events", json=make_create_event_payload(form_type="google")).json()
    form_id = admin_client.get(f"/events/{event['id']}/form").json()["id"]
    link_google_form(db_session, form_id, "gform-456")
    admin_client.put(f"/events/{event['id']}/status", json={"status": "published", "open_registration": True})
    admin_client.put(f"/events/{event['id']}/registration", json={"registration_status": "closed"})
    calls.clear()

    admin_client.put(f"/events/{event['id']}/status", json={"status": "cancelled"})
    assert calls == []


def test_points_admin_create_event(admin_client: TestClient, seed_refs):
    event = admin_client.post("/events", json=make_create_event_payload(seed_refs=seed_refs)).json()
    admin_client.put(f"/events/{event['id']}/status", json={"status": "published"})

    points_response = admin_client.get(f"/points/departments/{seed_refs.dept_business.id}")
    assert_2xx(points_response)
    points_body = points_response.json()
    assert points_body["department"]["total_points"] == seed_refs.dept_action.points, (
        f"Expected {seed_refs.dept_action.points} points for department, "
        f"got {points_body['department']['total_points']}"
    )


def test_get_all_events(admin_client: TestClient):
    event_1 = admin_client.post("/events", json=make_create_event_payload())
    event_2 = admin_client.post("/events", json=make_create_event_payload(event=make_event(name="another event")))
    event_3 = admin_client.post(
        "/events",
        json=make_create_event_payload(
            event=make_event(
                name="yet another event", start_datetime="2026-06-29T00:00:00", end_datetime="2026-07-02T00:00:00"
            )
        ),
    )
    assert_2xx(event_1)
    assert_2xx(event_2)
    assert_2xx(event_3)

    get_response = admin_client.get("/events")
    assert_2xx(get_response)
    events = get_response.json()
    assert len(events) == 3, f"Expected exactly three events in the response, but got {len(events)}"

    data = event_3.json()
    assert data["name"] == "yet another event"
    assert data["start_datetime"] == "2026-06-29T00:00:00"
    assert data["end_datetime"] == "2026-07-02T00:00:00"


def test_get_event_by_id(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload()).json()
    get_response = admin_client.get(f"/events/{event['id']}")
    assert_2xx(get_response)
    assert get_response.json()["id"] == event["id"]


def test_get_nonexistent_event(admin_client: TestClient):
    get_response = admin_client.get("/events/9999")
    assert_not_found(get_response)


def test_get_event_form(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload(form_type="google")).json()
    form_response = admin_client.get(f"/events/{event['id']}/form")
    assert_2xx(form_response)
    assert form_response.json()["form_type"] == "google"


def test_get_event_form_nonexistent_event(admin_client: TestClient):
    form_response = admin_client.get("/events/9999/form")
    assert_not_found(form_response)
    assert form_response.json()["detail"].startswith("Event")


def test_get_event_details(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload(form_type="google")).json()
    details_response = admin_client.get(f"/events/{event['id']}/details")
    assert_2xx(details_response)
    body = details_response.json()
    assert "event" in body
    assert "actions" in body
    assert body["event"]["id"] == event["id"]
    assert body["event"]["name"] == "my event"
    assert len(body["actions"]) == 2


def test_update_event(admin_client: TestClient, seed_refs):
    event = admin_client.post(
        "/events", json=make_create_event_payload(seed_refs=seed_refs, department_id=seed_refs.dept_business.id)
    ).json()
    admin_client.put(f"/events/{event['id']}/status", json={"status": "published"})

    dept1_response = admin_client.get(f"/points/departments/{seed_refs.dept_business.id}")
    assert_2xx(dept1_response)
    assert dept1_response.json()["department"]["total_points"] == seed_refs.dept_action.points

    details = admin_client.get(f"/events/{event['id']}/details").json()
    actions = details["actions"]

    update_payload = {
        "event": make_event(
            name="my event",
            start_datetime="2026-06-29T00:00:00",
            end_datetime="2026-07-01T00:00:00",
            status="published",
        ),
        "actions": [
            {
                "action_id": actions[0]["action_id"],
                "ar_action_name": actions[0]["ar_action_name"],
                "department_id": seed_refs.dept_design.id,
            },
            actions[1],
        ],
    }
    update_response = admin_client.put(f"/events/{event['id']}", json=update_payload)
    assert_2xx(update_response)
    updated = update_response.json()
    assert updated["start_datetime"] == "2026-06-29T00:00:00"
    assert updated["end_datetime"] == "2026-07-01T00:00:00"

    dept1_after = admin_client.get(f"/points/departments/{seed_refs.dept_business.id}")
    assert_2xx(dept1_after)
    assert dept1_after.json()["department"]["total_points"] == 0

    dept2_response = admin_client.get(f"/points/departments/{seed_refs.dept_design.id}")
    assert_2xx(dept2_response)
    assert dept2_response.json()["department"]["total_points"] == seed_refs.dept_action.points * 3


def test_unauthorized_update_event(clerk_client: TestClient, db_session):
    event = Events(
        name="test event",
        description="test description",
        days=days(datetime(2026, 3, 1, 0, 0, 0), datetime(2026, 3, 2, 0, 0)),
        semester_id=semester_id_on(db_session, "2026-03-02"),
        status="draft",
        location_type="on-site",
        location="the moon",
    )
    db_session.add(event)
    db_session.commit()

    update_payload = {
        "event": make_event(
            name="updated event",
            start_datetime="2026-03-01T00:00:00",
            end_datetime="2026-03-02T00:00:00",
            status="draft",
        ),
        "actions": [],
    }
    update_response = clerk_client.put(f"/events/{event.id}", json=update_payload)
    assert_forbidden(update_response)


def test_delete_event(super_admin_client: TestClient, seed_refs):
    admin_client = super_admin_client
    event = admin_client.post("/events", json=make_create_event_payload(seed_refs=seed_refs)).json()
    admin_client.put(f"/events/{event['id']}/status", json={"status": "published"})

    points_response = admin_client.get(f"/points/departments/{seed_refs.dept_business.id}")
    assert_2xx(points_response)
    assert points_response.json()["department"]["total_points"] == seed_refs.dept_action.points

    admin_client.put(f"/events/{event['id']}/status", json={"status": "draft"})
    delete_response = admin_client.delete(f"/events/{event['id']}")
    assert_2xx(delete_response)
    assert delete_response.json()["detail"] == "Event deleted successfully"

    assert_not_found(admin_client.get(f"/events/{event['id']}"))

    points_after = admin_client.get(f"/points/departments/{seed_refs.dept_business.id}")
    assert_2xx(points_after)
    assert points_after.json()["department"]["total_points"] == 0


def test_unauthorized_delete_event(clerk_client: TestClient, db_session):
    event = Events(
        name="test event",
        description="test description",
        days=days(datetime(2026, 3, 1, 0, 0, 0), datetime(2026, 3, 2, 0, 0)),
        semester_id=semester_id_on(db_session, "2026-03-02"),
        status="draft",
        location_type="on-site",
        location="the moon",
    )
    db_session.add(event)
    db_session.commit()

    delete_response = clerk_client.delete(f"/events/{event.id}")
    assert_forbidden(delete_response)


def test_get_submissions_by_event(admin_client: TestClient, db_session, seed_refs):
    event = admin_client.post("/events", json=make_create_event_payload(form_type="registration")).json()
    form_response = admin_client.get(f"/events/{event['id']}/form")
    assert_2xx(form_response)
    form_id = form_response.json()["id"]

    db_session.add(
        Submissions(
            form_id=form_id, member_id=seed_refs.ahmed.id, submission_type="registration", is_accepted=0, is_invited=0
        )
    )
    db_session.add(
        Submissions(
            form_id=form_id, member_id=seed_refs.sara.id, submission_type="registration", is_accepted=1, is_invited=0
        )
    )
    db_session.commit()

    submissions_response = admin_client.get(f"/events/submissions/{event['id']}")
    assert_2xx(submissions_response)
    submissions = submissions_response.json()
    assert len(submissions) == 2

    s1 = next(s for s in submissions if s["member"]["id"] == seed_refs.ahmed.id)
    assert s1["submission_type"] == "registration"
    assert s1["is_accepted"] is False
    assert s1["member"]["name"] == seed_refs.ahmed.name

    s2 = next(s for s in submissions if s["member"]["id"] == seed_refs.sara.id)
    assert s2["submission_type"] == "registration"
    assert s2["is_accepted"] is True
    assert s2["member"]["name"] == seed_refs.sara.name


def test_get_submissions_empty(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload(form_type="google")).json()
    submissions_response = admin_client.get(f"/events/submissions/{event['id']}")
    assert_2xx(submissions_response)
    assert submissions_response.json() == []


def test_get_events_unknown_semester(admin_client: TestClient):
    response = admin_client.get("/events?semester=999")
    assert_not_found(response)
    assert "not found" in response.json()["detail"].lower()


def test_get_events_non_numeric_semester(admin_client: TestClient):
    response = admin_client.get("/events?semester=fall")
    assert_bad_request(response)
    assert "not found" in response.json()["detail"].lower()


def test_get_events_valid_semester(admin_client: TestClient):
    response = admin_client.get("/events?semester=475")
    assert_2xx(response)
    assert response.json() == []


def test_get_registrable_events(admin_client: TestClient):
    response = admin_client.get("/events/open")
    assert_2xx(response)
    assert response.json() == []


def test_published_live_remote_no_registration_event_appears_in_open_events(admin_client: TestClient, frozen):
    """A published remote event currently live appears in /events/open with phase='live'."""
    frozen.set(datetime(2026, 6, 29, 9, 0))  # 12:00 Riyadh
    event = admin_client.post(
        "/events",
        json=make_create_event_payload(
            event=make_event(
                location_type="online", start_datetime="2026-06-29T10:00:00", end_datetime="2026-06-29T14:00:00"
            ),
            form_type="none",
        ),
    ).json()
    admin_client.put(f"/events/{event['id']}/status", json={"status": "published"})
    admin_client.put(f"/events/{event['id']}/meeting-url", json={"meeting_url": "https://meet.google.com/abc"})

    response = admin_client.get("/events/open")
    assert_2xx(response)
    listed = next(e for e in response.json() if e["id"] == event["id"])
    assert listed["meeting_url"] == "https://meet.google.com/abc"
    assert listed["phase"] == "live"
    assert listed["effective_registration_status"] == "none"
    assert listed["is_registration_open"] is False


def test_published_upcoming_and_live_events_appear_in_open_events_and_ended_or_cancelled_do_not(
    admin_client: TestClient, frozen
):
    frozen.set(datetime(2026, 6, 29, 9, 0))  # 12:00 Riyadh
    upcoming = admin_client.post(
        "/events",
        json=make_create_event_payload(
            event=make_event(
                name="upcoming",
                location_type="on-site",
                location="room 1",
                start_datetime="2026-06-30T10:00:00",
                end_datetime="2026-06-30T12:00:00",
                status="published",
            ),
            form_type="registration",
        ),
    ).json()
    ended = admin_client.post(
        "/events",
        json=make_create_event_payload(
            event=make_event(
                name="ended",
                start_datetime="2026-06-28T10:00:00",
                end_datetime="2026-06-28T12:00:00",
                status="published",
            ),
            form_type="registration",
        ),
    ).json()
    cancelled = admin_client.post(
        "/events",
        json=make_create_event_payload(
            event=make_event(
                name="cancelled",
                start_datetime="2026-06-30T14:00:00",
                end_datetime="2026-06-30T16:00:00",
                status="cancelled",
            ),
            form_type="registration",
        ),
    ).json()

    response = admin_client.get("/events/open")
    assert_2xx(response)
    ids = [e["id"] for e in response.json()]
    assert upcoming["id"] in ids
    assert ended["id"] not in ids
    assert cancelled["id"] not in ids
    listed = next(e for e in response.json() if e["id"] == upcoming["id"])
    assert listed["phase"] == "upcoming"
    assert listed["effective_registration_status"] == "open"
    assert listed["is_registration_open"] is True


def test_published_closed_registration_upcoming_event_still_in_open_events_with_closed_flag(
    admin_client: TestClient, frozen
):
    frozen.set(datetime(2026, 6, 29, 9, 0))  # 12:00 Riyadh
    event = admin_client.post(
        "/events",
        json=make_create_event_payload(
            event=make_event(
                location_type="online", start_datetime="2026-06-30T10:00:00", end_datetime="2026-06-30T12:00:00"
            ),
            form_type="registration",
        ),
    ).json()
    admin_client.put(f"/events/{event['id']}/status", json={"status": "published", "open_registration": True})
    admin_client.put(f"/events/{event['id']}/registration", json={"registration_status": "closed"})

    response = admin_client.get("/events/open")
    listed = next(e for e in response.json() if e["id"] == event["id"])
    assert listed["effective_registration_status"] == "closed"
    assert listed["is_registration_open"] is False


@pytest.mark.parametrize("event_status", ["draft", "published", "cancelled"])
def test_delete_event_in_any_status(super_admin_client: TestClient, event_status, db_session):
    event = super_admin_client.post("/events", json=make_create_event_payload()).json()
    row = db_session.get(Events, event["id"])
    row.status = event_status
    db_session.commit()
    assert_2xx(super_admin_client.delete(f"/events/{event['id']}"))
    assert_not_found(super_admin_client.get(f"/events/{event['id']}"))


def test_staff_cannot_delete_even_with_old_permission(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload()).json()
    assert_forbidden(admin_client.get(f"/events/{event['id']}/deletion-impact"))
    assert_forbidden(admin_client.get(f"/events/{event['id']}/deletion-impact/submissions"))
    assert_forbidden(admin_client.delete(f"/events/{event['id']}"))


def test_update_event_invalid_dates(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload()).json()
    details = admin_client.get(f"/events/{event['id']}/details").json()

    update_payload = {
        "event": make_event(status="draft", start_datetime="2026-03-05T00:00:00", end_datetime="2026-03-01T00:00:00"),
        "actions": details["actions"],
    }
    update_response = admin_client.put(f"/events/{event['id']}", json=update_payload)
    assert_bad_request(update_response)
    assert "end datetime" in update_response.json()["detail"].lower()


def test_update_nonexistent_event(admin_client: TestClient, seed_refs):
    details_payload = {
        "event": make_event(),
        "actions": [
            {
                "action_id": seed_refs.dept_action.id,
                "ar_action_name": "test",
                "department_id": seed_refs.dept_business.id,
            },
            {"action_id": seed_refs.member_action.id, "ar_action_name": "test", "department_id": None},
        ],
    }
    response = admin_client.put("/events/9999", json=details_payload)
    assert_not_found(response)


def test_delete_nonexistent_event(super_admin_client: TestClient):
    assert_not_found(super_admin_client.delete("/events/9999"))


def test_update_event_meeting_url(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload()).json()
    assert event["meeting_url"] is None

    response = admin_client.put(
        f"/events/{event['id']}/meeting-url", json={"meeting_url": "https://meet.google.com/abc-defg-hij"}
    )
    assert_2xx(response)
    assert response.json()["meeting_url"] == "https://meet.google.com/abc-defg-hij"

    assert admin_client.get(f"/events/{event['id']}").json()["meeting_url"] == "https://meet.google.com/abc-defg-hij"


def test_clear_event_meeting_url(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload()).json()
    admin_client.put(f"/events/{event['id']}/meeting-url", json={"meeting_url": "https://meet.google.com/abc"})

    response = admin_client.put(f"/events/{event['id']}/meeting-url", json={"meeting_url": "   "})
    assert_2xx(response)
    assert response.json()["meeting_url"] is None


def test_update_event_meeting_url_adds_scheme_when_missing(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload()).json()
    response = admin_client.put(f"/events/{event['id']}/meeting-url", json={"meeting_url": "meet.google.com/abc"})
    assert_2xx(response)
    assert response.json()["meeting_url"] == "https://meet.google.com/abc"


def test_update_event_meeting_url_expands_bare_meet_code(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload()).json()
    response = admin_client.put(f"/events/{event['id']}/meeting-url", json={"meeting_url": "ghg-kqjw-fsr"})
    assert_2xx(response)
    assert response.json()["meeting_url"] == "https://meet.google.com/ghg-kqjw-fsr"


def test_update_event_meeting_url_rejects_too_long(admin_client: TestClient):
    event = admin_client.post("/events", json=make_create_event_payload()).json()
    response = admin_client.put(f"/events/{event['id']}/meeting-url", json={"meeting_url": "a" * 501})
    assert response.status_code == 422, f"Expected 422 for an over-length url, got {response.status_code}"


def test_update_event_meeting_url_rejects_dangerous_scheme(admin_client: TestClient):
    """meeting_url is rendered directly as a link's href on the leaderboard app."""
    event = admin_client.post("/events", json=make_create_event_payload()).json()
    response = admin_client.put(f"/events/{event['id']}/meeting-url", json={"meeting_url": "javascript://alert(1)"})
    assert response.status_code == 422, f"Expected 422 for a javascript: scheme, got {response.status_code}"


def test_unauthorized_update_event_meeting_url(clerk_client: TestClient):
    assert_forbidden(clerk_client.put("/events/1/meeting-url", json={"meeting_url": "https://meet.google.com/abc"}))


def test_update_meeting_url_nonexistent_event(admin_client: TestClient):
    assert_not_found(admin_client.put("/events/9999/meeting-url", json={"meeting_url": "https://meet.google.com/abc"}))


def test_update_event_meeting_url_rejects_onsite_event(admin_client: TestClient):
    event = admin_client.post(
        "/events", json=make_create_event_payload(event=make_event(location_type="on-site", location="room 1"))
    ).json()
    response = admin_client.put(
        f"/events/{event['id']}/meeting-url", json={"meeting_url": "https://meet.google.com/abc"}
    )
    assert_bad_request(response)


def test_clear_event_meeting_url_allowed_on_onsite_event(admin_client: TestClient):
    """Clearing must stay allowed regardless of location_type, e.g. after an event goes on-site."""
    event = admin_client.post(
        "/events", json=make_create_event_payload(event=make_event(location_type="on-site", location="room 1"))
    ).json()
    response = admin_client.put(f"/events/{event['id']}/meeting-url", json={"meeting_url": None})
    assert_2xx(response)


def test_editing_an_event_keeps_its_meeting_url(admin_client: TestClient, seed_refs):
    """The edit form does not carry meeting_url, so a full update must not clear it."""
    event = admin_client.post("/events", json=make_create_event_payload(seed_refs=seed_refs)).json()
    admin_client.put(f"/events/{event['id']}/meeting-url", json={"meeting_url": "https://meet.google.com/abc"})

    details = admin_client.get(f"/events/{event['id']}/details").json()
    updated_event = {**details["event"], "name": "renamed event"}
    updated_event.pop("meeting_url", None)
    response = admin_client.put(f"/events/{event['id']}", json={"event": updated_event, "actions": details["actions"]})
    assert_2xx(response)
    assert response.json()["name"] == "renamed event"
    assert response.json()["meeting_url"] == "https://meet.google.com/abc"


def test_editing_an_event_to_onsite_clears_its_meeting_url(admin_client: TestClient, seed_refs):
    """A leftover link must not silently reappear if the event goes online again later."""
    event = admin_client.post("/events", json=make_create_event_payload(seed_refs=seed_refs)).json()
    admin_client.put(f"/events/{event['id']}/meeting-url", json={"meeting_url": "https://meet.google.com/abc"})

    details = admin_client.get(f"/events/{event['id']}/details").json()
    updated_event = {**details["event"], "location_type": "on-site", "location": "room 1"}
    updated_event.pop("meeting_url", None)
    response = admin_client.put(f"/events/{event['id']}", json={"event": updated_event, "actions": details["actions"]})
    assert_2xx(response)
    assert response.json()["location_type"] == "on-site"
    assert response.json()["meeting_url"] is None


def test_update_status_nonexistent_event(admin_client: TestClient):
    assert_not_found(admin_client.put("/events/9999/status", json={"status": "published"}))


def test_get_event_details_nonexistent_event(admin_client: TestClient):
    assert_not_found(admin_client.get("/events/9999/details"))


def test_update_event_days_increase(admin_client: TestClient, seed_refs):
    event = admin_client.post(
        "/events", json=make_create_event_payload(seed_refs=seed_refs, department_id=seed_refs.dept_business.id)
    ).json()
    admin_client.put(f"/events/{event['id']}/status", json={"status": "published"})

    points_response = admin_client.get(f"/points/departments/{seed_refs.dept_business.id}")
    assert points_response.json()["department"]["total_points"] == seed_refs.dept_action.points

    details = admin_client.get(f"/events/{event['id']}/details").json()
    update_payload = {
        "event": make_event(
            name="my event",
            start_datetime="2026-06-29T00:00:00",
            end_datetime="2026-07-01T00:00:00",
            status="published",
        ),
        "actions": details["actions"],
    }
    update_response = admin_client.put(f"/events/{event['id']}", json=update_payload)
    assert_2xx(update_response)

    points_response = admin_client.get(f"/points/departments/{seed_refs.dept_business.id}")
    assert points_response.json()["department"]["total_points"] == seed_refs.dept_action.points * 3


def test_update_event_days_decrease(admin_client: TestClient, seed_refs):
    event = admin_client.post(
        "/events",
        json=make_create_event_payload(
            seed_refs=seed_refs,
            department_id=seed_refs.dept_business.id,
            event=make_event(start_datetime="2026-06-29T00:00:00", end_datetime="2026-07-01T00:00:00"),
        ),
    ).json()
    admin_client.put(f"/events/{event['id']}/status", json={"status": "published"})

    points_response = admin_client.get(f"/points/departments/{seed_refs.dept_business.id}")
    assert points_response.json()["department"]["total_points"] == seed_refs.dept_action.points * 3

    details = admin_client.get(f"/events/{event['id']}/details").json()
    update_payload = {
        "event": make_event(
            name="my event",
            start_datetime="2026-06-29T00:00:00",
            end_datetime="2026-06-29T00:00:00",
            status="published",
        ),
        "actions": details["actions"],
    }
    update_response = admin_client.put(f"/events/{event['id']}", json=update_payload)
    assert_2xx(update_response)

    points_response = admin_client.get(f"/points/departments/{seed_refs.dept_business.id}")
    assert points_response.json()["department"]["total_points"] == seed_refs.dept_action.points


def test_paginated_events_include_department_and_attendance(admin_client: TestClient, db_session, seed_refs):
    event = admin_client.post(
        "/events",
        json=make_create_event_payload(
            seed_refs=seed_refs,
            department_id=seed_refs.dept_business.id,
            event=make_event(end_datetime="2026-06-30T00:00:00"),
        ),
    ).json()
    stored = db_session.get(Events, event["id"])
    for member_id, day in ((seed_refs.ahmed.id, 1), (seed_refs.sara.id, 1), (seed_refs.ahmed.id, 2)):
        attend(db_session, stored, member_id, day)
    db_session.commit()

    response = admin_client.get("/events/paginated")
    assert_2xx(response)
    items = response.json()["items"]
    item = next(row for row in items if row["id"] == event["id"])
    assert item["department_id"] == seed_refs.dept_business.id
    assert item["department_name"] == seed_refs.dept_business.name
    assert item["department_ar_name"] == seed_refs.dept_business.ar_name
    # Same member attending twice must be counted once.
    assert item["attendance_count"] == 2


def test_paginated_events_without_department_or_attendance(admin_client: TestClient, db_session, seed_refs):
    event = admin_client.post(
        "/events", json=make_create_event_payload(seed_refs=seed_refs, department_id=seed_refs.dept_design.id)
    ).json()
    db_session.get(Events, event["id"]).department_id = None
    db_session.commit()

    response = admin_client.get("/events/paginated")
    assert_2xx(response)
    item = next(row for row in response.json()["items"] if row["id"] == event["id"])
    assert item["department_id"] is None
    assert item["department_name"] is None
    assert item["department_ar_name"] is None
    assert item["attendance_count"] == 0


def test_create_event_without_a_level_is_beginner(admin_client: TestClient):
    event = make_event()
    del event["level"]
    response = admin_client.post("/events", json=make_create_event_payload(event=event))
    assert_2xx(response)
    assert response.json()["level"] == "beginner"


def test_create_event_rejects_an_unknown_level(admin_client: TestClient):
    response = admin_client.post("/events", json=make_create_event_payload(event=make_event(level="expert")))
    assert response.status_code == 422


def test_create_event_stores_its_level(admin_client: TestClient):
    created = admin_client.post("/events", json=make_create_event_payload(event=make_event(level="advanced")))
    assert_2xx(created)
    assert created.json()["level"] == "advanced"
    assert admin_client.get(f"/events/{created.json()['id']}").json()["level"] == "advanced"


def _update_level(admin_client: TestClient, event_id: int, **level) -> dict:
    details = admin_client.get(f"/events/{event_id}/details").json()
    event = {**details["event"], **level}
    if not level:
        event.pop("level")
    response = admin_client.put(f"/events/{event_id}", json={"event": event, "actions": details["actions"]})
    assert_2xx(response)
    return response.json()


def test_update_without_a_level_keeps_it_and_with_one_changes_it(admin_client: TestClient):
    event_id = admin_client.post(
        "/events", json=make_create_event_payload(event=make_event(level="intermediate"))
    ).json()["id"]

    assert _update_level(admin_client, event_id)["level"] == "intermediate"
    assert _update_level(admin_client, event_id, level="advanced")["level"] == "advanced"


def test_open_events_carry_the_level(admin_client: TestClient, frozen):
    frozen.set(datetime(2026, 6, 20, 9, 0))
    event = admin_client.post(
        "/events", json=make_create_event_payload(event=make_event(level="advanced"), form_type="registration")
    ).json()
    admin_client.put(f"/events/{event['id']}/status", json={"status": "published"})

    listed = next(e for e in admin_client.get("/events/open").json() if e["id"] == event["id"])
    assert listed["level"] == "advanced"


def test_events_carry_their_attendance_for_staff_only(admin_client: TestClient, db_session, seed_refs, monkeypatch):
    event = admin_client.post(
        "/events",
        json=make_create_event_payload(seed_refs=seed_refs, event=make_event(end_datetime="2026-06-30T00:00:00")),
    ).json()
    stored = db_session.get(Events, event["id"])
    for member_id, day in ((seed_refs.ahmed.id, 1), (seed_refs.sara.id, 1), (seed_refs.ahmed.id, 2)):
        attend(db_session, stored, member_id, day)
    db_session.commit()

    def counts():
        listed = next(row for row in admin_client.get("/events").json() if row["id"] == event["id"])
        return listed["attendance_count"], admin_client.get(f"/events/{event['id']}").json()["attendance_count"]

    assert counts() == (2, 2)
    # A member without any permission reads what the public site reads.
    monkeypatch.setitem(app.dependency_overrides, get_access, lambda: Access())
    assert counts() == (None, None)
