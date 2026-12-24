"""Events on separate days, moving days that were attended, and which day a check-in counts for."""

from datetime import date, datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.DB import event_days
from app.DB.schema import Events
from tests.event_support import days
from tests.factories import make_create_event_payload, make_event
from tests.routers.test_attendance import create_test_member, make_attendance_token
from tests.utils import assert_2xx

pytestmark = pytest.mark.usefixtures("outbound")

SUNDAY = {"starts_at": "2026-07-05T18:00:00", "ends_at": "2026-07-05T21:00:00"}
WEDNESDAY = {"starts_at": "2026-07-08T17:00:00", "ends_at": "2026-07-08T20:00:00"}
IOS = {"X-App-Version": "1.1.3", "X-App-Build": "40"}


def create(client: TestClient, seed_refs, **overrides) -> dict:
    payload = make_create_event_payload(seed_refs, event=make_event(status="published"), **overrides)
    response = client.post("/events", json=payload)
    assert_2xx(response)
    return client.get(f"/events/{response.json()['id']}").json()


def edit_body(client: TestClient, event_id: int, **changes) -> dict:
    details = client.get(f"/events/{event_id}/details").json()
    return {"event": {**details["event"], **changes}, "actions": details["actions"]}


def department_points(client: TestClient, seed_refs) -> int:
    return client.get(f"/points/departments/{seed_refs.dept_business.id}").json()["department"]["total_points"]


def mark(client: TestClient, event_id: int, member_id: int, **which) -> dict:
    response = client.post(f"/attendance/{event_id}/manual", json={"member_ids": [member_id], **which})
    assert_2xx(response)
    return response.json()


def attended_days(client: TestClient, event_id: int) -> list[str]:
    [record] = client.get(f"/attendance/{event_id}", params={"type": "detailed"}).json()["attendance"]
    return [day["event_day_id"] for day in record["days"]]


def check_in(client: TestClient, event_id: int, now: datetime):
    with patch("app.routers.attendance.datetime") as clock:
        clock.now.return_value = now
        return client.post(f"/attendance/{event_id}?token={make_attendance_token(event_id)}")


# ---------------------------------------------------------------- separate days


def test_an_event_on_sunday_and_wednesday_has_two_days(admin_client: TestClient, seed_refs):
    event = create(admin_client, seed_refs, days=[WEDNESDAY, SUNDAY])

    assert [(d["date"], d["starts_at"], d["ends_at"]) for d in event["days"]] == [
        ("2026-07-05", SUNDAY["starts_at"], SUNDAY["ends_at"]),
        ("2026-07-08", WEDNESDAY["starts_at"], WEDNESDAY["ends_at"]),
    ]
    assert (event["start_datetime"], event["end_datetime"]) == (SUNDAY["starts_at"], WEDNESDAY["ends_at"])
    # The department is paid for two days, not for the four dates between.
    assert department_points(admin_client, seed_refs) == 2 * seed_refs.dept_action.points


def test_only_its_own_days_take_a_check_in(admin_client, clerk_client, db_session, seed_refs):
    event = create(admin_client, seed_refs, days=[SUNDAY, WEDNESDAY])
    create_test_member(db_session)

    between = check_in(clerk_client, event["id"], datetime(2026, 7, 7, 18, 30))
    assert (between.status_code, between.json()["code"]) == (400, "outside_event_dates")
    wednesday = check_in(clerk_client, event["id"], datetime(2026, 7, 8, 17, 30))
    assert_2xx(wednesday)
    assert (wednesday.json()["day"], wednesday.json()["total_days"]) == (2, 2)


