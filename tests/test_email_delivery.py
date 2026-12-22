"""Unit tests for in-process email delivery and certificate rendering."""

from email.message import EmailMessage
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from app.config import config, reload_settings
from app.DB.schema import EmailLogsFromAddress, EmailProvider, MembersGender
from app.routers.email_models import (
    CertificateFormat,
    CertificateGenerationRequest,
    CertificateLanguage,
    SimpleEvent,
    SimpleMember,
)
from app.services import certificate, email_delivery


@pytest.mark.parametrize("official", [True, False])
@pytest.mark.parametrize("lang", [CertificateLanguage.ARABIC, CertificateLanguage.ENGLISH])
@pytest.mark.parametrize("fmt", [CertificateFormat.PNG, CertificateFormat.PDF])
def test_all_four_certificate_templates_render(official: bool, lang: CertificateLanguage, fmt: CertificateFormat):
    req = CertificateGenerationRequest(
        language=lang,
        format=fmt,
        event=SimpleEvent(name="GDG Qassim Workshop", date="2026-12-23", official=official),
        member=SimpleMember(name="سارة خالد", email="sara@example.com", gender=MembersGender.FEMALE),
    )
    content, content_type = certificate.render_certificate_bytes(req)
    if fmt == CertificateFormat.PNG:
        assert content.startswith(b"\x89PNG\r\n\x1a\n")
        assert content_type == "image/png"
    else:
        assert content.startswith(b"%PDF-")
        assert content_type == "application/pdf"
    assert len(content) > 1000


def test_ses_blast_chunks_at_50_recipients(monkeypatch):
    monkeypatch.setenv("SES_FROM_ADDRESS", "logged@gdg-q.com")
    monkeypatch.setenv("SES_SENDER_ADDRESS", "sender@gdg-q.com")
    reload_settings()

    chunks_sent: list[list[str]] = []
    senders: list[str] = []

    def fake_dispatch(msg: EmailMessage, provider, from_address, *, log_label: str):
        assert provider == EmailProvider.SES
        assert from_address is None
        senders.append(str(msg["From"]))
        bcc = [addr.strip() for addr in str(msg["Bcc"]).split(",") if addr.strip()]
        chunks_sent.append(bcc)

    monkeypatch.setattr(email_delivery, "_dispatch", fake_dispatch)

    recipients = [f"user{i}@example.com" for i in range(120)]
    email_delivery.send_blast_email(
        provider=EmailProvider.SES,
        from_address=None,
        recipients=recipients,
        html_content="<p>Hello</p>",
        subject="Update",
    )

    assert sorted(len(c) for c in chunks_sent) == [20, 50, 50]
    assert sorted(addr for c in chunks_sent for addr in c) == sorted(recipients)
    assert set(senders) == {"sender@gdg-q.com"}


def test_ses_sender_falls_back_to_ses_from_address(monkeypatch):
    monkeypatch.setenv("SES_FROM_ADDRESS", "fallback@gdg-q.com")
    monkeypatch.delenv("SES_SENDER_ADDRESS", raising=False)
    reload_settings()
    assert config.SES_SENDER_ADDRESS == "fallback@gdg-q.com"


def test_smtp_retries_three_times_then_raises(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD_GDG_QASSIM", "fake-pass")
    reload_settings()
    monkeypatch.setattr(email_delivery, "EMAIL_DELAY", 0)

    attempts = 0

    class FailingSMTP:
        def __init__(self, host, port):
            pass

        def __enter__(self):
            nonlocal attempts
            attempts += 1
            raise OSError("connection refused")

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(email_delivery.smtplib, "SMTP", FailingSMTP)

    msg = EmailMessage()
    with pytest.raises(RuntimeError, match="failed after 3 attempts"):
        email_delivery._send_with_retry_smtp(msg, EmailLogsFromAddress.GDG_QASSIM, log_label="Test")
    assert attempts == 3


def test_ses_retries_throttling_and_fails_immediately_on_non_retryable(monkeypatch):
    monkeypatch.setattr(email_delivery, "RETRY_BASE_DELAY", 0)

    def make_client_error(code: str) -> ClientError:
        return ClientError({"Error": {"Code": code, "Message": code}}, "SendRawEmail")

    # Retryable throttling fails after 3 attempts.
    throttled_client = MagicMock()
    throttled_client.send_raw_email.side_effect = make_client_error("Throttling")
    monkeypatch.setattr(email_delivery, "_ses_client", lambda: throttled_client)

    with pytest.raises(RuntimeError, match="failed:"):
        email_delivery._send_with_retry_ses(EmailMessage(), log_label="ThrottleTest")
    assert throttled_client.send_raw_email.call_count == 3

    # Non-retryable error fails on attempt 1 without retrying.
    rejected_client = MagicMock()
    rejected_client.send_raw_email.side_effect = make_client_error("MessageRejected")
    monkeypatch.setattr(email_delivery, "_ses_client", lambda: rejected_client)

    with pytest.raises(RuntimeError, match="failed:"):
        email_delivery._send_with_retry_ses(EmailMessage(), log_label="RejectTest")
    assert rejected_client.send_raw_email.call_count == 1
