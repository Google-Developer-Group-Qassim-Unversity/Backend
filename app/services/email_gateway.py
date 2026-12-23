"""In-process entry points for sending emails and generating certificates.

Keeps the original gateway function names and signatures so callers stay
unchanged after merging ``send-certificates`` into the Backend. Every send
still goes through ``redirect_for`` before leaving the process so staging and
local development never email real members, and async callers offload blocking
rendering/SMTP/SES work onto a worker thread.
"""

import logging
import tempfile

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool

from app.DB.schema import EmailLogsFromAddress, EmailProvider
from app.exceptions import BadGateway, GatewayTimeout
from app.routers.email_models import (
    BlaseResponse,
    BlastAttachment,
    CertificateGenerationRequest,
    CertificateLanguage,
    CertificateRequest,
    CustomEmailAttachment,
    SimpleEvent,
    SimpleMember,
)
from app.services.certificate import generate_certificate, resolve_template, upload_certificate
from app.services.email_delivery import (
    fetch_attachments,
    send_blast_email,
    send_certificate_email,
    send_custom_html_email,
)
from app.services.email_redirect import redirect_for

logger = logging.getLogger(__name__)


def _send_blast_sync(
    emails: list[str],
    subject: str,
    html_content: str,
    provider: EmailProvider,
    from_address: EmailLogsFromAddress | None,
    preview_text: str | None,
    attachments: list[BlastAttachment],
) -> BlaseResponse:
    if not emails:
        raise BadGateway(detail="Blast email requires at least one recipient")
    if not html_content.strip():
        raise BadGateway(detail="HTML content cannot be empty")
    try:
        attachments_data = fetch_attachments(attachments)
        send_blast_email(
            provider=provider,
            from_address=from_address,
            recipients=emails,
            html_content=html_content,
            subject=subject,
            preview_text=preview_text,
            attachments=attachments_data,
        )
        return BlaseResponse(status="sent", recipients=len(emails))
    except HTTPException:
        raise
    except TimeoutError as exc:
        logger.exception("Blast email timed out: %s", exc)
        raise GatewayTimeout(detail="Email delivery timed out") from exc
    except Exception as exc:
        logger.exception("Blast email failed: %s", exc)
        raise BadGateway(detail="Email delivery failed") from exc


async def call_acceptance_api(
    emails: list[str], subject: str, html_content: str, from_address: EmailLogsFromAddress, *, on_behalf_of: int | None
) -> BlaseResponse:
    if redirect := redirect_for(emails, on_behalf_of):
        emails, html_content = redirect.to, redirect.wrap(html_content)
    return await run_in_threadpool(
        _send_blast_sync, emails, subject, html_content, EmailProvider.GOOGLE, from_address, None, []
    )


async def call_blast_api(
    emails: list[str],
    subject: str,
    html_content: str,
    provider: EmailProvider,
    from_address: EmailLogsFromAddress | None,
    preview_text: str | None,
    attachments: list[BlastAttachment],
    *,
    on_behalf_of: int | None,
) -> BlaseResponse:
    if redirect := redirect_for(emails, on_behalf_of):
        emails, html_content = redirect.to, redirect.wrap(html_content)
    return await run_in_threadpool(
        _send_blast_sync, emails, subject, html_content, provider, from_address, preview_text, attachments
    )


def call_certificate_api(cert_request: CertificateRequest, *, on_behalf_of: int | None) -> dict:
    # A redirected certificate email carries no banner: it is the same
    # certificate, addressed to the redirect instead of the member.
    requests = [cert_request]
    if redirect := redirect_for([str(cert_request.member.email)], on_behalf_of):
        requests = [
            cert_request.model_copy(update={"member": cert_request.member.model_copy(update={"email": to})})
            for to in redirect.to
        ]
    try:
        template = resolve_template(cert_request.language, cert_request.event.official)
        if not template.exists():
            raise FileNotFoundError(f"Template not found: {template}")

        result: dict = {}
        with tempfile.TemporaryDirectory() as tmp_dir:
            png_path = generate_certificate(
                svg_certificate_file_path=str(template),
                name=cert_request.member.name,
                event_name=cert_request.event.name,
                date=cert_request.event.date,
                gender=cert_request.member.gender,
                lang=cert_request.language,
                output_dir=tmp_dir,
            )
            for req in requests:
                send_certificate_email(
                    provider=req.provider,
                    from_address=req.from_address,
                    recipient=str(req.member.email),
                    name=req.member.name,
                    event_name=req.event.name,
                    png_path=png_path,
                )
                result = {"status": "sent", "email": str(req.member.email)}
        return result
    except HTTPException:
        raise
    except TimeoutError as exc:
        logger.exception("Certificate email timed out: %s", exc)
        raise GatewayTimeout(detail="Certificate email delivery timed out") from exc
    except Exception as exc:
        logger.exception("Certificate email failed: %s", exc)
        raise BadGateway(detail="Certificate email delivery failed") from exc


