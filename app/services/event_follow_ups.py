"""Post-commit side effects shared by event and pipeline writes.

Domain functions return a ``FollowUps`` record instead of calling Notion,
Google Calendar, Google Meet, push delivery, email jobs, or the Website cache
themselves. Route handlers pass that record to ``finish()`` once the database
transaction is ready to commit (or right after releasing ``booking_lock`` when
the commit happened inside the lock).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from app import leaderboard_cache
from app.services import pipeline_calendar, pipeline_notifications, pipeline_notion
from app.services.push import delivery as push_delivery

if TYPE_CHECKING:
    from app.DB.schema import EventRequests
    from app.services.pipeline_notifications import PendingEmail


@dataclass
class FollowUps:
    """Everything that should happen after a committed event or pipeline write."""

    emails: list[PendingEmail | None] = field(default_factory=list)
    notion: list[EventRequests] = field(default_factory=list)
    trash_notion_pages: list[str] = field(default_factory=list)
    calendar: list[str] = field(default_factory=list)
    meet_sync: list[tuple[str, dict, str, str | None]] = field(default_factory=list)
    meet_room_sync: list[tuple[str, str | None, str | None]] = field(default_factory=list)
    drop_meet: list[str] = field(default_factory=list)
    push: bool = False
    reset_cache: bool = False
    refresh_points_cache: bool = False

    def merge(self, other: FollowUps) -> FollowUps:
        """Return a new ``FollowUps`` combining ``self`` and ``other`` in order."""
        return FollowUps(
            emails=[*self.emails, *other.emails],
            notion=[*self.notion, *other.notion],
            trash_notion_pages=[*self.trash_notion_pages, *other.trash_notion_pages],
            calendar=[*self.calendar, *other.calendar],
            meet_sync=[*self.meet_sync, *other.meet_sync],
            meet_room_sync=[*self.meet_room_sync, *other.meet_room_sync],
            drop_meet=[*self.drop_meet, *other.drop_meet],
            push=self.push or other.push,
            reset_cache=self.reset_cache or other.reset_cache,
            refresh_points_cache=self.refresh_points_cache or other.refresh_points_cache,
        )


def _unique_requests(requests: list[EventRequests]) -> list[EventRequests]:
    seen: set[str] = set()
    unique: list[EventRequests] = []
    for request in requests:
        if request.id not in seen:
            seen.add(request.id)
            unique.append(request)
    return unique


def finish(
    session: Session, background_tasks: BackgroundTasks | None, follow_ups: FollowUps, *, commit: bool = True
) -> None:
    """Commit ``session`` (unless already committed inside a lock) and dispatch ``follow_ups``.

    Cache invalidations run synchronously (with a 2 s timeout, best effort) so
    points and event pages expire before the HTTP reply returns. Everything else
    runs in FastAPI ``BackgroundTasks`` after the response.
    """
    if commit:
        session.commit()

    needs_bg = bool(
        follow_ups.emails
        or follow_ups.notion
        or follow_ups.trash_notion_pages
        or follow_ups.calendar
        or follow_ups.meet_sync
        or follow_ups.meet_room_sync
        or follow_ups.drop_meet
        or follow_ups.push
    )
    if needs_bg and background_tasks is None:
        raise ValueError("BackgroundTasks is required when FollowUps contains async tasks")

    if background_tasks is not None:
        # Tasks run one after another and a failed email drops the rest, so the calendar goes first.
        for request_id in dict.fromkeys(r for r in follow_ups.calendar if r):
            pipeline_calendar.sync_after_commit(background_tasks, request_id)
        if follow_ups.emails:
            pipeline_notifications.send_after_commit(session, background_tasks, follow_ups.emails)
        for request in _unique_requests(follow_ups.notion):
            pipeline_notion.sync_after_commit(background_tasks, request)
        for page_id in dict.fromkeys(p for p in follow_ups.trash_notion_pages if p):
            background_tasks.add_task(pipeline_notion.trash_card, page_id)
        if follow_ups.meet_sync or follow_ups.meet_room_sync or follow_ups.drop_meet:
            from app.services import event_pipeline

            for args in follow_ups.meet_sync:
                background_tasks.add_task(event_pipeline.sync_meeting, *args)
            for args in follow_ups.meet_room_sync:
                background_tasks.add_task(event_pipeline.sync_meeting_presenter, *args)
            for event_id in dict.fromkeys(e for e in follow_ups.drop_meet if e):
                background_tasks.add_task(event_pipeline.drop_meeting, event_id)
        if follow_ups.push:
            background_tasks.add_task(push_delivery.kick)

    if follow_ups.reset_cache:
        leaderboard_cache.reset_leaderboard_cache_best_effort()
    if follow_ups.refresh_points_cache:
        leaderboard_cache.refresh_attendance_points_cache()
