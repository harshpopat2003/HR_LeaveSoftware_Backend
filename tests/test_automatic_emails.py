"""Leave approval emails and the weekly email for HR (S, 2026-12-23)."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import clock, mail_worker
from app.config import get_settings
from app.email_templates import Email
from app.models import EmailQueue, Employee, EmployeeDocument, LeaveRequest, LeaveType, Role, User, VisitVisa
from app.services import mailer, notify, outbox
from tests.test_heads import FIN_OK, HR_OK, _free_employees, _leave, _make_head

API = "/api/v1"
MONDAY_8 = datetime(2026, 11, 30, 4, 0, tzinfo=UTC)  # 8:00 in Dubai


@pytest.fixture
def sent():
    out: list[tuple[str, Email]] = []
    mailer.set_sender(lambda to, mail: out.append((to, mail)))
    yield out
    mailer.set_sender(None)


@pytest.fixture
def people(db: Session) -> dict[str, User]:
    """One approver for each department with an email, and nobody else."""
    db.execute(update(User).values(email=None))
    db.execute(update(Employee).values(email=""))
    db.expire_all()
    out = {}
    for name in ("hr1", "finance1", "manager"):
        u = db.scalar(select(User).where(User.username == name))
        assert u is not None
        u.email = f"{name}@sabin.test"
        out[name] = u
    db.flush()
    return out


def _queued(db: Session) -> list[tuple[str, str, str]]:
    """(kind, step, to) of what was saved since the last look, in order."""
    rows = list(db.scalars(select(EmailQueue).order_by(EmailQueue.id)))
    got = [(m.kind, m.step, m.to_address) for m in rows if m.status != "failed"]
    for m in rows:
        m.status = "failed"
    db.flush()
    return got


def _days(n: int) -> str:
    return (clock.today() + timedelta(days=n)).isoformat()


def _approve(client: TestClient, h: dict[str, str], lv: dict, step: str, **more: object) -> dict:
    r = client.post(f"{API}/leaves/{lv['id']}/approve", json={"step": step, **more}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_no_head_hr_and_finance_then_manager_then_employee(
    client: TestClient, db: Session, people, as_hr, as_finance, as_manager
) -> None:
    (e,) = _free_employees(db, 1)
    e.email = "worker@sabin.test"
    lv = _leave(client, as_hr, e, _days(60), _days(64))
    assert _queued(db) == [("leave_step", "hr", "hr1@sabin.test"), ("leave_step", "finance", "finance1@sabin.test")]
    _approve(client, as_hr, lv, "hr", **HR_OK)
    assert _queued(db) == []  # Finance was told already
    _approve(client, as_finance, lv, "finance", **FIN_OK)
    assert _queued(db) == [("leave_step", "manager", "manager@sabin.test")]
    assert _approve(client, as_manager, lv, "manager")["status"] == "approved"
    assert _queued(db) == [("leave_approved", "", "worker@sabin.test")]


def test_head_of_department_first(client: TestClient, db: Session, people, as_hr, headers_for) -> None:
    head, member = _free_employees(db, 2)
    hh = headers_for(_make_head(db, head))
    head.email, member.head_id = "head@sabin.test", head.id  # the address on the employee's own record is used
    db.flush()
    lv = _leave(client, as_hr, member, _days(60), _days(61))
    assert _queued(db) == [("leave_step", "hod", "head@sabin.test")]
    assert client.post(f"{API}/self/team/leaves/{lv['id']}/approve", json={}, headers=hh).status_code == 200
    assert [x[1] for x in _queued(db)] == ["hr", "finance"]
    # recorded by the head: their approval is in it, so it goes straight on
    body = {"employeeId": member.id, "leaveType": "annual", "startDate": _days(80), "endDate": _days(81)}
    r = client.post(f"{API}/self/team/leaves", json=body | {"contactHome": "+91 1"}, headers=hh)
    assert r.status_code == 201, r.text
    assert [x[1] for x in _queued(db)] == ["hr", "finance"]


def test_head_goes_on_leave_after_being_asked(client: TestClient, db: Session, people, as_hr) -> None:
    head, member = _free_employees(db, 2)
    _make_head(db, head)
    member.head_id = head.id
    db.flush()
    lv = _leave(client, as_hr, member, _days(60), _days(61))
    assert _queued(db) == [("leave_step", "hod", "")]  # no email anywhere: kept as a record
    notify.head_went_away(db)
    assert _queued(db) == []
    annual = db.scalar(select(LeaveType.id).where(LeaveType.code == "annual"))
    db.add(
        LeaveRequest(
            employee_id=head.id, leave_type_id=annual, start_date=clock.today(), end_date=clock.today(), days=1,
            status="approved",
        )
    )  # fmt: skip
    db.flush()
    notify.head_went_away(db)
    texts = [m.text for m in db.scalars(select(EmailQueue).where(EmailQueue.leave_id == lv["id"])) if m.text]
    assert len(texts) == 2 and all("head of department is on leave" in t for t in texts)
    assert [x[1] for x in _queued(db)] == ["hr", "finance"]
    notify.head_went_away(db)
    assert _queued(db) == []  # told once


def test_changed_dates_and_rejection(client: TestClient, db: Session, people, as_hr, as_finance) -> None:
    (e,) = _free_employees(db, 1)
    lv = _leave(client, as_hr, e, _days(60), _days(64))
    _queued(db)
    r = client.patch(f"{API}/leaves/{lv['id']}", json={"reason": "wedding trip"}, headers=as_hr)
    assert r.status_code == 200 and _queued(db) == []
    r = client.patch(f"{API}/leaves/{lv['id']}", json={"endDate": _days(70)}, headers=as_hr)
    assert r.status_code == 200
    m = db.scalar(select(EmailQueue).order_by(EmailQueue.id.desc()))
    assert m is not None and "was changed" in m.text and "wedding trip" not in m.text + m.html
    assert [x[1] for x in _queued(db)] == ["hr", "finance"]
    r = client.post(f"{API}/leaves/{lv['id']}/reject", json={"step": "finance", "note": "no"}, headers=as_finance)
    assert r.status_code == 200 and _queued(db) == []


def test_manager_of_the_division(client: TestClient, db: Session, people, as_hr, as_finance) -> None:
    """Plastic goes to Plastic's manager only; Trading, with no manager of its own, to those who see everything."""
    a, b, boss = _free_employees(db, 3)
    a.division, b.division = "PLASTIC", "TRADING"
    owner = people["manager"]
    username = _make_head(db, boss)
    plastic = db.scalar(select(User).where(User.username == username))
    assert plastic is not None
    plastic.role = owner.role
    plastic.leave_approval, plastic.divisions, plastic.email = "manager", ["PLASTIC"], "plastic@sabin.test"
    db.flush()

    def last(e: Employee, start: int) -> list[str]:
        lv = _leave(client, as_hr, e, _days(start), _days(start + 1))
        _approve(client, as_hr, lv, "hr", **HR_OK)
        _approve(client, as_finance, lv, "finance", **FIN_OK)
        return [to for _, step, to in _queued(db) if step == "manager"]

    assert last(a, 60) == ["plastic@sabin.test"]
    assert last(b, 60) == ["manager@sabin.test"]
    boss.division = "PLASTIC"  # nobody approves their own leave
    assert last(boss, 60) == ["manager@sabin.test"]
    plastic.email = None
    db.flush()
    assert last(a, 70) == ["manager@sabin.test"]