def call_certificate_download(cert_request: CertificateGenerationRequest) -> str | dict:
    """Generate a certificate and upload it to R2, returning ``{"url": ...}``."""
    try:
        template = resolve_template(cert_request.language, cert_request.event.official)
        if not template.exists():
            raise FileNotFoundError(f"Template not found: {template}")

        fmt = cert_request.format.value
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = generate_certificate(
                svg_certificate_file_path=str(template),
                name=cert_request.member.name,
                event_name=cert_request.event.name,
                date=cert_request.event.date,
                gender=cert_request.member.gender,
                lang=cert_request.language,
                output_dir=tmp_dir,
                fmt=fmt,
            )
            url = upload_certificate(output_path, fmt)
        return {"url": url}
    except HTTPException:
        raise
    except TimeoutError as exc:
        logger.exception("Certificate generation timed out: %s", exc)
        raise GatewayTimeout(detail="Certificate generation timed out") from exc
    except Exception as exc:
        logger.exception("Certificate generation failed: %s", exc)
        raise BadGateway(detail="Certificate generation failed") from exc


def _send_custom_email_sync(
    recipients: list[str],
    subject: str,
    html_content: str,
    attachments: list[CustomEmailAttachment],
    event: SimpleEvent,
    member: SimpleMember,
    language: CertificateLanguage,
    provider: EmailProvider,
    from_address: EmailLogsFromAddress | None,
) -> dict:
    try:
        template = resolve_template(language, event.official)
        if not template.exists():
            raise FileNotFoundError(f"Template not found: {template}")

        with tempfile.TemporaryDirectory() as tmp_dir:
            png_path = generate_certificate(
                svg_certificate_file_path=str(template),
                name=member.name,
                event_name=event.name,
                date=event.date,
                gender=member.gender,
                lang=language,
                output_dir=tmp_dir,
            )
            with open(png_path, "rb") as f:
                certificate_content = f.read()

            attachments_data: list[tuple[bytes, str, str]] = [
                (certificate_content, f"{event.name} شهادة حضور.png", "image/png")
            ]
            attachments_data.extend(fetch_attachments(attachments))

            result: dict = {}
            for to in recipients:
                send_custom_html_email(
                    provider=provider,
                    from_address=from_address,
                    recipient=to,
                    subject=subject,
                    html_content=html_content,
                    attachments=attachments_data,
                )
                result = {"status": "sent", "email": to}
        return result
    except HTTPException:
        raise
    except TimeoutError as exc:
        logger.exception("Custom email timed out: %s", exc)
        raise GatewayTimeout(detail="Custom email delivery timed out") from exc
    except Exception as exc:
        logger.exception("Custom email failed: %s", exc)
        raise BadGateway(detail="Custom email delivery failed") from exc


async def call_custom_email_api(
    recipient_email: str,
    subject: str,
    html_content: str,
    attachments: list[CustomEmailAttachment],
    event: SimpleEvent,
    member: SimpleMember,
    language: CertificateLanguage,
    provider: EmailProvider,
    from_address: EmailLogsFromAddress | None,
    *,
    on_behalf_of: int | None,
) -> dict:
    recipients = [recipient_email]
    if redirect := redirect_for(recipients, on_behalf_of):
        recipients, html_content = redirect.to, redirect.wrap(html_content)
    return await run_in_threadpool(
        _send_custom_email_sync,
        recipients,
        subject,
        html_content,
        attachments,
        event,
        member,
        language,
        provider,
        from_address,
    )


def _send_direct_email_sync(
    recipients: list[str],
    subject: str,
    html_content: str,
    attachments: list[CustomEmailAttachment],
    provider: EmailProvider,
    from_address: EmailLogsFromAddress | None,
) -> dict:
    try:
        attachments_data = fetch_attachments(attachments)
        result: dict = {}
        for to in recipients:
            send_custom_html_email(
                provider=provider,
                from_address=from_address,
                recipient=to,
                subject=subject,
                html_content=html_content,
                attachments=attachments_data,
            )
            result = {"status": "sent", "email": to}
        return result
    except HTTPException:
        raise
    except TimeoutError as exc:
        logger.exception("Direct email timed out: %s", exc)
        raise GatewayTimeout(detail="Direct email delivery timed out") from exc
    except Exception as exc:
        logger.exception("Direct email failed: %s", exc)
        raise BadGateway(detail="Direct email delivery failed") from exc


async def call_direct_email_api(
    recipient_email: str,
    subject: str,
    html_content: str,
    attachments: list[CustomEmailAttachment],
    provider: EmailProvider,
    from_address: EmailLogsFromAddress | None,
    *,
    on_behalf_of: int | None,
) -> dict:
    recipients = [recipient_email]
    if redirect := redirect_for(recipients, on_behalf_of):
        recipients, html_content = redirect.to, redirect.wrap(html_content)
    return await run_in_threadpool(
        _send_direct_email_sync, recipients, subject, html_content, attachments, provider, from_address
    )
