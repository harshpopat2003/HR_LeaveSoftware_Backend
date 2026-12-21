"""Staff logins, "Send login details" and password reset links (S, 2026-12-18)."""

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import staff_logins
from app.clock import now_utc
from app.email_templates import Email
from app.models import AuditLog, Employee, PasswordReset, User
from app.security import verify_password
from app.services import accounts, mailer

USERS = "/api/v1/users"


@pytest.fixture
def outbox():
    sent: list[tuple[str, Email]] = []
    mailer.set_sender(lambda to, mail: sent.append((to, mail)))
    yield sent
    mailer.set_sender(None)


def _token(mail: Email) -> str:
    return mail.text.split("token=")[1].split()[0]


def test_make_password_is_strong_and_different() -> None:
    pws = {accounts.make_password() for _ in range(50)}
    assert len(pws) == 50
    for pw in pws:
        assert len(pw) == 14
        assert any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw)
        assert any(c in accounts._SYMBOLS for c in pw) and not set(pw) & set("lIO01")


def test_send_login_details_sends_the_kept_password(
    client: TestClient, db: Session, as_admin: dict[str, str], outbox
) -> None:
    u = db.scalar(select(User).where(User.username == "hr1"))
    assert u is not None
    accounts.set_password(u, "Kept-Pass-123", keep_to_send=True)
    nobody = db.scalar(select(User).where(User.username == "finance1"))
    assert nobody is not None
    nobody.email = None
    db.flush()
    r = client.post(f"{USERS}/send-login-details", json={"userIds": [u.id, nobody.id]}, headers=as_admin)
    assert r.status_code == 200, r.text
    lines = {x["username"]: x for x in r.json()}
    assert lines["hr1"]["status"] == "sent" and lines["finance1"]["status"] == "skipped"
    assert len(outbox) == 1 and outbox[0][0] == u.email
    mail = outbox[0][1]
    assert "Kept-Pass-123" in mail.html and "Kept-Pass-123" in mail.text and "hr1" in mail.text
    assert verify_password("Kept-Pass-123", u.password_hash)  # unchanged
    assert u.login_sent_at is not None
    assert db.scalar(select(AuditLog).where(AuditLog.action == "email", AuditLog.entity_id == u.id)) is not None
    listed = {x["username"]: x for x in client.get(USERS, headers=as_admin).json()}
    assert listed["hr1"]["loginSentAt"] and listed["hr1"]["credentialsWaiting"] is True
    assert "Kept-Pass-123" not in client.get(USERS, headers=as_admin).text


def test_changed_password_gets_a_new_one_and_change_clears_it(
    client: TestClient, db: Session, as_admin: dict[str, str], outbox
) -> None:
    u = db.scalar(select(User).where(User.username == "hr1"))
    assert u is not None and accounts.initial_password(u) is None  # demo password was not made to be sent
    r = client.post(f"{USERS}/send-login-details", json={"userIds": [u.id]}, headers=as_admin)
    assert r.json()[0]["status"] == "sent" and "new password" in r.json()[0]["message"]
    new = accounts.initial_password(u)
    assert new and new in outbox[0][1].text and verify_password(new, u.password_hash)
    assert not verify_password("demo123", u.password_hash)


def test_failed_email_keeps_the_old_password(client: TestClient, db: Session, as_admin: dict[str, str]) -> None:
    def fail(to: str, mail: Email) -> None:
        raise mailer.MailError("Resend said no")

    mailer.set_sender(fail)
    try:
        u = db.scalar(select(User).where(User.username == "hr1"))
        assert u is not None
        r = client.post(f"{USERS}/send-login-details", json={"userIds": [u.id]}, headers=as_admin)
        assert r.json()[0]["status"] == "failed" and "Resend said no" in r.json()[0]["message"]
        assert verify_password("demo123", u.password_hash)
    finally:
        mailer.set_sender(None)


def test_only_user_managers_send(client: TestClient, as_hr: dict[str, str]) -> None:
    assert client.post(f"{USERS}/send-login-details", json={"userIds": [1]}, headers=as_hr).status_code == 403


def _send_link(client: TestClient, db: Session, as_admin: dict[str, str], username: str = "hr1"):  # type: ignore[no-untyped-def]
    uid = db.scalar(select(User.id).where(User.username == username))
    return client.post(f"{USERS}/{uid}/send-reset-link", headers=as_admin)


def test_reset_link_works_once_within_ten_minutes(
    client: TestClient, db: Session, as_admin: dict[str, str], outbox
) -> None:
    r = _send_link(client, db, as_admin)
    assert r.status_code == 200, r.text
    token = _token(outbox[0][1])
    assert "Dubai time" in outbox[0][1].text and "only once" in outbox[0][1].text and "HR sent" in outbox[0][1].text
    check = client.get(f"/api/v1/auth/reset-password/{token}")
    assert check.status_code == 200 and check.json()["username"] == "hr1" and check.json()["minutesLeft"] <= 10
    r = client.post("/api/v1/auth/reset-password", json={"token": token, "newPassword": "Brand-new-77"})
    assert r.status_code == 204, r.text
    u = db.scalar(select(User).where(User.username == "hr1"))
    assert u is not None and verify_password("Brand-new-77", u.password_hash) and u.initial_password is None
    again = client.post("/api/v1/auth/reset-password", json={"token": token, "newPassword": "Other-pass-88"})
    assert again.status_code == 422


