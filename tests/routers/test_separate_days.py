"""A booking on days that are not in a row: Sunday and Tuesday, with Monday left to everyone else.

Today is Friday 2026-07-10 and the first bookable day is the 14th. The 19th is a Sunday.
"""

from datetime import datetime

import pytest
from sqlalchemy import select

from app.config import reload_settings
from app.DB.schema import EventRequests, Events, PipelineCalendarEntries
from app.services import google_calendar, google_meet, pipeline_calendar, pipeline_notion
from tests.outbound import MEET_CALENDAR_ID
from tests.pipeline_support import COMPLETE_DESIGN, COMPLETE_DETAILS, COMPLETE_LOGISTICS, MEET_LINK, finish, submit

SUNDAY, MONDAY, TUESDAY = "2026-07-19", "2026-07-20", "2026-07-21"


@pytest.fixture
def world(pipeline):
    pipeline.freeze(datetime(2026, 7, 10, 9))
    logistics = [pipeline.department(name) for name in ("Design", "Logistics", "Media")][1]
    ai, web = pipeline.department("AI"), pipeline.department("Web")
    people = {"ai": pipeline.officer(ai), "web": pipeline.officer(web), "logistics": pipeline.officer(logistics)}
    pipeline.sign_in(people["ai"])
    return {"ai": ai, "web": web, "people": people, "admin": pipeline.person("Admin")}


def book(pipeline, department, *dates: str, **ends):
    return pipeline.client.post(
        "/pipeline/requests", json={"department_id": department.id} | ({"dates": dates} if dates else {}) | ends
    )


def booked(pipeline, department, *dates: str) -> str:
    """The id of a booking on ``dates`` with everything submit needs filled in."""
    response = book(pipeline, department, *dates)
    assert response.status_code == 201, response.text
    url = f"/pipeline/requests/{response.json()['id']}"
    modes = {day: "online" if i else "on_site" for i, day in enumerate(dates)}
    details = {**COMPLETE_DETAILS, **pipeline.tier, "day_modes": modes}
    for path, body in (
        ("details", details),
        ("briefs/design", {"brief": COMPLETE_DESIGN}),
        ("briefs/logistics", {"brief": COMPLETE_LOGISTICS}),
    ):
        response = pipeline.client.put(f"{url}/{path}", json=body)
        assert response.status_code == 200, response.text
    return response.json()["id"]


def published(pipeline, world, *dates: str) -> tuple[str, Events]:
    request_id = booked(pipeline, world["ai"], *dates)
    assert submit(pipeline, request_id).status_code == 200
    pipeline.sign_in(world["admin"], super_admin=True)
    for team in ("design", "logistics", "media"):
        done = finish(pipeline, request_id, team)
        assert done.status_code == 200, done.text
    response = pipeline.client.post(f"/pipeline/requests/{request_id}/publish")
    assert response.status_code == 200, response.text
    return request_id, event_of(pipeline, request_id)


def event_of(pipeline, request_id: str) -> Events:
    pipeline.session.expire_all()
    event = pipeline.session.get(Events, pipeline.session.get(EventRequests, request_id).event_id)
    assert event is not None
    return event


def days_of(event: Events) -> list[str]:
    return [day.starts_at.date().isoformat() for day in event.days]


def read(pipeline, request_id: str) -> dict:
    return pipeline.client.get(f"/pipeline/requests/{request_id}").json()


def statuses(pipeline) -> dict[str, str]:
    days = pipeline.client.get("/pipeline/calendar", params={"from": SUNDAY, "to": "2026-07-23"}).json()["days"]
    return {day["date"]: day["status"] for day in days}


def confirmation(body: dict) -> dict:
    return next(task for task in body["tasks"] if task["team"] == "logistics")["deliverable"]


# ---------------------------------------------------------------- booking


