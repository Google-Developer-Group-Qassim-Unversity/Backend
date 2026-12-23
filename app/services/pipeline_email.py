"""What each pipeline email says. The layout is ``system_email``'s.

Every kind answers two questions: what happened (``lede``) and what the
department does now (``ask``). ``your_turn`` marks the ones that wait on it.
Arabic leads; a short English summary sits under the card.

``render`` only formats; it reads nothing from the database, so
``scripts/render_pipeline_emails.py`` can render every kind for review.
"""

import datetime
from dataclasses import dataclass

from app.DB.schema import PipelineNotificationKind as Kind
from app.services import system_email
from app.services.system_email import SystemEmail, Tone


@dataclass(frozen=True)
class Copy:
    tone: Tone
    tag: str
    heading: str
    lede: str  # may name the requesting department as {requester}
    ask: str
    english: str
    your_turn: bool = False
    button: str = "افتح الطلب"


COPY: dict[Kind, Copy] = {
    Kind.REQUEST_RECEIVED: Copy(
        Tone.WAITING,
        "طلب جديد",
        "وصلكم طلب فعالية جديد",
        "{requester} أرسل لكم طلب فعالية.",
        "راجعوا الطلب وابدؤوا شغلكم عليه.",
        "Your department has a new event request to work on.",
        your_turn=True,
    ),
    Kind.MEDIA_RECEIVED: Copy(
        Tone.WAITING,
        "دوركم",
        "خلص التصميم والدور عليكم",
        "قسم التصميم سلّم شغله على هذي الفعالية.",
        "كمّلوا شغل الإعلام عليها.",
        "Design is done. It's Media's turn on this event.",
        your_turn=True,
    ),
    Kind.RETURNED: Copy(
        Tone.PROBLEM,
        "رجع للتعديل",
        "رجع طلبكم للتعديل",
        "قسم التصميم رجّع الطلب مع ملاحظات.",
        "عندكم 12 ساعة تعدّلونه وترسلونه من جديد.",
        "Design returned your request with notes. You have 12 hours to fix it and send it again.",
        your_turn=True,
        button="عدّل الطلب",
    ),
    Kind.READY_TO_PUBLISH: Copy(
        Tone.DONE,
        "جاهزة للنشر",
        "فعاليتكم جاهزة للنشر",
        "كل الأقسام خلّصت شغلها.",
        "باقي عليكم تنشرونها.",
        "Every team is done. You can publish the event now.",
        your_turn=True,
        button="راجعها وانشرها",
    ),
    Kind.DATES_CHANGED: Copy(
        Tone.INFO,
        "تغيّرت التواريخ",
        "تغيّرت تواريخ فعاليتكم",
        "قسم اللوجستيات نقل الفعالية لتواريخ ثانية حسب الحجز المتاح.",
        "تأكدوا إن التواريخ الجديدة تناسبكم.",
        "Logistics moved your event to dates it could book. Check that they work for you.",
    ),
    Kind.CONFIRMATION_CHANGED: Copy(
        Tone.INFO,
        "تغيّرت التفاصيل",
        "تأكدت فعاليتكم بتفاصيل مختلفة",
        "قسم اللوجستيات أكّد الفعالية بتفاصيل تختلف عن طلبكم، حسب الحجز المتاح.",
        "تأكدوا إن التفاصيل الجديدة تناسبكم.",
        "Logistics confirmed your event with different details. Check that they work for you.",
    ),
    Kind.CANCELLED: Copy(
        Tone.CLOSED,
        "انلغى",
        "انلغى طلب الفعالية",
        "{requester} ألغى هذا الطلب.",
        "ما يحتاج تكمّلون الشغل عليه.",
        "The requesting department cancelled this request. There is nothing left to do on it.",
    ),
    Kind.HOLD_EXPIRED: Copy(
        Tone.PROBLEM,
        "انتهى الحجز",
        "انتهت مهلة حجز تواريخكم",
        "مرّت 24 ساعة بدون إرسال الطلب، فانفك حجز التواريخ. بيانات الطلب محفوظة.",
        "احجزوا تواريخ جديدة وأرسلوا الطلب.",
        "The 24-hour hold ran out and the dates were released. Everything else is kept. Book new dates and submit.",
        your_turn=True,
    ),
    Kind.OVERRIDDEN: Copy(
        Tone.PROBLEM,
        "راحت التواريخ",
        "انحجزت تواريخكم لفعالية ثانية",
        "مشرف عام حجز تواريخكم لفعالية ثانية، فرجع طلبكم مسودة. بيانات الطلب محفوظة.",
        "احجزوا تواريخ جديدة وأرسلوا الطلب من جديد.",
        "A super admin booked your dates for another event. Your request is a draft again. Book new dates and submit.",
        your_turn=True,
    ),
    Kind.REQUEST_AMENDED: Copy(
        Tone.INFO,
        "تحديث",
        "تعدّلت بيانات الفعالية",
        "فيه بيانات تغيّرت بعد إرسال الطلب.",
        "راجعوها قبل تكمّلون شغلكم.",
        "This event's details changed after it was submitted. Check them before you carry on.",
    ),
    Kind.TASK_REOPENED: Copy(
        Tone.WAITING,
        "انفتحت من جديد",
        "انفتحت مهمتكم من جديد",
        "انفتحت مهمتكم على هذي الفعالية بعد ما خلّصتوها.",
        "راجعوا المطلوب وكمّلوها.",
        "Your team's finished task on this event was reopened. Review it and finish it again.",
        your_turn=True,
        button="افتح المهمة",
    ),
}

