"""Publishing a ready request as a real event."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.DB.schema import (
    DepartmentsLogs,
    EventRequests,
    EventRequestTasks,
    Events,
    Forms,
    Logs,
    Modifications,
    PipelinePenalties,
)
from tests.pipeline_support import MEET_LINK, book_complete, finish, submit


@pytest.fixture
def world(pipeline, seed_refs):
    design, logistics, media = (pipeline.department(n) for n in ("Design", "Logistics", "Media"))
    ai = pipeline.department("AI")
    leader = pipeline.officer(ai)
    admin = pipeline.person("Admin")
    pipeline.sign_in(leader)
    request_id = book_complete(pipeline, ai)
    submit(pipeline, request_id)
    return {
        "ai": ai,
        "leader": leader,
        "admin": admin,
        "request_id": request_id,
        "actions": {"department_action_id": seed_refs.dept_action.id, "member_action_id": seed_refs.member_action.id},
    }


def finish_all(pipeline, world):
    pipeline.sign_in(world["admin"], super_admin=True)
    for team in ("design", "logistics", "media"):
        assert finish(pipeline, world["request_id"], team).status_code == 200
    pipeline.sign_in(world["leader"])


def publish(pipeline, world):
    return pipeline.client.post(f"/pipeline/requests/{world['request_id']}/publish")


def test_publish_is_refused_until_every_team_is_done(pipeline, world):
    response = publish(pipeline, world)
    assert response.status_code == 409
    assert response.json()["code"] == "not_ready"


def test_publish_creates_the_event_like_post_events(pipeline, world):
    finish_all(pipeline, world)
    response = publish(pipeline, world)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stage"] == "published"

    event = pipeline.session.get(Events, body["event_id"])
    assert event.name == "Intro to ML"
    # Publishing is the team's decision: the event is published straight away.
    assert event.status.value == "published"
    assert event.published_at is not None
    # One on-site day, so on-site at the venue Logistics confirmed, with the Meet link for the online day.
    assert event.location_type.value == "on-site"
    assert event.location == "التيك فالي (60)"
    assert event.meeting_url == MEET_LINK
    assert event.description == "Hands-on machine learning"
    # Design's poster is the event's image.
    design = next(t for t in body["tasks"] if t["team"] == "design")
    assert event.image_url == design["deliverable"]["poster_url"]
    assert event.start_datetime == datetime(2026, 7, 20, 10, 0)
    assert event.end_datetime == datetime(2026, 7, 21, 12, 0)
    assert event.is_official == 1
    # Pipeline events start as beginner; staff change it from the event's edit page.
    assert event.level.value == "beginner"
    form = pipeline.session.scalar(select(Forms).where(Forms.event_id == event.id))
    assert form.form_type.value == "registration"
    logs = pipeline.session.scalars(select(Logs).where(Logs.event_id == event.id)).all()
    assert {log.action_id for log in logs} == set(world["actions"].values())

    days = pipeline.client.get("/pipeline/calendar", params={"from": "2026-07-20", "to": "2026-07-21"}).json()["days"]
    assert [d["status"] for d in days] == ["published", "published"]


def test_the_published_event_shows_up_in_events(pipeline, world):
    finish_all(pipeline, world)
    event_id = publish(pipeline, world).json()["event_id"]
    pipeline.sign_in(world["admin"], super_admin=True)
    items = pipeline.client.get("/events/paginated", params={"page_size": 100}).json()["items"]
    assert event_id in [i["id"] for i in items]


def test_a_late_penalty_is_taken_off_once(pipeline, world):
    from app.DB.schema import Bonuses, BonusGrantRecipients, BonusGrants

    pipeline.sign_in(world["admin"], super_admin=True)
    url = f"/pipeline/requests/{world['request_id']}"
    pipeline.client.post(f"{url}/return", json={"notes": "fix"})
    pipeline.freeze(pipeline.now + timedelta(hours=12 + 30))
    pipeline.client.post(f"{url}/resubmit")
    finish_all(pipeline, world)

    event_id = publish(pipeline, world).json()["event_id"]
    penalty = pipeline.session.scalar(
        select(PipelinePenalties).where(PipelinePenalties.request_id == world["request_id"])
    )
    pipeline.session.refresh(penalty)
    assert penalty.applied_bonus_grant_id is not None
    grant = pipeline.session.get(BonusGrants, penalty.applied_bonus_grant_id)
    assert grant is not None
    assert grant.points == -2
    bonus = pipeline.session.get(Bonuses, grant.bonus_id)
    assert bonus is not None
    assert bonus.event_id == event_id
    # The event lasts two days, so its department log has a row per day.
    # The penalty sits on its own bonus grant with one recipient row, so it counts once, not twice.
    recipients = pipeline.session.scalars(
        select(BonusGrantRecipients).where(BonusGrantRecipients.bonus_grant_id == grant.id)
    ).all()
    assert [row.department_id for row in recipients] == [world["ai"].id]
    department_log = pipeline.session.scalar(
        select(Logs).where(Logs.event_id == event_id, Logs.action_id == world["actions"]["department_action_id"])
    )
    assert pipeline.session.scalars(select(Modifications).where(Modifications.log_id == department_log.id)).all() == []

    assert publish(pipeline, world).status_code == 409  # already published: nothing twice


def test_the_requester_is_responsible_and_the_publisher_is_recorded(pipeline, world):
    finish_all(pipeline, world)
    pipeline.sign_in(world["admin"], super_admin=True)
    event_id = publish(pipeline, world).json()["event_id"]

    event = pipeline.session.get(Events, event_id)
    assert event.responsible_member_id == world["leader"].id
    # The event was made at submit, by whoever submitted; who published it is on the request.
    assert event.created_by == world["leader"].id
    request = pipeline.session.get(EventRequests, world["request_id"])
    pipeline.session.refresh(request)
    assert request.published_by == world["admin"].id
    details = pipeline.client.get(f"/events/{event_id}/details").json()
    assert details["responsible"] == {"member_id": world["leader"].id, "name": world["leader"].name}
    assert details["created_by"] == {"member_id": world["leader"].id, "name": world["leader"].name}


def test_another_department_cannot_publish(pipeline, world):
    finish_all(pipeline, world)
    other = pipeline.department("Cyber")
    pipeline.sign_in(pipeline.officer(other))
    assert publish(pipeline, world).status_code == 403


def test_a_department_cannot_publish_before_every_team_is_done(pipeline, world):
    url = f"/pipeline/requests/{world['request_id']}"
    for team in ("design", "logistics"):
        pipeline.sign_in(world["leader"])
        assert publish_is_refused(pipeline, world)
        assert pipeline.client.get(url).json()["actions"]["can_publish"] is False
        pipeline.sign_in(world["admin"], super_admin=True)
        assert finish(pipeline, world["request_id"], team).status_code == 200
    pipeline.sign_in(world["leader"])
    assert publish_is_refused(pipeline, world)
    assert pipeline.client.get(url).json()["actions"]["can_publish"] is False

    pipeline.sign_in(world["admin"], super_admin=True)
    assert finish(pipeline, world["request_id"], "media").status_code == 200
    pipeline.sign_in(world["leader"])
    assert pipeline.client.get(url).json()["actions"]["can_publish"] is True
    assert publish(pipeline, world).status_code == 200
    assert publish(pipeline, world).status_code == 409
    events = pipeline.session.scalars(select(Events).where(Events.name == "Intro to ML")).all()
    assert len(events) == 1


def publish_is_refused(pipeline, world) -> bool:
    response = publish(pipeline, world)
    return response.status_code == 409 and response.json()["code"] == "not_ready"


def test_deleting_a_published_event_takes_everything_with_it(pipeline, world):
    """Bug #6: the request, its tasks and penalty, the event's points and the penalty's discount all go,
    and the days are free again."""
    booked_at = pipeline.now
    pipeline.sign_in(world["admin"], super_admin=True)
    url = f"/pipeline/requests/{world['request_id']}"
    pipeline.client.post(f"{url}/return", json={"notes": "fix"})
    pipeline.freeze(pipeline.now + timedelta(hours=12 + 30))
    pipeline.client.post(f"{url}/resubmit")
    finish_all(pipeline, world)
    event_id = publish(pipeline, world).json()["event_id"]
    from app.DB.schema import Bonuses, BonusGrants

    penalty = pipeline.session.scalar(
        select(PipelinePenalties).where(PipelinePenalties.request_id == world["request_id"])
    )
    pipeline.session.refresh(penalty)
    assert penalty.applied_bonus_grant_id is not None
    grant = pipeline.session.get(BonusGrants, penalty.applied_bonus_grant_id)
    assert grant is not None
    bonus = pipeline.session.get(Bonuses, grant.bonus_id)
    assert bonus is not None and bonus.event_id == event_id and bonus.is_public
    log_ids = pipeline.session.scalars(select(Logs.id).where(Logs.event_id == event_id)).all()
    bonus_id = bonus.id
    grant_id = grant.id

    pipeline.sign_in(world["admin"], super_admin=True)
    preview = pipeline.client.get(f"/events/{event_id}/deletion-impact")
    assert preview.status_code == 200, preview.text
    counts = {row["key"]: row["count"] for row in preview.json()["resources"]}
    assert counts["event_requests"] == 1
    assert counts["event_request_tasks"] == 3
    assert counts["pipeline_penalties"] == 1
    # The penalty's public bonus, and the hidden one holding the three teams' delivery points.
    assert counts["bonuses"] == 2
    assert counts["bonus_grants"] == 4
    assert counts["bonus_grant_recipients"] == 4
    response = pipeline.client.delete(f"/events/{event_id}")
    assert response.status_code == 200, response.text

    pipeline.session.expire_all()
    assert pipeline.session.get(Events, event_id) is None
    assert pipeline.session.get(EventRequests, world["request_id"]) is None
    assert (
        pipeline.session.scalars(
            select(EventRequestTasks).where(EventRequestTasks.request_id == world["request_id"])
        ).all()
        == []
    )
    assert (
        pipeline.session.scalars(
            select(PipelinePenalties).where(PipelinePenalties.request_id == world["request_id"])
        ).all()
        == []
    )
    # Points: the event's department and member rows, and the penalty's bonus grant.
    assert pipeline.session.scalars(select(DepartmentsLogs).where(DepartmentsLogs.log_id.in_(log_ids))).all() == []
    assert pipeline.session.get(Bonuses, bonus_id) is None
    assert pipeline.session.get(BonusGrants, grant_id) is None
    assert pipeline.client.get(url).status_code == 404

    # Back to before the late resubmit, when those days were past the lockout.
    pipeline.freeze(booked_at)
    days = pipeline.client.get("/pipeline/calendar", params={"from": "2026-07-20", "to": "2026-07-21"}).json()["days"]
    assert [d["status"] for d in days] == ["open", "open"]
    other = pipeline.department("Cyber")
    pipeline.sign_in(pipeline.officer(other))
    booked = pipeline.client.post(
        "/pipeline/requests", json={"department_id": other.id, "start_date": "2026-07-20", "end_date": "2026-07-21"}
    )
    assert booked.status_code == 201, booked.text


def test_the_event_is_what_logistics_confirmed(pipeline, world):
    """Logistics booked another day, time and room; the event says so, not the request."""
    pipeline.sign_in(world["admin"], super_admin=True)
    url = f"/pipeline/requests/{world['request_id']}"
    finish(pipeline, world["request_id"], "design")
    tasks = pipeline.client.get(url).json()["tasks"]
    confirmation = next(t for t in tasks if t["team"] == "logistics")["deliverable"]
    confirmation.update(
        start_date="2026-07-27",
        end_date="2026-07-27",
        day_modes={"2026-07-27": "on_site"},
        daily_start_time="13:00",
        daily_end_time="15:30",
        venue="بيت الثقافة",
        room="Hall 2",
        description="Confirmed description",
        change_reason="The hall was taken; the university offered the 27th",
    )
    assert pipeline.client.put(f"{url}/deliverables/logistics", json={"deliverable": confirmation}).status_code == 200
    assert pipeline.client.post(f"{url}/tasks/logistics/complete").status_code == 200
    assert finish(pipeline, world["request_id"], "media").status_code == 200

    event = pipeline.session.get(Events, publish(pipeline, world).json()["event_id"])
    assert (event.start_datetime, event.end_datetime) == (datetime(2026, 7, 27, 13, 0), datetime(2026, 7, 27, 15, 30))
    assert event.location == "بيت الثقافة · Hall 2"
    assert event.meeting_url is None
    assert event.description == "Confirmed description"
    assert event.responsible_member_id == world["leader"].id


def test_publish_needs_a_points_tier(pipeline, world):
    finish_all(pipeline, world)
    pipeline.session.execute(
        update(EventRequests)
        .where(EventRequests.id == world["request_id"])
        .values(department_action_id=None, member_action_id=None)
    )
    pipeline.session.commit()
    response = publish(pipeline, world)
    assert response.status_code == 409
    assert response.json()["code"] == "no_points_tier"


# ---------------------------------------------------------------- the member app's live push


def _no_delivery(monkeypatch):
    """Routes kick delivery after their commit; here nothing is sent (tests/test_push_cases.py ``kicks``)."""
    from app.services.push import delivery

    async def kick() -> None:
        return None

    monkeypatch.setattr(delivery, "kick", kick)


def _published_mixed_event(pipeline, world):
    """Published from Logistics' confirmation: 07-20 on-site, 07-21 online, 10:00-12:00, with the Meet link."""
    from tests.push_support import add_device, make_member, register

    finish_all(pipeline, world)
    event = pipeline.session.get(Events, publish(pipeline, world).json()["event_id"])
    member = make_member(pipeline.session)
    add_device(pipeline.session, member)
    register(pipeline.session, event, member)
    pipeline.session.commit()
    return event, member


