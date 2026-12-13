"""Delivery points (GDG-59): what Design, Logistics and Media earn on each event they work.

The rubric is GDG management's (Afnan, 2026-12-05). Each team's items, their
points, and how each is decided:

- **required**: what the team hands over to finish (the poster, Logistics'
  confirmation, WhatsApp + Telegram). Earned once it is there.
- **from the form**: what the team's own deliverable already says (the
  template, the Meet link, each platform Media ticked).
- **ticked**: what the team ticks on the request (hospitality, bus,
  organisation, campaign, coverage). ``organised`` and ``coverage`` happen at
  the event, so they open on its last day.
- **on time**: decided once, the first time the team finishes: Design a day
  before the event starts, Logistics three days before, Media two days before.

A team's maximum is what applies to the event: the bus only with an on-site
day, the Meet link only with an online one. Everything locks ``LOCK_DAYS``
after the event's last day.

The points count when the event is published: each team's total is one
department grant on a hidden bonus attached to the event (``sync_awards``),
kept in step while anything can still change. Where the grant lives is in the
task's ``kpi`` JSON with the ticks and the on-time result.
"""

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from sqlalchemy.orm import Session

from app.DB import bonuses as bonuses_queries
from app.DB.schema import (
    BonusGrants,
    BonusRecipientType,
    EventRequests,
    EventRequestStage,
    EventRequestTasks,
    EventRequestTaskStatus,
    Events,
    Members,
    PipelineTeam,
)
from app.exceptions import PipelineConflict
from app.services import event_deliverables
from app.services import event_pipeline_clock as clock

logger = logging.getLogger(__name__)

Kind = Literal["required", "form", "tick", "on_time"]
# on: earned. open: can still be earned. waiting: decided later by the system.
# later: opens on the event's last day. missed: can no longer be earned. na: doesn't apply to this event.
State = Literal["on", "open", "waiting", "later", "missed", "na"]


@dataclass(frozen=True)
class Item:
    id: str
    team: PipelineTeam
    points: int
    kind: Kind
    # Only for events with a day of this mode.
    only: Literal["on_site", "online"] | None = None
    # Ticked at or after the event.
    after_event: bool = False


ITEMS: tuple[Item, ...] = (
    Item("poster", PipelineTeam.DESIGN, 25, "required"),
    Item("template", PipelineTeam.DESIGN, 10, "form"),
    Item("on_time", PipelineTeam.DESIGN, 5, "on_time"),
    Item("confirmed", PipelineTeam.LOGISTICS, 12, "required"),
    Item("hospitality", PipelineTeam.LOGISTICS, 8, "tick"),
    Item("meet_link", PipelineTeam.LOGISTICS, 5, "form", only="online"),
    Item("bus", PipelineTeam.LOGISTICS, 10, "tick", only="on_site"),
    Item("organised", PipelineTeam.LOGISTICS, 10, "tick", after_event=True),
    Item("on_time", PipelineTeam.LOGISTICS, 5, "on_time"),
    Item("whatsapp_telegram", PipelineTeam.MEDIA, 10, "required"),
    Item("instagram", PipelineTeam.MEDIA, 5, "form"),
    Item("x", PipelineTeam.MEDIA, 5, "form"),
    Item("tiktok", PipelineTeam.MEDIA, 5, "form"),
    Item("campaign", PipelineTeam.MEDIA, 10, "tick"),
    Item("on_time", PipelineTeam.MEDIA, 5, "on_time"),
    Item("coverage", PipelineTeam.MEDIA, 10, "tick", after_event=True),
)

# How many days before the event's first day each team must first finish to be on time.
ON_TIME_DAYS = {PipelineTeam.DESIGN: 1, PipelineTeam.LOGISTICS: 3, PipelineTeam.MEDIA: 2}
# Days after the event's last day until its points lock.
LOCK_DAYS = 3
TEAM_LABELS = {
    PipelineTeam.DESIGN: ("Design delivery", "تسليم التصميم"),
    PipelineTeam.LOGISTICS: ("Logistics delivery", "تسليم اللوجستيات"),
    PipelineTeam.MEDIA: ("Media delivery", "تسليم الإعلام"),
}


def team_items(team: PipelineTeam) -> list[Item]:
    return [i for i in ITEMS if i.team == team]


def tickable(team: PipelineTeam) -> list[Item]:
    return [i for i in team_items(team) if i.kind == "tick"]


