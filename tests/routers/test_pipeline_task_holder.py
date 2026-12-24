"""Who has a team's task, and when they expect to finish."""

from datetime import timedelta

import pytest

from tests.pipeline_support import book_complete, finish, submit


@pytest.fixture
def world(pipeline):
    design, _, _ = (pipeline.department(n) for n in ("Design", "Logistics", "Media"))
    ai = pipeline.department("AI")
    people = {"ai": pipeline.officer(ai), "first": pipeline.officer(design), "second": pipeline.officer(design, "vp")}
    pipeline.sign_in(people["ai"])
    request_id = book_complete(pipeline, ai)
    assert submit(pipeline, request_id).status_code == 200
    return {**people, "id": request_id, "url": f"/pipeline/requests/{request_id}/tasks/design/taken"}


def holder(pipeline):
    row = pipeline.client.get("/pipeline/requests").json()["items"][0]
    state = next(s for s in row["task_states"] if s["team"] == "design")
    return (state["taken_by"] or {}).get("member_id"), state["expected_on"]


def test_the_department_sees_who_has_it_and_when(pipeline, world):
    assert holder(pipeline) == (None, None)
    pipeline.sign_in(world["first"])
    taken = pipeline.client.put(world["url"], json={"expected_on": "2026-07-17"})
    assert taken.status_code == 200, taken.text
    pipeline.sign_in(world["ai"])
    assert holder(pipeline) == (world["first"].id, "2026-07-17")


def test_a_teammate_can_take_it_over_or_drop_it(pipeline, world):
    pipeline.sign_in(world["first"])
    pipeline.client.put(world["url"], json={})
    pipeline.sign_in(world["second"])
    tasks = pipeline.client.put(world["url"], json={}).json()["tasks"]
    assert next(t for t in tasks if t["team"] == "design")["taken_by"]["member_id"] == world["second"].id
    tasks = pipeline.client.delete(world["url"]).json()["tasks"]
    assert next(t for t in tasks if t["team"] == "design")["taken_by"] is None


def test_only_the_team_takes_an_open_task(pipeline, world):
    assert pipeline.client.put(world["url"], json={}).status_code == 403
    pipeline.sign_in(world["first"])
    past = (pipeline.now - timedelta(days=1)).date().isoformat()
    assert pipeline.client.put(world["url"], json={"expected_on": past}).status_code == 422
    assert finish(pipeline, world["id"], "design").status_code == 200
    assert pipeline.client.put(world["url"], json={}).status_code == 409


def test_the_rules_come_from_the_code_that_enforces_them(pipeline, world):
    assert pipeline.client.get("/pipeline/me").json()["rules"] == {
        "lockout_days": 4,
        "max_booking_days": 4,
        "hold_hours": 24,
        "hold_warning_hours": 4,
        "return_window_days": 2,
        "fix_hours": 12,
    }
