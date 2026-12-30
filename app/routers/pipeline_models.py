"""Events pipeline API contracts."""

from datetime import date, datetime, time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.DB.schema import (
    BookingExceptionStatus,
    BumpOutcome,
    EventRequestAudience,
    EventRequestLocationScope,
    EventRequestRegistration,
    EventRequestStage,
    EventRequestTaskStatus,
    EventRequestType,
    EventRequestUndatedReason,
    PipelineHistoryAction,
    PipelineNotificationKind,
    PipelineTeam,
)
from app.routers.club_structure_models import UtcDateTime
from app.routers.models import EventDay_model

MemberId = int


class PipelineDepartment(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    ar_name: str
    color: str
    icon: str


class PipelineTeamEntry(BaseModel):
    team: PipelineTeam
    department: PipelineDepartment


class ActingDepartment(PipelineDepartment):
    """A department the caller can act for, and how."""

    is_officer: bool
    teams: list[PipelineTeam]


class PipelineMeResponse(BaseModel):
    member_id: int
    name: str
    is_super_admin: bool
    has_access: bool
    departments: list[ActingDepartment]
    teams: list[PipelineTeamEntry]
    # What the caller does as themselves, through their own roster, as if they
    # were not a super admin. For anyone else these are simply what they can do.
    # A super admin acts for everyone else on their behalf.
    own_department_ids: list[int]
    own_teams: list[PipelineTeam]
    rules: "PipelineRules"


class PipelineRules(BaseModel):
    """The limits the pipeline enforces, for whoever explains them."""

    lockout_days: int
    max_booking_days: int
    hold_hours: int
    hold_warning_hours: int
    return_window_days: int
    fix_hours: int


PipelineMeResponse.model_rebuild()


class CalendarDayRequest(BaseModel):
    id: str
    department: PipelineDepartment
    title: str | None
    stage: EventRequestStage


class BlockedBy(BaseModel):
    member_id: int
    name: str


class CalendarDayResponse(BaseModel):
    date: date
    # locked | banned | open | held | booked | published
    status: str
    # On a banned day: the block that closed it, why, and who closed it.
    reason: str | None = None
    block_id: str | None = None
    blocked_by: BlockedBy | None = None
    blocked_at: UtcDateTime | None = None
    requests: list[CalendarDayRequest] = []


class CalendarResponse(BaseModel):
    today: date
    first_bookable_date: date
    days: list[CalendarDayResponse]


class BanDaysRequest(BaseModel):
    """Close these days as one block. Every block says why."""

    dates: list[date] = Field(min_length=1, max_length=366)
    reason: str = Field(min_length=1, max_length=200)


class EditBlockRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=200)


class BlockResult(BaseModel):
    block_id: str
    count: int


class UnbanDaysRequest(BaseModel):
    dates: list[date] = Field(min_length=1, max_length=366)


class BanResult(BaseModel):
    """How many rows a bulk action changed."""

    count: int


DayMode = Literal["on_site", "online"]


class PickedDays(BaseModel):
    """The days to book: ``dates``, in any order and not necessarily in a row.

    ``start_date`` and ``end_date`` instead mean every day from one to the other. ``dates`` wins.
    """

    dates: list[date] | None = Field(default=None, min_length=1, max_length=366)
    start_date: date | None = None
    end_date: date | None = None

    @model_validator(mode="after")
    def _some_days(self) -> "PickedDays":
        if self.dates is None and (self.start_date is None or self.end_date is None):
            raise ValueError("Send dates, or both start_date and end_date")
        return self


class BookRequest(PickedDays):
    department_id: int = Field(gt=0)
    # A super admin booking over other requests: what happens to each, by request id (``GET /pipeline/overlaps``).
    bumps: dict[str, BumpOutcome] = Field(default_factory=dict)


class RedateRequest(PickedDays):
    bumps: dict[str, BumpOutcome] = Field(default_factory=dict)


