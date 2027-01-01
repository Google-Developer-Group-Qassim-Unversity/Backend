"""In-process email delivery over Gmail SMTP and AWS SES.

Moved from the former ``send-certificates`` service. Preserves the exact retry
behaviour (3 attempts), the 50-recipient cap per SES raw message, and the Gmail
app-password routing.
"""

import logging
import re
import smtplib
import time
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage

import boto3
import httpx
from botocore.exceptions import ClientError

from app.config import config
from app.DB.schema import EmailLogsFromAddress, EmailProvider
from app.services.certificate import ASSETS_DIR, EMAIL_TEMPLATE_PATH
from app.services.email_redirect import own_links

logger = logging.getLogger(__name__)

EMAIL_ART_DIR = ASSETS_DIR / "email"

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_TIMEOUT_SECONDS = 60
EMAIL_DELAY = 4  # seconds between retry attempts on the Gmail SMTP path

MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.5  # seconds; doubles each attempt (exponential backoff on SES throttling)
SEND_CONCURRENCY = 10  # bounded concurrency for per-chunk SES sends

# Throttling/quota errors are worth retrying with backoff; anything else (bad
# address, message rejected) will just fail again, so don't burn retries on it.
RETRYABLE_SES_ERRORS = {"Throttling", "TooManyRequestsException", "ServiceUnavailable"}

# SES hard-caps recipients (To+Cc+Bcc) per raw message at 50, unlike Gmail's BCC
# headroom -- a blast has to be split into chunks, not sent as one giant BCC.
SES_MAX_RECIPIENTS_PER_MESSAGE = 50


