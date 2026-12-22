"""Rules for a password a person chooses themselves (S, 2026-12-22).

Checked by the server when the password is saved (change password, reset link) and shown live on the page as the
person types, rule by rule, through POST /auth/password-check. Passwords the app makes (accounts.make_password) or
the administrator types for someone are not checked here: they must be changed at the first sign-in anyway."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.errors import invalid

MIN_LENGTH = 8
COMMON = ("password", "passw0rd", "welcome", "qwerty", "asdf", "letmein", "admin", "sabin", "hrms", "iloveyou")
_ALPHABETS = ("abcdefghijklmnopqrstuvwxyz", "0123456789", "qwertyuiop", "asdfghjkl", "zxcvbnm")


@dataclass
class Rule:
    key: str
    label: str
    met: bool


def _has_series(pw: str, n: int = 3) -> bool:
    """Three or more characters in a row going up or down: 123, 987, abc, cba, qwe."""
    s = pw.lower()
    for i in range(len(s) - n + 1):
        part = s[i : i + n]
        for a in _ALPHABETS:
            if part in a or part in a[::-1]:
                return True
    return False


def _personal_bits(username: str, full_name: str) -> list[str]:
    bits = [username.split("@")[0]] + full_name.split()
    return [b.lower() for b in bits if len(b) >= 3]


def check(password: str, username: str = "", full_name: str = "") -> list[Rule]:
    low = password.lower()
    return [
        Rule("length", f"At least {MIN_LENGTH} characters", len(password) >= MIN_LENGTH),
        Rule("upper", "A capital letter (A to Z)", bool(re.search(r"[A-Z]", password))),
        Rule("lower", "A small letter (a to z)", bool(re.search(r"[a-z]", password))),
        Rule("digit", "A number (0 to 9)", bool(re.search(r"\d", password))),
        Rule("symbol", "A special character, like ! @ # $ % & *", bool(re.search(r"[^A-Za-z0-9\s]", password))),
        Rule("series", "No series like 123, 987 or abc", bool(password) and not _has_series(password)),
        Rule("repeat", "No character three times in a row, like aaa or 111", bool(password)
             and not re.search(r"(.)\1\1", password)),
        Rule("personal", "Not your name or username", bool(password)
             and not any(b in low for b in _personal_bits(username, full_name))),
        Rule("common", "No common words like password, welcome, qwerty or sabin", bool(password)
             and not any(w in low for w in COMMON)),
    ]  # fmt: skip


def require(password: str, username: str = "", full_name: str = "", field: str = "newPassword") -> None:
    """Refuses a password that breaks a rule, naming the first one broken."""
    broken = [r for r in check(password, username, full_name) if not r.met]
    if broken:
        raise invalid(f"The password needs: {broken[0].label[0].lower()}{broken[0].label[1:]}.", {"field": field})