class EventDetails(BaseModel):
    """The event itself, filled in once by the requesting team. Everything is optional until submit."""

    title: str | None = Field(default=None, max_length=150)
    description: str | None = Field(default=None, max_length=5000)
    event_type: EventRequestType | None = None
    presenter_name: str | None = Field(default=None, max_length=100)
    # A plain string so a half-typed address still saves with the draft; submit checks it is an email.
    presenter_email: str | None = Field(default=None, max_length=150)
    # One mode per booked day, keyed by the day.
    day_modes: dict[date, DayMode] | None = None
    daily_start_time: time | None = None
    daily_end_time: time | None = None
    is_official: bool | None = None
    location_scope: EventRequestLocationScope | None = None
    audience: EventRequestAudience | None = None
    registration: EventRequestRegistration | None = None
    # 0 saves with the draft like any half-filled field; submit needs at least 1.
    expected_accepted: int | None = Field(default=None, ge=0, le=100000)
    help_needed: str | None = Field(default=None, max_length=5000)
    # The points tier: one of the composite (department, member) action pairs from ``GET /actions``.
    # Sent together; submit reports either missing as ``details.points_tier``.
    department_action_id: int | None = Field(default=None, gt=0)
    member_action_id: int | None = Field(default=None, gt=0)


class UpdateDetailsRequest(EventDetails):
    """Only the fields sent are changed; send ``null`` to clear one."""

    partner_department_ids: list[int] | None = None


class PersonRef(BaseModel):
    member_id: int
    name: str


class TaskState(BaseModel):
    """Where one team's part of a request stands, for a list row."""

    team: PipelineTeam
    status: EventRequestTaskStatus
    opened_at: UtcDateTime | None
    done_at: UtcDateTime | None
    # Who in the team has it, and the day they expect to finish.
    taken_by: PersonRef | None = None
    expected_on: date | None = None


class EventRequestSummary(BaseModel):
    id: str
    department: PipelineDepartment
    stage: EventRequestStage
    title: str | None
    # The days it holds. The first and the last say it all only while the days are in a row.
    dates: list[date] | None
    start_date: date | None
    end_date: date | None
    hold_expires_at: UtcDateTime | None
    undated_reason: EventRequestUndatedReason | None
    requested_at: UtcDateTime
    published_at: UtcDateTime | None
    # Where each team's part stands (briefs not yet sent included), so a list can
    # say whose turn it is without loading every request.
    task_states: list[TaskState]
    # Its event, from submit on, and the poster once Design uploaded one.
    event_id: int | None = None
    poster_url: str | None = None
    daily_start_time: time | None = None
    submitted_at: UtcDateTime | None = None
    return_due_at: UtcDateTime | None = None
    # While the department writes it (draft, returned): the forms it hasn't finished, of
    # "event", "design" and "logistics". Empty: everything is filled in and it can be sent.
    forms_left: list[Literal["event", "design", "logistics"]] = []


class TaskResponse(BaseModel):
    team: PipelineTeam
    status: EventRequestTaskStatus
    brief: dict | None
    brief_version: int | None
    # What the team hands over (app/services/event_deliverables.py). Logistics'
    # confirmation shows prefilled from the request until Logistics saves it.
    deliverable: dict | None
    # What the team still has to hand over before it can finish: "confirm.venue", "poster.poster_url".
    deliverable_missing: list[str]
    # Logistics only: the fields its saved confirmation changes from what was requested
    # ("daily_start_time", "venue", ...). Any makes ``confirm.change_reason`` required.
    confirmation_changes: list[str] = []
    opened_at: UtcDateTime | None
    # Who marked this team's part done, and when.
    done_at: UtcDateTime | None
    done_by: PersonRef | None
    # Who in the team has it, and the day they expect to finish.
    taken_by: PersonRef | None = None
    taken_at: UtcDateTime | None = None
    expected_on: date | None = None
    # Set when an amendment reopens or notifies this team after submit.
    reopened_at: UtcDateTime | None = None
    last_change: dict | None = None
    # Design only: its card on the team's Notion board (app/services/pipeline_notion.py).
    # ``notion_pending`` while a change is still to be written there; the error is shown to super admins.
    notion_url: str | None = None
    notion_pending: bool = False
    notion_error: str | None = None
    # What the team ticks on the request (hospitality, bus, organised, campaign,
    # coverage), for everyone who sees it; points are only in ``EventRequestDetail.kpi``.
    extras: list["TaskExtra"] = []


class TaskExtra(BaseModel):
    """One item the team ticks on the request (app/services/pipeline_kpi.py)."""

    item: str
    done: bool
    done_by: PersonRef | None = None
    done_at: UtcDateTime | None = None
    # Ticked at or after the event: it opens on the event's last day.
    opens_on: date | None = None
    # The last day it can change.
    closes_on: date | None = None


TaskResponse.model_rebuild()


