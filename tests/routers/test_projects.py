"""The project gallery, through its routes: submitting, review, what each person sees, and what never leaks."""

import io
from datetime import datetime, timedelta

import pytest
from PIL import Image
from sqlalchemy import delete, select

from app.config import config
from app.DB import members as member_queries
from app.DB import project_gallery as switches
from app.DB.schema import (
    EventDays,
    Events,
    EventsStatus,
    Forms,
    FormType,
    ProjectImages,
    Projects,
    SharedPermissions,
    Submissions,
    SubmissionsSubmissionType,
)
from app.exceptions import ProjectRefused
from app.services import project_github
from app.services.permissions.catalogue import Perm
from tests.r2_support import R2_ENV

SEEDED = {Perm.PROJECTS_REVIEW, Perm.PROJECTS_HIDE, Perm.PROJECTS_INTAKE}


def picture(kind="PNG", size=(40, 30), **options) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "#4285f4").save(out, kind, **options)
    return out.getvalue()


class Gallery:
    """A department with a leader and a started event, and members registered for it."""

    def __init__(self, club, seed_refs):
        self.club, self.session, self.client, self.refs = club, club.session, club.client, seed_refs
        self.session.add_all(SharedPermissions(permission=p.value) for p in SEEDED)
        switches.set_switch(self.session, True, club.person().id, datetime(2026, 1, 1))
        self.ai = club.department("AI")
        self.leader = club.join(club.person(), self.ai, "leader")
        self.event_id = self.make_event(self.ai)
        self.owner = self.register(club.person(), self.event_id)

    def make_event(self, department, takes_projects=True, started=True) -> int:
        event_id = self.club.event(department, self.refs)
        event = self.session.get(Events, event_id)
        event.status = EventsStatus.PUBLISHED
        starts = datetime(2020, 1, 1, 16) if started else datetime.now() + timedelta(days=30)
        day = self.session.scalars(select(EventDays).where(EventDays.event_id == event_id)).first()
        self.session.execute(delete(EventDays).where(EventDays.event_id == event_id, EventDays.id != day.id))
        day.starts_at, day.ends_at = starts, starts + timedelta(hours=2)
        self.session.flush()
        self.session.expire(event)
        if takes_projects:
            self.as_(self.club.super_admin(self.club.person()))
            assert self.client.put(f"/projects/admin/events/{event_id}", json={"accepts_projects": True}).is_success
        return event_id

    def register(self, member, event_id, accepted=1, cancelled=False):
        form = self.session.scalar(select(Forms).where(Forms.event_id == event_id))
        if form is None:
            form = Forms(event_id=event_id, form_type=FormType.REGISTRATION)
            self.session.add(form)
            self.session.flush()
        self.session.add(
            Submissions(
                form_id=form.id,
                member_id=member.id,
                is_accepted=accepted,
                submission_type=SubmissionsSubmissionType.REGISTRATION,
                cancelled_at=datetime(2026, 1, 1) if cancelled else None,
            )
        )
        self.session.flush()
        return member

    def as_(self, member):
        if member is None:
            from app.main import app

            app.dependency_overrides.pop(config.CLERK_GUARD, None)
            app.dependency_overrides.pop(config.CLERK_GUARD_optional, None)
            return self.client
        return self.club.sign_in(member)

    def draft(self, owner=None, event_id=None, **changes) -> dict:
        client = self.as_(owner or self.owner)
        body = {"event_id": event_id or self.event_id, "name": "راصد الري", "type": "hardware"}
        created = client.post("/projects", json=body)
        assert created.status_code == 201, created.text
        saved = client.patch(f"/projects/{created.json()['id']}", json={"content": "حساس يقيس الرطوبة.", **changes})
        assert saved.status_code == 200, saved.text
        return saved.json()

    def pending(self, **kwargs) -> str:
        project = self.draft(**kwargs)
        assert self.client.post(f"/projects/{project['id']}/submit").status_code == 200
        return project["id"]

    def decide(self, project_id, reason=None, by=None):
        client = self.as_(by or self.leader)
        version = client.get(f"/projects/admin/{project_id}").json()["version"]
        body = {"version": version} | ({"reason": reason} if reason else {})
        return client.post(f"/projects/admin/{project_id}/{'reject' if reason else 'approve'}", json=body)

    def published(self, **kwargs) -> str:
        project_id = self.pending(**kwargs)
        assert self.decide(project_id).status_code == 200
        return project_id

    def public_ids(self, **params) -> list[str]:
        return [p["id"] for p in self.as_(None).get("/projects", params=params).json()["items"]]