def _task(request: EventRequests, team: PipelineTeam) -> EventRequestTasks | None:
    return next((t for t in request.tasks if t.team == team), None)


def _kpi(task: EventRequestTasks | None) -> dict:
    return dict(task.kpi or {}) if task is not None else {}


def modes(request: EventRequests) -> set[str]:
    """Which kinds of day the event has, from Logistics' confirmation once there is one."""
    logistics = _task(request, PipelineTeam.LOGISTICS)
    confirmation = event_deliverables.logistics_confirmation(request, logistics) if logistics else None
    days = (confirmation.day_modes if confirmation and confirmation.day_modes else None) or request.day_modes or {}
    return {str(getattr(m, "value", m)) for m in days.values()}


def lock_date(request: EventRequests) -> date | None:
    """The last day anything can change; after it the event's points are final."""
    return request.end_date + timedelta(days=LOCK_DAYS) if request.end_date else None


def applies(item: Item, request: EventRequests) -> bool:
    return item.only is None or item.only in modes(request)


def tick_window(item: Item, request: EventRequests) -> tuple[date | None, date | None]:
    """When the item can be ticked: (opens, closes). ``opens`` is None when it is open already."""
    return (request.end_date if item.after_event else None), lock_date(request)


def _earned(item: Item, request: EventRequests, task: EventRequestTasks | None) -> bool:
    """Whether the item is earned, ignoring time."""
    if task is None or task.status == EventRequestTaskStatus.BRIEF:
        return False
    deliverable = task.deliverable or {}
    kpi = _kpi(task)
    if item.kind == "tick":
        return item.id in (kpi.get("ticks") or {})
    if item.kind == "on_time":
        return bool(kpi.get("on_time"))
    if item.id == "poster":
        return bool(deliverable.get("poster_url"))
    if item.id == "template":
        return bool(deliverable.get("template_url"))
    if item.id == "confirmed":
        return task.status == EventRequestTaskStatus.DONE or task.done_at is not None
    if item.id == "meet_link":
        return bool(deliverable.get("meet_link"))
    # Media's platforms.
    return item.id in (deliverable.get("platforms") or [])


def state(item: Item, request: EventRequests, task: EventRequestTasks | None, today: date) -> State:
    if not applies(item, request):
        return "na"
    if _earned(item, request, task):
        return "on"
    locked = lock_date(request)
    if locked is not None and today > locked:
        return "missed"
    if item.kind == "on_time":
        kpi = _kpi(task)
        if "on_time" in kpi:
            return "missed"
        deadline = on_time_deadline(request, item.team)
        return "missed" if deadline is not None and today > deadline else "waiting"
    opens, _ = tick_window(item, request)
    if item.kind == "tick" and opens is not None and today < opens:
        return "later"
    return "open"


def on_time_deadline(request: EventRequests, team: PipelineTeam) -> date | None:
    return request.start_date - timedelta(days=ON_TIME_DAYS[team]) if request.start_date else None


@dataclass
class TeamPoints:
    team: PipelineTeam
    earned: int
    max: int
    items: list[tuple[Item, State]]


def breakdown(request: EventRequests, today: date | None = None) -> list[TeamPoints]:
    """Each team's points on this request, item by item."""
    today = today or clock.today()
    result = []
    for team in (PipelineTeam.DESIGN, PipelineTeam.LOGISTICS, PipelineTeam.MEDIA):
        task = _task(request, team)
        items: list[tuple[Item, State]] = [(item, state(item, request, task, today)) for item in team_items(team)]
        result.append(
            TeamPoints(
                team=team,
                earned=sum(i.points for i, s in items if s == "on"),
                max=sum(i.points for i, s in items if s != "na"),
                items=items,
            )
        )
    return result


# --------------------------------------------------------------------------- changes


def record_first_finish(task: EventRequestTasks, request: EventRequests) -> None:
    """Decide "on time" the first time the team finishes; finishing again later never changes it."""
    kpi = _kpi(task)
    if "on_time" in kpi:
        return
    deadline = on_time_deadline(request, task.team)
    kpi["on_time"] = deadline is not None and clock.today() <= deadline
    task.kpi = kpi