def test_the_free_day_is_another_departments_to_book(pipeline, world):
    mine = book(pipeline, world["ai"], TUESDAY, SUNDAY)
    assert mine.status_code == 201, mine.text
    body = mine.json()
    assert (body["dates"], body["start_date"], body["end_date"]) == ([SUNDAY, TUESDAY], SUNDAY, TUESDAY)
    assert statuses(pipeline)[MONDAY] == "open"

    pipeline.sign_in(world["people"]["web"])
    assert book(pipeline, world["web"], SUNDAY, MONDAY).json()["code"] == "day_taken"
    assert book(pipeline, world["web"], MONDAY).status_code == 201


def test_a_taken_or_closed_day_between_does_not_block(pipeline, world):
    pipeline.sign_in(world["people"]["logistics"])
    closed = pipeline.client.put("/pipeline/calendar/bans", json={"dates": [MONDAY], "reason": "اختبارات"})
    assert closed.status_code == 200, closed.text
    pipeline.sign_in(world["people"]["web"])
    assert book(pipeline, world["web"], "2026-07-22").status_code == 201

    pipeline.sign_in(world["people"]["ai"])
    assert book(pipeline, world["ai"], SUNDAY, MONDAY, TUESDAY).status_code == 409
    assert book(pipeline, world["ai"], SUNDAY, TUESDAY, "2026-07-23").status_code == 201


def test_the_limit_counts_days_not_the_span(pipeline, world):
    spread = [SUNDAY, TUESDAY, "2026-07-26", "2026-08-02"]
    five = book(pipeline, world["ai"], *spread, "2026-08-04")
    assert (five.status_code, five.json()["code"]) == (422, "range_too_long")
    assert book(pipeline, world["ai"], *spread).status_code == 201


def test_a_first_and_a_last_day_still_mean_every_day(pipeline, world):
    body = book(pipeline, world["ai"], start_date=SUNDAY, end_date=TUESDAY).json()
    assert body["dates"] == [SUNDAY, MONDAY, TUESDAY]
    too_long = book(pipeline, world["ai"], start_date="2026-08-02", end_date="2026-08-06")
    assert too_long.json()["code"] == "range_too_long"


@pytest.mark.parametrize("body", [{}, {"dates": []}, {"start_date": SUNDAY}])
def test_a_booking_needs_days(pipeline, world, body):
    assert book(pipeline, world["ai"], **body).status_code == 422


def test_a_late_request_can_have_a_gap(pipeline, world):
    late = ["2026-07-12", "2026-07-14"]
    asked = pipeline.client.post(
        "/pipeline/exceptions", json={"department_id": world["ai"].id, "dates": late, "reason": "المتحدث مسافر"}
    )
    assert asked.status_code == 201, asked.text
    assert (asked.json()["dates"], asked.json()["end_date"]) == (late, late[1])
    pipeline.sign_in(world["people"]["logistics"])
    approved = pipeline.client.post(f"/pipeline/exceptions/{asked.json()['id']}/answer", json={"approve": True})
    assert approved.status_code == 200, approved.text
    pipeline.sign_in(world["people"]["ai"])
    assert read(pipeline, approved.json()["request_id"])["dates"] == late


def test_a_super_admins_overlaps_skip_the_free_day(pipeline, world):
    book(pipeline, world["ai"], SUNDAY, TUESDAY)
    pipeline.sign_in(world["admin"], super_admin=True)

    def overlaps(**params):
        return len(pipeline.client.get("/pipeline/overlaps", params=params).json()["requests"])

    assert overlaps(dates=[MONDAY]) == 0
    assert overlaps(dates=[MONDAY, TUESDAY]) == 1
    assert overlaps(**{"from": SUNDAY, "to": MONDAY}) == 1


# ---------------------------------------------------------------- from preparation to the event


def test_the_published_event_is_on_its_two_days(pipeline, world):
    request_id, event = published(pipeline, world, SUNDAY, TUESDAY)
    assert days_of(event) == [SUNDAY, TUESDAY]
    assert read(pipeline, request_id)["dates"] == [SUNDAY, TUESDAY]
    assert statuses(pipeline)[MONDAY] == "open"


