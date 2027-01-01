"""The project gallery's switch: off by default, hides every /projects route, and deletes nothing."""

from datetime import datetime

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import delete
from sqlalchemy.exc import OperationalError

from app.config import config
from app.DB import project_gallery as queries
from app.DB.schema import FeatureSwitches, Projects, ProjectStatus, ProjectType
from app.main import app
from app.services.permissions.catalogue import Perm

GALLERY_ROUTES = sorted(
    (method, route.path.replace("{event_id:int}", "1").replace("{project_id}", "some-project"))
    for route in app.routes
    if isinstance(route, APIRoute) and (route.path == "/projects" or route.path.startswith("/projects/"))
    for method in route.methods
)


def signed_out(client):
    app.dependency_overrides.pop(config.CLERK_GUARD, None)
    app.dependency_overrides.pop(config.CLERK_GUARD_optional, None)
    return client


@pytest.mark.parametrize("method, path", GALLERY_ROUTES)
def test_off_answers_like_an_unknown_address(club, method, path):
    unknown = signed_out(club.client).request(method, "/no-such-page")
    super_admin = club.super_admin(club.person())
    for client in (signed_out(club.client), club.sign_in(super_admin)):
        answer = client.request(method, path)
        assert (answer.status_code, answer.json()) == (404, unknown.json()) == (404, {"detail": "Not Found"})


def test_it_starts_off_and_only_its_permission_turns_it_on(club, outbound):
    client = club.client
    leader = club.join(club.person(), club.department("AI"), "leader")
    assert signed_out(client).get("/project-gallery").json() == {"enabled": False}
    assert client.put("/project-gallery", json={"enabled": True}).status_code in (401, 403)
    club.sign_in(leader)
    assert client.put("/project-gallery", json={"enabled": True}).status_code == 403

    club.sign_in(club.super_admin(club.person()))
    assert client.put("/project-gallery", json={"enabled": True}).json() == {"enabled": True}
    assert signed_out(client).get("/project-gallery").json() == {"enabled": True}
    assert client.get("/projects").status_code == 200


def test_turning_it_off_keeps_the_projects(club, outbound):
    owner, admin = club.person(), club.super_admin(club.person())
    queries.set_switch(club.session, True, admin.id, datetime(2026, 1, 1))
    club.session.add(
        Projects(
            owner_id=owner.id,
            event_name="دورة",
            name="راصد الري",
            type=ProjectType.HARDWARE,
            content="",
            references=[],
            status=ProjectStatus.APPROVED,
            published_at=datetime(2026, 1, 1),
        )
    )
    club.session.flush()
    client = club.sign_in(admin)
    assert client.get("/projects").json()["meta"]["total"] == 1
    client.put("/project-gallery", json={"enabled": False})
    assert client.get("/projects").status_code == 404
    client.put("/project-gallery", json={"enabled": True})
    assert client.get("/projects").json()["meta"]["total"] == 1


def test_a_switch_that_cannot_be_read_is_off(club, monkeypatch):
    queries.set_switch(club.session, True, club.person().id, datetime(2026, 1, 1))
    club.session.execute(delete(FeatureSwitches))
    club.session.expire_all()
    assert club.client.get("/project-gallery").json() == {"enabled": False}

    def unreadable(_session):
        raise OperationalError("SELECT", {}, Exception("gone"))

    monkeypatch.setattr(queries, "is_enabled", unreadable)
    assert club.client.get("/project-gallery").json() == {"enabled": False}
    assert club.client.get("/projects").status_code == 404


def test_its_permission_is_not_seeded():
    from app.services.permissions.catalogue import STAFF_BASICS

    assert Perm.SETTINGS_PROJECT_GALLERY not in STAFF_BASICS
