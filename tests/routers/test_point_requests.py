"""Tests for point request, approval, rejection, and permission rules (GDG-36)."""

from fastapi.testclient import TestClient

from app.services.permissions.catalogue import Perm
from tests.access_doubles import StaffEverywhere
from tests.conftest import FAKE_ADMIN_CREDENTIALS, _as
from tests.utils import assert_2xx, assert_conflict, assert_forbidden, assert_not_found


def test_request_and_approve_awards_member_points(clerk_client: TestClient, client: TestClient, seed_refs):
    # Requester submits a pending point request for Sara (+15)
    with _as(StaffEverywhere(granted=frozenset({Perm.POINTS_REQUEST})), FAKE_ADMIN_CREDENTIALS):
        create_resp = clerk_client.post(
            "/point-requests",
            json={
                "title": "Hackathon Mentor",
                "reason": "Mentored two teams over the weekend",
                "recipient_type": "member",
                "points": 15,
                "label_en": "Mentoring",
                "given_at": "2026-07-15T14:00:00",
                "member_ids": [seed_refs.sara.id],
            },
        )
        assert create_resp.status_code == 201
        req = create_resp.json()
        assert req["status"] == "pending"
        assert req["bonus_id"] is None
        assert req["member_ids"] == [seed_refs.sara.id]

        # Requester without review permission cannot approve or reject
        assert_forbidden(clerk_client.post(f"/point-requests/{req['id']}/approve"))
        assert_forbidden(clerk_client.post(f"/point-requests/{req['id']}/reject"))

        # Requester sees their own request in GET /point-requests
        listed = clerk_client.get("/point-requests?status=pending").json()
        assert [r["id"] for r in listed] == [req["id"]]

    # Points are NOT awarded while pending
    before = {r["member_id"]: r["total_points"] for r in client.get("/points/members/total").json()}
    assert before[seed_refs.sara.id] == 0

    # Reviewer approves
    with _as(StaffEverywhere(granted=frozenset({Perm.POINTS_REQUEST_REVIEW})), FAKE_ADMIN_CREDENTIALS):
        approve_resp = clerk_client.post(f"/point-requests/{req['id']}/approve", json={"review_note": "Well deserved"})
        assert_2xx(approve_resp)
        approved = approve_resp.json()
        assert approved["status"] == "approved"
        assert approved["bonus_id"] is not None
        assert approved["review_note"] == "Well deserved"
        assert approved["reviewed_at"] is not None

        # Cannot approve or reject again, nor withdraw after approval
        assert_conflict(clerk_client.post(f"/point-requests/{req['id']}/approve"))
        assert_conflict(clerk_client.post(f"/point-requests/{req['id']}/reject"))
        assert_conflict(clerk_client.delete(f"/point-requests/{req['id']}"))

    # Points now show up on the leaderboard
    after = {r["member_id"]: r["total_points"] for r in client.get("/points/members/total").json()}
    assert after[seed_refs.sara.id] == 15


def test_reject_and_withdraw_point_requests(clerk_client: TestClient, client: TestClient, seed_refs):
    # Create two department point requests
    with _as(StaffEverywhere(granted=frozenset({Perm.POINTS_REQUEST})), FAKE_ADMIN_CREDENTIALS):
        req1 = clerk_client.post(
            "/point-requests",
            json={
                "title": "Extra Design Effort",
                "recipient_type": "department",
                "points": 25,
                "given_at": "2026-07-16T10:00:00",
                "department_ids": [seed_refs.dept_design.id],
            },
        ).json()
        req2 = clerk_client.post(
            "/point-requests",
            json={
                "title": "Duplicate Draft Request",
                "recipient_type": "department",
                "points": 10,
                "given_at": "2026-07-16T11:00:00",
                "department_ids": [seed_refs.dept_business.id],
            },
        ).json()

        # Requester withdraws req2 while pending
        assert_2xx(clerk_client.delete(f"/point-requests/{req2['id']}"))
        assert_not_found(clerk_client.get(f"/point-requests/{req2['id']}"))

    # Reviewer rejects req1
    with _as(StaffEverywhere(granted=frozenset({Perm.POINTS_REQUEST_REVIEW})), FAKE_ADMIN_CREDENTIALS):
        rej = clerk_client.post(f"/point-requests/{req1['id']}/reject", json={"review_note": "Already counted"})
        assert_2xx(rej)
        assert rej.json()["status"] == "rejected"
        assert rej.json()["bonus_id"] is None
        assert rej.json()["review_note"] == "Already counted"

    # Neither rejected nor withdrawn request awarded points
    depts = client.get("/points/departments/total").json()
    admin_pts = {d["department_id"]: d["total_points"] for d in depts["administrative"]}
    assert admin_pts.get(seed_refs.dept_design.id, 0) == 0


def test_point_requests_require_permissions(clerk_client: TestClient, seed_refs):
    with _as(StaffEverywhere(granted=frozenset()), FAKE_ADMIN_CREDENTIALS):
        assert_forbidden(
            clerk_client.post(
                "/point-requests",
                json={
                    "title": "No Perm",
                    "recipient_type": "member",
                    "points": 5,
                    "given_at": "2026-07-16T10:00:00",
                    "member_ids": [seed_refs.ahmed.id],
                },
            )
        )
        assert_forbidden(clerk_client.get("/point-requests"))


def test_approved_past_dated_request_counts_in_weekly_summary_like_direct_bonus(
    clerk_client: TestClient, db_session, seed_refs
):
    from datetime import date, timedelta

    from app.services.push.cases import semester_points

    past_given_at = "2026-06-29T10:00:00"

    # 1. Direct bonus for Ahmed with a past given_at
    with _as(StaffEverywhere(granted=frozenset({Perm.POINTS_CUSTOM})), FAKE_ADMIN_CREDENTIALS):
        direct_resp = clerk_client.post(
            "/bonuses",
            json={
                "title": "Direct Past Bonus",
                "given_at": past_given_at,
                "grants": [{"recipient_type": "member", "points": 15, "member_ids": [seed_refs.ahmed.id]}],
            },
        )
        assert direct_resp.status_code == 201
        sem_id = direct_resp.json()["semester_id"]

    # 2. Point request for Sara with the exact same past given_at, then approved now
    with _as(StaffEverywhere(granted=frozenset({Perm.POINTS_REQUEST})), FAKE_ADMIN_CREDENTIALS):
        req_resp = clerk_client.post(
            "/point-requests",
            json={
                "title": "Requested Past Bonus",
                "recipient_type": "member",
                "points": 15,
                "given_at": past_given_at,
                "member_ids": [seed_refs.sara.id],
            },
        )
        assert req_resp.status_code == 201
        req_id = req_resp.json()["id"]

    with _as(StaffEverywhere(granted=frozenset({Perm.POINTS_REQUEST_REVIEW})), FAKE_ADMIN_CREDENTIALS):
        assert_2xx(clerk_client.post(f"/point-requests/{req_id}/approve"))

    db_session.expire_all()
    week_from = date.today() - timedelta(days=6)
    totals = semester_points(db_session, sem_id, {seed_refs.ahmed.id, seed_refs.sara.id}, week_from=week_from)
    assert totals[seed_refs.ahmed.id] == (15, 15)
    assert totals[seed_refs.sara.id] == (15, 15)