def _live_keys(pipeline, now):
    from app.DB.schema import PushKind, PushNotifications
    from app.services.pipeline_sweep import run_sweep

    run_sweep(pipeline.session, now)
    pipeline.session.commit()
    pipeline.session.expire_all()
    return pipeline.session.scalars(
        select(PushNotifications.dedupe_key).where(PushNotifications.kind == PushKind.EVENT_LIVE)
    ).all()


def test_a_mixed_events_online_day_goes_live_while_it_has_its_link(pipeline, world, push_on, monkeypatch):
    _no_delivery(monkeypatch)
    event, member = _published_mixed_event(pipeline, world)
    assert _live_keys(pipeline, datetime(2026, 7, 20, 7, 5)) == []  # day 1, on-site (10:05 Riyadh)
    assert _live_keys(pipeline, datetime(2026, 7, 21, 7, 5)) == [f"event_live:{event.id}:2026-07-21:{member.id}"]


def test_an_edit_clears_a_mixed_events_link_and_with_it_the_live_push(pipeline, world, push_on, monkeypatch):
    """The edit form clears the link of an event that is not online (unchanged by this PR): no link, no live push."""
    _no_delivery(monkeypatch)
    event, member = _published_mixed_event(pipeline, world)
    pipeline.sign_in(world["admin"], super_admin=True)
    details = pipeline.client.get(f"/events/{event.id}/details").json()
    moved = {
        "name": event.name,
        "description": event.description,
        "location_type": "on-site",
        "location": event.location,
        "start_datetime": "2026-07-27T10:00:00",
        "end_datetime": "2026-07-28T12:00:00",
        "status": "published",
        "image_url": event.image_url,
        "is_official": event.is_official,
    }
    edited = pipeline.client.put(f"/events/{event.id}", json={"event": moved, "actions": details["actions"]})
    assert edited.status_code == 200, edited.text
    pipeline.session.expire_all()
    assert pipeline.session.get(Events, event.id).meeting_url is None
    assert _live_keys(pipeline, datetime(2026, 7, 28, 7, 5)) == []


def test_a_mixed_events_link_removed_before_delivery_skips_the_live_push(
    pipeline, world, push_on, apns_mock, monkeypatch
):
    from app.DB.schema import PushKind, PushNotifications, PushStatus
    from tests.push_support import deliver

    _no_delivery(monkeypatch)
    event, member = _published_mixed_event(pipeline, world)
    assert _live_keys(pipeline, datetime(2026, 7, 21, 7, 5))
    pipeline.sign_in(world["admin"], super_admin=True)
    cleared = pipeline.client.put(f"/events/{event.id}/meeting-url", json={"meeting_url": None})
    assert cleared.status_code == 200, cleared.text
    pipeline.freeze(datetime(2026, 7, 21, 7, 6))
    deliver()
    pipeline.session.expire_all()
    row = pipeline.session.scalars(select(PushNotifications).where(PushNotifications.kind == PushKind.EVENT_LIVE)).one()
    assert (row.status, row.last_error) == (PushStatus.SKIPPED, "no_link")
    assert apns_mock.requests == []
