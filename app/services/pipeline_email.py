"""What each pipeline email says. The layout is ``system_email``'s.

Every email names what happened (``heading``) and what the department does now
(``ask``), specific to its team where the work differs. When details changed,
the heading names them ("تغيير في التواريخ والقاعة") and the facts are the new
values with the old ones under them. Arabic leads; one English sentence closes it.

``render`` only formats; it reads nothing from the database, so
``scripts/render_pipeline_emails.py`` can render every kind for review.
"""

import datetime
from dataclasses import dataclass

from app.DB.schema import PipelineNotificationKind as Kind
from app.DB.schema import PipelineTeam as Team
from app.services import system_email
from app.services.system_email import Fact, Note, SystemEmail


@dataclass(frozen=True)
class Copy:
    art: str
    heading: str
    ask: str
    english: str
    button: str = "افتح الطلب"
    detail: str | None = None


COPY: dict[Kind, Copy] = {
    Kind.REQUEST_RECEIVED: Copy(
        "new",
        "وصلكم طلب فعالية جديد",
        "راجعوا الطلب وابدؤوا شغلكم عليه.",
        "Your department has a new event request to work on.",
    ),
    Kind.MEDIA_RECEIVED: Copy(
        "your-turn",
        "البوستر جاهز، والدور عليكم",
        "انشروا البوستر في حسابات النادي، وأضيفوا الروابط في الطلب.",
        "The poster is ready. Post it on the club's accounts and add the links to the request.",
    ),
    Kind.RETURNED: Copy(
        "returned",
        "رجع طلبكم للتعديل",
        "عندكم 12 ساعة تعدّلونه وترسلونه من جديد.",
        "Design returned your request with notes. You have 12 hours to fix it and send it again.",
        button="عدّل الطلب",
    ),
    Kind.READY_TO_PUBLISH: Copy(
        "ready",
        "فعاليتكم جاهزة للنشر",
        "راجعوا الصفحة وانشروها.",
        "Every team is done. You can publish the event now.",
        button="راجعها وانشرها",
        detail="كل الأقسام خلّصت شغلها.",
    ),
    Kind.DATES_CHANGED: Copy(
        "dates",
        "تغيّرت تواريخ فعاليتكم",
        "تأكدوا إن التواريخ الجديدة تناسبكم.",
        "Logistics moved your event to dates it could book. Check that they work for you.",
        detail="قسم اللوجستيات نقلها حسب الحجز المتاح.",
    ),
    Kind.CONFIRMATION_CHANGED: Copy(
        "details",
        "تأكدت فعاليتكم بتفاصيل مختلفة",
        "تأكدوا إن التفاصيل الجديدة تناسبكم.",
        "Logistics confirmed your event with different details. Check that they work for you.",
        detail="قسم اللوجستيات أكّدها حسب الحجز المتاح.",
    ),
    Kind.CANCELLED: Copy(
        "cancelled",
        "انلغى طلب الفعالية",
        "ما يحتاج تكمّلون الشغل عليه.",
        "The requesting department cancelled this request. There is nothing left to do on it.",
    ),
    Kind.HOLD_EXPIRED: Copy(
        "expired",
        "انتهت مهلة حجز تواريخكم",
        "احجزوا تواريخ جديدة وأرسلوا الطلب.",
        "The 24-hour hold ran out and the dates were released. Everything else is kept.",
        detail="مرّت 24 ساعة والطلب ما انرسل. باقي بياناته محفوظة.",
    ),
    Kind.OVERRIDDEN: Copy(
        "taken",
        "انحجزت تواريخكم لفعالية ثانية",
        "احجزوا تواريخ جديدة وأرسلوا الطلب من جديد.",
        "A super admin booked your dates for another event. Your request is a draft again, with the rest kept.",
        detail="رجع طلبكم مسودة، وباقي بياناته محفوظة.",
    ),
    Kind.REQUEST_AMENDED: Copy(
        "details",
        "تعدّلت بيانات الفعالية",
        "راجعوا التعديل قبل تكمّلون شغلكم.",
        "This event's details changed after it was submitted. Check them before you carry on.",
    ),
    Kind.TASK_REOPENED: Copy(
        "again",
        "انفتحت مهمتكم من جديد",
        "راجعوا المهمة وكمّلوها من جديد.",
        "Your team's finished task on this event was reopened. Finish it again.",
        button="افتح المهمة",
    ),
}