def test_queue_sends_retries_and_gives_up(db: Session, sent) -> None:
    mail = Email("Hello", "<p>Hi</p>", "Hi")
    assert outbox.queue(db, "a@sabin.test", mail, "weekly", once="k") is True
    assert outbox.queue(db, "a@sabin.test", mail, "weekly", once="k") is False
    assert outbox.send_due(db, pause=0) == 1 and outbox.send_due(db, pause=0) == 0
    assert [(to, m.subject, m.html) for to, m in sent] == [("a@sabin.test", "Hello", "<p>Hi</p>")]
    m = db.scalar(select(EmailQueue))
    assert m is not None and m.status == "sent" and m.html == "" and m.sent_at is not None

    def refuse(to: str, mail: Email) -> None:
        raise mailer.MailError("The email service refused it: no")

    mailer.set_sender(refuse)
    outbox.queue(db, "b@sabin.test", mail, "weekly")
    b = db.scalar(select(EmailQueue).where(EmailQueue.to_address == "b@sabin.test"))
    assert b is not None
    for n in range(1, len(outbox.RETRY_MINUTES) + 2):
        assert outbox.send_due(db, pause=0) == 0
        assert b.attempts == n and outbox.send_due(db, pause=0) == 0 and b.attempts == n  # waits before the next
        b.next_try_at = clock.now_utc()
        db.flush()
    assert b.status == "failed" and "refused" in b.last_error and b.html == ""


