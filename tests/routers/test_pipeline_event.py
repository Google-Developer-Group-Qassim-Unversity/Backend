"""A request's event: a draft from submit, shaped from the pipeline, the same event once published (GDG-56)."""

from datetime import datetime

import pytest
from sqlalchemy import select

from app.DB.schema import (
    DepartmentsLogs,
    EventHistory,
    EventRequests,
    Events,
    Forms,
    FormType,
    Logs,
    PipelineHistory,
    PipelineHistoryAction,
)
from tests.pipeline_support import MEET_LINK, book_complete, finish, submit


@pytest.fixture
def world(pipeline):
    for name in ("Design", "Logistics", "Media"):
        pipeline.department(name)
    ai = pipeline.department("AI")
    leader = pipeline.officer(ai)
    admin = pipeline.person("Admin")
    pipeline.sign_in(leader)
    request_id = book_complete(pipeline, ai)
    return {
        "ai": ai,
        "leader": leader,
        "admin": admin,
        "request_id": request_id,
        "url": f"/pipeline/requests/{request_id}",
    }


def event_of(pipeline, world) -> Events | None:
    request = pipeline.session.get(EventRequests, world["request_id"])
    pipeline.session.refresh(request)
    if request.event_id is None:
        return None
    event = pipeline.session.get(Events, request.event_id)
    if event is not None:
        pipeline.session.refresh(event)
    return event


def as_admin(pipeline, world):
    pipeline.sign_in(world["admin"], super_admin=True)


def finish_all(pipeline, world):
    as_admin(pipeline, world)
    for team in ("design", "logistics", "media"):
        assert finish(pipeline, world["request_id"], team).status_code == 200
    pipeline.sign_in(world["leader"])


def test_a_draft_request_has_no_event_yet(pipeline, world):
    body = pipeline.client.get(world["url"]).json()
    assert body["event_id"] is None
    assert body["event"] is None
    assert body["actions"]["can_edit_event"] is False
    response = pipeline.client.put(f"{world['url']}/event", json={"level": "advanced"})
    assert response.status_code == 409
    assert response.json()["code"] == "no_event_yet"


def test_submitting_makes_the_draft_event_from_the_request(pipeline, world):
    response = submit(pipeline, world["request_id"])
    assert response.status_code == 200, response.text
    body = response.json()
    event = event_of(pipeline, world)
    assert event is not None
    assert body["event_id"] == event.id
    assert event.status.value == "draft"
    assert event.published_at is None
    assert event.name == "Intro to ML"
    assert event.description == "Hands-on machine learning"
    # As asked: on-site at the venue from the brief, the daily times, no Meet link until Logistics gives one.
    assert event.location_type.value == "on-site"
    assert event.location == "التيك فالي (60)"
    assert event.start_datetime == datetime(2026, 7, 20, 10, 0)
    assert event.end_datetime == datetime(2026, 7, 21, 12, 0)
    assert event.meeting_url is None
    assert event.responsible_member_id == world["leader"].id

    shown = body["event"]
    assert shown["id"] == event.id
    assert shown["status"] == "draft"
    assert shown["level"] == "beginner"
    assert shown["takes_registrations"] is True
    # A draft takes no registrations; the department decides at the publish button.
    form = pipeline.session.scalar(select(Forms).where(Forms.event_id == event.id))
    assert form.registration_status.value == "not_open"
    assert body["actions"]["can_edit_event"] is True

    # The points are there, and count for nothing until it is published.
    logs = pipeline.session.scalars(select(Logs).where(Logs.event_id == event.id)).all()
    assert {log.action_id for log in logs} == set(pipeline.tier.values())
    history = pipeline.session.scalars(select(EventHistory).where(EventHistory.event_id == event.id)).all()
    assert [h.action.value for h in history] == ["created"]
    assert history[0].details["pipeline_request_id"] == world["request_id"]


