"""Reminds members to connect a personal Google account before their university email ends (GDG-51).

Nobody tells the club when the university closes an account, or when a member
graduates. What it has is the university ID, which starts with the Hijri year
they were admitted, and the level or "graduate" they typed themselves. So the
rule is "in their last year or past it", and nothing here states a date.

Who is reminded: a member near graduation (``near_graduation``) whose only way
in is their university email, by what Clerk says at that moment. Connecting a
personal account is therefore what stops the emails.

When: up to ``MAX_REMINDERS`` emails, ``DAYS_BETWEEN`` apart, about one a
semester. A run happens once a day, in the afternoon in Riyadh, from the same
timer as the events pipeline (``pipeline_sweep.sweep_forever``), and only while
the switch (``automatic_emails``) is on. The Website's notice follows the same
switch and the same rule. See ``docs/EXPIRY_REMINDER.md``.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import config
from app.DB import email_jobs as job_queries
from app.DB import emails as email_queries
from app.DB import expiry_reminders as queries
from app.DB.main import db_session
from app.DB.schema import EmailJobsType, EmailLogsEmailType, EmailProvider, Members, Semesters, SemesterTerm
from app.exceptions import GatewayTimeout
from app.semesters import CLUB_TIMEZONE, current_semester
from app.services import clerk_api, system_email
from app.services import event_pipeline_clock as clock
from app.services.email_capacity import get_from_address
from app.services.email_gateway import call_direct_email_api
from app.services.job_tracker import EMAIL_JOB_QUERIES, job_boundary
from app.services.system_email import SystemEmail

logger = logging.getLogger(__name__)

# The second semester of the fourth year. Longer degrees hear about it early, which costs them nothing.
LAST_YEAR_TERM = 8
# What the Website's onboarding stores as the level of someone who said they graduated.
GRADUATED_LEVEL = 11
# IDs that start with anything older are staff numbers and typos, not admission years.
OLDEST_ADMISSION_YEAR = 1430

MAX_REMINDERS = 3
DAYS_BETWEEN = 120
# Riyadh hours a run may start in, and how many emails it sends: the club's Gmail stops at 500 a day.
RUN_HOURS = range(16, 22)
DAILY_LIMIT = 100

SUBJECT = "اربط حساب Google قبل ما ينتهي بريدك الجامعي"


@dataclass(frozen=True)
class Due:
    member_id: int
    clerk_user_id: str
    email: str | None
    number: int


def terms_since_admission(uni_id: str | None, semester: Semesters) -> int | None:
    """1 in the first semester after admission, 2 in the second, 3 a year in. None when the ID doesn't say."""
    if uni_id is None or len(uni_id) != 9 or not uni_id.isdigit():
        return None
    admitted = 1400 + int(uni_id[:2])
    if not OLDEST_ADMISSION_YEAR <= admitted <= semester.hijri_year:
        return None
    return (semester.hijri_year - admitted) * 2 + (1 if semester.term == SemesterTerm.FIRST else 2)


def near_graduation(member: Members, card_status: str | None, semester: Semesters | None) -> bool:
    if card_status == "graduate" or (member.uni_level or 0) >= LAST_YEAR_TERM:
        return True
    terms = terms_since_admission(member.uni_id, semester) if semester else None
    return terms is not None and terms >= LAST_YEAR_TERM


def get_due(session: Session, now: datetime) -> list[Due]:
    """Members whose next reminder is due, before Clerk says who has connected an account already."""
    semester = current_semester(session)
    sent = queries.get_sent(session)
    due = []
    for member, card_status in queries.get_signed_in_members(session):
        number, sent_at = sent.get(member.id, (0, None))
        if number >= MAX_REMINDERS or (sent_at and now - sent_at < timedelta(days=DAYS_BETWEEN)):
            continue
        if member.clerk_user_id and near_graduation(member, card_status, semester):
            due.append(Due(member.id, member.clerk_user_id, member.email, number + 1))
    return due


