"""What each pipeline email says. The layout is ``system_email``'s.

Every email names what happened (``heading``) and what the department does now
(``ask``), specific to its team where the work differs. When details changed,
the heading names them ("تغيير في التواريخ والقاعة") and the facts are the new
values with the old ones under them. Arabic leads; one English sentence closes it.

``render`` only formats; it reads nothing from the database, so
``scripts/render_pipeline_emails.py`` can render every kind for review.
"""

import datetime
from dataclasses import dataclass, replace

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
    button: str
    detail: str | None = None


COPY: dict[Kind, Copy] = {
    Kind.REQUEST_RECEIVED: Copy(
        "new",
        "وصلكم طلب فعالية جديد",
        "شوفوا التفاصيل وابدوا شغلكم.",
        "Your department has a new event to work on.",
        button="شوف تفاصيل الفعالية",
    ),
    Kind.MEDIA_RECEIVED: Copy(
        "your-turn",
        "البوستر جاهز، والدور عليكم",
        "انشروا البوستر في حسابات النادي، وبعدها سجّلوا وين نشرتوه.",
        "The poster is ready. Post it on the club's accounts, then record where you posted it.",
        button="شوف البوستر",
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
        "راجعوا التفاصيل وانشروها للأعضاء.",
        "Every department is done. Check the details and publish the event.",
        button="راجع الفعالية وانشرها",
        detail="كل الأقسام خلّصت شغلها.",
    ),
    Kind.DATES_CHANGED: Copy(
        "dates",
        "تغيّرت تواريخ فعاليتكم",
        "تأكدوا إن التواريخ الجديدة تناسبكم.",
        "Logistics changed your event's dates when confirming the booking. Check that they work for you.",
        button="شوف التواريخ الجديدة",
        detail="قسم اللوجستيات غيّرها وقت تأكيد الحجز.",
    ),
    Kind.CONFIRMATION_CHANGED: Copy(
        "details",
        "تأكدت فعاليتكم وتغيّرت تفاصيلها",
        "تأكدوا إن التفاصيل الجديدة تناسبكم.",
        "Logistics confirmed your event with different details. Check that they work for you.",
        button="شوف التفاصيل الجديدة",
        detail="قسم اللوجستيات غيّرها وقت تأكيد الحجز.",
    ),
    Kind.CANCELLED: Copy(
        "cancelled",
        "انلغى طلب الفعالية",
        "تقدرون توقفون شغلكم عليه.",
        "This event request was cancelled. You can stop working on it.",
        button="شوف الطلب الملغي",
    ),
    Kind.HOLD_ENDING: Copy(
        "dates",
        "حجز تواريخكم قرب ينتهي",
        "كمّلوا الطلب وأرسلوه عشان ما تروح عليكم التواريخ.",
        "The hold on your dates ends soon. Finish the request and send it to keep them.",
        button="كمّل الطلب",
    ),
    Kind.HOLD_EXPIRED: Copy(
        "expired",
        "انتهى حجز تواريخكم",
        "اختاروا تواريخ جديدة وأرسلوا الطلب.",
        "The 24-hour hold on your dates ran out. Pick new dates and send the request. Everything else is saved.",
        button="اختر تواريخ جديدة",
        detail="مرّت 24 ساعة والطلب ما انرسل. باقي اللي عبّيتوه محفوظ.",
    ),
    Kind.OVERRIDDEN: Copy(
        "taken",
        "انحجزت تواريخكم لفعالية ثانية",
        "اختاروا تواريخ جديدة وأرسلوا الطلب من جديد.",
        "A super admin gave your dates to another event. Pick new dates and send the request again.",
        button="اختر تواريخ جديدة",
        detail="رجع طلبكم مسودة، وباقي اللي عبّيتوه محفوظ.",
    ),
    Kind.REQUEST_AMENDED: Copy(
        "details",
        "تغيّرت تفاصيل الفعالية",
        "تأكدوا إن التغيير ما يأثر على شغلكم.",
        "This event's details changed. Check that your work still fits.",
        button="شوف الفعالية بعد التغيير",
    ),
    # The event changed after the team finished; REOPENED_BY_HAND is a person asking for a fix.
    Kind.TASK_REOPENED: Copy(
        "again",
        "تغيّرت تفاصيل الفعالية",
        "عدّلوا شغلكم على التفاصيل الجديدة.",
        "The event changed after your team finished. Update your work to match.",
        button="شوف التفاصيل الجديدة",
    ),
}