def test_both_days_earn_the_certificate(admin_client, db_session, seed_refs):
    event = create(admin_client, seed_refs, days=[SUNDAY, WEDNESDAY])
    first, second = (day["id"] for day in event["days"])
    eligible = f"/emails/certificate-event/eligible-count/{event['id']}"

    mark(admin_client, event["id"], seed_refs.ahmed.id, event_day_ids=[first])
    assert admin_client.get(eligible).json()["eligible_count"] == 0
    mark(admin_client, event["id"], seed_refs.ahmed.id, event_day_ids=[second])
    assert admin_client.get(eligible).json()["eligible_count"] == 1
    points = admin_client.get(f"/points/members/{seed_refs.ahmed.id}").json()["member"]["total_points"]
    assert points == 2 * seed_refs.member_action.points
    [row] = admin_client.get(f"/points/members/{seed_refs.ahmed.id}").json()["history"]
    assert row["dates"] == ["2026-07-05", "2026-07-08"]


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [SUNDAY, {"starts_at": "2026-07-05T22:00:00", "ends_at": "2026-07-05T23:00:00"}],
        [{"starts_at": "2026-07-05T18:00:00", "ends_at": "2026-07-05T17:00:00"}],
        [{"starts_at": "2026-07-05T18:00:00", "ends_at": "2026-07-06T18:00:00"}],
    ],
)
def test_days_an_event_cannot_have_are_refused(admin_client, seed_refs, bad):
    payload = make_create_event_payload(seed_refs, event=make_event(status="published"), days=bad)
    assert admin_client.post("/events", json=payload).status_code == 422


# ---------------------------------------------------------------- shipped iOS builds, on separate days


def ios_day_numbers(event: dict) -> range:
    """gdg-app src/features/admin/event/model.ts dayNumbers: every calendar date of the span."""
    start, end = (datetime.fromisoformat(event[key]) for key in ("start_datetime", "end_datetime"))
    return range(1, (end - start).days + 2)


def ios_day_of_record(event: dict, record_date: str) -> int | None:
    """gdg-app src/features/admin/event/model.ts dayOfRecord."""
    shift = timedelta(hours=6)
    start = datetime.fromisoformat(event["start_datetime"])
    key = (datetime.fromisoformat(record_date) - shift).date()
    return next((n for n in ios_day_numbers(event) if (start + timedelta(days=n - 1) - shift).date() == key), None)


def test_an_old_app_reads_and_marks_the_right_days(admin_client, db_session, seed_refs):
    event = create(admin_client, seed_refs, days=[SUNDAY, WEDNESDAY])
    url = f"/attendance/{event['id']}"
    admin_client.headers.update(IOS)

    # It offers days 1 to 4 and sends them all for "every day": the two with nothing on them are skipped.
    assert mark(admin_client, event["id"], seed_refs.ahmed.id, days=[1, 2, 3, 4]) == {"success": 1, "failed": 0}
    assert mark(admin_client, event["id"], seed_refs.sara.id, day=2) == {"success": 0, "failed": 1}
    assert attended_days(admin_client, event["id"]) == [day["id"] for day in event["days"]]

    [record] = admin_client.get(url, params={"type": "detailed", "day": "all"}).json()["attendance"]
    assert sorted(ios_day_of_record(event, date) for date in record["dates"]) == [1, 4]
    assert admin_client.get(url, params={"type": "count", "day": 4}).json()["attendance_count"] == 1
    assert admin_client.get(url, params={"type": "count", "day": 2}).status_code == 404
    history = admin_client.get(f"/events/{event['id']}/history").json()["items"][-1]["details"]
    assert (history["days"], history["dates"]) == ([1, 4], ["2026-07-05", "2026-07-08"])

    # Its edit form knows only a start and an end: saving it unchanged keeps the days.
    assert_2xx(admin_client.put(f"/events/{event['id']}", json=edit_body(admin_client, event["id"], name="Renamed")))
    assert admin_client.get(f"/events/{event['id']}").json()["days"] == event["days"]


