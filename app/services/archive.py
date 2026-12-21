"""Readable names in the bucket (S, 2026-12-18), so a file can be found straight from Cloudflare even without the app:
- a new file is stored as <folder>/<READABLE-NAME>_<8 hex>.<ext>, e.g.
  employees/SPE121/SPE121_PASSPORT_K111_EXP-2027-01-31_3f9a1c2b.pdf (its picture preview is the same key + "-p");
- a copy replaced by a renewal or a correction is renamed once to say so (..._RENEWED-2026-12-18_...);
- the app still shows and downloads files under names built from the database, so a later edit of a number or a
  date does not rename anything in the bucket.

Files taken out of the app are never deleted from storage (S, 2026-12-18): they are moved to a "deleted/"
folder in the bucket under a readable name that says when they were removed, e.g.
deleted/employees/SPE121/PASSPORT-COPY_SPE121_..._DELETED-2026-12-18_3f9a1c.pdf.

Only files that never became part of a record are really deleted: an upload that did not arrive whole or is not
the file type it claims, a picture preview, hand-over photos that were never sent, and the old copy left behind
when a file is moved to a new folder."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import date

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.clock import today
from app.rules import file_rules as F
from app.services.storage import Storage

log = logging.getLogger(__name__)

PREFIX = "deleted/"


def safe(name: str) -> str:
    """Capital letters, digits, '_' and '-' only, at most 120 characters."""
    return re.sub(r"-{2,}", "-", re.sub(r"[^A-Z0-9_-]", "-", name.upper())).strip("-_")[:120] or "FILE"


def new_key(folder: str, name: str, content_type: str) -> str:
    """The key for a new upload: readable name plus a short random part so two files never clash."""
    return f"{folder.rstrip('/')}/{safe(name)}_{uuid.uuid4().hex[:8]}.{F.CONTENT_TYPES.get(content_type, 'bin')}"


def delete_after_commit(db: Session, st: Storage, keys: list[str]) -> None:
    """Old copies are deleted only once the database change is saved, so a failed save never points to a file
    that is gone."""
    keys = [k for k in keys if k]
    if not keys:
        return

    def _drop(_: Session) -> None:
        for k in keys:
            try:
                st.delete(k)
            except Exception:  # pragma: no cover - a leftover copy does no harm
                log.warning("could not delete the old copy %s", k, exc_info=True)

    event.listen(db, "after_commit", _drop, once=True)


def rename(
    db: Session, st: Storage, key: str, name: str, content_type: str, preview_key: str | None
) -> tuple[str, str | None]:
    """Gives a stored file (and its preview) a new readable name in the same folder. Returns the keys to use: the
    old ones if the copy did not work (the file is never lost)."""
    folder = key.rsplit("/", 1)[0]
    to = new_key(folder, name, content_type)
    try:
        st.copy(key, to)
        if preview_key:
            st.copy(preview_key, f"{to}-p")
    except Exception:
        log.warning("could not rename %s to %s", key, to, exc_info=True)
        return key, preview_key
    delete_after_commit(db, st, [key, preview_key or ""])
    return to, (f"{to}-p" if preview_key else None)


def archive_key(key: str, name: str, ext: str, on: date | None = None) -> str:
    """The key a removed file is kept under: same folder inside deleted/, readable name, removal date."""
    on = on or today()
    folder = key.rsplit("/", 1)[0] + "/" if "/" in key else ""
    return f"{PREFIX}{folder}{safe(name)}_DELETED-{on.isoformat()}_{uuid.uuid4().hex[:6]}.{ext or 'bin'}"


def keep(
    db: Session, st: Storage, key: str, name: str, content_type: str, preview_key: str | None = None
) -> str | None:
    """Moves a removed file to deleted/ and returns its new key (None if it was not in storage or could not be
    copied: then it stays where it is). Its preview is only a small picture made from it, so it is deleted.
    The old copies go once the database change is saved."""
    to = archive_key(key, name, F.CONTENT_TYPES.get(content_type, "bin"))
    try:
        if st.size(key) is None:
            delete_after_commit(db, st, [preview_key or ""])
            return None
        st.copy(key, to)
    except Exception:  # the file stays where it is: better kept twice than lost
        log.warning("could not move %s to %s", key, to, exc_info=True)
        return None
    delete_after_commit(db, st, [key, preview_key or ""])
    return to
