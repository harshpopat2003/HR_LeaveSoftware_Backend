"""Head of department and days taken from HR's dates (S, 2026-12-12)."""

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.models import Employee, LeaveRequest, LeaveType, Role, User
from app.seed import seed_employee_login, seed_head

API = "/api/v1"
HR_OK = {"ticketProvided": False}
FIN_OK = {"liabilitiesOutstanding": False}


def _free_employees(db: Session, n: int) -> list[Employee]:
    """Active employees with no leave from two months ago on, so new leaves do not overlap."""
    busy = select(LeaveRequest.employee_id).where(
        (LeaveRequest.end_date.is_(None)) | (LeaveRequest.end_date >= clock.today() - timedelta(days=60))
    )
    rows = db.scalars(
        select(Employee).where(Employee.status == "active", Employee.id.not_in(busy)).order_by(Employee.id).limit(n)
    ).all()
    assert len(rows) == n
    return list(rows)


def _make_head(db: Session, e: Employee) -> str:
    username, _ = seed_employee_login(db, e.emp_no, "Secret-123")
    u = db.scalar(select(User).where(User.username == username))
    role = db.scalar(select(Role).where(Role.key == "head_of_department"))
    assert u is not None and role is not None
    u.role_id = role.id
    db.flush()
    db.expire(u)
    return username