def test_an_old_apps_day_list_offers_the_certificate(admin_client, clerk_client, db_session, seed_refs):
    event = create(admin_client, seed_refs, days=[SUNDAY, WEDNESDAY])
    member = create_test_member(db_session)
    mark(admin_client, event["id"], member.id, event_day_ids=[day["id"] for day in event["days"]])

    [mine] = clerk_client.get("/events/me").json()["attended"]
    # gdg-app src/lib/events.ts certificateAvailable: every entry attended.
    assert [entry["attended"] for entry in mine["attendance_dates"]] == [True, True]
    assert [entry["event_day_id"] for entry in mine["attendance_dates"]] == [day["id"] for day in event["days"]]


# ---------------------------------------------------------------- changing days


def test_attendance_follows_an_event_that_moves(admin_client, seed_refs):
    """The wrong points came from here: attendance kept its date when the event moved."""
    event = create(
        admin_client,
        seed_refs,
        days=[
            {"starts_at": "2026-07-05T18:00:00", "ends_at": "2026-07-05T21:00:00"},
            {"starts_at": "2026-07-06T18:00:00", "ends_at": "2026-07-06T21:00:00"},
        ],
    )
    mark(admin_client, event["id"], seed_refs.ahmed.id, days=[1, 2])
    before = attended_days(admin_client, event["id"])

    # A day later, so its new first day is on what was its second date.
    moved = edit_body(
        admin_client, event["id"], start_datetime="2026-07-06T19:00:00", end_datetime="2026-07-07T22:00:00"
    )
    assert_2xx(admin_client.put(f"/events/{event['id']}", json=moved))

    assert attended_days(admin_client, event["id"]) == before
    assert [day["date"] for day in admin_client.get(f"/events/{event['id']}").json()["days"]] == [
        "2026-07-06",
        "2026-07-07",
    ]
    again = mark(admin_client, event["id"], seed_refs.ahmed.id, days=[1, 2])
    assert again == {"success": 0, "failed": 1}, "marked again after the move, it would be paid twice"


def test_a_day_someone_attended_is_not_removed(admin_client, seed_refs):
    event = create(admin_client, seed_refs, days=[SUNDAY, WEDNESDAY])
    sunday, wednesday = event["days"]
    mark(admin_client, event["id"], seed_refs.ahmed.id, event_day_ids=[wednesday["id"]])
    url = f"/events/{event['id']}"
    keep = [{key: sunday[key] for key in ("id", "starts_at", "ends_at")}]

    refused = admin_client.put(url, json={**edit_body(admin_client, event["id"]), "days": keep})
    assert (refused.status_code, refused.json()["code"]) == (409, "day_has_attendance")
    assert len(admin_client.get(url).json()["days"]) == 2

    admin_client.request(
        "DELETE",
        f"/attendance/{event['id']}/manual",
        json={"member_ids": [seed_refs.ahmed.id], "event_day_ids": [wednesday["id"]]},
    )
    assert_2xx(admin_client.put(url, json={**edit_body(admin_client, event["id"]), "days": keep}))
    assert [day["id"] for day in admin_client.get(url).json()["days"]] == [sunday["id"]]
    assert department_points(admin_client, seed_refs) == seed_refs.dept_action.points


def test_a_start_and_an_end_can_only_move_separate_days_together(admin_client, seed_refs):
    event = create(admin_client, seed_refs, days=[SUNDAY, WEDNESDAY])
    url = f"/events/{event['id']}"

    longer = edit_body(admin_client, event["id"], end_datetime="2026-07-09T20:00:00")
    refused = admin_client.put(url, json=longer)
    assert (refused.status_code, refused.json()["code"]) == (409, "separate_days")

    later = edit_body(
        admin_client, event["id"], start_datetime="2026-07-12T18:00:00", end_datetime="2026-07-15T20:00:00"
    )
    assert_2xx(admin_client.put(url, json=later))
    days_now = admin_client.get(url).json()["days"]
    assert [day["starts_at"] for day in days_now] == ["2026-07-12T18:00:00", "2026-07-15T17:00:00"]
    assert [day["id"] for day in days_now] == [day["id"] for day in event["days"]]


