from app.member_names import default_public_name
from typing import Optional, TYPE_CHECKING
import datetime
import enum
import uuid

from sqlalchemy import (
    CheckConstraint,
    Column,
    Computed,
    Date,
    DateTime,
    Enum,
    ForeignKeyConstraint,
    FetchedValue,
    Index,
    Integer,
    JSON,
    String,
    Time,
    UniqueConstraint,
    Table,
    Text,
    func,
    select,
    text,
)
from sqlalchemy.dialects.mysql import (
    BIGINT,
    CHAR,
    DATETIME,
    INTEGER,
    LONGTEXT,
    MEDIUMTEXT,
    SMALLINT,
    TEXT,
    TINYINT,
    VARCHAR,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from app.DB.ids import new_id


class Base(DeclarativeBase):
    pass


class DateList(TypeDecorator):
    """Dates in order, each once, kept as ``["2027-02-07", "2027-02-09"]``. No dates is NULL.

    Assign a new list to change it: an edit in place is not noticed.
    """

    impl = JSON(none_as_null=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return [day.isoformat() for day in sorted(set(value))] if value else None

    def process_result_value(self, value, dialect):
        return [datetime.date.fromisoformat(day) for day in value] if value else None


# IMPORTANT: For any relationship where the FK has ON DELETE CASCADE in the database,
# add passive_deletes=True to let the database handle cascades. Without this,
# SQLAlchemy may try to NULL out FK columns before delete, causing IntegrityErrors.

"""
============= Data Model Breakdown =============
this DB has 2 main functions
1. Track points for departments and members
2. allow members to sign up for events and allow department admins to recive submissions and manage acceptance for their events
# How attendance and points work:
    an event has days (event_days), a member attends a day (attendances), and the event says what one day pays (event_points)
    a member's points for an event = the days they attended x what a day pays an attendee
    a department's points for an event = the event's days x what a day pays the department (events.department_id)
    nothing stores those totals: change the days, the attendance or the price and the points follow
    event_points keeps its own copy of the action's points, taken when it is set (GDG-25),
    so changing an action's points later only affects new events, never past ones
    points that are not about attendance are bonuses (bonuses, bonus_grants, bonus_grant_recipients)
# How events and submissions work:
    we have an events table that has all the details about the event.
    the main way members can sign up for an event is using a form
    a form can be of multiple types (none, registration, google)
        - 'none' means this event requires no signup and is open for all members to attend (in the UI there is no singup button)
        - 'registration' means that member need to 'signup' for the event (in the UI there is a signup button, on_click this creates a 'submission' with type 'registration' and is_accepted = 0, then the department admin can accept or reject this submission)
        - 'google' means that the members need to fill a google form (in the UI after users click signup their submission is set to 'partial' and then they get redirected to a google form, once they fill it google sends a POST to our webhook endpoint with the submission details and then we update the submission to 'google')
    a submission represents a member's attempt to sign up for an event, it has a type (registration, partial, google)
    a submission is created when a member clicks the signup button for an event, the submission type is based on the form type
"""


class ActionsActionType(str, enum.Enum):
    COMPOSITE = "composite"
    DEPARTMENT = "department"
    MEMBER = "member"
    BONUS = "bonus"


class DepartmentsType(str, enum.Enum):
    ADMINISTRATIVE = "administrative"
    PRACTICAL = "practical"


class EventsLocationType(str, enum.Enum):
    ONLINE = "online"
    ON_SITE = "on-site"


class BonusRecipientType(str, enum.Enum):
    MEMBER = "member"
    DEPARTMENT = "department"


class EventsContentLinkKind(str, enum.Enum):
    SLIDES = "slides"
    RECORDING = "recording"
    OTHER = "other"
    REPORT = "report"
    PHOTO = "photo"


class EventsStatus(str, enum.Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    CANCELLED = "cancelled"


class EventsLevel(str, enum.Enum):
    BEGINNER = "beginner"
    INTERMEDIATE = "intermediate"
    ADVANCED = "advanced"


class EventsMeetingUrlVisibility(str, enum.Enum):
    PUBLIC = "public"
    ACCEPTED = "accepted"
    HIDDEN = "hidden"


class FormType(str, enum.Enum):
    NONE = "none"
    REGISTRATION = "registration"
    GOOGLE = "google"


class FormRegistrationStatus(str, enum.Enum):
    NOT_OPEN = "not_open"
    OPEN = "open"
    CLOSED = "closed"


class MembersGender(str, enum.Enum):
    MALE = "Male"
    FEMALE = "Female"


class MemberProfilesNameLanguage(str, enum.Enum):
    AR = "ar"
    EN = "en"


class SubmissionsSubmissionType(str, enum.Enum):
    NONE = "none"
    REGISTRATION = "registration"
    PARTIAL = "partial"
    GOOGLE = "google"


class EmailJobsStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


class EmailJobsType(str, enum.Enum):
    EVENT_CERTIFICATE = "event-certificate"
    MANUAL_CERTIFICATE = "manual-certificate"
    CUSTOM_EMAIL = "custom-email"
    DIRECT_EMAIL = "direct-email"
    BLAST = "blast"
    ACCEPTANCE = "acceptance"
    TEAM_NOTIFICATION = "team-notification"


class FormsSubmissionsFormType(str, enum.Enum):
    NONE = "none"
    REGISTRATION = "registration"
    GOOGLE = "google"


class FormSyncJobsStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


class FormsSubmissionsSubmissionType(str, enum.Enum):
    NONE = "none"
    REGISTRATION = "registration"
    PARTIAL = "partial"
    GOOGLE = "google"


class FormsSubmissionsGender(str, enum.Enum):
    MALE = "Male"
    FEMALE = "Female"


class OpenEventsFormType(str, enum.Enum):
    NONE = "none"
    REGISTRATION = "registration"
    GOOGLE = "google"


class OpenEventsLocationType(str, enum.Enum):
    ONLINE = "online"
    ON_SITE = "on-site"


class EmailLogsFromAddress(str, enum.Enum):
    INFO_KERNELTICS = "info@kerneltics.com"
    GDG_QASSIM = "gdg.qu1@gmail.com"


class EmailProvider(str, enum.Enum):
    GOOGLE = "google"
    SES = "ses"


class EmailLogsEmailType(str, enum.Enum):
    EVENT_CERTIFICATE = "event-certificate"
    MANUAL_CERTIFICATE = "manual-certificate"
    EVENT_ANNOUNCEMENT = "event_announcement"
    ACCEPTANCE = "acceptance"
    BLAST = "blast"
    DIRECT = "direct"
    TEAM_NOTIFICATION = "team-notification"


class OpenEventsStatus(str, enum.Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    CANCELLED = "cancelled"


class SemesterTerm(str, enum.Enum):
    FIRST = "first"
    SECOND = "second"
    SUMMER = "summer"


# Every UUID column shares one charset/collation: MySQL foreign keys need both
# sides to match, and tables here do not share a default charset.
UUID_CHAR = CHAR(36, charset="ascii", collation="ascii_bin")


class Actions(Base):
    __tablename__ = "actions"

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    action_name: Mapped[str] = mapped_column(
        VARCHAR(60, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False
    )
    points: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    action_type: Mapped[ActionsActionType] = mapped_column(
        Enum(ActionsActionType, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    ar_action_name: Mapped[str] = mapped_column(
        VARCHAR(100, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False
    )
    order: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("'99'"))
    is_hidden: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'0'"))


class EventRecommendations(Base):
    """Event-scoped admin recommendation of an applicant (GDG-41)."""

    __tablename__ = "event_recommendations"
    __table_args__ = (
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_event_recommendations_event", ondelete="CASCADE"),
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_event_recommendations_member", ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["recommended_by"], ["members.id"], name="fk_event_recommendations_recommended_by", ondelete="CASCADE"
        ),
        UniqueConstraint(
            "event_id", "member_id", "recommended_by", name="uq_event_recommendations_event_member_recommender"
        ),
        Index("ix_event_recommendations_event_member", "event_id", "member_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    event_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    recommended_by: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    note: Mapped[Optional[str]] = mapped_column(String(300))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


class CompositeActions(Base):
    """Points tiers: paired (department action, member action) rows offered by GET /actions and the events pipeline."""

    __tablename__ = "composite_actions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["department_action_id"], ["actions.id"], name="fk_composite_actions_department_action", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["member_action_id"], ["actions.id"], name="fk_composite_actions_member_action", ondelete="RESTRICT"
        ),
    )

    department_action_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    member_action_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    order: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("'0'"))

    department_action: Mapped["Actions"] = relationship("Actions", foreign_keys=[department_action_id])
    member_action: Mapped["Actions"] = relationship("Actions", foreign_keys=[member_action_id])


class Departments(Base):
    __tablename__ = "departments"
    __table_args__ = (Index("uq_departments_club_leadership", "club_leadership_key", unique=True),)

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    type: Mapped[DepartmentsType] = mapped_column(
        Enum(DepartmentsType, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    ar_name: Mapped[str] = mapped_column(
        VARCHAR(100, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False
    )
    active: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'1'"))
    color: Mapped[str] = mapped_column(String(7), nullable=False, server_default=text("'#4285f4'"))
    icon: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'users'"))
    # Left out of the department ranking when 0 (the Board, Leadership).
    show_in_leaderboard: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'1'"))
    # The department whose leaders are the club's presidents. At most one:
    # the generated key is NULL on every other row, and it is unique.
    is_club_leadership: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'0'"))
    club_leadership_key: Mapped[Optional[int]] = mapped_column(
        TINYINT(unsigned=True), Computed("CASE WHEN is_club_leadership = 1 THEN 1 END", persisted=True)
    )
    # The creation date of departments that predate this feature is unknown.
    created_at: Mapped[Optional[datetime.datetime]] = mapped_column(
        DateTime, nullable=True, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )


class ClubRoles(Base):
    """A role someone can hold in a department for a semester: member, vp or leader.

    Rows, not an enum, so a department-specific role later is a new row.
    ``max_holders`` is the default seat limit per department per semester
    (NULL = unlimited); ``DepartmentRoleLimits`` overrides it for one department.
    """

    __tablename__ = "club_roles"
    __table_args__ = (Index("uq_club_roles_key", "key", unique=True),)

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=lambda: str(uuid.uuid4()))
    key: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    ar_name: Mapped[str] = mapped_column(String(100), nullable=False)
    max_holders: Mapped[Optional[int]] = mapped_column(TINYINT(unsigned=True))
    sort_order: Mapped[int] = mapped_column(TINYINT(unsigned=True), nullable=False)


class DepartmentRoleLimits(Base):
    """A department's own seat limit for a role, e.g. Leadership allows two leaders."""

    __tablename__ = "department_role_limits"
    __table_args__ = (
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_department_role_limits_department", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["role_id"], ["club_roles.id"], name="fk_department_role_limits_role", ondelete="CASCADE"),
    )

    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    role_id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True)
    max_holders: Mapped[Optional[int]] = mapped_column(TINYINT(unsigned=True))


class SemesterDepartments(Base):
    """A department that existed in a semester, with the name it had then (NULL = its current name)."""

    __tablename__ = "semester_departments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["semester_id"], ["semesters.id"], name="fk_semester_departments_semester", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_semester_departments_department", ondelete="RESTRICT"
        ),
    )

    semester_id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True)
    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    name: Mapped[Optional[str]] = mapped_column(String(50))
    ar_name: Mapped[Optional[str]] = mapped_column(VARCHAR(100, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))

    department: Mapped["Departments"] = relationship("Departments")


class ClubMemberships(Base):
    """One role one person holds in one department for one semester.

    A leader or VP also has a ``member`` row in the same department; the
    service keeps the two in step. Seat limits are checked by the service
    under a lock on the ``semester_departments`` row.
    """

    __tablename__ = "club_memberships"
    __table_args__ = (
        ForeignKeyConstraint(
            ["semester_id", "department_id"],
            ["semester_departments.semester_id", "semester_departments.department_id"],
            name="fk_club_memberships_semester_department",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_club_memberships_member", ondelete="RESTRICT"),
        ForeignKeyConstraint(["role_id"], ["club_roles.id"], name="fk_club_memberships_role", ondelete="RESTRICT"),
        Index("uq_club_memberships_member_role", "semester_id", "department_id", "member_id", "role_id", unique=True),
        Index("ix_club_memberships_member", "member_id", "semester_id"),
        Index("ix_club_memberships_role", "semester_id", "department_id", "role_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=lambda: str(uuid.uuid4()))
    semester_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    role_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    # Clerk subject IDs are available even when an admin has no members row.
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, server_default=text("CURRENT_TIMESTAMP(6)")
    )

    member: Mapped["Members"] = relationship("Members")
    role: Mapped["ClubRoles"] = relationship("ClubRoles")


class ClubMembershipAction(str, enum.Enum):
    ADDED = "added"
    REMOVED = "removed"


class ClubMembershipChanges(Base):
    """Append-only: who added or removed which role, when."""

    __tablename__ = "club_membership_changes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["semester_id"], ["semesters.id"], name="fk_club_membership_changes_semester", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_club_membership_changes_department", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["member_id"], ["members.id"], name="fk_club_membership_changes_member", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["role_id"], ["club_roles.id"], name="fk_club_membership_changes_role", ondelete="RESTRICT"
        ),
        Index("ix_club_membership_changes_scope", "semester_id", "department_id", "created_at"),
        Index("ix_club_membership_changes_member", "member_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=lambda: str(uuid.uuid4()))
    semester_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    role_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    action: Mapped[ClubMembershipAction] = mapped_column(
        Enum(ClubMembershipAction, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    actor: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DATETIME(fsp=6), nullable=False, server_default=text("CURRENT_TIMESTAMP(6)")
    )

    member: Mapped["Members"] = relationship("Members")
    role: Mapped["ClubRoles"] = relationship("ClubRoles")
    department: Mapped["Departments"] = relationship("Departments")


class Events(Base):
    __tablename__ = "events"
    __table_args__ = (
        ForeignKeyConstraint(["semester_id"], ["semesters.id"], ondelete="RESTRICT", name="fk_events_semester"),
        ForeignKeyConstraint(
            ["responsible_member_id"], ["members.id"], ondelete="SET NULL", name="fk_events_responsible_member"
        ),
        ForeignKeyConstraint(["created_by"], ["members.id"], ondelete="SET NULL", name="fk_events_created_by"),
        Index("event_name", "name"),
        Index("events_id_IDX", "id", "name"),
        ForeignKeyConstraint(["department_id"], ["departments.id"], ondelete="RESTRICT", name="fk_events_department"),
        Index("ix_events_semester", "semester_id"),
        Index("fk_events_department", "department_id"),
        Index("fk_events_responsible_member", "responsible_member_id"),
        Index("fk_events_created_by", "created_by"),
    )

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    name: Mapped[str] = mapped_column(VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False)
    location_type: Mapped[EventsLocationType] = mapped_column(
        Enum(EventsLocationType, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    location: Mapped[str] = mapped_column(
        VARCHAR(100, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False
    )
    status: Mapped[EventsStatus] = mapped_column(
        Enum(EventsStatus, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    # How much prior knowledge the event assumes. Shown on the member app's event cards.
    level: Mapped[EventsLevel] = mapped_column(
        Enum(EventsLevel, values_callable=lambda cls: [member.value for member in cls]),
        nullable=False,
        server_default=text("'beginner'"),
    )
    description: Mapped[Optional[str]] = mapped_column(TEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    image_url: Mapped[Optional[str]] = mapped_column(VARCHAR(500, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    # Join link for remote events. Owned by PUT /events/{id}/meeting-url, not by the
    # full-event update, so editing an event cannot silently drop it.
    meeting_url: Mapped[Optional[str]] = mapped_column(VARCHAR(500, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    meeting_url_visibility: Mapped[EventsMeetingUrlVisibility] = mapped_column(
        Enum(EventsMeetingUrlVisibility, values_callable=lambda cls: [member.value for member in cls]),
        nullable=False,
        server_default=text("'public'"),
    )
    is_official: Mapped[Optional[int]] = mapped_column(TINYINT(1), server_default=text("'0'"))
    # The semester the event counts toward. Set from the end date when the event
    # is saved (app/semesters.py), and never moved by editing a semester's dates.
    semester_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    published_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    cancelled_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    # The department that runs the event and earns its department points. Null on
    # events from before departments were recorded.
    department_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    # Who answers for the event: the member who requested it in the pipeline, or
    # whoever created it directly. Null on events made before this was recorded.
    responsible_member_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    # Who actually created the row: the POST /events/ caller, or whoever published
    # the pipeline request. Often not the responsible member.
    created_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))

    semester: Mapped["Semesters"] = relationship("Semesters")
    responsible_member: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[responsible_member_id])
    creator: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[created_by])
    forms: Mapped[list["Forms"]] = relationship("Forms", back_populates="event", passive_deletes=True)
    department: Mapped[Optional["Departments"]] = relationship("Departments")
    # When the event is: always at least one, in order. Change them through
    # app/DB/event_days.py. Loaded with every event (one query per batch),
    # because its start and end come from them.
    days: Mapped[list["EventDays"]] = relationship(
        "EventDays",
        back_populates="event",
        order_by="EventDays.starts_at",
        lazy="selectin",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    points: Mapped[list["EventPoints"]] = relationship(
        "EventPoints", back_populates="event", cascade="all, delete-orphan", passive_deletes=True
    )
    bonuses: Mapped[list["Bonuses"]] = relationship("Bonuses", back_populates="event", passive_deletes=True)
    email_logs: Mapped[list["EmailLogs"]] = relationship("EmailLogs", back_populates="event", passive_deletes=True)

    @hybrid_property
    def start_datetime(self) -> datetime.datetime:
        """The first day's start. Calculated: the days say when an event is."""
        return min(day.starts_at for day in self.days)

    @start_datetime.inplace.expression
    @classmethod
    def _start_datetime_sql(cls):
        return (
            select(func.min(EventDays.starts_at))
            .where(EventDays.event_id == cls.id)
            .correlate_except(EventDays)
            .scalar_subquery()
        )

    @hybrid_property
    def end_datetime(self) -> datetime.datetime:
        """The last day's end. Calculated, as ``start_datetime``."""
        return max(day.ends_at for day in self.days)

    @end_datetime.inplace.expression
    @classmethod
    def _end_datetime_sql(cls):
        return (
            select(func.max(EventDays.ends_at))
            .where(EventDays.event_id == cls.id)
            .correlate_except(EventDays)
            .scalar_subquery()
        )

    if TYPE_CHECKING:
        # Transient: set in app/DB/events.py (one grouped query per response) right
        # before the row is serialized - the published rows of the
        # leaderboard-serving payloads, never the full admin set on an event row.
        content_links: list["EventContentLinks"]
        phase: str
        form_id: Optional[int]
        form_type: Optional["FormType"]
        registration_status: Optional["FormRegistrationStatus"]
        effective_registration_status: str
        is_registration_open: bool
        google_responders_url: Optional[str]
        department_name: Optional[str]
        department_ar_name: Optional[str]
        attendance_count: int


class EventDays(Base):
    """One day of an event: when it starts and ends (Riyadh wall clock). Attendance points here.

    ``date`` is the day's name: the date it starts, also when it runs past
    midnight. An event has at most one day on a date, and its days need not be
    one after another (Sunday and Wednesday).
    """

    __tablename__ = "event_days"
    __table_args__ = (
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_event_days_event", ondelete="CASCADE"),
        UniqueConstraint("event_id", "date", name="uq_event_days_event_date"),
        CheckConstraint("ends_at >= starts_at", name="ck_event_days_ends_after_start"),
        Index("ix_event_days_starts_at", "starts_at"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    event_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    starts_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    ends_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    date: Mapped[datetime.date] = mapped_column(
        Date, Computed("CAST(starts_at AS DATE)", persisted=True), nullable=False
    )

    event: Mapped["Events"] = relationship("Events", back_populates="days")


class EventPointsRecipient(str, enum.Enum):
    ATTENDEE = "attendee"
    DEPARTMENT = "department"


class EventPoints(Base):
    """What one day of an event pays: each attendee, and the department that runs it.

    A price, never a payment: points are calculated from it (app/DB/points.py).
    ``base_points`` is the action's points when the action was chosen (GDG-25),
    so editing an action never changes what past events were worth.
    ``adjustment`` is the event's own bonus (positive) or discount (negative).
    """

    __tablename__ = "event_points"
    __table_args__ = (
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_event_points_event", ondelete="CASCADE"),
        ForeignKeyConstraint(["action_id"], ["actions.id"], name="fk_event_points_action", ondelete="RESTRICT"),
        Index("fk_event_points_action", "action_id"),
    )

    event_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True, autoincrement=False)
    recipient: Mapped[EventPointsRecipient] = mapped_column(
        Enum(EventPointsRecipient, values_callable=lambda cls: [member.value for member in cls]), primary_key=True
    )
    action_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    base_points: Mapped[int] = mapped_column(INTEGER, nullable=False)
    adjustment: Mapped[int] = mapped_column(INTEGER, nullable=False, server_default=text("'0'"))

    event: Mapped["Events"] = relationship("Events", back_populates="points")
    action: Mapped["Actions"] = relationship("Actions")

    @hybrid_property
    def total(self) -> int:
        """What one day pays."""
        return self.base_points + self.adjustment


class AttendanceMethod(str, enum.Enum):
    QR = "qr"
    CARD = "card"
    MANUAL = "manual"
    IMPORT = "import"


class Attendances(Base):
    """A member attended a day of an event. Once per member per day.

    A day with attendance cannot be deleted (RESTRICT): deleting the whole event
    removes its attendance first (app/DB/events.py). Who removed attendance, and
    when, is in ``event_history``.
    """

    __tablename__ = "attendances"
    __table_args__ = (
        ForeignKeyConstraint(["event_day_id"], ["event_days.id"], name="fk_attendances_event_day", ondelete="RESTRICT"),
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_attendances_member"),
        ForeignKeyConstraint(["recorded_by"], ["members.id"], name="fk_attendances_recorded_by", ondelete="SET NULL"),
        UniqueConstraint("event_day_id", "member_id", name="uq_attendances_day_member"),
        Index("fk_attendances_member", "member_id"),
        Index("fk_attendances_recorded_by", "recorded_by"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    event_day_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    # Null on attendance from before this was recorded: nobody knows.
    method: Mapped[Optional[AttendanceMethod]] = mapped_column(
        Enum(AttendanceMethod, values_callable=lambda cls: [member.value for member in cls])
    )
    # When it was written down (the process clock), which can be long after the
    # day itself. Null when only the day is known.
    recorded_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    # The staff member who recorded it. Null for a member's own QR check-in.
    recorded_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))

    day: Mapped["EventDays"] = relationship("EventDays")
    member: Mapped["Members"] = relationship("Members", foreign_keys=[member_id])
    recorder: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[recorded_by])


class Members(Base):
    __tablename__ = "members"
    __table_args__ = (
        Index("uni_id", "uni_id", unique=True),
        Index("ix_members_clerk_user_id", "clerk_user_id", unique=True),
        Index("ix_members_email", "email", unique=True),
    )

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    public_name: Mapped[str] = mapped_column(
        VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False, default=default_public_name
    )
    uni_id: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    clerk_user_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    gender: Mapped[MembersGender] = mapped_column(
        Enum(MembersGender, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    uni_level: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    uni_college: Mapped[Optional[str]] = mapped_column(
        VARCHAR(100, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    is_authenticated: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'0'"))
    email: Mapped[Optional[str]] = mapped_column(String(100))
    phone_number: Mapped[Optional[str]] = mapped_column(String(20))
    # Set when the member deleted their account (DELETE /members/me). The row
    # stays, anonymized, because points, attendance and the club's records
    # point at it; every list of members leaves it out.
    deleted_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)

    profile: Mapped[Optional["MemberProfiles"]] = relationship(
        "MemberProfiles", back_populates="member", uselist=False, passive_deletes=True
    )
    submissions: Mapped[list["Submissions"]] = relationship(
        "Submissions", back_populates="member", passive_deletes=True
    )
    email_logs: Mapped[list["EmailLogs"]] = relationship(
        "EmailLogs", back_populates="member", passive_deletes=True, foreign_keys="EmailLogs.member_id"
    )


class Forms(Base):
    __tablename__ = "forms"
    __table_args__ = (
        ForeignKeyConstraint(["event_id"], ["events.id"], ondelete="CASCADE", onupdate="CASCADE", name="forms_ibfk_1"),
        Index("forms_unique_event_id", "event_id", unique=True),
    )

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    event_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    form_type: Mapped[FormType] = mapped_column(
        Enum(FormType, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    google_form_id: Mapped[Optional[str]] = mapped_column(
        VARCHAR(100, charset="utf8mb4", collation="utf8mb4_0900_ai_ci")
    )
    google_watch_id: Mapped[Optional[str]] = mapped_column(String(100))
    google_responders_url: Mapped[Optional[str]] = mapped_column(
        VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci")
    )
    admin_google_email: Mapped[Optional[str]] = mapped_column(
        VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci")
    )
    registration_status: Mapped[FormRegistrationStatus] = mapped_column(
        Enum(FormRegistrationStatus, values_callable=lambda cls: [member.value for member in cls]),
        nullable=False,
        server_default=text("'not_open'"),
    )

    event: Mapped["Events"] = relationship("Events", back_populates="forms")
    submissions: Mapped[list["Submissions"]] = relationship("Submissions", back_populates="form", passive_deletes=True)
    access_grants: Mapped[list["FormAccessGrants"]] = relationship(
        "FormAccessGrants", back_populates="form", passive_deletes=True
    )

    if TYPE_CHECKING:
        effective_registration_status: str
        is_registration_open: bool

    @property
    def granted_emails(self) -> list[str]:
        """Every Google email actually granted Drive access to this form - not just
        the last one, since admin_google_email only ever remembers the most recent
        grant and silently "forgets" earlier ones when a second admin requests
        access. See docs/GOOGLE_FORMS.md."""
        return [grant.google_email for grant in self.access_grants]


class FormAccessGrants(Base):
    __tablename__ = "form_access_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["form_id"], ["forms.id"], ondelete="CASCADE", onupdate="CASCADE", name="form_access_grants_ibfk_1"
        ),
        Index("form_access_grants_unique_form_email", "form_id", "google_email", unique=True),
    )

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    form_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    google_email: Mapped[str] = mapped_column(
        VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False
    )
    granted_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    form: Mapped["Forms"] = relationship("Forms", back_populates="access_grants")


class MemberProfiles(Base):
    __tablename__ = "member_profiles"
    __table_args__ = (
        ForeignKeyConstraint(
            ["member_id"], ["members.id"], ondelete="CASCADE", onupdate="CASCADE", name="fk_member_profiles_member"
        ),
        Index("idx_member_profiles_member_id", "member_id", unique=True),
        Index("idx_member_profiles_uuid", "uuid", unique=True),
    )

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True, autoincrement=True)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, unique=True)
    # No index=True here: combined with unique=True SQLAlchemy would emit a single
    # index named ix_member_profiles_uuid, but the DB has a uq_ unique constraint
    # plus the explicit idx_ index declared in __table_args__ above.
    uuid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    custom_name: Mapped[Optional[str]] = mapped_column(VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    theme_id: Mapped[str] = mapped_column(String(50), nullable=False, server_default=text("'gdg-blue'"))
    name_language: Mapped[MemberProfilesNameLanguage] = mapped_column(
        Enum(MemberProfilesNameLanguage, values_callable=lambda cls: [member.value for member in cls]),
        nullable=False,
        server_default=text("'ar'"),
    )
    user_status: Mapped[Optional[str]] = mapped_column(String(50))
    education_level: Mapped[Optional[str]] = mapped_column(String(50))
    institution: Mapped[Optional[str]] = mapped_column(VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    major: Mapped[Optional[str]] = mapped_column(VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    study_year_or_level: Mapped[Optional[str]] = mapped_column(
        VARCHAR(100, charset="utf8mb4", collation="utf8mb4_0900_ai_ci")
    )
    bio: Mapped[Optional[str]] = mapped_column(TEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    social_links: Mapped[Optional[list]] = mapped_column(JSON)  # a list of {platform, url} objects, not a dict
    visibility: Mapped[Optional[dict]] = mapped_column(JSON)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )
    # The Apple Wallet pass's web service (app/services/wallet_updates.py), naive UTC.
    # When one of the member's cards first registered for updates: the welcome, sent once ever.
    pass_welcomed_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    # The pass's update tag: the last time its content changed for Wallet to fetch. Whole seconds.
    pass_updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)

    member: Mapped["Members"] = relationship("Members", back_populates="profile")


class WalletPassRegistrations(Base):
    """A device that holds a member's Apple Wallet pass and asked to hear when it changes.

    Wallet registers each pass it holds (``POST /wallet/apple/v1/devices/...``)
    and unregisters it when the pass is removed. One row per device and serial
    number: the serial is the member's card (``GDGQ-`` + the first 8 characters
    of ``member_profiles.uuid``), and ``member_id`` is the member whose pass
    token the device presented, so two members whose serials collide never
    share a row. ``push_due_at`` is set while a pass update push is owed to the
    device (``app/services/wallet_push.py``).
    """

    __tablename__ = "wallet_pass_registrations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["member_id"], ["members.id"], name="fk_wallet_pass_registrations_member", ondelete="CASCADE"
        ),
        Index("uq_wallet_pass_registrations_device_serial", "device_library_id", "serial_number", unique=True),
        Index("ix_wallet_pass_registrations_member", "member_id", "updated_at"),
        Index("ix_wallet_pass_registrations_push_due", "push_due_at"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    # Wallet's id for the device's pass library; it also authenticates the list of updated serials. Never logged.
    device_library_id: Mapped[str] = mapped_column(VARCHAR(100, charset="ascii", collation="ascii_bin"), nullable=False)
    serial_number: Mapped[str] = mapped_column(VARCHAR(40, charset="ascii", collation="ascii_bin"), nullable=False)
    # The pass's own APNs token (lowercase hex), for the Pass Type ID topic. Never logged.
    push_token: Mapped[str] = mapped_column(VARCHAR(200, charset="ascii", collation="ascii_bin"), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    # The last registration: Wallet registers again, with a new push token, after a restore.
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    push_due_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    push_attempts: Mapped[int] = mapped_column(SMALLINT(unsigned=True), nullable=False, server_default=text("'0'"))


class Bonuses(Base):
    """A standalone or event-attached points bonus / deduction group.

    Replaces the legacy pattern of creating fake ``events`` rows with
    ``location_type`` of ``none`` or ``hidden``. When ``event_id`` is NULL the
    bonus is standalone; when set, the grants are attached to a real event
    (extra rewards for speakers/winners, or a pipeline late-fix penalty).
    ``is_public = 0`` hides the bonus from public history pages while still
    counting its points toward semester totals.
    """

    __tablename__ = "bonuses"
    __table_args__ = (
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_bonuses_event", ondelete="CASCADE"),
        ForeignKeyConstraint(["semester_id"], ["semesters.id"], name="fk_bonuses_semester", ondelete="RESTRICT"),
        ForeignKeyConstraint(["created_by"], ["members.id"], name="fk_bonuses_created_by", ondelete="SET NULL"),
        Index("uq_bonuses_legacy_id", "legacy_id", unique=True),
        Index("ix_bonuses_semester_given", "semester_id", "given_at"),
        Index("fk_bonuses_event", "event_id"),
        Index("fk_bonuses_created_by", "created_by"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    legacy_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), nullable=False, server_default=FetchedValue())
    legacy_status: Mapped[EventsStatus] = mapped_column(
        Enum(EventsStatus, values_callable=lambda cls: [member.value for member in cls]),
        nullable=False,
        server_default="published",
    )
    legacy_end_datetime: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    title: Mapped[str] = mapped_column(VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False)
    event_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    semester_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    given_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    is_public: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'1'"))
    created_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )

    event: Mapped[Optional["Events"]] = relationship("Events", back_populates="bonuses")
    semester: Mapped["Semesters"] = relationship("Semesters")
    creator: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[created_by])
    grants: Mapped[list["BonusGrants"]] = relationship(
        "BonusGrants",
        back_populates="bonus",
        passive_deletes=True,
        cascade="all, delete-orphan",
        order_by="BonusGrants.id",
    )


class BonusGrants(Base):
    """One signed points grant line inside a ``bonuses`` record.

    ``points`` is a signed integer snapshotted at grant time (positive for a
    bonus, negative for a deduction/penalty). ``source_action_id`` is optional
    origin metadata pointing at the template ``actions`` row; it is never
    joined to compute points.
    """

    __tablename__ = "bonus_grants"
    __table_args__ = (
        ForeignKeyConstraint(["bonus_id"], ["bonuses.id"], name="fk_bonus_grants_bonus", ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["source_action_id"], ["actions.id"], name="fk_bonus_grants_source_action", ondelete="SET NULL"
        ),
        Index("uq_bonus_grants_legacy_id", "legacy_id", unique=True),
        Index("fk_bonus_grants_bonus", "bonus_id"),
        Index("fk_bonus_grants_source_action", "source_action_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    legacy_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), nullable=False, server_default=FetchedValue())
    bonus_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    recipient_type: Mapped[BonusRecipientType] = mapped_column(
        Enum(BonusRecipientType, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    points: Mapped[int] = mapped_column(BIGINT, nullable=False)
    source_action_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    label_en: Mapped[Optional[str]] = mapped_column(VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    label_ar: Mapped[Optional[str]] = mapped_column(VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    bonus: Mapped["Bonuses"] = relationship("Bonuses", back_populates="grants")
    source_action: Mapped[Optional["Actions"]] = relationship("Actions")
    recipients: Mapped[list["BonusGrantRecipients"]] = relationship(
        "BonusGrantRecipients", back_populates="grant", passive_deletes=True, cascade="all, delete-orphan"
    )


class BonusGrantRecipients(Base):
    """One recipient (either a member OR a department, never both) of a ``bonus_grants`` row."""

    __tablename__ = "bonus_grant_recipients"
    __table_args__ = (
        ForeignKeyConstraint(
            ["bonus_grant_id"], ["bonus_grants.id"], name="fk_bonus_grant_recipients_grant", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["member_id"], ["members.id"], name="fk_bonus_grant_recipients_member", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_bonus_grant_recipients_department", ondelete="CASCADE"
        ),
        CheckConstraint("(member_id IS NOT NULL) <> (department_id IS NOT NULL)", name="ck_bonus_grant_recipients_xor"),
        Index("uq_bonus_grant_recipients_grant_member", "bonus_grant_id", "member_id", unique=True),
        Index("uq_bonus_grant_recipients_grant_department", "bonus_grant_id", "department_id", unique=True),
        Index("ix_bonus_grant_recipients_member", "member_id", "bonus_grant_id"),
        Index("ix_bonus_grant_recipients_department", "department_id", "bonus_grant_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    bonus_grant_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    member_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    department_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    given_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    grant: Mapped["BonusGrants"] = relationship("BonusGrants", back_populates="recipients")
    member: Mapped[Optional["Members"]] = relationship("Members")
    department: Mapped[Optional["Departments"]] = relationship("Departments")


class Submissions(Base):
    __tablename__ = "submissions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["form_id"], ["forms.id"], ondelete="CASCADE", onupdate="CASCADE", name="submissions_ibfk_1"
        ),
        ForeignKeyConstraint(
            ["member_id"], ["members.id"], ondelete="CASCADE", onupdate="CASCADE", name="submissions_ibfk_2"
        ),
        Index("from_id_member_id_idx", "form_id", "member_id"),
        Index("submissions_unique", "member_id", "form_id", unique=True),
    )

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    form_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    is_accepted: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'0'"))
    is_invited: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'0'"))
    submitted_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    submission_type: Mapped[SubmissionsSubmissionType] = mapped_column(
        Enum(SubmissionsSubmissionType, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    google_submission_id: Mapped[Optional[str]] = mapped_column(String(100))
    google_submission_value: Mapped[Optional[dict]] = mapped_column(JSON)
    # Set when the member cancels. The row is kept as a record; every reader of
    # "who is registered" skips it (the forms_submissions view does too).
    cancelled_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)

    form: Mapped["Forms"] = relationship("Forms", back_populates="submissions")
    member: Mapped["Members"] = relationship("Members", back_populates="submissions")


class EmailLogs(Base):
    __tablename__ = "email_logs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["member_id"], ["members.id"], ondelete="CASCADE", onupdate="CASCADE", name="fk_email_logs_member"
        ),
        ForeignKeyConstraint(
            ["event_id"], ["events.id"], ondelete="CASCADE", onupdate="CASCADE", name="fk_email_logs_event"
        ),
        ForeignKeyConstraint(
            ["sent_by"], ["members.id"], ondelete="CASCADE", onupdate="CASCADE", name="fk_email_logs_sent_by"
        ),
        ForeignKeyConstraint(["job_id"], ["email_jobs.id"], ondelete="SET NULL", name="fk_email_logs_job"),
        Index("ix_email_logs_job_id", "job_id"),
        Index("fk_email_logs_member", "member_id"),
        Index("fk_email_logs_event", "event_id"),
        Index("fk_email_logs_sent_by", "sent_by"),
    )

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    job_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    member_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    event_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    from_address: Mapped[str] = mapped_column(String(255), nullable=False)
    sent_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    sent_by: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    recipient_count: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    email_type: Mapped[EmailLogsEmailType] = mapped_column(
        Enum(EmailLogsEmailType, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    data: Mapped[Optional[dict]] = mapped_column(JSON)

    member: Mapped[Optional["Members"]] = relationship("Members", back_populates="email_logs", foreign_keys=[member_id])
    event: Mapped[Optional["Events"]] = relationship("Events", back_populates="email_logs")
    sender: Mapped["Members"] = relationship("Members", foreign_keys=[sent_by], passive_deletes=True)


class EmailJobs(Base):
    """One row per background email send.

    These jobs run after the response is sent, so a failure has nowhere to go:
    the caller already has its 200. This table is where a job's outcome lives,
    and what GET /emails/jobs reads.
    """

    __tablename__ = "email_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["created_by"], ["members.id"], ondelete="CASCADE", onupdate="CASCADE", name="fk_email_jobs_created_by"
        ),
        ForeignKeyConstraint(
            ["event_id"], ["events.id"], ondelete="CASCADE", onupdate="CASCADE", name="fk_email_jobs_event"
        ),
        Index("fk_email_jobs_created_by", "created_by"),
        Index("fk_email_jobs_event", "event_id"),
        Index("ix_email_jobs_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    job_type: Mapped[EmailJobsType] = mapped_column(
        Enum(EmailJobsType, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    status: Mapped[EmailJobsStatus] = mapped_column(
        Enum(EmailJobsStatus, values_callable=lambda cls: [member.value for member in cls]),
        nullable=False,
        server_default=text("'queued'"),
    )
    created_by: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    event_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    total: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, server_default=text("'0'"))
    succeeded: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, server_default=text("'0'"))
    failed: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, server_default=text("'0'"))
    error: Mapped[Optional[str]] = mapped_column(TEXT)
    subject: Mapped[Optional[str]] = mapped_column(String(255))
    failures: Mapped[Optional[list[dict[str, str]]]] = mapped_column(JSON)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    started_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    finished_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)

    creator: Mapped["Members"] = relationship("Members", foreign_keys=[created_by], passive_deletes=True)


class FormSyncJobs(Base):
    """One row per Google Forms webhook sync.

    `app.services.form_sync.sync_form_submissions` runs after the webhook's
    response is sent, same as the email jobs above, and used to only surface a
    failure via `logger.exception` - this table gives it the same
    job_tracker.track() treatment `email_jobs` has: a status a caller can
    actually poll. `total` is set once the sync knows how many responses it has
    to match; unlike an email job it cannot know that up front.
    """

    __tablename__ = "form_sync_jobs"
    __table_args__ = (Index("ix_form_sync_jobs_created_at", "created_at"),)

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    google_form_id: Mapped[str] = mapped_column(VARCHAR(64, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    status: Mapped[FormSyncJobsStatus] = mapped_column(
        Enum(FormSyncJobsStatus, values_callable=lambda cls: [member.value for member in cls]),
        nullable=False,
        server_default=text("'queued'"),
    )
    total: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, server_default=text("'0'"))
    succeeded: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, server_default=text("'0'"))
    failed: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, server_default=text("'0'"))
    error: Mapped[Optional[str]] = mapped_column(TEXT)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    started_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    finished_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)


class EmailTemplates(Base):
    __tablename__ = "email_templates"
    __table_args__ = (
        ForeignKeyConstraint(
            ["created_by"], ["members.id"], ondelete="CASCADE", onupdate="CASCADE", name="fk_email_templates_created_by"
        ),
        Index("name", "name", unique=True),
        Index("fk_email_templates_created_by", "created_by"),
    )

    id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    name: Mapped[str] = mapped_column(VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False)
    subject: Mapped[str] = mapped_column(
        VARCHAR(255, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False
    )
    html_content: Mapped[str] = mapped_column(
        LONGTEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False
    )
    preview_text: Mapped[Optional[str]] = mapped_column(VARCHAR(255, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    created_by: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    creator: Mapped["Members"] = relationship("Members", foreign_keys=[created_by], passive_deletes=True)


class Semesters(Base):
    """An academic term. Events (and, later, the club structure) point at it by ``id``.

    A semester is described by three facts an admin enters - ``term``,
    ``hijri_year`` and ``academic_year_start`` - and MySQL derives the rest, so
    a code can never disagree with its term:

    - ``hijri_code``: the university's number, e.g. 471 / 472 / 475. The Hijri
      year's last two digits, then 1 (first), 2 (second) or 5 (summer).
    - ``gregorian_code``: ours, e.g. 251 / 252 / 253. The academic start year's
      last two digits, then 1, 2 or 3.
    - ``name``: "Fall 2025" / "Spring 2026" / "Summer 2026".

    There is no "current" flag: the current semester is the most recent one
    that has started (see ``app/semesters.py``). ``is_public`` rows are readable
    by anyone, the rest require super admin credentials.
    """

    __tablename__ = "semesters"
    __table_args__ = (
        Index("uq_semesters_hijri_code", "hijri_code", unique=True),
        Index("uq_semesters_gregorian_code", "gregorian_code", unique=True),
        Index("uq_semesters_hijri_year_term", "hijri_year", "term", unique=True),
        CheckConstraint("end_date >= start_date", name="ck_semesters_dates"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=lambda: str(uuid.uuid4()))
    term: Mapped[SemesterTerm] = mapped_column(
        Enum(SemesterTerm, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    hijri_year: Mapped[int] = mapped_column(SMALLINT(unsigned=True), nullable=False)
    academic_year_start: Mapped[int] = mapped_column(SMALLINT(unsigned=True), nullable=False)
    # Same expressions as migration d1e2f3a4b5c6.
    hijri_code: Mapped[int] = mapped_column(
        SMALLINT(unsigned=True),
        Computed(
            "(hijri_year % 100) * 10 + CASE term WHEN 'first' THEN 1 WHEN 'second' THEN 2 ELSE 5 END", persisted=True
        ),
    )
    gregorian_code: Mapped[int] = mapped_column(
        SMALLINT(unsigned=True),
        Computed(
            "(academic_year_start % 100) * 10 + CASE term WHEN 'first' THEN 1 WHEN 'second' THEN 2 ELSE 3 END",
            persisted=True,
        ),
    )
    name: Mapped[str] = mapped_column(
        String(20),
        Computed(
            "CONCAT(CASE term WHEN 'first' THEN 'Fall' WHEN 'second' THEN 'Spring' ELSE 'Summer' END, ' ', "
            "academic_year_start + (term <> 'first'))",
            persisted=True,
        ),
    )
    start_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    end_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    is_public: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'1'"))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )


class SuperAdmins(Base):
    """A member who can do anything, to any department. Anyone can be one; super admins add each other."""

    __tablename__ = "super_admins"
    __table_args__ = (
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_super_admins_member", ondelete="RESTRICT"),
        ForeignKeyConstraint(["added_by"], ["members.id"], name="fk_super_admins_added_by", ondelete="SET NULL"),
    )

    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True, autoincrement=False)
    # NULL when added by scripts/add_super_admin.py, or when the adder's row is gone.
    added_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    added_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    member: Mapped["Members"] = relationship("Members", foreign_keys=[member_id])


class SharedPermissions(Base):
    """A permission every leader and VP has, whatever their department.

    ``permission`` is a key from ``app/services/permissions/catalogue.py``.
    """

    __tablename__ = "shared_permissions"
    __table_args__ = (
        ForeignKeyConstraint(["added_by"], ["members.id"], name="fk_shared_permissions_added_by", ondelete="SET NULL"),
    )

    permission: Mapped[str] = mapped_column(String(64), primary_key=True)
    added_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    added_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


class DepartmentPermissions(Base):
    """A permission one department's leaders and VPs have because of that department's job."""

    __tablename__ = "department_permissions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_department_permissions_department", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["added_by"], ["members.id"], name="fk_department_permissions_added_by", ondelete="SET NULL"
        ),
    )

    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    permission: Mapped[str] = mapped_column(String(64), primary_key=True)
    added_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    added_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


class PermissionGrants(Base):
    """A permission a leader or VP gave one member of their department, for one semester.

    Only counts while the semester is current and the member is still on that
    department's roster. Revoking keeps the row. At most one active grant per
    semester, department, member and permission: the generated key is NULL
    once a grant is revoked, and unique while it is not.
    """

    __tablename__ = "permission_grants"
    __table_args__ = (
        ForeignKeyConstraint(
            ["semester_id"], ["semesters.id"], name="fk_permission_grants_semester", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_permission_grants_department", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_permission_grants_member", ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["granted_by"], ["members.id"], name="fk_permission_grants_granted_by", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["revoked_by"], ["members.id"], name="fk_permission_grants_revoked_by", ondelete="RESTRICT"
        ),
        Index(
            "uq_permission_grants_active",
            "semester_id",
            "department_id",
            "member_id",
            "permission",
            "active_key",
            unique=True,
        ),
        Index("ix_permission_grants_member", "member_id", "semester_id"),
        Index("ix_permission_grants_department", "department_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    semester_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    permission: Mapped[str] = mapped_column(String(64), nullable=False)
    granted_by: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    granted_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    revoked_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    revoked_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    active_key: Mapped[Optional[int]] = mapped_column(
        TINYINT(unsigned=True), Computed("CASE WHEN revoked_at IS NULL THEN 1 END", persisted=True)
    )

    member: Mapped["Members"] = relationship("Members", foreign_keys=[member_id])
    granter: Mapped["Members"] = relationship("Members", foreign_keys=[granted_by])
    revoker: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[revoked_by])


class PipelineTeam(str, enum.Enum):
    """The three departments every event request passes through."""

    DESIGN = "design"
    LOGISTICS = "logistics"
    MEDIA = "media"


class PipelineLocks(Base):
    """One row per lock the pipeline takes with ``SELECT ... FOR UPDATE``: ``booking`` and ``sweep``.

    A row lock ends with its transaction, unlike a named ``GET_LOCK``, which
    belongs to a pooled connection and could outlive the commit.
    """

    __tablename__ = "pipeline_locks"

    name: Mapped[str] = mapped_column(String(32), primary_key=True)


class BookingBlocks(Base):
    """Days Logistics closed together for one reason, e.g. midterms or a break.

    One day or many, next to each other or not. Every team sees the reason and
    who closed them. Its days are ``booking_bans`` rows; reopening the last of
    them deletes the block.
    """

    __tablename__ = "booking_blocks"
    __table_args__ = (
        ForeignKeyConstraint(["blocked_by"], ["members.id"], name="fk_booking_blocks_blocked_by", ondelete="RESTRICT"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    reason: Mapped[str] = mapped_column(VARCHAR(200, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False)
    blocked_by: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    blocker: Mapped["Members"] = relationship("Members")
    days: Mapped[list["BookingBans"]] = relationship(
        "BookingBans",
        back_populates="block",
        order_by="BookingBans.date",
        passive_deletes=True,
        cascade="all, delete-orphan",
    )


class BookingBans(Base):
    """One closed day, and the block that closed it; the block holds the reason and who."""

    __tablename__ = "booking_bans"
    __table_args__ = (
        ForeignKeyConstraint(["block_id"], ["booking_blocks.id"], name="fk_booking_bans_block", ondelete="CASCADE"),
    )

    date: Mapped[datetime.date] = mapped_column(Date, primary_key=True)
    block_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    block: Mapped["BookingBlocks"] = relationship("BookingBlocks", back_populates="days")


class EventRequestStage(str, enum.Enum):
    """Where an event request is. The whole path is here from the start; see docs/EVENTS_PIPELINE.md."""

    DRAFT = "draft"
    IN_REVIEW = "in_review"
    RETURNED = "returned"
    MEDIA = "media"
    READY = "ready"
    PUBLISHED = "published"
    CANCELLED = "cancelled"


class EventRequestUndatedReason(str, enum.Enum):
    HOLD_EXPIRED = "hold_expired"
    DAY_BANNED = "day_banned"
    # A super admin booked these days for another request.
    OVERRIDDEN = "overridden"


class BumpOutcome(str, enum.Enum):
    """What happens to a request a super admin books over. Never stored: the history records it as text."""

    # Back to a draft holding no dates; the department picks new ones and submits again.
    RESCHEDULE = "reschedule"
    CANCEL = "cancel"
    KEEP = "keep"


class EventRequestType(str, enum.Enum):
    COURSE = "course"
    BOOTCAMP = "bootcamp"
    MEETUP = "meetup"
    WORKSHOP = "workshop"
    COMPETITION = "competition"


class EventRequestLocationScope(str, enum.Enum):
    INSIDE = "inside"
    OUTSIDE = "outside"


class EventRequestAudience(str, enum.Enum):
    MALE = "male"
    FEMALE = "female"
    MIXED = "mixed"
    NONE = "none"


class EventRequestRegistration(str, enum.Enum):
    ACCEPTANCE = "acceptance"
    OPEN = "open"
    NONE = "none"


def _enum(cls):
    return Enum(cls, values_callable=lambda members: [member.value for member in members])


class EventRequests(Base):
    """A department's request to hold an event, from booking its dates to publishing it.

    ``dates`` are the days it is on, which need not be in a row. ``start_date`` and
    ``end_date`` are calculated from them, for queries and for clients that only
    know a first and a last day; a day between the two may belong to someone else.

    The dates are held for 24 hours while the request is a draft
    (``hold_expires_at``), and stay taken from submit until it is published. A
    request that loses its dates keeps everything else and says why in
    ``undated_reason``. The event details are real columns because the
    calendar and publish read them; they are all nullable while the request is
    a draft and checked on submit.
    """

    __tablename__ = "event_requests"
    __table_args__ = (
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_event_requests_department", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["requested_by"], ["members.id"], name="fk_event_requests_requested_by", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_event_requests_event", ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["department_action_id"], ["actions.id"], name="fk_event_requests_department_action", ondelete="SET NULL"
        ),
        ForeignKeyConstraint(
            ["member_action_id"], ["actions.id"], name="fk_event_requests_member_action", ondelete="SET NULL"
        ),
        ForeignKeyConstraint(
            ["submitted_by"], ["members.id"], name="fk_event_requests_submitted_by", ondelete="SET NULL"
        ),
        ForeignKeyConstraint(
            ["returned_by"], ["members.id"], name="fk_event_requests_returned_by", ondelete="SET NULL"
        ),
        ForeignKeyConstraint(
            ["published_by"], ["members.id"], name="fk_event_requests_published_by", ondelete="SET NULL"
        ),
        ForeignKeyConstraint(
            ["cancelled_by"], ["members.id"], name="fk_event_requests_cancelled_by", ondelete="SET NULL"
        ),
        CheckConstraint("end_date >= start_date", name="ck_event_requests_dates"),
        Index("ix_event_requests_dates", "start_date", "end_date"),
        Index("ix_event_requests_department_stage", "department_id", "stage"),
        Index("ix_event_requests_stage", "stage"),
        Index("fk_event_requests_department_action", "department_action_id"),
        Index("fk_event_requests_member_action", "member_action_id"),
        Index("fk_event_requests_requested_by", "requested_by"),
        Index("fk_event_requests_submitted_by", "submitted_by"),
        Index("fk_event_requests_returned_by", "returned_by"),
        Index("fk_event_requests_published_by", "published_by"),
        Index("fk_event_requests_cancelled_by", "cancelled_by"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    stage: Mapped[EventRequestStage] = mapped_column(
        _enum(EventRequestStage), nullable=False, server_default=text("'draft'")
    )
    dates: Mapped[Optional[list[datetime.date]]] = mapped_column(DateList)
    _start_date: Mapped[Optional[datetime.date]] = mapped_column(
        "start_date", Date, Computed("CAST(JSON_UNQUOTE(JSON_EXTRACT(dates, '$[0]')) AS DATE)", persisted=True)
    )
    _end_date: Mapped[Optional[datetime.date]] = mapped_column(
        "end_date", Date, Computed("CAST(JSON_UNQUOTE(JSON_EXTRACT(dates, '$[last]')) AS DATE)", persisted=True)
    )
    hold_expires_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    # When the department was told its hold is about to end. Cleared by every new hold.
    hold_warned_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    undated_reason: Mapped[Optional[EventRequestUndatedReason]] = mapped_column(_enum(EventRequestUndatedReason))

    title: Mapped[Optional[str]] = mapped_column(VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    description: Mapped[Optional[str]] = mapped_column(TEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    event_type: Mapped[Optional[EventRequestType]] = mapped_column(_enum(EventRequestType))
    presenter_name: Mapped[Optional[str]] = mapped_column(
        VARCHAR(100, charset="utf8mb4", collation="utf8mb4_0900_ai_ci")
    )
    presenter_email: Mapped[Optional[str]] = mapped_column(String(150))
    # {"2026-10-12": "on_site", "2026-10-13": "online"} - one entry per booked day.
    day_modes: Mapped[Optional[dict]] = mapped_column(JSON)
    daily_start_time: Mapped[Optional[datetime.time]] = mapped_column(Time)
    daily_end_time: Mapped[Optional[datetime.time]] = mapped_column(Time)
    is_official: Mapped[Optional[int]] = mapped_column(TINYINT(1))
    location_scope: Mapped[Optional[EventRequestLocationScope]] = mapped_column(_enum(EventRequestLocationScope))
    audience: Mapped[Optional[EventRequestAudience]] = mapped_column(_enum(EventRequestAudience))
    registration: Mapped[Optional[EventRequestRegistration]] = mapped_column(_enum(EventRequestRegistration))
    expected_accepted: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    help_needed: Mapped[Optional[str]] = mapped_column(TEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    # The points tier: one of the (department action, member action) pairs from
    # ``app/DB/actions.py``, picked by the requesting team. The event is created with it.
    department_action_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    member_action_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))

    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )
    # Who did each step, and when. Each team's task records who marked its part
    # done (``done_by``/``done_at``), and ``pipeline_history`` keeps every step,
    # edit and automatic change in order.
    requested_by: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    requested_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    submitted_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    submitted_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    published_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    published_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    cancelled_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    cancelled_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    event_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))

    # Design can return a request once, within two days of receiving it; the team then has 12 hours.
    returned_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    returned_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    return_count: Mapped[int] = mapped_column(TINYINT(unsigned=True), nullable=False, server_default=text("'0'"))
    return_notes: Mapped[Optional[str]] = mapped_column(TEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    return_due_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)

    department: Mapped["Departments"] = relationship("Departments")
    requester: Mapped["Members"] = relationship("Members", foreign_keys=[requested_by])
    submitter: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[submitted_by])
    returner: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[returned_by])
    publisher: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[published_by])
    canceller: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[cancelled_by])
    partners: Mapped[list["EventRequestPartners"]] = relationship(
        "EventRequestPartners", passive_deletes=True, cascade="all, delete-orphan"
    )
    tasks: Mapped[list["EventRequestTasks"]] = relationship(
        "EventRequestTasks", passive_deletes=True, cascade="all, delete-orphan", order_by="EventRequestTasks.team"
    )

    @hybrid_property
    def start_date(self) -> Optional[datetime.date]:
        return self.dates[0] if self.dates else None

    @start_date.inplace.expression
    @classmethod
    def _start_date_sql(cls):
        return cls._start_date

    @hybrid_property
    def end_date(self) -> Optional[datetime.date]:
        return self.dates[-1] if self.dates else None

    @end_date.inplace.expression
    @classmethod
    def _end_date_sql(cls):
        return cls._end_date


class EventRequestPartners(Base):
    """Another department the event is run with."""

    __tablename__ = "event_request_partners"
    __table_args__ = (
        ForeignKeyConstraint(
            ["request_id"], ["event_requests.id"], name="fk_event_request_partners_request", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_event_request_partners_department", ondelete="RESTRICT"
        ),
    )

    request_id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True)
    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)

    department: Mapped["Departments"] = relationship("Departments")


class EventRequestTaskStatus(str, enum.Enum):
    BRIEF = "brief"  # the requesting team is still writing the brief
    OPEN = "open"  # the team has it
    RETURNED = "returned"  # sent back to the requesting team
    DONE = "done"


class EventRequestTasks(Base):
    """One team's part of a request: its brief, what the team hands over, and its progress.

    The brief is what the requesting team asks for, the deliverable what the
    team hands back (Logistics' confirmation, Design's poster). Both are JSON,
    versioned by a Pydantic model in code (``event_briefs``, ``event_deliverables``).
    """

    __tablename__ = "event_request_tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["request_id"], ["event_requests.id"], name="fk_event_request_tasks_request", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["done_by"], ["members.id"], name="fk_event_request_tasks_done_by", ondelete="RESTRICT"),
        ForeignKeyConstraint(["taken_by"], ["members.id"], name="fk_event_request_tasks_taken_by", ondelete="SET NULL"),
        Index("fk_event_request_tasks_done_by", "done_by"),
        Index("fk_event_request_tasks_taken_by", "taken_by"),
        Index("uq_event_request_tasks_team", "request_id", "team", unique=True),
        Index("ix_event_request_tasks_team_status", "team", "status"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    request_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    team: Mapped[PipelineTeam] = mapped_column(_enum(PipelineTeam), nullable=False)
    status: Mapped[EventRequestTaskStatus] = mapped_column(
        _enum(EventRequestTaskStatus), nullable=False, server_default=text("'brief'")
    )
    brief: Mapped[Optional[dict]] = mapped_column(JSON)
    brief_version: Mapped[Optional[int]] = mapped_column(SMALLINT(unsigned=True))
    deliverable: Mapped[Optional[dict]] = mapped_column(JSON)
    deliverable_version: Mapped[Optional[int]] = mapped_column(SMALLINT(unsigned=True))
    opened_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    # Who in the team is working on it, since when, and the day they expect to finish.
    taken_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    taken_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    expected_on: Mapped[Optional[datetime.date]] = mapped_column(Date)
    # Who marked this team's part done, and when.
    done_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    done_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    # Set when an amendment reopens or notifies this team after submit.
    reopened_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    last_change: Mapped[Optional[dict]] = mapped_column(JSON)
    # Design's card on the team's Notion board (app/services/pipeline_notion.py).
    # ``notion_sync_pending`` is set in the same transaction as every change the
    # card should show; the sync after commit (or the sweep) clears it.
    notion_page_id: Mapped[Optional[str]] = mapped_column(String(36))
    notion_page_url: Mapped[Optional[str]] = mapped_column(String(255))
    notion_sync_pending: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'0'"))
    notion_synced_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    notion_error: Mapped[Optional[str]] = mapped_column(TEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    # Delivery points (GDG-59, app/services/pipeline_kpi.py): the items the team ticked,
    # whether it first finished on time, and the bonus grant holding its points.
    kpi: Mapped[Optional[dict]] = mapped_column(JSON)

    done_by_member: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[done_by])
    # Every list row names the holder.
    taken_by_member: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[taken_by], lazy="selectin")


class BookingExceptionStatus(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    DECLINED = "declined"
    WITHDRAWN = "withdrawn"


class BookingExceptions(Base):
    """A department asking for days it can't book itself: too soon, or closed.

    Whoever holds ``pipeline.answer_exceptions`` answers. Approving books the days for the
    department as an ordinary draft (``request_id``), with the usual 24-hour hold.
    """

    __tablename__ = "booking_exceptions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_booking_exceptions_department", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["requested_by"], ["members.id"], name="fk_booking_exceptions_requested_by", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["answered_by"], ["members.id"], name="fk_booking_exceptions_answered_by", ondelete="SET NULL"
        ),
        ForeignKeyConstraint(
            ["request_id"], ["event_requests.id"], name="fk_booking_exceptions_request", ondelete="SET NULL"
        ),
        Index("ix_booking_exceptions_status", "status", "requested_at"),
        Index("ix_booking_exceptions_department", "department_id", "requested_at"),
        Index("fk_booking_exceptions_requested_by", "requested_by"),
        Index("fk_booking_exceptions_answered_by", "answered_by"),
        Index("fk_booking_exceptions_request", "request_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    # The days asked for, which need not be in a row.
    dates: Mapped[list[datetime.date]] = mapped_column(DateList, nullable=False)
    reason: Mapped[str] = mapped_column(TEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False)
    status: Mapped[BookingExceptionStatus] = mapped_column(
        _enum(BookingExceptionStatus), nullable=False, server_default=text("'pending'")
    )
    requested_by: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    requested_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    answered_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    answered_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    answer: Mapped[Optional[str]] = mapped_column(TEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    request_id: Mapped[Optional[str]] = mapped_column(UUID_CHAR)

    department: Mapped["Departments"] = relationship("Departments")
    requester: Mapped["Members"] = relationship("Members", foreign_keys=[requested_by])
    answerer: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[answered_by])


class PipelineNotificationKind(str, enum.Enum):
    REQUEST_RECEIVED = "request_received"
    DATES_BANNED = "dates_banned"
    HOLD_EXPIRED = "hold_expired"
    RETURNED = "returned"
    TASK_DONE = "task_done"
    MEDIA_RECEIVED = "media_received"
    READY_TO_PUBLISH = "ready_to_publish"
    DATES_CHANGED = "dates_changed"
    OVERRIDDEN = "overridden"
    CANCELLED = "cancelled"
    # Logistics confirmed the event with another time, place or detail than the one requested, but the same dates.
    CONFIRMATION_CHANGED = "confirmation_changed"
    # An editor amended the request after submit (or after publish) and notified this team.
    REQUEST_AMENDED = "request_amended"
    # An editor reopened this team's finished task after a change.
    TASK_REOPENED = "task_reopened"
    # The draft's 24-hour hold is about to run out. Emailed only: shipped app builds don't know the kind.
    HOLD_ENDING = "hold_ending"


class PipelineNotifications(Base):
    """Something that happened to a request, shown on the dashboards of one department's pipeline users."""

    __tablename__ = "pipeline_notifications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_pipeline_notifications_department", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["request_id"], ["event_requests.id"], name="fk_pipeline_notifications_request", ondelete="CASCADE"
        ),
        Index("ix_pipeline_notifications_department", "department_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    request_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    kind: Mapped[PipelineNotificationKind] = mapped_column(_enum(PipelineNotificationKind), nullable=False)
    payload: Mapped[Optional[dict]] = mapped_column(JSON)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )

    department: Mapped["Departments"] = relationship("Departments")
    request: Mapped["EventRequests"] = relationship("EventRequests")


class PipelineNotificationReads(Base):
    """Each person marks their own notifications read."""

    __tablename__ = "pipeline_notification_reads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["notification_id"],
            ["pipeline_notifications.id"],
            name="fk_pipeline_notification_reads_notification",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["member_id"], ["members.id"], name="fk_pipeline_notification_reads_member", ondelete="CASCADE"
        ),
    )

    notification_id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True)
    read_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


class PipelineHistoryAction(str, enum.Enum):
    """Everything that can happen to a request (or to the calendar), as ``pipeline_history`` records it."""

    BOOKED = "booked"
    REDATED = "redated"
    DETAILS_EDITED = "details_edited"
    BRIEF_EDITED = "brief_edited"
    SUBMITTED = "submitted"
    RETURNED = "returned"
    RESUBMITTED = "resubmitted"
    CANCELLED = "cancelled"
    CONFIRMATION_EDITED = "confirmation_edited"
    DATES_MOVED = "dates_moved"
    POSTER_UPLOADED = "poster_uploaded"
    TASK_DONE = "task_done"
    PUBLISHED = "published"
    HOLD_EXPIRED = "hold_expired"
    DATES_BANNED = "dates_banned"
    PENALTY_GROWN = "penalty_grown"
    DAYS_BANNED = "days_banned"
    DAYS_UNBANNED = "days_unbanned"
    EVENT_DELETED = "event_deleted"
    OVERRIDDEN = "overridden"
    REQUEST_DELETED = "request_deleted"
    BLOCK_EDITED = "block_edited"
    AMENDED = "amended"
    TASK_REOPENED = "task_reopened"
    EVENT_SYNCED_BACK = "event_synced_back"


class PipelineHistory(Base):
    """Who did what to a request, and when: one row per step, edit or automatic change, never updated after.

    ``actor_id`` is null for what the sweep did on its own. Calendar-wide
    actions (banning days) have no request. ``request_id`` has no foreign key
    on purpose: deleting a published event deletes its request, and its history
    must outlive it, so the id stays, with the title and department copied in. Saving a form as you type would be a
    row per keystroke pause, so consecutive edits of the same thing by the same
    person within 30 minutes are one row, its time the last edit's.
    """

    __tablename__ = "pipeline_history"
    __table_args__ = (
        ForeignKeyConstraint(["actor_id"], ["members.id"], name="fk_pipeline_history_actor", ondelete="SET NULL"),
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_pipeline_history_department", ondelete="SET NULL"
        ),
        Index("ix_pipeline_history_request", "request_id", "at"),
        Index("ix_pipeline_history_actor", "actor_id", "at"),
        Index("fk_pipeline_history_department", "department_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    request_id: Mapped[Optional[str]] = mapped_column(UUID_CHAR)
    actor_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    action: Mapped[PipelineHistoryAction] = mapped_column(_enum(PipelineHistoryAction), nullable=False)
    at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    details: Mapped[Optional[dict]] = mapped_column(JSON)
    request_title: Mapped[Optional[str]] = mapped_column(
        VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci")
    )
    department_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))

    actor: Mapped[Optional["Members"]] = relationship("Members")


class EventHistoryAction(str, enum.Enum):
    """What an admin did to an event from /events, as ``event_history`` records it."""

    CREATED = "created"
    EDITED = "edited"
    STATUS_CHANGED = "status_changed"
    REGISTRATION_CHANGED = "registration_changed"
    MEETING_URL_CHANGED = "meeting_url_changed"
    CONTENT_LINK_CHANGED = "content_link_changed"
    DELETED = "deleted"
    ATTENDANCE_MARKED = "attendance_marked"
    ATTENDANCE_SCANNED = "attendance_scanned"
    ATTENDANCE_BACKFILLED = "attendance_backfilled"
    ATTENDANCE_REMOVED = "attendance_removed"
    SUBMISSIONS_REVIEWED = "submissions_reviewed"
    FORM_UPDATED = "form_updated"
    FORM_ATTACHED = "form_attached"
    FORM_DETACHED = "form_detached"


class EventHistory(Base):
    """Who did what to an event from /events, and when: one row per change, never updated after.

    Members registering or attending on their own leave their own rows
    (submissions, attendances); this is for what admins do. ``event_id`` has no
    foreign key on purpose, so the history outlives a deleted event, with its
    name copied in. A pipeline event's earlier steps are in ``pipeline_history``.
    """

    __tablename__ = "event_history"
    __table_args__ = (
        ForeignKeyConstraint(["actor_id"], ["members.id"], name="fk_event_history_actor", ondelete="SET NULL"),
        Index("ix_event_history_event", "event_id", "at"),
        Index("ix_event_history_actor", "actor_id", "at"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    event_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    actor_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    action: Mapped[EventHistoryAction] = mapped_column(_enum(EventHistoryAction), nullable=False)
    at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    details: Mapped[Optional[dict]] = mapped_column(JSON)
    event_name: Mapped[Optional[str]] = mapped_column(VARCHAR(150, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))

    actor: Mapped[Optional["Members"]] = relationship("Members")


class PipelinePenalties(Base):
    """Points a department loses for fixing a returned request late.

    One row per request; the sweep grows ``late_days`` while the request stays
    late. It is applied as a negative bonus grant attached to the published
    event (``applied_bonus_grant_id``), not before.
    """

    __tablename__ = "pipeline_penalties"
    __table_args__ = (
        ForeignKeyConstraint(
            ["request_id"], ["event_requests.id"], name="fk_pipeline_penalties_request", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_pipeline_penalties_department", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["applied_bonus_grant_id"],
            ["bonus_grants.id"],
            name="fk_pipeline_penalties_bonus_grant",
            ondelete="SET NULL",
        ),
        Index("uq_pipeline_penalties_request", "request_id", unique=True),
        Index("fk_pipeline_penalties_bonus_grant", "applied_bonus_grant_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    request_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    department_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    late_days: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    points: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )
    applied_bonus_grant_id: Mapped[Optional[str]] = mapped_column(UUID_CHAR)


class PipelineCalendarEntries(Base):
    """A request's entry on the team's Google Calendar (``app/services/pipeline_calendar.py``).

    ``sync_pending`` is set in the same transaction as every change the entry
    should show; the sync after commit (or the sweep) clears it. ``request_id``
    has no foreign key: deleting a published event deletes its request, and
    this row has to outlive it so the entry still comes off the calendar.
    """

    __tablename__ = "pipeline_calendar_entries"
    __table_args__ = (
        Index("uq_pipeline_calendar_entries_request", "request_id", unique=True),
        Index("ix_pipeline_calendar_entries_pending", "sync_pending"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    request_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    sync_pending: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'0'"))
    synced_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    error: Mapped[Optional[str]] = mapped_column(TEXT(charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))


class EventContentLinks(Base):
    """Links an event's content (slides, recordings) on the public event page.

    Members upload to Google Drive / YouTube themselves; the admin pastes the
    URL here with a display `label`, so the Drive filename behind the link is
    never rendered to members. `drive_file_id` is reserved for the Phase 2
    drag-drop Drive upload - this table is its landing spot.
    """

    __tablename__ = "event_content_links"
    __table_args__ = (
        # Two links of one event never share a name - members pick by label, so
        # the names must differ. The columns' utf8mb4_0900_ai_ci collation makes
        # this case- AND accent-insensitive. The API pre-checks for a friendlier
        # 409; this index is the race-proof backstop. Its leading event_id is
        # also the backing index the event FK rides on, so no separate one.
        Index("uq_event_content_links_event_label", "event_id", "label", unique=True),
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_event_content_links_event", ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["created_by"], ["members.id"], name="fk_event_content_links_created_by", ondelete="SET NULL"
        ),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    event_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    label: Mapped[str] = mapped_column(VARCHAR(200, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False)
    url: Mapped[str] = mapped_column(VARCHAR(500, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False)
    kind: Mapped[EventsContentLinkKind] = mapped_column(
        Enum(EventsContentLinkKind, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    # Reserved for Phase 2; stays NULL until the Drive upload flow exists.
    drive_file_id: Mapped[Optional[str]] = mapped_column(
        VARCHAR(255, charset="utf8mb4", collation="utf8mb4_0900_ai_ci")
    )
    published: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'1'"))
    # When it last became visible to members (UTC); NULL while it is a draft.
    published_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    created_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))

    if TYPE_CHECKING:
        # Transient, never a column: the canonical public direct-download URL,
        # derived at read time (app/DB/events.py drive_download_url) and not
        # settable through the API.
        download_url: Optional[str]


# =============================================================================
# Member app push notifications (app/services/push/, docs/PUSH.md)
# =============================================================================


class PushPlatform(str, enum.Enum):
    IOS = "ios"


class PushEnvironment(str, enum.Enum):
    """The APNs environment a build's tokens belong to: TestFlight and App Store builds are ``production``."""

    PRODUCTION = "production"
    DEVELOPMENT = "development"


class PushLocale(str, enum.Enum):
    AR = "ar"
    EN = "en"


class PushKind(str, enum.Enum):
    REMINDER = "reminder"
    ACCEPTED = "accepted"
    POINTS = "points"
    NEW_EVENT = "new_event"
    BROADCAST = "broadcast"
    # App 1.0.3 (app/services/push/cases.py).
    EVENT_UPDATED = "event_updated"
    EVENT_CANCELLED = "event_cancelled"
    EVENT_LIVE = "event_live"
    REGISTRATION_CLOSING = "registration_closing"
    CERTIFICATE = "certificate"
    EVENT_CONTENT = "event_content"
    WEEKLY_SUMMARY = "weekly_summary"
    WELCOME = "welcome"
    # App 1.0.3 build 6 (app/services/push/rank.py).
    RANK_TOP5 = "rank_top5"
    RANK_FIRST = "rank_first"
    RANK_LEFT = "rank_left"


class RankStanding(str, enum.Enum):
    """Where a member stands on the semester's members leaderboard, as the rank pushes see it."""

    OUT = "out"
    TOP5 = "top5"
    FIRST = "first"


class PushStatus(str, enum.Enum):
    PENDING = "pending"
    SENT = "sent"
    SKIPPED = "skipped"
    FAILED = "failed"


class MemberDevices(Base):
    """A phone that gets the member's push notifications: one row per APNs device token.

    A token belongs to one member at a time: registering it again, signed in as
    someone else, moves the row. ``last_seen_at`` is set on every registration;
    the sweep drops rows unseen for 180 days.
    """

    __tablename__ = "member_devices"
    __table_args__ = (
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_member_devices_member", ondelete="CASCADE"),
        Index("uq_member_devices_token", "token", unique=True),
        Index("ix_member_devices_member", "member_id", "last_seen_at"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    # Lowercase hex. Never logged: the device row's id stands for it everywhere.
    token: Mapped[str] = mapped_column(VARCHAR(200, charset="ascii", collation="ascii_bin"), nullable=False)
    platform: Mapped[PushPlatform] = mapped_column(_enum(PushPlatform), nullable=False)
    environment: Mapped[PushEnvironment] = mapped_column(_enum(PushEnvironment), nullable=False)
    app_version: Mapped[str] = mapped_column(String(20), nullable=False)
    app_build: Mapped[str] = mapped_column(String(20), nullable=False)
    # The app's language, which picks the language of what is sent to this phone.
    locale: Mapped[PushLocale] = mapped_column(_enum(PushLocale), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    last_seen_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


class MemberNotificationPrefs(Base):
    """A member's four notification switches (the app's Settings). No row = the defaults: all four on."""

    __tablename__ = "member_notification_prefs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["member_id"], ["members.id"], name="fk_member_notification_prefs_member", ondelete="CASCADE"
        ),
        Index("uq_member_notification_prefs_member", "member_id", unique=True),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    remind: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'1'"))
    accept: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'1'"))
    points: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'1'"))
    news: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'1'"))
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


class PushBroadcasts(Base):
    """An announcement an organizer sent to members' phones (``POST /notifications/broadcast``)."""

    __tablename__ = "push_broadcasts"
    __table_args__ = (
        ForeignKeyConstraint(["sent_by"], ["members.id"], name="fk_push_broadcasts_sent_by", ondelete="SET NULL"),
        Index("fk_push_broadcasts_sent_by", "sent_by"),
        Index("ix_push_broadcasts_created_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    sent_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    title_ar: Mapped[str] = mapped_column(
        VARCHAR(60, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False
    )
    body_ar: Mapped[str] = mapped_column(
        VARCHAR(180, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"), nullable=False
    )
    # NULL: English phones get the Arabic text.
    title_en: Mapped[Optional[str]] = mapped_column(VARCHAR(60, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    body_en: Mapped[Optional[str]] = mapped_column(VARCHAR(180, charset="utf8mb4", collation="utf8mb4_0900_ai_ci"))
    url: Mapped[Optional[str]] = mapped_column(String(200))
    # {"type": "all"} or {"type": "event", "event_id": 435}
    audience: Mapped[dict] = mapped_column(JSON, nullable=False)
    recipient_count: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


class PushNotifications(Base):
    """The push outbox, and the log of what was sent: one row per notification per member.

    Written in the same transaction as the change that causes it; ``dedupe_key``
    is unique, so a trigger that runs twice (four workers, retries, the sweep)
    adds nothing the second time. ``payload`` holds the text in both languages,
    rendered when the row is written; the phone's language picks one. Delivery
    claims due rows with ``FOR UPDATE SKIP LOCKED`` and a lease on
    ``not_before``. The sweep deletes rows older than 90 days.
    """

    __tablename__ = "push_notifications"
    __table_args__ = (
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_push_notifications_member", ondelete="CASCADE"),
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_push_notifications_event", ondelete="CASCADE"),
        ForeignKeyConstraint(["bonus_id"], ["bonuses.id"], name="fk_push_notifications_bonus", ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["broadcast_id"], ["push_broadcasts.id"], name="fk_push_notifications_broadcast", ondelete="CASCADE"
        ),
        Index("uq_push_notifications_dedupe_key", "dedupe_key", unique=True),
        Index("ix_push_notifications_member", "member_id", "created_at"),
        Index("ix_push_notifications_status", "status", "not_before"),
        Index("fk_push_notifications_event", "event_id"),
        Index("fk_push_notifications_bonus", "bonus_id"),
        Index("fk_push_notifications_broadcast", "broadcast_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    kind: Mapped[PushKind] = mapped_column(_enum(PushKind), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(VARCHAR(191, charset="ascii", collation="ascii_bin"), nullable=False)
    event_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    bonus_id: Mapped[Optional[str]] = mapped_column(UUID_CHAR)
    broadcast_id: Mapped[Optional[str]] = mapped_column(UUID_CHAR)
    # {"ar": {"title", "body"}, "en": {"title", "body"}, "url", "thread_id", "cause": {...}}
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[PushStatus] = mapped_column(_enum(PushStatus), nullable=False, server_default=text("'pending'"))
    attempts: Mapped[int] = mapped_column(SMALLINT(unsigned=True), nullable=False, server_default=text("'0'"))
    # Quiet hours, retry backoff and the delivery lease.
    not_before: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    expires_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    sent_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    # Apple's reason, or why it was skipped; never a token.
    last_error: Mapped[Optional[str]] = mapped_column(String(100))


class MemberRankStandings(Base):
    """A member's standing on a semester's members leaderboard, for the rank pushes (``app/services/push/rank.py``).

    ``observed`` is what the sweep last saw (``observed_since``: since when);
    ``told`` is the standing the member's rank news is settled at: what the last
    rank push queued said, or what was taken as known without one (the
    semester's first look, a member the push cannot reach). A push goes when
    the two differ and ``observed`` has held 10 minutes.
    ``pushes`` counts the rank pushes queued for the member this semester and
    keys their ``dedupe_key``. A row is written the first time the member is in
    the top 5 that semester, and kept.
    """

    __tablename__ = "member_rank_standings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["semester_id"], ["semesters.id"], name="fk_member_rank_standings_semester", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_member_rank_standings_member", ondelete="CASCADE"),
        Index("uq_member_rank_standings_semester_member", "semester_id", "member_id", unique=True),
        Index("fk_member_rank_standings_member", "member_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    semester_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    observed: Mapped[RankStanding] = mapped_column(_enum(RankStanding), nullable=False)
    # UTC, like every push_* and member_* column.
    observed_since: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    told: Mapped[RankStanding] = mapped_column(_enum(RankStanding), nullable=False)
    told_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    pushes: Mapped[int] = mapped_column(SMALLINT(unsigned=True), nullable=False, server_default=text("'0'"))


# =============================================================================
# Views (read-only, defined in DB migrations)
# =============================================================================

t_forms_submissions = Table(
    "forms_submissions",
    Base.metadata,
    Column("submission_id", INTEGER(unsigned=True), server_default=text("'0'")),
    Column("submitted_at", DateTime, server_default=text("'CURRENT_TIMESTAMP'")),
    Column("form_type", Enum(FormsSubmissionsFormType, values_callable=lambda cls: [member.value for member in cls])),
    Column(
        "submission_type",
        Enum(FormsSubmissionsSubmissionType, values_callable=lambda cls: [member.value for member in cls]),
    ),
    Column("id", INTEGER(unsigned=True), server_default=text("'0'")),
    Column("name", String(50)),
    Column("email", String(100)),
    Column("phone_number", String(20)),
    Column("uni_id", String(50)),
    Column("gender", Enum(FormsSubmissionsGender, values_callable=lambda cls: [member.value for member in cls])),
    Column("uni_level", Integer),
    Column("uni_college", String(100)),
    Column("is_accepted", TINYINT(1), server_default=text("'0'")),
    Column("is_invited", TINYINT(1), server_default=text("'0'")),
    Column("google_submission_value", JSON),
    Column("event_id", INTEGER(unsigned=True)),
    Column("form_id", INTEGER(unsigned=True), server_default=text("'0'")),
    Column("google_form_id", String(100)),
    info={"is_view": True},
)

t_open_events = Table(
    "open_events",
    Base.metadata,
    Column("id", INTEGER(unsigned=True), server_default=text("'0'")),
    Column("name", String(150)),
    Column("description", Text),
    Column("location_type", Enum(OpenEventsLocationType, values_callable=lambda cls: [member.value for member in cls])),
    Column("location", String(100)),
    Column("start_datetime", DateTime, server_default=text("'CURRENT_TIMESTAMP'")),
    Column("end_datetime", DateTime, server_default=text("'CURRENT_TIMESTAMP'")),
    Column("status", Enum(OpenEventsStatus, values_callable=lambda cls: [member.value for member in cls])),
    Column("level", Enum(EventsLevel, values_callable=lambda cls: [member.value for member in cls])),
    Column("image_url", String(500)),
    Column("meeting_url", String(500)),
    Column(
        "meeting_url_visibility",
        Enum(EventsMeetingUrlVisibility, values_callable=lambda cls: [member.value for member in cls]),
        server_default=text("'public'"),
    ),
    Column("is_official", TINYINT(1), server_default=text("'0'")),
    Column("semester_id", UUID_CHAR),
    Column("created_at", DateTime, server_default=text("'CURRENT_TIMESTAMP'")),
    Column("published_at", DateTime),
    Column("cancelled_at", DateTime),
    Column("form_id", INTEGER(unsigned=True), server_default=text("'0'")),
    Column("form_type", Enum(OpenEventsFormType, values_callable=lambda cls: [member.value for member in cls])),
    Column("google_responders_url", String(150)),
    Column(
        "registration_status",
        Enum(FormRegistrationStatus, values_callable=lambda cls: [member.value for member in cls]),
    ),
    info={"is_view": True},
)


class SoobDrawEntries(Base):
    __tablename__ = "soob_draw_entries"
    __table_args__ = (
        ForeignKeyConstraint(["member_id"], ["members.id"], ondelete="CASCADE"),
        UniqueConstraint("member_id", name="uq_soob_draw_entries_member"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    entered_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


class GoogleOAuthCredentials(Base):
    """Encrypted OAuth refresh token for a club-owned Google integration (e.g. ``forms``).

    Reconnected from the Admin Settings UI without touching Infisical or restarting
    workers. ``encrypted_refresh_token`` holds Fernet ciphertext keyed from
    ``GOOGLE_TOKEN_ENCRYPTION_KEY``; plaintext tokens never touch the database.
    """

    __tablename__ = "google_oauth_credentials"
    __table_args__ = (
        ForeignKeyConstraint(
            ["connected_by"],
            ["members.id"],
            ondelete="SET NULL",
            onupdate="CASCADE",
            name="fk_google_oauth_credentials_connected_by",
        ),
        Index("uq_google_oauth_credentials_service", "service", unique=True),
        Index("fk_google_oauth_credentials_connected_by", "connected_by"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    service: Mapped[str] = mapped_column(VARCHAR(32, charset="ascii", collation="ascii_bin"), nullable=False)
    encrypted_refresh_token: Mapped[str] = mapped_column(TEXT, nullable=False)
    account_email: Mapped[str] = mapped_column(String(255), nullable=False)
    connected_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True), nullable=True)
    connected_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)

    connector: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[connected_by], passive_deletes=True)


class MonthlyTargets(Base):
    """A month's target points for the departments (GDG-59): 0 to 50 each, set by a super admin.

    The points themselves are grants on ``bonus_id``, one per department, so they
    count in the department totals like any bonus.
    """

    __tablename__ = "monthly_targets"
    __table_args__ = (
        ForeignKeyConstraint(["bonus_id"], ["bonuses.id"], name="fk_monthly_targets_bonus", ondelete="CASCADE"),
        ForeignKeyConstraint(["set_by"], ["members.id"], name="fk_monthly_targets_set_by", ondelete="SET NULL"),
        Index("uq_monthly_targets_month", "month", unique=True),
        Index("fk_monthly_targets_bonus", "bonus_id"),
        Index("fk_monthly_targets_set_by", "set_by"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    # The first day of the month.
    month: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    bonus_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    set_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    set_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)

    setter: Mapped[Optional["Members"]] = relationship("Members")


class MagazineFileStatus(str, enum.Enum):
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class MagazineDirection(str, enum.Enum):
    """Which way the pages turn. ``rtl`` puts page 3 to the left of page 2, as in an Arabic book."""

    RTL = "rtl"
    LTR = "ltr"


class MagazineFiles(Base):
    """A magazine PDF in our storage and the page images made from it.

    Everything lives under ``base_url``: ``magazine.pdf``, ``page-001.webp`` and
    ``thumb-001.webp`` onwards. The storage copies outlive a deleted magazine.
    """

    __tablename__ = "magazine_files"
    __table_args__ = (
        ForeignKeyConstraint(["created_by"], ["members.id"], name="fk_magazine_files_created_by", ondelete="SET NULL"),
        Index("fk_magazine_files_created_by", "created_by"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    base_url: Mapped[str] = mapped_column(String(300), nullable=False)
    status: Mapped[MagazineFileStatus] = mapped_column(
        Enum(MagazineFileStatus, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    page_count: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    pages_ready: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, server_default=text("'0'"))
    page_width: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    page_height: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    direction: Mapped[MagazineDirection] = mapped_column(
        Enum(MagazineDirection, values_callable=lambda cls: [member.value for member in cls]),
        nullable=False,
        server_default=text("'rtl'"),
    )
    created_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )


class Magazines(Base):
    """Club magazines shown on the public site and managed from Admin (GDG-23)."""

    __tablename__ = "magazines"
    __table_args__ = (
        ForeignKeyConstraint(["created_by"], ["members.id"], name="fk_magazines_created_by", ondelete="SET NULL"),
        ForeignKeyConstraint(["file_id"], ["magazine_files.id"], name="fk_magazines_file"),
        Index("uq_magazines_slug", "slug", unique=True),
        Index("ix_magazines_visibility_date", "is_hidden", "publish_date"),
        Index("fk_magazines_created_by", "created_by"),
        Index("fk_magazines_file", "file_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(TEXT)
    pdf_url: Mapped[str] = mapped_column(String(500), nullable=False)
    download_url: Mapped[Optional[str]] = mapped_column(String(500))
    cover_image: Mapped[str] = mapped_column(String(500), nullable=False)
    publish_date: Mapped[datetime.date] = mapped_column(Date, nullable=False)
    pages: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    is_hidden: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'0'"))
    # The uploaded PDF, which `pdf_url`, `download_url` and `pages` are copied from. Null only for the first
    # issues in a fresh database: a migration adds them without their PDFs.
    file_id: Mapped[Optional[str]] = mapped_column(UUID_CHAR)
    cover_page: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    created_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )

    creator: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[created_by])
    file: Mapped[Optional["MagazineFiles"]] = relationship("MagazineFiles", lazy="joined")


class AttendanceFeedback(Base):
    """Member rating and comment on an event they attended (GDG-26)."""

    __tablename__ = "attendance_feedback"
    __table_args__ = (
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_attendance_feedback_event", ondelete="CASCADE"),
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_attendance_feedback_member", ondelete="CASCADE"),
        CheckConstraint("rating >= 1 AND rating <= 5", name="ck_attendance_feedback_rating"),
        UniqueConstraint("event_id", "member_id", name="uq_attendance_feedback_event_member"),
        Index("ix_attendance_feedback_event_id", "event_id"),
        Index("fk_attendance_feedback_member", "member_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    event_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    rating: Mapped[int] = mapped_column(TINYINT(unsigned=True), nullable=False)
    comment: Mapped[Optional[str]] = mapped_column(TEXT)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )

    event: Mapped["Events"] = relationship("Events")
    member: Mapped["Members"] = relationship("Members")


class PointRequestStatus(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class PointRequests(Base):
    """A staff request to award points to members or departments, awaiting review (GDG-36)."""

    __tablename__ = "point_requests"
    __table_args__ = (
        ForeignKeyConstraint(
            ["source_action_id"], ["actions.id"], name="fk_point_requests_source_action", ondelete="SET NULL"
        ),
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_point_requests_event", ondelete="SET NULL"),
        ForeignKeyConstraint(["semester_id"], ["semesters.id"], name="fk_point_requests_semester", ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["requested_by"], ["members.id"], name="fk_point_requests_requested_by", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["reviewed_by"], ["members.id"], name="fk_point_requests_reviewed_by", ondelete="SET NULL"
        ),
        ForeignKeyConstraint(["bonus_id"], ["bonuses.id"], name="fk_point_requests_bonus", ondelete="SET NULL"),
        Index("ix_point_requests_status_created", "status", "created_at"),
        Index("ix_point_requests_requester_created", "requested_by", "created_at"),
        Index("fk_point_requests_source_action", "source_action_id"),
        Index("fk_point_requests_event", "event_id"),
        Index("fk_point_requests_semester", "semester_id"),
        Index("fk_point_requests_reviewed_by", "reviewed_by"),
        Index("fk_point_requests_bonus", "bonus_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    reason: Mapped[Optional[str]] = mapped_column(TEXT)
    recipient_type: Mapped[BonusRecipientType] = mapped_column(
        Enum(BonusRecipientType, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    points: Mapped[int] = mapped_column(BIGINT, nullable=False)
    source_action_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    label_en: Mapped[Optional[str]] = mapped_column(String(150))
    label_ar: Mapped[Optional[str]] = mapped_column(String(150))
    event_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    semester_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    given_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    is_public: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'1'"))
    status: Mapped[PointRequestStatus] = mapped_column(
        Enum(PointRequestStatus, values_callable=lambda cls: [member.value for member in cls]),
        nullable=False,
        server_default=text("'pending'"),
    )
    requested_by: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    reviewed_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    review_note: Mapped[Optional[str]] = mapped_column(String(500))
    bonus_id: Mapped[Optional[str]] = mapped_column(UUID_CHAR)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    reviewed_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)

    requester: Mapped["Members"] = relationship("Members", foreign_keys=[requested_by])
    reviewer: Mapped[Optional["Members"]] = relationship("Members", foreign_keys=[reviewed_by])
    recipients: Mapped[list["PointRequestRecipients"]] = relationship(
        "PointRequestRecipients", back_populates="request", passive_deletes=True, cascade="all, delete-orphan"
    )


class PointRequestRecipients(Base):
    """One member or department recipient on a ``point_requests`` row."""

    __tablename__ = "point_request_recipients"
    __table_args__ = (
        ForeignKeyConstraint(
            ["request_id"], ["point_requests.id"], name="fk_point_request_recipients_request", ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["member_id"], ["members.id"], name="fk_point_request_recipients_member", ondelete="RESTRICT"
        ),
        ForeignKeyConstraint(
            ["department_id"], ["departments.id"], name="fk_point_request_recipients_department", ondelete="CASCADE"
        ),
        CheckConstraint(
            "(member_id IS NOT NULL) <> (department_id IS NOT NULL)", name="ck_point_request_recipients_xor"
        ),
        Index("uq_point_request_recipients_req_member", "request_id", "member_id", unique=True),
        Index("uq_point_request_recipients_req_dept", "request_id", "department_id", unique=True),
        Index("fk_point_request_recipients_member", "member_id"),
        Index("fk_point_request_recipients_department", "department_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    request_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    member_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    department_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))

    request: Mapped["PointRequests"] = relationship("PointRequests", back_populates="recipients")
    member: Mapped[Optional["Members"]] = relationship("Members")
    department: Mapped[Optional["Departments"]] = relationship("Departments")


class ProjectStatus(str, enum.Enum):
    DRAFT = "draft"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ProjectType(str, enum.Enum):
    SOFTWARE = "software"
    AI = "ai"
    HARDWARE = "hardware"
    DESIGN = "design"
    RESEARCH = "research"
    OTHER = "other"


class ProjectDecision(str, enum.Enum):
    APPROVED = "approved"
    REJECTED = "rejected"


class Projects(Base):
    """What a member made in a course or bootcamp, reviewed by its department and shown in the public gallery.

    The project outlives its event: ``event_id`` goes null when the event is
    deleted, and ``event_name`` and ``department_id`` are the copies used then.
    While the event exists, its own name and department win.
    """

    __tablename__ = "projects"
    __table_args__ = (
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_projects_event", ondelete="SET NULL"),
        ForeignKeyConstraint(["department_id"], ["departments.id"], name="fk_projects_department", ondelete="SET NULL"),
        ForeignKeyConstraint(["owner_id"], ["members.id"], name="fk_projects_owner", ondelete="RESTRICT"),
        ForeignKeyConstraint(["hidden_by"], ["members.id"], name="fk_projects_hidden_by", ondelete="SET NULL"),
        ForeignKeyConstraint(["featured_by"], ["members.id"], name="fk_projects_featured_by", ondelete="SET NULL"),
        # One project per member per event. Also the index behind fk_projects_event.
        Index("uq_projects_event_owner", "event_id", "owner_id", unique=True),
        Index("ix_projects_status_published", "status", "published_at"),
        Index("fk_projects_department", "department_id"),
        Index("fk_projects_owner", "owner_id"),
        Index("fk_projects_hidden_by", "hidden_by"),
        Index("fk_projects_featured_by", "featured_by"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    event_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    event_name: Mapped[str] = mapped_column(String(150), nullable=False)
    department_id: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    owner_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    type: Mapped[ProjectType] = mapped_column(
        Enum(ProjectType, values_callable=lambda cls: [member.value for member in cls]), nullable=False
    )
    # The owner's Markdown, untrusted. It only leaves as HTML through app/services/project_content.py.
    content: Mapped[str] = mapped_column(MEDIUMTEXT, nullable=False)
    # Its opening as plain text, for the gallery's cards.
    excerpt: Mapped[str] = mapped_column(String(300), nullable=False, server_default=text("''"))
    github_url: Mapped[Optional[str]] = mapped_column(String(200))
    # [{"label": ..., "url": ...}], http and https only.
    references: Mapped[list] = mapped_column(JSON, nullable=False)
    status: Mapped[ProjectStatus] = mapped_column(
        Enum(ProjectStatus, values_callable=lambda cls: [member.value for member in cls]),
        nullable=False,
        server_default=text("'draft'"),
    )
    # Goes up each time the owner saves, so a reviewer can't approve a version they never saw.
    version: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, server_default=text("'1'"))
    published_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    # The last time the owner changed it after it was published.
    edited_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    hidden_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    hidden_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    featured_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    featured_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )

    event: Mapped[Optional["Events"]] = relationship("Events")
    department: Mapped[Optional["Departments"]] = relationship("Departments")
    owner: Mapped["Members"] = relationship("Members", foreign_keys=[owner_id])
    teammates: Mapped[list["Members"]] = relationship(
        "Members", secondary="project_teammates", order_by="Members.id", passive_deletes=True
    )
    images: Mapped[list["ProjectImages"]] = relationship(
        "ProjectImages", order_by="ProjectImages.position", passive_deletes=True, cascade="all, delete-orphan"
    )
    rounds: Mapped[list["ProjectReviews"]] = relationship(
        "ProjectReviews", order_by="ProjectReviews.round", passive_deletes=True, cascade="all, delete-orphan"
    )


class ProjectTeammates(Base):
    """Someone who made the project with its owner. They were registered for the same event."""

    __tablename__ = "project_teammates"
    __table_args__ = (
        ForeignKeyConstraint(["project_id"], ["projects.id"], name="fk_project_teammates_project", ondelete="CASCADE"),
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_project_teammates_member", ondelete="CASCADE"),
        Index("fk_project_teammates_member", "member_id"),
    )

    project_id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True, autoincrement=False)


class ProjectImages(Base):
    """A picture of the project in our storage. ``position`` is null until the owner saves the project with it."""

    __tablename__ = "project_images"
    __table_args__ = (
        ForeignKeyConstraint(["project_id"], ["projects.id"], name="fk_project_images_project", ondelete="CASCADE"),
        Index("fk_project_images_project", "project_id"),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    position: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    width: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    height: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)


class ProjectReviews(Base):
    """One trip through review: a submission, and the decision on it once there is one."""

    __tablename__ = "project_reviews"
    __table_args__ = (
        ForeignKeyConstraint(["project_id"], ["projects.id"], name="fk_project_reviews_project", ondelete="CASCADE"),
        ForeignKeyConstraint(["decided_by"], ["members.id"], name="fk_project_reviews_decided_by", ondelete="SET NULL"),
        Index("uq_project_reviews_project_round", "project_id", "round", unique=True),
        Index("fk_project_reviews_decided_by", "decided_by"),
        CheckConstraint(
            "decision IS NULL OR decision <> 'rejected' OR reason IS NOT NULL", name="ck_project_reviews_reason"
        ),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(UUID_CHAR, nullable=False)
    round: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    submitted_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)
    decision: Mapped[Optional[ProjectDecision]] = mapped_column(
        Enum(ProjectDecision, values_callable=lambda cls: [member.value for member in cls])
    )
    reason: Mapped[Optional[str]] = mapped_column(TEXT)
    decided_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    decided_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)

    decider: Mapped[Optional["Members"]] = relationship("Members")


class ProjectEventSettings(Base):
    """A department's own answer to "does this event take projects?". Without a row, courses and bootcamps do."""

    __tablename__ = "project_event_settings"
    __table_args__ = (
        ForeignKeyConstraint(["event_id"], ["events.id"], name="fk_project_event_settings_event", ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["changed_by"], ["members.id"], name="fk_project_event_settings_changed_by", ondelete="SET NULL"
        ),
        Index("fk_project_event_settings_changed_by", "changed_by"),
    )

    event_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), primary_key=True, autoincrement=False)
    accepts_projects: Mapped[int] = mapped_column(TINYINT(1), nullable=False)
    changed_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    changed_at: Mapped[datetime.datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
    )


class GalleryVisits(Base):
    """How many times the gallery was opened on a day (Riyadh). A browser counts once per visit to the site."""

    __tablename__ = "gallery_visits"

    day: Mapped[datetime.date] = mapped_column(Date, primary_key=True)
    visits: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)


class ProjectVisits(Base):
    """The same for one project's page."""

    __tablename__ = "project_visits"
    __table_args__ = (
        ForeignKeyConstraint(["project_id"], ["projects.id"], name="fk_project_visits_project", ondelete="CASCADE"),
    )

    project_id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True)
    day: Mapped[datetime.date] = mapped_column(Date, primary_key=True)
    visits: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)


class FeatureSwitches(Base):
    """A part of the club's sites that can be switched off as a whole. The migration adds the row, off."""

    __tablename__ = "feature_switches"
    __table_args__ = (
        ForeignKeyConstraint(
            ["changed_by"], ["members.id"], name="fk_feature_switches_changed_by", ondelete="SET NULL"
        ),
        Index("fk_feature_switches_changed_by", "changed_by"),
    )

    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'0'"))
    # Who last turned it on or off, and when (naive UTC).
    changed_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    changed_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)


class AutomaticEmails(Base):
    """An email the backend sends by itself every day, and whether it is on. The migration adds the row, off."""

    __tablename__ = "automatic_emails"
    __table_args__ = (
        ForeignKeyConstraint(
            ["changed_by"], ["members.id"], name="fk_automatic_emails_changed_by", ondelete="SET NULL"
        ),
        Index("fk_automatic_emails_changed_by", "changed_by"),
    )

    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("'0'"))
    # Who last turned it on or off, and when (naive UTC). Its sends are logged under their name.
    changed_by: Mapped[Optional[int]] = mapped_column(INTEGER(unsigned=True))
    changed_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime)
    # The last day (Riyadh) a worker took the run.
    last_run_on: Mapped[Optional[datetime.date]] = mapped_column(Date)


class ExpiryReminders(Base):
    """A member's first, second or third "connect a personal Google account" email. The unique key is why no
    reminder is ever sent twice: the row is written before the email goes out."""

    __tablename__ = "expiry_reminders"
    __table_args__ = (
        ForeignKeyConstraint(["member_id"], ["members.id"], name="fk_expiry_reminders_member", ondelete="CASCADE"),
        Index("uq_expiry_reminders_member_number", "member_id", "number", unique=True),
    )

    id: Mapped[str] = mapped_column(UUID_CHAR, primary_key=True, default=new_id)
    member_id: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    number: Mapped[int] = mapped_column(TINYINT, nullable=False)
    sent_at: Mapped[datetime.datetime] = mapped_column(DateTime, nullable=False)  # naive UTC
