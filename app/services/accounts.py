"""Logins for the staff (S, 2026-12-18): strong first passwords, login details by email, reset links.

- Every new login gets its own strong password. It is kept encrypted (with a key made from JWT_SECRET) until the
  person changes it, so the System Administrator can email it later with "Send login details". Changing the
  password, or a reset by link, clears it.
- A reset link is valid for 10 minutes and works once; only a hash of it is stored. Only the System Administrator
  sends one, from the Users page (S, 2026-12-21: no "Forgot password" on the sign-in page). After a link is sent,
  the next one for the same login can go only 10 minutes later."""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import email_templates as T
from app.clock import now_utc
from app.config import get_settings
from app.deps import Principal
from app.errors import AppError, invalid
from app.models import PasswordReset, User
from app.security import hash_password
from app.services import audit, mailer, password_rules
from app.services.auth import revoke_all

RESET_MINUTES = 10
_LOWER = "abcdefghijkmnpqrstuvwxyz"  # no l, o: easy to mix up with 1 and 0
_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # no I, O
_DIGITS = "23456789"  # no 0, 1
_SYMBOLS = "!@#$%&*?+="


def make_password(length: int = 14) -> str:
    """A strong password with small and capital letters, digits and a symbol, without look-alike characters."""
    pools = [_LOWER, _UPPER, _DIGITS, _SYMBOLS]
    chars = [secrets.choice(p) for p in pools]
    every = "".join(pools)
    chars += [secrets.choice(every) for _ in range(length - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _fernet() -> Fernet:
    key = hashlib.sha256(b"hrms-initial-password:" + get_settings().jwt_secret.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def set_password(user: User, password: str, keep_to_send: bool) -> None:
    """Sets a password. keep_to_send: made by the app or the administrator, so it may be emailed to the person."""
    user.password_hash = hash_password(password)
    user.initial_password = _fernet().encrypt(password.encode()).decode() if keep_to_send else None
    # S, 2026-12-21: a password someone else chose must be changed at the next sign-in
    user.must_change_password = keep_to_send
    user.failed_logins = 0
    user.locked_until = None


def initial_password(user: User) -> str | None:
    """The password still waiting to be sent, or None (the person changed it, or JWT_SECRET changed)."""
    if not user.initial_password:
        return None
    try:
        return _fernet().decrypt(user.initial_password.encode()).decode()
    except InvalidToken:
        return None


def has_email(user: User) -> bool:
    return bool(user.email and "@" in user.email)


# ---------------------------------------------------------------- login details by email
def send_login_details(db: Session, p: Principal, user_ids: list[int]) -> list[dict[str, object]]:
    """Emails each chosen login its username and password. A login whose first password was already changed gets
    a new one (the email says so). Logins without an email are skipped. Returns one line per login."""
    s = get_settings()
    out: list[dict[str, object]] = []
    for uid in dict.fromkeys(user_ids):
        u = db.get(User, uid)
        if u is None:
            continue
        line: dict[str, object] = {"userId": u.id, "username": u.username, "fullName": u.full_name}
        if not u.is_active:
            out.append({**line, "status": "skipped", "message": "The login is switched off."})
            continue
        if not has_email(u):
            out.append({**line, "status": "skipped", "message": "No email on this login."})
            continue
        if not u.role_checked:  # S, 2026-12-21
            out.append({**line, "status": "skipped", "message": "Assign a role first (Edit)."})
            continue
        password = initial_password(u)
        fresh = password is None
        if fresh:
            password = make_password()
        assert password is not None
        mail = T.login_details(
            u.full_name, u.username, password, s.app_url, new_password=fresh, reply_to=s.email_reply_to
        )
        try:
            mailer.send(u.email or "", mail)
        except mailer.MailError as e:
            out.append({**line, "status": "failed", "message": str(e)})
            continue
        if fresh:  # only once the email went out, so nobody is left with a password they never got
            set_password(u, password, keep_to_send=True)
            revoke_all(db, u.id)
        u.login_sent_at = now_utc()
        audit.record(
            db, p.id, "email", "user", u.id, after={"to": u.email, "newPassword": fresh},
            label=f"Login details emailed to {u.username}" + (" with a new password" if fresh else ""),
            area="Users and roles",
        )  # fmt: skip
        db.flush()
        out.append({**line, "status": "sent", "message": f"Sent to {u.email}" + (" (new password)" if fresh else "")})
    db.commit()
    return out


# ---------------------------------------------------------------- password reset links
def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def last_reset_sent(db: Session, user_id: int) -> datetime | None:
    return db.scalar(select(func.max(PasswordReset.created_at)).where(PasswordReset.user_id == user_id))


def next_reset_at(db: Session, user_id: int) -> datetime | None:
    """When the next reset link may be sent to this login, or None when it may be sent now."""
    last = last_reset_sent(db, user_id)
    if last is None:
        return None
    nxt = last + timedelta(minutes=RESET_MINUTES)
    return nxt if nxt > now_utc() else None


def _clock(t: datetime) -> str:
    return t.astimezone(ZoneInfo(get_settings().timezone)).strftime("%I:%M %p").lstrip("0")


def _send_reset(db: Session, u: User, requested_by: int) -> None:
    now = now_utc()
    token = secrets.token_urlsafe(32)
    db.add(
        PasswordReset(
            user_id=u.id, token_hash=_hash(token), created_at=now, expires_at=now + timedelta(minutes=RESET_MINUTES),
            requested_by=requested_by,
        )
    )  # fmt: skip
    s = get_settings()
    link = f"{s.app_url.rstrip('/')}/reset-password?token={token}"
    place = s.timezone.rsplit("/", 1)[-1].replace("_", " ")
    until = f"{_clock(now + timedelta(minutes=RESET_MINUTES))}, {place} time"  # "10:42 AM, Dubai time"
    mail = T.password_reset(
        u.full_name, u.username, link, RESET_MINUTES, s.app_url, until=until, reply_to=s.email_reply_to
    )
    mailer.send(u.email or "", mail)
    audit.record(
        db, requested_by, "email", "user", u.id, after={"to": u.email},
        label=f"Password reset link emailed to {u.username}", area="Users and roles",
    )  # fmt: skip


def admin_send_reset(db: Session, p: Principal, user_id: int) -> str:
    u = db.get(User, user_id)
    if u is None:
        raise AppError(404, "not_found", "Login not found.")
    if not has_email(u):
        raise invalid("This login has no email. Add one first.", {"field": "email"})
    if not u.is_active:
        raise invalid("The login is switched off.")
    wait = next_reset_at(db, u.id)
    if wait is not None:
        raise AppError(
            429, "too_soon",
            f"A link was sent less than {RESET_MINUTES} minutes ago. You can send a new one at {_clock(wait)}.",
        )  # fmt: skip
    try:
        _send_reset(db, u, p.id)
    except mailer.MailError as e:
        db.rollback()
        raise AppError(502, "email_failed", str(e)) from e
    db.commit()
    return u.email or ""


def _valid_reset(db: Session, token: str) -> tuple[PasswordReset, User]:
    r = db.scalar(select(PasswordReset).where(PasswordReset.token_hash == _hash(token)))
    if r is None or r.used_at is not None or r.expires_at <= now_utc():
        raise invalid("This link has expired or was already used. Ask for a new one.", {"field": "token"})
    u = db.get(User, r.user_id)
    if u is None or not u.is_active:
        raise invalid("This link has expired or was already used. Ask for a new one.", {"field": "token"})
    return r, u


def reset_user(db: Session, token: str) -> User:
    """The login a valid reset link is for (to check a new password against its name)."""
    return _valid_reset(db, token)[1]


def check_reset(db: Session, token: str) -> tuple[str, int]:
    """The username a link is for and the minutes left, so the page can show them."""
    r, u = _valid_reset(db, token)
    return u.username, max(1, int((r.expires_at - now_utc()).total_seconds() // 60))


def reset_with_link(db: Session, token: str, new_password: str) -> None:
    r, u = _valid_reset(db, token)
    password_rules.require(new_password, u.username, u.full_name)
    set_password(u, new_password, keep_to_send=False)
    r.used_at = now_utc()
    for other in db.scalars(
        select(PasswordReset).where(PasswordReset.user_id == u.id, PasswordReset.used_at.is_(None))
    ):
        other.used_at = r.used_at  # older links stop working too
    revoke_all(db, u.id)
    audit.record(db, u.id, "reset_password", "user", u.id, label="Password reset by email link", area="Users and roles")
    db.commit()
