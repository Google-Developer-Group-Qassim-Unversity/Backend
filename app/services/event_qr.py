"""Event public link and scannable QR code generation for Design briefs and Notion cards (Row 3)."""

import io
import logging
from typing import Literal

import segno

from app.clients import get_r2_client
from app.config import config

logger = logging.getLogger(__name__)


def event_public_url(event_id: int) -> str | None:
    """Public Website URL for an event, or None if ``MEMBER_APP_URL`` is unset."""
    try:
        base = config.MEMBER_APP_URL.rstrip("/")
    except Exception:
        return None
    return f"{base}/events/{event_id}" if base else None


def render_event_qr(event_id: int, fmt: Literal["png", "svg"] = "png") -> tuple[bytes, str]:
    """Render a crisp QR code for ``event_public_url(event_id)`` as PNG or SVG bytes."""
    url = event_public_url(event_id)
    if not url:
        raise ValueError("MEMBER_APP_URL is not configured")
    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    if fmt == "svg":
        qr.save(buf, kind="svg", scale=10, border=2, xmldecl=True)
        return buf.getvalue(), "image/svg+xml"
    qr.save(buf, kind="png", scale=10, border=2)
    return buf.getvalue(), "image/png"


def _r2_client():
    from app.main import app

    override = app.dependency_overrides.get(get_r2_client)
    return override() if override is not None else get_r2_client()


def ensure_event_qr_url(event_id: int) -> str | None:
    """Upload the event's QR PNG to R2 and return its public URL, or None if R2 is unavailable.

    Best effort: used by Notion card syncing so designers can grab the QR
    straight off the card without blocking card updates if R2 is unset.
    """
    try:
        public_base = config.R2_PUBLIC_URL.rstrip("/")
        bucket = config.R2_BUCKET_NAME
    except Exception:
        return None
    if not public_base or not bucket or not event_public_url(event_id):
        return None

    # Scope by ENV because staging and production share one R2 bucket and have overlapping event IDs.
    key = f"event-qr/{config.ENV}/event-{event_id}.png"
    try:
        png_bytes, content_type = render_event_qr(event_id, fmt="png")
        _r2_client().put_object(Bucket=bucket, Key=key, Body=png_bytes, ContentType=content_type)
        return f"{public_base}/{key}"
    except Exception as exc:
        logger.warning("Event %s: failed to upload QR PNG to R2 (%s)", event_id, exc)
        return None
