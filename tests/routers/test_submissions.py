"""A member cancelling their own registration: DELETE /submissions/{form_id}.

Cancelling is a soft delete: the row stays, stamped with ``cancelled_at``, and
every reader of "who is registered" skips it.
"""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.DB import submissions as submission_queries
from app.DB.schema import Events, FormRegistrationStatus, Forms, Members, MembersGender, Submissions
from app.services import event_pipeline_clock
from tests.utils import assert_2xx, assert_bad_request, assert_conflict, assert_not_found, semester_id_on
from tests.event_support import days


@pytest.fixture(autouse=True)
def _freeze_before_event(monkeypatch):
    """Pin the clock to 2026-02-20 UTC so the 2026-03-01..02 test events are upcoming."""
    monkeypatch.setattr(event_pipeline_clock, "now", lambda: datetime(2026, 2, 20, 9, 0))


@pytest.fixture
def member(db_session) -> Members:
    """The member behind FAKE_CLERK_CREDENTIALS (resolved by its uni_id)."""
    member = Members(
        name="Test Member",
        email="test@example.com",
        phone_number="0501234567",
        uni_id="123456789",
        gender=MembersGender.MALE,
        uni_level=4,
        uni_college="Engineering",
    )
    db_session.add(member)
    db_session.commit()
    return member


def make_form(
    db_session,
    status: str = "published",
    registration_status: FormRegistrationStatus = FormRegistrationStatus.OPEN,
    form_type: str = "registration",
    start_datetime: datetime = datetime(2026, 3, 1, 0, 0, 0),
    end_datetime: datetime = datetime(2026, 3, 2, 0, 0, 0),
) -> Forms:
    event = Events(
        name="test event",
        description="test description",
        days=days(start_datetime, end_datetime),
        semester_id=semester_id_on(db_session, end_datetime.date().isoformat()),
        status=status,
        location_type="on-site",
        location="the moon",
    )
    db_session.add(event)
    db_session.flush()
    form = Forms(event_id=event.id, form_type=form_type, registration_status=registration_status)
    db_session.add(form)
    db_session.commit()
    return form


def register(db_session, form: Forms, member_id: int, is_accepted: int = 0) -> Submissions:
    submission = Submissions(
        form_id=form.id, member_id=member_id, submission_type="registration", is_accepted=is_accepted, is_invited=0
    )
    db_session.add(submission)
    db_session.commit()
    return submission


def active_member_ids(db_session, form: Forms) -> set[int]:
    """Members registered for the form, cancelled ones left out."""
    db_session.expire_all()
    return set(
        db_session.scalars(
            select(Submissions.member_id).where(Submissions.form_id == form.id, Submissions.cancelled_at.is_(None))
        ).all()
    )


def row_of(db_session, form: Forms, member_id: int) -> Submissions:
    """The member's row for the form, cancelled or not."""
    db_session.expire_all()
    return db_session.scalars(
        select(Submissions).where(Submissions.form_id == form.id, Submissions.member_id == member_id)
    ).one()


def test_cancel_keeps_the_row_and_stamps_it(clerk_client: TestClient, db_session, member, seed_refs):
    form = make_form(db_session)
    kept = register(db_session, form, member.id)
    register(db_session, form, seed_refs.sara.id)

    response = clerk_client.delete(f"/submissions/{form.id}")

    assert_2xx(response)
    assert response.json() == {"status": "success"}
    row = row_of(db_session, form, member.id)
    assert row.id == kept.id
    assert row.cancelled_at is not None
    assert active_member_ids(db_session, form) == {seed_refs.sara.id}
    assert clerk_client.get(f"/submissions/{form.id}").json()["submission_status"] is False


def test_registering_again_brings_back_the_same_row_as_a_fresh_registration(
    clerk_client: TestClient, db_session, member
):
    form = make_form(db_session)
    original = register(db_session, form, member.id, is_accepted=1)
    original.is_invited = 1
    db_session.commit()

    assert_2xx(clerk_client.delete(f"/submissions/{form.id}"))
    assert_2xx(clerk_client.post(f"/submissions/{form.id}", params={"submission_type": "none"}))

    row = row_of(db_session, form, member.id)
    assert row.id == original.id
    assert row.cancelled_at is None
    assert row.is_accepted == 0
    assert row.is_invited == 0
    assert row.submission_type.value == "none"
    assert clerk_client.get(f"/submissions/{form.id}").json()["submission_status"] is True


def test_registering_twice_without_cancelling_is_still_refused(clerk_client: TestClient, db_session, member):
    form = make_form(db_session)
    register(db_session, form, member.id)

    assert_bad_request(clerk_client.post(f"/submissions/{form.id}", params={"submission_type": "none"}))


def test_cancel_accepted_registration(clerk_client: TestClient, db_session, member):
    form = make_form(db_session)
    register(db_session, form, member.id, is_accepted=1)

    assert_2xx(clerk_client.delete(f"/submissions/{form.id}"))
    assert active_member_ids(db_session, form) == set()


def test_cancelling_twice_is_not_found(clerk_client: TestClient, db_session, member):
    form = make_form(db_session)
    register(db_session, form, member.id)

    assert_2xx(clerk_client.delete(f"/submissions/{form.id}"))
    assert_not_found(clerk_client.delete(f"/submissions/{form.id}"))


def test_cancel_without_registration_is_not_found(clerk_client: TestClient, db_session, member, seed_refs):
    form = make_form(db_session)
    register(db_session, form, seed_refs.sara.id)

    assert_not_found(clerk_client.delete(f"/submissions/{form.id}"))
    assert active_member_ids(db_session, form) == {seed_refs.sara.id}


