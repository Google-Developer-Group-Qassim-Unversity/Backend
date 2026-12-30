"""A closed day is closed for everyone, however the event gets there. Today is 2026-07-15; the 21st is closed."""

import pytest

from app.services.permissions.catalogue import Perm
from tests.access_support import Club
from tests.factories import make_create_event_payload, make_event
from tests.pipeline_support import book_complete, submit

CLOSED = "2026-07-21"


@pytest.fixture
def world(pipeline):
    logistics, ai = pipeline.department("Logistics"), pipeline.department("AI")
    pipeline.department("Design")
    return {
        "logistics": pipeline.officer(logistics),
        "ai": ai,
        "ai_leader": pipeline.officer(ai),
        "boss": pipeline.person("Admin"),
    }


def close(pipeline, world, day=CLOSED):
    pipeline.sign_in(world["logistics"])
    closed = pipeline.client.put("/pipeline/calendar/bans", json={"dates": [day], "reason": "Exams"})
    assert closed.status_code == 200, closed.text


def book(pipeline, world, start="2026-07-20", end=CLOSED):
    return pipeline.client.post(
        "/pipeline/requests", json={"department_id": world["ai"].id, "start_date": start, "end_date": end}
    )


def refused(response):
    return response.status_code == 409 and response.json()["code"] == "day_banned"


def direct(seed_refs, world, day=CLOSED):
    event = make_event(start_datetime=f"{day}T18:00:00", end_datetime=f"{day}T20:00:00")
    return make_create_event_payload(seed_refs, department_id=world["ai"].id, event=event)


def edit(pipeline, event_id, event):
    actions = pipeline.client.get(f"/events/{event_id}/details").json()["actions"]
    return pipeline.client.put(f"/events/{event_id}", json={"event": event, "actions": actions})


def test_a_super_admin_reopens_a_closed_day_before_booking_it(pipeline, world):
    close(pipeline, world)
    pipeline.sign_in(world["boss"], super_admin=True)
    assert refused(book(pipeline, world))
    reopened = pipeline.client.request("DELETE", "/pipeline/calendar/bans", json={"dates": [CLOSED]})
    assert reopened.status_code == 200, reopened.text
    assert book(pipeline, world).status_code == 201


def test_a_request_cannot_move_onto_a_closed_day(pipeline, world):
    close(pipeline, world)
    pipeline.sign_in(world["boss"], super_admin=True)
    request_id = book(pipeline, world, "2026-07-23", "2026-07-23").json()["id"]
    moved = pipeline.client.put(
        f"/pipeline/requests/{request_id}/dates", json={"start_date": CLOSED, "end_date": CLOSED}
    )
    assert refused(moved), moved.text


def test_a_direct_event_cannot_be_made_or_moved_onto_a_closed_day(pipeline, world, seed_refs):
    close(pipeline, world)
    pipeline.sign_in(world["boss"], super_admin=True)
    assert refused(pipeline.client.post("/events/", json=direct(seed_refs, world)))

    created = pipeline.client.post("/events/", json=direct(seed_refs, world, "2026-07-22"))
    assert created.status_code == 201, created.text
    assert refused(edit(pipeline, created.json()["id"], direct(seed_refs, world)["event"]))


def test_an_event_on_a_day_closed_later_can_still_be_edited(pipeline, world, seed_refs):
    pipeline.sign_in(world["boss"], super_admin=True)
    created = pipeline.client.post("/events/", json=direct(seed_refs, world))
    assert created.status_code == 201, created.text
    close(pipeline, world)
    pipeline.sign_in(world["boss"], super_admin=True)
    later = {**direct(seed_refs, world)["event"], "end_datetime": f"{CLOSED}T21:00:00"}
    edited = edit(pipeline, created.json()["id"], later)
    assert edited.status_code == 200, edited.text


def test_approving_an_exception_reopens_the_day(pipeline, world):
    close(pipeline, world)
    pipeline.sign_in(world["ai_leader"])
    asked = pipeline.client.post(
        "/pipeline/exceptions",
        json={"department_id": world["ai"].id, "start_date": CLOSED, "end_date": CLOSED, "reason": "Only day"},
    )
    assert asked.status_code == 201, asked.text
    pipeline.sign_in(world["logistics"])
    approved = pipeline.client.post(f"/pipeline/exceptions/{asked.json()['id']}/answer", json={"approve": True})
    assert approved.status_code == 200, approved.text
    day = pipeline.client.get("/pipeline/calendar", params={"from": CLOSED, "to": CLOSED}).json()["days"][0]
    assert day["status"] == "held"


def test_someone_who_cannot_reopen_days_cannot_approve_a_closed_one(pipeline, world):
    close(pipeline, world)
    pipeline.sign_in(world["ai_leader"])
    asked = pipeline.client.post(
        "/pipeline/exceptions",
        json={"department_id": world["ai"].id, "start_date": CLOSED, "end_date": CLOSED, "reason": "Only day"},
    ).json()
    answers = pipeline.department("Answers")
    Club(pipeline.session, pipeline.client).department_permission(answers, Perm.PIPELINE_ANSWER_EXCEPTIONS)
    pipeline.sign_in(pipeline.officer(answers))
    answer = pipeline.client.post(f"/pipeline/exceptions/{asked['id']}/answer", json={"approve": True})
    assert answer.status_code == 403, answer.text


def test_the_list_says_which_forms_are_left(pipeline, world):
    def left(request_id):
        rows = pipeline.client.get("/pipeline/requests").json()["items"]
        return next(row["forms_left"] for row in rows if row["id"] == request_id)

    pipeline.sign_in(world["ai_leader"])
    request_id = book_complete(pipeline, world["ai"])
    assert left(request_id) == []
    url = f"/pipeline/requests/{request_id}"
    assert pipeline.client.put(f"{url}/briefs/design", json={"brief": {}}).status_code == 200
    assert left(request_id) == ["design"]
    assert pipeline.client.put(f"{url}/details", json={"day_modes": {}}).status_code == 200
    assert left(request_id) == ["event", "design", "logistics"]


def test_a_sent_request_has_no_forms_left(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book_complete(pipeline, world["ai"])
    assert submit(pipeline, request_id).status_code == 200
    rows = pipeline.client.get("/pipeline/requests").json()["items"]
    assert rows[0]["forms_left"] == []