# A super admin took the dates and cancelled the request with them, instead of sending it back to a draft.
OVERRIDDEN_AND_CANCELLED = Copy(
    Tone.CLOSED,
    "انلغى",
    "انحجزت تواريخكم وانلغى طلبكم",
    "مشرف عام حجز تواريخكم لفعالية ثانية وألغى الطلب.",
    "ما يحتاج منكم شي على هذا الطلب.",
    "A super admin booked your dates for another event and cancelled your request. There is nothing left to do on it.",
)

# What Logistics can confirm differently or an amendment can change, Arabic then English.
FIELD_LABELS = {
    "title": ("اسم الفعالية", "Title"),
    "dates": ("التواريخ", "Dates"),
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
    "presenter_email": ("إيميل المقدّم", "Presenter's email"),
    "location_scope": ("داخل أو خارج الجامعة", "On or off campus"),
    "registration": ("التسجيل", "Registration"),
    "audience": ("الفئة المستهدفة", "Audience"),
    "expected_accepted": ("عدد المقبولين المتوقع", "Expected accepted"),
    "help_needed": ("المساعدة المطلوبة", "Help needed"),
    "is_official": ("فعالية رسمية", "Official event"),
    "points_tier": ("فئة النقاط", "Points tier"),
    "partners": ("الأقسام المشاركة", "Partner departments"),
    "poster": ("البوستر", "Poster"),
}
# Values that are ids or files: the email says they changed, not what they were.
_UNREADABLE = {"points_tier", "partners", "help_needed", "poster"}
_HIDDEN = {"meet_event_id"}
_MODES = {"on_site": ("حضوري", "On site"), "online": ("عن بُعد", "Online")}
_VALUE_LABELS = {
    "event_type": {
        "course": ("دورة", "Course"),
        "bootcamp": ("معسكر", "Bootcamp"),
        "meetup": ("لقاء", "Meetup"),
        "workshop": ("ورشة", "Workshop"),
        "competition": ("مسابقة", "Competition"),
    },
    "location_scope": {"inside": ("داخل الجامعة", "On campus"), "outside": ("خارج الجامعة", "Off campus")},
    "audience": {
        "male": ("طلاب", "Men"),
        "female": ("طالبات", "Women"),
        "mixed": ("طلاب وطالبات", "Men and women"),
        "none": ("لا يتطلب حضور", "No attendance"),
    },
    "registration": {
        "acceptance": ("يتطلب قبول", "By acceptance"),
        "open": ("تسجيل فقط", "Open"),
        "none": ("بدون تسجيل", "None"),
    },
}
_LONGEST_VALUE = 200
_DAYS = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
_MONTHS = (
    "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
    "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
)  # fmt: skip


def department(name: str) -> str:
    """'التصميم' reads as 'قسم التصميم' in a sentence; names that already say قسم stay."""
    name = (name or "").strip()
    return name if not name or name.startswith("قسم") or not _is_arabic(name) else f"قسم {name}"


def _is_arabic(text: str) -> bool:
    return any("\u0600" <= ch <= "\u06ff" for ch in text)


def subject(kind: Kind, title: str | None, cancelled: bool = False) -> str:
    heading = _copy(kind, cancelled).heading
    return f"{heading} · {title}" if title else heading


def _copy(kind: Kind, cancelled: bool) -> Copy:
    return OVERRIDDEN_AND_CANCELLED if kind == Kind.OVERRIDDEN and cancelled else COPY[kind]


