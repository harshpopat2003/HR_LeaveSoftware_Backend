"""Emails the app sends by itself (S, 2026-12-23). queue() saves one with the change it is about, in the same
transaction; send_due() sends the waiting ones (called every few seconds by app/mail_worker.py). A failed email is
tried again, and nothing is sent once it is too old to be useful."""

import logging
import time
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.clock import now_utc
from app.email_templates import Email
from app.models import EmailQueue
from app.services import mailer

log = logging.getLogger(__name__)
RETRY_MINUTES = (1, 5, 30, 120, 480)  # after the 1st, 2nd... failure; then it is given up
MAX_AGE = timedelta(days=2)
PAUSE = 0.6  # seconds between two emails: Resend takes a few requests per second


IN_LIST = "in_list"  # EmailQueue.step of a row that is no email of its own, see claim()


def queue(
    db: Session,
    to: str,
    mail: Email,
    kind: str,
    *,
    leave_id: int | None = None,
    step: str = "",
    once: str | None = None,
) -> bool:
    """Saves an email to send. False when one with the same `once` key was already saved."""
    now = now_utc()
    row = db.scalar(
        insert(EmailQueue)
        .values(
            to_address=to,
            subject=mail.subject[:300],
            html=mail.html if to else "",
            text=mail.text if to else "",
            kind=kind,
            once_key=once,
            leave_id=leave_id,
            step=step,
            status="waiting" if to else "no_address",
            next_try_at=now,
            created_at=now,
        )
        .on_conflict_do_nothing(index_elements=["once_key"])
        .returning(EmailQueue.id)
    )
    return row is not None


def claim(db: Session, to: str, kind: str, leave_id: int, once: str) -> bool:
    """Notes that this person is told about this leave in an email that names several leaves; the email itself is
    queued apart. False when they were told already."""
    row = db.scalar(
        insert(EmailQueue)
        .values(to_address=to, subject="", kind=kind, once_key=once, leave_id=leave_id, step=IN_LIST, status="sent")
        .on_conflict_do_nothing(index_elements=["once_key"])
        .returning(EmailQueue.id)
    )
    return row is not None


def send_due(db: Session, limit: int = 100, pause: float = PAUSE) -> int:
    """Sends the waiting emails, oldest first, and commits after each. Several workers can run it together: each
    email is locked by the one that sends it."""
    db.execute(
        update(EmailQueue)
        .where(EmailQueue.status == "waiting", EmailQueue.created_at < now_utc() - MAX_AGE)
        .values(status="failed", html="", text="", last_error="Not sent within two days")
    )
    db.commit()
    sent = 0
    for _ in range(limit):
        m = db.scalar(
            select(EmailQueue)
            .where(EmailQueue.status == "waiting", EmailQueue.next_try_at <= now_utc())
            .order_by(EmailQueue.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if m is None:
            break
        try:
            mailer.send(m.to_address, Email(m.subject, m.html, m.text), once=f"hrms-{m.id}-{m.created_at:%Y%m%d%H%M%S}")
        except mailer.MailError as e:
            m.last_error = str(e)
            if m.attempts < len(RETRY_MINUTES):
                m.next_try_at = now_utc() + timedelta(minutes=RETRY_MINUTES[m.attempts])
            else:
                m.status, m.html, m.text = "failed", "", ""
            m.attempts += 1
            log.warning("email %s (%s) not sent, attempt %s: %s", m.id, m.kind, m.attempts, e)
        else:
            m.status, m.sent_at, m.html, m.text, m.last_error = "sent", now_utc(), "", "", ""
            m.attempts += 1
            sent += 1
        db.commit()
        if pause:
            time.sleep(pause)
    db.commit()  # lets go of the last empty look-up
    return sent
