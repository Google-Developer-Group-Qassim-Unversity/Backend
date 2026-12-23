"""Tests for applicant admin badges and event-scoped recommendations (GDG-41)."""

from datetime import datetime

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.DB.schema import (
    ClubMemberships,
    ClubRoles,
    Events,
    EventsLocationType,
    EventsStatus,
    FormRegistrationStatus,
    Forms,
    FormType,
    Members,
    MembersGender,
    SemesterDepartments,
    Submissions,
    SuperAdmins,
)
from app.services.permissions.catalogue import Perm
from tests.access_doubles import StaffEverywhere
from tests.conftest import FAKE_ADMIN_CREDENTIALS, _as
from tests.utils import assert_2xx, assert_conflict, assert_forbidden, assert_not_found, semester_id_on
from tests.event_support import days


def _make_event_with_form(db_session: Session, date_str: str = "2026-07-15") -> tuple[Events, Forms]:
    sem_id = semester_id_on(db_session, date_str)
    event = Events(
        name="Summer Workshop",
        location_type=EventsLocationType.ON_SITE,
        location="Hall A",
        days=days(datetime.fromisoformat(f"{date_str}T10:00:00"), datetime.fromisoformat(f"{date_str}T12:00:00")),
        status=EventsStatus.PUBLISHED,
        semester_id=sem_id,
    )
    db_session.add(event)
    db_session.flush()
    form = Forms(event_id=event.id, form_type=FormType.REGISTRATION, registration_status=FormRegistrationStatus.OPEN)
    db_session.add(form)
    db_session.commit()
    return event, form


def _submit(db_session: Session, form_id: int, member_id: int) -> Submissions:
    sub = Submissions(form_id=form_id, member_id=member_id, submission_type="registration", is_accepted=0, is_invited=0)
    db_session.add(sub)
    db_session.commit()
    return sub


def test_submissions_include_admin_badge_and_semester_departments(
    admin_client: TestClient, db_session: Session, seed_refs
):
    event, form = _make_event_with_form(db_session)

    # Put Ahmed on the event's semester roster in Business with a custom semester department name
    sem_dept = db_session.scalar(
        select(SemesterDepartments).where(
            SemesterDepartments.semester_id == event.semester_id,
            SemesterDepartments.department_id == seed_refs.dept_business.id,
        )
    )
    if sem_dept is None:
        db_session.add(
            SemesterDepartments(
                semester_id=event.semester_id,
                department_id=seed_refs.dept_business.id,
                name="Business Squad",
                ar_name="فريق الأعمال",
            )
        )
    else:
        sem_dept.name = "Business Squad"
        sem_dept.ar_name = "فريق الأعمال"
    db_session.flush()

    leader_role = db_session.scalar(select(ClubRoles).where(ClubRoles.key == "leader"))
    assert leader_role is not None
    db_session.add(
        ClubMemberships(
            semester_id=event.semester_id,
            department_id=seed_refs.dept_business.id,
            member_id=seed_refs.ahmed.id,
            role_id=leader_role.id,
            created_by=seed_refs.ahmed.id,
        )
    )

    # Make a separate super-admin applicant not on the roster
    sa_member = Members(
        name="Super Applicant", email="super-applicant@example.com", uni_id="441234567", gender=MembersGender.MALE
    )
    db_session.add(sa_member)
    db_session.flush()
    db_session.add(SuperAdmins(member_id=sa_member.id))
    db_session.commit()

    # Regular applicant: Sara (not on roster in this semester)
    _submit(db_session, form.id, seed_refs.ahmed.id)
    _submit(db_session, form.id, sa_member.id)
    _submit(db_session, form.id, seed_refs.sara.id)

    resp = admin_client.get(f"/events/submissions/{event.id}")
    assert_2xx(resp)
    by_member = {row["member"]["id"]: row for row in resp.json()}

    ahmed_row = by_member[seed_refs.ahmed.id]
    assert ahmed_row["is_admin"] is True
    assert len(ahmed_row["admin_departments"]) == 1
    assert ahmed_row["admin_departments"][0]["department_id"] == seed_refs.dept_business.id
    assert ahmed_row["admin_departments"][0]["department_name"] == "Business Squad"
    assert ahmed_row["admin_departments"][0]["roles"] == ["leader"]
    assert ahmed_row["recommendations"] == []

    sa_row = by_member[sa_member.id]
    assert sa_row["is_admin"] is True
    assert sa_row["admin_departments"] == []

    sara_row = by_member[seed_refs.sara.id]
    assert sara_row["is_admin"] is False
    assert sara_row["admin_departments"] == []


