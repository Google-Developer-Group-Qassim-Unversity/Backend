"""Emails about a project: the decision, to the people who made it, and an edit after publishing, to its department."""

from sqlalchemy.orm import Session

from app.config import config
from app.DB import permissions as permission_queries
from app.DB.schema import Members, ProjectDecision, Projects
from app.semesters import current_semester
from app.services import system_email
from app.services.permissions.catalogue import Perm
from app.services.pipeline_notifications import PendingEmail, department_members
from app.services.projects import department_of, event_name, last_round
from app.services.system_email import Fact, Note, SystemEmail


def _pending(project: Projects, kind: str, to: list[Members], subject: str, email: SystemEmail, by: Members):
    addresses = list(dict.fromkeys(m.email for m in to if m.email and m.deleted_at is None))
    if not addresses:
        return None
    return PendingEmail(
        emails=addresses,
        subject=subject,
        html=system_email.render(email),
        sent_by_id=by.id,
        data={"project": {"project_id": project.id, "kind": kind}},
    )


def decision(project: Projects, reviewer: Members) -> PendingEmail | None:
    """An approval goes to everyone who made it, a rejection to the owner, who is the one to fix it."""
    review = last_round(project)
    assert review is not None and review.decision is not None
    team = f"فريق مشروع {project.name}"
    if review.decision == ProjectDecision.APPROVED:
        email = SystemEmail(
            art="accepted",
            title=project.name,
            heading="مشروعكم صار في المعرض",
            ask="شوفوه، وشاركوا رابطه مع اللي تبون.",
            button="شوف المشروع",
            link=f"{config.MEMBER_APP_URL}/projects/{project.id}",
            recipient=team,
            facts=(Fact("بدأ في", event_name(project)),),
            english="Your project was approved and is now in the GDG Qassim gallery.",
        )
        return _pending(
            project,
            "approved",
            [project.owner, *project.teammates],
            f"في المعرض الحين: {project.name}",
            email,
            reviewer,
        )
    department = department_of(project)
    email = SystemEmail(
        art="returned",
        title=project.name,
        heading="مشروعك يحتاج تعديل قبل النشر",
        ask="عدّله وارسله للمراجعة مرة ثانية.",
        button="عدّل المشروع",
        link=f"{config.MEMBER_APP_URL}/projects/{project.id}/edit",
        recipient=team,
        note=Note((department.ar_name or department.name) if department else None, review.reason or ""),
        english="Your project needs changes before it can be published. The reviewer's note is above.",
    )
    return _pending(project, "rejected", [project.owner], f"يحتاج تعديل: {project.name}", email, reviewer)


def edited(session: Session, project: Projects) -> PendingEmail | None:
    """To the department's reviewers only: a published project changed without going through them again."""
    department, semester = department_of(project), current_semester(session)
    if department is None or semester is None:
        return None
    holders = permission_queries.get_department_holders(session, semester.id, department.id, Perm.PROJECTS_REVIEW.value)
    reviewers = [member for member in department_members(session, department.id) if member.id in holders]
    email = SystemEmail(
        art="details",
        title=project.name,
        heading="تغيّر مشروع منشور في المعرض",
        ask="راجعوا التعديل. إذا ما يناسب المعرض تقدرون تخفونه.",
        button="راجع المشروع",
        link=f"{config.ADMIN_APP_URL}/projects/{project.id}",
        recipient=department.ar_name or department.name,
        facts=(Fact("صاحب المشروع", project.owner.public_name), Fact("بدأ في", event_name(project))),
        english="The owner edited a published project. The change is already live.",
    )
    return _pending(project, "edited", reviewers, f"تغيّر مشروع منشور: {project.name}", email, project.owner)