def _date(value: datetime.date, english: bool) -> str:
    """'الأحد 14 ديسمبر' (Western digits), or 'Sun 14 Dec'."""
    if english:
        return value.strftime("%a %-d %b")
    return f"{_DAYS[value.weekday()]} {value.day} {_MONTHS[value.month - 1]}"


def _parsed(value: datetime.date | str | None) -> datetime.date | None:
    if not isinstance(value, str):
        return value
    try:
        return datetime.date.fromisoformat(value[:10])
    except ValueError:
        return None


def date_range(start: datetime.date | None, end: datetime.date | None, english: bool = False) -> str:
    if start is None:
        return "No dates" if english else "بدون تواريخ"
    if end is None or end == start:
        return _date(start, english)
    first = _date(start, english)
    if (start.year, start.month) == (end.year, end.month):
        first = first.rsplit(" ", 1)[0]  # 'الاثنين 14 إلى الثلاثاء 15 ديسمبر': the month once
    return first + (" to " if english else " إلى ") + _date(end, english)


def _shown(field: str, value, english: bool) -> str:
    """A changed field's value: dates and choices in words, times without seconds, modes per day."""
    if value is None or value == "":
        return "Empty" if english else "بدون"
    if field == "dates":
        return date_range(_parsed(value[0]), _parsed(value[1]), english)
    if field in ("start_date", "end_date"):
        return date_range(_parsed(value), None, english)
    if field in ("daily_start_time", "daily_end_time") and isinstance(value, str):
        return value[:5]
    if field == "day_modes" and isinstance(value, dict):
        return (", " if english else "، ").join(
            f"{date_range(_parsed(day), None, english)}: {_MODES.get(str(mode), (str(mode), str(mode)))[english]}"
            for day, mode in value.items()
        )
    if isinstance(value, bool):
        return (("لا", "نعم"), ("No", "Yes"))[english][value]
    text = str(value)
    if label := _VALUE_LABELS.get(field, {}).get(text):
        return label[english]
    return text if len(text) <= _LONGEST_VALUE else text[:_LONGEST_VALUE].rstrip() + "..."


def _change_rows(changes: tuple[dict, ...], english: bool) -> list[tuple[str, str | None, str]]:
    """``(name, old, new)`` for each change. Both dates moving is one change, of the range."""
    by_field = {ch["field"]: (ch.get("from"), ch.get("to")) for ch in changes if ch["field"] not in _HIDDEN}
    if "start_date" in by_field and "end_date" in by_field:
        dates = zip(by_field.pop("start_date"), by_field.pop("end_date"))
        by_field = {"dates": tuple(dates)} | by_field
    rows = []
    for field, (old, new) in by_field.items():
        name = FIELD_LABELS.get(field, (field, field))[english]
        if field in _UNREADABLE:
            rows.append((name, None, "Updated" if english else "تحدّث"))
        else:
            rows.append((name, _shown(field, old, english), _shown(field, new, english)))
    return rows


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
    cancelled: bool = False  # the request is cancelled as of this email


def render(c: Content) -> str:
    copy = _copy(c.kind, c.cancelled)
    requester = department(c.requester) or "القسم الطالب"
    rows = _change_rows(c.changes, english=False)
    blocks = []
    if c.note:
        blocks.append(system_email.note("الملاحظات", c.note))
    if rows:
        blocks.append(system_email.changes("وش تغيّر", rows))
    if c.reason:
        blocks.append(system_email.note("السبب", c.reason))

    # The dates are already the new ones, so a change to them needs no line of its own.
    changed = tuple(ch for ch in c.changes if ch["field"] not in ("start_date", "end_date"))
    english_facts = [("Event", c.title), ("Dates", date_range(c.start, c.end, english=True))]
    english_facts += [(name, new) for name, _, new in _change_rows(changed, english=True)]

    return system_email.render(
        SystemEmail(
            tone=copy.tone,
            tag=copy.tag,
            heading=copy.heading,
            lede=copy.lede.format(requester=requester),
            ask=copy.ask,
            your_turn=copy.your_turn,
            button=copy.button,
            link=c.link,
            recipient=department(c.recipient),
            subject_title=c.title,
            facts=(("التواريخ", date_range(c.start, c.end)), ("القسم الطالب", requester)),
            blocks=tuple(blocks),
            english=copy.english,
            english_facts=tuple(english_facts),
            by=c.by,
        )
    )