class KpiItem(BaseModel):
    item: str
    points: int
    # required: needed to finish. form: from the team's own form. tick: the team ticks it. on_time: decided at first finish.
    kind: Literal["required", "form", "tick", "on_time"]
    # on: earned. open: can still be earned. waiting: decided later. later: opens on the event's last day.
    # missed: can no longer be earned. na: doesn't apply to this event.
    state: Literal["on", "open", "waiting", "later", "missed", "na"]


class KpiTeam(BaseModel):
    team: PipelineTeam
    earned: int
    max: int
    items: list[KpiItem]


class RequestKpi(BaseModel):
    """Each team's delivery points on the request. Only for ``kpi.view`` holders."""

    teams: list[KpiTeam]
    # The day after which nothing changes; null while the request has no dates.
    locks_on: date | None
    # The points count in the department totals once the event is published.
    counted: bool


class TickRequest(BaseModel):
    done: bool


class PenaltyResponse(BaseModel):
    late_days: int
    points: int
    applied: bool


class RequestActions(BaseModel):
    """What the caller can do to this request right now."""

    can_submit: bool
    can_return: bool
    can_resubmit: bool
    complete: list[PipelineTeam]
    can_publish: bool = False
    # Design uploads or replaces the poster, until the request is published.
    can_upload_poster: bool = False
    # Logistics can have a Meet link made on the club's calendar while it confirms (needs the organizer account set up).
    can_generate_meet: bool = False
    # The requesting department (or a ``pipeline.delete_any`` holder) drops it before publish, then deletes it for good.
    can_cancel: bool = False
    can_delete: bool = False
    # Anyone holding ``pipeline.edit_event_settings`` sets its draft event's own settings.
    can_edit_event: bool = False
    # Malleable pipeline capabilities, each tied to its own catalogue permission.
    can_amend: bool = False
    can_edit_submitted: bool = False
    can_redate: bool = False
    can_override_lockout: bool = False
    can_override_bookings: bool = False
    can_edit_confirmation: bool = False
    can_reopen_tasks: bool = False
    can_edit_published: bool = False
    can_publish_early: bool = False
    # Design hands over or removes the presentation template (until the event's last day).
    can_upload_template: bool = False
    # The teams whose extras (``TaskResponse.extras``) the caller can tick now.
    can_tick: list[PipelineTeam] = []


class RequestEvent(BaseModel):
    """The event the request becomes: a draft from submit on, the same event once published.

    Until publish the pipeline writes every field but the settings at the end
    (``app/services/pipeline_event.py``). Times are wall-clock Riyadh times, as on events.
    """

    id: int
    status: Literal["draft", "published", "cancelled"]
    name: str
    description: str | None
    location_type: str
    location: str
    start_datetime: datetime
    end_datetime: datetime
    days: list[EventDay_model]
    image_url: str | None
    meeting_url: str | None
    is_official: bool
    # The event's own settings, set from the request until it is published.
    level: Literal["beginner", "intermediate", "advanced"]
    meeting_url_visibility: Literal["public", "accepted", "hidden"]
    # Whether the event takes registrations at all (the request's registration is not "none").
    takes_registrations: bool
    public_url: str | None = None


class EventSettingsRequest(BaseModel):
    """Any of the draft event's own settings; only the fields sent change."""

    level: Literal["beginner", "intermediate", "advanced"] | None = None
    meeting_url_visibility: Literal["public", "accepted", "hidden"] | None = None


class PublishRequest(BaseModel):
    """How to publish. Optional: without a body (shipped app builds), registration opens with the event."""

    open_registration: bool = True


TeamAction = Literal["reopen", "notify", "none"]


class AmendRequest(UpdateDetailsRequest):
    """Amend any subset of a submitted or published request's facts in one atomic step."""

    # The days to move to. ``start_date``/``end_date`` instead keep the days' pattern when both move together.
    dates: list[date] | None = Field(default=None, min_length=1, max_length=366)
    start_date: date | None = None
    end_date: date | None = None
    bumps: dict[str, BumpOutcome] = Field(default_factory=dict)
    venue: str | None = Field(default=None, max_length=200)
    room: str | None = Field(default=None, max_length=100)
    meet_link: str | None = Field(default=None, max_length=500)
    meet_event_id: str | None = Field(default=None, max_length=200)
    level: Literal["beginner", "intermediate", "advanced"] | None = None
    meeting_url_visibility: Literal["public", "accepted", "hidden"] | None = None
    team_actions: dict[PipelineTeam, TeamAction] | None = None
    reason: str | None = Field(default=None, max_length=1000)


