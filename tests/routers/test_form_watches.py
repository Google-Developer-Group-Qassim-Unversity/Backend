"""Watch renewal, and the credential health check that would have caught the outage.

Both of these exist because of the same September 2026 incident: the club
refresh token expired (the OAuth client is in Testing publishing status, where
Google caps refresh tokens at seven days), every Google Forms sync started
failing, and the only visible symptom was a Starlette
`RuntimeError: Caught handled exception, but response already started.` on the
webhook path - with Sentry over quota, so nothing reported it at all.

Watches have the identical seven-day clock and no renewal existed, which is
the quieter half of the same problem: an expired watch stops notifying with no
error anywhere.
"""

from datetime import datetime
from types import SimpleNamespace

import pytest
from google.auth.exceptions import RefreshError, TransportError
from googleapiclient.errors import HttpError
from httplib2 import Response

from app.DB import forms as form_queries
from app.DB.schema import Events, EventsLocationType, EventsStatus, Forms, FormType
from app.exceptions import BadGateway, GoogleFormAuthExpired
from app.services.form_watches import GoogleFormWatches, RecordedFormWatches, renew_form_watches
from app.services.pipeline_sweep import sweep_once
from tests.utils import assert_2xx, semester_id_on
from tests.event_support import days


def make_linked_form(db_session, name: str, google_form_id: str, watch_id: str | None):
    event = Events(
        name=name,
        location_type=EventsLocationType.ONLINE,
        location="space",
        days=days(datetime(2026, 6, 29), datetime(2026, 6, 29)),
        semester_id=semester_id_on(db_session, "2026-06-29"),
        status=EventsStatus.PUBLISHED,
    )
    db_session.add(event)
    db_session.flush()
    form = Forms(event_id=event.id, form_type=FormType.GOOGLE, google_form_id=google_form_id, google_watch_id=watch_id)
    db_session.add(form)
    db_session.flush()
    db_session.commit()
    return form


@pytest.fixture
def watched_forms(db_session):
    return [
        make_linked_form(db_session, "watched one", "form-1", "watch-1"),
        make_linked_form(db_session, "watched two", "form-2", "watch-2"),
    ]


# ====================== the ordinary sweep ======================


def test_renews_every_registered_watch(db_session, watched_forms):
    watches = RecordedFormWatches()

    summary = renew_form_watches(db_session, watches)

    assert summary["renewed"] == 2
    assert summary["recreated"] == 0
    assert summary["failed"] == 0
    assert summary["aborted_reason"] is None
    assert watches.renewed == [("form-1", "watch-1"), ("form-2", "watch-2")]


def test_skips_forms_with_no_watch_registered(db_session, watched_forms):
    """A form that was never attached to Google has nothing to renew."""
    make_linked_form(db_session, "no watch", "form-3", None)
    make_linked_form(db_session, "not google", None, None)
    watches = RecordedFormWatches()

    summary = renew_form_watches(db_session, watches)

    assert summary["renewed"] == 2
    assert [form_id for form_id, _ in watches.renewed] == ["form-1", "form-2"]


# ====================== the expired-watch path ======================


def test_expired_watch_is_recreated_and_the_new_id_persisted(db_session, watched_forms):
    """Google answers NOT_FOUND once the seven days are up; renewing is no longer possible."""
    watches = RecordedFormWatches(expired={"watch-1"})

    summary = renew_form_watches(db_session, watches)

    assert summary["recreated"] == 1
    assert summary["renewed"] == 1
    assert watches.created == ["form-1"]

    db_session.expire_all()
    refreshed = form_queries.get_form_by_google_form_id(db_session, "form-1")
    assert refreshed.google_watch_id == "new-watch-1"
    assert refreshed.google_watch_id != "watch-1"


def test_recreated_watch_id_is_committed_not_left_dangling(db_session, watched_forms):
    """A watch live at Google but unsaved here would be recreated again next run, leaking the old one."""
    watches = RecordedFormWatches(expired={"watch-1", "watch-2"})

    renew_form_watches(db_session, watches)

    db_session.rollback()
    ids = {f.google_form_id: f.google_watch_id for f in form_queries.get_watched_forms(db_session)}
    assert ids["form-1"] == "new-watch-1"
    assert ids["form-2"] == "new-watch-2"


@pytest.mark.parametrize("env", ["staging", "development"])
def test_a_copy_of_production_renews_but_never_recreates(db_session, watched_forms, monkeypatch, env):
    """Google allows one watch per form: one made from staging would lock production out of its own form."""
    monkeypatch.setattr("app.services.form_watches.config", SimpleNamespace(ENV=env))
    watches = RecordedFormWatches(expired={"watch-1"})

    summary = renew_form_watches(db_session, watches)

    assert (summary["renewed"], summary["expired"], summary["recreated"], summary["failed"]) == (1, 1, 0, 0)
    assert watches.created == []
    db_session.expire_all()
    assert form_queries.get_form_by_google_form_id(db_session, "form-1").google_watch_id == "watch-1"