def only_university_sign_in(due: list[Due]) -> list[tuple[Due, str]]:
    """Those whose only way in is their university email, each with the address to write to.

    That is the personal address they gave the club when there is one: it still works after the other ends.
    """
    users = clerk_api.get_users([d.clerk_user_id for d in due])
    found = []
    for item in due:
        user = users.get(item.clerk_user_id)
        if user and user.primary_email and user.is_university_id_account and not user.has_personal_sign_in:
            found.append((item, item.email or user.primary_email))
    return found


def count_reach(session: Session) -> int:
    """How many members would get an email if it were on right now."""
    return len(only_university_sign_in(get_due(session, clock.now())))


def show_notice(session: Session, member: Members) -> bool:
    """Whether the Website should show ``member`` its notice. It checks their sign-in itself."""
    if not queries.get_switch(session).enabled:
        return False
    return near_graduation(member, queries.get_card_status(session, member.id), current_semester(session))


def render() -> str:
    return system_email.render(
        SystemEmail(
            art="key",
            title="حسابك في GDG القصيم",
            heading="حافظ على حسابك بعد التخرج",
            ask="اربط حساب Google شخصي، وتقدر تدخل فيه بعد ما ينتهي بريدك الجامعي.",
            detail="الحين تدخل ببريدك الجامعي بس، وهو ينتهي بعد التخرج. "
            "إذا ربطت حسابك الشخصي تبقى لك نقاطك وفعالياتك وبطاقتك.",
            button="اربط حساب Google",
            link=f"{config.MEMBER_APP_URL}/profile",
            recipient="مجتمع GDG القصيم",
            english="Your university email ends after graduation. Connect a personal Google account to keep your "
            "GDG Qassim account.",
        )
    )


def _take_run() -> tuple[int, list[tuple[Due, str]]] | None:
    """Today's emails and whose switch they go out under, if it is time and no worker has taken the run."""
    now = clock.now()
    if now.replace(tzinfo=UTC).astimezone(CLUB_TIMEZONE).hour not in RUN_HOURS:
        return None
    with db_session() as session:
        switch = queries.claim_run(session, clock.today())
        if switch is None or switch.changed_by is None:
            return None
        # Clerk is asked before the commit, so a run that couldn't reach it is taken again at the next tick.
        batch = only_university_sign_in(get_due(session, now))[:DAILY_LIMIT]
        turned_on_by = switch.changed_by
        session.commit()
    return turned_on_by, batch


async def run_if_due() -> int:
    """The day's run, if it is still to be done. Returns how many emails went out."""
    run = await run_in_threadpool(_take_run)
    if run is None or not run[1]:
        return 0
    turned_on_by, batch = run
    html = render()
    with db_session() as session:
        job = job_queries.create_job(
            session, EmailJobsType.DIRECT_EMAIL, turned_on_by, total=len(batch), subject=SUBJECT
        )
        job_id = job.id
    sent = 0
    with job_boundary(job_id, EMAIL_JOB_QUERIES) as (tracker, session):
        for due, address in batch:
            if not queries.get_switch(session).enabled:
                logger.info("The account expiry reminder was turned off after %d of %d", sent, len(batch))
                break
            with tracker.recipient(address):
                await _send(session, due, address, html, turned_on_by, job_id)
                sent += 1
    logger.info("Account expiry reminder: %d of %d sent", sent, len(batch))
    return sent


async def _send(session: Session, due: Due, address: str, html: str, turned_on_by: int, job_id: int) -> None:
    # Written first: if the process dies mid-send, the member misses one reminder rather than getting two.
    queries.add_reminder(session, due.member_id, due.number, clock.now())
    session.commit()
    from_address = get_from_address()
    try:
        await call_direct_email_api(
            address, SUBJECT, html, [], EmailProvider.GOOGLE, from_address, on_behalf_of=turned_on_by
        )
    except GatewayTimeout:
        raise  # It may have gone out, so it counts as sent.
    except Exception:
        queries.delete_reminder(session, due.member_id, due.number)
        session.commit()
        raise
    email_queries.create_email_log(
        session,
        job_id=job_id,
        sent_by=turned_on_by,
        from_address=from_address.value,
        email_type=EmailLogsEmailType.DIRECT,
        member_id=due.member_id,
        recipient_count=1,
        data={"subject": SUBJECT, "html_content": html, "recipient": {"name": None, "email": address}},
    )
    session.commit()
