"""The one layout every pipeline email uses, and what each kind says in it.

These are system emails for the people running the club, not member mail: a
plain card with a state strip, what happened, the event, the note or the
changes, and one button into the admin app. Arabic (RTL) leads; a short
English summary sits under the card.

Colours are the shared GDG palette (the iOS app's ``src/theme/tokens.ts``,
GDG-61): neutral greys and one state colour per kind. Mail clients that honour
``prefers-color-scheme`` get the dark palette.

``render`` only formats; it reads nothing from the database, so
``scripts/render_pipeline_emails.py`` can render every kind for review.
"""

import datetime
import html
from dataclasses import dataclass
from enum import Enum

from app.DB.schema import PipelineNotificationKind as Kind


class State(Enum):
    """light solid, light soft, light ink, dark solid, dark soft, dark ink."""

    WAITING = ("#F9AB00", "#FEF4D6", "#7A4B00", "#FDD663", "#3A2E10", "#FDE293")
    PROBLEM = ("#C5221F", "#FCE8E6", "#A50E0E", "#F28B82", "#3B1F1D", "#F6AEA9")
    INFO = ("#1967D2", "#E8F0FE", "#174EA6", "#8AB4F8", "#1B2A44", "#AECBFA")
    DONE = ("#188038", "#E6F4EA", "#0D652D", "#81C995", "#173222", "#A8DAB5")
    CLOSED = ("#5F6878", "#F0F3F9", "#454C5A", "#9AA3B2", "#1F232B", "#C2C9D4")


@dataclass(frozen=True)
class Copy:
    state: State
    tag: str
    heading: str
    # May name the requesting department as {requester}.
    lede: str
    english: str
    button: str = "افتح الطلب"


COPY: dict[Kind, Copy] = {
    Kind.REQUEST_RECEIVED: Copy(
        State.WAITING,
        "طلب جديد",
        "وصلكم طلب فعالية جديد",
        "أرسل {requester} طلب فعالية لقسمكم، وهو الحين بانتظاركم.",
        "Your department received a new event request.",
    ),
    Kind.MEDIA_RECEIVED: Copy(
        State.WAITING,
        "دوركم",
        "خلص التصميم، والطلب الحين عندكم",
        "سلّم قسم التصميم شغله، وصار دور الإعلام في هذه الفعالية.",
        "Design is done; the request is now with Media.",
    ),
    Kind.RETURNED: Copy(
        State.PROBLEM,
        "رجع للتعديل",
        "رجع طلبكم للتعديل",
        "رجّع قسم التصميم الطلب مع ملاحظات. عندكم 12 ساعة تعدّلونه.",
        "Design returned your request with notes. You have 12 hours to fix it.",
        "عدّل الطلب",
    ),
    Kind.READY_TO_PUBLISH: Copy(
        State.DONE,
        "جاهزة للنشر",
        "فعاليتكم جاهزة للنشر",
        "خلّصت كل الأقسام شغلها، وتقدرون تنشرون الفعالية الحين.",
        "Every team is done; you can publish the event now.",
    ),
    Kind.DATES_CHANGED: Copy(
        State.INFO,
        "تغيّرت التواريخ",
        "تغيّرت تواريخ فعاليتكم",
        "نقل قسم اللوجستيات فعاليتكم لتواريخ ثانية حسب الحجز المتاح.",
        "Logistics moved your event to other dates, the ones it could book.",
    ),
    Kind.CONFIRMATION_CHANGED: Copy(
        State.INFO,
        "تغيّرت التفاصيل",
        "تأكدت فعاليتكم بتفاصيل مختلفة",
        "أكّد قسم اللوجستيات الفعالية بتفاصيل تختلف عن طلبكم، حسب الحجز المتاح.",
        "Logistics confirmed your event with details that differ from what you asked for.",
    ),
    Kind.CANCELLED: Copy(
        State.CLOSED,
        "انلغى",
        "انلغى طلب الفعالية",
        "ألغى {requester} هذا الطلب، فما يحتاج تكملون الشغل عليه.",
        "The requesting department cancelled this request; there is nothing left to do on it.",
    ),
    Kind.HOLD_EXPIRED: Copy(
        State.PROBLEM,
        "انتهى الحجز",
        "انتهت مهلة حجز تواريخكم",
        "مرّت 24 ساعة بدون إرسال الطلب، فانفك حجز التواريخ. بياناتكم محفوظة، احجزوا تواريخ جديدة.",
        "The 24-hour hold ran out and the dates were released. Everything is kept; book new dates.",
    ),
    Kind.OVERRIDDEN: Copy(
        State.PROBLEM,
        "انحجزت تواريخكم",
        "انحجزت تواريخ فعاليتكم لفعالية ثانية",
        "حجز مشرف عام تواريخ فعاليتكم لفعالية ثانية.",
        "A super admin booked your event's dates for another event.",
    ),
    Kind.REQUEST_AMENDED: Copy(
        State.INFO,
        "تحديث",
        "تعدّلت بيانات الفعالية",
        "تعدّلت بيانات هذه الفعالية بعد إرسالها.",
        "This event's details were updated while in the pipeline.",
    ),
    Kind.TASK_REOPENED: Copy(
        State.WAITING,
        "مهمة انفتحت من جديد",
        "تعدّلت الفعالية وانفتحت مهمتكم من جديد",
        "تغيّرت بيانات الفعالية بعد ما خلّصتوا مهمتكم. راجعوا التغييرات وكمّلوها.",
        "This event changed and your team's task was reopened for review.",
        "افتح المهمة",
    ),
}

