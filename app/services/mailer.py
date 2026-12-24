"""Sends email through Resend (https://resend.com), S 2026-12-18. Settings: RESEND_API_KEY, EMAIL_FROM,
EMAIL_REPLY_TO. Without a key (on a PC) the email is saved as backend/.mail/<time>_<to>.html instead, so it can
be opened in a browser and nothing leaves the computer."""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from app.config import get_settings
from app.email_templates import Email

log = logging.getLogger(__name__)
RESEND_URL = "https://api.resend.com/emails"
MAIL_DIR = Path(".mail")


class MailError(Exception):
    """The email could not be sent; the message says why in plain words."""


# tests swap this for a list that collects what would have been sent
Sender = Callable[[str, Email], None]
_sender: Sender | None = None


def set_sender(sender: Sender | None) -> None:
    global _sender
    _sender = sender


def send(to: str, mail: Email, once: str = "") -> None:
    """once: a key Resend remembers for a day, so the same email tried again is not delivered twice."""
    if _sender is not None:
        _sender(to, mail)
        return
    s = get_settings()
    if not s.resend_api_key:
        MAIL_DIR.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        path = MAIL_DIR / f"{stamp}_{re.sub(r'[^A-Za-z0-9@._-]', '_', to)}.html"
        path.write_text(f"<!-- To: {to} | Subject: {mail.subject} -->\n{mail.html}", encoding="utf-8")
        log.info("no RESEND_API_KEY: email to %s saved as %s", to, path)
        return
    payload: dict[str, object] = {
        "from": s.email_from,
        "to": [to],
        "subject": mail.subject,
        "html": mail.html,
        "text": mail.text,
    }
    if s.email_reply_to:
        payload["reply_to"] = s.email_reply_to
    req = urllib.request.Request(
        RESEND_URL,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {s.resend_api_key}",
            "Content-Type": "application/json",
            "User-Agent": "hrms-backend",
            **({"Idempotency-Key": once} if once else {}),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed https address
            r.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        log.warning("Resend refused the email to %s: %s %s", to, e.code, detail)
        try:
            reason = json.loads(detail).get("message") or detail
        except ValueError:
            reason = detail
        raise MailError(f"The email service refused it: {reason}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        log.warning("could not reach Resend for %s", to, exc_info=True)
        raise MailError("The email service could not be reached. Try again in a minute.") from e
