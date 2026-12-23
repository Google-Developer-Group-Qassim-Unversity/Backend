"""The one layout for emails the system itself sends to the people running the club.

Describe an email as a ``SystemEmail`` and pass it to ``render``. The reader is
glancing at a phone, so it goes: a picture that says what kind of news this is,
the event, what happened, what to do, the few facts that matter, one button.

    render(SystemEmail(
        art="new", title="ورشة Flutter", heading="...", ask="...",
        button="شوف تفاصيل الفعالية", link=url, recipient="قسم التصميم",
        facts=(Fact("التاريخ", "21 و22 ديسمبر", "الاثنين والثلاثاء"),),
        note=Note("سارة", "..."), english="What happened, in English.",
    ))

``art`` names a picture in ``assets/email``, drawn by ``scripts/draw_email_art.py``.
Pictures travel inside the email (``cid:``, attached by ``email_delivery``), so
they show even where remote images are blocked. Every value is plain text and is
escaped here. Emails to members, such as the certificates, have their own templates.

What mail clients force on it: tables and inline styles; a web font only Apple
Mail loads; dark colours in a ``<style>``, which Gmail's apps ignore because they
darken the light version themselves. The pictures and the blue button keep their
colours there, which is why the button isn't Admin's near-black one.
"""

import html
from dataclasses import dataclass


@dataclass(frozen=True)
class Fact:
    """One thing worth knowing: its name, its value in large type, and a line under it."""

    label: str
    value: str
    detail: str | None = None


@dataclass(frozen=True)
class Note:
    """What a person wrote, in their own words."""

    author: str | None
    text: str


@dataclass(frozen=True)
class SystemEmail:
    art: str
    title: str  # the thing it is about, such as the event
    heading: str  # what happened
    ask: str  # what the reader does now, or that there is nothing to do
    button: str
    link: str
    recipient: str  # the group it goes to, as it reads after "في"
    detail: str | None = None  # why, when the heading doesn't already say it
    facts: tuple[Fact, ...] = ()
    note: Note | None = None
    by: str | None = None  # who caused it, when there's no note of theirs
    english: str = ""  # one sentence


# A fact longer than this gets a row of its own instead of half of one.
_SHORT = 22
# Longer than this it is reading text, not a value to spot at a glance.
_LONG = 60

_FONT = "Tajawal,'Google Sans',Roboto,-apple-system,BlinkMacSystemFont,'Segoe UI',Tahoma,Arial,sans-serif"
_COLORS = {"ink": "#101114", "ink2": "#454C5A", "ink3": "#5F6878"}

_DARK = """
.bg{background:#0E1014!important}.card{background:#171A20!important}.sunk{background:#1F232B!important}
.ink{color:#F4F6FA!important}.ink2{color:#C2C9D4!important}.ink3{color:#9AA3B2!important}
"""
# Outlook.com and its apps mark what they recoloured instead of reporting the reader's theme.
_DARK_OUTLOOK = """
[data-ogsb] .bg{background:#0E1014!important}[data-ogsb] .card{background:#171A20!important}
[data-ogsb] .sunk{background:#1F232B!important}[data-ogsc] .ink{color:#F4F6FA!important}
[data-ogsc] .ink2{color:#C2C9D4!important}[data-ogsc] .ink3{color:#9AA3B2!important}
"""


def _text(value: str) -> str:
    return html.escape(value).replace("\n", "<br>")


def _line(kind: str, style: str, value: str) -> str:
    return f'<div class="{kind}" style="color:{_COLORS[kind]};{style}"><bdi>{_text(value)}</bdi></div>'


def _row(top: int, content: str) -> str:
    return f'<tr><td class="pad" style="padding:{top}px 32px 0">{content}</td></tr>'


def _fact(fact: Fact) -> str:
    size = (
        "font-size:20px;line-height:1.45;font-weight:700"
        if len(fact.value) <= _LONG
        else "font-size:16px;line-height:1.7"
    )
    return (
        _line("ink3", "font-size:14px;line-height:1.6", fact.label)
        + _line("ink", size, fact.value)
        + (_line("ink3", "font-size:14px;line-height:1.6", fact.detail) if fact.detail else "")
    )


