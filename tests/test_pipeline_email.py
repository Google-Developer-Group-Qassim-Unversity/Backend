"""Every pipeline email kind renders in the shared layout, with what it was given."""

import datetime

import pytest

from app.DB.schema import PipelineNotificationKind as Kind
from app.services import pipeline_email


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
    assert copy.heading in body and copy.ask in body
    assert ("linear-gradient" in body) == copy.your_turn  # the ribbon means it's the reader's turn
    assert body.count("<a ") == 1
    assert "ورشة &lt;Flutter&gt;" in body
    assert "الاثنين 14 إلى الثلاثاء 15 ديسمبر" in body
    assert "قسم التصميم" in body and "قاعة 104" in body and "سطر<br>سطر" in body
    assert 'href="https://admin.example/pipeline/requests/r1"' in body


def test_subject_names_the_event():
    assert pipeline_email.subject(Kind.RETURNED, "ورشة") == "رجع طلبكم للتعديل · ورشة"


def test_a_range_across_months_names_both():
    text = pipeline_email.date_range(datetime.date(2026, 12, 31), datetime.date(2027, 1, 1))
    assert text == "الخميس 31 ديسمبر إلى الجمعة 1 يناير"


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
    assert "الاثنين 14 إلى الثلاثاء 15 ديسمبر" in body and "الاثنين 21 إلى الثلاثاء 22 ديسمبر" in body
    assert "طلاب وطالبات" in body and "ورشة" in body and "نعم" in body and "الاثنين 21 ديسمبر: حضوري" in body
    assert not any(raw in body for raw in ("mixed", "on_site", "901", "906", "secret-id", "meet_event_id"))


def test_losing_the_dates_says_whether_the_request_was_cancelled_too():
    draft, cancelled = _render(Kind.OVERRIDDEN), _render(Kind.OVERRIDDEN, cancelled=True)
    assert "احجزوا تواريخ جديدة" in draft
    assert "احجزوا تواريخ جديدة" not in cancelled and "انلغى طلبكم" in cancelled
    assert "انلغى" in pipeline_email.subject(Kind.OVERRIDDEN, "ورشة", cancelled=True)
