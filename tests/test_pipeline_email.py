"""Every pipeline email kind renders in the one layout, with what it was given."""

import datetime

import pytest

from app.DB.schema import PipelineNotificationKind as Kind
from app.services import pipeline_email


def test_every_kind_has_copy():
    assert set(pipeline_email.COPY) >= {k for k in Kind if k not in (Kind.DATES_BANNED, Kind.TASK_DONE)}


@pytest.mark.parametrize("kind", list(pipeline_email.COPY))
def test_each_kind_renders(kind):
    body = pipeline_email.render(
        pipeline_email.Content(
            kind=kind,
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
    )
    assert pipeline_email.COPY[kind].heading in body
    assert "ورشة &lt;Flutter&gt;" in body
    assert "الاثنين 14 ديسمبر ← الثلاثاء 15 ديسمبر" in body
    assert "قسم التصميم" in body and "قاعة 104" in body and "سطر<br>سطر" in body
    assert 'href="https://admin.example/pipeline/requests/r1"' in body


def test_subject_names_the_event():
    assert pipeline_email.subject(Kind.RETURNED, "ورشة") == "رجع طلبكم للتعديل · ورشة"
