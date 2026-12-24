"""Every pipeline email kind renders in the shared layout, with what it was given."""

import datetime

import pytest

from app.DB.schema import PipelineNotificationKind as Kind
from app.DB.schema import PipelineTeam as Team
from app.services import pipeline_email
from app.services.email_delivery import EMAIL_ART_DIR, _build_blast_message


def test_every_kind_has_copy():
    assert set(pipeline_email.COPY) >= {k for k in Kind if k not in (Kind.DATES_BANNED, Kind.TASK_DONE)}


def _render(kind, **extra):
    base = {
        "title": "ورشة",
        "requester": "الفعاليات",
        "recipient": "التصميم",
        "start": None,
        "end": None,
        "link": "https://admin.example/pipeline/requests/r1",
    }
    return pipeline_email.render(pipeline_email.Content(kind=kind, **(base | extra)))


def _subject(kind, **extra):
    base = {"title": "ورشة", "requester": "", "recipient": "", "start": None, "end": None, "link": ""}
    return pipeline_email.subject(pipeline_email.Content(kind=kind, **(base | extra)))


@pytest.mark.parametrize("kind", list(pipeline_email.COPY))
def test_each_kind_renders(kind):
    body = _render(
        kind,
        title="ورشة <Flutter>",
        requester="الفعاليات",
        recipient="التصميم",
        start=datetime.date(2026, 12, 14),
        end=datetime.date(2026, 12, 15),
        link="https://admin.example/pipeline/requests/r1",
        note="سطر\nسطر",
        changes=({"field": "room", "from": "قاعة 104", "to": "المسرح"},),
        reason="سبب",
        by="سارة",
    )
    copy = pipeline_email.COPY[kind]
    assert copy.ask in body
    assert f'src="cid:{copy.art}"' in body and (EMAIL_ART_DIR / f"{copy.art}.png").is_file()
    assert body.count("<a ") == 1
    assert "ورشة &lt;Flutter&gt;" in body
    assert "قسم التصميم" in body and "بدل قاعة 104" in body and "سطر<br>سطر" in body
    assert 'href="https://admin.example/pipeline/requests/r1"' in body


def test_subject_names_the_event():
    assert _subject(Kind.RETURNED) == "رجع طلبكم للتعديل · ورشة"
    room = {"field": "room", "from": "قاعة 104", "to": "المسرح"}
    assert _subject(Kind.TASK_REOPENED, changes=(room,)) == "تغيير في القاعة · ورشة"


@pytest.mark.parametrize(
    ("end", "text"),
    [
        (datetime.date(2026, 12, 30), "30 ديسمبر"),
        (datetime.date(2026, 12, 31), "30 و31 ديسمبر"),
        (datetime.date(2027, 1, 2), "30 ديسمبر إلى 2 يناير"),
    ],
)
def test_date_ranges(end, text):
    assert pipeline_email.date_range(datetime.date(2026, 12, 30), end) == text


def test_the_heading_names_what_changed():
    room = {"field": "room", "from": "قاعة 104", "to": "المسرح"}
    venue = {"field": "venue", "from": None, "to": "كلية الحاسب"}
    time = {"field": "daily_start_time", "from": "10:00:00", "to": "11:00:00"}
    assert "تغيير في القاعة والمكان" in _render(Kind.TASK_REOPENED, changes=(room, venue))
    assert "تغيّرت تفاصيل الفعالية" in _render(Kind.TASK_REOPENED, changes=(room, venue, time))
    assert "تأكدت فعاليتكم مع تغيير في القاعة" in _render(Kind.CONFIRMATION_CHANGED, changes=(room,))
    assert "البوستر يحتاج تعديل" in _render(Kind.TASK_REOPENED, team=Team.DESIGN, note="البوستر ناقص")


def test_each_team_is_told_its_own_work():
    asks = {_render(Kind.TASK_REOPENED, team=team, note="ملاحظة") for team in Team}
    assert len(asks) == len(Team)
    assert "صمّموا البوستر" in _render(Kind.REQUEST_RECEIVED, team=Team.DESIGN)


def test_the_pictures_travel_inside_the_email():
    body = _render(Kind.READY_TO_PUBLISH) + '<img src="cid:not-ours">'
    message = _build_blast_message("club@example.com", ["a@example.com"], body, "s", None, [])
    pictures = {p["Content-ID"]: p for p in message.walk() if p.get_content_maintype() == "image"}
    assert set(pictures) == {"<ready>", "<logo>"}
    assert all(p.get_content_disposition() == "inline" for p in pictures.values())
    assert message.get_body(("html",)) is not None


def test_changes_read_as_words_not_stored_values():
    """An amendment's changes come straight off the request: enums, ids and nulls."""
    body = _render(
        Kind.REQUEST_AMENDED,
        changes=(
            {"field": "start_date", "from": "2026-12-14", "to": "2026-12-21"},
            {"field": "end_date", "from": "2026-12-15", "to": "2026-12-22"},
            {"field": "audience", "from": "male", "to": "mixed"},
            {"field": "event_type", "from": None, "to": "workshop"},
            {"field": "is_official", "from": False, "to": True},
            {"field": "day_modes", "from": None, "to": {"2026-12-21": "on_site"}},
            {"field": "points_tier", "from": [901, 902], "to": [903, 904]},
            {"field": "partners", "from": [905], "to": [905, 906]},
            {"field": "meet_event_id", "from": "secret-id", "to": None},
        ),
    )
    assert "بدل 14 و15 ديسمبر" in body and "21 و22 ديسمبر" in body
    assert "طلاب وطالبات" in body and "ورشة" in body and "بدل غير رسمية" in body and "21 ديسمبر: حضوري" in body
    assert not any(raw in body for raw in ("mixed", "on_site", "901", "906", "secret-id", "meet_event_id"))


def test_losing_the_dates_says_whether_the_request_was_cancelled_too():
    draft, cancelled = _render(Kind.OVERRIDDEN), _render(Kind.OVERRIDDEN, cancelled=True)
    assert "اختاروا تواريخ جديدة" in draft
    assert "اختاروا تواريخ جديدة" not in cancelled and "انلغى طلبكم" in cancelled
    assert "انلغى" in _subject(Kind.OVERRIDDEN, cancelled=True)