def _chunk(items: list[str], size: int) -> list[list[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _ses_client():
    return boto3.client(
        "ses",
        region_name=config.AWS_REGION,
        aws_access_key_id=config.SES_ACCESS_KEY_ID,
        aws_secret_access_key=config.SES_SECRET_ACCESS_KEY,
    )


def _gmail_app_password(from_address: EmailLogsFromAddress) -> str:
    if from_address == EmailLogsFromAddress.INFO_KERNELTICS:
        return config.APP_PASSWORD_KERNELTICS
    if from_address == EmailLogsFromAddress.GDG_QASSIM:
        return config.APP_PASSWORD_GDG_QASSIM
    raise ValueError(f"Unsupported Gmail sender: {from_address.value}")


def _send_with_retry_ses(msg: EmailMessage, *, log_label: str) -> None:
    client = _ses_client()
    last_error = "Unknown error"
    for attempt in range(MAX_RETRIES):
        try:
            client.send_raw_email(RawMessage={"Data": msg.as_bytes()})
            logger.info("%s sent via SES", log_label)
            return
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            last_error = str(e)
            logger.warning("%s attempt %d/%d failed: %s", log_label, attempt + 1, MAX_RETRIES, last_error)
            if code not in RETRYABLE_SES_ERRORS or attempt >= MAX_RETRIES - 1:
                raise RuntimeError(f"{log_label} failed: {last_error}") from e
            time.sleep(RETRY_BASE_DELAY * (2**attempt))

    raise RuntimeError(f"{log_label} failed after {MAX_RETRIES} attempts: {last_error}")


def _is_timeout_error(exc: BaseException | None) -> bool:
    """True when ``exc`` is a TimeoutError or wraps one (e.g. smtplib.SMTPServerDisconnected from readline)."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, TimeoutError):
            return True
        seen.add(id(cur))
        cur = cur.__cause__ or cur.__context__
    return False


def _send_with_retry_smtp(msg: EmailMessage, from_address: EmailLogsFromAddress, *, log_label: str) -> None:
    sender_email = from_address.value
    app_password = _gmail_app_password(from_address)

    last_error = "Unknown error"
    last_exc: Exception | None = None
    for attempt in range(MAX_RETRIES):
        sending = False
        try:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT_SECONDS) as smtp:
                smtp.starttls()
                smtp.login(sender_email, app_password)
                sending = True
                smtp.send_message(msg)
                logger.info("%s sent via Gmail SMTP", log_label)
                return
        except Exception as e:
            last_error = str(e) or "SMTP error"
            last_exc = e
            timed_out = _is_timeout_error(e)
            logger.warning(
                "%s attempt %d/%d %s: %s",
                log_label,
                attempt + 1,
                MAX_RETRIES,
                "timed out" if timed_out else "failed",
                last_error,
            )
            if sending and timed_out:
                # Once send_message has started, Gmail may already have accepted the message;
                # retrying risks sending the whole blast twice.
                raise TimeoutError(f"{log_label} timed out while sending: {last_error}") from e
            if attempt < MAX_RETRIES - 1:
                time.sleep(EMAIL_DELAY)

    if _is_timeout_error(last_exc):
        raise TimeoutError(f"{log_label} timed out after {MAX_RETRIES} attempts: {last_error}") from last_exc
    raise RuntimeError(f"{log_label} failed after {MAX_RETRIES} attempts: {last_error}") from last_exc


def _resolve_sender(provider: EmailProvider, from_address: EmailLogsFromAddress | None) -> str:
    if provider == EmailProvider.GOOGLE:
        if from_address is None:
            raise ValueError("from_address is required when provider is 'google'")
        return from_address.value
    return config.SES_SENDER_ADDRESS


def _dispatch(
    msg: EmailMessage, provider: EmailProvider, from_address: EmailLogsFromAddress | None, *, log_label: str
) -> None:
    if provider == EmailProvider.GOOGLE:
        if from_address is None:
            raise ValueError("from_address is required when provider is 'google'")
        _send_with_retry_smtp(msg, from_address, log_label=log_label)
    else:
        _send_with_retry_ses(msg, log_label=log_label)


def fetch_attachments(attachments: list) -> list[tuple[bytes, str, str]]:
    """Download URL-referenced email attachments into ``(bytes, filename, content_type)`` tuples."""
    if not attachments:
        return []
    attachments_data: list[tuple[bytes, str, str]] = []
    with httpx.Client(timeout=30.0) as client:
        for attachment in attachments:
            response = client.get(attachment.url)
            response.raise_for_status()
            content_type = attachment.content_type or response.headers.get("content-type", "application/octet-stream")
            attachments_data.append((response.content, attachment.filename, content_type))
    return attachments_data


def send_certificate_email(
    provider: EmailProvider,
    from_address: EmailLogsFromAddress | None,
    recipient: str,
    name: str,
    event_name: str,
    png_path: str,
) -> None:
    subject = f"شهادة حضور {event_name}"

    body = EMAIL_TEMPLATE_PATH.read_text(encoding="utf-8")
    with open(png_path, "rb") as f:
        png_content = f.read()

    body = own_links(body)
    body = body.replace("[Name]", name)
    body = body.replace("[Event Name]", event_name)

    sender = _resolve_sender(provider, from_address)
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content("This email contains HTML. Please view it in an HTML-compatible client.")
    msg.add_alternative(body, subtype="html")
    msg.add_attachment(png_content, maintype="image", subtype="png", filename=f"{event_name} شهادة حضور.png")

    logger.info("Sending email from %s to %s via %s", sender, recipient, provider.value)
    _dispatch(msg, provider, from_address, log_label=f"Email to {recipient}")


def _set_html(msg: EmailMessage, html_content: str) -> None:
    """Add the HTML part, with the pictures it names as ``cid:<name>`` attached inside it.

    The names are the files in ``assets/email``; any other ``cid:`` is left alone.
    """
    msg.add_alternative(html_content, subtype="html")
    html_part = msg.get_payload()[-1]  # type: ignore[index]
    for name in sorted(set(re.findall(r'src="cid:([a-z-]+)"', html_content))):
        picture = EMAIL_ART_DIR / f"{name}.png"
        if picture.is_file():
            html_part.add_related(picture.read_bytes(), maintype="image", subtype="png", cid=f"<{name}>")  # type: ignore[union-attr]


def _build_blast_message(
    sender: str,
    recipients: list[str],
    html_content: str,
    subject: str,
    preview_text: str | None,
    attachments: list[tuple[bytes, str, str]] | None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = sender
    msg["Subject"] = subject
    msg["Bcc"] = ", ".join(recipients)

    if preview_text:
        msg.set_content(preview_text)
    else:
        msg.set_content("This email contains HTML. Please view it in an HTML-compatible client.")
    _set_html(msg, html_content)

    for content, filename, content_type in attachments or []:
        maintype, _, subtype = (content_type or "application/octet-stream").partition("/")
        msg.add_attachment(
            content, maintype=maintype or "application", subtype=subtype or "octet-stream", filename=filename
        )
    return msg


def send_blast_email(
    provider: EmailProvider,
    from_address: EmailLogsFromAddress | None,
    recipients: list[str],
    html_content: str,
    subject: str,
    preview_text: str | None = None,
    attachments: list[tuple[bytes, str, str]] | None = None,
) -> None:
    if not recipients:
        logger.info("Skipping blast email: no recipients")
        return

    sender = _resolve_sender(provider, from_address)

    if provider == EmailProvider.GOOGLE:
        # Gmail SMTP has generous BCC headroom (no SES-style 50-recipient-per-message
        # cap), so the whole batch goes out as a single BCC message, same as before.
        if from_address is None:
            raise ValueError("from_address is required when provider is 'google'")
        logger.info("Sending blast email to %d recipients via Gmail BCC", len(recipients))
        msg = _build_blast_message(sender, recipients, html_content, subject, preview_text, attachments)
        _dispatch(msg, provider, from_address, log_label=f"Blast email to {len(recipients)} recipients")
        return

    chunks = _chunk(recipients, SES_MAX_RECIPIENTS_PER_MESSAGE)
    logger.info(
        "Sending blast email to %d recipients via SES BCC (%d chunk(s) of <= %d)",
        len(recipients),
        len(chunks),
        SES_MAX_RECIPIENTS_PER_MESSAGE,
    )

    def _send_chunk(chunk: list[str]) -> None:
        msg = _build_blast_message(sender, chunk, html_content, subject, preview_text, attachments)
        _dispatch(msg, provider, from_address, log_label=f"Blast chunk to {len(chunk)} recipients")

    if len(chunks) == 1:
        _send_chunk(chunks[0])
        return

    with ThreadPoolExecutor(max_workers=min(SEND_CONCURRENCY, len(chunks))) as pool:
        # list() forces every future to be awaited so a chunk failure raises here.
        list(pool.map(_send_chunk, chunks))


def send_custom_html_email(
    provider: EmailProvider,
    from_address: EmailLogsFromAddress | None,
    recipient: str,
    subject: str,
    html_content: str,
    attachments: list[tuple[bytes, str, str]] | None = None,
) -> None:
    sender = _resolve_sender(provider, from_address)
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content("This email contains HTML. Please view it in an HTML-compatible client.")
    _set_html(msg, html_content)

    for content, filename, content_type in attachments or []:
        maintype, _, subtype = (content_type or "application/octet-stream").partition("/")
        msg.add_attachment(
            content, maintype=maintype or "application", subtype=subtype or "octet-stream", filename=filename
        )

    logger.info("Sending custom email from %s to %s via %s", sender, recipient, provider.value)
    _dispatch(msg, provider, from_address, log_label=f"Custom email to {recipient}")
