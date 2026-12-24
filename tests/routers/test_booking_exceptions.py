"""Asking for late or closed days, and answering. Today is 2026-07-15; the first bookable day is the 19th."""

import pytest

from app.DB.schema import PipelineTeam
from app.services.permissions.catalogue import TEAM_PERMISSIONS, Perm

LATE = {"start_date": "2026-07-17", "end_date": "2026-07-17", "reason": "المتحدث ما يقدر إلا هذا اليوم"}


@pytest.fixture
def world(pipeline):
    logistics, ai, robotics = (pipeline.department(n) for n in ("Logistics", "AI", "Robotics"))
    people = {
        "logistics": pipeline.officer(logistics),
        "ai": pipeline.officer(ai),
        "robotics": pipeline.officer(robotics),
    }
    pipeline.sign_in(people["ai"])
    return {"ai": ai, "robotics": robotics, "people": people}


def ask(pipeline, department, **changes):
    return pipeline.client.post("/pipeline/exceptions", json={**LATE, "department_id": department.id, **changes})


def answer(pipeline, exception_id, **body):
    return pipeline.client.post(f"/pipeline/exceptions/{exception_id}/answer", json=body)


def test_approving_holds_the_day_for_the_department(pipeline, world):
    asked = ask(pipeline, world["ai"])
    assert asked.status_code == 201, asked.text
    assert asked.json()["status"] == "pending"
    assert asked.json()["can_answer"] is False and asked.json()["can_withdraw"] is True

    pipeline.sign_in(world["people"]["logistics"])
    waiting = pipeline.client.get("/pipeline/exceptions", params={"pending": True}).json()
    assert [(w["id"], w["can_answer"]) for w in waiting] == [(asked.json()["id"], True)]
    approved = answer(pipeline, asked.json()["id"], approve=True, note="تمام")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved" and approved.json()["answer"] == "تمام"

    pipeline.sign_in(world["people"]["ai"])
    request = pipeline.client.get(f"/pipeline/requests/{approved.json()['request_id']}").json()
    assert (request["stage"], request["start_date"]) == ("draft", "2026-07-17")
    assert request["requested_by"]["member_id"] == world["people"]["ai"].id
    assert request["hold_expires_at"] is not None


def test_both_sides_are_emailed(pipeline, world):
    exception_id = ask(pipeline, world["ai"]).json()["id"]
    pipeline.sign_in(world["people"]["logistics"])
    assert answer(pipeline, exception_id, approve=False).status_code == 200
    subjects = [email.subject for email in pipeline.outbound.emails]
    assert any("يطلب استثناء" in subject for subject in subjects)
    assert any(subject.startswith("ما انقبل طلب الاستثناء") for subject in subjects)


def test_only_holders_answer_and_only_once(pipeline, world):
    exception_id = ask(pipeline, world["ai"]).json()["id"]
    assert answer(pipeline, exception_id, approve=True).status_code == 403
    pipeline.sign_in(world["people"]["logistics"])
    assert answer(pipeline, exception_id, approve=False).json()["request_id"] is None
    again = answer(pipeline, exception_id, approve=True)
    assert again.status_code == 409 and "already_answered" in again.text


def test_a_bookable_day_is_booked_not_asked_for(pipeline, world):
    response = ask(pipeline, world["ai"], start_date="2026-07-20", end_date="2026-07-20")
    assert response.status_code == 409 and "day_bookable" in response.text


def test_a_closed_day_can_be_asked_for(pipeline, world):
    pipeline.sign_in(world["people"]["logistics"])
    closed = pipeline.client.put("/pipeline/calendar/bans", json={"dates": ["2026-07-22"], "reason": "اختبارات"})
    assert closed.status_code == 200, closed.text
    pipeline.sign_in(world["people"]["ai"])
    assert ask(pipeline, world["ai"], start_date="2026-07-22", end_date="2026-07-22").status_code == 201


def test_a_day_taken_meanwhile_is_refused(pipeline, world):
    first = ask(pipeline, world["ai"]).json()["id"]
    pipeline.sign_in(world["people"]["robotics"])
    second = ask(pipeline, world["robotics"]).json()["id"]
    pipeline.sign_in(world["people"]["logistics"])
    assert answer(pipeline, first, approve=True).status_code == 200
    late = answer(pipeline, second, approve=True)
    assert late.status_code == 409 and "day_taken" in late.text


def test_a_department_sees_its_own_and_can_withdraw(pipeline, world):
    exception_id = ask(pipeline, world["ai"]).json()["id"]
    assert ask(pipeline, world["ai"]).status_code == 409  # one at a time
    pipeline.sign_in(world["people"]["robotics"])
    assert pipeline.client.get("/pipeline/exceptions").json() == []
    assert pipeline.client.post(f"/pipeline/exceptions/{exception_id}/withdraw").status_code == 403
    pipeline.sign_in(world["people"]["ai"])
    assert pipeline.client.post(f"/pipeline/exceptions/{exception_id}/withdraw").json()["status"] == "withdrawn"
    assert ask(pipeline, world["ai"]).status_code == 201


def test_a_passed_day_and_another_department_are_refused(pipeline, world):
    assert ask(pipeline, world["ai"], start_date="2026-07-14", end_date="2026-07-14").status_code == 422
    assert ask(pipeline, world["robotics"]).status_code == 403


def test_logistics_answers_by_default():
    holders = [team for team, perms in TEAM_PERMISSIONS.items() if Perm.PIPELINE_ANSWER_EXCEPTIONS in perms]
    assert holders == [PipelineTeam.LOGISTICS]