def test_a_form_that_knows_no_days_keeps_the_gap(pipeline, world):
    """An Admin page opened before the deploy sends Logistics' form back without ``dates``."""
    request_id = booked(pipeline, world["ai"], SUNDAY, TUESDAY)
    assert submit(pipeline, request_id).status_code == 200
    pipeline.sign_in(world["people"]["logistics"])
    form = confirmation(read(pipeline, request_id))
    assert form["dates"] == [SUNDAY, TUESDAY]
    old = {key: value for key, value in form.items() if key != "dates"}
    saved = pipeline.client.put(
        f"/pipeline/requests/{request_id}/deliverables/logistics", json={"deliverable": {**old, "room": "B2"}}
    )
    assert saved.status_code == 200, saved.text
    assert confirmation(saved.json())["dates"] == [SUNDAY, TUESDAY]


def test_logistics_can_confirm_other_separate_days(pipeline, world):
    request_id = booked(pipeline, world["ai"], SUNDAY, MONDAY)
    assert submit(pipeline, request_id).status_code == 200
    pipeline.sign_in(world["people"]["logistics"])
    form = confirmation(read(pipeline, request_id)) | {
        "dates": [SUNDAY, TUESDAY],
        "start_date": SUNDAY,
        "end_date": TUESDAY,
        "day_modes": {SUNDAY: "on_site", TUESDAY: "on_site"},
        "meet_link": MEET_LINK,
        "change_reason": "المسرح محجوز الاثنين",
    }
    url = f"/pipeline/requests/{request_id}"
    saved = pipeline.client.put(f"{url}/deliverables/logistics", json={"deliverable": form})
    assert saved.status_code == 200, saved.text
    done = pipeline.client.post(f"{url}/tasks/logistics/complete")
    assert done.status_code == 200, done.text
    assert done.json()["dates"] == [SUNDAY, TUESDAY]
    assert days_of(event_of(pipeline, request_id)) == [SUNDAY, TUESDAY]
    assert statuses(pipeline)[MONDAY] == "open"


def test_amending_moves_each_day(pipeline, world):
    request_id, _ = published(pipeline, world, SUNDAY, TUESDAY)
    url = f"/pipeline/requests/{request_id}/amend"

    # The two ends a week later: the same pattern, a week later.
    moved = pipeline.client.post(url, json={"start_date": "2026-07-26", "end_date": "2026-07-28", "reason": "تأجيل"})
    assert moved.status_code == 200, moved.text
    assert moved.json()["dates"] == ["2026-07-26", "2026-07-28"]
    assert days_of(event_of(pipeline, request_id)) == ["2026-07-26", "2026-07-28"]

    amended = pipeline.client.post(url, json={"dates": ["2026-07-26", "2026-07-29"], "reason": "القاعة"})
    assert amended.status_code == 200, amended.text
    assert days_of(event_of(pipeline, request_id)) == ["2026-07-26", "2026-07-29"]
    assert set(amended.json()["details"]["day_modes"]) == {"2026-07-26", "2026-07-29"}
    [change] = [
        c
        for h in amended.json()["history"]
        for c in (h["details"] or {}).get("changes", [])
        if c["to"] and "29" in str(c["to"]) and c["field"] == "dates"
    ]
    assert change["from"] == ["2026-07-26", "2026-07-28"]


def test_editing_the_event_to_separate_days_frees_the_day_between(pipeline, world):
    request_id, event = published(pipeline, world, SUNDAY, MONDAY, TUESDAY)
    details = pipeline.client.get(f"/events/{event.id}/details").json()
    days = [
        {"starts_at": day["starts_at"], "ends_at": day["ends_at"]}
        for day in pipeline.client.get(f"/events/{event.id}").json()["days"]
        if day["date"] != MONDAY
    ]
    edited = pipeline.client.put(
        f"/events/{event.id}", json={"event": details["event"], "actions": details["actions"], "days": days}
    )
    assert edited.status_code == 200, edited.text
    assert read(pipeline, request_id)["dates"] == [SUNDAY, TUESDAY]
    assert statuses(pipeline)[MONDAY] == "open"