def test_recommend_list_and_unrecommend_applicant(admin_client: TestClient, db_session: Session, seed_refs):
    event, form = _make_event_with_form(db_session)
    _submit(db_session, form.id, seed_refs.sara.id)

    # Create recommendation
    create_resp = admin_client.post(
        f"/events/{event.id}/recommendations", json={"member_id": seed_refs.sara.id, "note": "  Great speaker  "}
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    assert created["event_id"] == event.id
    assert created["member_id"] == seed_refs.sara.id
    assert created["member_name"] == seed_refs.sara.name
    assert created["note"] == "Great speaker"

    # Duplicate from same recommender returns 409
    dup_resp = admin_client.post(f"/events/{event.id}/recommendations", json={"member_id": seed_refs.sara.id})
    assert_conflict(dup_resp)

    # Appears in GET /events/{id}/recommendations
    list_resp = admin_client.get(f"/events/{event.id}/recommendations")
    assert_2xx(list_resp)
    assert len(list_resp.json()) == 1
    assert list_resp.json()[0]["id"] == created["id"]

    # Appears on GET /events/submissions/{id}
    subs_resp = admin_client.get(f"/events/submissions/{event.id}")
    assert_2xx(subs_resp)
    sara_sub = subs_resp.json()[0]
    assert len(sara_sub["recommendations"]) == 1
    assert sara_sub["recommendations"][0]["id"] == created["id"]
    assert sara_sub["recommendations"][0]["note"] == "Great speaker"

    # Delete own recommendation
    del_resp = admin_client.delete(f"/events/{event.id}/recommendations/{seed_refs.sara.id}")
    assert_2xx(del_resp)

    # Deleting again returns 404
    assert_not_found(admin_client.delete(f"/events/{event.id}/recommendations/{seed_refs.sara.id}"))
    assert admin_client.get(f"/events/{event.id}/recommendations").json() == []


def test_recommendations_require_permissions(clerk_client: TestClient, db_session: Session, seed_refs):
    event, _ = _make_event_with_form(db_session)

    # Staff without SUBMISSIONS_RECOMMEND cannot recommend or unrecommend
    with _as(StaffEverywhere(granted=frozenset({Perm.SUBMISSIONS_REVIEW})), FAKE_ADMIN_CREDENTIALS):
        assert_forbidden(
            clerk_client.post(f"/events/{event.id}/recommendations", json={"member_id": seed_refs.sara.id})
        )
        assert_forbidden(clerk_client.delete(f"/events/{event.id}/recommendations/{seed_refs.sara.id}"))
        assert_2xx(clerk_client.get(f"/events/{event.id}/recommendations"))

    # Staff with SUBMISSIONS_RECOMMEND but not SUBMISSIONS_REVIEW can recommend, cannot list all
    with _as(StaffEverywhere(granted=frozenset({Perm.SUBMISSIONS_RECOMMEND})), FAKE_ADMIN_CREDENTIALS):
        resp = clerk_client.post(f"/events/{event.id}/recommendations", json={"member_id": seed_refs.sara.id})
        assert resp.status_code == 201
        assert_forbidden(clerk_client.get(f"/events/{event.id}/recommendations"))
        assert_2xx(clerk_client.delete(f"/events/{event.id}/recommendations/{seed_refs.sara.id}"))
