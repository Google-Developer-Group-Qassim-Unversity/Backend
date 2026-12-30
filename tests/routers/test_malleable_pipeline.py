"""Malleable events pipeline: amending submitted and published requests, smart reopen, permissions, and two-way event sync."""

from datetime import datetime

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from app.DB.schema import (
    DepartmentPermissions,
    EventHistory,
    EventHistoryAction,
    EventRequests,
    Events,
    Forms,
    FormType,
    PipelineNotificationKind,
    PipelineNotifications,
    SharedPermissions,
)
from app.config import reload_settings
from app.services import google_meet
from sqlalchemy import select
from tests.outbound import MEET_CALENDAR_ID, MEET_EVENT_ID, MEET_URL
from tests.pipeline_support import COMPLETE_DESIGN, COMPLETE_DETAILS, COMPLETE_LOGISTICS, book_complete, finish, submit


@pytest.fixture
def world(pipeline):
    design_dept = pipeline.department("Design")
    logistics_dept = pipeline.department("Logistics")
    media_dept = pipeline.department("Media")
    ai = pipeline.department("AI")
    web = pipeline.department("Web")
    leader = pipeline.officer(ai)
    web_leader = pipeline.officer(web)
    design_officer = pipeline.officer(design_dept)
    logistics_officer = pipeline.officer(logistics_dept)
    media_officer = pipeline.officer(media_dept)
    admin = pipeline.person("Admin")
    pipeline.sign_in(leader)
    request_id = book_complete(pipeline, ai)
    return {
        "ai": ai,
        "web": web,
        "design_dept": design_dept,
        "logistics_dept": logistics_dept,
        "media_dept": media_dept,
        "leader": leader,
        "web_leader": web_leader,
        "design_officer": design_officer,
        "logistics_officer": logistics_officer,
        "media_officer": media_officer,
        "admin": admin,
        "request_id": request_id,
        "url": f"/pipeline/requests/{request_id}",
    }


def as_admin(pipeline, world):
    pipeline.sign_in(world["admin"], super_admin=True)


def event_of(pipeline, request_id: str) -> Events | None:
    request = pipeline.session.get(EventRequests, request_id)
    pipeline.session.refresh(request)
    if request.event_id is None:
        return None
    event = pipeline.session.get(Events, request.event_id)
    if event is not None:
        pipeline.session.refresh(event)
    return event


def task_of(body: dict, team: str) -> dict:
    return next(t for t in body["tasks"] if t["team"] == team)


def test_edit_event_settings_permission_replaces_pipeline_request_piggyback(pipeline, world):
    submit(pipeline, world["request_id"])
    # Seeded migration gave AI leader pipeline.edit_event_settings via shared_permissions.
    body = pipeline.client.get(world["url"]).json()
    assert body["actions"]["can_edit_event"] is True

    # Revoking pipeline.edit_event_settings from shared_permissions blocks PUT /event even while pipeline.request stays.
    pipeline.session.query(SharedPermissions).filter_by(permission="pipeline.edit_event_settings").delete()
    pipeline.session.flush()
    assert pipeline.client.get(world["url"]).json()["actions"]["can_edit_event"] is False
    res = pipeline.client.put(f"{world['url']}/event", json={"level": "advanced"})
    assert res.status_code == 403


