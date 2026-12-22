"""Unit tests for in-process email delivery, SMTP timeouts, and certificate rendering."""

import asyncio
import socket
import threading
from email.message import EmailMessage
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from app.config import config, reload_settings
from app.DB.schema import EmailLogsFromAddress, EmailProvider, MembersGender
from app.exceptions import GatewayTimeout
from app.routers.email_models import (
    CertificateFormat,
    CertificateGenerationRequest,
    CertificateLanguage,
    SimpleEvent,
    SimpleMember,
)
from app.services import certificate, email_delivery, email_gateway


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
        def __init__(self, host, port, timeout=None):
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


def test_silent_smtp_server_raises_gateway_timeout_instead_of_hanging(monkeypatch):
    """A server that accepts TCP connections and never replies must time out cleanly."""
    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server_sock.bind(("127.0.0.1", 0))
    port = server_sock.getsockname()[1]
    server_sock.listen(5)

    stop = threading.Event()
    accepted: list[socket.socket] = []

    def _accept_silently():
        server_sock.settimeout(0.1)
        while not stop.is_set():
            try:
                conn, _ = server_sock.accept()
                accepted.append(conn)
            except TimeoutError:
                continue
            except OSError:
                break

    thread = threading.Thread(target=_accept_silently, daemon=True)
    thread.start()

    try:
        monkeypatch.setattr(email_delivery, "SMTP_HOST", "127.0.0.1")
        monkeypatch.setattr(email_delivery, "SMTP_PORT", port)
        monkeypatch.setattr(email_delivery, "SMTP_TIMEOUT_SECONDS", 0.2)
        monkeypatch.setattr(email_delivery, "EMAIL_DELAY", 0)
        monkeypatch.setattr(email_delivery, "_gmail_app_password", lambda _: "test-app-password")
        monkeypatch.setattr(email_gateway, "redirect_for", lambda emails, on_behalf_of: None)

        with pytest.raises(GatewayTimeout):
            asyncio.run(
                email_gateway.call_acceptance_api(
                    ["member@example.com"],
                    "Subject",
                    "<p>Hello</p>",
                    EmailLogsFromAddress.GDG_QASSIM,
                    on_behalf_of=None,
                )
            )
    finally:
        stop.set()
        for conn in accepted:
            conn.close()
        server_sock.close()
        thread.join(timeout=2)


def test_timeout_inside_send_message_is_not_retried(monkeypatch):
    """Once send_message has started, a timeout must fail immediately (1 attempt) to avoid duplicate blasts."""
    attempts = 0

    class _TimeoutOnSendSMTP:
        def __init__(self, host, port, timeout=None):
            nonlocal attempts
            attempts += 1
            assert timeout == email_delivery.SMTP_TIMEOUT_SECONDS

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def starttls(self):
            pass

        def login(self, user, password):
            pass

        def send_message(self, msg):
            raise TimeoutError("timed out waiting for DATA reply")

    monkeypatch.setattr(email_delivery.smtplib, "SMTP", _TimeoutOnSendSMTP)
    monkeypatch.setattr(email_delivery, "EMAIL_DELAY", 0)
    monkeypatch.setattr(email_delivery, "_gmail_app_password", lambda _: "test-app-password")

    msg = EmailMessage()
    msg["From"] = EmailLogsFromAddress.GDG_QASSIM.value
    msg["To"] = "member@example.com"
    msg["Subject"] = "Test"
    msg.set_content("Hello")

    with pytest.raises(TimeoutError):
        email_delivery._send_with_retry_smtp(msg, EmailLogsFromAddress.GDG_QASSIM, log_label="Blast test")

    assert attempts == 1


def test_connect_timeout_is_retried_and_raises_timeout_error(monkeypatch):
    """Timeouts before send_message (connect/STARTTLS/login) are retried up to MAX_RETRIES."""
    attempts = 0

    class _TimeoutOnLoginSMTP:
        def __init__(self, host, port, timeout=None):
            nonlocal attempts
            attempts += 1

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def starttls(self):
            pass

        def login(self, user, password):
            raise TimeoutError("login timed out")

    monkeypatch.setattr(email_delivery.smtplib, "SMTP", _TimeoutOnLoginSMTP)
    monkeypatch.setattr(email_delivery, "EMAIL_DELAY", 0)
    monkeypatch.setattr(email_delivery, "_gmail_app_password", lambda _: "test-app-password")

    msg = EmailMessage()
    msg["From"] = EmailLogsFromAddress.GDG_QASSIM.value
    msg["To"] = "member@example.com"
    msg["Subject"] = "Test"
    msg.set_content("Hello")

    with pytest.raises(TimeoutError):
        email_delivery._send_with_retry_smtp(msg, EmailLogsFromAddress.GDG_QASSIM, log_label="Login timeout test")

    assert attempts == email_delivery.MAX_RETRIES