def test_expired_link_is_refused(client: TestClient, db: Session, as_admin: dict[str, str], outbox) -> None:
    _send_link(client, db, as_admin)
    token = _token(outbox[0][1])
    db.execute(update(PasswordReset).values(expires_at=now_utc() - timedelta(seconds=1)))
    db.flush()
    assert client.get(f"/api/v1/auth/reset-password/{token}").status_code == 422


def test_no_reset_request_from_the_sign_in_page(client: TestClient, outbox) -> None:
    assert client.post("/api/v1/auth/forgot-password", json={"username": "hr1"}).status_code in (404, 405)
    assert outbox == []


def test_next_link_only_after_ten_minutes(client: TestClient, db: Session, as_admin: dict[str, str], outbox) -> None:
    u = db.scalar(select(User).where(User.username == "hr1"))
    assert u is not None
    assert _send_link(client, db, as_admin).status_code == 200
    second = _send_link(client, db, as_admin)
    assert second.status_code == 429 and "You can send a new one at" in second.text and len(outbox) == 1
    listed = {x["username"]: x for x in client.get(USERS, headers=as_admin).json()}
    assert listed["hr1"]["resetLinkSentAt"] and listed["hr1"]["resetLinkAgainAt"]
    db.execute(update(PasswordReset).values(created_at=now_utc() - timedelta(minutes=10, seconds=1)))
    db.flush()
    after = {x["username"]: x for x in client.get(USERS, headers=as_admin).json()}
    assert after["hr1"]["resetLinkAgainAt"] is None
    assert _send_link(client, db, as_admin).status_code == 200 and len(outbox) == 2


def test_hr_cannot_send_reset_links(client: TestClient, db: Session, as_hr: dict[str, str]) -> None:
    uid = db.scalar(select(User.id).where(User.username == "hr2"))
    assert client.post(f"{USERS}/{uid}/send-reset-link", headers=as_hr).status_code == 403


def test_staff_logins_for_category_a_with_excel(db: Session, tmp_path: Path) -> None:
    staff = db.scalars(select(Employee).where(Employee.status == "active")).all()
    a = sorted((e for e in staff if e.category == "A"), key=lambda e: e.emp_no)
    b = next(e for e in staff if e.category != "A")
    have = {uid for uid in db.scalars(select(User.employee_id)) if uid}
    data = {
        "employees": [
            {"empNo": a[0].emp_no, "email": "first@sabin.test", "role": "finance"},
            {"empNo": b.emp_no, "email": "worker@sabin.test"},
        ],
        "others": [
            {"username": "Owner@Sabin.test", "fullName": "OWNER ONE", "email": "owner@sabin.test", "role": "manager"}
        ],  # fmt: skip
    }
    res = staff_logins.create(db, data)
    made = {m.username: m for m in res.made}
    new_a = [e for e in a if e.id not in have]
    other_b = next(e for e in staff if e.category != "A" and e.id != b.id and e.id not in have)
    assert len(made) == len(new_a) + (b.id not in have) + 1 and "owner@sabin.test" in made
    assert other_b.emp_no not in made  # SPW / SPP not on the sheet get no login
    if b.id not in have:
        assert made[b.emp_no].email == "worker@sabin.test"
    first = db.scalar(select(User).where(User.employee_id == a[0].id))
    assert first is not None and first.email == "first@sabin.test"
    if a[0].id not in have:
        assert first.username == a[0].emp_no and first.role.key == "finance"
        assert accounts.initial_password(first) == made[a[0].emp_no].password
    assert len({m.password for m in res.made}) == len(res.made)
    out = tmp_path / "Login_Passwords.xlsx"
    staff_logins.write_excel(db, out, res, now_utc().date())
    again = staff_logins.create(db, data)
    assert again.made == [] and again.already == len(made) + len(have & ({e.id for e in a} | {b.id}))
    staff_logins.write_excel(db, out, again, now_utc().date())

    from openpyxl import load_workbook

    wb = load_workbook(out)
    rows = list(wb["Passwords"].iter_rows(min_row=2, values_only=True))
    assert len(rows) == len(made) and {r[0] for r in rows} == set(made)
    assert [c.value for c in wb["No email"][2]][:2] == ["Employee code", "Name"]


def test_email_handles_odd_names_and_escapes() -> None:
    from app import email_templates as T

    assert T.first_name("SAJITH KUMAR") == "Sajith" and T.first_name("  ") == "" and T.first_name("McKay Jo") == "McKay"
    m = T.login_details("<b>X</b> Y", "SPE001", "a<b&c", "https://hr.example.com/", reply_to="hr@example.com")
    assert "<b>X</b>" not in m.html and "a&lt;b&amp;c" in m.html and "a<b&c" in m.text
    assert "hr.example.com" in m.html and "mailto:hr@example.com" in m.html
    blank = T.login_details("", "SPE001", "pw", "https://hr.example.com")
    assert "Welcome to HRMS Sabin<" in blank.html and ", <" not in blank.html
    link = "https://x/reset-password?token=t"
    r = T.password_reset("ANA", "spe1", link, 10, "https://x", until="10:42 AM, Dubai time")
    assert "HR sent you this link" in r.text and "until 10:42 AM, Dubai time" in r.text