def test_move_dates_mid_pipeline_frees_old_days_and_reopens_teams_preserving_deliverables(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    assert finish(pipeline, world["request_id"], "design").status_code == 200
    assert finish(pipeline, world["request_id"], "logistics").status_code == 200
    # Request is now in `media` with Design & Logistics DONE.
    before = pipeline.client.get(world["url"]).json()
    assert before["stage"] == "media"
    old_poster = task_of(before, "design")["deliverable"]["poster_url"]
    assert old_poster is not None

    # Amend dates mid-pipeline (inside lockout: today is 2026-07-10 -> lockout is 2026-07-10..13).
    res = pipeline.client.post(
        f"{world['url']}/amend",
        json={"start_date": "2026-07-12", "end_date": "2026-07-13", "reason": "College shifted the workshop dates"},
    )
    assert res.status_code == 200, res.text
    after = res.json()
    assert after["start_date"] == "2026-07-12"
    assert after["end_date"] == "2026-07-13"
    # Stage moves back to in_review because Design and Logistics were reopened.
    assert after["stage"] == "in_review"
    design = task_of(after, "design")
    logistics = task_of(after, "logistics")
    media = task_of(after, "media")
    assert design["status"] == "open"
    assert design["reopened_at"] is not None
    assert design["last_change"]["action"] == "reopen"
    assert design["last_change"]["reason"] == "College shifted the workshop dates"
    # Deliverables are never wiped!
    assert design["deliverable"]["poster_url"] == old_poster
    assert logistics["status"] == "open"
    assert logistics["deliverable"]["start_date"] == "2026-07-12"
    assert logistics["deliverable"]["end_date"] == "2026-07-13"
    # Media had not announced yet: it is told, and waits for both again.
    assert media["status"] == "brief"
    assert media["last_change"]["action"] == "notify"

    # Draft event synced immediately.
    ev = event_of(pipeline, world["request_id"])
    assert ev.start_datetime == datetime(2026, 7, 12, 10, 0)
    assert ev.end_datetime == datetime(2026, 7, 13, 12, 0)

    # Calendar freed old days (2026-07-20..21) and holds new days (2026-07-12..13).
    cal = pipeline.client.get("/pipeline/calendar", params={"from": "2026-07-12", "to": "2026-07-22"}).json()
    by_day = {d["date"]: d["status"] for d in cal["days"]}
    assert by_day["2026-07-12"] == "booked"
    assert by_day["2026-07-13"] == "booked"
    assert by_day["2026-07-20"] == "open"
    assert by_day["2026-07-21"] == "open"

    # Immutable AMENDED history row exists.
    hist = [h for h in after["history"] if h["action"] == "amended"]
    assert len(hist) == 1
    assert hist[0]["details"]["reason"] == "College shifted the workshop dates"
    assert set(hist[0]["details"]["reopened"]) == {"design", "logistics"}


def test_hall_change_after_logistics_confirmed_and_selective_reopen_override(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    assert finish(pipeline, world["request_id"], "design").status_code == 200
    assert finish(pipeline, world["request_id"], "logistics").status_code == 200
    assert finish(pipeline, world["request_id"], "media").status_code == 200
    assert pipeline.client.get(world["url"]).json()["stage"] == "ready"

    # Room-only tweak defaults Design to notify (not reopen), so request stays `ready`.
    res = pipeline.client.post(f"{world['url']}/amend", json={"room": "Hall 5B", "reason": "Room reassigned next door"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["stage"] == "ready"
    assert task_of(body, "design")["status"] == "done"
    assert task_of(body, "logistics")["status"] == "done"
    assert task_of(body, "logistics")["deliverable"]["room"] == "Hall 5B"
    assert event_of(pipeline, world["request_id"]).location == "التيك فالي (60) · Hall 5B"

    # Venue change defaults Design to reopen, but super admin overrides Design to notify only.
    res2 = pipeline.client.post(
        f"{world['url']}/amend",
        json={
            "venue": "مسرح شطر الطلاب (180)",
            "room": None,
            "team_actions": {"design": "notify", "logistics": "notify", "media": "notify"},
            "reason": "Moved to the main theater",
        },
    )
    assert res2.status_code == 200, res2.text
    body2 = res2.json()
    assert body2["stage"] == "ready"
    assert event_of(pipeline, world["request_id"]).location == "مسرح شطر الطلاب (180)"


def test_switch_online_and_rename_mid_pipeline(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    assert finish(pipeline, world["request_id"], "design").status_code == 200
    assert finish(pipeline, world["request_id"], "logistics").status_code == 200

    res = pipeline.client.post(
        f"{world['url']}/amend",
        json={
            "title": "Applied ML Bootcamp",
            "day_modes": {"2026-07-20": "online", "2026-07-21": "online"},
            "is_official": False,
            "meet_link": "https://meet.google.com/abc-defg-hij",
            "reason": "Switched online due to weather",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["title"] == "Applied ML Bootcamp"
    ev = event_of(pipeline, world["request_id"])
    assert ev.name == "Applied ML Bootcamp"
    assert ev.location_type.value == "online"
    assert ev.location == "Online"
    assert ev.meeting_url == "https://meet.google.com/abc-defg-hij"


def test_early_publish_gated_by_permission(pipeline, world):
    submit(pipeline, world["request_id"])
    # Department leader cannot publish early.
    assert pipeline.client.get(world["url"]).json()["actions"]["can_publish"] is False
    assert pipeline.client.post(f"{world['url']}/publish").status_code == 409

    # Super admin holds pipeline.publish_early and can publish while in_review.
    as_admin(pipeline, world)
    assert pipeline.client.get(world["url"]).json()["actions"]["can_publish"] is True
    assert pipeline.client.get(world["url"]).json()["actions"]["can_publish_early"] is True
    res = pipeline.client.post(f"{world['url']}/publish", json={"open_registration": True})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["stage"] == "published"
    ev = event_of(pipeline, world["request_id"])
    assert ev.status.value == "published"
    pub_hist = [h for h in body["history"] if h["action"] == "published"]
    assert pub_hist[-1]["details"].get("early") is True


def test_post_publish_edit_from_both_pipeline_and_events_page_keeps_everything_in_sync(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    for team in ("design", "logistics", "media"):
        assert finish(pipeline, world["request_id"], team).status_code == 200
    assert pipeline.client.post(f"{world['url']}/publish").status_code == 200
    ev = event_of(pipeline, world["request_id"])
    assert ev.status.value == "published"

    # 1. Edit after publish from /pipeline/requests/{id}/amend: never unpublishes, reopens Design in inbox!
    res = pipeline.client.post(
        f"{world['url']}/amend",
        json={
            "title": "ML Bootcamp Live Edition",
            "start_date": "2026-07-24",
            "end_date": "2026-07-25",
            "venue": "مسرح شطر الطلاب (180)",
            "room": None,
            "reason": "Rescheduled after publish",
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["stage"] == "published"
    ev = event_of(pipeline, world["request_id"])
    assert ev.status.value == "published"
    assert ev.name == "ML Bootcamp Live Edition"
    assert ev.start_datetime.date().isoformat() == "2026-07-24"
    assert ev.location == "مسرح شطر الطلاب (180)"

    # Reopened Design task appears in Design's inbox even though request is published!
    pipeline.sign_in(world["design_officer"])
    inbox = pipeline.client.get("/pipeline/inbox", params={"team": "design"}).json()
    assert any(item["request"]["id"] == world["request_id"] for item in inbox)

    # Calendar freed 2026-07-20..21 and holds 2026-07-24..25.
    cal = pipeline.client.get("/pipeline/calendar", params={"from": "2026-07-20", "to": "2026-07-26"}).json()
    by_day = {d["date"]: d["status"] for d in cal["days"]}
    assert by_day["2026-07-20"] == "open"
    assert by_day["2026-07-24"] == "published"

    # 2. Edit the same published event from /events/{id}: syncs back to pipeline request & frees 24-25!
    as_admin(pipeline, world)
    ev_details = pipeline.client.get(f"/events/{ev.id}/details").json()
    put_res = pipeline.client.put(
        f"/events/{ev.id}",
        json={
            "event": {
                "name": "ML Bootcamp Final Name",
                "description": ev.description,
                "location_type": "online",
                "location": "Online",
                "start_datetime": "2026-07-28T17:00:00",
                "end_datetime": "2026-07-29T19:00:00",
                "status": "published",
                "image_url": ev.image_url,
                "meeting_url": "https://meet.google.com/xyz-uvwx-yzq",
                "is_official": 0,
            },
            "actions": [
                {
                    "action_id": ev_details["actions"][0]["action_id"],
                    "ar_action_name": ev_details["actions"][0]["ar_action_name"],
                    "department_id": world["ai"].id,
                },
                {
                    "action_id": ev_details["actions"][1]["action_id"],
                    "ar_action_name": ev_details["actions"][1]["ar_action_name"],
                },
            ],
        },
    )
    assert put_res.status_code == 200, put_res.text

    req_after = pipeline.client.get(world["url"]).json()
    assert req_after["title"] == "ML Bootcamp Final Name"
    assert req_after["start_date"] == "2026-07-28"
    assert req_after["end_date"] == "2026-07-29"
    assert any(h["action"] == "event_synced_back" for h in req_after["history"])

    cal2 = pipeline.client.get("/pipeline/calendar", params={"from": "2026-07-24", "to": "2026-07-30"}).json()
    by_day2 = {d["date"]: d["status"] for d in cal2["days"]}
    assert by_day2["2026-07-24"] == "open"
    assert by_day2["2026-07-25"] == "open"
    assert by_day2["2026-07-28"] == "published"
    assert by_day2["2026-07-29"] == "published"


def test_granular_permissions_and_ios_113_response_shape(pipeline, world):
    submit(pipeline, world["request_id"])
    # Regular AI leader cannot amend submitted request by default.
    assert pipeline.client.get(world["url"]).json()["actions"]["can_amend"] is False
    denied = pipeline.client.post(f"{world['url']}/amend", json={"title": "Unauthorized Rename", "reason": "Trying"})
    assert denied.status_code == 403

    # Granting pipeline.edit_submitted to AI lets AI leader rename their own request, still not re-date.
    pipeline.session.add(DepartmentPermissions(department_id=world["ai"].id, permission="pipeline.edit_submitted"))
    pipeline.session.flush()
    detail = pipeline.client.get(world["url"]).json()
    assert detail["actions"]["can_amend"] is True
    assert detail["actions"]["can_edit_submitted"] is True
    assert detail["actions"]["can_redate"] is False
    assert (
        pipeline.client.post(
            f"{world['url']}/amend", json={"title": "Dept Renamed", "reason": "Fixed title"}
        ).status_code
        == 200
    )
    assert (
        pipeline.client.post(
            f"{world['url']}/amend",
            json={"start_date": "2026-07-24", "end_date": "2026-07-25", "reason": "Trying redate"},
        ).status_code
        == 403
    )

    # Shipped iOS v1.1.3 response contract keys remain intact.
    for key in (
        "id",
        "department",
        "stage",
        "title",
        "start_date",
        "end_date",
        "details",
        "partners",
        "can_edit",
        "tasks",
        "missing",
        "actions",
        "history",
        "now",
    ):
        assert key in detail
    for action_key in (
        "can_submit",
        "can_return",
        "can_resubmit",
        "complete",
        "can_publish",
        "can_upload_poster",
        "can_generate_meet",
        "can_cancel",
        "can_delete",
    ):
        assert action_key in detail["actions"]


def test_review_regressions_last_change_shape_redate_hybrid_and_cancel(pipeline, world):
    submit(pipeline, world["request_id"])
    # 1. Redate-only user (holding pipeline.redate without pipeline.edit_submitted) can move dates + day_modes.
    pipeline.session.add(DepartmentPermissions(department_id=world["ai"].id, permission="pipeline.redate"))
    pipeline.session.flush()
    pipeline.sign_in(world["leader"])
    res = pipeline.client.post(
        f"{world['url']}/amend",
        json={
            "start_date": "2026-07-24",
            "end_date": "2026-07-25",
            "day_modes": {"2026-07-24": "on_site", "2026-07-25": "online"},
            "reason": "Moving to hybrid dates",
        },
    )
    assert res.status_code == 200, res.text
    # Rejects clearing title to blank string.
    as_admin(pipeline, world)
    assert pipeline.client.post(f"{world['url']}/amend", json={"title": "   ", "reason": "blank"}).status_code == 422

    # 2. Hybrid event keeps its Meet link when title is edited from PUT /events/{id}.
    assert (
        pipeline.client.post(
            f"{world['url']}/amend",
            json={"meet_link": "https://meet.google.com/hybrid-keep", "reason": "Add hybrid Meet link"},
        ).status_code
        == 200
    )
    assert finish(pipeline, world["request_id"], "design").status_code == 200
    assert finish(pipeline, world["request_id"], "logistics").status_code == 200
    assert finish(pipeline, world["request_id"], "media").status_code == 200
    pub = pipeline.client.post(f"{world['url']}/publish", json={"open_registration": True})
    assert pub.status_code == 200
    event_id = pub.json()["event_id"]
    initial_meet = event_of(pipeline, world["request_id"]).meeting_url
    assert initial_meet is not None

    # Reopen Design via amend and verify last_change JSON contract (from/to, actor, action, UTC Z timestamp).
    reopened = pipeline.client.post(
        f"{world['url']}/amend", json={"title": "Hybrid Renamed", "reason": "Clearer hybrid name"}
    )
    assert reopened.status_code == 200
    d_task = task_of(reopened.json(), "design")
    lc = d_task["last_change"]
    assert lc["action"] == "reopen"
    assert lc["at"].endswith("Z")
    assert lc["actor"]["name"] == world["admin"].name
    assert lc["changes"][0]["field"] == "title"
    assert "from" in lc["changes"][0] and "to" in lc["changes"][0]

    # Edit title from /events/{id} -> hybrid meeting_url survives intact!
    ev_details = pipeline.client.get(f"/events/{event_id}/details").json()
    ev_details["event"]["name"] = "Hybrid Edited From Events"
    upd = pipeline.client.put(
        f"/events/{event_id}", json={"event": ev_details["event"], "actions": ev_details["actions"]}
    )
    assert upd.status_code == 200, upd.text
    assert event_of(pipeline, world["request_id"]).meeting_url == initial_meet

    # Cancelling the published event via PUT /events/{id}/status cancels the request & frees calendar days.
    cancel_res = pipeline.client.put(f"/events/{event_id}/status", json={"status": "cancelled"})
    assert cancel_res.status_code == 200, cancel_res.text
    after_cancel = pipeline.client.get(world["url"]).json()
    assert after_cancel["stage"] == "cancelled"
    cal = pipeline.client.get("/pipeline/calendar", params={"from": "2026-07-24", "to": "2026-07-24"}).json()
    assert cal["days"][0]["status"] == "open"


def publish_ready(pipeline, world) -> Events:
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    for team in ("design", "logistics", "media"):
        assert finish(pipeline, world["request_id"], team).status_code == 200
    assert pipeline.client.post(f"{world['url']}/publish").status_code == 200
    return event_of(pipeline, world["request_id"])


def put_event(pipeline, ev: Events, department_id: int, **changes):
    details = pipeline.client.get(f"/events/{ev.id}/details").json()
    event = {
        "name": ev.name,
        "description": ev.description,
        "location_type": ev.location_type.value,
        "location": ev.location,
        "start_datetime": ev.start_datetime.isoformat(),
        "end_datetime": ev.end_datetime.isoformat(),
        "status": ev.status.value,
        "image_url": ev.image_url,
        "meeting_url": ev.meeting_url,
        "is_official": ev.is_official,
        **changes,
    }
    actions = [
        {
            "action_id": details["actions"][0]["action_id"],
            "ar_action_name": details["actions"][0]["ar_action_name"],
            "department_id": department_id,
        },
        {"action_id": details["actions"][1]["action_id"], "ar_action_name": details["actions"][1]["ar_action_name"]},
    ]
    return pipeline.client.put(f"/events/{ev.id}", json={"event": event, "actions": actions})


def test_events_page_moves_a_published_pipeline_event_inside_the_lockout(pipeline, world):
    ev = publish_ready(pipeline, world)
    # A department editor, not a super admin: the lockout is a booking rule, not an edit rule.
    pipeline.session.add(DepartmentPermissions(department_id=world["ai"].id, permission="events.edit"))
    pipeline.session.flush()
    pipeline.sign_in(world["leader"])
    # Today is 2026-07-10: tomorrow is well inside the 4-day lockout.
    res = put_event(
        pipeline, ev, world["ai"].id, start_datetime="2026-07-11T10:00:00", end_datetime="2026-07-11T12:00:00"
    )
    assert res.status_code == 200, res.text
    assert pipeline.client.get(world["url"]).json()["start_date"] == "2026-07-11"

    # Another request's days still refuse the move.
    as_admin(pipeline, world)
    other = book_complete(pipeline, world["web"], start="2026-07-20", end="2026-07-21")
    assert submit(pipeline, other).status_code == 200
    pipeline.sign_in(world["leader"])
    ev = event_of(pipeline, world["request_id"])
    taken = put_event(
        pipeline, ev, world["ai"].id, start_datetime="2026-07-20T10:00:00", end_datetime="2026-07-20T12:00:00"
    )
    assert taken.status_code == 409
    assert "taken" in taken.text


def test_amending_a_published_request_keeps_events_page_edits_it_did_not_touch(pipeline, world):
    ev = publish_ready(pipeline, world)
    # An Events page edit from before the two-way sync existed: the request never heard of it.
    ev.location = "Hall 9"
    for day, date in zip(ev.days, (23, 24), strict=True):
        day.starts_at, day.ends_at = datetime(2026, 7, date, 16, 0), datetime(2026, 7, date, 18, 0)
    ev.meeting_url = None
    pipeline.session.flush()

    res = pipeline.client.post(f"{world['url']}/amend", json={"title": "Renamed Only", "reason": "Typo"})
    assert res.status_code == 200, res.text
    ev = event_of(pipeline, world["request_id"])
    assert ev.name == "Renamed Only"
    assert ev.location == "Hall 9"
    assert ev.start_datetime == datetime(2026, 7, 23, 16, 0)
    assert ev.end_datetime == datetime(2026, 7, 24, 18, 0)
    # The request starts from what members see, so the calendar holds the live days.
    body = res.json()
    assert body["start_date"] == "2026-07-23"
    assert [
        c["field"] for c in next(h for h in reversed(body["history"]) if h["action"] == "amended")["details"]["changes"]
    ] == ["title"]

    # A room-only change keeps the live venue.
    res = pipeline.client.post(f"{world['url']}/amend", json={"room": "B2", "reason": "Room moved"})
    assert res.status_code == 200, res.text
    ev = event_of(pipeline, world["request_id"])
    assert ev.location == "Hall 9 · B2"
    assert ev.start_datetime == datetime(2026, 7, 23, 16, 0)


def test_separate_days_survive_a_logistics_revision(pipeline, world):
    ev = publish_ready(pipeline, world)
    details = pipeline.client.get(f"/events/{ev.id}/details").json()
    separate = [("2026-07-20T10:00:00", "2026-07-20T12:00:00"), ("2026-07-23T18:00:00", "2026-07-23T20:00:00")]
    res = pipeline.client.put(
        f"/events/{ev.id}",
        json={
            "event": details["event"],
            "actions": details["actions"],
            "days": [{"starts_at": starts, "ends_at": ends} for starts, ends in separate],
        },
    )
    assert res.status_code == 200, res.text

    # Only the event's days have a mode, so Logistics finishes again without filling the gap.
    res = pipeline.client.post(f"{world['url']}/tasks/logistics/reopen", json={"reason": "Check the hall"})
    assert res.status_code == 200, res.text
    task = next(t for t in res.json()["tasks"] if t["team"] == "logistics")
    assert set(task["deliverable"]["day_modes"]) == {"2026-07-20", "2026-07-23"}
    done = pipeline.client.post(f"{world['url']}/tasks/logistics/complete", json=task["deliverable"])
    assert done.status_code == 200, done.text
    ev = event_of(pipeline, world["request_id"])
    assert [(d.starts_at.isoformat(), d.ends_at.isoformat()) for d in ev.days] == separate


def test_reopening_a_team_takes_a_ready_request_back_to_that_teams_stage(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    for team in ("design", "logistics", "media"):
        assert finish(pipeline, world["request_id"], team).status_code == 200
    assert pipeline.client.get(world["url"]).json()["stage"] == "ready"

    res = pipeline.client.post(f"{world['url']}/tasks/logistics/reopen", json={"reason": "Check the hall"})
    assert res.status_code == 200, res.text
    assert res.json()["stage"] == "in_review"
    assert task_of(res.json(), "media")["status"] == "done"
    assert finish(pipeline, world["request_id"], "logistics").status_code == 200
    assert pipeline.client.get(world["url"]).json()["stage"] == "ready"

    res = pipeline.client.post(
        f"{world['url']}/amend",
        json={"description": "New blurb", "team_actions": {"logistics": "reopen"}, "reason": "Re-verify"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["stage"] == "in_review"
    assert finish(pipeline, world["request_id"], "logistics").json()["stage"] == "ready"

    # Media redoing its own part, whose posts are out, never closes on it.
    res = pipeline.client.post(f"{world['url']}/tasks/media/reopen", json={"reason": "Wrong link"})
    assert res.json()["stage"] == "media"
    res = pipeline.client.post(f"{world['url']}/tasks/design/reopen", json={"reason": "New poster"})
    assert res.json()["stage"] == "in_review"
    assert task_of(res.json(), "media")["status"] == "open"
    assert finish(pipeline, world["request_id"], "design").json()["stage"] == "media"


def test_media_waits_again_when_the_place_is_reopened(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    for team in ("design", "logistics"):
        assert finish(pipeline, world["request_id"], team).status_code == 200
    res = pipeline.client.post(f"{world['url']}/tasks/logistics/reopen", json={"reason": "The hall is taken"})
    assert (res.json()["stage"], task_of(res.json(), "media")["status"]) == ("in_review", "brief")
    body = finish(pipeline, world["request_id"], "logistics").json()
    assert (body["stage"], task_of(body, "media")["status"]) == ("media", "open")


def test_an_event_published_early_is_still_announced(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    assert finish(pipeline, world["request_id"], "design").status_code == 200
    assert pipeline.client.post(f"{world['url']}/publish", json={"open_registration": True}).status_code == 200
    body = finish(pipeline, world["request_id"], "logistics").json()
    assert (body["stage"], task_of(body, "media")["status"]) == ("published", "open")


def test_an_amendment_that_changes_nothing_records_nothing(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    before = [h for h in pipeline.client.get(world["url"]).json()["history"] if h["action"] == "amended"]
    res = pipeline.client.post(
        f"{world['url']}/amend",
        json={"team_actions": {"design": "none", "logistics": "none", "media": "none"}, "reason": "Nothing"},
    )
    assert res.status_code == 200, res.text
    assert [h for h in res.json()["history"] if h["action"] == "amended"] == before


def test_published_event_settings_enforce_accepted_check_and_record_history(pipeline, world):
    ev = publish_ready(pipeline, world)
    # 1. Valid settings change on a published event with registration records EventHistoryAction.EDITED.
    initial_vis = ev.meeting_url_visibility.value
    next_vis = "public" if initial_vis != "public" else "accepted"
    res = pipeline.client.post(f"{world['url']}/amend", json={"level": "advanced", "meeting_url_visibility": next_vis})
    assert res.status_code == 200, res.text
    ev = event_of(pipeline, world["request_id"])
    assert ev.level.value == "advanced"
    assert ev.meeting_url_visibility.value == next_vis
    edited_rows = pipeline.session.scalars(
        select(EventHistory)
        .where(EventHistory.event_id == ev.id, EventHistory.action == EventHistoryAction.EDITED)
        .order_by(EventHistory.id)
    ).all()
    assert edited_rows
    assert edited_rows[-1].details == {
        "level": ["beginner", "advanced"],
        "meeting_url_visibility": [initial_vis, next_vis],
    }

    # Switching back to 'accepted' works while registration is enabled.
    res_acc = pipeline.client.post(f"{world['url']}/amend", json={"meeting_url_visibility": "accepted"})
    assert res_acc.status_code == 200, res_acc.text
    assert event_of(pipeline, world["request_id"]).meeting_url_visibility.value == "accepted"

    # 2. Removing registration alongside meeting_url_visibility='accepted' is refused.
    res_same = pipeline.client.post(
        f"{world['url']}/amend",
        json={"registration": "none", "meeting_url_visibility": "accepted", "reason": "Drop registration"},
    )
    assert res_same.status_code == 409
    assert res_same.json()["code"] == "accepted_needs_registration"

    # 3. On a published event without registration, meeting_url_visibility='accepted' is refused.
    form = pipeline.session.scalar(select(Forms).where(Forms.event_id == ev.id))
    form.form_type = FormType.NONE
    pipeline.session.flush()
    res_none = pipeline.client.post(f"{world['url']}/amend", json={"meeting_url_visibility": "accepted"})
    assert res_none.status_code == 409
    assert res_none.json()["code"] == "accepted_needs_registration"


def test_switching_to_onsite_drops_orphaned_meet_event(pipeline, world, monkeypatch):
    monkeypatch.setenv("GOOGLE_MEET_CLIENT_ID", "client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_MEET_CLIENT_SECRET", "secret")
    monkeypatch.setenv("GOOGLE_MEET_REFRESH_TOKEN", "1//refresh")
    monkeypatch.setenv("GOOGLE_MEET_CALENDAR_ID", MEET_CALENDAR_ID)
    reload_settings()
    google_meet.forget_token()
    try:
        # Submit an all-online request, generate a Meet link, finish, and publish.
        resp = pipeline.client.put(
            f"{world['url']}/details",
            json={"day_modes": {"2026-07-20": "online", "2026-07-21": "online"}, "is_official": False},
        )
        assert resp.status_code == 200, resp.text
        assert submit(pipeline, world["request_id"]).status_code == 200
        as_admin(pipeline, world)
        assert pipeline.client.post(f"{world['url']}/deliverables/logistics/meet").status_code == 200
        assert finish(pipeline, world["request_id"], "design").status_code == 200
        assert pipeline.client.post(f"{world['url']}/tasks/logistics/complete").status_code == 200
        assert finish(pipeline, world["request_id"], "media").status_code == 200
        assert pipeline.client.post(f"{world['url']}/publish").status_code == 200

        ev = event_of(pipeline, world["request_id"])
        assert ev.meeting_url == MEET_URL
        pipeline.outbound.calls.clear()

        # Switch the published event to on-site via PUT /events/{id}: Meet calendar event is deleted.
        upd = put_event(
            pipeline, ev, world["ai"].id, location_type="on-site", location="التيك فالي (60)", meeting_url=None
        )
        assert upd.status_code == 200, upd.text
        body = pipeline.client.get(world["url"]).json()
        logistics = task_of(body, "logistics")
        assert logistics["deliverable"]["meet_link"] is None
        assert logistics["deliverable"]["meet_event_id"] is None
        deleted = [
            c.path for c in pipeline.outbound.calls if c.method == "DELETE" and c.url.host == "www.googleapis.com"
        ]
        assert deleted == [f"/calendar/v3/calendars/{MEET_CALENDAR_ID}/events/{MEET_EVENT_ID}"]
    finally:
        google_meet.forget_token()


def test_logistics_confirming_onsite_drops_previously_generated_meet_event(pipeline, world, monkeypatch):
    monkeypatch.setenv("GOOGLE_MEET_CLIENT_ID", "client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_MEET_CLIENT_SECRET", "secret")
    monkeypatch.setenv("GOOGLE_MEET_REFRESH_TOKEN", "1//refresh")
    monkeypatch.setenv("GOOGLE_MEET_CALENDAR_ID", MEET_CALENDAR_ID)
    reload_settings()
    google_meet.forget_token()
    try:
        assert submit(pipeline, world["request_id"]).status_code == 200
        as_admin(pipeline, world)
        assert pipeline.client.post(f"{world['url']}/deliverables/logistics/meet").status_code == 200
        current = task_of(pipeline.client.get(world["url"]).json(), "logistics")["deliverable"]
        assert current["meet_event_id"] == MEET_EVENT_ID

        # Logistics switches every day to on-site and completes confirmation.
        save = pipeline.client.put(
            f"{world['url']}/deliverables/logistics",
            json={
                "deliverable": {
                    **current,
                    "day_modes": {"2026-07-20": "on_site", "2026-07-21": "on_site"},
                    "venue": "التيك فالي (60)",
                    "change_reason": "Room became available for both days",
                }
            },
        )
        assert save.status_code == 200, save.text
        pipeline.outbound.calls.clear()
        done = pipeline.client.post(f"{world['url']}/tasks/logistics/complete")
        assert done.status_code == 200, done.text
        logistics = task_of(done.json(), "logistics")
        assert logistics["deliverable"]["meet_link"] is None
        assert logistics["deliverable"]["meet_event_id"] is None
        deleted = [
            c.path for c in pipeline.outbound.calls if c.method == "DELETE" and c.url.host == "www.googleapis.com"
        ]
        assert deleted == [f"/calendar/v3/calendars/{MEET_CALENDAR_ID}/events/{MEET_EVENT_ID}"]
    finally:
        google_meet.forget_token()


def test_uncancelling_published_event_restores_request_and_checks_overlap(pipeline, world):
    ev = publish_ready(pipeline, world)
    assert pipeline.client.put(f"/events/{ev.id}/status", json={"status": "cancelled"}).status_code == 200
    assert pipeline.client.get(world["url"]).json()["stage"] == "cancelled"
    cal_open = pipeline.client.get("/pipeline/calendar", params={"from": "2026-07-20", "to": "2026-07-21"}).json()
    assert all(d["status"] == "open" for d in cal_open["days"])

    # Un-cancelling restores the request to published and reclaims its booking calendar days.
    restore = pipeline.client.put(f"/events/{ev.id}/status", json={"status": "published"})
    assert restore.status_code == 200, restore.text
    after = pipeline.client.get(world["url"]).json()
    assert after["stage"] == "published"
    assert after["cancelled_at"] is None
    assert after["cancelled_by"] is None
    assert after["actions"]["can_amend"] is True
    assert any(h["action"] == "event_synced_back" and (h["details"] or {}).get("restored") for h in after["history"])
    cal_pub = pipeline.client.get("/pipeline/calendar", params={"from": "2026-07-20", "to": "2026-07-21"}).json()
    assert all(d["status"] == "published" for d in cal_pub["days"])

    # Cancel again and let another department book those days: un-cancelling must be refused (409 day_taken).
    assert pipeline.client.put(f"/events/{ev.id}/status", json={"status": "cancelled"}).status_code == 200
    pipeline.sign_in(world["web_leader"])
    other = book_complete(pipeline, world["web"], start="2026-07-20", end="2026-07-21")
    assert submit(pipeline, other).status_code == 200
    as_admin(pipeline, world)
    blocked = pipeline.client.put(f"/events/{ev.id}/status", json={"status": "published"})
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "day_taken"
    assert pipeline.client.get(world["url"]).json()["stage"] == "cancelled"


def test_online_onsite_switch_requires_meet_link_or_venue_when_live_or_confirmed(pipeline, world):
    publish_ready(pipeline, world)
    # 1. Published event switched to all-online without a Meet link -> 422 meet_link_required.
    no_link = pipeline.client.post(
        f"{world['url']}/amend",
        json={
            "day_modes": {"2026-07-20": "online", "2026-07-21": "online"},
            "is_official": False,
            "meet_link": None,
            "reason": "Moving fully online",
        },
    )
    assert no_link.status_code == 422
    assert no_link.json()["code"] == "meet_link_required"

    # With a valid Meet link it succeeds and clears venue/room.
    with_link = pipeline.client.post(
        f"{world['url']}/amend",
        json={
            "day_modes": {"2026-07-20": "online", "2026-07-21": "online"},
            "is_official": False,
            "meet_link": "https://meet.google.com/abc-defg-hij",
            "reason": "Moving fully online",
        },
    )
    assert with_link.status_code == 200, with_link.text
    assert task_of(with_link.json(), "logistics")["deliverable"]["venue"] is None

    # 2. Published online event switched back to on-site without a venue -> 422 venue_required.
    no_venue = pipeline.client.post(
        f"{world['url']}/amend",
        json={"day_modes": {"2026-07-20": "on_site", "2026-07-21": "on_site"}, "reason": "Back on campus"},
    )
    assert no_venue.status_code == 422
    assert no_venue.json()["code"] == "venue_required"

    # With a venue it succeeds.
    with_venue = pipeline.client.post(
        f"{world['url']}/amend",
        json={
            "day_modes": {"2026-07-20": "on_site", "2026-07-21": "on_site"},
            "venue": "مسرح شطر الطلاب (180)",
            "reason": "Back on campus",
        },
    )
    assert with_venue.status_code == 200, with_venue.text
    assert event_of(pipeline, world["request_id"]).location == "مسرح شطر الطلاب (180)"

    # 3. Pre-publish with Logistics DONE and NOT reopened also enforces Meet link / venue.
    pipeline.sign_in(world["web_leader"])
    req2_res = pipeline.client.post(
        "/pipeline/requests",
        json={"department_id": world["web"].id, "start_date": "2026-07-26", "end_date": "2026-07-26"},
    )
    assert req2_res.status_code == 201, req2_res.text
    req2 = req2_res.json()["id"]
    assert (
        pipeline.client.put(
            f"/pipeline/requests/{req2}/details",
            json={**COMPLETE_DETAILS, **pipeline.tier, "day_modes": {"2026-07-26": "on_site"}},
        ).status_code
        == 200
    )
    assert (
        pipeline.client.put(f"/pipeline/requests/{req2}/briefs/design", json={"brief": COMPLETE_DESIGN}).status_code
        == 200
    )
    assert (
        pipeline.client.put(
            f"/pipeline/requests/{req2}/briefs/logistics", json={"brief": COMPLETE_LOGISTICS}
        ).status_code
        == 200
    )
    assert submit(pipeline, req2).status_code == 200
    as_admin(pipeline, world)
    assert finish(pipeline, req2, "logistics").status_code == 200
    keep_done = pipeline.client.post(
        f"/pipeline/requests/{req2}/amend",
        json={
            "day_modes": {"2026-07-26": "online"},
            "is_official": False,
            "team_actions": {"logistics": "notify"},
            "reason": "Switch online without reopening Logistics",
        },
    )
    assert keep_done.status_code == 422
    assert keep_done.json()["code"] == "meet_link_required"

    # Reopening Logistics pre-publish allows switching without a link so Logistics can supply it.
    reopen_log = pipeline.client.post(
        f"/pipeline/requests/{req2}/amend",
        json={
            "day_modes": {"2026-07-26": "online"},
            "is_official": False,
            "reason": "Switch online and let Logistics generate the link",
        },
    )
    assert reopen_log.status_code == 200, reopen_log.text
    assert task_of(reopen_log.json(), "logistics")["status"] == "open"


def test_redate_notifies_reached_teams_and_syncs_meet(pipeline, world, monkeypatch):
    monkeypatch.setenv("GOOGLE_MEET_CLIENT_ID", "client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_MEET_CLIENT_SECRET", "secret")
    monkeypatch.setenv("GOOGLE_MEET_REFRESH_TOKEN", "1//refresh")
    monkeypatch.setenv("GOOGLE_MEET_CALENDAR_ID", MEET_CALENDAR_ID)
    reload_settings()
    google_meet.forget_token()
    try:
        assert submit(pipeline, world["request_id"]).status_code == 200
        as_admin(pipeline, world)
        assert pipeline.client.post(f"{world['url']}/deliverables/logistics/meet").status_code == 200
        pipeline.outbound.calls.clear()

        res = pipeline.client.put(f"{world['url']}/dates", json={"start_date": "2026-07-27", "end_date": "2026-07-28"})
        assert res.status_code == 200, res.text
        body = res.json()

        # Reached teams (Design & Logistics) got last_change and notifications; Media (not reached) did not.
        for team in ("design", "logistics"):
            lc = task_of(body, team)["last_change"]
            assert lc is not None and lc["action"] == "notify"
            assert {c["field"] for c in lc["changes"]} == {"start_date", "end_date"}

        notified_depts = set(
            pipeline.session.scalars(
                select(PipelineNotifications.department_id).where(
                    PipelineNotifications.request_id == world["request_id"],
                    PipelineNotifications.kind == PipelineNotificationKind.REQUEST_AMENDED,
                )
            ).all()
        )
        assert world["design_dept"].id in notified_depts
        assert world["logistics_dept"].id in notified_depts
        assert world["ai"].id in notified_depts  # admin moved AI's dates
        assert world["media_dept"].id not in notified_depts

        # Generated Meet calendar event was patched to the new dates.
        patched = [c for c in pipeline.outbound.calls if c.method == "PATCH" and c.url.host == "www.googleapis.com"]
        assert [c.path for c in patched] == [f"/calendar/v3/calendars/{MEET_CALENDAR_ID}/events/{MEET_EVENT_ID}"]
        assert patched[0].json["start"]["dateTime"].startswith("2026-07-27")
    finally:
        google_meet.forget_token()


def test_unconfirmed_logistics_draft_does_not_leak_into_amendment_baseline(pipeline, world):
    assert submit(pipeline, world["request_id"]).status_code == 200
    pipeline.sign_in(world["logistics_officer"])
    current = task_of(pipeline.client.get(world["url"]).json(), "logistics")["deliverable"]
    save = pipeline.client.put(
        f"{world['url']}/deliverables/logistics",
        json={"deliverable": {**current, "venue": "Unconfirmed Draft Hall", "room": "999"}},
    )
    assert save.status_code == 200, save.text

    as_admin(pipeline, world)
    res = pipeline.client.post(f"{world['url']}/amend", json={"title": "Clean Title", "reason": "Fix typo"})
    assert res.status_code == 200, res.text
    amended_hist = [h for h in res.json()["history"] if h["action"] == "amended"][-1]
    assert [c["field"] for c in amended_hist["details"]["changes"]] == ["title"]
    assert event_of(pipeline, world["request_id"]).location == "التيك فالي (60)"


def test_migration_seeds_edit_event_settings_and_downgrades_cleanly(monkeypatch):
    from sqlalchemy.engine import make_url

    from app.DB.main import _build_connect_args
    from tests.conftest import _drill_server_root

    if "server_url" not in _drill_server_root:
        pytest.skip("needs testcontainer root URL")

    server_url = _drill_server_root["server_url"]
    scratch_db = "malleable_migration_drill"
    scratch_url = make_url(server_url).set(database=scratch_db).render_as_string(hide_password=False)
    server = create_engine(server_url, connect_args=_build_connect_args(server_url))
    try:
        with server.connect() as conn:
            conn.exec_driver_sql(f"CREATE DATABASE `{scratch_db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
        monkeypatch.setenv("DATABASE_URL", scratch_url)
        config = Config("alembic.ini")
        command.upgrade(config, "a7b8c9d0e1f2")
        engine = create_engine(scratch_url, connect_args=_build_connect_args(scratch_url))
        try:
            with engine.begin() as conn:
                conn.execute(text("INSERT IGNORE INTO shared_permissions (permission) VALUES ('pipeline.request')"))
                conn.execute(
                    text("INSERT INTO departments (ar_name, name, type) VALUES ('تجريبي', 'Drill', 'practical')")
                )
                dept_id = conn.execute(text("SELECT LAST_INSERT_ID()")).scalar_one()
                conn.execute(
                    text(
                        "INSERT INTO department_permissions (department_id, permission) VALUES (:d, 'pipeline.request')"
                    ),
                    {"d": dept_id},
                )
            command.upgrade(config, "cbb16f38b2b9")
            with engine.connect() as conn:
                shared = {row[0] for row in conn.execute(text("SELECT permission FROM shared_permissions"))}
                dept_perms = {
                    row[0]
                    for row in conn.execute(
                        text("SELECT permission FROM department_permissions WHERE department_id = :d"), {"d": dept_id}
                    )
                }
                assert "pipeline.edit_event_settings" in shared
                assert "pipeline.edit_event_settings" in dept_perms
                assert "pipeline.edit_submitted" not in shared
                assert "pipeline.publish_early" not in shared
            command.downgrade(config, "a7b8c9d0e1f2")
            with engine.connect() as conn:
                shared_after = {row[0] for row in conn.execute(text("SELECT permission FROM shared_permissions"))}
                dept_after = {
                    row[0]
                    for row in conn.execute(
                        text("SELECT permission FROM department_permissions WHERE department_id = :d"), {"d": dept_id}
                    )
                }
                assert "pipeline.edit_event_settings" not in shared_after
                assert "pipeline.edit_event_settings" not in dept_after
            command.upgrade(config, "head")
        finally:
            engine.dispose()
    finally:
        with server.connect() as conn:
            conn.exec_driver_sql(f"DROP DATABASE IF EXISTS `{scratch_db}`")
        server.dispose()
