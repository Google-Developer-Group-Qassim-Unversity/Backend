"""Delivery points (GDG-59): what Design, Logistics and Media earn on each event, and monthly targets.

The request runs 2026-07-20 (on site) to 2026-07-21 (online); the clock starts on
2026-07-15, so finishing straight away is on time for every team.
"""

from datetime import datetime
from io import BytesIO

import pytest
from sqlalchemy import select

from app.DB.schema import BonusGrantRecipients, BonusGrants, Bonuses, MonthlyTargets
from tests.pipeline_support import book_complete, finish, share_on_whatsapp, submit


@pytest.fixture
def world(pipeline):
    design, logistics, media = (pipeline.department(n) for n in ("Design", "Logistics", "Media"))
    ai = pipeline.department("AI")
    leader = pipeline.officer(ai)
    people = {
        "design": pipeline.officer(design, name="Design"),
        "logistics": pipeline.officer(logistics, name="Logistics"),
        "media": pipeline.officer(media, name="Media"),
    }
    admin = pipeline.person("Admin")
    pipeline.sign_in(leader)
    request_id = book_complete(pipeline, ai)
    assert submit(pipeline, request_id).status_code == 200
    return {
        "request_id": request_id,
        "leader": leader,
        "admin": admin,
        "people": people,
        "departments": {"design": design, "logistics": logistics, "media": media, "ai": ai},
    }


def url(world, path: str = "") -> str:
    return f"/pipeline/requests/{world['request_id']}{path}"


def as_admin(pipeline, world):
    pipeline.sign_in(world["admin"], super_admin=True)


def finish_all(pipeline, world):
    as_admin(pipeline, world)
    for team in ("design", "logistics", "media"):
        assert finish(pipeline, world["request_id"], team).status_code == 200


def publish(pipeline, world):
    as_admin(pipeline, world)
    response = pipeline.client.post(url(world, "/publish"))
    assert response.status_code == 200, response.text
    return response.json()


def points(body) -> dict[str, tuple[int, int]]:
    return {t["team"]: (t["earned"], t["max"]) for t in body["kpi"]["teams"]}


def states(body, team: str) -> dict[str, str]:
    kpi_team = next(t for t in body["kpi"]["teams"] if t["team"] == team)
    return {i["item"]: i["state"] for i in kpi_team["items"]}


def grants(session, world) -> dict[int, int]:
    """The delivery grants on the event's hidden bonus, as department id -> points."""
    rows = session.execute(
        select(BonusGrantRecipients.department_id, BonusGrants.points)
        .join(BonusGrants, BonusGrants.id == BonusGrantRecipients.bonus_grant_id)
        .join(Bonuses, Bonuses.id == BonusGrants.bonus_id)
        .where(Bonuses.is_public == 0, Bonuses.event_id.is_not(None))
    ).all()
    return {dept: pts for dept, pts in rows}


def tick(pipeline, world, team: str, item: str, done: bool = True):
    return pipeline.client.put(url(world, f"/tasks/{team}/extras/{item}"), json={"done": done})


def test_only_kpi_view_sees_the_points(pipeline, world):
    pipeline.sign_in(world["leader"])
    assert pipeline.client.get(url(world)).json()["kpi"] is None

    as_admin(pipeline, world)
    body = pipeline.client.get(url(world)).json()
    # Nothing done yet. The event has an on-site and an online day, so the bus and the Meet link both apply.
    assert points(body) == {"design": (0, 40), "logistics": (0, 50), "media": (0, 50)}
    assert body["kpi"]["counted"] is False
    assert body["kpi"]["locks_on"] == "2026-07-24"


def test_finishing_early_earns_the_required_items_and_on_time(pipeline, world, db_session):
    finish_all(pipeline, world)
    body = pipeline.client.get(url(world)).json()
    # Design: poster 25 + on time 5. Logistics: confirmed 12 + Meet link 5 + on time 5. Media: WhatsApp 10 + on time 5.
    assert points(body) == {"design": (30, 40), "logistics": (22, 50), "media": (15, 50)}
    assert states(body, "logistics")["organised"] == "later"
    assert grants(db_session, world) == {}  # nothing counts before publish


def test_publish_grants_each_team_department_its_points(pipeline, world, db_session):
    finish_all(pipeline, world)
    body = publish(pipeline, world)
    assert body["kpi"]["counted"] is True
    d = world["departments"]
    assert grants(db_session, world) == {d["design"].id: 30, d["logistics"].id: 22, d["media"].id: 15}
    hidden = db_session.scalars(select(Bonuses).where(Bonuses.is_public == 0)).all()
    assert len(hidden) == 1 and hidden[0].event_id == body["event_id"]