def can_tick(request: EventRequests, team: PipelineTeam, today: date | None = None) -> bool:
    """Whether the team's ticks can change now: it has the request, and the event hasn't locked."""
    task = _task(request, team)
    if task is None or task.status == EventRequestTaskStatus.BRIEF:
        return False
    if request.stage == EventRequestStage.CANCELLED:
        return False
    locked = lock_date(request)
    return locked is None or (today or clock.today()) <= locked


def set_tick(request: EventRequests, team: PipelineTeam, item_id: str, done: bool, member: Members) -> None:
    """Tick or untick one of the team's items. The caller has checked the team's permission."""
    item = next((i for i in tickable(team) if i.id == item_id), None)
    if item is None:
        raise PipelineConflict("unknown_item", f"{team.value} has no item '{item_id}' to tick", 422)
    if not can_tick(request, team):
        raise PipelineConflict("kpi_locked", "This request's delivery items can't change any more")
    if not applies(item, request):
        raise PipelineConflict("not_applicable", f"'{item_id}' doesn't apply to this event", 422)
    opens, _ = tick_window(item, request)
    if done and opens is not None and clock.today() < opens:
        raise PipelineConflict("too_early", f"'{item_id}' can be ticked from {opens.isoformat()}")
    task = _task(request, team)
    assert task is not None
    kpi = _kpi(task)
    ticks = dict(kpi.get("ticks") or {})
    if done:
        ticks.setdefault(item_id, {"by": member.id, "at": clock.now().isoformat()})
    else:
        ticks.pop(item_id, None)
    kpi["ticks"] = ticks
    task.kpi = kpi


def ticks(task: EventRequestTasks) -> dict[str, dict]:
    return dict(_kpi(task).get("ticks") or {})


def sync_awards(session: Session, request: EventRequests, event: Events, member: Members | None) -> bool:
    """Make each team's grant on the published event match its points. Returns whether anything changed.

    A team's grant goes to the department playing it when its points were first
    granted; a team with nothing earned has no grant. The grants share one
    hidden bonus attached to the event, so they count in the department totals
    without a line in public history, and go with the event if it is deleted.
    """
    from app.services.event_pipeline import team_department_id

    changed = False
    container_id: str | None = None
    grants: dict[PipelineTeam, BonusGrants | None] = {}
    for task in request.tasks:
        grant_id = _kpi(task).get("grant_id")
        grant = session.get(BonusGrants, grant_id) if grant_id else None
        grants[task.team] = grant
        if grant is not None and container_id is None:
            container_id = grant.bonus_id

    for points in breakdown(request):
        task = _task(request, points.team)
        if task is None:
            continue
        grant = grants.get(points.team)
        if points.earned <= 0:
            if grant is not None:
                session.delete(grant)
                kpi = _kpi(task)
                kpi.pop("grant_id", None)
                task.kpi = kpi
                changed = True
            continue
        if grant is not None:
            if grant.points != points.earned:
                grant.points = points.earned
                changed = True
            continue
        if container_id is None:
            container_id = bonuses_queries.create_bonus(
                session,
                title=event.name,
                semester_id=event.semester_id,
                given_at=event.start_datetime,
                is_public=False,
                event_id=event.id,
                created_by=member.id if member else None,
            ).id
        try:
            department_id = team_department_id(session, points.team)
        except PipelineConflict:
            # Club structure has no single department for the team: publishing
            # must not fail over it; the next sync grants the points once it does.
            logger.warning("Request %s: no department plays %s; its points wait", request.id, points.team.value)
            continue
        label_en, label_ar = TEAM_LABELS[points.team]
        grant = bonuses_queries.create_bonus_grant(
            session,
            bonus_id=container_id,
            recipient_type=BonusRecipientType.DEPARTMENT,
            points=points.earned,
            label_en=label_en,
            label_ar=label_ar,
        )
        bonuses_queries.set_grant_recipients(session, grant, [department_id], now=clock.now())
        kpi = _kpi(task)
        kpi["grant_id"] = grant.id
        task.kpi = kpi
        changed = True
    session.flush()
    if changed:
        logger.info("Request %s: delivery points synced to event %s", request.id, event.id)
    return changed


def sync_if_published(session: Session, request: EventRequests, member: Members | None) -> bool:
    """``sync_awards`` for a published request; nothing before publish."""
    if request.stage != EventRequestStage.PUBLISHED or request.event_id is None:
        return False
    event = session.get(Events, request.event_id)
    if event is None:
        return False
    return sync_awards(session, request, event, member)
