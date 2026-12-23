"""Creating an event without the pipeline: its own permission, and what shipped app builds may still do."""

import pytest

from app.services.permissions.catalogue import Perm
from tests.access_support import Club
from tests.factories import make_create_event_payload

APP = {"X-App-Version": "1.2.0", "X-App-Platform": "ios", "X-App-Build": "1"}


@pytest.fixture
def world(db_session, client, seed_refs):
    club = Club(db_session, client)
    ai = club.department("AI")
    return club, ai, make_create_event_payload(seed_refs, department_id=ai.id)


def test_a_leader_needs_the_permission(world):
    club, ai, payload = world
    leader = club.join(club.person(), ai, "leader")
    club.department_permission(ai, Perm.EVENTS_CREATE)
    assert club.sign_in(leader).post("/events/", json=payload).status_code == 403
    club.department_permission(ai, Perm.EVENTS_CREATE_DIRECT)
    created = club.sign_in(leader).post("/events/", json=payload)
    assert created.status_code == 201, created.text


def test_a_super_admin_has_it(world):
    club, _, payload = world
    boss = club.super_admin(club.person())
    assert club.sign_in(boss).post("/events/", json=payload).status_code == 201


def test_the_app_still_creates_with_the_old_permission(world):
    club, ai, payload = world
    leader = club.join(club.person(), ai, "leader")
    assert club.sign_in(leader).post("/events/", json=payload, headers=APP).status_code == 403
    club.department_permission(ai, Perm.EVENTS_CREATE)
    created = club.sign_in(leader).post("/events/", json=payload, headers=APP)
    assert created.status_code == 201, created.text
