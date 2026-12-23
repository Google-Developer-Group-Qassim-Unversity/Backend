"""Tests for Row 4: official events must be on-site inside the university (never online or off-campus)."""

from fastapi.testclient import TestClient

from tests.factories import make_create_event_payload, make_event
from tests.pipeline_support import COMPLETE_DETAILS, book_complete, submit


def test_direct_events_reject_official_on_online_events(admin_client: TestClient, seed_refs):
    payload = make_create_event_payload(
        seed_refs=seed_refs,
        event=make_event(
            name="Online Official Attempt",
            description="Should be rejected",
            location_type="online",
            location="Online",
            start_datetime="2026-07-20T10:00:00",
            end_datetime="2026-07-20T12:00:00",
            status="published",
            is_official=1,
        ),
    )
    resp = admin_client.post("/events/", json=payload)
    assert resp.status_code == 422
    assert "on-site" in resp.json()["detail"].lower()

    # On-site official event succeeds
    payload["event"]["location_type"] = "on-site"
    payload["event"]["location"] = "Hall A"
    created = admin_client.post("/events/", json=payload)
    assert created.status_code == 201, created.text
    event_id = created.json()["id"]

    # Editing an official event to online without turning off is_official is rejected
    details = admin_client.get(f"/events/{event_id}/details").json()
    update_payload = {
        "event": {**payload["event"], "location_type": "online", "location": "Online", "is_official": 1},
        "actions": [
            {
                "action_id": a["action_id"],
                "ar_action_name": a["ar_action_name"],
                **({"department_id": a["department_id"]} if a.get("department_id") else {}),
            }
            for a in details["actions"]
        ],
    }
    bad_update = admin_client.put(f"/events/{event_id}", json=update_payload)
    assert bad_update.status_code == 422
    assert "on-site" in bad_update.json()["detail"].lower()

    # Turning is_official off allows moving it online
    update_payload["event"]["is_official"] = 0
    ok_update = admin_client.put(f"/events/{event_id}", json=update_payload)
    assert ok_update.status_code == 200, ok_update.text


def test_pipeline_blocks_official_for_online_or_off_campus_requests(pipeline):
    design, logistics, media = (pipeline.department(n) for n in ("Design", "Logistics", "Media"))
    ai = pipeline.department("AI")
    ai_leader = pipeline.officer(ai)
    logistics_leader = pipeline.officer(logistics)
    pipeline.sign_in(ai_leader)

    resp = pipeline.client.post(
        "/pipeline/requests", json={"department_id": ai.id, "start_date": "2026-07-20", "end_date": "2026-07-21"}
    )
    assert resp.status_code == 201
    req_id = resp.json()["id"]

    # All-online + official -> 422
    bad_online = pipeline.client.put(
        f"/pipeline/requests/{req_id}/details",
        json={
            **COMPLETE_DETAILS,
            **pipeline.tier,
            "day_modes": {"2026-07-20": "online", "2026-07-21": "online"},
            "is_official": True,
        },
    )
    assert bad_online.status_code == 422
    assert bad_online.json()["code"] == "official_not_allowed"

    # Off-campus + official -> 422
    bad_outside = pipeline.client.put(
        f"/pipeline/requests/{req_id}/details",
        json={**COMPLETE_DETAILS, **pipeline.tier, "location_scope": "outside", "is_official": True},
    )
    assert bad_outside.status_code == 422
    assert bad_outside.json()["code"] == "official_not_allowed"

    # Off-campus + NOT official -> 200
    ok_outside = pipeline.client.put(
        f"/pipeline/requests/{req_id}/details",
        json={**COMPLETE_DETAILS, **pipeline.tier, "location_scope": "outside", "is_official": False},
    )
    assert ok_outside.status_code == 200
    assert pipeline.client.post(f"/pipeline/requests/{req_id}/cancel").status_code == 200

    # Logistics cannot turn a submitted official event into all-online on confirmation
    official_id = book_complete(pipeline, ai)
    assert submit(pipeline, official_id).status_code == 200
    pipeline.sign_in(logistics_leader)
    tasks = pipeline.client.get(f"/pipeline/requests/{official_id}").json()["tasks"]
    conf = next(t for t in tasks if t["team"] == "logistics")["deliverable"]
    assert (
        pipeline.client.put(
            f"/pipeline/requests/{official_id}/deliverables/logistics",
            json={
                "deliverable": {
                    **conf,
                    "day_modes": {"2026-07-20": "online", "2026-07-21": "online"},
                    "meet_link": "https://meet.google.com/abc-defg-hij",
                    "change_reason": "Moved online",
                }
            },
        ).status_code
        == 200
    )
    bad_confirm = pipeline.client.post(f"/pipeline/requests/{official_id}/tasks/logistics/complete")
    assert bad_confirm.status_code == 422
    assert bad_confirm.json()["code"] == "official_not_allowed"


def test_redate_and_direct_event_edit_cannot_bypass_official_rules(pipeline):
    from tests.pipeline_support import finish

    design, logistics, media = (pipeline.department(n) for n in ("Design", "Logistics", "Media"))
    ai = pipeline.department("AI")
    ai_leader = pipeline.officer(ai)
    admin = pipeline.person("Admin")
    pipeline.sign_in(ai_leader)

    # 1. Submitted hybrid official event (2026-07-20 on_site, 2026-07-21 online)
    # cannot be redated to keep only the online day.
    hybrid_id = book_complete(pipeline, ai)
    assert submit(pipeline, hybrid_id).status_code == 200
    pipeline.sign_in(admin, super_admin=True)
    bad_redate = pipeline.client.put(
        f"/pipeline/requests/{hybrid_id}/dates", json={"start_date": "2026-07-21", "end_date": "2026-07-21"}
    )
    assert bad_redate.status_code == 422
    assert bad_redate.json()["code"] == "official_not_allowed"

    # 2. A published off-campus event cannot be flipped to is_official=1 via PUT /events/{id}.
    assert pipeline.client.post(f"/pipeline/requests/{hybrid_id}/cancel").status_code == 200
    outside_id = book_complete(pipeline, ai)
    assert (
        pipeline.client.put(
            f"/pipeline/requests/{outside_id}/details",
            json={**COMPLETE_DETAILS, **pipeline.tier, "location_scope": "outside", "is_official": False},
        ).status_code
        == 200
    )
    assert submit(pipeline, outside_id).status_code == 200
    for team in ("design", "logistics", "media"):
        assert finish(pipeline, outside_id, team).status_code == 200
    pub = pipeline.client.post(f"/pipeline/requests/{outside_id}/publish")
    assert pub.status_code == 200, pub.text
    event_id = pub.json()["event_id"]

    details = pipeline.client.get(f"/events/{event_id}/details").json()
    ev = details["event"]
    update_payload = {
        "event": {
            "name": ev["name"],
            "description": ev["description"],
            "location_type": ev["location_type"],
            "location": ev["location"],
            "start_datetime": ev["start_datetime"],
            "end_datetime": ev["end_datetime"],
            "status": ev["status"],
            "level": ev["level"],
            "image_url": ev["image_url"],
            "is_official": 1,
        },
        "actions": [
            {
                "action_id": a["action_id"],
                "ar_action_name": a["ar_action_name"],
                **({"department_id": a["department_id"]} if a.get("department_id") else {}),
            }
            for a in details["actions"]
        ],
    }
    bad_edit = pipeline.client.put(f"/events/{event_id}", json=update_payload)
    assert bad_edit.status_code == 422
    assert "off-campus" in bad_edit.json()["detail"].lower()
