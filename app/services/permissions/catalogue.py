"""Every permission the admin app knows, in one place.

A permission is a key such as ``events.edit``. The keys live here, in code,
because routes check them; who *holds* each one is data (``shared_permissions``,
``department_permissions``, ``permission_grants``) that a super admin changes
without a deploy. A key in the database that is not in ``Perm`` is ignored.

Scope says what a permission applies to:

- ``club``: everywhere. Holding it through any department is enough.
- ``dept``: only things belonging to the department it is held for, such as
  that department's own events.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from app.DB.schema import PipelineTeam

Scope = Literal["club", "dept"]


class Perm(StrEnum):
    # Basics
    ADMIN_ACCESS = "admin.access"
    EVENTS_VIEW = "events.view"
    MEMBERS_VIEW = "members.view"
    CLUB_STRUCTURE_VIEW = "club_structure.view"
    # Events and attendance
    EVENTS_CREATE = "events.create"
    EVENTS_CREATE_DIRECT = "events.create_direct"
    EVENTS_EDIT = "events.edit"
    EVENTS_DELETE = "events.delete"
    EVENTS_MEDIA_UPLOAD = "events.media_upload"
    ATTENDANCE_TAKE = "attendance.take"
    ATTENDANCE_BACKFILL = "attendance.backfill"
    ATTENDANCE_FEEDBACK_VIEW = "attendance.feedback_view"
    FORMS_MANAGE = "forms.manage"
    SUBMISSIONS_REVIEW = "submissions.review"
    SUBMISSIONS_RECOMMEND = "submissions.recommend"
    # Emails and certificates
    EMAILS_EVENT = "emails.event"
    EMAILS_DIRECT = "emails.direct"
    EMAILS_BLAST = "emails.blast"
    EMAILS_LOGS = "emails.logs"
    NOTIFICATIONS_BROADCAST = "notifications.broadcast"
    CERTIFICATES_MANUAL = "certificates.manual"
    # Points
    POINTS_CATALOGUE = "points.catalogue"
    POINTS_CUSTOM = "points.custom"
    POINTS_REQUEST = "points.request"
    POINTS_REQUEST_REVIEW = "points.request_review"
    # People and structure
    MEMBERS_CREATE = "members.create"
    CLUB_STRUCTURE_MANAGE_ROSTER = "club_structure.manage_roster"
    CLUB_STRUCTURE_MANAGE = "club_structure.manage"
    SEMESTERS_MANAGE = "semesters.manage"
    PERMISSIONS_GRANT = "permissions.grant"
    PERMISSIONS_MANAGE = "permissions.manage"
    # Events pipeline
    PIPELINE_REQUEST = "pipeline.request"
    PIPELINE_BANS = "pipeline.bans"
    PIPELINE_DESIGN = "pipeline.design"
    PIPELINE_LOGISTICS = "pipeline.logistics"
    PIPELINE_MEDIA = "pipeline.media"
    PIPELINE_VIEW_ALL = "pipeline.view_all"
    PIPELINE_EDIT_SUBMITTED = "pipeline.edit_submitted"
    PIPELINE_EDIT_ANY_REQUEST = "pipeline.edit_any_request"
    PIPELINE_REDATE = "pipeline.redate"
    PIPELINE_REDATE_ANY = "pipeline.redate_any"
    PIPELINE_OVERRIDE_LOCKOUT = "pipeline.override_lockout"
    PIPELINE_OVERRIDE_BOOKINGS = "pipeline.override_bookings"
    PIPELINE_EDIT_CONFIRMATION = "pipeline.edit_confirmation"
    PIPELINE_REOPEN_TASKS = "pipeline.reopen_tasks"
    PIPELINE_EDIT_EVENT_SETTINGS = "pipeline.edit_event_settings"
    PIPELINE_EDIT_PUBLISHED = "pipeline.edit_published"
    PIPELINE_PUBLISH_EARLY = "pipeline.publish_early"
    PIPELINE_DELETE_ANY = "pipeline.delete_any"
    PIPELINE_ANSWER_EXCEPTIONS = "pipeline.answer_exceptions"
    # Department KPI points (GDG-59)
    KPI_VIEW = "kpi.view"
    KPI_TARGETS = "kpi.targets"
    # Content
    MAGAZINES_MANAGE = "magazines.manage"
    # Project gallery
    PROJECTS_REVIEW = "projects.review"
    PROJECTS_REVIEW_ALL = "projects.review_all"
    PROJECTS_HIDE = "projects.hide"
    PROJECTS_INTAKE = "projects.intake"
    PROJECTS_FEATURE = "projects.feature"
    PROJECTS_DELETE = "projects.delete"
    # System
    UPLOADS = "uploads"
    CACHE_RESET = "cache.reset"
    FORMS_ADMIN = "forms.admin"
    SETTINGS_TEMPLATE_FORM = "settings.template_form"
    SETTINGS_EXPIRY_REMINDER = "settings.expiry_reminder"
    SETTINGS_PROJECT_GALLERY = "settings.project_gallery"


@dataclass(frozen=True)
class PermInfo:
    scope: Scope
    label: str
    ar_label: str


CATALOGUE: dict[Perm, PermInfo] = {
    Perm.ADMIN_ACCESS: PermInfo("club", "Open the admin app", "فتح لوحة الإدارة"),
    Perm.EVENTS_VIEW: PermInfo("club", "See events", "عرض الفعاليات"),
    Perm.MEMBERS_VIEW: PermInfo("club", "See members", "عرض الأعضاء"),
    Perm.CLUB_STRUCTURE_VIEW: PermInfo("club", "See the club structure", "عرض الهيكل التنظيمي"),
    # Only the iOS builds that create events themselves still use it (docs/DIRECT_EVENTS_COMPAT.md).
    Perm.EVENTS_CREATE: PermInfo(
        "dept", "Create events from older app versions", "إنشاء الفعاليات من نسخ التطبيق القديمة"
    ),
    Perm.EVENTS_CREATE_DIRECT: PermInfo(
        "dept", "Create an event without booking or the teams", "إنشاء فعالية بدون حجز وبدون الفرق"
    ),
    Perm.EVENTS_EDIT: PermInfo("dept", "Edit events", "تعديل الفعاليات"),
    Perm.EVENTS_DELETE: PermInfo("club", "Delete events (super admins only)", "حذف الفعاليات (المشرف العام فقط)"),
    Perm.EVENTS_MEDIA_UPLOAD: PermInfo(
        "club", "Upload and manage event reports and photos", "رفع وإدارة تقارير وصور الفعاليات"
    ),
    Perm.ATTENDANCE_TAKE: PermInfo("dept", "Take attendance", "تسجيل الحضور"),
    Perm.ATTENDANCE_BACKFILL: PermInfo("dept", "Import attendance", "استيراد الحضور"),
    Perm.ATTENDANCE_FEEDBACK_VIEW: PermInfo("dept", "View member feedback on attendance", "عرض تقييمات الأعضاء للحضور"),
    Perm.FORMS_MANAGE: PermInfo("dept", "Manage registration forms", "إدارة نماذج التسجيل"),
    Perm.SUBMISSIONS_REVIEW: PermInfo("dept", "Review registrations", "مراجعة التسجيلات"),
    Perm.SUBMISSIONS_RECOMMEND: PermInfo("club", "Recommend applicants for events", "ترشيح المتقدمين للفعاليات"),
    Perm.EMAILS_EVENT: PermInfo("dept", "Send an event's emails and certificates", "إرسال رسائل الفعالية وشهاداتها"),
    Perm.EMAILS_DIRECT: PermInfo("club", "Email specific people", "مراسلة أشخاص محددين"),
    Perm.EMAILS_BLAST: PermInfo("club", "Send the club-wide email", "إرسال البريد لجميع الأعضاء"),
    Perm.EMAILS_LOGS: PermInfo("club", "See email logs", "عرض سجل الرسائل"),
    Perm.NOTIFICATIONS_BROADCAST: PermInfo(
        "club", "Send app notifications to members", "إرسال إشعارات التطبيق للأعضاء"
    ),
    Perm.CERTIFICATES_MANUAL: PermInfo("club", "Issue a certificate by hand", "إصدار شهادة يدويًا"),
    Perm.POINTS_CATALOGUE: PermInfo("club", "Manage point actions", "إدارة بنود النقاط"),
    Perm.POINTS_CUSTOM: PermInfo("club", "Award custom points", "منح نقاط مخصصة"),
    Perm.POINTS_REQUEST: PermInfo("club", "Request points for members or departments", "طلب نقاط للأعضاء أو الأقسام"),
    Perm.POINTS_REQUEST_REVIEW: PermInfo(
        "club", "Approve or reject point requests", "الموافقة على طلبات النقاط أو رفضها"
    ),
    Perm.MEMBERS_CREATE: PermInfo("club", "Add members", "إضافة الأعضاء"),
    Perm.CLUB_STRUCTURE_MANAGE_ROSTER: PermInfo("dept", "Manage the department's roster", "إدارة أعضاء القسم"),
    Perm.CLUB_STRUCTURE_MANAGE: PermInfo(
        "club", "Manage departments and semesters' structures", "إدارة الأقسام والهياكل"
    ),
    Perm.SEMESTERS_MANAGE: PermInfo("club", "Manage semesters", "إدارة الفصول الدراسية"),
    Perm.PERMISSIONS_GRANT: PermInfo("dept", "Grant permissions to department members", "منح الصلاحيات لأعضاء القسم"),
    Perm.PERMISSIONS_MANAGE: PermInfo(
        "club", "Manage permissions and super admins", "إدارة الصلاحيات والمشرفين العامين"
    ),
    Perm.PIPELINE_REQUEST: PermInfo("dept", "Book and publish the department's events", "حجز فعاليات القسم ونشرها"),
    Perm.PIPELINE_BANS: PermInfo("club", "Close calendar days", "إغلاق أيام في التقويم"),
    Perm.PIPELINE_DESIGN: PermInfo("club", "Work Design's requests", "العمل على طلبات التصميم"),
    Perm.PIPELINE_LOGISTICS: PermInfo("club", "Work Logistics' requests", "العمل على طلبات اللوجستيات"),
    Perm.PIPELINE_MEDIA: PermInfo("club", "Work Media's requests", "العمل على طلبات الإعلام"),
    Perm.PIPELINE_VIEW_ALL: PermInfo("club", "See all departments' requests", "عرض طلبات جميع الأقسام"),
    Perm.PIPELINE_EDIT_SUBMITTED: PermInfo(
        "dept", "Edit a submitted request's details", "تعديل تفاصيل طلب القسم بعد إرساله"
    ),
    Perm.PIPELINE_EDIT_ANY_REQUEST: PermInfo(
        "club", "Edit any department's submitted request", "تعديل أي طلب بعد إرساله"
    ),
    Perm.PIPELINE_REDATE: PermInfo("dept", "Change a request's dates", "تغيير تواريخ طلب القسم"),
    Perm.PIPELINE_REDATE_ANY: PermInfo("club", "Change any request's dates", "تغيير تواريخ أي طلب"),
    Perm.PIPELINE_OVERRIDE_LOCKOUT: PermInfo(
        "club", "Book or move within the lockout window", "الحجز أو النقل ضمن فترة القفل"
    ),
    Perm.PIPELINE_OVERRIDE_BOOKINGS: PermInfo(
        "club", "Book over days another event holds", "الحجز فوق أيام محجوزة لفعالية ثانية"
    ),
    Perm.PIPELINE_EDIT_CONFIRMATION: PermInfo(
        "club", "Edit Logistics' confirmation after it is done", "تعديل تأكيد اللوجستيات بعد إنهائه"
    ),
    Perm.PIPELINE_REOPEN_TASKS: PermInfo("club", "Reopen a finished team's task", "إعادة فتح مهمة فريق بعد إنهائها"),
    Perm.PIPELINE_EDIT_EVENT_SETTINGS: PermInfo(
        "dept", "Edit a pipeline draft event's settings", "تعديل إعدادات مسودة الفعالية في المسار"
    ),
    Perm.PIPELINE_EDIT_PUBLISHED: PermInfo(
        "dept", "Amend a published event from the pipeline", "تعديل فعالية منشورة من المسار"
    ),
    Perm.PIPELINE_PUBLISH_EARLY: PermInfo(
        "club", "Publish a request before all teams finish", "نشر طلب قبل إنهاء كل الفرق"
    ),
    Perm.PIPELINE_DELETE_ANY: PermInfo("club", "Cancel and delete any department's booking", "إلغاء وحذف حجز أي قسم"),
    Perm.PIPELINE_ANSWER_EXCEPTIONS: PermInfo(
        "club", "Answer requests for closed or late days", "الرد على طلبات الاستثناء للأيام المغلقة أو القريبة"
    ),
    Perm.KPI_VIEW: PermInfo("club", "See the teams' delivery points", "عرض نقاط تسليم الفرق"),
    Perm.KPI_TARGETS: PermInfo("club", "Set departments' monthly target points", "تحديد نقاط الهدف الشهري للأقسام"),
    Perm.MAGAZINES_MANAGE: PermInfo("club", "Manage club magazines", "إدارة مجلات النادي"),
    Perm.PROJECTS_REVIEW: PermInfo(
        "dept", "Review projects from the department's events", "مراجعة مشاريع فعاليات القسم"
    ),
    Perm.PROJECTS_REVIEW_ALL: PermInfo("club", "Review projects from every department", "مراجعة مشاريع كل الأقسام"),
    Perm.PROJECTS_HIDE: PermInfo(
        "dept", "Hide the department's projects from the gallery", "إخفاء مشاريع القسم من المعرض"
    ),
    Perm.PROJECTS_INTAKE: PermInfo(
        "dept", "Choose which of the department's events take projects", "تحديد فعاليات القسم اللي تستقبل مشاريع"
    ),
    Perm.PROJECTS_FEATURE: PermInfo(
        "club", "Feature projects at the top of the gallery", "تمييز المشاريع في أعلى المعرض"
    ),
    Perm.PROJECTS_DELETE: PermInfo("club", "Delete any project", "حذف أي مشروع"),
    Perm.UPLOADS: PermInfo("club", "Upload images and files", "رفع الصور والملفات"),
    Perm.CACHE_RESET: PermInfo("club", "Reset the leaderboard's cache", "تحديث ذاكرة لوحة الصدارة"),
    Perm.FORMS_ADMIN: PermInfo("club", "Maintain Google Forms syncing", "صيانة مزامنة نماذج Google"),
    Perm.SETTINGS_TEMPLATE_FORM: PermInfo("club", "See the form template", "عرض قالب النموذج"),
    Perm.SETTINGS_EXPIRY_REMINDER: PermInfo(
        "club", "Turn the account expiry reminder on or off", "تشغيل تذكير انتهاء الحسابات وإيقافه"
    ),
    Perm.SETTINGS_PROJECT_GALLERY: PermInfo(
        "club", "Turn the project gallery on or off", "تشغيل معرض المشاريع وإيقافه"
    ),
}

# Everyone on the current roster has these, with no assignment or grant.
STAFF_BASICS: frozenset[Perm] = frozenset({Perm.ADMIN_ACCESS, Perm.EVENTS_VIEW, Perm.CLUB_STRUCTURE_VIEW, Perm.UPLOADS})

# The roles that get shared and department permissions. Plain members get grants.
OFFICER_ROLES: frozenset[str] = frozenset({"leader", "vp"})

# What the leaders and VPs of each pipeline team's department get, on top of the
# shared and department permissions. The team is found by name (app/DB/pipeline_teams.py).
TEAM_PERMISSIONS: dict[PipelineTeam, frozenset[Perm]] = {
    PipelineTeam.DESIGN: frozenset({Perm.PIPELINE_DESIGN}),
    PipelineTeam.LOGISTICS: frozenset(
        {Perm.PIPELINE_LOGISTICS, Perm.PIPELINE_BANS, Perm.PIPELINE_DELETE_ANY, Perm.PIPELINE_ANSWER_EXCEPTIONS}
    ),
    PipelineTeam.MEDIA: frozenset(
        {
            Perm.PIPELINE_MEDIA,
            Perm.EVENTS_MEDIA_UPLOAD,
            Perm.EMAILS_DIRECT,
            Perm.EMAILS_BLAST,
            Perm.EMAILS_LOGS,
            Perm.NOTIFICATIONS_BROADCAST,
        }
    ),
}


def parse(keys) -> frozenset[Perm]:
    """The known permissions among ``keys``; unknown ones (e.g. a removed key still in the database) are dropped."""
    known = {p.value for p in Perm}
    return frozenset(Perm(k) for k in keys if k in known)


# Kept as a key for old assignments; it can no longer be assigned or granted.
SUPER_ADMIN_ONLY = frozenset({Perm.EVENTS_DELETE})