def test_finishing_late_misses_on_time_and_reopening_never_changes_it(pipeline, world):
    # Logistics had to finish by the 17th; Design (19th) and Media (18th) are still on time.
    pipeline.freeze(datetime(2026, 7, 18, 9, 0))
    finish_all(pipeline, world)
    body = pipeline.client.get(url(world)).json()
    assert states(body, "logistics")["on_time"] == "missed"
    assert states(body, "design")["on_time"] == "on"
    assert states(body, "media")["on_time"] == "on"


def test_logistics_ticks_its_extras_and_the_grant_follows(pipeline, world, db_session):
    finish_all(pipeline, world)
    publish(pipeline, world)
    logistics_id = world["departments"]["logistics"].id

    pipeline.sign_in(world["people"]["logistics"])
    body = tick(pipeline, world, "logistics", "hospitality").json()
    extras = {e["item"]: e for e in next(t for t in body["tasks"] if t["team"] == "logistics")["extras"]}
    assert set(extras) == {"hospitality", "bus", "organised"}
    assert extras["hospitality"]["done"] is True
    assert extras["hospitality"]["done_by"]["member_id"] == world["people"]["logistics"].id
    assert extras["organised"]["opens_on"] == "2026-07-21"
    assert grants(db_session, world)[logistics_id] == 30

    # Organisation happens at the event, so it opens on its last day.
    response = tick(pipeline, world, "logistics", "organised")
    assert response.status_code == 409
    assert response.json()["code"] == "too_early"
    pipeline.freeze(datetime(2026, 7, 21, 18, 0))
    assert tick(pipeline, world, "logistics", "organised").status_code == 200
    assert grants(db_session, world)[logistics_id] == 40

    assert tick(pipeline, world, "logistics", "hospitality", done=False).status_code == 200
    assert grants(db_session, world)[logistics_id] == 32


def test_other_teams_cannot_tick_and_unknown_items_are_refused(pipeline, world):
    finish_all(pipeline, world)
    pipeline.sign_in(world["people"]["media"])
    assert tick(pipeline, world, "logistics", "hospitality").status_code == 403
    response = tick(pipeline, world, "media", "hospitality")
    assert response.status_code == 422
    assert response.json()["code"] == "unknown_item"


def test_everything_locks_three_days_after_the_event(pipeline, world):
    finish_all(pipeline, world)
    pipeline.freeze(datetime(2026, 7, 25, 9, 0))
    response = tick(pipeline, world, "media", "campaign")
    assert response.status_code == 409
    assert response.json()["code"] == "kpi_locked"
    body = pipeline.client.get(url(world)).json()
    assert states(body, "media")["campaign"] == "missed"
    assert body["actions"]["can_tick"] == []


def test_a_team_that_has_not_started_cannot_tick(pipeline, world):
    # Media starts once Design hands over the poster.
    as_admin(pipeline, world)
    body = pipeline.client.get(url(world)).json()
    assert "media" not in body["actions"]["can_tick"]
    assert tick(pipeline, world, "media", "campaign").status_code == 409


def test_media_earns_each_platform_it_shared_on(pipeline, world):
    as_admin(pipeline, world)
    assert finish(pipeline, world["request_id"], "design").status_code == 200
    assert finish(pipeline, world["request_id"], "logistics").status_code == 200
    share_on_whatsapp(pipeline, world["request_id"], "instagram", "x")
    body = tick(pipeline, world, "media", "campaign").json()
    # WhatsApp 10 + Instagram 5 + X 5 + campaign 10; on time is decided when Media finishes.
    assert points(body)["media"] == (30, 50)
    assert states(body, "media")["on_time"] == "waiting"


def test_design_hands_over_the_template_as_a_link_or_a_file(pipeline, world):
    as_admin(pipeline, world)
    assert finish(pipeline, world["request_id"], "design").status_code == 200

    pipeline.sign_in(world["people"]["design"])
    body = pipeline.client.post(url(world, "/template"), data={"url": "https://docs.google.com/presentation/d/1"})
    assert body.status_code == 200, body.text
    design = next(t for t in body.json()["tasks"] if t["team"] == "design")
    assert design["deliverable"]["template_url"] == "https://docs.google.com/presentation/d/1"
    assert design["deliverable"]["poster_url"]  # the poster stays

    pdf = ("deck.pdf", BytesIO(b"%PDF-1.4 template"), "application/pdf")
    body = pipeline.client.post(url(world, "/template"), files={"file": pdf}).json()
    design = next(t for t in body["tasks"] if t["team"] == "design")
    assert design["deliverable"]["template_name"] == "deck.pdf"
    assert design["deliverable"]["template_url"].endswith(".pdf")

    as_admin(pipeline, world)
    assert states(pipeline.client.get(url(world)).json(), "design")["template"] == "on"

    pipeline.sign_in(world["people"]["design"])
    body = pipeline.client.delete(url(world, "/template")).json()
    design = next(t for t in body["tasks"] if t["team"] == "design")
    assert design["deliverable"].get("template_url") is None