def test_between_its_days_the_event_is_upcoming_not_running(pipeline, world):
    _, event = published(pipeline, world, SUNDAY, TUESDAY)
    event_id = event.id

    def phase(day: int, hour: int) -> str:
        """At ``hour`` in Riyadh, from the event itself, after checking that the list agrees."""
        pipeline.freeze(datetime(2026, 7, day, hour - 3))
        now = pipeline.client.get(f"/events/{event_id}").json()["phase"]
        for name in ("upcoming", "live", "ended"):
            listed = pipeline.client.get("/events/paginated", params={"phase": name}).json()
            assert (event_id in [item["id"] for item in listed["items"]]) == (name == now)
        return now

    assert [phase(18, 11), phase(19, 11), phase(20, 11), phase(21, 9), phase(21, 11), phase(21, 13)] == [
        "upcoming",
        "live",
        "upcoming",
        "upcoming",
        "live",
        "ended",
    ]


# ---------------------------------------------------------------- outside services


def test_google_gets_each_day_and_not_the_one_between(pipeline, world, monkeypatch):
    monkeypatch.setenv("GOOGLE_CALENDAR_ID", "team")
    monkeypatch.setenv("GOOGLE_CALENDAR_REFRESH_TOKEN", "1//calendar-test")
    monkeypatch.setenv("GOOGLE_MEET_CLIENT_ID", "client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_MEET_CLIENT_SECRET", "secret")
    monkeypatch.setenv("GOOGLE_MEET_REFRESH_TOKEN", "1//refresh")
    monkeypatch.setenv("GOOGLE_MEET_CALENDAR_ID", MEET_CALENDAR_ID)
    reload_settings()
    google_meet.forget_token()
    monkeypatch.setattr(google_calendar, "access_token", lambda: "ya29.test")

    request_id = booked(pipeline, world["ai"], SUNDAY, TUESDAY)
    assert submit(pipeline, request_id).status_code == 200
    entry = f"/calendar/v3/calendars/team/events/{pipeline_calendar.event_id(request_id)}"
    team = [call.json for call in pipeline.outbound.to(entry) if call.method == "PUT"][-1]
    assert team["start"]["dateTime"].startswith(SUNDAY)
    assert team["recurrence"] == ["RDATE;TZID=Asia/Riyadh:20260721T100000"]

    pipeline.sign_in(world["people"]["logistics"])
    made = pipeline.client.post(f"/pipeline/requests/{request_id}/deliverables/logistics/meet")
    assert made.status_code == 200, made.text
    meeting = pipeline.outbound.one(f"/calendar/v3/calendars/{MEET_CALENDAR_ID}/events").json
    assert meeting["start"]["dateTime"].startswith(SUNDAY)
    assert meeting["recurrence"] == ["RDATE;TZID=Asia/Riyadh:20260721T100000"]
    google_meet.forget_token()
    assert pipeline.session.scalar(
        select(PipelineCalendarEntries).where(PipelineCalendarEntries.request_id == request_id)
    )


def test_emails_and_the_notion_card_name_the_two_days(pipeline, world):
    request_id = booked(pipeline, world["ai"], SUNDAY, TUESDAY)
    assert submit(pipeline, request_id).status_code == 200
    assert any("19 و21 يوليو" in email.html for email in pipeline.outbound.emails)

    request = pipeline.session.get(EventRequests, request_id)
    # Notion's date is one stretch, so it covers the first days in a row; the card's text has every day.
    assert pipeline_notion._date(request.dates) == {"date": {"start": SUNDAY, "end": None}}
    assert f"{SUNDAY} , {TUESDAY}" in str(pipeline_notion.event_facts(request))
