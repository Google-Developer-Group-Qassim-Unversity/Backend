"""Unit and integration tests for FollowUps and finish() (Section C, PR 1)."""

import ast
import asyncio
import inspect
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import BackgroundTasks

from app import leaderboard_cache
from app.DB.schema import EventRequests, PipelineTeam
from app.routers.pipeline_models import UpdateDetailsRequest
from app.services import event_deliverables, event_follow_ups, event_pipeline as service, pipeline_amendment
from app.services.event_follow_ups import FollowUps, finish
from app.services.permissions.access import resolve_access
from app.services.permissions.dependencies import Caller
from tests.pipeline_support import COMPLETE_DESIGN, COMPLETE_DETAILS, COMPLETE_LOGISTICS


def _caller(pipeline, member) -> Caller:
    return Caller(member=member, access=resolve_access(pipeline.session, member))


def test_reset_leaderboard_cache_defaults_to_two_second_timeout():
    sig = inspect.signature(leaderboard_cache.reset_leaderboard_cache)
    assert sig.parameters["timeout"].default == 2.0


@pytest.mark.parametrize("router_path", ["app/routers/pipeline_requests.py", "app/routers/events.py"])
def test_event_and_pipeline_routers_have_no_direct_side_effect_imports(router_path):
    """Done-when guard: neither route file calls Notion, calendar, Meet, push delivery, or cache directly."""
    source = Path(router_path).read_text()
    tree = ast.parse(source)
    forbidden_modules = {
        "app.leaderboard_cache",
        "app.services.google_meet",
        "app.services.pipeline_calendar",
        "app.services.pipeline_notifications",
        "app.services.pipeline_notion",
        "app.services.push.delivery",
    }
    forbidden_names = {
        "google_meet",
        "pipeline_calendar",
        "pipeline_notifications",
        "pipeline_notion",
        "push_delivery",
        "reset_leaderboard_cache",
        "reset_leaderboard_cache_best_effort",
        "refresh_attendance_points_cache",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert mod not in forbidden_modules, f"Forbidden import from {mod}"
            for alias in node.names:
                assert alias.name not in forbidden_names, f"Forbidden imported name {alias.name} from {mod}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in forbidden_modules, f"Forbidden import {alias.name}"


def test_finish_dispatches_and_deduplicates_every_follow_up(monkeypatch):
    calls: list[tuple[str, object]] = []

    monkeypatch.setattr(
        event_follow_ups.pipeline_notifications,
        "send_after_commit",
        lambda session, bg, emails: calls.append(("emails", emails)),
    )
    monkeypatch.setattr(
        event_follow_ups.pipeline_notion, "sync_after_commit", lambda bg, req: calls.append(("notion", req.id))
    )
    monkeypatch.setattr(
        event_follow_ups.pipeline_calendar, "sync_after_commit", lambda bg, req_id: calls.append(("calendar", req_id))
    )
    monkeypatch.setattr(
        leaderboard_cache, "reset_leaderboard_cache_best_effort", lambda: calls.append(("reset_cache", True))
    )
    monkeypatch.setattr(
        leaderboard_cache, "refresh_attendance_points_cache", lambda: calls.append(("refresh_points_cache", True))
    )

    session = MagicMock()
    bg = BackgroundTasks()
    req_a = MagicMock(spec=EventRequests)
    req_a.id = "req-a"
    req_b = MagicMock(spec=EventRequests)
    req_b.id = "req-b"

    follow_ups = FollowUps(
        emails=[None],
        notion=[req_a, req_a, req_b],
        trash_notion_pages=["page-1", "page-1"],
        calendar=["req-a", "req-b", "req-a"],
        meet_sync=[("req-a", {"x": 1}, "Title", None)],
        meet_room_sync=[("req-a", "https://meet.google.com/abc-defg-hij", "speaker@example.com")],
        drop_meet=["ev-1", "ev-1"],
        push=True,
        reset_cache=True,
        refresh_points_cache=True,
    )

    finish(session, bg, follow_ups, commit=True)
    session.commit.assert_called_once()
    assert calls == [
        ("calendar", "req-a"),
        ("calendar", "req-b"),
        ("emails", [None]),
        ("notion", "req-a"),
        ("notion", "req-b"),
        ("reset_cache", True),
        ("refresh_points_cache", True),
    ]
    task_names = [t.func.__name__ for t in bg.tasks]
    assert task_names == ["trash_card", "sync_meeting", "sync_meeting_presenter", "drop_meeting", "kick"]

    # commit=False leaves committing to the caller (for booking_lock sections).
    session.reset_mock()
    calls.clear()
    finish(session, None, FollowUps(reset_cache=True), commit=False)
    session.commit.assert_not_called()
    assert calls == [("reset_cache", True)]

    # Passing background_tasks=None when async tasks are queued fails loudly.
    with pytest.raises(ValueError):
        finish(session, None, FollowUps(calendar=["req-a"]), commit=False)


def test_failed_email_does_not_stop_the_calendar_sync(monkeypatch):
    synced: list[str] = []

    def failing_email():
        raise RuntimeError("mail is down")

    monkeypatch.setattr(
        event_follow_ups.pipeline_notifications,
        "send_after_commit",
        lambda session, bg, emails: bg.add_task(failing_email),
    )
    monkeypatch.setattr(
        event_follow_ups.pipeline_calendar,
        "sync_after_commit",
        lambda bg, request_id: bg.add_task(synced.append, request_id),
    )

    bg = BackgroundTasks()
    finish(MagicMock(), bg, FollowUps(emails=[None], calendar=["req-a"]))
    with pytest.raises(RuntimeError, match="mail is down"):
        asyncio.run(bg())
    assert synced == ["req-a"]


def test_pipeline_service_writes_return_expected_follow_ups(pipeline):
    design, logistics, media = (pipeline.department(n) for n in ("Design", "Logistics", "Media"))
    ai = pipeline.department("AI")
    ai_lead = _caller(pipeline, pipeline.officer(ai))
    design_lead = _caller(pipeline, pipeline.officer(design))
    logistics_lead = _caller(pipeline, pipeline.officer(logistics))
    media_lead = _caller(pipeline, pipeline.officer(media))
    admin_member = pipeline.person("Admin")
    pipeline.sign_in(admin_member, super_admin=True)
    admin = _caller(pipeline, admin_member)

    # 1. book
    req, fu = service.book(pipeline.session, ai_lead, ai.id, [date(2026, 7, 20), date(2026, 7, 21)])
    assert fu.calendar == [req.id]
    assert fu.notion == []
    assert fu.reset_cache is False

    # 2. update_details & save_brief
    details_payload = UpdateDetailsRequest(**COMPLETE_DETAILS, **pipeline.tier).model_dump(exclude_unset=True)
    details_fu = service.update_details(pipeline.session, ai_lead, req, details_payload)
    assert details_fu.notion == [req] and details_fu.calendar == [req.id]

    brief_fu = service.save_brief(pipeline.session, ai_lead, req, PipelineTeam.DESIGN, COMPLETE_DESIGN)
    assert brief_fu.notion == [req] and brief_fu.calendar == [req.id]
    service.save_brief(pipeline.session, ai_lead, req, PipelineTeam.LOGISTICS, COMPLETE_LOGISTICS)

    # 3. submit
    submit_fu = service.submit(pipeline.session, ai_lead, req)
    assert submit_fu.notion == [req] and submit_fu.calendar == [req.id]
    assert len(submit_fu.emails) == 2

    # 4. save_event_settings & save_deliverable intentionally return empty FollowUps
    settings_fu = service.save_event_settings(pipeline.session, ai_lead, req, {"level": "intermediate"})
    assert settings_fu == FollowUps()

    log_task = service.get_task(req, PipelineTeam.LOGISTICS)
    assert log_task is not None
    prefill = event_deliverables.logistics_prefill(req, log_task.brief).model_dump(mode="json")
    deliv_fu = service.save_deliverable(
        pipeline.session,
        logistics_lead,
        req,
        PipelineTeam.LOGISTICS,
        {**prefill, "meet_link": "https://meet.google.com/abc-defg-hij"},
    )
    assert deliv_fu == FollowUps()

    # 5. return_request & resubmit
    ret_fu = service.return_request(pipeline.session, design_lead, req, "Please add logo notes")
    assert ret_fu.notion == [req] and ret_fu.calendar == [req.id] and len(ret_fu.emails) == 1

    resub_fu = service.resubmit(pipeline.session, ai_lead, req)
    assert resub_fu.notion == [req] and resub_fu.calendar == [req.id] and len(resub_fu.emails) == 1

    # 6. set_poster, set_template, tick (pre-publish -> no cache reset/refresh)
    poster_fu = service.set_poster(pipeline.session, design_lead, req, "https://cdn.example.com/poster.png")
    assert poster_fu.notion == [req] and poster_fu.calendar == [req.id] and poster_fu.reset_cache is False

    tpl_fu = service.set_template(pipeline.session, design_lead, req, "https://cdn.example.com/tpl.pdf", "tpl.pdf")
    assert tpl_fu.refresh_points_cache is False

    tick_fu = service.tick(pipeline.session, logistics_lead, req, PipelineTeam.LOGISTICS, "hospitality", True)
    assert tick_fu.refresh_points_cache is False

    # 7. complete (Design, Logistics, Media) & publish
    design_done_fu = service.complete(pipeline.session, design_lead, req, PipelineTeam.DESIGN)
    assert (
        design_done_fu.notion == [req] and design_done_fu.calendar == [req.id] and design_done_fu.reset_cache is False
    )

    log_done_fu = service.complete(pipeline.session, logistics_lead, req, PipelineTeam.LOGISTICS)
    assert log_done_fu.notion == [req] and log_done_fu.calendar == [req.id] and log_done_fu.reset_cache is False

    service.save_deliverable(
        pipeline.session, media_lead, req, PipelineTeam.MEDIA, {"platforms": ["whatsapp_telegram"]}
    )
    media_done_fu = service.complete(pipeline.session, media_lead, req, PipelineTeam.MEDIA)
    assert media_done_fu.notion == [req] and media_done_fu.calendar == [req.id]

    _, pub_fu = service.publish(pipeline.session, ai_lead, req, open_registration=True)
    assert pub_fu.notion == [req] and pub_fu.calendar == [req.id] and pub_fu.reset_cache is True

    # 8. Post-publish template / tick / poster / amend / reopen_task
    tpl_pub_fu = service.set_template(pipeline.session, design_lead, req, None, None)
    assert tpl_pub_fu.refresh_points_cache is True

    tick_pub_fu = service.tick(pipeline.session, logistics_lead, req, PipelineTeam.LOGISTICS, "hospitality", False)
    assert tick_pub_fu.refresh_points_cache is True

    poster_pub_fu = service.set_poster(pipeline.session, design_lead, req, "https://cdn.example.com/poster2.png")
    assert poster_pub_fu.reset_cache is True and poster_pub_fu.notion == [req]

    amend_fu = pipeline_amendment.amend(
        pipeline.session, admin, req, {"title": "Updated ML Talk", "reason": "Clarified title"}
    )
    assert amend_fu.reset_cache is True and amend_fu.notion == [req] and amend_fu.calendar == [req.id]

    reopen_fu = pipeline_amendment.reopen_task(pipeline.session, admin, req, PipelineTeam.LOGISTICS, "Update venue")
    assert reopen_fu.notion == [req] and reopen_fu.calendar == [req.id] and len(reopen_fu.emails) == 1

    # 9. Second draft -> redate, cancel, delete
    req2, _ = service.book(pipeline.session, ai_lead, ai.id, [date(2026, 7, 25), date(2026, 7, 26)])
    redate_fu = service.redate(pipeline.session, admin, req2, [date(2026, 7, 27), date(2026, 7, 28)])
    assert redate_fu.notion == [req2] and redate_fu.calendar == [req2.id]

    cancel_fu = service.cancel(pipeline.session, ai_lead, req2)
    assert cancel_fu.notion == [req2] and cancel_fu.calendar == [req2.id]

    req2_id = req2.id
    del_fu = service.delete(pipeline.session, ai_lead, req2)
    assert del_fu.calendar == [req2_id] and del_fu.trash_notion_pages == []


def test_event_sync_back_writes_return_expected_follow_ups(pipeline):
    from app.DB.schema import Events

    design, logistics, media = (pipeline.department(n) for n in ("Design", "Logistics", "Media"))
    ai = pipeline.department("AI")
    ai_lead = _caller(pipeline, pipeline.officer(ai))
    design_lead = _caller(pipeline, pipeline.officer(design))
    logistics_lead = _caller(pipeline, pipeline.officer(logistics))
    media_lead = _caller(pipeline, pipeline.officer(media))

    req, _ = service.book(pipeline.session, ai_lead, ai.id, [date(2026, 7, 20), date(2026, 7, 21)])
    details_payload = UpdateDetailsRequest(**COMPLETE_DETAILS, **pipeline.tier).model_dump(exclude_unset=True)
    service.update_details(pipeline.session, ai_lead, req, details_payload)
    service.save_brief(pipeline.session, ai_lead, req, PipelineTeam.DESIGN, COMPLETE_DESIGN)
    service.save_brief(pipeline.session, ai_lead, req, PipelineTeam.LOGISTICS, COMPLETE_LOGISTICS)
    service.submit(pipeline.session, ai_lead, req)
    service.set_poster(pipeline.session, design_lead, req, "https://cdn.example.com/poster.png")
    service.complete(pipeline.session, design_lead, req, PipelineTeam.DESIGN)
    log_task = service.get_task(req, PipelineTeam.LOGISTICS)
    assert log_task is not None
    prefill = event_deliverables.logistics_prefill(req, log_task.brief).model_dump(mode="json")
    service.save_deliverable(
        pipeline.session,
        logistics_lead,
        req,
        PipelineTeam.LOGISTICS,
        {**prefill, "meet_link": "https://meet.google.com/abc-defg-hij"},
    )
    service.complete(pipeline.session, logistics_lead, req, PipelineTeam.LOGISTICS)
    service.save_deliverable(
        pipeline.session, media_lead, req, PipelineTeam.MEDIA, {"platforms": ["whatsapp_telegram"]}
    )
    service.complete(pipeline.session, media_lead, req, PipelineTeam.MEDIA)
    event_id, _ = service.publish(pipeline.session, ai_lead, req, open_registration=True)

    event = pipeline.session.get(Events, event_id)
    assert event is not None

    # 1. Edit sync back
    event.name = "Renamed From Events Page"
    edit_fu = pipeline_amendment.sync_from_event_edit(pipeline.session, ai_lead.member, event)
    assert edit_fu.notion == [req] and edit_fu.calendar == [req.id]

    # 2. Cancel sync back
    cancel_fu = pipeline_amendment.sync_from_event_cancelled(pipeline.session, ai_lead.member, event)
    assert cancel_fu.notion == [req] and cancel_fu.calendar == [req.id]

    # 3. Restore sync back
    restore_fu = pipeline_amendment.sync_from_event_restored(pipeline.session, ai_lead.member, event)
    assert restore_fu.notion == [req] and restore_fu.calendar == [req.id]

    # 4. Delete sync back
    delete_fu = pipeline_amendment.sync_from_event_deleted(pipeline.session, ai_lead.member, event)
    assert delete_fu.calendar == [req.id]


def test_events_service_update_and_status_return_expected_follow_ups(pipeline):
    from datetime import datetime

    from app.DB.schema import Events, EventsStatus
    from app.routers.models import Events_model, UpdateEventModel, UpdateEventStatus_model, event_actions_model
    from app.services import events as events_service

    design, logistics, media = (pipeline.department(n) for n in ("Design", "Logistics", "Media"))
    ai = pipeline.department("AI")
    ai_lead = _caller(pipeline, pipeline.officer(ai))
    design_lead = _caller(pipeline, pipeline.officer(design))
    logistics_lead = _caller(pipeline, pipeline.officer(logistics))
    media_lead = _caller(pipeline, pipeline.officer(media))

    req, _ = service.book(pipeline.session, ai_lead, ai.id, [date(2026, 7, 20), date(2026, 7, 21)])
    details_payload = UpdateDetailsRequest(**COMPLETE_DETAILS, **pipeline.tier).model_dump(exclude_unset=True)
    service.update_details(pipeline.session, ai_lead, req, details_payload)
    service.save_brief(pipeline.session, ai_lead, req, PipelineTeam.DESIGN, COMPLETE_DESIGN)
    service.save_brief(pipeline.session, ai_lead, req, PipelineTeam.LOGISTICS, COMPLETE_LOGISTICS)
    service.submit(pipeline.session, ai_lead, req)
    service.set_poster(pipeline.session, design_lead, req, "https://cdn.example.com/poster.png")
    service.complete(pipeline.session, design_lead, req, PipelineTeam.DESIGN)
    log_task = service.get_task(req, PipelineTeam.LOGISTICS)
    assert log_task is not None
    prefill = event_deliverables.logistics_prefill(req, log_task.brief).model_dump(mode="json")
    service.save_deliverable(
        pipeline.session,
        logistics_lead,
        req,
        PipelineTeam.LOGISTICS,
        {**prefill, "meet_link": "https://meet.google.com/abc-defg-hij"},
    )
    service.complete(pipeline.session, logistics_lead, req, PipelineTeam.LOGISTICS)
    service.save_deliverable(
        pipeline.session, media_lead, req, PipelineTeam.MEDIA, {"platforms": ["whatsapp_telegram"]}
    )
    service.complete(pipeline.session, media_lead, req, PipelineTeam.MEDIA)
    event_id, _ = service.publish(pipeline.session, ai_lead, req, open_registration=True)
    pipeline.session.commit()

    event = pipeline.session.get(Events, event_id)
    assert event is not None

    # 1. update_full_event with moving dates exercises booking_lock + check_bookable + FollowUps
    update_payload = UpdateEventModel(
        event=Events_model(
            name="Moved Workshop",
            description=event.description or "desc",
            location_type=event.location_type.value,
            location=event.location,
            start_datetime=datetime(2026, 7, 23, 18, 0),
            end_datetime=datetime(2026, 7, 24, 20, 0),
            status=event.status.value,
            image_url=event.image_url,
            is_official=event.is_official,
            level=event.level.value if event.level else None,
        ),
        actions=[
            event_actions_model(
                action_id=pipeline.tier["department_action_id"], ar_action_name="Dept", department_id=ai.id
            ),
            event_actions_model(action_id=pipeline.tier["member_action_id"], ar_action_name="Member"),
        ],
        attendance_points=25,
    )
    updated, edit_fu = events_service.update_full_event(pipeline.session, event_id, update_payload, ai_lead)
    assert updated.name == "Moved Workshop"
    assert edit_fu.notion == [req]
    assert edit_fu.calendar == [req.id]
    assert edit_fu.refresh_points_cache is True

    # 2. update_event_status: cancel -> FollowUps has notion, calendar, reset_cache
    cancelled, cancel_fu, google_sync = events_service.update_event_status(
        pipeline.session, event_id, UpdateEventStatus_model(status="cancelled"), ai_lead
    )
    assert cancelled.status == EventsStatus.CANCELLED
    assert cancel_fu.notion == [req] and cancel_fu.calendar == [req.id] and cancel_fu.reset_cache is True
    assert google_sync is None

    # 3. update_event_status: restore -> holds booking_lock, calls check_bookable, returns FollowUps
    restored, restore_fu, _ = events_service.update_event_status(
        pipeline.session, event_id, UpdateEventStatus_model(status="published", open_registration=True), ai_lead
    )
    assert restored.status == EventsStatus.PUBLISHED
    assert restore_fu.notion == [req] and restore_fu.calendar == [req.id] and restore_fu.reset_cache is True
