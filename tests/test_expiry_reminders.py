"""The account expiry reminder (GDG-51): who gets one, when, how often, and what the switch controls."""

import asyncio
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

import app.semesters
from app.DB import expiry_reminders as queries
from app.DB.schema import EmailJobs, EmailLogs, ExpiryReminders, MemberProfiles, SemesterTerm, Semesters
from app.services import event_pipeline_clock as clock
from app.services import expiry_reminders as service
from app.services.permissions.catalogue import Perm
from tests.access_support import Club

# 17:00 in Riyadh, in the semester ``semester`` adds: the first of Hijri 1452.
NOW = datetime(2030, 10, 1, 14, 0)


class ClerkUsers:
    """Answers GET /users with the users added here."""

    def __init__(self, outbound):
        self.outbound, self.users = outbound, []
        self.answer()

    def answer(self):
        self.outbound.stub("/v1/users", method="GET", json=self.users)

    def add(self, user_id: str, *emails: tuple[str, str], google: str | None = None):
        self.users = [u for u in self.users if u["id"] != user_id]
        self.users.append(
            {
                "id": user_id,
                "primary_email_address_id": "e0",
                "email_addresses": [
                    {
                        "id": f"e{i}",
                        "email_address": address,
                        "verification": {"status": "verified", "strategy": strategy},
                    }
                    for i, (address, strategy) in enumerate(emails)
                ],
                "external_accounts": [
                    {"provider": "oauth_google", "email_address": google, "verification": {"status": "verified"}}
                ]
                if google
                else [],
            }
        )
        self.answer()


@pytest.fixture
def now(monkeypatch):
    """The clock, which a test moves by setting ``now["at"]``."""
    time = {"at": NOW}
    monkeypatch.setattr(clock, "now", lambda: time["at"])
    monkeypatch.setattr(app.semesters, "today", lambda: clock.today())
    return time


@pytest.fixture
def club(db_session, client, now):
    db_session.add(
        Semesters(
            term=SemesterTerm.FIRST,
            hijri_year=1452,
            academic_year_start=2030,
            start_date=datetime(2030, 8, 25).date(),
            end_date=datetime(2031, 1, 5).date(),
        )
    )
    db_session.flush()
    return Club(db_session, client)


@pytest.fixture
def clerk(outbound, monkeypatch):
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_expiry")
    monkeypatch.setenv("MEMBER_APP_URL", "https://gdg-q.test")
    return ClerkUsers(outbound)


@pytest.fixture
def student(club, clerk, db_session):
    """Makes a member who signs in as <uni id>@qu.edu.sa and nothing else."""

    def make(uni_id: str, level: int | None = None, **fields):
        member = club.person()
        member.uni_id, member.uni_level, member.clerk_user_id = uni_id, level, f"user_{uni_id}"
        member.email = f"{uni_id}@personal.test"
        for key, value in fields.items():
            setattr(member, key, value)
        db_session.commit()
        clerk.add(member.clerk_user_id, (f"{uni_id}@qu.edu.sa", "email_code"))
        return member

    return make


@pytest.fixture
def switched_on(club, db_session):
    admin = club.super_admin(club.person())
    queries.set_switch(db_session, True, admin.id, NOW)
    db_session.commit()
    return admin


def run() -> int:
    return asyncio.run(service.run_if_due())


# ---------- who ----------


@pytest.mark.parametrize(
    ("uni_id", "level", "expected"),
    [
        ("481100001", None, True),  # ninth semester
        ("491100001", None, False),  # seventh
        ("491100002", 8, True),  # says they are further along
        ("521100001", 11, True),  # says they graduated
        ("521100002", 1, False),
        ("531100001", None, False),  # not admitted yet: not an admission year
        ("111100001", None, False),
        (None, None, False),
    ],
)
def test_near_graduation(club, db_session, uni_id, level, expected):
    member = club.person()
    member.uni_id, member.uni_level = uni_id, level
    semester = app.semesters.current_semester(db_session)
    assert semester is not None and semester.hijri_year == 1452
    assert service.near_graduation(member, None, semester) is expected


def test_a_card_that_says_graduate_counts(club, student, db_session):
    member = student("521100001", 1)
    assert service.count_reach(db_session) == 0
    db_session.add(MemberProfiles(member_id=member.id, uuid="expiry-card", user_status="graduate"))
    db_session.commit()
    assert service.count_reach(db_session) == 1


@pytest.mark.parametrize(
    ("emails", "google"),
    [
        ([("481100001@qu.edu.sa", "email_code"), ("me@gmail.com", "from_oauth_google")], None),
        ([("481100001@qu.edu.sa", "email_code")], "me@gmail.com"),
        ([("me@gmail.com", "from_oauth_google")], None),
    ],
)
def test_a_personal_sign_in_is_left_alone(student, clerk, db_session, emails, google):
    member = student("481100001")
    assert service.count_reach(db_session) == 1
    clerk.add(member.clerk_user_id, *emails, google=google)
    assert service.count_reach(db_session) == 0


def test_a_university_google_account_is_not_a_personal_one(student, clerk, db_session):
    member = student("481100001")
    clerk.add(member.clerk_user_id, ("481100001@qu.edu.sa", "from_oauth_google"), google="481100001@qu.edu.sa")
    assert service.count_reach(db_session) == 1


# ---------- the run ----------


def test_off_by_default_sends_nothing(student, db_session, outbound):
    student("481100001")
    assert queries.get_switch(db_session).enabled == 0
    assert run() == 0
    assert outbound.emails == []


