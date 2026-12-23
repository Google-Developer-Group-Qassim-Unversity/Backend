"""The one layout for emails the system itself sends to the people running the club.

Describe an email as a ``SystemEmail`` and pass it to ``render``. It answers two
questions at a glance: what happened (``heading``, ``lede``) and what the reader
does about it (``ask`` and the one button). When it's the reader's turn, Google's
ribbon runs across the top of the card, as it does on Admin's "waiting on you"
card; an email that is only for information has no ribbon.

    render(SystemEmail(
        tone=Tone.WAITING, tag="طلب جديد", heading="...", lede="...", ask="...", your_turn=True,
        button="افتح الطلب", link=url, recipient="قسم التصميم",
        subject_title="ورشة Flutter", facts=(("التواريخ", "..."),),
        blocks=(note("الملاحظات", text),), english="What happened, in English.",
    ))

Every value is plain text and is escaped here; only ``blocks`` is HTML, and it
comes from ``note`` and ``changes`` below. Emails to members, such as the
certificates, have their own templates.

The look is Admin's (``DESIGN.md`` and ``app/globals.css`` there). What mail
clients force on it: tables and inline styles; a web font only Apple Mail loads;
square corners and a flat ribbon in Outlook on Windows; and dark colours in a
``<style>``, which Gmail's apps ignore because they darken the light version.
"""

import html
from dataclasses import dataclass
from enum import Enum


class Tone(Enum):
    """The tag's ground and text, light then dark. Colour is a state, as in Admin."""

    WAITING = ("#FEF4D6", "#7A4B00", "#3A2E10", "#FDE293")
    PROBLEM = ("#FCE8E6", "#A50E0E", "#3B1F1D", "#F6AEA9")
    INFO = ("#E8F0FE", "#174EA6", "#1B2A44", "#AECBFA")
    DONE = ("#E6F4EA", "#0D652D", "#173222", "#A8DAB5")
    CLOSED = ("#E7ECF5", "#454C5A", "#2A2F39", "#C2C9D4")


@dataclass(frozen=True)
class SystemEmail:
    tone: Tone
    tag: str
    heading: str
    lede: str  # what happened
    ask: str  # what the reader does now, or that there is nothing to do
    your_turn: bool
    button: str
    link: str
    recipient: str  # the group it goes to, as it reads after "إلى"
    subject_title: str  # the thing it is about, such as the event
    facts: tuple[tuple[str, str], ...] = ()
    blocks: tuple[str, ...] = ()
    english: str = ""  # one sentence, under the card
    english_facts: tuple[tuple[str, str], ...] = ()
    by: str | None = None


LOGO_URL = "https://admin.gdg-q.com/gdg.png"
_FONT = "Tajawal,'Google Sans',-apple-system,BlinkMacSystemFont,'Segoe UI',Tahoma,Arial,sans-serif"
_PAD = "padding:20px 28px 0"

_INK, _INK_2, _INK_3 = "#101114", "#454C5A", "#5F6878"
_LINE = "#E3E8F1"

# class -> (property, dark value). Every element with a colour carries one of these.
_DARK = {
    "bg": ("background", "#0E1014"),
    "card": ("background", "#171A20"),
    "sunk": ("background", "#1F232B"),
    "btn": ("background", "#F4F6FA"),
    "ink": ("color", "#F4F6FA"),
    "ink2": ("color", "#C2C9D4"),
    "ink3": ("color", "#9AA3B2"),
    "btnt": ("color", "#101114"),
    "ln": ("border-color", "#2A2F38"),
    # Only there so the button keeps an edge where an app darkens the card but leaves the button black.
    "btnl": ("border-color", "#F4F6FA"),
}


def _text(value: str) -> str:
    return html.escape(value).replace("\n", "<br>")


def _label(text: str) -> str:
    return f'<div class="ink3" style="font-size:13px;line-height:1.6;color:{_INK_3}">{_text(text)}</div>'