# A super admin took the dates and cancelled the request with them, instead of sending it back to a draft.
OVERRIDDEN_AND_CANCELLED = Copy(
    "cancelled",
    "انحجزت تواريخكم وانلغى طلبكم",
    "ما يحتاج منكم شي على هذا الطلب.",
    "A super admin booked your dates for another event and cancelled your request.",
    detail="مشرف عام حجزها لفعالية ثانية.",
)

# What the team does now, where that differs by team.
NEW_REQUEST_ASKS = {Team.DESIGN: "صمّموا البوستر وسلّموه في الطلب.", Team.LOGISTICS: "أكّدوا الحجز وتفاصيل الفعالية."}
# Reopened because the event changed, and reopened by hand with a note.
REOPENED_ASKS = {
    Team.DESIGN: "حدّثوا البوستر بالتفاصيل الجديدة وسلّموه من جديد.",
    Team.LOGISTICS: "عدّلوا الحجز على التفاصيل الجديدة وأكّدوه.",
    Team.MEDIA: "حدّثوا المنشورات بالتفاصيل الجديدة.",
}
REOPENED_BY_HAND_ASKS = {
    Team.DESIGN: "راجعوا الملاحظة وسلّموا البوستر من جديد.",
    Team.LOGISTICS: "راجعوا الملاحظة وأكّدوا الحجز من جديد.",
    Team.MEDIA: "راجعوا الملاحظة وكمّلوا النشر من جديد.",
}

# What Logistics can confirm differently or an amendment can change.
FIELD_LABELS = {
    "title": "اسم الفعالية",
    "dates": "التواريخ",
    "start_date": "اليوم الأول",
    "end_date": "اليوم الأخير",
    "day_modes": "نوع كل يوم",
    "daily_start_time": "وقت البداية",
    "daily_end_time": "وقت النهاية",
    "venue": "المكان",
    "room": "القاعة",
    "meet_link": "رابط اللقاء",
    "event_type": "نوع الفعالية",
    "description": "الوصف",
    "presenter_name": "المقدّم",
    "presenter_email": "إيميل المقدّم",
    "location_scope": "نطاق المكان",
    "registration": "التسجيل",
    "audience": "الفئة المستهدفة",
    "expected_accepted": "عدد المقبولين المتوقع",
    "help_needed": "المساعدة المطلوبة",
    "is_official": "رسمية الفعالية",
    "points_tier": "فئة النقاط",
    "partners": "الأقسام المشاركة",
    "poster": "البوستر",
}
# Values that are ids or files: the email says they changed, not what they were.
_UNREADABLE = {"points_tier": "تحدّثت", "partners": "تحدّثت", "help_needed": "تحدّثت", "poster": "فيه بوستر جديد"}
_HIDDEN = {"meet_event_id"}
_VALUE_LABELS = {
    "event_type": {
        "course": "دورة",
        "bootcamp": "معسكر",
        "meetup": "لقاء",
        "workshop": "ورشة",
        "competition": "مسابقة",
    },
    "location_scope": {"inside": "داخل الجامعة", "outside": "خارج الجامعة"},
    "audience": {"male": "طلاب", "female": "طالبات", "mixed": "طلاب وطالبات", "none": "لا يتطلب حضور"},
    "registration": {"acceptance": "يتطلب قبول", "open": "تسجيل فقط", "none": "بدون تسجيل"},
    "is_official": {"True": "رسمية", "False": "غير رسمية"},
}
_MODES = {"on_site": "حضوري", "online": "عن بُعد"}
_LONGEST_VALUE = 120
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


def _parsed(value: datetime.date | str | None) -> datetime.date | None:
    if not isinstance(value, str):
        return value
    try:
        return datetime.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _day(value: datetime.date) -> str:
    return f"{value.day} {_MONTHS[value.month - 1]}"


def _joined(start: datetime.date, end: datetime.date, first: str, last: str) -> str:
    """Two days in a row are "و"; longer is a range."""
    return f"{first} و{last}" if (end - start).days == 1 else f"{first} إلى {last}"