def test_weekly_when() -> None:
    monday = MONDAY_8.date()
    assert notify.weekly_due(MONDAY_8 - timedelta(minutes=1)) is None
    assert notify.weekly_due(MONDAY_8) == monday
    assert notify.weekly_due(MONDAY_8 + timedelta(hours=39)) == monday  # Tuesday 11 PM
    assert notify.weekly_due(MONDAY_8 + timedelta(hours=40)) is None
    assert notify.weekly_due(MONDAY_8 + timedelta(days=7)) == monday + timedelta(days=7)


def test_weekly_email(client: TestClient, db: Session, people, sent, as_hr_manager) -> None:
    hr2 = db.scalar(select(User).where(User.username == "hr2"))
    assert hr2 is not None and db.scalar(select(Role.key).where(Role.id == hr2.role_id)) == "hr_manager"
    hr2.email, hr2.is_active = "hrm@sabin.test", True
    t = clock.today()
    db.execute(update(EmployeeDocument).values(expiry_date=t + timedelta(days=900)))
    v = VisitVisa(code="SPV901", full_name="Visit Person", stage="open", visa_expiry_date=t + timedelta(days=31))
    db.add(v)
    db.flush()
    db.expire_all()
    assert notify.queue_weekly(db, MONDAY_8) == 0  # nothing to say: no email
    e = db.scalar(select(Employee).where(Employee.status == "active", Employee.documents.any(doc_type="passport")))
    assert e is not None
    next(d for d in e.documents if d.doc_type == "passport").expiry_date = t - timedelta(days=5)
    v.visa_expiry_date = t + timedelta(days=30)
    db.flush()
    assert notify.queue_weekly(db, MONDAY_8) == 2 and notify.queue_weekly(db, MONDAY_8) == 0
    assert outbox.send_due(db, pause=0) == 2
    assert sorted(to for to, _ in sent) == ["hr1@sabin.test", "hrm@sabin.test"]  # not Finance or the Manager
    text = sent[0][1].text
    assert e.full_name in text and "Expired 5 days ago" in text and v.full_name in text and "30 days left" in text
    assert "ID cards" not in text and "Passports (1, 1 expired)" in text and "Visit visas (1, 0 expired)" in text
    assert "See all" not in text  # five or fewer are all in the email
    # next week again, still while the E-Visa is in process, and no more once an employee
    v.stage = "e_visa"
    db.flush()
    week2 = MONDAY_8 + timedelta(days=7)
    assert notify.queue_weekly(db, week2) == 2
    mail = notify.weekly_email(db, hr2)
    assert mail is not None and "E-Visa in process" in mail.text
    v.stage = "cancelled"
    e.division, hr2.divisions = "PLASTIC", ["PLASTIC"]
    db.flush()
    mail = notify.weekly_email(db, hr2)
    assert mail is not None and v.full_name not in mail.text