def test_the_event_follows_what_the_teams_hand_over(pipeline, world):
    assert pipeline.client.put(f"{world['url']}/details", json={"is_official": False}).status_code == 200
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    url = world["url"]

    assert finish(pipeline, world["request_id"], "design").status_code == 200
    design = next(t for t in pipeline.client.get(url).json()["tasks"] if t["team"] == "design")
    assert event_of(pipeline, world).image_url == design["deliverable"]["poster_url"]

    # Logistics' saved draft is not the event yet.
    confirmation = next(t for t in pipeline.client.get(url).json()["tasks"] if t["team"] == "logistics")["deliverable"]
    moved = {
        **confirmation,
        "end_date": "2026-07-20",
        "day_modes": {"2026-07-20": "online"},
        "daily_start_time": "13:00",
        "daily_end_time": "15:00",
        "meet_link": MEET_LINK,
        "change_reason": "Only one day left, online",
    }
    assert pipeline.client.put(f"{url}/deliverables/logistics", json={"deliverable": moved}).status_code == 200
    assert event_of(pipeline, world).start_datetime == datetime(2026, 7, 20, 10, 0)

    # Confirming it moves the event, and its department points shrink to the one day.
    response = pipeline.client.post(f"{url}/tasks/logistics/complete")
    assert response.status_code == 200, response.text
    event = event_of(pipeline, world)
    assert (event.start_datetime, event.end_datetime) == (datetime(2026, 7, 20, 13, 0), datetime(2026, 7, 20, 15, 0))
    assert event.location_type.value == "online"
    assert event.meeting_url == MEET_LINK
    department_logs = pipeline.session.scalars(
        select(DepartmentsLogs).join(Logs, Logs.id == DepartmentsLogs.log_id).where(Logs.event_id == event.id)
    ).all()
    assert len(department_logs) == 1


def test_the_department_sets_the_events_own_settings(pipeline, world):
    submit(pipeline, world["request_id"])
    response = pipeline.client.put(
        f"{world['url']}/event", json={"level": "intermediate", "meeting_url_visibility": "hidden"}
    )
    assert response.status_code == 200, response.text
    shown = response.json()["event"]
    assert (shown["level"], shown["meeting_url_visibility"]) == ("intermediate", "hidden")

    edits = pipeline.session.scalars(
        select(PipelineHistory).where(
            PipelineHistory.request_id == world["request_id"],
            PipelineHistory.action == PipelineHistoryAction.DETAILS_EDITED,
        )
    ).all()
    assert edits[-1].details["event"]["level"] == ["beginner", "intermediate"]
    event = event_of(pipeline, world)
    edited = pipeline.session.scalars(
        select(EventHistory).where(EventHistory.event_id == event.id, EventHistory.action == "edited")
    ).all()
    assert edited and edited[-1].details["meeting_url_visibility"] == ["accepted", "hidden"]