# ====================== once a day, from the sweep ======================


@pytest.fixture
def day(monkeypatch):
    """Freeze the sweep's clock: ``day(d, h)`` is December d at h:00 UTC."""

    def freeze(day: int, hour: int) -> None:
        monkeypatch.setattr("app.services.event_pipeline_clock.now", lambda: datetime(2026, 12, day, hour))

    return freeze


def test_the_sweep_renews_once_a_day(db_session, watched_forms, monkeypatch, day):
    watches = RecordedFormWatches()
    monkeypatch.setattr("app.services.form_watches.get_form_watches", lambda: watches)

    def sweep() -> int:
        result = sweep_once()
        assert result is not None
        return result.form_watches_renewed

    day(22, 9)
    assert sweep() == 2
    assert sweep() == 0
    day(22, 20)  # 23:00 in Riyadh, the same day
    assert sweep() == 0
    day(22, 21)  # midnight in Riyadh
    assert sweep() == 2
    assert sweep() == 0
    assert len(watches.renewed) == 4


def test_a_failed_renewal_does_not_fail_the_sweep(db_session, watched_forms, monkeypatch, day):
    def broken():
        raise RuntimeError("no Google settings")

    monkeypatch.setattr("app.services.form_watches.get_form_watches", broken)
    day(22, 9)

    result = sweep_once()

    assert result is not None and result.form_watches_renewed == 0


# ====================== failure policy ======================


def test_dead_credential_aborts_the_sweep_instead_of_failing_every_form(db_session, watched_forms):
    """One club-wide token: form 2 would fail identically, so there is no point asking."""
    watches = RecordedFormWatches(fail_renew_with=GoogleFormAuthExpired("form-1"))

    summary = renew_form_watches(db_session, watches)

    assert summary["aborted_reason"] is not None
    assert summary["renewed"] == 0
    assert summary["failed"] == 0
    assert len(summary["results"]) == 1
    assert summary["results"][0]["outcome"] == "aborted"


def test_one_forms_failure_does_not_stop_the_others(db_session, watched_forms):
    """Unlike a dead credential, a per-form error says nothing about the next form."""

    class FlakyWatches(RecordedFormWatches):
        def renew(self, google_form_id: str, watch_id: str) -> None:
            if google_form_id == "form-1":
                raise BadGateway(detail="Google Forms API returned error: 500")
            super().renew(google_form_id, watch_id)

    summary = renew_form_watches(db_session, FlakyWatches())

    assert summary["failed"] == 1
    assert summary["renewed"] == 1
    assert summary["aborted_reason"] is None
    failures = [r for r in summary["results"] if r["outcome"] == "failed"]
    assert "BadGateway" in failures[0]["error"]


def google_error(status: int) -> HttpError:
    return HttpError(Response({"status": status}), b'{"error": {"message": "nope"}}')


class FakeFormsService:
    """The Forms API client. ``live`` maps each form the account can open to its live watch ids.

    Like Google, it answers 403 both for renewing a watch that is gone and for
    anything on a form the account cannot open.
    """

    def __init__(self, live: dict[str, list[str]], error: int | None = None):
        self.live = live
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def forms(self):
        return self

    def watches(self):
        return self

    def _request(self, method: str, form_id: str, answer):
        def execute():
            self.calls.append((method, form_id))
            if self.error or form_id not in self.live:
                raise google_error(self.error or 403)
            return answer()

        return SimpleNamespace(execute=execute)

    def renew(self, formId, watchId):
        def answer():
            if watchId not in self.live[formId]:
                raise google_error(403)
            return {"id": watchId}

        return self._request("renew", formId, answer)

    def list(self, formId):
        # Google leaves the key out when there are none.
        return self._request(
            "list", formId, lambda: {"watches": [{"id": w} for w in self.live[formId]]} if self.live[formId] else {}
        )

    def create(self, formId, body):
        def answer():
            self.live[formId].append("fresh")
            return {"id": "fresh"}

        return self._request("create", formId, answer)


def google_answers(monkeypatch, service: FakeFormsService, env: str = "production") -> None:
    monkeypatch.setattr(GoogleFormWatches, "_service", lambda self: service)
    monkeypatch.setattr("app.services.form_watches.config", SimpleNamespace(ENV=env, GOOGLE_FORMS_TOPIC_NAME="t"))


