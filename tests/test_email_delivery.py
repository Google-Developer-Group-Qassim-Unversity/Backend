"""Unit tests for SMTP timeout and retry safeguards in email_delivery / email_gateway."""

import asyncio
import socket
import threading
from email.message import EmailMessage

import pytest

from app.DB.schema import EmailLogsFromAddress
from app.exceptions import GatewayTimeout
from app.services import email_delivery, email_gateway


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
