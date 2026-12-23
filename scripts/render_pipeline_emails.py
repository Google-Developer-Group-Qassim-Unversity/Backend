"""Render every pipeline email kind with sample content, to review the layout.

Writes one HTML file per kind plus an ``index.html`` that shows them all:

    uv run python scripts/render_pipeline_emails.py --out /tmp/pipeline-emails

``--send`` also sends each kind as a real email through the blast endpoint.
It refuses to run in production; on staging and local dev the redirect in
``app/services/email_redirect.py`` sends them to ``EMAIL_REDIRECT_FALLBACK``.
On the VPS, against the staging release:

    infisical run --env=staging --path=/admin-backend -- \\
        uv run python scripts/render_pipeline_emails.py --out /tmp/pipeline-emails --send
"""

import argparse
import asyncio
import datetime
import html
import logging
import re
import sys
from pathlib import Path

script_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(script_dir.parent))

from app.config import config  # noqa: E402
from app.DB.schema import EmailProvider  # noqa: E402
from app.DB.schema import PipelineNotificationKind as Kind  # noqa: E402
from app.DB.schema import PipelineTeam as Team  # noqa: E402
from app.logging_config import configure_logging  # noqa: E402
from app.services import pipeline_email  # noqa: E402
from app.services.email_delivery import EMAIL_ART_DIR  # noqa: E402
from app.services.email_gateway import call_blast_api  # noqa: E402

logger = logging.getLogger(__name__)

_START = datetime.date(2026, 12, 14)
_LINK = f"{config.ADMIN_APP_URL}/pipeline/requests/sample"
_DATE_CHANGES = (
    {"field": "start_date", "from": "2026-12-14", "to": "2026-12-21"},
    {"field": "end_date", "from": "2026-12-15", "to": "2026-12-22"},
)
_DATES_LOST = tuple({"field": ch["field"], "from": ch["from"], "to": None} for ch in _DATE_CHANGES)


def samples() -> list[pipeline_email.Content]:
    """One email per kind, filled the way the pipeline fills it."""

    def content(kind: Kind, recipient: str, **extra) -> pipeline_email.Content:
        base = {
            "kind": kind,
            "title": "ورشة Flutter للمبتدئين",
            "requester": "الفعاليات",
            "recipient": recipient,
            "start": _START,
            "end": _START + datetime.timedelta(days=1),
            "link": _LINK,
            "by": "سارة القحطاني",
        }
        return pipeline_email.Content(**(base | extra))

    return [
        content(Kind.REQUEST_RECEIVED, "التصميم", team=Team.DESIGN),
        content(Kind.MEDIA_RECEIVED, "الإعلام"),
        content(
            Kind.RETURNED,
            "الفعاليات",
            note="اسم المقدّم ناقص، ونحتاج صورة له بدقة عالية عشان البوستر.\nالوصف طويل، اختصروه لسطرين.",
        ),
        content(Kind.READY_TO_PUBLISH, "الفعاليات"),
        content(
            Kind.DATES_CHANGED,
            "الفعاليات",
            start=datetime.date(2026, 12, 21),
            end=datetime.date(2026, 12, 22),
            changes=_DATE_CHANGES,
            reason="المسرح محجوز ذاك الأسبوع.",
        ),
        content(
            Kind.CONFIRMATION_CHANGED,
            "الفعاليات",
            changes=({"field": "room", "from": "المسرح الرئيسي", "to": "قاعة 104"},),
            reason="المسرح تحت الصيانة.",
        ),
        content(Kind.CANCELLED, "التصميم"),
        content(Kind.HOLD_EXPIRED, "الفعاليات", start=None, end=None, by=None, changes=_DATES_LOST),
        content(Kind.OVERRIDDEN, "الفعاليات", start=None, end=None, changes=_DATES_LOST),
        content(Kind.OVERRIDDEN, "الفعاليات", start=None, end=None, changes=_DATES_LOST, cancelled=True),
        content(Kind.REQUEST_AMENDED, "الإعلام", changes=({"field": "poster", "from": "old", "to": "updated"},)),
        content(
            Kind.TASK_REOPENED,
            "اللوجستيات",
            team=Team.LOGISTICS,
            start=datetime.date(2026, 12, 21),
            end=datetime.date(2026, 12, 22),
            changes=(*_DATE_CHANGES, {"field": "room", "from": "قاعة 104", "to": "المسرح الرئيسي"}),
            reason="المقدّم عنده سفر الأسبوع الجاي، فأجلناها أسبوع.",
        ),
    ]


def _name(c: pipeline_email.Content) -> str:
    return f"{c.kind.value}_cancelled" if c.kind == Kind.OVERRIDDEN and c.cancelled else c.kind.value


def write(out: Path) -> list[tuple[pipeline_email.Content, str]]:
    out.mkdir(parents=True, exist_ok=True)
    rendered = [(c, pipeline_email.render(c)) for c in samples()]
    frames = []
    for c, body in rendered:
        (out / f"{_name(c)}.html").write_text(
            re.sub(r'src="cid:([a-z-]+)"', rf'src="file://{EMAIL_ART_DIR}/\1.png"', body), encoding="utf-8"
        )
        frames.append(
            f"<h3>{_name(c)} · {html.escape(pipeline_email.subject(c.kind, c.title, c.cancelled))}</h3>"
            f'<iframe src="{_name(c)}.html" style="width:640px;height:900px;border:1px solid #ccc"></iframe>'
        )
    (out / "index.html").write_text(
        '<meta charset="utf-8"><body style="font-family:sans-serif">' + "".join(frames), encoding="utf-8"
    )
    logger.info("Wrote %d emails to %s", len(rendered), out)
    return rendered


async def send(rendered: list[tuple[pipeline_email.Content, str]]) -> None:
    for c, body in rendered:
        await call_blast_api(
            ["pipeline-email-preview@example.com"],
            f"[{config.ENV}] " + pipeline_email.subject(c.kind, c.title, c.cancelled),
            body,
            EmailProvider.GOOGLE,
            None,
            None,
            [],
            on_behalf_of=None,
        )
        logger.info("Sent %s", _name(c))


def main() -> int:
    parser = argparse.ArgumentParser(description="Render every pipeline email kind for review.")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--send", action="store_true", help="also send each one (never in production)")
    args = parser.parse_args()
    configure_logging()

    rendered = write(args.out)
    if args.send:
        if not config.redirects_email:
            logger.error("Refusing to send: ENV=%s does not redirect email", config.ENV)
            return 1
        asyncio.run(send(rendered))
    return 0


if __name__ == "__main__":
    sys.exit(main())
