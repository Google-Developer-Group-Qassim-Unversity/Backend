"""Shared set-up for the events pipeline tests: people, rosters, sign-in and a frozen clock.

A department whose name contains "Design", "Logistics" or "Media" is that team.
"""

from datetime import datetime
from io import BytesIO

import pytest
from fastapi_clerk_auth import HTTPAuthorizationCredentials

from app.config import config
from app.DB.club_structure import get_role_by_key
from app.DB.schema import (
    ClubMemberships,
    CompositeActions,
    Departments,
    DepartmentsType,
    Members,
    MembersGender,
    SemesterDepartments,
    SuperAdmins,
)
from app.DB.semesters import get_semester_by_hijri_code
from app.main import app
from tests.outbound import OutboundRecorder
from tests.r2_support import PNG

# A Wednesday in Riyadh, inside the seeded Summer 2026 (475) the suite pins as current.
FROZEN_NOW = datetime(2026, 7, 15, 9, 0, 0)  # 12:00 in Riyadh


class Pipeline:
    """Builds the rows a pipeline test needs and signs in as whoever it created."""

    # Set by the ``pipeline`` fixture.
    outbound: OutboundRecorder
    tier: dict[str, int]

    def __init__(self, session, client, monkeypatch):
        self.session = session
        self.client = client
        self.monkeypatch = monkeypatch
        self.semester_id = get_semester_by_hijri_code(session, 475).id
        self._counter = 0
        self.now = FROZEN_NOW
        self.freeze(FROZEN_NOW)

    def freeze(self, when: datetime) -> None:
        from app.services import event_pipeline_clock

        self.now = when
        self.monkeypatch.setattr(event_pipeline_clock, "now", lambda: self.now)

    def department(self, name: str) -> Departments:
        department = Departments(name=name, ar_name=name, type=DepartmentsType.PRACTICAL)
        self.session.add(department)
        self.session.flush()
        self.session.add(SemesterDepartments(semester_id=self.semester_id, department_id=department.id))
        self.session.flush()
        return department

    def person(self, name: str = "Person", email: str | None = None) -> Members:
        self._counter += 1
        member = Members(
            name=f"{name} {self._counter}",
            email=email or f"pipeline{self._counter}@example.com",
            uni_id=f"77{self._counter:07d}",
            clerk_user_id=f"clerk_pipeline_{self._counter}",
            gender=MembersGender.MALE,
        )
        self.session.add(member)
        self.session.flush()
        return member

    def join(self, member: Members, department: Departments, *roles: str) -> Members:
        """Put ``member`` in ``department`` this semester, always as a member plus any officer roles."""
        for key in ("member", *roles):
            self.session.add(
                ClubMemberships(
                    semester_id=self.semester_id,
                    department_id=department.id,
                    member_id=member.id,
                    role_id=get_role_by_key(self.session, key).id,
                    created_by="test",
                )
            )
        self.session.flush()
        return member

    def officer(self, department: Departments, role: str = "leader", name: str = "Leader") -> Members:
        return self.join(self.person(name), department, role)

    def sign_in(self, member: Members | None, super_admin: bool = False) -> None:
        """Sign in as ``member`` through the real guards; only JWT verification is replaced.

        Access comes from the database like in production: the roster, and
        ``super_admins`` when ``super_admin`` is set.
        """
        if super_admin and member is not None and self.session.get(SuperAdmins, member.id) is None:
            self.session.add(SuperAdmins(member_id=member.id))
            self.session.flush()
        subject = member.clerk_user_id if member else "clerk_nobody"
        credentials = HTTPAuthorizationCredentials(
            scheme="Bearer", credentials="test-token", decoded={"sub": subject, "metadata": {}}
        )
        app.dependency_overrides[config.CLERK_GUARD] = lambda: credentials
        app.dependency_overrides[config.CLERK_GUARD_optional] = lambda: credentials
        self.session.commit()