def test_live_database_is_left_alone_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    s = get_settings()
    monkeypatch.setattr(s, "send_automatic_emails", True)
    monkeypatch.setattr(s, "resend_api_key", "")
    assert mail_worker.allowed() is True  # this computer's own database
    monkeypatch.setattr(s, "database_url", "postgresql+psycopg://u:p@db.railway.internal:5432/railway")
    assert mail_worker.allowed() is False
    monkeypatch.setattr(s, "resend_api_key", "re_x")
    assert mail_worker.allowed() is True
    monkeypatch.setattr(s, "send_automatic_emails", False)
    assert mail_worker.allowed() is False


def test_weekly_shows_five_and_a_link(client: TestClient, db: Session, people, as_hr) -> None:
    """S, 2026-12-24: more than five in a section -> five and a link, which opens exactly those people."""
    t = clock.today()
    db.execute(update(EmployeeDocument).values(expiry_date=t + timedelta(days=900)))
    for i in range(6):
        db.add(VisitVisa(code=f"SPV95{i}", full_name=f"PERSON {i}", visa_expiry_date=t + timedelta(days=i + 20)))
    db.add(VisitVisa(code="SPV960", full_name="PERSON LATER", visa_expiry_date=t + timedelta(days=31)))
    db.flush()
    db.expire_all()
    mail = notify.weekly_email(db, people["hr1"])
    assert mail is not None and "See all 6 visit visas" in mail.html and "/visit-visas?ending=soon" in mail.text
    assert "Person 4" in mail.text and "Person 5" not in mail.text + mail.html
    rows = client.get(f"{API}/visit-visas?stage=all", headers=as_hr).json()
    assert {r["code"] for r in rows if r["endingSoon"]} == {f"SPV95{i}" for i in range(6)}


def test_long_times_are_rolled_up() -> None:
    t = clock.today()
    said = {n: notify._left(t + timedelta(days=n)) for n in (-2511, -233, -59, -1, 0, 1, 90)}
    assert list(said.values()) == [
        "Expired 6 years ago", "Expired 7 months ago", "Expired 59 days ago", "Expired 1 day ago", "Expires today",
        "1 day left", "90 days left",
    ]  # fmt: skip


def test_approver_sees_who_has_approved(client: TestClient, db: Session, people, as_hr, as_finance) -> None:
    (e,) = _free_employees(db, 1)
    lv = _leave(client, as_hr, e, _days(60), _days(60))
    _approve(client, as_hr, lv, "hr", **HR_OK)
    _approve(client, as_finance, lv, "finance", **FIN_OK)
    m = db.scalar(select(EmailQueue).where(EmailQueue.step == "manager"))
    assert m is not None and "- HR: Approved" in m.text and "- Manager: Waiting for you" in m.text
    assert "Head of department" not in m.text and "(1 day)" in m.text


def test_the_first_weekly_email_does_not_wait_for_monday(client: TestClient, db: Session, people) -> None:
    """S, 2026-12-24: the first list goes out when it goes live, whatever the day; after that only on Mondays."""
    db.add(VisitVisa(code="SPV970", full_name="Person", visa_expiry_date=clock.today() + timedelta(days=30)))
    db.flush()
    assert notify.weekly_due(MONDAY_8 - timedelta(minutes=1), first=True) is None  # due a minute later
    thursday = MONDAY_8 - timedelta(days=4, hours=-2)
    assert notify.queue_weekly(db, thursday) == 1
    assert notify.queue_weekly(db, thursday) == 0 and notify.queue_weekly(db, thursday + timedelta(days=2)) == 0
    assert notify.queue_weekly(db, MONDAY_8) == 1 and notify.queue_weekly(db, MONDAY_8 + timedelta(days=3)) == 0
