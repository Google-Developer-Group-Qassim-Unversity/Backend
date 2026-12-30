"""Notifications and department emails."""

import asyncio

import pytest
from sqlalchemy import select

from app.DB.schema import (
    EmailJobs,
    EmailJobsStatus,
    EmailJobsType,
    EmailLogs,
    EmailLogsEmailType,
    EventRequests,
    PipelineNotificationKind,
    PipelineNotifications,
)
from tests.pipeline_support import book_complete, submit
from tests.utils import count_reads


@pytest.fixture
def world(pipeline):
    design, logistics, media = (pipeline.department(n) for n in ("Design", "Logistics", "Media"))
    ai = pipeline.department("AI")
    designers = [pipeline.officer(design, name="Designer"), pipeline.officer(design, "vp", name="Designer")]
    logistics_team = [pipeline.officer(logistics, name="Logistics")]
    return {
        "ai": ai,
        "ai_leader": pipeline.officer(ai),
        "design": design,
        "designers": designers,
        "logistics": logistics,
        "logistics_team": logistics_team,
        "admin": pipeline.person("Admin", email="admin@example.com"),
    }


def test_submitting_emails_every_member_of_design_and_logistics(pipeline, world):
    pipeline.sign_in(world["admin"], super_admin=True)
    request_id = book_complete(pipeline, world["ai"])
    assert submit(pipeline, request_id).status_code == 200

    recipients = sorted(sorted(b.recipients) for b in pipeline.outbound.emails)
    assert recipients == sorted([sorted(m.email for m in world["designers"]), [world["logistics_team"][0].email]])
    assert not any(b.subject.startswith("[") for b in pipeline.outbound.emails)

    jobs = pipeline.session.scalars(select(EmailJobs).where(EmailJobs.created_by == world["admin"].id)).all()
    assert sorted(j.total for j in jobs) == [1, 2]
    assert all(j.job_type == EmailJobsType.TEAM_NOTIFICATION and j.subject for j in jobs)


def test_the_email_job_records_its_outcome(pipeline, world):
    from app.DB import email_jobs as job_queries
    from app.services.pipeline_notifications import PendingEmail, send_pipeline_email_job

    job = job_queries.create_job(
        pipeline.session, EmailJobsType.TEAM_NOTIFICATION, world["admin"].id, total=1, subject="s"
    )
    pending = PendingEmail(emails=["a@example.com"], subject="s", html="<p>x</p>", sent_by_id=world["admin"].id)
    asyncio.run(send_pipeline_email_job(pending, job.id))

    pipeline.session.expire_all()
    finished = job_queries.get_job(pipeline.session, job.id)
    assert finished is not None and finished.status == EmailJobsStatus.SUCCEEDED
    logs = pipeline.session.scalars(select(EmailLogs).where(EmailLogs.job_id == job.id)).all()
    assert len(logs) == 1
    assert logs[0].email_type == EmailLogsEmailType.TEAM_NOTIFICATION
    assert pipeline.outbound.one_email().recipients == ["a@example.com"]


def test_a_failed_email_does_not_undo_the_submit(pipeline, world):
    pipeline.outbound.fail_emails(RuntimeError("SMTP down"))
    pipeline.sign_in(world["admin"], super_admin=True)
    request_id = book_complete(pipeline, world["ai"])
    with pytest.raises(Exception):
        submit(pipeline, request_id)  # the background job's failure surfaces in the test client
    assert pipeline.client.get(f"/pipeline/requests/{request_id}").json()["stage"] == "in_review"


def test_submit_notifies_design_and_logistics_only(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    submit(pipeline, book_complete(pipeline, world["ai"]))

    pipeline.sign_in(world["designers"][0])
    body = pipeline.client.get("/pipeline/notifications").json()
    assert body["unread"] == 1
    assert body["items"][0]["kind"] == "request_received"
    assert body["items"][0]["department"]["id"] == world["design"].id

    pipeline.sign_in(world["ai_leader"])
    assert pipeline.client.get("/pipeline/notifications").json()["total"] == 0


def test_the_receiving_team_can_open_the_request(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book_complete(pipeline, world["ai"])
    pipeline.sign_in(world["designers"][0])
    assert pipeline.client.get(f"/pipeline/requests/{request_id}").status_code == 403

    pipeline.sign_in(world["ai_leader"])
    submit(pipeline, request_id)
    pipeline.sign_in(world["designers"][0])
    assert pipeline.client.get(f"/pipeline/requests/{request_id}").status_code == 200


def test_reads_are_per_person(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    submit(pipeline, book_complete(pipeline, world["ai"]))

    first, second = world["designers"]
    pipeline.sign_in(first)

    notification_id = pipeline.client.get("/pipeline/notifications").json()["items"][0]["id"]
    assert pipeline.client.post(f"/pipeline/notifications/{notification_id}/read").json()["count"] == 1
    assert pipeline.client.get("/pipeline/notifications").json()["unread"] == 0

    pipeline.sign_in(second)
    assert pipeline.client.get("/pipeline/notifications").json()["unread"] == 1
    assert pipeline.client.post("/pipeline/notifications/read-all").json()["count"] == 1


def test_a_ban_tells_the_requesting_team(pipeline, world):
    pipeline.sign_in(world["ai_leader"])
    request_id = book_complete(pipeline, world["ai"])
    pipeline.sign_in(world["logistics_team"][0])
    pipeline.client.put("/pipeline/calendar/bans", json={"dates": ["2026-07-21"], "reason": "Exams"})

    pipeline.sign_in(world["ai_leader"])
    item = pipeline.client.get("/pipeline/notifications").json()["items"][0]
    assert item["kind"] == "dates_banned"
    assert item["request"]["id"] == request_id
    assert item["payload"]["reason"] == "Exams"


def notify(pipeline, world, count: int, start: int = 0) -> None:
    """``count`` notifications, each about its own request, for its own department."""
    for n in range(start, start + count):
        department = pipeline.department(f"Department {n}")
        request = EventRequests(department_id=department.id, requested_by=world["admin"].id, title=f"Request {n}")
        pipeline.session.add(request)
        pipeline.session.flush()
        pipeline.session.add(
            PipelineNotifications(
                department_id=department.id, request_id=request.id, kind=PipelineNotificationKind.RETURNED
            )
        )
    pipeline.session.commit()


def test_a_longer_list_does_not_take_more_queries(pipeline, world):
    pipeline.sign_in(world["admin"], super_admin=True)
    notify(pipeline, world, 1)
    with count_reads(pipeline.session) as short:
        assert len(pipeline.client.get("/pipeline/notifications?scope=club").json()["items"]) == 1
    notify(pipeline, world, 9, start=1)
    with count_reads(pipeline.session) as long:
        items = pipeline.client.get("/pipeline/notifications?scope=club").json()["items"]
    assert sorted(i["request"]["title"] for i in items) == sorted(f"Request {n}" for n in range(10))
    assert all(i["department"]["name"].split()[-1] == i["request"]["title"].split()[-1] for i in items)
    assert len(long) == len(short)
