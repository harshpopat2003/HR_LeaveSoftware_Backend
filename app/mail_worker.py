"""Sends the automatic emails from inside the app (S, 2026-12-23), so no separate cron job is needed.

Each server process runs one small background thread. Every few seconds it sends the waiting emails; every few
minutes it looks whether the weekly email or a passport reminder is due. The processes do not repeat each other: an
email is locked while it is sent, and the weekly email of a person can be saved only once for each Monday, a passport
reminder only once for each leave."""

import logging
import threading
import time

from sqlalchemy.engine import make_url

from app.config import get_settings
from app.db import SessionLocal
from app.services import notify, outbox

log = logging.getLogger("uvicorn.error")
EVERY = 10.0  # seconds
LOOK_EVERY = (
    300.0  # seconds, for what depends on the date: the weekly email, a passport to release, a head now on leave
)


def allowed() -> bool:
    """Without a Resend key emails are only saved as files, which must never use up the emails of the live
    database, for example when the app is started on a PC against it."""
    s = get_settings()
    if not s.send_automatic_emails:
        return False
    if s.resend_api_key or make_url(s.database_url).host in ("localhost", "127.0.0.1"):
        return True
    log.warning("Automatic emails are off: RESEND_API_KEY is not set.")
    return False


def look() -> None:
    with SessionLocal() as db:
        notify.heads_no_longer_asked(db)
        notify.queue_weekly(db)
        notify.queue_passport_release(db)
        db.commit()


def _run(stop: threading.Event) -> None:
    looked = -LOOK_EVERY
    while not stop.wait(EVERY):
        try:
            if time.monotonic() - looked >= LOOK_EVERY:
                looked = time.monotonic()
                look()
            with SessionLocal() as db:
                outbox.send_due(db)
        except Exception:  # noqa: BLE001 - the emails wait for the next round; the app itself goes on
            log.exception("automatic emails: this round failed")


def start() -> threading.Event:
    """Starts the thread; set the returned event to stop it."""
    stop = threading.Event()
    if allowed():
        threading.Thread(target=_run, args=(stop,), name="mail-worker", daemon=True).start()
    return stop
