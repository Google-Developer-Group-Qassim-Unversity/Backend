from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import event
from http import HTTPStatus
from httpx import Response

from app.DB.forms import set_google_form
from app.DB.schema import Forms, FormType


def assert_2xx(response: Response):
    assert 200 <= response.status_code <= 299, "\n".join(
        [
            "\nAssertion failed:",
            "\tExpected: 2xx",
            f"\tActual:   {response.status_code} {HTTPStatus(response.status_code).name}",
            f"\tResponse body: {response.text}",
        ]
    )


def assert_forbidden(response: Response):
    assert response.status_code == 403, "\n".join(
        [
            "\nAssertion failed:",
            "\tExpected: 403 Forbidden",
            f"\tActual:   {response.status_code} {HTTPStatus(response.status_code).name}",
            f"\tResponse body: {response.text}",
        ]
    )


def assert_not_found(response: Response):
    assert response.status_code == 404, "\n".join(
        [
            "\nAssertion failed:",
            "\tExpected: 404 Not Found",
            f"\tActual:   {response.status_code} {HTTPStatus(response.status_code).name}",
            f"\tResponse body: {response.text}",
        ]
    )


def assert_unprocessable(response: Response):
    assert response.status_code == 422, "\n".join(
        [
            "\nAssertion failed:",
            "\tExpected: 422 Unprocessable Content",
            f"\tActual:   {response.status_code} {HTTPStatus(response.status_code).name}",
            f"\tResponse body: {response.text}",
        ]
    )


def assert_conflict(response: Response):
    assert response.status_code == 409, "\n".join(
        [
            "\nAssertion failed:",
            "\tExpected: 409 Conflict",
            f"\tActual:   {response.status_code} {HTTPStatus(response.status_code).name}",
            f"\tResponse body: {response.text}",
        ]
    )


def assert_bad_request(response: Response):
    assert response.status_code == 400, "\n".join(
        [
            "\nAssertion failed:",
            "\tExpected: 400 Bad Request",
            f"\tActual:   {response.status_code} {HTTPStatus(response.status_code).name}",
            f"\tResponse body: {response.text}",
        ]
    )


def semester_id_on(session, day: str) -> str:
    """The semester an event ending on ``day`` (YYYY-MM-DD) is filed under.

    For tests that insert ``Events`` rows directly instead of going through the
    API, which would assign the semester itself.
    """
    from datetime import date

    from app.DB.semesters import get_semester_started_by

    semester = get_semester_started_by(session, date.fromisoformat(day))
    assert semester is not None, f"no seeded semester had started by {day}"
    return semester.id


def link_google_form(session, form_id: int, google_form_id: str) -> None:
    """Link a form to a Google Form in the database, as attaching one does."""
    form = session.get(Forms, form_id)
    set_google_form(
        session,
        form,
        form_type=FormType.GOOGLE,
        google_form_id=google_form_id,
        google_watch_id=None,
        google_responders_url=None,
        admin_google_email=None,
    )
    session.commit()


@contextmanager
def count_reads(session) -> Iterator[list[str]]:
    """The SELECTs sent to the database inside the block."""
    reads: list[str] = []

    def capture(_connection, _cursor, statement: str, *_args) -> None:
        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
            reads.append(statement)

    bind = session.get_bind()
    event.listen(bind, "before_cursor_execute", capture)
    try:
        yield reads
    finally:
        event.remove(bind, "before_cursor_execute", capture)