def note(label: str, text: str) -> str:
    """Something a person wrote, in their own words."""
    return (
        f'{_label(label)}<div class="ink" style="padding-top:2px;font-size:15px;line-height:1.8;color:{_INK}">'
        f"<bdi>{_text(text)}</bdi></div>"
    )


def changes(label: str, rows: list[tuple[str, str | None, str]]) -> str:
    """What changed, as ``(name, old, new)``. Without an old value only the new one shows."""
    cells = "".join(
        f'<tr><td class="ln" style="padding:10px 0;border-top:1px solid {_LINE}">{_label(name)}'
        + (
            f'<div class="ink3" style="font-size:14px;line-height:1.7;color:{_INK_3};text-decoration:line-through">'
            f"<bdi>{_text(old)}</bdi></div>"
            if old
            else ""
        )
        + f'<div class="ink" style="font-size:15px;line-height:1.7;font-weight:700;color:{_INK}"><bdi>{_text(new)}</bdi></div>'
        "</td></tr>"
        for name, old, new in rows
    )
    return (
        f'<div class="ink" style="padding-bottom:8px;font-size:15px;font-weight:700;color:{_INK}">{_text(label)}</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{cells}</table>'
    )


# Blue starts at the reading side. Outlook on Windows draws no gradients, so it gets three flat parts.
_RIBBON = (
    '<tr><td style="font-size:0;line-height:0">'
    '<!--[if mso]><table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
    + "".join(
        f'<td width="{w}%" height="8" bgcolor="{c}">&nbsp;</td>'
        for w, c in ((40, "#4285F4"), (35, "#EA4335"), (25, "#F9AB00"))
    )
    + "</tr></table><![endif]-->"
    '<!--[if !mso]><!--><div style="height:8px;background:linear-gradient(to left,'
    '#4285F4 0%,#8AB4F8 30%,#EA4335 52%,#F28B82 70%,#F9AB00 86%,#FDE293 100%)">&nbsp;</div><!--<![endif]-->'
    "</td></tr>"
)


def _dark_rules(tone: Tone) -> tuple[str, str]:
    """The dark palette for clients that report the reader's theme, and for Outlook.com and its apps."""
    _, _, ground, text = tone.value
    rules = [(name, *rule) for name, rule in _DARK.items()]
    rules += [("tag", "background", ground), ("tag", "color", text)]
    media = "".join(f".{name}{{{prop}:{value}!important}}" for name, prop, value in rules)
    outlook = "".join(
        f"[data-ogs{'c' if prop == 'color' else 'b'}] .{name}{{{prop}:{value}!important}}"
        for name, prop, value in rules
    )
    return media, outlook


def render(email: SystemEmail) -> str:
    ground, tag_text, _, _ = email.tone.value
    media, outlook = _dark_rules(email.tone)
    ribbon = _RIBBON if email.your_turn else ""
    link = html.escape(email.link)
    blocks = "".join(f'<tr><td class="pad" style="{_PAD}">{block}</td></tr>' for block in email.blocks)
    facts = "".join(
        f'<div class="ink2" style="padding-top:2px;font-size:14px;line-height:1.7;color:{_INK_2}">'
        f'<span class="ink3" style="color:{_INK_3}">{_text(name)}:</span> <bdi>{_text(value)}</bdi></div>'
        for name, value in email.facts
    )
    by = (
        f'<div class="ink3" style="padding-top:14px;font-size:13px;color:{_INK_3}">بواسطة <bdi>{_text(email.by)}</bdi></div>'
        if email.by
        else ""
    )
    english = _text(email.english) + "".join(
        f"<br>{_text(name)}: <bdi>{_text(value)}</bdi>" for name, value in email.english_facts
    )
    english = (
        f'<tr><td dir="ltr" align="left" class="ink3" style="padding:20px 8px 0;text-align:left;font-size:13px;'
        f'line-height:1.6;color:{_INK_3}">{english}</td></tr>'
        if email.english
        else ""
    )

    return f"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">