def test_a_form_the_club_account_cannot_open_does_not_stop_the_others(db_session, watched_forms, monkeypatch):
    """Forms from before the club account come first in the table."""
    google_answers(monkeypatch, service := FakeFormsService({"form-2": ["watch-2"]}))

    summary = renew_form_watches(db_session, GoogleFormWatches())

    assert (summary["renewed"], summary["failed"], summary["aborted_reason"]) == (1, 1, None)
    assert service.calls == [("renew", "form-1"), ("list", "form-1"), ("renew", "form-2")]


def test_googles_403_for_an_expired_watch_recreates_it(db_session, watched_forms, monkeypatch):
    google_answers(monkeypatch, FakeFormsService({"form-1": [], "form-2": ["watch-2"]}))

    summary = renew_form_watches(db_session, GoogleFormWatches())

    assert (summary["renewed"], summary["recreated"], summary["failed"]) == (1, 1, 0)
    db_session.expire_all()
    assert form_queries.get_form_by_google_form_id(db_session, "form-1").google_watch_id == "fresh"


def test_googles_403_for_an_expired_watch_is_left_alone_on_staging(db_session, watched_forms, monkeypatch):
    google_answers(monkeypatch, service := FakeFormsService({"form-1": [], "form-2": []}), env="staging")

    summary = renew_form_watches(db_session, GoogleFormWatches())

    assert (summary["expired"], summary["failed"]) == (2, 0)
    assert "create" not in {method for method, _ in service.calls}


def test_a_rejected_credential_still_aborts(db_session, watched_forms, monkeypatch):
    google_answers(monkeypatch, service := FakeFormsService({}, error=401))

    summary = renew_form_watches(db_session, GoogleFormWatches())

    assert summary["aborted_reason"] is not None
    assert service.calls == [("renew", "form-1")]


def test_sweep_over_no_watched_forms_is_a_no_op(db_session):
    summary = renew_form_watches(db_session, RecordedFormWatches())

    assert summary == {"renewed": 0, "recreated": 0, "expired": 0, "failed": 0, "aborted_reason": None, "results": []}


# ====================== the endpoint ======================


def test_renew_endpoint_requires_admin(client, watched_forms):
    assert client.post("/forms/watches/renew").status_code in (401, 403)


def test_renew_endpoint_reports_the_sweep(admin_client, watched_forms, monkeypatch):
    watches = RecordedFormWatches(expired={"watch-2"})
    monkeypatch.setattr("app.services.form_watches.get_form_watches", lambda: watches)

    response = admin_client.post("/forms/watches/renew")

    assert_2xx(response)
    body = response.json()
    assert body["renewed"] == 1
    assert body["recreated"] == 1
    assert body["failed"] == 0
    assert body["aborted_reason"] is None


# ====================== /health/google ======================


@pytest.fixture(autouse=True)
def _reset_credential_cache():
    """The success TTL is process-wide state; a stale entry would mask the next test."""
    from app.services import google_health

    google_health._health = google_health._CredentialHealth()
    yield


def test_health_google_reports_a_working_token(client, monkeypatch):
    monkeypatch.setattr("app.services.google_health.get_google_credentials", lambda: object())

    body = client.get("/health/google").json()

    assert body["valid"] is True
    assert body["reason"] is None
    assert body["checked_at"]


def test_health_google_names_an_expired_or_revoked_token(client, monkeypatch):
    """This is the exact failure that went unnoticed for seven hours on 2026-09-20."""

    def dead():
        raise RefreshError("('invalid_grant: Token has been expired or revoked.', {...})")

    monkeypatch.setattr("app.services.google_health.get_google_credentials", dead)

    body = client.get("/health/google").json()

    assert body["valid"] is False
    assert body["reason"] == "invalid_grant"
    assert "expired or revoked" in body["detail"]


def test_health_google_distinguishes_unreachable_from_invalid(client, monkeypatch):
    """Google being down says nothing about whether the token is good."""

    def unreachable():
        raise TransportError("connection reset")

    monkeypatch.setattr("app.services.google_health.get_google_credentials", unreachable)

    body = client.get("/health/google").json()

    assert body["valid"] is False
    assert body["reason"] == "unreachable"


def test_health_google_never_caches_a_failure(client, monkeypatch):
    """A cached false would be harmless; a cached true after revocation would not be."""
    calls = []

    def dead():
        calls.append(1)
        raise RefreshError("invalid_grant")

    monkeypatch.setattr("app.services.google_health.get_google_credentials", dead)

    client.get("/health/google")
    client.get("/health/google")

    assert len(calls) == 2


def test_health_google_caches_success_so_polling_is_cheap(client, monkeypatch):
    calls = []
    monkeypatch.setattr("app.services.google_health.get_google_credentials", lambda: calls.append(1))

    first = client.get("/health/google").json()
    second = client.get("/health/google").json()

    assert len(calls) == 1
    assert first["cached"] is False
    assert second["cached"] is True