@pytest.fixture
def gallery(club, seed_refs, outbound, r2_env, fake_r2):
    made = Gallery(club, seed_refs)
    made.r2 = fake_r2
    made.outbound = outbound
    return made


def refusal(response, status: int) -> str:
    assert response.status_code == status, response.text
    return response.json()["code"]


# ---------- the whole trip ----------


def test_a_project_goes_from_draft_to_rejected_to_the_gallery(gallery):
    friend = gallery.register(gallery.club.person(), gallery.event_id)
    project_id = gallery.pending(teammate_ids=[friend.id])
    assert gallery.public_ids() == []

    assert refusal_free(gallery.decide(project_id, reason="أضف صورة للجهاز"))["status"] == "rejected"
    mine = gallery.as_(gallery.owner).get(f"/projects/mine/{project_id}").json()
    assert (mine["status"], mine["rejection_reason"]) == ("rejected", "أضف صورة للجهاز")
    rejection = gallery.outbound.emails[-1]
    assert rejection.recipients == [gallery.owner.email]
    assert "أضف صورة للجهاز" in rejection.html and f"/projects/{project_id}/edit" in rejection.html

    assert gallery.client.patch(f"/projects/{project_id}", json={"content": "أضفت الصورة."}).status_code == 200
    assert gallery.client.post(f"/projects/{project_id}/submit").json()["status"] == "pending"
    body = refusal_free(gallery.decide(project_id))
    assert [(r["round"], r["decision"]) for r in body["reviews"]] == [(1, "rejected"), (2, "approved")]
    assert body["reviews"][0]["decided_by"] == gallery.leader.name and body["reviews"][1]["decided_at"]
    approval = gallery.outbound.emails[-1]
    assert set(approval.recipients) == {gallery.owner.email, friend.email}
    assert f"/projects/{project_id}" in approval.html

    assert gallery.public_ids() == [project_id]
    assert gallery.public_ids(member_id=friend.id) == gallery.public_ids(member_id=gallery.owner.id) == [project_id]
    page = gallery.client.get(f"/projects/{project_id}").json()
    assert [t["id"] for t in page["teammates"]] == [friend.id]
    assert page["event"]["id"] == gallery.event_id and "version" not in page and "content" not in page


