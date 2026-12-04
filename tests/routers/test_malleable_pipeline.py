"""Malleable events pipeline: amending submitted and published requests, smart reopen, permissions, and two-way event sync."""

from datetime import datetime

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from app.DB.schema import DepartmentPermissions, EventRequests, Events, SharedPermissions
from tests.pipeline_support import book_complete, finish, submit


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
    assert media["status"] == "open"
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
                "is_official": 1,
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
    ev.start_datetime = datetime(2026, 7, 23, 16, 0)
    ev.end_datetime = datetime(2026, 7, 24, 18, 0)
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


def test_reopening_logistics_or_media_takes_a_ready_request_back_to_media_only(pipeline, world):
    submit(pipeline, world["request_id"])
    as_admin(pipeline, world)
    for team in ("design", "logistics", "media"):
        assert finish(pipeline, world["request_id"], team).status_code == 200
    assert pipeline.client.get(world["url"]).json()["stage"] == "ready"

    res = pipeline.client.post(f"{world['url']}/tasks/logistics/reopen", json={"reason": "Check the hall"})
    assert res.status_code == 200, res.text
    assert res.json()["stage"] == "media"
    assert finish(pipeline, world["request_id"], "logistics").status_code == 200
    assert pipeline.client.get(world["url"]).json()["stage"] == "ready"

    res = pipeline.client.post(
        f"{world['url']}/amend",
        json={"description": "New blurb", "team_actions": {"logistics": "reopen"}, "reason": "Re-verify"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["stage"] == "media"

    res = pipeline.client.post(f"{world['url']}/tasks/design/reopen", json={"reason": "New poster"})
    assert res.json()["stage"] == "in_review"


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
