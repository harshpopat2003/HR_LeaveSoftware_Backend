"""The emails the app sends (S, 2026-12-18, redesigned 2026-12-21): login details and password reset links.

S asked for these to follow frontend/design-skills. What that meant here:
- Purpose and simplicity (apple-design 16): one job per email, one button, the most important thing first. In the
  login email that is the username and password, so they sit in their own card near the top, large and in a font
  where every character is clear, before the steps.
- Clear hierarchy from weight, size and leading together (apple-design 15), not size alone; no negative letter
  spacing (the app's own rule), slightly open tracking on the small labels and the password.
- Specific labels and steps (apple-design 16): numbered "what to do now" steps, the real menu names, and for a
  reset link the clock time it stops working, not only "10 minutes".
- Responsibility: say what to do if the email was not expected, and that HR never asks for a password.
- Worst cases (break-ui): long or all-capital names, no name, long emails and links wrap instead of pushing the
  card wider, labels sit above values so a 320 px phone screen fits, and dark mode gets its own colours and the
  light logo where the mail app supports it.
The app's look stays: flat, the Sabin navy for the one button and the top rule, copper only for the one warning,
sentence case, weights 400/500/600, 4 px grid, 8 px corners. Tables with inline styles so Outlook and Gmail show
it the same, plus a plain-text copy for mail apps that do not show HTML."""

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
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
MONO = "'SF Mono', Consolas, 'Liberation Mono', Menlo, monospace"
APP_NAME = "HRMS Sabin"
WRAP = "overflow-wrap:anywhere;word-break:break-word;"  # long emails, links and names wrap inside the card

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
  .step { background: #2b313a !important; border-color: #3a414c !important; color: #eef0f3 !important; }
  .rule { border-color: #2b313a !important; }
  .logo-light { display: none !important; }
  .logo-dark { display: block !important; max-height: none !important; overflow: visible !important; }
}
@media (max-width: 480px) {
  .card { padding: 24px 20px !important; }
  .pw { font-size: 20px !important; }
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


def _layout(app_url: str, preheader: str, body: str, reply_to: str) -> str:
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
<body class="bg" style="margin:0;padding:0;background:{BG};-webkit-font-smoothing:antialiased;">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;">{escape(preheader)} {filler}</div>
<table role="presentation" class="bg" width="100%" cellpadding="0" cellspacing="0" border="0" \
style="background:{BG};">
<tr><td align="center" style="padding:32px 12px;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width:560px;">
<tr><td style="padding:0 4px 16px 4px;">
<img class="logo-light" src="{escape(base)}/sabin-logo.png" width="112" alt="SABIN" style="display:block;border:0;\
height:auto;width:112px;font-family:{FONT};font-size:20px;font-weight:600;color:{NAVY};">
<!--[if !mso]><!--><img class="logo-dark" src="{escape(base)}/sabin-logo-dark.png" width="112" alt="" \
style="display:none;max-height:0;overflow:hidden;border:0;height:auto;width:112px;"><!--<![endif]-->
</td></tr>
<tr><td class="card" style="background:{SURFACE};border:1px solid {LINE};border-top:3px solid {NAVY};\
border-radius:8px;padding:32px;font-family:{FONT};color:{INK};font-size:15px;line-height:24px;{WRAP}">
{body}
</td></tr>
<tr><td class="muted" style="padding:16px 4px 0 4px;font-family:{FONT};color:{MUTED};font-size:12px;\
line-height:18px;">
{help_line}<br>{APP_NAME} is the HR system of the Sabin group. You get this email because you have a login in it.
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>"""


def _eyebrow(text: str) -> str:
    return (
        f'<p class="muted" style="margin:0 0 4px 0;font-size:13px;line-height:20px;color:{MUTED};font-weight:500;'
        f'letter-spacing:0.2px;">{escape(text)}</p>'
    )


def _title(text: str) -> str:
    return (
        f'<h1 class="ink" style="margin:0 0 8px 0;font-family:{FONT};font-size:24px;line-height:32px;'
        f'font-weight:600;color:{INK};">{escape(text)}</h1>'
    )


def _para(html: str, top: int = 0, size: int = 15) -> str:
    lh = 24 if size >= 15 else 20
    return (
        f'<p class="ink2" style="margin:{top}px 0 0 0;color:{INK_2};font-size:{size}px;line-height:{lh}px;">{html}</p>'
    )


def _button(url: str, label: str) -> str:
    return f"""<table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:24px 0 0 0;">
<tr><td style="background:{NAVY};border-radius:8px;">
<a href="{escape(url)}" style="display:inline-block;padding:12px 24px;font-family:{FONT};font-size:15px;\
font-weight:600;line-height:24px;color:#ffffff;text-decoration:none;border-radius:8px;">{escape(label)}</a>
</td></tr></table>"""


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
            f"Choose your own password: open {_strong('Settings')}, then {_strong('Change password')}.",
            "Forgot it later? Ask HR. They will email you a link to choose a new password.",
        ]
    )
    body = (
        _eyebrow("New password" if new_password else "Your login")
        + _title(title)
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
        "2. Choose your own password: open Settings, then Change password.\n"
        "3. Forgot it later? Ask HR. They will email you a link to choose a new password.\n\n"
        "Keep this password to yourself and delete this email once you have changed it. "
        "HR will never ask you for your password.\n"
    )
    subject = f"Your new {APP_NAME} password" if new_password else f"Your {APP_NAME} login"
    pre = f"Username {username}. Sign in at {host} and choose your own password."
    return Email(subject, _layout(url, pre, body, reply_to), text)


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
        _eyebrow("Password reset")
        + _title(title)
        + _para(
            "HR sent you this link to reset the password of the login "
            f'<strong class="ink" style="font-weight:600;color:{INK};font-family:{MONO};">{escape(username)}</strong>'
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
    return Email(f"Reset your {APP_NAME} password", _layout(app_url, pre, body, reply_to), text)