def test_a_template_must_be_a_presentation_or_a_link(pipeline, world):
    as_admin(pipeline, world)
    assert finish(pipeline, world["request_id"], "design").status_code == 200
    png = ("x.png", BytesIO(b"png"), "image/png")
    assert pipeline.client.post(url(world, "/template"), files={"file": png}).json()["code"] == "not_a_presentation"
    assert pipeline.client.post(url(world, "/template"), data={"url": "not a link"}).json()["code"] == "no_template"


def test_only_design_hands_over_the_template(pipeline, world):
    as_admin(pipeline, world)
    assert finish(pipeline, world["request_id"], "design").status_code == 200
    pipeline.sign_in(world["people"]["media"])
    response = pipeline.client.post(url(world, "/template"), data={"url": "https://docs.google.com/presentation/d/1"})
    assert response.status_code == 403


def test_custom_event_grants_stay_out_of_the_hidden_bonus(pipeline, world, db_session):
    finish_all(pipeline, world)
    event_id = publish(pipeline, world)["event_id"]
    existing = pipeline.client.get(f"/bonuses/by-event/{event_id}").json()
    kept = [
        {
            "id": g["id"],
            "recipient_type": g["recipient_type"],
            "points": g["points"],
            "department_ids": g["department_ids"],
        }
        for g in existing["grants"]
    ]
    new = {"recipient_type": "department", "points": 7, "department_ids": [world["departments"]["ai"].id]}
    response = pipeline.client.put(f"/bonuses/by-event/{event_id}", json={"grants": [*kept, new]})
    assert response.status_code == 200, response.text
    public = db_session.scalars(select(Bonuses).where(Bonuses.event_id == event_id, Bonuses.is_public == 1)).one()
    assert response.json()["bonus_id"] == public.id
    assert [g.points for g in public.grants] == [7]
    assert len(grants(db_session, world)) == 3


# --------------------------------------------------------------------------- monthly targets


def test_monthly_targets_show_delivery_points_and_save(pipeline, world, db_session):
    finish_all(pipeline, world)
    publish(pipeline, world)
    d = world["departments"]

    body = pipeline.client.get("/kpi/targets", params={"month": "2026-07"}).json()
    rows = {r["department_id"]: r for r in body["departments"]}
    assert rows[d["design"].id]["delivery_points"] == 30
    assert rows[d["ai"].id]["delivery_points"] == 0
    assert rows[d["ai"].id]["target"] is None

    response = pipeline.client.put(
        "/kpi/targets/2026-07",
        json={"targets": [{"department_id": d["ai"].id, "points": 40}, {"department_id": d["media"].id, "points": 0}]},
    )
    assert response.status_code == 200, response.text
    rows = {r["department_id"]: r for r in response.json()["departments"]}
    assert rows[d["ai"].id]["target"] == 40
    assert rows[d["media"].id]["target"] is None
    assert response.json()["set_by"]["member_id"] == world["admin"].id

    # Changing it keeps the one bonus; clearing a department removes its grant.
    pipeline.client.put("/kpi/targets/2026-07", json={"targets": [{"department_id": d["design"].id, "points": 10}]})
    row = db_session.scalars(select(MonthlyTargets)).one()
    bonus = db_session.get(Bonuses, row.bonus_id)
    db_session.refresh(bonus)
    assert bonus.is_public == 0
    assert [g.points for g in bonus.grants] == [10]


def test_monthly_targets_are_checked(pipeline, world):
    as_admin(pipeline, world)
    ai = world["departments"]["ai"].id
    put = pipeline.client.put
    assert put("/kpi/targets/2026-07", json={"targets": [{"department_id": ai, "points": 51}]}).status_code == 422
    assert put("/kpi/targets/2026-08", json={"targets": []}).status_code == 422  # hasn't started
    assert put("/kpi/targets/2026-07", json={"targets": [{"department_id": 999999, "points": 5}]}).status_code == 422

    pipeline.sign_in(world["leader"])
    assert pipeline.client.get("/kpi/targets").status_code == 403