def test_a_reminder_goes_to_the_personal_address_once(student, switched_on, db_session, outbound, now):
    member = student("481100001")
    student("511100001")
    assert run() == 1
    email = outbound.one_email()
    assert email.recipients == ["481100001@personal.test"]
    assert email.subject == service.SUBJECT
    assert "https://gdg-q.test/profile" in email.html

    db_session.expire_all()
    log = db_session.scalars(select(EmailLogs).where(EmailLogs.member_id == member.id)).one()
    job = db_session.get(EmailJobs, log.job_id)
    assert (log.sent_by, job.total, job.succeeded) == (switched_on.id, 1, 1)

    now["at"] = NOW + timedelta(hours=1)
    assert run() == 0
    now["at"] = NOW + timedelta(days=1)
    assert run() == 0
    assert len(outbound.emails) == 1


def test_no_personal_address_means_the_university_one(student, switched_on, outbound):
    student("481100001", email=None)
    assert run() == 1
    assert outbound.one_email().recipients == ["481100001@qu.edu.sa"]


def test_three_reminders_a_semester_apart_then_none(student, switched_on, outbound, now):
    student("481100001")
    sent = []
    for day in range(0, 800, 40):
        now["at"] = NOW + timedelta(days=day)
        if run():
            sent.append(day)
    assert sent == [0, 120, 240]
    assert len(outbound.emails) == 3


def test_connecting_stops_the_next_one(student, switched_on, clerk, outbound, now):
    member = student("481100001")
    assert run() == 1
    clerk.add(member.clerk_user_id, ("481100001@qu.edu.sa", "email_code"), google="me@gmail.com")
    now["at"] = NOW + timedelta(days=130)
    assert run() == 0
    assert len(outbound.emails) == 1


@pytest.mark.parametrize("hour", [5, 12, 19])
def test_only_in_the_afternoon(student, switched_on, outbound, now, hour):
    student("481100001")
    now["at"] = NOW.replace(hour=hour)  # 08:00, 15:00 and 22:00 in Riyadh
    assert run() == 0
    now["at"] = NOW + timedelta(days=1)
    assert run() == 1


def test_the_rest_wait_for_the_next_day(student, switched_on, outbound, now, monkeypatch):
    monkeypatch.setattr(service, "DAILY_LIMIT", 2)
    for i in range(3):
        student(f"48110000{i}")
    assert run() == 2
    now["at"] = NOW + timedelta(days=1)
    assert run() == 1
    assert len({email.recipients[0] for email in outbound.emails}) == 3


def test_a_failed_send_is_tried_again_the_next_day(student, switched_on, db_session, outbound, now):
    student("481100001")
    outbound.fail_emails(RuntimeError("refused"))
    assert run() == 0
    outbound.fail_emails(None)
    now["at"] = NOW + timedelta(days=1)
    assert run() == 1


def test_a_send_that_timed_out_is_not_repeated(student, switched_on, outbound, now):
    student("481100001")
    outbound.fail_emails(TimeoutError())
    assert run() == 0
    outbound.fail_emails(None)
    now["at"] = NOW + timedelta(days=1)
    assert run() == 0


def test_clerk_down_leaves_the_run_for_later(student, switched_on, clerk, outbound, now):
    student("481100001")
    outbound.stub("/v1/users", method="GET", status_code=500)
    with pytest.raises(HTTPException):
        run()
    clerk.answer()
    now["at"] = NOW + timedelta(minutes=5)
    assert run() == 1


def test_turning_it_off_stops_a_run_halfway(student, switched_on, db_session, outbound, monkeypatch):
    for i in range(3):
        student(f"48110000{i}")
    send = service._send

    async def send_then_turn_off(session, *args):
        await send(session, *args)
        queries.set_switch(session, False, switched_on.id, NOW)
        session.commit()

    monkeypatch.setattr(service, "_send", send_then_turn_off)
    assert run() == 1
    assert len(outbound.emails) == 1


# ---------- the switch and the notice ----------


def test_the_switch_and_its_number(club, student, db_session):
    student("481100001")
    client = club.sign_in(club.super_admin(club.person()))
    assert client.get("/expiry-reminder").json() == {"enabled": False, "changed_at": None, "reach": 1}
    body = client.put("/expiry-reminder", json={"enabled": True}).json()
    assert (body["enabled"], body["reach"]) == (True, 1)
    assert client.put("/expiry-reminder", json={"enabled": False}).json()["enabled"] is False
    assert db_session.scalars(select(ExpiryReminders)).all() == []


def test_the_number_is_unknown_when_clerk_is_down(club, student, outbound):
    student("481100001")
    outbound.stub("/v1/users", method="GET", status_code=500)
    client = club.sign_in(club.super_admin(club.person()))
    body = client.get("/expiry-reminder").json()
    assert (body["enabled"], body["reach"]) == (False, None)


def test_the_switch_needs_its_permission(club):
    department = club.department("Expiry")
    leader = club.join(club.person(), department, "leader", semester=app.semesters.current_semester(club.session))
    assert club.sign_in(leader).get("/expiry-reminder").status_code == 403
    club.department_permission(department, Perm.SETTINGS_EXPIRY_REMINDER)
    assert club.sign_in(leader).get("/expiry-reminder").status_code == 200


def test_the_notice_follows_the_switch_and_the_rule(club, student, db_session):
    final_year, newcomer = student("481100001"), student("511100001")
    assert club.sign_in(final_year).get("/expiry-reminder/me").json() == {"show": False}
    queries.set_switch(db_session, True, final_year.id, NOW)
    db_session.commit()
    assert club.sign_in(final_year).get("/expiry-reminder/me").json() == {"show": True}
    assert club.sign_in(newcomer).get("/expiry-reminder/me").json() == {"show": False}