<title>{_text(email.heading)}</title>
<!--[if !mso]><!--><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Tajawal:wght@500;700;800&amp;display=swap"><!--<![endif]-->
<!--[if mso]><style>*{{font-family:Tahoma,Arial,sans-serif!important}}</style><![endif]-->
<style>:root{{color-scheme:light dark}}
@media (max-width:480px){{.pad{{padding-left:20px!important;padding-right:20px!important}}.btn,.btn a{{display:block!important;text-align:center!important}}.btnw{{width:100%!important}}}}
@media (prefers-color-scheme:dark){{{media}}}</style>
<style>{outlook}</style>
</head>
<body class="bg" style="margin:0;padding:0;background:#F6F8FC">
<div style="display:none;max-height:0;overflow:hidden">{_text(f"{email.lede} {email.ask}")}</div>
<table role="presentation" dir="rtl" class="bg" width="100%" cellpadding="0" cellspacing="0" style="background:#F6F8FC;font-family:{_FONT};font-weight:500">
<tr><td align="center" style="padding:28px 12px 36px">
<!--[if mso]><table role="presentation" width="560" cellpadding="0" cellspacing="0"><tr><td><![endif]-->
<table role="presentation" dir="rtl" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;text-align:right">
<tr><td style="padding:0 8px 14px"><table role="presentation" dir="rtl" width="100%" cellpadding="0" cellspacing="0"><tr>
  <td width="46"><img src="{LOGO_URL}" width="36" height="20" alt="" style="display:block;border:0"></td>
  <td class="ink" style="font-size:15px;font-weight:700;color:{_INK}">GDG Qassim</td>
  <td class="ink3" align="left" style="font-size:13px;color:{_INK_3}">إلى <bdi>{_text(email.recipient)}</bdi></td>
</tr></table></td></tr>
<tr><td class="card ln" style="background:#FFFFFF;border:1px solid {_LINE};border-radius:20px"><div style="border-radius:19px;overflow:hidden">
<table role="presentation" dir="rtl" width="100%" cellpadding="0" cellspacing="0" style="text-align:right">
  {ribbon}
  <tr><td class="pad" style="padding:24px 28px 0">
    <span class="tag" style="display:inline-block;background:{ground};color:{tag_text};font-size:13px;line-height:18px;font-weight:700;padding:4px 12px;border-radius:99px">{_text(email.tag)}</span>
    <h1 class="ink" style="margin:12px 0 4px;font-size:24px;line-height:1.4;font-weight:800;color:{_INK}">{_text(email.heading)}</h1>
    <p class="ink2" style="margin:0;font-size:16px;line-height:1.8;color:{_INK_2}">{_text(email.lede)}</p>
    <p class="ink" style="margin:0;font-size:16px;line-height:1.8;font-weight:700;color:{_INK}">{_text(email.ask)}</p>
  </td></tr>
  <tr><td class="pad" style="{_PAD}">
    <table role="presentation" dir="rtl" width="100%" cellpadding="0" cellspacing="0"><tr>
    <td class="sunk" style="background:#F0F3F9;border-radius:12px;padding:14px 18px;text-align:right">
      <div class="ink" style="font-size:17px;line-height:1.6;font-weight:700;color:{_INK}"><bdi>{_text(email.subject_title)}</bdi></div>
      {facts}
    </td></tr></table>
  </td></tr>
  {blocks}
  <tr><td class="pad" style="padding:24px 28px 28px">
    <table role="presentation" class="btnw" cellpadding="0" cellspacing="0"><tr>
    <td class="btn btnl" style="background:#101114;border:1px solid #CBD3E1;border-radius:99px;mso-padding-alt:12px 28px">
      <a class="btnt" href="{link}" style="display:inline-block;padding:12px 28px;font-size:16px;line-height:22px;font-weight:700;color:#FFFFFF;text-decoration:none">{_text(email.button)}</a>
    </td></tr></table>{by}
  </td></tr>
</table></div></td></tr>
{english}
<tr><td class="ink3" style="padding:16px 8px 0;font-size:13px;line-height:1.7;color:{_INK_3}">وصلك هذا الإيميل لأنك في <bdi>{_text(email.recipient)}</bdi>.</td></tr>
</table>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr></table></body></html>"""