def _leave(client: TestClient, h: dict[str, str], e: Employee, start: str, end: str) -> dict:
    body = {"employeeId": e.id, "leaveType": "annual", "startDate": start, "endDate": end}
    r = client.post(f"{API}/leaves", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["leave"]


def test_head_of_department_approves_first(client: TestClient, db: Session, as_hr, headers_for) -> None:  # type: ignore[no-untyped-def]
    head, member, other = _free_employees(db, 3)
    hu = _make_head(db, head)
    hh = headers_for(hu)
    # HR assigns the team; the head cannot head themselves
    heads = client.get(f"{API}/heads", headers=as_hr).json()
    assert [x["head"]["empNo"] for x in heads] == [head.emp_no] and heads[0]["team"] == []
    bad = client.put(f"{API}/heads/{head.id}/team", json={"employeeIds": [head.id]}, headers=as_hr)
    assert bad.status_code == 422
    r = client.put(f"{API}/heads/{head.id}/team", json={"employeeIds": [member.id]}, headers=as_hr)
    assert r.status_code == 200 and [x["empNo"] for x in r.json()["team"]] == [member.emp_no]
    assert client.put(f"{API}/heads/{member.id}/team", json={"employeeIds": []}, headers=as_hr).status_code == 404
    assert client.get(f"{API}/heads", headers=hh).status_code == 403
    # a leave HR records waits for the head of department first
    t = clock.today()
    lv = _leave(client, as_hr, member, (t + timedelta(days=30)).isoformat(), (t + timedelta(days=34)).isoformat())
    assert [x["step"] for x in lv["approvals"]] == ["hod", "hr", "finance", "manager"]
    url = f"{API}/leaves/{lv['id']}"
    early = client.post(f"{url}/approve", json={"step": "hr", **HR_OK}, headers=as_hr)
    assert early.status_code == 409 and "Head of department" in early.json()["error"]["message"]
    team = client.get(f"{API}/self/team", headers=hh).json()
    assert [x["id"] for x in team["waiting"]] == [lv["id"]] and team["members"][0]["person"]["empNo"] == member.emp_no
    assert "iban" not in str(team).lower()
    ok = client.post(f"{API}/self/team/leaves/{lv['id']}/approve", json={"note": "Fine"}, headers=hh)
    assert ok.status_code == 200 and ok.json()["approvals"][0]["status"] == "approved"
    assert client.post(f"{url}/approve", json={"step": "manager"}, headers=headers_for("manager")).status_code == 409
    assert client.post(f"{url}/approve", json={"step": "hr", **HR_OK}, headers=as_hr).status_code == 200
    assert (
        client.post(f"{url}/approve", json={"step": "finance", **FIN_OK}, headers=headers_for("finance1")).json()[
            "status"
        ]
        == "pending"
    )
    done = client.post(f"{url}/approve", json={"step": "manager"}, headers=headers_for("manager")).json()
    assert done["status"] == "approved"
    # someone outside the team stays hidden from the head
    lv2 = _leave(client, as_hr, other, (t + timedelta(days=40)).isoformat(), (t + timedelta(days=41)).isoformat())
    assert [x["step"] for x in lv2["approvals"]] == ["hr", "finance", "manager"]  # no head of department
    assert client.post(f"{API}/self/team/leaves/{lv2['id']}/approve", json={}, headers=hh).status_code == 404
    assert client.get(f"{API}/self/team/{other.id}/form", headers=hh).status_code == 404


def test_head_records_leave_approved_by_them(client: TestClient, db: Session, as_hr, headers_for) -> None:  # type: ignore[no-untyped-def]
    head, member = _free_employees(db, 2)
    hh = headers_for(_make_head(db, head))
    client.put(f"{API}/heads/{head.id}/team", json={"employeeIds": [member.id]}, headers=as_hr)
    form = client.get(f"{API}/self/team/{member.id}/form", headers=hh).json()
    assert form["person"]["empNo"] == member.emp_no and form["balances"] and form["leaveTypes"]
    t = clock.today()
    body = {
        "employeeId": member.id, "leaveType": "annual", "startDate": (t + timedelta(days=20)).isoformat(),
        "endDate": (t + timedelta(days=22)).isoformat(), "contactHome": "+91 1",
    }  # fmt: skip
    assert client.post(f"{API}/self/team/leaves/preview", json=body, headers=hh).json()["days"] == 3
    r = client.post(f"{API}/self/team/leaves", json=body, headers=hh)
    assert r.status_code == 201, r.text
    steps = {x["step"]: x["status"] for x in r.json()["leave"]["approvals"]}
    assert steps == {"hod": "approved", "hr": "waiting", "finance": "waiting", "manager": "waiting"}
    assert client.post(f"{API}/self/team/leaves", json=body | {"employeeId": head.id}, headers=hh).status_code == 404


def test_head_on_leave_is_skipped(client: TestClient, db: Session, as_hr, headers_for) -> None:  # type: ignore[no-untyped-def]
    head, member = _free_employees(db, 2)
    hh = headers_for(_make_head(db, head))
    client.put(f"{API}/heads/{head.id}/team", json={"employeeIds": [member.id]}, headers=as_hr)
    t = clock.today()
    annual = db.scalar(select(LeaveType.id).where(LeaveType.code == "annual"))
    db.add(
        LeaveRequest(
            employee_id=head.id, leave_type_id=annual, start_date=t - timedelta(days=2),
            end_date=t + timedelta(days=5), days=8, status="approved",
        )
    )  # fmt: skip
    db.flush()
    lv = _leave(client, as_hr, member, (t + timedelta(days=30)).isoformat(), (t + timedelta(days=31)).isoformat())
    assert lv["approvals"][0]["note"] == "Head of department on leave"
    assert client.get(f"{API}/self/team", headers=hh).json()["waiting"] == []
    url = f"{API}/leaves/{lv['id']}"
    r = client.post(f"{url}/approve", json={"step": "hr", **HR_OK}, headers=as_hr).json()
    assert r["approvals"][0]["status"] == "skipped"
    client.post(f"{url}/approve", json={"step": "finance", **FIN_OK}, headers=headers_for("finance1"))
    done = client.post(f"{url}/approve", json={"step": "manager"}, headers=headers_for("manager")).json()
    assert done["status"] == "approved"


def test_days_taken_follow_hr_dates(client: TestClient, db: Session, as_admin, as_hr) -> None:  # type: ignore[no-untyped-def]
    """S: HR's last working date and date of rejoining are the source of truth once the person is back."""
    (e,) = _free_employees(db, 1)
    t = clock.today()
    start, end = t - timedelta(days=20), t - timedelta(days=11)  # 10 days asked for
    lv = _leave(client, as_hr, e, start.isoformat(), end.isoformat())
    assert lv["days"] == 10 and lv["takenTo"] == end.isoformat() and lv["rejoined"] is False
    r = client.post(
        f"{API}/leaves/{lv['id']}/approve", json={"ticketProvided": False, "liabilitiesOutstanding": False},
        headers=as_admin,
    ).json()  # fmt: skip
    assert r["status"] == "approved"
    before = next(b for b in client.get(f"{API}/employees/{e.id}/balances", headers=as_hr).json())
    # came back 3 days late: last worked the day before the leave, rejoined 4 days after the asked "To"
    body = {
        "lastWorkingDate": (start - timedelta(days=1)).isoformat(),
        "rejoiningDate": (end + timedelta(days=4)).isoformat(),
    }
    r = client.patch(f"{API}/leaves/{lv['id']}/parts/hr", json=body, headers=as_hr)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["days"] == 13 and out["rejoined"] is True
    assert out["takenFrom"] == start.isoformat() and out["takenTo"] == (end + timedelta(days=3)).isoformat()
    after = next(b for b in client.get(f"{API}/employees/{e.id}/balances", headers=as_hr).json())
    if before["periodStart"] <= start.isoformat():
        assert after["used"] - before["used"] == 3


def test_head_login_needs_an_employee(client: TestClient, db: Session, as_admin) -> None:  # type: ignore[no-untyped-def]
    role = db.scalar(select(Role.id).where(Role.key == "head_of_department"))
    body = {"username": "hod9", "fullName": "Head", "password": "Secret-123456", "roleId": role}
    r = client.post(f"{API}/users", json=body, headers=as_admin)
    assert r.status_code == 422 and r.json()["error"]["details"]["field"] == "employeeId"
    (e,) = _free_employees(db, 1)
    r = client.post(f"{API}/users", json=body | {"employeeId": e.id, "leaveApproval": "hr"}, headers=as_admin)
    assert r.status_code == 422 and r.json()["error"]["details"]["field"] == "leaveApproval"
    r = client.post(f"{API}/users", json=body | {"employeeId": e.id}, headers=as_admin)
    assert r.status_code == 201, r.text


def test_seed_head_login_and_team(db: Session) -> None:
    head, member = _free_employees(db, 2)
    out = seed_head(db, head.emp_no, (member.emp_no, "SPX999"), "Secret-123")
    assert out["username"] == head.emp_no.lower() and out["password"] == "Secret-123"
    assert out["team"] == [member.emp_no] and out["missing"] == ["SPX999"]
    u = db.scalar(select(User).where(User.username == out["username"]))
    assert u is not None and u.role.key == "head_of_department" and u.employee_id == head.id
    db.refresh(member)
    assert member.head_id == head.id
    assert seed_head(db, head.emp_no, (member.emp_no,))["password"] is None  # once


def test_branch_head_in_ksa_then_uae_departments(client: TestClient, db: Session, as_hr, headers_for) -> None:  # type: ignore[no-untyped-def]
    """S, 2026-12-22: KSA / Qatar leaves go to a head of department in the branch first, then HR, Finance and the
    Manager in the UAE."""
    head, member = _free_employees(db, 2)
    head.country = member.country = "KSA"
    db.flush()
    hh = headers_for(_make_head(db, head))
    assert (
        client.put(f"{API}/heads/{head.id}/team", json={"employeeIds": [member.id]}, headers=as_hr).status_code == 200
    )
    t = clock.today()
    lv = _leave(client, as_hr, member, (t + timedelta(days=50)).isoformat(), (t + timedelta(days=52)).isoformat())
    assert [x["step"] for x in lv["approvals"]] == ["hod", "hr", "finance", "manager"]
    ok = client.post(f"{API}/self/team/leaves/{lv['id']}/approve", json={}, headers=hh)
    assert ok.status_code == 200 and ok.json()["approvals"][0]["status"] == "approved"
