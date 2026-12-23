"""Booking dates, the 24-hour hold, re-dating, and the event details."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.DB.schema import Departments, DepartmentsType, EventRequests


@pytest.fixture
def world(pipeline):
    design, logistics, media = (pipeline.department(n) for n in ("Design", "Logistics", "Media"))
    ai = pipeline.department("AI")
    cyber = pipeline.department("Cyber")
    return {
        "design": design,
        "logistics": logistics,
        "media": media,
        "ai": ai,
        "cyber": cyber,
        "ai_leader": pipeline.officer(ai),
        "cyber_leader": pipeline.officer(cyber),
        "logistics_leader": pipeline.officer(logistics),
    }


def book(pipeline, department, start="2026-07-20", end="2026-07-21"):
    return pipeline.client.post(
        "/pipeline/requests", json={"department_id": department.id, "start_date": start, "end_date": end}
    )


def test_booking_creates_a_draft_holding_the_days_for_24_hours(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    response = book(pipeline, world["ai"])
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["stage"] == "draft"
    assert (body["start_date"], body["end_date"]) == ("2026-07-20", "2026-07-21")
    assert body["hold_expires_at"].startswith("2026-07-16T09:00:00")
    assert body["can_edit"] is True

    days = pipeline.client.get("/pipeline/calendar", params={"from": "2026-07-19", "to": "2026-07-22"}).json()["days"]
    assert [d["status"] for d in days] == ["open", "held", "held", "open"]
    assert days[1]["requests"][0]["department"]["id"] == world["ai"].id


@pytest.mark.parametrize(
    ("start", "end", "code"),
    [
        ("2026-07-18", "2026-07-18", "day_locked"),  # today + 3
        ("2026-07-20", "2026-07-24", "range_too_long"),  # 5 days
        ("2026-07-21", "2026-07-20", "bad_range"),
    ],
)
def test_booking_refuses_bad_ranges(pipeline, world, start, end, code):
    pipeline.sign_in(world["ai_leader"])
    response = book(pipeline, world["ai"], start, end)
    assert response.status_code in (409, 422)
    assert response.json()["code"] == code


def test_booking_a_banned_day_is_refused(pipeline, world):
    pipeline.sign_in(world["logistics_leader"])
    pipeline.client.put("/pipeline/calendar/bans", json={"dates": ["2026-07-21"], "reason": "Exams"})
    pipeline.sign_in(world["ai_leader"])
    response = book(pipeline, world["ai"])
    assert response.status_code == 409
    assert response.json()["code"] == "day_banned"


def test_a_taken_day_cannot_be_booked(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    assert book(pipeline, world["ai"]).status_code == 201

    pipeline.sign_in(world["cyber_leader"])
    response = book(pipeline, world["cyber"], "2026-07-21", "2026-07-22")
    assert response.status_code == 409
    assert response.json()["code"] == "day_taken"


def test_an_expired_hold_is_free_without_any_sweep(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    book(pipeline, world["ai"])

    pipeline.freeze(pipeline.now + timedelta(hours=24, seconds=1))
    pipeline.sign_in(world["cyber_leader"])
    assert book(pipeline, world["cyber"]).status_code == 201


def test_a_hold_one_second_before_expiry_still_blocks(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    book(pipeline, world["ai"])

    pipeline.freeze(pipeline.now + timedelta(hours=24) - timedelta(seconds=1))
    pipeline.sign_in(world["cyber_leader"])
    assert book(pipeline, world["cyber"]).status_code == 409


def test_one_live_hold_per_department(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    book(pipeline, world["ai"])
    response = book(pipeline, world["ai"], "2026-07-25", "2026-07-25")
    assert response.status_code == 409
    assert response.json()["code"] == "hold_exists"


def test_only_someone_acting_for_the_department_can_book(pipeline, world):
    pipeline.sign_in(world["cyber_leader"])
    assert book(pipeline, world["ai"]).status_code == 403


def test_a_ban_undates_every_request_covering_the_day(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book(pipeline, world["ai"]).json()["id"]

    pipeline.sign_in(world["logistics_leader"])
    pipeline.client.put("/pipeline/calendar/bans", json={"dates": ["2026-07-21"], "reason": "Exams"})

    pipeline.sign_in(world["ai_leader"])
    body = pipeline.client.get(f"/pipeline/requests/{request_id}").json()
    assert body["start_date"] is None
    assert body["hold_expires_at"] is None
    assert body["undated_reason"] == "day_banned"
    assert body["stage"] == "draft"


def test_redating_starts_a_new_hold(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book(pipeline, world["ai"]).json()["id"]
    pipeline.client.put(f"/pipeline/requests/{request_id}/details", json={"title": "Intro to ML"})

    pipeline.freeze(pipeline.now + timedelta(hours=30))
    response = pipeline.client.put(
        f"/pipeline/requests/{request_id}/dates", json={"start_date": "2026-07-25", "end_date": "2026-07-26"}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["start_date"] == "2026-07-25"
    assert body["hold_expires_at"].startswith("2026-07-17T15:00:00")
    assert body["details"]["title"] == "Intro to ML"


def test_a_draft_still_holding_its_dates_cannot_be_redated(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book(pipeline, world["ai"]).json()["id"]
    response = pipeline.client.put(
        f"/pipeline/requests/{request_id}/dates", json={"start_date": "2026-07-25", "end_date": "2026-07-26"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "still_held"


def test_details_save_partially_and_validate_day_modes(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book(pipeline, world["ai"]).json()["id"]
    url = f"/pipeline/requests/{request_id}/details"

    response = pipeline.client.put(
        url,
        json={
            "title": "Intro to ML",
            "event_type": "workshop",
            "day_modes": {"2026-07-20": "on_site", "2026-07-21": "online"},
            "daily_start_time": "09:00",
            "daily_end_time": "12:00",
            "is_official": True,
            "partner_department_ids": [world["cyber"].id],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["details"]["day_modes"] == {"2026-07-20": "on_site", "2026-07-21": "online"}
    assert body["details"]["is_official"] is True
    assert [p["id"] for p in body["partners"]] == [world["cyber"].id]
    # 20 July 2026 is a Monday: a working day, and 09:00-12:00 is inside working hours.
    assert body["within_official_hours"] is True

    # Only the field sent changes.
    body = pipeline.client.put(url, json={"description": "Hands-on"}).json()
    assert body["details"]["title"] == "Intro to ML"
    assert body["details"]["description"] == "Hands-on"

    bad = pipeline.client.put(url, json={"day_modes": {"2026-07-25": "online"}})
    assert bad.status_code == 422
    assert bad.json()["code"] == "mode_outside_dates"

    assert pipeline.client.put(url, json={"partner_department_ids": [world["ai"].id]}).status_code == 422


def test_a_partner_must_be_a_department_of_this_semester(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book(pipeline, world["ai"]).json()["id"]
    url = f"/pipeline/requests/{request_id}/details"
    # A department of an older semester only: it exists, but is not on this semester's roster.
    old = Departments(name="Old club", ar_name="قديم", type=DepartmentsType.PRACTICAL)
    pipeline.session.add(old)
    pipeline.session.flush()

    response = pipeline.client.put(url, json={"partner_department_ids": [old.id]})
    assert response.status_code == 422
    assert response.json()["code"] == "partner_not_this_semester"
    assert pipeline.client.put(url, json={"partner_department_ids": [world["cyber"].id]}).status_code == 200


def test_list_shows_only_my_departments_requests(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    book(pipeline, world["ai"])
    pipeline.sign_in(world["cyber_leader"])
    book(pipeline, world["cyber"], "2026-07-25", "2026-07-25")

    items = pipeline.client.get("/pipeline/requests").json()["items"]
    assert [i["department"]["id"] for i in items] == [world["cyber"].id]
    assert pipeline.client.get("/pipeline/requests", params={"department_id": world["ai"].id}).status_code == 403

    pipeline.sign_in(pipeline.person("Admin"), super_admin=True)
    assert pipeline.client.get("/pipeline/requests").json()["total"] == 2


def test_another_department_cannot_see_the_request(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book(pipeline, world["ai"]).json()["id"]
    pipeline.sign_in(world["cyber_leader"])
    assert pipeline.client.get(f"/pipeline/requests/{request_id}").status_code == 403


def test_cancelling_a_draft_frees_its_dates(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book(pipeline, world["ai"]).json()["id"]
    response = pipeline.client.post(f"/pipeline/requests/{request_id}/cancel")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["stage"] == "cancelled"
    assert (body["start_date"], body["end_date"]) == (None, None)
    assert body["cancelled_by"]["member_id"] == world["ai_leader"].id
    assert body["actions"]["can_cancel"] is False
    assert body["actions"]["can_delete"] is True

    pipeline.sign_in(world["cyber_leader"])
    assert book(pipeline, world["cyber"]).status_code == 201


def test_a_cancelled_request_can_be_deleted_for_good(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book(pipeline, world["ai"]).json()["id"]
    url = f"/pipeline/requests/{request_id}"
    assert pipeline.client.delete(url).status_code == 409, "only a cancelled request can be deleted"

    assert pipeline.client.post(f"{url}/cancel").status_code == 200
    assert pipeline.client.get(url).status_code == 200, "a cancelled request still reads"
    assert pipeline.client.post(f"{url}/cancel").status_code == 409

    assert pipeline.client.delete(url).status_code == 200
    assert pipeline.client.get(url).status_code == 404
    assert pipeline.session.scalar(select(EventRequests).where(EventRequests.id == request_id)) is None


def test_another_department_cannot_cancel_or_delete(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book(pipeline, world["ai"]).json()["id"]
    pipeline.sign_in(world["cyber_leader"])
    assert pipeline.client.post(f"/pipeline/requests/{request_id}/cancel").status_code == 403
    assert pipeline.client.delete(f"/pipeline/requests/{request_id}").status_code == 403


def test_a_super_admin_can_book_a_banned_day(pipeline, world):
    pipeline.sign_in(world["logistics_leader"])
    pipeline.client.put("/pipeline/calendar/bans", json={"dates": ["2026-07-21"], "reason": "Exams"})
    pipeline.sign_in(pipeline.person("Admin"), super_admin=True)
    assert book(pipeline, world["ai"]).status_code == 201


def test_the_length_binds_a_super_admin_and_lockout_binds_without_override(pipeline, world):
    # A leader without pipeline.override_lockout is still blocked by the lockout window.
    pipeline.sign_in(world["ai_leader"])
    locked = book(pipeline, world["ai"], "2026-07-16", "2026-07-17")
    assert locked.status_code in (409, 422)
    assert locked.json()["code"] == "day_locked"

    # A super admin holds pipeline.override_lockout, so lockout passes while the 4-day cap still binds.
    pipeline.sign_in(pipeline.person("Admin"), super_admin=True)
    too_long = book(pipeline, world["ai"], "2026-07-20", "2026-07-26")
    assert too_long.status_code in (409, 422)
    assert too_long.json()["code"] == "range_too_long"
    assert book(pipeline, world["ai"], "2026-07-16", "2026-07-17").status_code == 201


def test_a_super_admin_keeps_one_live_hold_per_department(pipeline, world):
    pipeline.sign_in(pipeline.person("Admin"), super_admin=True)
    assert book(pipeline, world["ai"]).status_code == 201
    response = book(pipeline, world["ai"], "2026-07-25", "2026-07-25")
    assert response.status_code == 409
    assert response.json()["code"] == "hold_exists"


def test_logistics_and_granted_members_can_cancel_and_delete_other_departments_bookings(pipeline, world):
    from app.DB.schema import PermissionGrants
    from app.services.permissions.catalogue import Perm

    # AI books a draft hold; Logistics can see, cancel, and permanently delete it.
    pipeline.sign_in(world["ai_leader"])
    request_id = book(pipeline, world["ai"]).json()["id"]
    url = f"/pipeline/requests/{request_id}"

    pipeline.sign_in(world["logistics_leader"])
    detail = pipeline.client.get(url)
    assert detail.status_code == 200, detail.text
    assert detail.json()["actions"]["can_cancel"] is True
    assert detail.json()["actions"]["can_delete"] is False

    cancelled = pipeline.client.post(f"{url}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["stage"] == "cancelled"
    assert cancelled.json()["actions"]["can_delete"] is True

    deleted = pipeline.client.delete(url)
    assert deleted.status_code == 200, deleted.text
    assert pipeline.client.get(url).status_code == 404

    # A plain member without the permission is denied, and granting pipeline.delete_any enables it.
    pipeline.sign_in(world["ai_leader"])
    request_id_2 = book(pipeline, world["ai"]).json()["id"]
    url_2 = f"/pipeline/requests/{request_id_2}"

    helper = pipeline.join(pipeline.person("Helper"), world["cyber"])
    pipeline.sign_in(helper)
    assert pipeline.client.post(f"{url_2}/cancel").status_code == 403

    pipeline.session.add(
        PermissionGrants(
            member_id=helper.id,
            department_id=world["cyber"].id,
            semester_id=pipeline.semester_id,
            permission=Perm.PIPELINE_DELETE_ANY.value,
            granted_by=world["ai_leader"].id,
        )
    )
    pipeline.session.flush()
    assert pipeline.client.post(f"{url_2}/cancel").status_code == 200
    assert pipeline.client.delete(url_2).status_code == 200