def refusal_free(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()


# ---------- who may submit ----------


def test_only_accepted_registrations_count_even_without_check_in(gallery):
    event_id, client = gallery.event_id, gallery.client
    people = {
        "open": gallery.register(gallery.club.person(), event_id),
        "waiting": gallery.register(gallery.club.person(), event_id, accepted=None),
        "cancelled": gallery.register(gallery.club.person(), event_id, cancelled=True),
        "stranger": gallery.club.person(),
    }
    for name, person in people.items():
        gallery.as_(person)
        state = client.get(f"/projects/events/{event_id}/eligibility").json()["state"]
        created = client.post("/projects", json={"event_id": event_id, "name": "مشروع", "type": "ai"})
        if name == "open":
            assert (state, created.status_code) == ("open", 201)
        else:
            assert (state, refusal(created, 403)) == ("not_registered", "project_not_registered")


def test_one_project_per_member_per_event(gallery):
    project = gallery.draft()
    again = gallery.client.post("/projects", json={"event_id": gallery.event_id, "name": "ثاني", "type": "ai"})
    assert refusal(again, 409) == "project_has_project"
    state = gallery.client.get(f"/projects/events/{gallery.event_id}/eligibility").json()
    assert state == {"state": "has_project", "project_id": project["id"], "project_status": "draft"}


def test_an_event_has_to_take_projects_and_have_started(gallery):
    closed = gallery.make_event(gallery.ai, takes_projects=False)
    future = gallery.make_event(gallery.ai, started=False)
    for event_id, code in ((closed, "project_closed"), (future, "project_not_started")):
        gallery.as_(gallery.register(gallery.club.person(), event_id))
        refused = gallery.client.post("/projects", json={"event_id": event_id, "name": "مشروع", "type": "ai"})
        assert refusal(refused, 409) == code


def test_open_events_are_the_ones_a_project_can_start_for(gallery):
    """Registered, started, taking projects, and without a project of theirs yet."""
    for settings in ({"takes_projects": False}, {"started": False}):
        gallery.register(gallery.owner, gallery.make_event(gallery.ai, **settings))
    gallery.make_event(gallery.ai)
    client = gallery.as_(gallery.owner)
    assert [event["id"] for event in client.get("/projects/events").json()] == [gallery.event_id]
    gallery.draft()
    assert client.get("/projects/events").json() == []


def test_a_guest_learns_only_whether_the_event_takes_projects(gallery):
    client = gallery.as_(None)
    assert client.get(f"/projects/events/{gallery.event_id}/eligibility").json()["state"] == "sign_in"
    assert client.post("/projects", json={}).status_code in (401, 403)


def test_teammates_must_be_registered_and_can_leave(gallery):
    stranger, friend = gallery.club.person(), gallery.register(gallery.club.person(), gallery.event_id)
    project = gallery.draft()
    url = f"/projects/{project['id']}"
    assert refusal(gallery.client.patch(url, json={"teammate_ids": [stranger.id]}), 422) == "teammate_not_registered"
    found = gallery.client.get(f"/projects/events/{gallery.event_id}/teammates", params={"q": "Person"}).json()
    assert [row["id"] for row in found] == [friend.id]
    assert gallery.client.patch(url, json={"teammate_ids": [friend.id]}).status_code == 200

    gallery.as_(stranger)
    assert gallery.client.get(f"/projects/events/{gallery.event_id}/teammates", params={"q": "Person"}).json() == []
    assert gallery.client.delete(f"{url}/teammates/me").status_code == 404
    gallery.as_(friend)
    assert gallery.client.delete(f"{url}/teammates/me").status_code == 200
    assert gallery.as_(gallery.owner).get(f"/projects/mine/{project['id']}").json()["teammates"] == []


def test_an_empty_project_is_not_submitted(gallery):
    project = gallery.draft(content="   ")
    assert refusal(gallery.client.post(f"/projects/{project['id']}/submit"), 422) == "project_incomplete"


# ---------- who sees what ----------


def test_nobody_but_the_owner_and_reviewers_sees_unpublished_work(gallery):
    draft = gallery.draft()["id"]
    other = gallery.register(gallery.club.person(), gallery.event_id)
    pending = gallery.pending(owner=other)
    robotics = gallery.club.department("Robotics")
    outsider = gallery.club.join(gallery.club.person(), robotics, "leader")
    super_admin = gallery.club.super_admin(gallery.club.person())

    for viewer in (None, other, outsider, gallery.leader, super_admin):
        assert gallery.as_(viewer).get(f"/projects/{draft}").status_code == 404
    for viewer in (None, gallery.owner, outsider):
        assert gallery.as_(viewer).get(f"/projects/{pending}").status_code == 404
    for viewer in (other, gallery.leader, super_admin):
        assert gallery.as_(viewer).get(f"/projects/{pending}").status_code == 200

    # Someone else's project can't be read or changed through the owner's routes either.
    client = gallery.as_(gallery.leader)
    assert client.get(f"/projects/mine/{pending}").status_code == 404
    assert client.patch(f"/projects/{pending}", json={"name": "لي"}).status_code == 404
    assert client.delete(f"/projects/{pending}").status_code == 404


def test_the_queue_is_the_departments_own_and_super_admins_get_all(gallery):
    robotics = gallery.club.department("Robotics")
    robotics_leader = gallery.club.join(gallery.club.person(), robotics, "leader")
    ai_project = gallery.pending()
    event_id = gallery.make_event(robotics)
    robotics_project = gallery.pending(owner=gallery.register(gallery.club.person(), event_id), event_id=event_id)

    def queue(person, **params):
        return [p["id"] for p in gallery.as_(person).get("/projects/admin", params=params).json()["items"]]

    assert queue(gallery.leader) == [ai_project]
    assert queue(robotics_leader) == [robotics_project]
    super_admin = gallery.club.super_admin(gallery.club.person())
    assert queue(super_admin) == [ai_project, robotics_project]
    assert queue(super_admin, event_id=event_id) == [robotics_project]
    assert queue(super_admin, status="approved") == []
    assert gallery.as_(robotics_leader).get(f"/projects/admin/{ai_project}").status_code == 404
    refused = gallery.client.post(f"/projects/admin/{ai_project}/approve", json={"version": 2})
    assert refused.status_code == 404


def test_every_action_is_its_own_permission(gallery):
    project_id = gallery.published()
    client = gallery.as_(gallery.leader)
    assert client.get(f"/projects/admin/{project_id}").json()["can"] == {
        "review": False,
        "hide": True,
        "feature": False,
        "delete": False,
    }
    assert client.put(f"/projects/admin/{project_id}/featured", json={"featured": True}).status_code == 403
    assert client.delete(f"/projects/admin/{project_id}").status_code == 403

    helper = gallery.club.join(gallery.club.person(), gallery.ai)
    assert gallery.as_(helper).get("/projects/admin").status_code == 403
    gallery.club.grant(helper, gallery.ai, Perm.PROJECTS_FEATURE, by=gallery.leader)
    client = gallery.as_(helper)
    assert client.put(f"/projects/admin/{project_id}/featured", json={"featured": True}).status_code == 200
    assert client.put(f"/projects/admin/{project_id}/hidden", json={"hidden": True}).status_code == 403


# ---------- deciding ----------


def test_a_rejection_needs_a_reason_and_a_decision_is_final(gallery):
    project_id = gallery.pending()
    client = gallery.as_(gallery.leader)
    assert client.post(f"/projects/admin/{project_id}/reject", json={"version": 2, "reason": "  "}).status_code == 422
    assert gallery.decide(project_id).status_code == 200
    assert refusal(gallery.decide(project_id), 409) == "project_not_pending"


def test_a_reviewer_cannot_approve_what_they_have_not_read(gallery):
    project_id = gallery.pending()
    seen = gallery.as_(gallery.leader).get(f"/projects/admin/{project_id}").json()["version"]
    gallery.as_(gallery.owner).patch(f"/projects/{project_id}", json={"content": "نص ثاني تماما"})
    gallery.as_(gallery.leader)
    stale = gallery.client.post(f"/projects/admin/{project_id}/approve", json={"version": seen})
    assert refusal(stale, 409) == "project_changed"


def test_a_leader_does_not_review_their_own_project(gallery):
    gallery.register(gallery.leader, gallery.event_id)
    project_id = gallery.pending(owner=gallery.leader)
    assert refusal(gallery.decide(project_id), 403) == "own_project"
    assert gallery.decide(project_id, by=gallery.club.super_admin(gallery.club.person())).status_code == 200


# ---------- after publishing ----------


def test_an_edit_after_publishing_is_live_and_tells_only_the_reviewers(gallery):
    gallery.club.join(gallery.club.person(), gallery.ai)  # on the roster, but no reviewer
    project_id = gallery.published()
    sent = len(gallery.outbound.emails)
    client = gallery.as_(gallery.owner)
    assert client.patch(f"/projects/{project_id}", json={"name": "راصد الري"}).status_code == 200
    assert len(gallery.outbound.emails) == sent, "nothing changed"
    client.patch(f"/projects/{project_id}", json={"name": "راصد الري 2"})
    assert [e.recipients for e in gallery.outbound.emails[sent:]] == [[gallery.leader.email]]
    page = gallery.as_(None).get(f"/projects/{project_id}").json()
    assert page["name"] == "راصد الري 2" and page["edited_at"]


def test_hiding_and_deleting_take_it_out_everywhere(gallery):
    project_id = gallery.published()
    super_admin = gallery.club.super_admin(gallery.club.person())
    client = gallery.as_(super_admin)
    client.put(f"/projects/admin/{project_id}/featured", json={"featured": True})
    assert gallery.client.get("/projects").json()["items"][0]["is_featured"] is True

    client = gallery.as_(gallery.leader)
    hidden = client.put(f"/projects/admin/{project_id}/hidden", json={"hidden": True}).json()
    assert hidden["is_hidden"] and not hidden["is_featured"]
    assert gallery.public_ids() == [] and gallery.public_ids(member_id=gallery.owner.id) == []
    assert gallery.as_(None).get(f"/projects/{project_id}").status_code == 404
    assert gallery.client.get("/projects/filters").json() == {"events": [], "departments": [], "years": []}
    client = gallery.as_(super_admin)
    refused = client.put(f"/projects/admin/{project_id}/featured", json={"featured": True})
    assert refusal(refused, 409) == "project_not_published"

    client.put(f"/projects/admin/{project_id}/hidden", json={"hidden": False})
    assert gallery.public_ids() == [project_id]
    assert gallery.as_(super_admin).delete(f"/projects/admin/{project_id}").status_code == 200
    assert gallery.public_ids() == []


def test_a_published_project_outlives_its_event_and_its_owners_account(gallery):
    project_id = gallery.published()
    gallery.session.execute(delete(Events).where(Events.id == gallery.event_id))
    member_queries.anonymize_member(gallery.session, gallery.owner)
    gallery.session.commit()
    page = gallery.as_(None).get(f"/projects/{project_id}").json()
    assert page["event"] == {"id": None, "name": page["event"]["name"], "image_url": None, "start_date": None}
    assert page["event"]["name"] and page["department"]["id"] == gallery.ai.id
    assert page["owner"]["id"] is None
    assert gallery.public_ids(department_id=gallery.ai.id) == [project_id]
    # Its department still looks after it.
    client = gallery.as_(gallery.leader)
    assert client.put(f"/projects/admin/{project_id}/hidden", json={"hidden": True}).status_code == 200


def test_a_deleted_account_takes_its_unpublished_work_with_it(gallery):
    project_id = gallery.pending()
    member_queries.anonymize_member(gallery.session, gallery.owner)
    gallery.session.commit()
    gallery.session.expire_all()
    assert gallery.session.get(Projects, project_id) is None


# ---------- finding things ----------


def test_search_filters_and_order(gallery):
    first = gallery.published()
    second = gallery.published(owner=gallery.register(gallery.club.person(), gallery.event_id), name="يقرأ خطك 100%")
    gallery.session.get(Projects, first).published_at = datetime(2025, 5, 1)
    gallery.session.commit()
    year = gallery.session.get(Projects, second).published_at.year
    assert gallery.public_ids() == [second, first]
    assert gallery.public_ids(search="الري") == [first]
    assert gallery.public_ids(search="100%") == [second] and gallery.public_ids(search="%") == [second]
    assert gallery.public_ids(search=gallery.owner.public_name) == [first]
    assert gallery.public_ids(year=2025) == [first]
    assert gallery.public_ids(event_id=gallery.event_id) == [second, first]
    assert gallery.public_ids(department_id=999999) == []
    filters = gallery.client.get("/projects/filters").json()
    assert filters["years"] == [year, 2025] and filters["events"][0]["projects"] == 2
    page = gallery.client.get("/projects", params={"page_size": 1, "page": 2}).json()
    assert page["meta"]["total_pages"] == 2 and page["items"][0]["id"] == first


# ---------- untrusted input ----------


def test_images_are_checked_re_encoded_and_cleaned_up(gallery):
    project = gallery.draft()
    url = f"/projects/{project['id']}"
    bucket = R2_ENV["R2_BUCKET_NAME"]

    def upload(data, name="a.png", kind="image/png"):
        return gallery.client.post(f"{url}/images", files={"file": (name, data, kind)})

    for fake in (b"<svg onload=alert(1)>", b"\x89PNG\r\n\x1a\n" + b"\x00" * 50, picture("GIF")):
        assert refusal(upload(fake), 422) == "image_invalid"
    exif = Image.Exif()
    exif[0x010E] = "SECRET-LOCATION"
    ids = [upload(picture("JPEG", exif=exif.tobytes()), "evil.html", "text/html").json()["id"] for _ in range(3)]
    stored = gallery.r2.list_objects_v2(Bucket=bucket)["Contents"]
    assert len(stored) == 3
    body = gallery.r2.get_object(Bucket=bucket, Key=stored[0]["Key"])
    assert body["ContentType"] == "image/webp"
    assert b"SECRET" not in body["Body"].read()

    assert gallery.client.get(f"/projects/mine/{project['id']}").json()["images"] == [], "not saved yet"
    saved = gallery.client.patch(url, json={"image_ids": [ids[2], ids[0]]}).json()
    assert [i["id"] for i in saved["images"]] == [ids[2], ids[0]] and saved["cover"]["id"] == ids[2]
    assert len(gallery.r2.list_objects_v2(Bucket=bucket)["Contents"]) == 2, "the one left out is gone"

    other = gallery.draft(owner=gallery.register(gallery.club.person(), gallery.event_id))
    stolen = gallery.client.patch(f"/projects/{other['id']}", json={"image_ids": [ids[0]]})
    assert refusal(stolen, 422) == "image_not_found"
    assert gallery.client.post(f"{url}/images", files={"file": ("a.png", picture())}).status_code == 404

    gallery.as_(gallery.owner).delete(url)
    assert "Contents" not in gallery.r2.list_objects_v2(Bucket=bucket)


def test_uploads_that_were_never_saved_do_not_pile_up(gallery):
    project = gallery.draft()
    for _ in range(12):
        gallery.client.post(f"/projects/{project['id']}/images", files={"file": ("a.png", picture())})
    rows = gallery.session.scalars(select(ProjectImages).where(ProjectImages.project_id == project["id"])).all()
    assert len(rows) == 9


def test_links_are_web_addresses(gallery):
    project = gallery.draft()
    for url in ("javascript:alert(1)", "data:text/html,x", "https://google.com@evil.example/", "ftp://a.b"):
        sent = gallery.client.patch(f"/projects/{project['id']}", json={"references": [{"label": "x", "url": url}]})
        assert sent.status_code == 422, url


def test_a_repository_belongs_only_on_code_projects(gallery, monkeypatch):
    monkeypatch.setattr(project_github, "check", lambda address: "https://github.com/gdg/farm")
    project = gallery.draft(github_url="https://github.com/gdg/farm")
    assert project["github_url"] == "https://github.com/gdg/farm"
    saved = gallery.client.patch(f"/projects/{project['id']}", json={"type": "design"}).json()
    assert saved["github_url"] is None


@pytest.mark.parametrize(
    "address",
    [
        "http://github.com/a/b",
        "https://github.com.evil.example/a/b",
        "https://evil.example/github.com/a/b",
        "https://github.com/a/b/../../c",
        "https://github.com/a",
        "https://github.com/a/..",
        "https://gist.github.com/a/b",
        "https://github.com@169.254.169.254/a/b",
        "https://github.com/a/b?x=1",
    ],
)
def test_only_repository_addresses_are_looked_up(address):
    with pytest.raises(ProjectRefused) as refused:
        project_github.read(address)
    assert refused.value.code == "github_url_invalid"


# ---------- the numbers ----------


def test_stats_and_visits(gallery):
    project_id = gallery.pending()
    gallery.decide(project_id, reason="ناقص")
    gallery.as_(gallery.owner).post(f"/projects/{project_id}/submit")
    gallery.decide(project_id)
    waiting = gallery.pending(owner=gallery.register(gallery.club.person(), gallery.event_id))
    guest = gallery.as_(None)
    for body in ({}, {}, {"project_id": project_id}):
        assert guest.post("/projects/visits", json=body).status_code == 200
    assert guest.post("/projects/visits", json={"project_id": waiting}).status_code == 404

    stats = gallery.as_(gallery.leader).get("/projects/admin/stats").json()
    assert stats["events"] == [
        {
            "event_id": gallery.event_id,
            "event_name": stats["events"][0]["event_name"],
            "starts_at": "2020-01-01T16:00:00",
            "registered": 2,
            "submitted": 2,
            "published": 1,
        }
    ]
    assert len(stats["months"]) == 12 and stats["months"][-1]["published"] == 1
    assert (stats["review_time"]["decided"], stats["review_time"]["waiting"]) == (2, 1)
    assert stats["resubmissions"] == {"rejected": 1, "resubmitted": 1, "approved": 1}
    assert (stats["visits"]["gallery"], stats["visits"]["projects"]) == (2, 1)
    assert stats["visits"]["top"][0]["project_id"] == project_id

    robotics = gallery.club.department("Robotics")
    elsewhere = gallery.club.join(gallery.club.person(), robotics, "leader")
    other = gallery.as_(elsewhere).get("/projects/admin/stats").json()
    assert other["events"] == [] and other["review_time"]["decided"] == 0 and other["visits"]["projects"] == 0


def test_a_department_chooses_which_events_take_projects(gallery):
    event_id = gallery.make_event(gallery.ai, takes_projects=False)
    client = gallery.as_(gallery.leader)
    rows = {row["id"]: row for row in client.get("/projects/admin/events").json()}
    assert rows[gallery.event_id]["accepts_projects"] and not rows[event_id]["accepts_projects"]
    assert rows[event_id]["can_change"]
    assert client.put(f"/projects/admin/events/{event_id}", json={"accepts_projects": True}).status_code == 200
    elsewhere = gallery.club.join(gallery.club.person(), gallery.club.department("Robotics"), "leader")
    refused = gallery.as_(elsewhere).put(f"/projects/admin/events/{event_id}", json={"accepts_projects": False})
    assert refused.status_code == 403