def test_settings_never_reopen_a_teams_part(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    assert finish(pipeline, world["request_id"], "design").status_code == 200
    pipeline.sign_in(world["leader"])
    body = pipeline.client.put(f"{world['url']}/event", json={"level": "advanced"}).json()
    assert next(t for t in body["tasks"] if t["team"] == "design")["status"] == "done"
    assert body["stage"] == "media"


def test_a_team_cannot_set_the_events_settings(pipeline, world):
    submit(pipeline, world["request_id"])
    design = pipeline.session.scalar(select(EventRequests).where(EventRequests.id == world["request_id"]))
    assert design is not None
    worker = pipeline.officer(pipeline.department("Design Team B"), name="Designer")
    pipeline.sign_in(worker)
    response = pipeline.client.put(f"{world['url']}/event", json={"level": "advanced"})
    assert response.status_code in (403, 404)
    assert event_of(pipeline, world).level.value == "beginner"


def test_publish_turns_the_same_draft_into_the_published_event(pipeline, world):
    submit(pipeline, world["request_id"])
    pipeline.client.put(f"{world['url']}/event", json={"level": "advanced"})
    draft_id = event_of(pipeline, world).id
    finish_all(pipeline, world)

    # Shipped app builds publish with no body: registration opens with the event, as before.
    response = pipeline.client.post(f"{world['url']}/publish")
    assert response.status_code == 200, response.text
    assert response.json()["event_id"] == draft_id
    event = event_of(pipeline, world)
    assert event.status.value == "published"
    assert event.published_at is not None
    assert event.level.value == "advanced"
    form = pipeline.session.scalar(select(Forms).where(Forms.event_id == event.id))
    pipeline.session.refresh(form)
    assert form.registration_status.value == "open"
    assert pipeline.session.scalar(select(Events.id).where(Events.name == "Intro to ML", Events.id != draft_id)) is None
    assert response.json()["actions"]["can_edit_event"] is False


def test_publish_can_leave_registration_closed(pipeline, world):
    submit(pipeline, world["request_id"])
    finish_all(pipeline, world)
    response = pipeline.client.post(f"{world['url']}/publish", json={"open_registration": False})
    assert response.status_code == 200, response.text
    event = event_of(pipeline, world)
    assert event.status.value == "published"
    form = pipeline.session.scalar(select(Forms).where(Forms.event_id == event.id))
    pipeline.session.refresh(form)
    assert form.registration_status.value == "not_open"


def test_cancelling_deletes_the_draft_event(pipeline, world):
    submit(pipeline, world["request_id"])
    event_id = event_of(pipeline, world).id
    response = pipeline.client.post(f"{world['url']}/cancel")
    assert response.status_code == 200, response.text
    assert response.json()["event_id"] is None
    assert response.json()["event"] is None
    pipeline.session.expire_all()
    assert pipeline.session.get(Events, event_id) is None
    assert pipeline.session.get(EventRequests, world["request_id"]) is not None


def test_the_events_page_cannot_change_a_pipeline_draft(pipeline, world):
    submit(pipeline, world["request_id"])
    event_id = event_of(pipeline, world).id
    as_admin(pipeline, world)

    status = pipeline.client.put(f"/events/{event_id}/status", json={"status": "published"})
    assert status.status_code == 409
    assert status.json()["code"] == "in_pipeline"
    assert pipeline.client.delete(f"/events/{event_id}").status_code == 409
    meeting = pipeline.client.put(f"/events/{event_id}/meeting-url", json={"meeting_url": "https://x.test"})
    assert meeting.status_code == 409
    assert event_of(pipeline, world).status.value == "draft"

    # It reads, and says which request holds it.
    shown = pipeline.client.get(f"/events/{event_id}").json()
    assert shown["status"] == "draft"
    assert shown["in_pipeline_request_id"] == world["request_id"]


def test_once_published_the_events_page_owns_the_event(pipeline, world):
    submit(pipeline, world["request_id"])
    finish_all(pipeline, world)
    event_id = pipeline.client.post(f"{world['url']}/publish").json()["event_id"]
    as_admin(pipeline, world)
    assert pipeline.client.get(f"/events/{event_id}").json()["in_pipeline_request_id"] is None
    response = pipeline.client.put(f"/events/{event_id}/status", json={"status": "cancelled"})
    assert response.status_code == 200, response.text


def test_the_sweep_gives_older_submitted_requests_their_draft_event(pipeline, world):
    from app.services import pipeline_sweep

    submit(pipeline, world["request_id"])
    # A request submitted before events were made at submit: no event yet.
    request = pipeline.session.get(EventRequests, world["request_id"])
    old_event = request.event_id
    request.event_id = None
    pipeline.session.flush()
    pipeline.session.delete(pipeline.session.get(Events, old_event))
    pipeline.session.flush()

    result = pipeline_sweep.run_sweep(pipeline.session)
    assert result.draft_events_made == 1
    event = event_of(pipeline, world)
    assert event is not None and event.status.value == "draft"
    assert pipeline_sweep.run_sweep(pipeline.session).draft_events_made == 0


def test_a_redate_after_logistics_confirmed_moves_the_event(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    assert finish(pipeline, world["request_id"], "logistics").status_code == 200
    response = pipeline.client.put(f"{world['url']}/dates", json={"start_date": "2026-07-27", "end_date": "2026-07-28"})
    assert response.status_code == 200, response.text
    event = event_of(pipeline, world)
    assert (event.start_datetime.date().isoformat(), event.end_datetime.date().isoformat()) == (
        "2026-07-27",
        "2026-07-28",
    )


def test_a_draft_never_shows_its_meeting_link_publicly(pipeline, world):
    submit(pipeline, world["request_id"])
    pipeline.client.put(f"{world['url']}/event", json={"meeting_url_visibility": "public"})
    event = event_of(pipeline, world)
    event.meeting_url = MEET_LINK
    pipeline.session.flush()
    listed = next(e for e in pipeline.client.get("/events/").json() if e["id"] == event.id)
    assert listed["meeting_url"] is None


def test_a_pipeline_draft_gets_no_google_form_yet(pipeline, world):
    submit(pipeline, world["request_id"])
    event_id = event_of(pipeline, world).id
    as_admin(pipeline, world)
    response = pipeline.client.post(f"/forms/{event_id}/attach", json={"admin_google_email": "lead@gmail.com"})
    assert response.status_code == 409
    assert response.json()["code"] == "in_pipeline"


def test_accepted_only_needs_registration(pipeline, world):
    submit(pipeline, world["request_id"])
    form = pipeline.session.scalar(select(Forms).where(Forms.event_id == event_of(pipeline, world).id))
    form.form_type = FormType.NONE
    pipeline.session.flush()
    response = pipeline.client.put(f"{world['url']}/event", json={"meeting_url_visibility": "accepted"})
    assert response.status_code == 409
    assert response.json()["code"] == "accepted_needs_registration"


def test_end_time_before_start_keeps_the_one_day(pipeline, world):
    from app.services import pipeline_event

    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    pipeline.client.put(f"{world['url']}/dates", json={"start_date": "2026-07-20", "end_date": "2026-07-20"})
    request = pipeline.session.get(EventRequests, world["request_id"])
    request.daily_start_time, request.daily_end_time = request.daily_end_time, request.daily_start_time
    pipeline_event.sync(pipeline.session, request)
    event = event_of(pipeline, world)
    department_logs = pipeline.session.scalars(
        select(DepartmentsLogs).join(Logs, Logs.id == DepartmentsLogs.log_id).where(Logs.event_id == event.id)
    ).all()
    assert len(department_logs) == 1


def test_events_list_exposes_department_and_staff_pipeline_link(pipeline, world):
    submit(pipeline, world["request_id"])
    event = event_of(pipeline, world)
    assert event is not None

    # Staff sees department info and that the draft is held by its pipeline request.
    as_admin(pipeline, world)
    listed = next(e for e in pipeline.client.get("/events/").json() if e["id"] == event.id)
    assert listed["department_id"] == world["ai"].id
    assert listed["department_name"] == "AI"
    assert listed["pipeline_request_id"] == world["request_id"]
    assert listed["in_pipeline_request_id"] == world["request_id"]

    # After publish, pipeline_request_id stays but in_pipeline_request_id clears.
    finish_all(pipeline, world)
    assert pipeline.client.post(f"{world['url']}/publish").status_code == 200
    as_admin(pipeline, world)
    published = next(e for e in pipeline.client.get("/events/").json() if e["id"] == event.id)
    assert published["pipeline_request_id"] == world["request_id"]
    assert published["in_pipeline_request_id"] is None

    # A guest (no staff permission) still gets the public event + department, without pipeline ids.
    outsider = pipeline.person("Outsider")
    pipeline.sign_in(outsider)
    public = next(e for e in pipeline.client.get("/events/").json() if e["id"] == event.id)
    assert public["department_id"] == world["ai"].id
    assert public["pipeline_request_id"] is None
    assert public["in_pipeline_request_id"] is None