def date_range(start: datetime.date | None, end: datetime.date | None) -> str:
    """'21 ديسمبر', '21 و22 ديسمبر' or '21 إلى 24 ديسمبر': the month once when it's the same one."""
    if start is None:
        return "بدون تاريخ"
    if end is None or end == start:
        return _day(start)
    same_month = (start.year, start.month) == (end.year, end.month)
    return _joined(start, end, str(start.day) if same_month else _day(start), _day(end))


def weekdays(start: datetime.date | None, end: datetime.date | None) -> str | None:
    if start is None:
        return None
    if end is None or end == start:
        return _DAYS[start.weekday()]
    return _joined(start, end, _DAYS[start.weekday()], _DAYS[end.weekday()])


def _shown(field: str, value) -> str:
    """A changed field's value: dates and choices in words, times without seconds, modes per day."""
    if value is None or value == "":
        return "بدون"
    if field == "dates":
        return date_range(_parsed(value[0]), _parsed(value[1]))
    if field in ("start_date", "end_date"):
        return date_range(_parsed(value), None)
    if field in ("daily_start_time", "daily_end_time") and isinstance(value, str):
        return value[:5]
    if field == "day_modes" and isinstance(value, dict):
        return "، ".join(
            f"{date_range(_parsed(day), None)}: {_MODES.get(str(mode), str(mode))}" for day, mode in value.items()
        )
    text = str(value)
    if label := _VALUE_LABELS.get(field, {}).get(text):
        return label
    return text if len(text) <= _LONGEST_VALUE else text[:_LONGEST_VALUE].rstrip() + "..."


def _change_facts(changes: tuple[dict, ...]) -> tuple[Fact, ...]:
    """Each change as its new value, with the old one under it. Both dates moving is one change."""
    by_field = {ch["field"]: (ch.get("from"), ch.get("to")) for ch in changes if ch["field"] not in _HIDDEN}
    if "start_date" in by_field and "end_date" in by_field:
        dates = zip(by_field.pop("start_date"), by_field.pop("end_date"))
        by_field = {"dates": tuple(dates)} | by_field
    facts = []
    for field, (old, new) in by_field.items():
        name = FIELD_LABELS.get(field, field)
        if field in _UNREADABLE:
            facts.append(Fact(name, _UNREADABLE[field]))
        else:
            facts.append(Fact(name, _shown(field, new), None if old in (None, "") else f"بدل {_shown(field, old)}"))
    return tuple(facts)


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
    team: Team | None = None  # the team the recipient department is, if it is one


def _heading(c: Content, copy: Copy, facts: tuple[Fact, ...]) -> str:
    """Name what changed where the change is the news; past two changes the facts list them."""
    if c.kind not in (Kind.TASK_REOPENED, Kind.REQUEST_AMENDED) or not facts:
        return copy.heading
    if len(facts) > 2:
        return "تغيّرت تفاصيل الفعالية"
    return "تغيير في " + " و".join(fact.label for fact in facts)


def _ask(c: Content, copy: Copy) -> str:
    asks: dict[Team, str] = {}
    if c.kind == Kind.REQUEST_RECEIVED:
        asks = NEW_REQUEST_ASKS
    elif c.kind == Kind.TASK_REOPENED:
        asks = REOPENED_ASKS if c.changes else REOPENED_BY_HAND_ASKS
    return asks.get(c.team, copy.ask) if c.team else copy.ask


def render(c: Content) -> str:
    copy = _copy(c.kind, c.cancelled)
    requester, recipient = department(c.requester), department(c.recipient)
    changed = _change_facts(c.changes)
    facts = changed
    if not facts:
        facts = (Fact("التاريخ", date_range(c.start, c.end), weekdays(c.start, c.end)),)
        if requester and requester != recipient:
            facts += (Fact("القسم الطالب", requester),)
    said = "\n".join(text for text in (c.note, c.reason) if text)

    return system_email.render(
        SystemEmail(
            art=copy.art,
            title=c.title,
            heading=_heading(c, copy, changed),
            ask=_ask(c, copy),
            detail=copy.detail,
            facts=facts,
            note=Note(c.by, said) if said else None,
            button=copy.button,
            link=c.link,
            recipient=recipient,
            by=c.by,
            english=copy.english,
        )
    )