class ReopenTaskRequest(BaseModel):
    """Reopen a finished team's task with a reason."""

    reason: str = Field(min_length=1, max_length=1000)


class HistoryItem(BaseModel):
    """One step in a request's history (app/services/pipeline_history.py)."""

    action: PipelineHistoryAction
    at: UtcDateTime
    # Null for what the sweep did on its own.
    actor: PersonRef | None
    details: dict | None


class TakeTaskRequest(BaseModel):
    expected_on: date | None = None


class AskExceptionRequest(PickedDays):
    """Ask for days the department can't book itself."""

    department_id: int = Field(gt=0)
    reason: str = Field(min_length=1, max_length=1000)


class AnswerExceptionRequest(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=1000)


class BookingExceptionResponse(BaseModel):
    id: str
    department: PipelineDepartment
    dates: list[date]
    start_date: date
    end_date: date
    reason: str
    status: BookingExceptionStatus
    requested_by: PersonRef
    requested_at: UtcDateTime
    answered_by: PersonRef | None
    answered_at: UtcDateTime | None
    answer: str | None
    # The draft approval booked, until it is deleted.
    request_id: str | None
    can_answer: bool
    can_withdraw: bool


class EventRequestDetail(EventRequestSummary):
    # Who did each step, and when. Each task says who marked its part done.
    requested_by: PersonRef
    submitted_by: PersonRef | None
    returned_by: PersonRef | None
    published_by: PersonRef | None
    cancelled_at: UtcDateTime | None = None
    cancelled_by: PersonRef | None = None
    details: EventDetails
    partners: list[PipelineDepartment]
    # Worked out from the dates and times: Sun-Thu, 08:00-15:00.
    within_official_hours: bool | None
    updated_at: UtcDateTime
    # Public Website URL for the event once created at submit (Row 3 / GDG-49).
    event_url: str | None = None
    # The event, from submit on (``event_id`` is set then too); null before the first submit.
    event: RequestEvent | None = None
    can_edit: bool
    tasks: list[TaskResponse]
    # What submit still needs: "details.title", "design.idea", "logistics.venue", ...
    missing: list[str]
    returned_at: UtcDateTime | None
    return_count: int
    return_notes: str | None
    # Until when Design can return it: two days after it was submitted.
    return_deadline: UtcDateTime | None
    penalty: PenaltyResponse | None
    actions: RequestActions
    # Everything that happened to the request, oldest first.
    history: list[HistoryItem]
    now: UtcDateTime
    # Delivery points (GDG-59); null unless the caller holds ``kpi.view``.
    kpi: RequestKpi | None = None


class PaginatedEventRequests(BaseModel):
    items: list[EventRequestSummary]
    total: int
    page: int
    page_size: int
    total_pages: int


class SaveBriefRequest(BaseModel):
    """A draft brief, saved as it is. Its fields are the team's form (app/services/event_briefs.py)."""

    brief: dict


class NotificationRequest(BaseModel):
    id: str
    title: str | None
    stage: EventRequestStage


class NotificationItem(BaseModel):
    id: str
    kind: PipelineNotificationKind
    department: PipelineDepartment
    request: NotificationRequest
    payload: dict | None
    created_at: UtcDateTime
    read: bool


class PaginatedNotifications(BaseModel):
    items: list[NotificationItem]
    total: int
    unread: int
    page: int
    page_size: int
    total_pages: int


class SweepResponse(BaseModel):
    ran: bool
    expired_holds: int = 0
    holds_warned: int = 0
    penalties_grown: int = 0
    draft_events_made: int = 0
    notion_synced: int = 0
    calendar_synced: int = 0


class ReturnRequest(BaseModel):
    notes: str = Field(min_length=1, max_length=5000)


class InboxItem(BaseModel):
    request: EventRequestSummary
    team: PipelineTeam
    status: EventRequestTaskStatus
    opened_at: UtcDateTime | None


class SaveDeliverableRequest(BaseModel):
    """A draft of what the team hands over, saved as it is. Its fields are the team's form (app/services/event_deliverables.py)."""

    deliverable: dict


class OverlapEntry(BaseModel):
    request: EventRequestSummary
    # Who its department's email goes to: every current member with an email.
    recipients: list[PersonRef]


class OverlapResponse(BaseModel):
    """What booking these days would bump. A published event cannot be bumped: the booking is refused."""

    requests: list[OverlapEntry]