def test_another_events_day_is_refused(admin_client, seed_refs):
    event = create(admin_client, seed_refs, days=[SUNDAY])
    other = create(admin_client, seed_refs, days=[WEDNESDAY])
    response = admin_client.post(
        f"/attendance/{event['id']}/manual",
        json={"member_ids": [seed_refs.ahmed.id], "event_day_ids": [other["days"][0]["id"]]},
    )
    assert response.status_code == 404


# ---------------------------------------------------------------- the import


def test_an_import_says_who_it_could_not_add(admin_client, seed_refs):
    event = create(admin_client, seed_refs, days=[SUNDAY, WEDNESDAY])
    person = {"phone_number": "0500000000", "gender": "Male", "uni_level": 1, "uni_college": "Science"}
    body = {
        "event_day_id": event["days"][1]["id"],
        "members": [
            {**person, "name": "Known", "uni_id": seed_refs.sara.uni_id, "email": "sara@example.com"},
            {**person, "name": "Same email", "uni_id": "444444444", "email": seed_refs.ahmed.email},
            {**person, "name": "New", "uni_id": "555555555", "email": "new@example.com"},
        ],
    }
    response = admin_client.post(f"/attendance/{event['id']}/backfill", json=body)
    assert_2xx(response)
    result = response.json()
    assert (result["existing_count"], result["created_count"], result["marked_count"]) == (1, 1, 2)
    assert result["failed"] == [{"name": "Same email", "uni_id": "444444444", "reason": "email_taken"}]
    assert (result["event_day_id"], result["attendance_date"]) == (event["days"][1]["id"], WEDNESDAY["starts_at"])


def test_removing_a_day_the_event_is_not_on_is_refused(admin_client, seed_refs):
    event = create(admin_client, seed_refs, days=[SUNDAY, WEDNESDAY])
    response = admin_client.request(
        "DELETE", f"/attendance/{event['id']}/manual", json={"member_ids": [1], "day": 2}, headers=IOS
    )
    assert response.status_code == 400


# ---------------------------------------------------------------- which day a check-in counts for


def event_on(*spans: tuple[str, str]) -> Events:
    event = Events(name="E")
    for start, end in spans:
        event.days += days(datetime.fromisoformat(start), datetime.fromisoformat(end))
    return event


@pytest.mark.parametrize(
    "now, day",
    [
        ("2026-07-05 09:00", 1),  # early, on the day
        ("2026-07-05 23:00", 1),
        ("2026-07-06 00:30", 1),  # still running
        ("2026-07-06 03:00", 1),  # over, and nobody has slept yet
        ("2026-07-06 07:00", 2),
        ("2026-07-07 05:59", 2),
        ("2026-07-07 06:00", None),
        ("2026-07-05 02:00", 1),  # the night before the first day has no day of its own
        ("2026-07-04 23:00", None),
    ],
)
def test_the_night_belongs_to_the_evening_before(now, day):
    event = event_on(("2026-07-05 21:00", "2026-07-07 01:00"))
    assert len(event.days) == 2
    found = event_days.at(event, datetime.fromisoformat(now))
    assert found is (event.days[day - 1] if day else None)


def test_a_day_that_starts_at_1am_takes_its_own_early_check_ins():
    event = event_on(("2026-07-05 01:00", "2026-07-06 03:00"))
    assert event_days.at(event, datetime(2026, 7, 6, 0, 50)) is event.days[1]


def test_a_start_and_an_end_make_a_day_every_24_hours():
    def made(start, end):
        return [day.starts_at.date() for day in event_on((start, end)).days]

    assert made("2026-07-05 18:00", "2026-07-06 01:00") == [date(2026, 7, 5)]
    assert made("2026-07-05 18:00", "2026-07-06 20:00") == [date(2026, 7, 5), date(2026, 7, 6)]
    # An end saved on the start's date, for a time past midnight.
    [day] = event_on(("2026-07-05 22:00", "2026-07-05 01:00")).days
    assert day.ends_at == datetime(2026, 7, 6, 1, 0)
