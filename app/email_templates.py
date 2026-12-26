"""The emails the app sends: login details and password reset links (S, 2026-12-18), a leave waiting for approval, an
approved leave and the weekly expiry list for HR (S, 2026-12-23), and the passport to release before a leave (S,
2026-12-25). Redesigned 2026-12-24 with frontend/design-skills.

One look for all of them, like a company letterhead:
- A navy band with the Sabin logo and what the email is about, then the message, then a quiet footer. The band is the
  same in light and dark mode, so the logo needs one picture, and "SABIN" is written there when pictures are blocked.
- Purpose (apple-design 16): one job per email and one button. The answer to "what do I need to know" comes first: the
  dates and days of a leave, the username and password, how many papers run out.
- Hierarchy from weight, size and leading together (apple-design 15), system font, no negative letter spacing.
- Never truncate dates and numbers, wrap names, right plurals, long times rolled up to months and years (break-ui).
- A list shows WEEKLY_LINES people and a link to the rest (S, 2026-12-24).
- Flat, Sabin navy, copper only for what needs attention, sentence case, weights 400/500/600, 4 px grid, 8 px corners.
Tables with inline styles so Outlook and Gmail show it the same, a phone layout from 480 px down, and a plain-text
copy for mail apps that do not show HTML."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape

NAVY = "#1f3a5f"
INK = "#171a20"
INK_2 = "#444b57"
MUTED = "#667080"
LINE = "#e1e4e9"
BG = "#f4f5f7"
SURFACE = "#ffffff"
PANEL = "#f7f8fa"
ATTN = "#8a5428"  # the copper of the app, darkened so it reads as text
ATTN_BG = "#fbf5ef"
ATTN_LINE = "#efdcc9"
ON_NAVY = "#c9d6e8"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
MONO = "'SF Mono', Consolas, 'Liberation Mono', Menlo, monospace"
APP_NAME = "HRMS Sabin"
WRAP = "overflow-wrap:anywhere;word-break:break-word;"  # long emails, links and names wrap inside the card
TABLE = 'role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"'
WEEKLY_LINES = 5  # people shown per section of the weekly email (S, 2026-12-24)

# Mail apps that support it (Apple Mail, iOS, Outlook.com) switch to these in dark mode; others keep light.
DARK_CSS = """
:root { color-scheme: light dark; supported-color-schemes: light dark; }
@media (prefers-color-scheme: dark) {
  .bg { background: #111418 !important; }
  .card { background: #1a1e24 !important; border-color: #2b313a !important; }
  .panel { background: #22272f !important; border-color: #2b313a !important; }
  .ink { color: #eef0f3 !important; }
  .ink2 { color: #c3c8d0 !important; }
  .muted { color: #98a0ab !important; }
  .attn { color: #e0b48c !important; background: #2a2219 !important; border-color: #4a3a2a !important; }
  .late { color: #e0b48c !important; }
  .step { background: #2b313a !important; border-color: #3a414c !important; color: #eef0f3 !important; }
  .rule { border-color: #2b313a !important; }
  .link { color: #9dbbe0 !important; border-color: #3a414c !important; }
  .btn, .btn a { background: #3b64a0 !important; border-color: #3b64a0 !important; }
  .dot-done { background: #9dbbe0 !important; border-color: #9dbbe0 !important; }
  .dot-you { border-color: #e0b48c !important; }
  .dot-later { border-color: #4a515d !important; }
}
@media (max-width: 480px) {
  .outer { padding: 0 0 24px 0 !important; }
  .band { padding: 20px !important; border-radius: 0 !important; }
  .card { padding: 24px 20px 28px 20px !important; border-radius: 0 !important; border-left: 0 !important;
    border-right: 0 !important; }
  .sum { padding: 12px !important; }
  .foot { padding: 20px 20px 0 20px !important; }
  .fact { display: block !important; width: auto !important; border-left: 0 !important; padding: 12px 16px !important; }
  .fact-next { border-top: 1px solid #e1e4e9; }
  .btn, .btn a { display: block !important; text-align: center !important; }
  .btn-table { width: 100% !important; }
  .pw { font-size: 20px !important; }
}
@media (max-width: 480px) and (prefers-color-scheme: dark) {
  .fact-next { border-top-color: #2b313a !important; }
}
"""


@dataclass
class Email:
    subject: str
    html: str
    text: str


def first_name(name: str) -> str:
    """'SAJITH KUMAR' -> 'Sajith'; a name already in mixed case is kept as typed; no name -> ''."""
    words = name.split()
    if not words:
        return ""
    w = words[0]
    return w.title() if w.isupper() or w.islower() else w


def tidy_name(name: str) -> str:
    """A name typed in capitals reads as a name: 'RAVI KUMAR' -> 'Ravi Kumar'."""
    name = " ".join(name.split())
    return name.title() if name.isupper() else name


def _layout(
    app_url: str,
    about: str,
    preheader: str,
    body: str,
    reply_to: str,
    why: str = "You get this email because you have a login.",
) -> str:
    base = app_url.rstrip("/")
    help_line = (
        f'Questions? Reply to this email or write to <a href="mailto:{escape(reply_to)}" class="muted" '
        f'style="color:{MUTED};">{escape(reply_to)}</a>.'
        if reply_to
        else "Questions? Reply to this email and it reaches HR."
    )
    # the hidden filler keeps the start of the body text out of the inbox preview line
    filler = "&#8199;&#65279;&#847; " * 40
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<meta name="supported-color-schemes" content="light dark">
<title>{APP_NAME}</title>
<style>{DARK_CSS}</style>
</head>
<body class="bg" style="margin:0;padding:0;background:{BG};-webkit-font-smoothing:antialiased;\
-webkit-text-size-adjust:100%;">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{escape(preheader)} {filler}</div>
<table {TABLE} class="bg" style="background:{BG};">
<tr><td class="outer" align="center" style="padding:32px 12px;">
<!--[if mso]><table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0"><tr><td><![endif]-->
<table {TABLE} style="max-width:600px;">
<tr><td class="band" bgcolor="{NAVY}" style="background:{NAVY};border-radius:8px 8px 0 0;padding:20px 32px;">
<table {TABLE}><tr>
<td style="vertical-align:middle;"><img src="{escape(base)}/sabin-logo-dark.png" width="100" height="24" alt="SABIN" \
style="display:block;border:0;width:100px;height:auto;font-family:{FONT};font-size:18px;line-height:24px;\
font-weight:600;color:#ffffff;"></td>
<td align="right" style="vertical-align:middle;font-family:{FONT};font-size:13px;line-height:20px;font-weight:500;\
color:{ON_NAVY};">{escape(about)}</td>
</tr></table></td></tr>
<tr><td class="card" style="background:{SURFACE};border:1px solid {LINE};border-top:0;border-radius:0 0 8px 8px;\
padding:32px 32px 36px 32px;font-family:{FONT};color:{INK};font-size:15px;line-height:24px;{WRAP}">
{body}
</td></tr>
<tr><td class="muted foot" style="padding:20px 32px 0 32px;font-family:{FONT};color:{MUTED};font-size:12px;\
line-height:18px;">
{APP_NAME}, the HR system of the Sabin group. {escape(why)}<br>{help_line}
</td></tr>
</table>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr>
</table>
</body>
</html>"""


def _title(text: str) -> str:
    return (
        f'<h1 class="ink" style="margin:0 0 8px 0;font-family:{FONT};font-size:22px;line-height:28px;'
        f'font-weight:600;color:{INK};">{escape(text)}</h1>'
    )


def _para(html: str, top: int = 0, size: int = 15) -> str:
    lh = 24 if size >= 15 else 20
    return (
        f'<p class="ink2" style="margin:{top}px 0 0 0;color:{INK_2};font-size:{size}px;line-height:{lh}px;">{html}</p>'
    )


def _button(url: str, label: str) -> str:
    # the borders are the button's padding: Outlook on Windows ignores padding on links
    return f"""<table role="presentation" class="btn-table" cellpadding="0" cellspacing="0" border="0" \
style="margin:28px 0 0 0;"><tr><td class="btn" bgcolor="{NAVY}" style="background:{NAVY};border-radius:8px;">
<a href="{escape(url)}" style="display:inline-block;background:{NAVY};border:solid {NAVY};border-width:10px 24px;\
font-family:{FONT};font-size:15px;font-weight:600;line-height:24px;color:#ffffff;text-decoration:none;\
border-radius:8px;">{escape(label)}</a></td></tr></table>"""


def _field(label: str, value: str, kind: str = "text", last: bool = False) -> str:
    """One line of the login card: a small label above the value, so a narrow phone screen fits it."""
    if kind == "password":
        value_style = (
            f"font-family:{MONO};font-size:22px;line-height:32px;letter-spacing:1px;font-weight:500;"
            "-webkit-user-select:all;user-select:all;"
        )
        cls = "ink pw"
    elif kind == "mono":
        value_style = f"font-family:{MONO};font-size:18px;line-height:28px;letter-spacing:0.5px;font-weight:500;"
        cls = "ink"
    else:
        value_style = f"font-family:{FONT};font-size:15px;line-height:24px;font-weight:500;"
        cls = "ink"
    border = "" if last else f"border-bottom:1px solid {LINE};"
    return f"""<tr><td class="panel" style="padding:12px 0;{border}">
<div class="muted" style="font-family:{FONT};font-size:12px;line-height:16px;color:{MUTED};font-weight:500;\
letter-spacing:0.2px;margin:0 0 4px 0;">{escape(label)}</div>
<div class="{cls}" style="{value_style}color:{INK};{WRAP}">{escape(value)}</div>
</td></tr>"""


def _steps(items: list[str]) -> str:
    rows = "".join(
        f"""<tr><td style="padding:0 12px 12px 0;vertical-align:top;width:24px;">
<div class="step" style="width:22px;height:22px;border-radius:12px;background:{PANEL};border:1px solid {LINE};\
font-family:{FONT};font-size:12px;line-height:22px;font-weight:600;color:{INK};text-align:center;">{i}</div></td>
<td class="ink2" style="padding:0 0 12px 0;vertical-align:top;font-family:{FONT};font-size:15px;line-height:24px;\
color:{INK_2};">{item}</td></tr>"""
        for i, item in enumerate(items, 1)
    )
    return f"""<p class="ink" style="margin:28px 0 12px 0;font-size:15px;line-height:24px;font-weight:600;\
color:{INK};">What to do now</p>
<table role="presentation" cellpadding="0" cellspacing="0" border="0">{rows}</table>"""


def _note(html: str) -> str:
    """The one warning in an email, in the app's attention colour."""
    return f"""<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" \
style="margin:16px 0 0 0;"><tr><td class="attn" style="background:{ATTN_BG};border:1px solid {ATTN_LINE};\
border-radius:8px;padding:12px 16px;font-family:{FONT};font-size:14px;line-height:20px;color:{ATTN};">\
{html}</td></tr></table>"""


def _strong(text: str) -> str:
    return f'<strong class="ink" style="font-weight:600;color:{INK};">{escape(text)}</strong>'


def login_details(
    name: str, username: str, password: str, app_url: str, new_password: bool = False, reply_to: str = ""
) -> Email:
    """The first email a person gets (or a new password later): where to sign in, the username and the password."""
    url = app_url.rstrip("/")
    first = first_name(name)
    if new_password:
        title = f"Your new password, {first}" if first else "Your new password"
        intro = "HR made a new password for your login. The password you had before no longer works."
    else:
        title = f"Welcome to {APP_NAME}, {first}" if first else f"Welcome to {APP_NAME}"
        intro = (
            "Your login is ready. In the HR system you can see your own details, your leave balance and the "
            "company assets you hold, and apply for leave."
        )
    host = url.split("://", 1)[-1]
    card = f"""<table role="presentation" class="panel" width="100%" cellpadding="0" cellspacing="0" border="0" \
style="margin:24px 0 0 0;background:{PANEL};border:1px solid {LINE};border-radius:8px;">
<tr><td style="padding:4px 20px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
{_field("Website", host)}
{_field("Username", username, "mono")}
{_field("Password", password, "password", last=True)}
</table>
</td></tr></table>"""
    steps = _steps(
        [
            "Sign in with the username and password above. Type them exactly: capital and small letters count.",
            "The app then asks you to choose your own password. Only you will know it.",
            "Forgot it later? Ask HR. They will email you a link to choose a new password.",
        ]
    )
    body = (
        _title(title)
        + _para(escape(intro))
        + card
        + _button(url, f"Sign in to {APP_NAME}")
        + steps
        + _note(
            "Keep this password to yourself and delete this email once you have changed it. HR will never ask "
            "you for your password."
        )
    )
    text = (
        f"{title}\n\n{intro}\n\n"
        f"Website:  {url}\nUsername: {username}\nPassword: {password}\n\n"
        "What to do now\n"
        "1. Sign in with the username and password above. Capital and small letters count.\n"
        "2. The app then asks you to choose your own password. Only you will know it.\n"
        "3. Forgot it later? Ask HR. They will email you a link to choose a new password.\n\n"
        "Keep this password to yourself and delete this email once you have changed it. "
        "HR will never ask you for your password.\n"
    )
    subject = f"Your new {APP_NAME} password" if new_password else f"Your {APP_NAME} login"
    pre = f"Username {username}. Sign in at {host} and choose your own password."
    return Email(subject, _layout(url, "New password" if new_password else "Your login", pre, body, reply_to), text)


def password_reset(
    name: str,
    username: str,
    link: str,
    minutes: int,
    app_url: str,
    until: str = "",
    reply_to: str = "",
) -> Email:
    """A reset link, valid for a few minutes (until: the clock time, e.g. "10:42 AM, Dubai time"), used once."""
    first = first_name(name)
    title = f"Choose a new password, {first}" if first else "Choose a new password"
    when = f"until {until}" if until else f"for {minutes} minutes"
    body = (
        _title(title)
        + _para(
            "HR sent you this link to reset the password of the login "
            f'<strong class="ink" style="font-weight:600;color:{INK};">{escape(username)}</strong>'
            ". Use the button to choose a new one."
        )
        + _button(link, "Choose a new password")
        + _note(f"The link works {escape(when)}, and only once. After that, ask HR for a new one.")
        + _para(
            "Did not ask HR for this? You can ignore this email. Your password stays as it is and nobody can use "
            "the link after it runs out.",
            top=16,
            size=14,
        )
        + f"""<p class="muted rule" style="margin:24px 0 0 0;padding:16px 0 0 0;border-top:1px solid {LINE};\
color:{MUTED};font-size:12px;line-height:18px;{WRAP}">If the button does not open, copy this address \
into your browser:<br>\
<a href="{escape(link)}" class="muted" style="color:{MUTED};">{escape(link)}</a></p>"""
    )
    text = (
        f"{title}\n\n"
        f"HR sent you this link to reset the password of the login {username}. Open this link to choose a new one:\n"
        f"{link}\n\nThe link works {when}, and only once.\n"
        "Did not ask HR for this? You can ignore this email. Your password stays as it is.\n"
    )
    pre = f"The link works {when}, and only once."
    return Email(f"Reset your {APP_NAME} password", _layout(app_url, "Password reset", pre, body, reply_to), text)


# ---------------------------------------------------------------- leave
@dataclass
class LeaveFacts:
    kind: str  # "Annual leave"
    first: str  # "1 Mar 2027"
    first_day: str  # "Monday"
    last: str  # "" when the return date is not given
    last_day: str
    days: int

    @property
    def dates(self) -> str:
        if not self.last:
            return f"from {self.first}"
        return self.first if self.first == self.last else f"{self.first} to {self.last}"

    @property
    def length(self) -> str:
        return f"{self.days} {'day' if self.days == 1 else 'days'}" if self.last else "Return date not given"


@dataclass
class StepLine:
    label: str  # "Head of department"
    status: str  # "Approved 22 Dec", "Waiting for you"
    state: str  # done | you | later


def _facts(leave: LeaveFacts) -> str:
    """The dates and the days, side by side; below each other on a phone."""
    cells = [
        ("First day", leave.first, leave.first_day),
        ("Last day", leave.last or "Not given", leave.last_day),
        ("Length", leave.length if leave.last else "Open", ""),
    ]
    tds = "".join(
        f"""<td class="fact{" fact-next" if i else ""} rule" width="{(36, 36, 28)[i]}%" style="padding:16px;\
vertical-align:top;{f"border-left:1px solid {LINE};" if i else ""}font-family:{FONT};">
<div class="muted" style="font-size:12px;line-height:16px;color:{MUTED};">{label}</div>
<div class="ink" style="margin:4px 0 0 0;font-size:18px;line-height:24px;font-weight:600;color:{INK};\
white-space:nowrap;">{escape(value)}</div>
<div class="ink2" style="font-size:13px;line-height:20px;color:{INK_2};">{escape(sub)}</div></td>"""
        for i, (label, value, sub) in enumerate(cells)
    )
    return f"""<table {TABLE} class="panel" style="margin:24px 0 0 0;background:{PANEL};border:1px solid {LINE};\
border-radius:8px;border-collapse:separate;"><tr>{tds}</tr></table>"""


def _heading(text: str, top: int = 28) -> str:
    return (
        f'<h2 class="ink" style="margin:{top}px 0 8px 0;font-family:{FONT};font-size:15px;line-height:24px;'
        f'font-weight:600;color:{INK};">{escape(text)}</h2>'
    )


def _pairs(rows: list[tuple[str, str]]) -> str:
    """Label on the left, value beside it."""
    trs = "".join(
        f"""<tr><td class="muted rule" width="96" style="width:96px;padding:10px 12px 10px 0;vertical-align:top;\
border-top:1px solid {LINE};font-family:{FONT};font-size:14px;line-height:20px;color:{MUTED};">{escape(label)}</td>
<td class="ink rule" style="padding:10px 0;vertical-align:top;border-top:1px solid {LINE};font-family:{FONT};\
font-size:14px;line-height:20px;color:{INK};{WRAP}">{escape(value)}</td></tr>"""
        for label, value in rows
    )
    return f'<table {TABLE} style="margin:24px 0 0 0;">{trs}</table>'


def _approvals(steps: list[StepLine]) -> str:
    look = {
        "done": ("dot-done", f"background:{NAVY};border:2px solid {NAVY};", "ink2", INK_2, 400),
        "you": ("dot-you", f"border:2px solid {ATTN};", "late", ATTN, 600),
        "later": ("dot-later", "border:2px solid #cbd0d8;", "muted", MUTED, 400),
    }
    trs = ""
    for x in steps:
        dot, dot_style, cls, color, weight = look[x.state]
        trs += f"""<tr><td class="rule" width="20" style="width:20px;padding:15px 0 0 0;vertical-align:top;\
border-top:1px solid {LINE};"><div class="{dot}" style="width:6px;height:6px;border-radius:8px;font-size:0;\
line-height:0;{dot_style}">&nbsp;</div></td>
<td class="ink rule" style="padding:10px 12px 10px 0;vertical-align:top;border-top:1px solid {LINE};\
font-family:{FONT};font-size:14px;line-height:20px;color:{INK};">{escape(x.label)}</td>
<td class="{cls} rule" align="right" style="padding:10px 0;vertical-align:top;border-top:1px solid {LINE};\
white-space:nowrap;font-family:{FONT};font-size:14px;line-height:20px;font-weight:{weight};color:{color};">{escape(x.status)}</td></tr>"""
    return _heading("Approvals") + f"<table {TABLE}>{trs}</table>"


def leave_waiting(
    person: str,
    emp_no: str,
    work: str,
    leave: LeaveFacts,
    steps: list[StepLine],
    intro: str,
    link: str,
    app_url: str,
    changed: bool = False,
    reply_to: str = "",
) -> Email:
    """To the person whose approval a leave waits for now (S, 2026-12-23). The reason of the leave is left out: it
    can be private (sick leave), and the approver reads it in the app."""
    person = tidy_name(person)
    title = f"{person} has asked for leave"
    if changed:
        intro = f"The leave was changed, so it needs approval again. {intro}"
    about = [("Employee", f"{person}, {emp_no}"), ("Works as", work or "Not recorded"), ("Leave", leave.kind)]
    body = (
        _title(title)
        + _para(escape(intro))
        + _facts(leave)
        + _pairs(about)
        + _approvals(steps)
        + _button(link, "Open and decide")
    )
    text = (
        f"{title}\n\n{intro}\n\nDates: {leave.dates} ({leave.length})\n"
        + "".join(f"{label}: {value}\n" for label, value in about)
        + "\nApprovals\n"
        + "".join(f"- {x.label}: {x.status}\n" for x in steps)
        + f"\nOpen and decide: {link}\n"
    )
    subject = f"Leave to approve: {person}, {leave.dates}"
    why = "You get this email because you approve leave."
    pre = f"{leave.kind}, {leave.dates} ({leave.length}). {intro}"
    return Email(subject, _layout(app_url, "Leave approval", pre, body, reply_to, why), text)


def leave_approved(name: str, leave: LeaveFacts, link: str, app_url: str, reply_to: str = "") -> Email:
    """To the employee, once every approval is given (S, 2026-12-23)."""
    first = first_name(name)
    title = f"Your leave is approved, {first}" if first else "Your leave is approved"
    intro = f"Your {leave.kind[:1].lower() + leave.kind[1:]} has every approval it needs."
    after = "If your plans change, tell HR before the leave starts."
    body = _title(title) + _para(escape(intro)) + _facts(leave) + _button(link, "See my leave") + _para(after, 20, 14)
    text = f"{title}\n\n{intro}\n\nDates: {leave.dates} ({leave.length})\n\nSee my leave: {link}\n\n{after}\n"
    why = "You get this email because you applied for this leave, or it was recorded for you."
    pre = f"{leave.dates} ({leave.length}). {after}"
    return Email(f"Your leave is approved: {leave.dates}", _layout(app_url, "Leave", pre, body, reply_to, why), text)


def passport_release(
    person: str,
    emp_no: str,
    work: str,
    leave: LeaveFacts,
    days: int,
    link: str,
    app_url: str,
    reply_to: str = "",
) -> Email:
    """To HR and the HR manager, the last open day before an approved leave starts (S, 2026-12-25). `days` until it
    starts: 1, 2 when Sunday is in between, or 0 for a leave approved at the last moment."""
    when = {0: "today", 1: "tomorrow"}.get(days, f"in {days} days")
    person = tidy_name(person)
    title = f"Release the passport of {person}"
    intro = f"Their leave is approved and starts {when}, {leave.first_day} {leave.first}."
    if days > 1:
        intro += " The office is closed on Sunday, so please release it today."
    after = "Once the passport is handed over, open the leave and fill in Passport released."
    about = [("Employee", f"{person}, {emp_no}"), ("Works as", work or "Not recorded"), ("Leave", leave.kind)]
    body = (
        _title(title)
        + _para(escape(intro))
        + _facts(leave)
        + _pairs(about)
        + _button(link, "Open the leave")
        + _para(after, 20, 14)
    )
    text = (
        f"{title}\n\n{intro}\n\nDates: {leave.dates} ({leave.length})\n"
        + "".join(f"{label}: {value}\n" for label, value in about)
        + f"\nOpen the leave: {link}\n\n{after}\n"
    )
    subject = f"Release passport: {person}, leave starts {when}, {leave.first}"
    why = "You get this email because you work in HR."
    pre = f"{intro} {emp_no}, {leave.dates}."
    return Email(subject, _layout(app_url, "Passport release", pre, body, reply_to, why), text)


def leave_salary_asked(
    person: str, emp_no: str, work: str, asked_by: str, note: str, link: str, app_url: str, reply_to: str = ""
) -> Email:
    """To Finance, when HR asks for a leave salary without a leave (S, 2026-12-26)."""
    person = tidy_name(person)
    title = f"Leave salary requested for {person}"
    intro = "HR has asked for a leave salary. It waits for the approval of Finance."
    about = [("Employee", f"{person}, {emp_no}"), ("Works as", work or "Not recorded"), ("Asked by", asked_by)]
    if note:
        about.append(("Note", note))
    body = _title(title) + _para(escape(intro)) + _pairs(about) + _button(link, "Open and decide")
    text = f"{title}\n\n{intro}\n\n" + "".join(f"{a}: {b}\n" for a, b in about) + f"\nOpen and decide: {link}\n"
    why = "You get this email because you handle leave salary."
    return Email(
        f"Leave salary to approve: {person}", _layout(app_url, "Leave salary", intro, body, reply_to, why), text
    )


def leave_salary_answered(
    person: str, emp_no: str, own: bool, approved: bool, reason: str, link: str, app_url: str, reply_to: str = ""
) -> Email:
    """To the person who asked, once Finance has answered. `own`: they asked for themselves on their leave form."""
    person = tidy_name(person)
    word = "approved" if approved else "not approved"
    title = f"Your leave salary is {word}" if own else f"Leave salary of {person} is {word}"
    intro = (
        "Finance has approved it. It is now waiting to be paid."
        if approved
        else "Finance has not approved this leave salary request."
    )
    about = [] if own else [("Employee", f"{person}, {emp_no}")]
    if reason:
        about.append(("Note" if approved else "Reason", reason))
    label = "See my leave" if own else "See the request"
    body = _title(title) + _para(escape(intro)) + (_pairs(about) if about else "") + _button(link, label)
    text = f"{title}\n\n{intro}\n\n" + "".join(f"{a}: {b}\n" for a, b in about) + f"\n{label}: {link}\n"
    why = "You get this email because you asked for this leave salary."
    return Email(title, _layout(app_url, "Leave salary", intro, body, reply_to, why), text)


@dataclass
class PassportLine:
    """One person whose passport HR hands out."""

    person: str
    emp_no: str
    work: str
    leave: LeaveFacts
    days: int  # until the leave starts, see passport_release
    link: str


def _passport_row(x: PassportLine) -> str:
    return f"""<tr>
<td class="rule" style="padding:12px 16px 12px 0;border-top:1px solid {LINE};vertical-align:top;font-family:{FONT};">
<div class="ink" style="font-size:15px;line-height:24px;font-weight:600;color:{INK};{WRAP}">\
{escape(tidy_name(x.person))}</div>
<div class="muted" style="font-size:13px;line-height:20px;color:{MUTED};{WRAP}">\
{escape(", ".join(v for v in (x.emp_no, x.work) if v))}</div>
<div class="ink2" style="margin:4px 0 0 0;font-size:14px;line-height:20px;color:{INK_2};{WRAP}">\
{escape(f"{x.leave.kind}, {x.leave.dates}")} ({escape(x.leave.length)})</div></td>
<td class="rule" align="right" width="96" style="width:96px;padding:12px 0;border-top:1px solid {LINE};\
vertical-align:middle;font-family:{FONT};white-space:nowrap;">
<a href="{escape(x.link)}" class="link" style="display:inline-block;border:1px solid #cbd0d8;border-radius:8px;\
padding:9px 12px;font-size:14px;line-height:20px;font-weight:500;color:{NAVY};text-decoration:none;">Open leave</a>\
</td></tr>"""


def passports_release(lines: list[PassportLine], app_url: str, reply_to: str = "") -> Email:
    """Everyone whose passport is due now in one email (S, 2026-12-26), by the first day of the leave. For one
    person it is the email above."""
    if len(lines) == 1:
        x = lines[0]
        return passport_release(x.person, x.emp_no, x.work, x.leave, x.days, x.link, app_url, reply_to)
    title = f"Release {len(lines)} passports today"
    intro = "The leaves of these people are approved."
    if any(x.days > 1 for x in lines):
        intro += " The office is closed on Sunday, so please release the passports today."
    after = "Once a passport is handed over, open that leave and fill in Passport released."
    body, text = _title(title) + _para(escape(intro)), f"{title}\n\n{intro}\n"
    for days in sorted({x.days for x in lines}):
        group = [x for x in lines if x.days == days]
        when = {0: "today", 1: "tomorrow"}.get(days, f"in {days} days")
        head = f"Leave starts {when}, {group[0].leave.first_day} {group[0].leave.first}"
        body += _heading(head) + f"<table {TABLE}>{''.join(_passport_row(x) for x in group)}</table>"
        text += f"\n{head}\n" + "".join(
            f"- {tidy_name(x.person)}, {x.emp_no}: {x.leave.kind}, {x.leave.dates} ({x.leave.length})\n  {x.link}\n"
            for x in group
        )
    names = ", ".join(tidy_name(x.person) for x in lines)
    return Email(
        f"{title}: {names}",
        _layout(
            app_url, "Passport release", f"{names}.", body + _para(after, 20, 14), reply_to,
            "You get this email because you work in HR.",
        ),
        f"{text}\n{after}\n",
    )  # fmt: skip


# ---------------------------------------------------------------- the weekly email
@dataclass
class ExpiryLine:
    name: str
    detail: str  # "SPE012, Sabin Plastic"
    when: str  # "4 Jan 2027"
    left: str  # "12 days left" or "Expired 5 days ago"
    late: bool


@dataclass
class ExpirySection:
    title: str  # "ID cards"
    note: str
    link: str  # the page in the app that lists all of them
    lines: list[ExpiryLine]

    @property
    def late(self) -> int:
        return sum(1 for x in self.lines if x.late)

    @property
    def see_all(self) -> str:
        """The link to the rest, or "" when everyone is in the email already."""
        noun = self.title if self.title.startswith("ID") else self.title.lower()
        return f"See all {len(self.lines)} {noun}" if len(self.lines) > WEEKLY_LINES else ""


def _summary(sections: list[ExpirySection]) -> str:
    """How many of each, side by side."""
    width = 100 // len(sections)
    tds = "".join(
        f"""<td class="sum rule" width="{width}%" style="padding:16px;word-break:normal;overflow-wrap:normal;\
vertical-align:top;\
{f"border-left:1px solid {LINE};" if i else ""}font-family:{FONT};">
<div class="ink" style="font-size:24px;line-height:32px;font-weight:600;color:{INK};">{len(s.lines)}</div>
<div class="ink2" style="font-size:13px;line-height:20px;color:{INK_2};">{escape(s.title)}</div>
<div class="{"late" if s.late else "muted"}" style="font-size:12px;line-height:16px;\
font-weight:{500 if s.late else 400};color:{ATTN if s.late else MUTED};">{s.late or "None"} expired</div></td>"""
        for i, s in enumerate(sections)
    )
    return f"""<table {TABLE} class="panel" style="margin:24px 0 0 0;background:{PANEL};border:1px solid {LINE};\
border-radius:8px;border-collapse:separate;"><tr>{tds}</tr></table>"""


def _expiry_section(s: ExpirySection) -> str:
    rows = "".join(
        f"""<tr>
<td class="rule" style="padding:12px 16px 12px 0;border-top:1px solid {LINE};vertical-align:top;font-family:{FONT};">
<div class="ink" style="font-size:14px;line-height:20px;font-weight:500;color:{INK};{WRAP}">{escape(x.name)}</div>
<div class="muted" style="font-size:12px;line-height:16px;color:{MUTED};{WRAP}">{escape(x.detail)}</div></td>
<td class="rule" align="right" style="padding:12px 0;border-top:1px solid {LINE};vertical-align:top;\
font-family:{FONT};white-space:nowrap;">
<div class="ink" style="font-size:14px;line-height:20px;color:{INK};">{escape(x.when)}</div>
<div class="{"late" if x.late else "muted"}" style="font-size:12px;line-height:16px;\
font-weight:{500 if x.late else 400};color:{ATTN if x.late else MUTED};">{escape(x.left)}</div></td></tr>"""
        for x in s.lines[:WEEKLY_LINES]
    )
    more = (
        f"""<table {TABLE}><tr><td class="rule" style="padding:12px 0 0 0;border-top:1px solid {LINE};">
<a href="{escape(s.link)}" class="link" style="display:block;border:1px solid #cbd0d8;border-radius:8px;\
padding:9px 16px;text-align:center;font-family:{FONT};font-size:14px;line-height:20px;font-weight:500;\
color:{NAVY};text-decoration:none;">{escape(s.see_all)}</a></td></tr></table>"""
        if s.see_all
        else ""
    )
    return (
        f'<h2 class="ink" style="margin:32px 0 0 0;font-family:{FONT};font-size:17px;line-height:24px;'
        f'font-weight:600;color:{INK};">{escape(s.title)}</h2>'
        f'<p class="muted" style="margin:0 0 12px 0;font-size:13px;line-height:20px;color:{MUTED};">'
        f"{escape(s.note)}</p><table {TABLE}>{rows}</table>{more}"
    )


def weekly_expiry(day: str, sections: list[ExpirySection], app_url: str, reply_to: str = "") -> Email:
    """One email a week to HR and the HR manager (S, 2026-12-23): passports and ID cards, and visit visas."""
    total = sum(len(s.lines) for s in sections)
    title = "1 document needs attention" if total == 1 else f"{total} documents need attention"
    intro = f"On {day}, the earliest first. Each stays on this list every week until it is renewed or closed."
    body = (
        _title(title)
        + _para(escape(intro))
        + _summary(sections)
        + "".join(_expiry_section(s) for s in sections)
        + _button(app_url, f"Open {APP_NAME}")
    )
    text = f"Weekly expiry list, {day}\n{title}\n\n{intro}\n"
    for s in sections:
        text += f"\n{s.title} ({len(s.lines)}, {s.late} expired)\n{s.note}\n"
        text += "".join(f"- {x.name} ({x.detail}): {x.when}, {x.left}\n" for x in s.lines[:WEEKLY_LINES])
        text += f"{s.see_all}: {s.link}\n" if s.see_all else ""
    text += f"\nOpen {APP_NAME}: {app_url}\n"
    why = "You get this email every Monday because you work in HR."
    pre = ". ".join(f"{s.title}: {len(s.lines)}, {s.late} expired" for s in sections) + "."
    return Email(
        f"Weekly expiry list, {day}: {title}",
        _layout(app_url, "Weekly expiry list", pre, body, reply_to, why),
        text,
    )