def _facts(facts: tuple[Fact, ...]) -> str:
    """Two short facts sit side by side; anything else is a row each."""
    if len(facts) == 2 and all(len(f.value) <= _SHORT and len(f.detail or "") <= _SHORT + 6 for f in facts):
        cells = "".join(f'<td width="50%" valign="top" style="padding-left:12px">{_fact(f)}</td>' for f in facts)
        rows = f"<tr>{cells}</tr>"
    else:
        rows = "".join(
            f'<tr><td style="padding-top:{0 if i == 0 else 14}px">{_fact(f)}</td></tr>' for i, f in enumerate(facts)
        )
    return f'<table role="presentation" dir="rtl" width="100%" cellpadding="0" cellspacing="0">{rows}</table>'


def _note(note: Note) -> str:
    author = _line("ink", "font-size:15px;line-height:1.7;font-weight:700", note.author) if note.author else ""
    return (
        '<table role="presentation" dir="rtl" width="100%" cellpadding="0" cellspacing="0"><tr>'
        '<td class="sunk" style="background:#F0F3F9;border-radius:16px;padding:14px 18px;text-align:right">'
        f"{author}{_line('ink2', 'font-size:16px;line-height:1.75', note.text)}</td></tr></table>"
    )


def render(email: SystemEmail) -> str:
    rows = [
        _row(
            22,
            _line("ink", "font-size:19px;line-height:1.5;font-weight:700", email.title)
            + f'<h1 class="ink" style="margin:0;color:{_COLORS["ink"]};font-size:29px;line-height:1.35;font-weight:800">'
            f"{_text(email.heading)}</h1>"
            + _line("ink", "padding-top:8px;font-size:18px;line-height:1.65;font-weight:700", email.ask)
            + (_line("ink2", "padding-top:2px;font-size:16px;line-height:1.7", email.detail) if email.detail else ""),
        )
    ]
    if email.facts:
        rows.append(_row(20, _facts(email.facts)))
    if email.note:
        rows.append(_row(20, _note(email.note)))

    footer = [f"وصلك هذا الإيميل لأنك في <bdi>{_text(email.recipient)}</bdi>."]
    if email.by and not email.note:
        footer.insert(0, f"بواسطة <bdi>{_text(email.by)}</bdi>")
    if email.english:
        footer.append(f'<span dir="ltr">{_text(email.english)}</span>')

    return f"""<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">
<title>{_text(email.heading)}</title>
<!--[if !mso]><!--><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Tajawal:wght@500;700;800&amp;display=swap"><!--<![endif]-->
<!--[if mso]><style>*{{font-family:Tahoma,Arial,sans-serif!important}}</style><![endif]-->
<style>:root{{color-scheme:light dark}}
@media (max-width:480px){{.pad{{padding-left:22px!important;padding-right:22px!important}}}}
@media (prefers-color-scheme:dark){{{_DARK}}}</style>
<style>{_DARK_OUTLOOK}</style>
</head>
<body class="bg" style="margin:0;padding:0;background:#F6F8FC">
<div style="display:none;max-height:0;overflow:hidden">{_text(f"{email.title}: {email.ask}")}</div>
<table role="presentation" dir="rtl" class="bg" width="100%" cellpadding="0" cellspacing="0" style="background:#F6F8FC;font-family:{_FONT};font-weight:500">
<tr><td align="center" style="padding:20px 12px 32px">
<!--[if mso]><table role="presentation" width="560" cellpadding="0" cellspacing="0"><tr><td><![endif]-->
<table role="presentation" dir="rtl" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px;text-align:right">
<tr><td class="card" style="background:#FFFFFF;border-radius:28px"><div style="border-radius:28px;overflow:hidden">
<table role="presentation" dir="rtl" width="100%" cellpadding="0" cellspacing="0" style="text-align:right">
<tr><td style="font-size:0;line-height:0"><img src="cid:{html.escape(email.art)}" width="560" alt="" style="display:block;width:100%;height:auto;border:0"></td></tr>
{"".join(rows)}
<tr><td class="pad" style="padding:24px 32px 30px">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
  <td align="center" style="background:#1967D2;border-radius:99px;mso-padding-alt:15px 24px">
    <a href="{html.escape(email.link)}" style="display:block;padding:15px 24px;font-size:18px;line-height:24px;font-weight:700;color:#FFFFFF;text-decoration:none">{_text(email.button)}</a>
  </td></tr></table>
</td></tr>
</table></div></td></tr>
<tr><td align="center" style="padding:20px 16px 0"><img src="cid:logo" width="44" height="24" alt="GDG" style="display:inline-block;border:0">
<div class="ink3" style="padding-top:8px;font-size:13px;line-height:1.7;text-align:center;color:{_COLORS["ink3"]}">{"<br>".join(footer)}</div></td></tr>
</table>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr></table></body></html>"""