@pytest.fixture
def pipeline(db_session, client, monkeypatch, outbound, seed_refs, r2_env, fake_r2):
    """Pipeline steps send emails in the background; ``outbound`` records them instead of sending.

    Design's poster goes to R2, which is moto's in-memory S3 here (``tests/r2_support.py``).

    Seeds one composite points tier pairing the suite's department and member
    actions; ``helper.tier`` is it as request details.
    """
    helper = Pipeline(db_session, client, monkeypatch)
    helper.outbound = outbound
    db_session.add(
        CompositeActions(
            department_action_id=seed_refs.dept_action.id, member_action_id=seed_refs.member_action.id, order=0
        )
    )
    db_session.flush()
    helper.tier = {"department_action_id": seed_refs.dept_action.id, "member_action_id": seed_refs.member_action.id}
    yield helper
    app.dependency_overrides.pop(config.CLERK_GUARD, None)
    app.dependency_overrides.pop(config.CLERK_GUARD_optional, None)


COMPLETE_DETAILS = {
    "title": "Intro to ML",
    "description": "Hands-on machine learning",
    "event_type": "workshop",
    "presenter_name": "Dr. Noura",
    "presenter_email": "noura@example.com",
    "day_modes": {"2026-07-20": "on_site", "2026-07-21": "online"},
    "daily_start_time": "10:00",
    "daily_end_time": "12:00",
    "is_official": True,
    "location_scope": "inside",
    "audience": "mixed",
    "registration": "open",
}
COMPLETE_DESIGN = {"design_type": "poster", "idea": "A robot", "content_status": "final", "content": "Join us"}
COMPLETE_LOGISTICS = {"meet_link_by_logistics": True, "venue": "التيك فالي (60)", "buses_needed": False}


def book_complete(pipeline, department, start="2026-07-20", end="2026-07-21") -> str:
    """Book a request as the signed-in person and fill in everything submit needs. Returns its id."""
    response = pipeline.client.post(
        "/pipeline/requests", json={"department_id": department.id, "start_date": start, "end_date": end}
    )
    assert response.status_code == 201, response.text
    request_id = response.json()["id"]
    url = f"/pipeline/requests/{request_id}"
    assert pipeline.client.put(f"{url}/details", json={**COMPLETE_DETAILS, **pipeline.tier}).status_code == 200
    assert pipeline.client.put(f"{url}/briefs/design", json={"brief": COMPLETE_DESIGN}).status_code == 200
    assert pipeline.client.put(f"{url}/briefs/logistics", json={"brief": COMPLETE_LOGISTICS}).status_code == 200
    return request_id


def submit(pipeline, request_id: str):
    return pipeline.client.post(f"/pipeline/requests/{request_id}/submit")


MEET_LINK = "https://meet.google.com/abc-defg-hij"


def finish(pipeline, request_id: str, team: str):
    """Finish ``team``'s part as the signed-in person.

    Design uploads a poster first; Logistics confirms its prefilled form, plus the Meet link;
    Media ticks the WhatsApp and Telegram post it needs.
    """
    url = f"/pipeline/requests/{request_id}"
    if team == "design":
        uploaded = upload_poster(pipeline, request_id)
        assert uploaded.status_code == 200, uploaded.text
    if team == "logistics":
        tasks = pipeline.client.get(url).json()["tasks"]
        confirmation = next(t for t in tasks if t["team"] == "logistics")["deliverable"]
        saved = pipeline.client.put(
            f"{url}/deliverables/logistics", json={"deliverable": {**confirmation, "meet_link": MEET_LINK}}
        )
        assert saved.status_code == 200, saved.text
    if team == "media":
        share_on_whatsapp(pipeline, request_id)
    return pipeline.client.post(f"{url}/tasks/{team}/complete")


def share_on_whatsapp(pipeline, request_id: str, *platforms: str):
    """Media ticks WhatsApp and Telegram, which it needs to finish, plus any ``platforms``."""
    saved = pipeline.client.put(
        f"/pipeline/requests/{request_id}/deliverables/media",
        json={"deliverable": {"platforms": ["whatsapp_telegram", *platforms]}},
    )
    assert saved.status_code == 200, saved.text
    return saved


def upload_poster(pipeline, request_id: str, content: bytes = PNG, content_type: str = "image/png"):
    return pipeline.client.post(
        f"/pipeline/requests/{request_id}/poster", files={"file": ("poster.png", BytesIO(content), content_type)}
    )