REOPENED_BY_HAND = Copy(
    "again",
    "شغلكم يحتاج تعديل",
    "شوفوا الملاحظة وعدّلوا عليها.",
    "Your team's work on this event needs a fix. The note says what.",
    button="شوف تفاصيل الفعالية",
)

# A super admin took the dates and cancelled the request with them, instead of sending it back to a draft.
OVERRIDDEN_AND_CANCELLED = Copy(
    "cancelled",
    "انحجزت تواريخكم وانلغى طلبكم",
    "ما يحتاج تسوون شي.",
    "A super admin gave your dates to another event and cancelled your request. There is nothing to do.",
    button="شوف الطلب الملغي",
    detail="سوبر ادمن حجزها لفعالية ثانية.",
)

# What the team does now, in its own words. Each button names what the team finds on the request's page.
TEAM_COPY: dict[tuple[Kind, Team], dict[str, str]] = {
    (Kind.REQUEST_RECEIVED, Team.DESIGN): {"ask": "صمّموا البوستر وارفعوه في صفحة الطلب."},
    (Kind.REQUEST_RECEIVED, Team.LOGISTICS): {"ask": "احجزوا للفعالية، وبعدها أكّدوا تفاصيل الحجز."},
    (Kind.TASK_REOPENED, Team.DESIGN): {
        "ask": "عدّلوا البوستر على التفاصيل الجديدة وارفعوه.",
        "button": "ارفع البوستر الجديد",
    },
    (Kind.TASK_REOPENED, Team.LOGISTICS): {
        "ask": "عدّلوا الحجز على التفاصيل الجديدة وأكّدوه.",
        "button": "راجع الحجز وأكّده",
    },
    (Kind.TASK_REOPENED, Team.MEDIA): {"ask": "عدّلوا المنشورات على التفاصيل الجديدة."},
}
TEAM_REOPENED_BY_HAND: dict[Team, dict[str, str]] = {
    Team.DESIGN: {
        "heading": "البوستر يحتاج تعديل",
        "ask": "عدّلوه حسب الملاحظة وارفعوه من جديد.",
        "button": "ارفع البوستر الجديد",
    },
    Team.LOGISTICS: {
        "heading": "الحجز يحتاج تعديل",
        "ask": "عدّلوه حسب الملاحظة وأكّدوه من جديد.",
        "button": "راجع الحجز وأكّده",
    },
    Team.MEDIA: {"heading": "النشر يحتاج تعديل", "ask": "عدّلوا المنشورات حسب الملاحظة.", "button": "افتح صفحة النشر"},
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


def _copy(c: Content, changed: tuple[Fact, ...]) -> Copy:
    """The words for this email: its kind's, then its team's, with the heading naming what changed."""
    if c.kind == Kind.OVERRIDDEN and c.cancelled:
        return OVERRIDDEN_AND_CANCELLED
    if c.kind == Kind.TASK_REOPENED and not changed:
        return replace(REOPENED_BY_HAND, **(TEAM_REOPENED_BY_HAND.get(c.team, {}) if c.team else {}))
    copy = COPY[c.kind]
    if c.team:
        copy = replace(copy, **TEAM_COPY.get((c.kind, c.team), {}))
    # Past two changes the facts list them.
    if prefix := _NAMES_CHANGES.get(c.kind):
        if 0 < len(changed) <= 2:
            copy = replace(copy, heading=prefix + " و".join(fact.label for fact in changed))
    return copy


_NAMES_CHANGES = {
    Kind.TASK_REOPENED: "تغيير في ",
    Kind.REQUEST_AMENDED: "تغيير في ",
    Kind.CONFIRMATION_CHANGED: "تأكدت فعاليتكم مع تغيير في ",
}


def subject(c: Content) -> str:
    heading = _copy(c, _change_facts(c.changes)).heading
    return f"{heading} · {c.title}" if c.title else heading


def render(c: Content) -> str:
    requester, recipient = department(c.requester), department(c.recipient)
    changed = _change_facts(c.changes)
    copy = _copy(c, changed)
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
            heading=copy.heading,
            ask=copy.ask,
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