@pytest.mark.parametrize(
    "status,reg_status",
    [
        ("published", FormRegistrationStatus.CLOSED),
        ("published", FormRegistrationStatus.NOT_OPEN),
        ("cancelled", FormRegistrationStatus.CLOSED),
        ("draft", FormRegistrationStatus.NOT_OPEN),
    ],
)
def test_cancel_after_registration_closes_is_refused(clerk_client: TestClient, db_session, member, status, reg_status):
    form = make_form(db_session, status=status, registration_status=reg_status)
    register(db_session, form, member.id)

    response = clerk_client.delete(f"/submissions/{form.id}")

    assert_conflict(response)
    assert response.json()["code"] == "registration_closed"
    assert row_of(db_session, form, member.id).cancelled_at is None


def test_admins_no_longer_see_or_accept_a_cancelled_registration(
    admin_client: TestClient, db_session, member, seed_refs
):
    """`admin_client` still calls member routes as the FAKE_CLERK member, so it can cancel too."""
    form = make_form(db_session)
    cancelled = register(db_session, form, member.id)
    register(db_session, form, seed_refs.sara.id)
    assert_2xx(admin_client.delete(f"/submissions/{form.id}"))

    listed = admin_client.get(f"/events/submissions/{form.event_id}").json()
    assert {s["member"]["id"] for s in listed} == {seed_refs.sara.id}

    accept = admin_client.put("/submissions/accept", json=[{"submission_id": cancelled.id, "is_accepted": True}])
    assert_bad_request(accept)
    assert row_of(db_session, form, member.id).is_accepted == 0


def test_lookups_skip_a_cancelled_registration_unless_asked(clerk_client: TestClient, db_session, member):
    form = make_form(db_session)
    register(db_session, form, member.id)
    assert_2xx(clerk_client.delete(f"/submissions/{form.id}"))
    db_session.expire_all()

    assert submission_queries.get_submission_by_form_and_member(db_session, form.id, member.id) is None
    found = submission_queries.get_submission_by_form_and_member(db_session, form.id, member.id, include_cancelled=True)
    assert found is not None and found.cancelled_at is not None


# Resetting email status is independent of the acceptance decision.
@pytest.mark.parametrize("job_status", [None, "succeeded", "partial", "failed"])
def test_reset_email_sent_only_changes_selected_rows(admin_client, db_session, member, seed_refs, job_status):
    form = make_form(db_session)
    selected = register(db_session, form, member.id, is_accepted=1)
    untouched = register(db_session, form, seed_refs.sara.id, is_accepted=1)
    selected.is_invited = untouched.is_invited = 1
    if job_status is not None:
        from app.DB.schema import EmailJobs

        db_session.add(
            EmailJobs(job_type="acceptance", status=job_status, created_by=member.id, event_id=form.event_id, total=1)
        )
    db_session.commit()
    response = admin_client.put(f"/submissions/reset-email-sent/{form.event_id}", json=[selected.id, selected.id])
    assert_2xx(response)
    db_session.expire_all()
    assert selected.is_accepted == 1
    assert selected.is_invited == 0
    assert untouched.is_invited == 1
    eligible = submission_queries.get_accepted_not_invited_by_event(db_session, form.event_id)
    assert [row.submission_id for row in eligible] == [selected.id]
    assert_2xx(admin_client.put(f"/submissions/reset-email-sent/{form.event_id}", json=[selected.id]))


def test_reset_email_sent_rejects_cross_event_batch_atomically(admin_client, db_session, member, seed_refs):
    form = make_form(db_session)
    other_form = make_form(db_session)
    selected = register(db_session, form, member.id, is_accepted=1)
    other = register(db_session, other_form, seed_refs.sara.id, is_accepted=1)
    selected.is_invited = other.is_invited = 1
    db_session.commit()
    assert_bad_request(admin_client.put(f"/submissions/reset-email-sent/{form.event_id}", json=[selected.id, other.id]))
    db_session.expire_all()
    assert selected.is_invited == other.is_invited == 1


@pytest.mark.parametrize("job_status", ["queued", "running"])
def test_reset_email_sent_waits_for_active_send(admin_client, db_session, member, job_status):
    from app.DB.schema import EmailJobs

    form = make_form(db_session)
    selected = register(db_session, form, member.id, is_accepted=1)
    selected.is_invited = 1
    db_session.add(
        EmailJobs(job_type="acceptance", status=job_status, created_by=member.id, event_id=form.event_id, total=1)
    )
    db_session.commit()
    assert_conflict(admin_client.put(f"/submissions/reset-email-sent/{form.event_id}", json=[selected.id]))
    db_session.expire_all()
    assert selected.is_invited == 1


def test_reset_email_sent_rejects_cancelled_registration(admin_client, db_session, member):
    form = make_form(db_session)
    selected = register(db_session, form, member.id, is_accepted=1)
    selected.is_invited = 1
    selected.cancelled_at = datetime(2026, 2, 19)
    db_session.commit()
    assert_bad_request(admin_client.put(f"/submissions/reset-email-sent/{form.event_id}", json=[selected.id]))


def test_reset_email_sent_requires_reviewer(clerk_client, db_session, member):
    form = make_form(db_session)
    selected = register(db_session, form, member.id, is_accepted=1)
    response = clerk_client.put(f"/submissions/reset-email-sent/{form.event_id}", json=[selected.id])
    assert response.status_code == 403