# What Logistics can confirm differently or an amendment can change, Arabic then English.
FIELD_LABELS = {
    "title": ("اسم الفعالية", "Title"),
    "start_date": ("اليوم الأول", "First day"),
    "end_date": ("اليوم الأخير", "Last day"),
    "day_modes": ("نوع كل يوم", "Each day's mode"),
    "daily_start_time": ("وقت البداية", "Start time"),
    "daily_end_time": ("وقت النهاية", "End time"),
    "venue": ("المكان", "Venue"),
    "room": ("القاعة", "Room"),
    "meet_link": ("رابط اللقاء", "Meeting link"),
    "event_type": ("نوع الفعالية", "Event type"),
    "description": ("الوصف", "Description"),
    "presenter_name": ("المقدّم", "Presenter"),
    "registration": ("التسجيل", "Registration"),
    "audience": ("الجمهور", "Audience"),
    "is_official": ("فعالية رسمية", "Official event"),
    "points_tier": ("فئة النقاط", "Points tier"),
    "partners": ("الأقسام المشاركة", "Partner departments"),
    "poster": ("البوستر", "Poster"),
}
_MODE_LABELS = {"on_site": ("حضوري", "On site"), "online": ("عن بُعد", "Online")}
_DAYS = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
_MONTHS = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)  # fmt: skip

_FONT = "-apple-system,BlinkMacSystemFont,'Segoe UI',Tahoma,'Geeza Pro',Arial,sans-serif"


def department(name: str) -> str:
    """'التصميم' reads as 'قسم التصميم' in a sentence; names that already say قسم stay."""
    name = (name or "").strip()
    return name if not name or name.startswith("قسم") or not _is_arabic(name) else f"قسم {name}"


