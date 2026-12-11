"""GDG-25: editing an action's points changes new events only, never past ones.

Each log keeps its own copy of the action's points (``logs.points``), taken when
the log is created or its action changes, and every points read uses it.
"""

import pytest
from sqlalchemy import select

from app.DB import logs as log_queries, points as point_queries
from app.DB.schema import Actions, Events, Logs
from app.services import event_points
from tests.factories import make_create_event_payload, make_event
from tests.utils import assert_2xx

pytestmark = pytest.mark.usefixtures("outbound")


def _create_event(client, seed_refs, name):
    response = client.post(
        "/events", json=make_create_event_payload(seed_refs, event=make_event(name=name, status="published"))
    )
    assert_2xx(response)
    return response.json()["id"]


def _set_action_points(client, action_id, points):
    assert_2xx(client.put(f"/actions/{action_id}", json={"points": points}))


def _attend(db_session, seed_refs, event_id, member_id):
    student, _ = event_points.point_logs(db_session, db_session.get(Events, event_id))
    log_queries.create_member_log(db_session, member_id, student.id)
    db_session.commit()


def _standing(client, db_session, seed_refs, event_id, member_id):
    """Everything a points reader sees for one member, one department and one event."""
    semester_id = db_session.get(Events, event_id).semester_id
    member = point_queries.get_member_points_by_id_semester(db_session, semester_id, member_id)
    department = point_queries.get_department_points_by_id_semester(db_session, semester_id, seed_refs.dept_business.id)
    member_history = point_queries.get_member_points_history_semester(db_session, semester_id, member_id)
    department_history = point_queries.get_department_points_history_semester(
        db_session, semester_id, seed_refs.dept_business.id
    )
    assert member is not None and department is not None
    return {
        "member_total": int(member["total_points"]),
        "department_total": int(department["total_points"]),
        "member_history": [(row["event_id"], int(row["points"])) for row in member_history],
        "department_history": [(row["event_id"], int(row["points"])) for row in department_history],
        "event_points": client.get(f"/events/{event_id}/points").json(),
    }


def test_changing_an_actions_points_leaves_past_events_unchanged(super_admin_client, db_session, seed_refs):
    member_action, dept_action = seed_refs.member_action, seed_refs.dept_action
    old_member_points, old_dept_points = member_action.points, dept_action.points

    old_event = _create_event(super_admin_client, seed_refs, "Before the rule change")
    _attend(db_session, seed_refs, old_event, seed_refs.ahmed.id)
    before = _standing(super_admin_client, db_session, seed_refs, old_event, seed_refs.ahmed.id)
    assert before["event_points"]["student"]["default_points"] == old_member_points
    assert before["event_points"]["department"]["default_points"] == old_dept_points

    _set_action_points(super_admin_client, member_action.id, old_member_points + 10)
    _set_action_points(super_admin_client, dept_action.id, old_dept_points + 20)
    db_session.expire_all()

    # Totals, both histories and the event's own points screen are exactly as before.
    assert _standing(super_admin_client, db_session, seed_refs, old_event, seed_refs.ahmed.id) == before

    # An event created after the change is worth the new points.
    new_event = _create_event(super_admin_client, seed_refs, "After the rule change")
    _attend(db_session, seed_refs, new_event, seed_refs.ahmed.id)
    after = _standing(super_admin_client, db_session, seed_refs, new_event, seed_refs.ahmed.id)
    assert after["event_points"]["student"]["default_points"] == old_member_points + 10
    assert after["event_points"]["department"]["default_points"] == old_dept_points + 20
    assert after["member_total"] == before["member_total"] + old_member_points + 10
    assert after["department_total"] == before["department_total"] + old_dept_points + 20
    assert dict(after["member_history"])[old_event] == old_member_points
    assert dict(after["member_history"])[new_event] == old_member_points + 10


def test_adjustments_on_a_past_event_build_on_its_own_points(super_admin_client, db_session, seed_refs):
    """Setting a past event's per-award total is relative to its snapshot, not the action's new value."""
    base = seed_refs.member_action.points
    event_id = _create_event(super_admin_client, seed_refs, "Adjusted later")
    _set_action_points(super_admin_client, seed_refs.member_action.id, base + 10)

    response = super_admin_client.put(
        f"/events/{event_id}/points", json={"student_adjustment": 2, "department_adjustment": 0}
    )
    assert_2xx(response)
    student = response.json()["student"]
    assert (student["default_points"], student["adjustment"], student["points_per_award"]) == (base, 2, base + 2)


def test_resaving_the_same_action_keeps_the_snapshot(super_admin_client, db_session, seed_refs):
    event_id = _create_event(super_admin_client, seed_refs, "Re-saved")
    student, _ = event_points.point_logs(db_session, db_session.get(Events, event_id))
    old_points = student.points
    _set_action_points(super_admin_client, seed_refs.member_action.id, old_points + 10)
    db_session.expire_all()

    log_queries.update_log_action_id(db_session, student.id, seed_refs.member_action.id)
    assert db_session.get(Logs, student.id).points == old_points


def test_moving_an_event_to_another_action_takes_that_actions_points(super_admin_client, db_session, seed_refs):
    event_id = _create_event(super_admin_client, seed_refs, "Tier changed")
    student, _ = event_points.point_logs(db_session, db_session.get(Events, event_id))
    other = db_session.scalar(
        select(Actions).where(
            Actions.action_type == seed_refs.member_action.action_type, Actions.id != seed_refs.member_action.id
        )
    )
    if other is None:
        other = Actions(action_name="Other tier", ar_action_name="فئة أخرى", points=13, action_type="member")
        db_session.add(other)
        db_session.flush()

    log_queries.update_log_action_id(db_session, student.id, other.id)
    log = db_session.get(Logs, student.id)
    assert (log.action_id, log.points) == (other.id, other.points)