def _is_arabic(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" for ch in text)


def subject(kind: Kind, title: str | None) -> str:
    heading = COPY[kind].heading
    return f"{heading} · {title}" if title else heading


def _date(value: datetime.date | str | None, english: bool = False) -> str:
    """'الأحد 14 ديسمبر' (Western digits), or 'Sun 14 Dec'. Strings that aren't ISO dates pass through."""
    if isinstance(value, str):
        try:
            value = datetime.date.fromisoformat(value[:10])
        except ValueError:
            return value
    if value is None:
        return "—"
    if english:
        return value.strftime("%a %-d %b")
    return f"{_DAYS[value.weekday()]} {value.day} {_MONTHS[value.month - 1]}"


def date_range(start: datetime.date | None, end: datetime.date | None, english: bool = False) -> str:
    if start is None:
        return "No dates" if english else "بدون تواريخ"
    if end is None or end == start:
        return _date(start, english)
    arrow = " → " if english else " ← "
    return _date(start, english) + arrow + _date(end, english)


def _shown(field: str, value, english: bool) -> str:
    """A changed field's value: blanks as a dash, dates in words, times without seconds, modes per day."""
    language = 1 if english else 0
    if value is None or value == "":
        return "—"
    if field == "poster":
        return ("Old", "Updated")[value != "old"] if english else ("القديم", "الجديد")[value != "old"]
    if field in ("start_date", "end_date"):
        return _date(value, english)
    if field in ("daily_start_time", "daily_end_time") and isinstance(value, str):
        return value[:5]
    if field == "day_modes" and isinstance(value, dict):
        return "، ".join(
            f"{_date(day, english)}: {_MODE_LABELS.get(str(mode), (str(mode), str(mode)))[language]}"
            for day, mode in value.items()
        )
    if isinstance(value, bool):
        return ("لا", "نعم")[value] if not english else ("No", "Yes")[value]
    return str(value)


def _lines(text: str) -> str:
    return html.escape(text).replace("\n", "<br>")


@dataclass(frozen=True)
class Content:
    """Everything an email shows, already read off the request."""

    kind: Kind
    title: str
    requester: str  # the requesting department's Arabic name
    recipient: str  # the department the email goes to
    start: datetime.date | None
    end: datetime.date | None
    link: str
    note: str | None = None
    changes: tuple[dict, ...] = ()
    reason: str | None = None
    by: str | None = None  # who caused it; None when the sweep did


def render(c: Content) -> str:
    copy = COPY[c.kind]
    solid, soft, ink, d_solid, d_soft, d_ink = copy.state.value
    e = html.escape
    requester, recipient = department(c.requester), department(c.recipient)
    lede = copy.lede.format(requester=requester or "القسم الطالب")
    preheader = f"{lede} {c.title}"

    def row(label: str, value: str) -> str:
        return (
            f'<tr><td class="mu" style="padding:5px 0;width:96px;color:#5F6878;font-size:13px;vertical-align:top">{label}</td>'
            f'<td class="tx" style="padding:5px 0;color:#101114;font-size:14px;font-weight:600">{value}</td></tr>'
        )

    sections = []
    if c.note:
        sections.append(
            '<tr><td class="pad" style="padding:20px 28px 0">'
            '<div class="mu" style="font-size:12px;color:#5F6878;margin-bottom:6px">الملاحظات</div>'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
            f'<td class="strip" width="3" style="background:{solid}"></td>'
            f'<td class="tx" style="padding:2px 12px 2px 0;font-size:14px;line-height:1.8;color:#101114">{_lines(c.note)}</td>'
            "</tr></table></td></tr>"
        )
    if c.changes or c.reason:
        rows = "".join(
            "<tr>"
            f'<td class="mu ln" style="padding:9px 12px;font-size:13px;color:#454C5A;border-top:1px solid #E3E8F1">'
            f"{e(FIELD_LABELS.get(ch['field'], (ch['field'],))[0])}</td>"
            f'<td class="mu ln" style="padding:9px 12px;font-size:13px;color:#5F6878;border-top:1px solid #E3E8F1;text-decoration:line-through">'
            f"<bdi>{e(_shown(ch['field'], ch.get('from'), False))}</bdi></td>"
            f'<td class="tx ln" style="padding:9px 12px;font-size:13px;color:#101114;font-weight:700;border-top:1px solid #E3E8F1">'
            f"<bdi>{e(_shown(ch['field'], ch.get('to'), False))}</bdi></td></tr>"
            for ch in c.changes
        )
        table = (
            '<div class="mu" style="font-size:12px;color:#5F6878;margin-bottom:6px">وش تغيّر</div>'
            '<table role="presentation" class="ln" width="100%" cellpadding="0" cellspacing="0" '
            'style="border:1px solid #E3E8F1;border-radius:6px;border-collapse:separate">'
            '<tr class="sunk" style="background:#F0F3F9">'
            '<td class="mu" style="padding:7px 12px;font-size:12px;color:#454C5A">الحقل</td>'
            '<td class="mu" style="padding:7px 12px;font-size:12px;color:#454C5A">كان</td>'
            '<td class="mu" style="padding:7px 12px;font-size:12px;color:#454C5A">صار</td></tr>'
            f"{rows}</table>"
            if rows
            else ""
        )
        reason = (
            f'<p class="tx" style="margin:12px 0 0;font-size:14px;line-height:1.8;color:#101114">'
            f'<span class="mu" style="color:#5F6878">السبب: </span>{_lines(c.reason)}</p>'
            if c.reason
            else ""
        )
        sections.append(f'<tr><td class="pad" style="padding:20px 28px 0">{table}{reason}</td></tr>')

    by = f'<p class="mu" style="margin:14px 0 0;font-size:12px;color:#5F6878">بواسطة {e(c.by)}</p>' if c.by else ""
    english_changes = "".join(
        f"<br>{e(FIELD_LABELS.get(ch['field'], (ch['field'], ch['field']))[1])}: "
        f"<bdi>{e(_shown(ch['field'], ch.get('from'), True))}</bdi> → <bdi>{e(_shown(ch['field'], ch.get('to'), True))}</bdi>"
        for ch in c.changes
    )

    return f"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
@media (prefers-color-scheme: dark) {{
  .bg{{background:#0E1014!important}} .card{{background:#171A20!important;border-color:#2A2F38!important}}
  .tx{{color:#F4F6FA!important}} .mu{{color:#9AA3B2!important}} .sunk{{background:#1F232B!important}}
  .ln{{border-color:#2A2F38!important}} .btn{{background:#F4F6FA!important}} .btn a{{color:#101114!important}}
  .tag{{background:{d_soft}!important;color:{d_ink}!important}} .strip{{background:{d_solid}!important}}
  .lnk{{color:#8AB4F8!important}}
}}
@media (max-width:480px) {{ .pad{{padding-left:18px!important;padding-right:18px!important}} }}
</style></head>
<body class="bg" style="margin:0;padding:0;background:#F6F8FC">
<div style="display:none;max-height:0;overflow:hidden">{e(preheader)}</div>
<table role="presentation" class="bg" width="100%" cellpadding="0" cellspacing="0" style="background:#F6F8FC;font-family:{_FONT}">
<tr><td align="center" style="padding:28px 12px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px">
<tr><td style="padding:0 4px 14px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
  <td class="tx" style="font-size:14px;font-weight:700;color:#101114">GDG Qassim <span class="mu" style="font-weight:400;color:#5F6878">· مسار الفعاليات</span></td>
  <td class="mu" align="left" style="font-size:12px;color:#5F6878">إلى {e(recipient)}</td>
</tr></table></td></tr>
<tr><td class="card" style="background:#FFFFFF;border:1px solid #E3E8F1;border-radius:8px;overflow:hidden">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0">
  <tr><td class="strip" height="4" style="background:{solid};font-size:0;line-height:0">&nbsp;</td></tr>
  <tr><td class="pad" style="padding:24px 28px 0">
    <span class="tag" style="display:inline-block;background:{soft};color:{ink};font-size:12px;font-weight:700;padding:3px 9px;border-radius:4px">{e(copy.tag)}</span>
    <h1 class="tx" style="margin:12px 0 6px;font-size:22px;line-height:1.45;color:#101114">{e(copy.heading)}</h1>
    <p class="mu" style="margin:0;font-size:15px;line-height:1.8;color:#454C5A">{e(lede)}</p>
  </td></tr>
  <tr><td class="pad" style="padding:20px 28px 0">
    <table role="presentation" class="sunk" width="100%" cellpadding="0" cellspacing="0" style="background:#F0F3F9;border-radius:6px">
    <tr><td style="padding:10px 14px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0">
      {row("الفعالية", e(c.title))}{row("القسم الطالب", e(requester or "—"))}{row("التواريخ", e(date_range(c.start, c.end)))}
    </table></td></tr></table>
  </td></tr>
  {"".join(sections)}
  <tr><td class="pad" style="padding:24px 28px 26px">
    <table role="presentation" cellpadding="0" cellspacing="0"><tr><td class="btn" style="background:#101114;border-radius:6px">
      <a href="{e(c.link)}" style="display:inline-block;padding:11px 22px;font-size:15px;font-weight:700;color:#FFFFFF;text-decoration:none">{e(copy.button)}</a>
    </td></tr></table>{by}
  </td></tr>
</table></td></tr>
<tr><td dir="ltr" class="mu" style="padding:18px 6px 0;text-align:left;font-size:13px;line-height:1.6;color:#5F6878">
  <span class="tx" style="color:#101114;font-weight:600">{e(copy.english)}</span><br>
  {e(c.title)} · {e(date_range(c.start, c.end, english=True))}{english_changes}<br>
  <a class="lnk" href="{e(c.link)}" style="color:#1967D2">Open in the admin app</a>
</td></tr>
<tr><td class="mu" style="padding:22px 6px 0;font-size:12px;line-height:1.7;color:#5F6878">
  وصلك هذا الإيميل لأنك في {e(recipient)}.
</td></tr>
</table></td></tr></table></body></html>"""
