"""Head of department and days taken from HR's dates (S, 2026-12-12)."""

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import clock
from app.models import Employee, LeaveRequest, LeaveType, Role, User
from app.seed import seed_employee_login, seed_head
from tests.conftest import LEAVE_FORM, answered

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
    body = {"employeeId": e.id, **LEAVE_FORM, "leaveType": "annual", "startDate": start, "endDate": end}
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
    # the head's note is there for HR, Finance and the Manager, not for the employee (S, 2026-12-26)
    mine = headers_for(seed_employee_login(db, member.emp_no, "Secret-123")[0])
    for who in (as_hr, headers_for("finance1"), headers_for("manager")):
        assert client.get(url, headers=who).json()["approvals"][0]["note"] == "Fine"
    own = next(x for x in client.get(f"{API}/self/overview", headers=mine).json()["leaves"] if x["id"] == lv["id"])
    assert own["approvals"][0]["status"] == "approved" and own["approvals"][0]["note"] == ""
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
        "employeeId": member.id, **LEAVE_FORM, "leaveType": "annual", "startDate": (t + timedelta(days=20)).isoformat(),
        "endDate": (t + timedelta(days=22)).isoformat(), "contactHome": "+91 1",
    }  # fmt: skip
    assert client.post(f"{API}/self/team/leaves/preview", json=body, headers=hh).json()["days"] == 3
    r = client.post(f"{API}/self/team/leaves", json=body, headers=hh)
    assert r.status_code == 201, r.text
    steps = {x["step"]: x["status"] for x in r.json()["leave"]["approvals"]}
    assert steps == {"hod": "approved", "hr": "waiting", "finance": "waiting", "manager": "waiting"}
    assert client.post(f"{API}/self/team/leaves", json=body | {"employeeId": head.id}, headers=hh).status_code == 404


def test_head_sees_the_last_leave(client: TestClient, db: Session, headers_for) -> None:  # type: ignore[no-untyped-def]
    """S, 2026-12-25: while recording a leave, when the person joined and their last leave with its days."""
    head, member = _free_employees(db, 2)
    h = headers_for(_make_head(db, head))
    member.heads = [head]
    _away(db, member, -9, -5)
    db.flush()
    form = client.get(f"{API}/self/team/{member.id}/form", headers=h).json()
    assert form["joiningDate"] == member.joining_date.isoformat()
    last = form["lastLeave"]
    assert (last["startDate"], last["endDate"], last["days"]) == (_in(-9), _in(-5), 5)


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
    assert member.heads == [head]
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


def _away(db: Session, e: Employee, first: int, last: int) -> None:
    annual = db.scalar(select(LeaveType.id).where(LeaveType.code == "annual"))
    t = clock.today()
    db.add(
        LeaveRequest(
            employee_id=e.id, leave_type_id=annual, start_date=t + timedelta(days=first),
            end_date=t + timedelta(days=last), days=last - first + 1, status="approved",
        )
    )  # fmt: skip
    db.flush()


def _in(days: int) -> str:
    return (clock.today() + timedelta(days=days)).isoformat()


def _hods(lv: dict) -> dict[str, str]:
    return {x["person"]: x["status"] for x in lv["approvals"] if x["step"] == "hod"}


def test_every_head_approves_before_hr(client: TestClient, db: Session, as_hr, headers_for) -> None:  # type: ignore[no-untyped-def]
    """S, 2026-12-24: with two, three or more heads, all of them approve; then HR and Finance, then the Manager."""
    a, b, c, member = _free_employees(db, 4)
    heads = [(h, headers_for(_make_head(db, h))) for h in (a, b, c)]
    for h, _ in heads:
        r = client.put(f"{API}/heads/{h.id}/team", json={"employeeIds": [member.id]}, headers=as_hr)
        assert r.status_code == 200
    db.expire_all()
    assert {h.id for h in member.heads} == {a.id, b.id, c.id}  # adding one keeps the others
    lv = _leave(client, as_hr, member, _in(30), _in(34))
    assert _hods(lv) == {h.full_name: "waiting" for h in (a, b, c)}
    url = f"{API}/leaves/{lv['id']}"
    for n, (h, hh) in enumerate(heads):
        early = client.post(f"{url}/approve", json={"step": "hr", **HR_OK}, headers=as_hr)
        assert early.status_code == 409 and "Head of department" in early.json()["error"]["message"]
        assert [x["id"] for x in client.get(f"{API}/self/team", headers=hh).json()["waiting"]] == [lv["id"]]
        r = client.post(f"{API}/self/team/leaves/{lv['id']}/approve", json={}, headers=hh)
        assert r.status_code == 200, r.text
        assert list(_hods(r.json()).values()).count("approved") == n + 1 and _hods(r.json())[h.full_name] == "approved"
        assert client.get(f"{API}/self/team", headers=hh).json()["waiting"] == []
        assert client.post(f"{API}/self/team/leaves/{lv['id']}/approve", json={}, headers=hh).status_code == 409
    assert client.post(f"{url}/approve", json={"step": "hr", **HR_OK}, headers=as_hr).status_code == 200
    # HR has decided: a change of heads no longer takes the leave back to them
    client.put(f"{API}/heads/{a.id}/team", json={"employeeIds": []}, headers=as_hr)
    client.put(f"{API}/heads/{a.id}/team", json={"employeeIds": [member.id]}, headers=as_hr)
    r = client.post(f"{url}/approve", json={"step": "finance", **FIN_OK}, headers=headers_for("finance1"))
    assert r.status_code == 200
    done = client.post(f"{url}/approve", json={"step": "manager"}, headers=headers_for("manager")).json()
    assert done["status"] == "approved" and list(_hods(done).values()) == ["approved"] * 3


def test_one_head_rejects(client: TestClient, db: Session, as_hr, headers_for) -> None:  # type: ignore[no-untyped-def]
    a, b, member = _free_employees(db, 3)
    ha, hb = headers_for(_make_head(db, a)), headers_for(_make_head(db, b))
    member.heads = [a, b]
    db.flush()
    lv = _leave(client, as_hr, member, _in(30), _in(34))
    assert client.post(f"{API}/self/team/leaves/{lv['id']}/approve", json={}, headers=ha).status_code == 200
    r = client.post(f"{API}/self/team/leaves/{lv['id']}/reject", json={"note": "Busy week"}, headers=hb)
    assert r.status_code == 200 and r.json()["status"] == "rejected"


def test_head_records_and_the_other_head_approves(client: TestClient, db: Session, as_hr, headers_for) -> None:  # type: ignore[no-untyped-def]
    a, b, member = _free_employees(db, 3)
    ha, hb = headers_for(_make_head(db, a)), headers_for(_make_head(db, b))
    member.heads = [a, b]
    db.flush()
    body = {
        "employeeId": member.id, **LEAVE_FORM,
            "leaveType": "annual", "startDate": _in(20), "endDate": _in(22), "contactHome": "1",
    }  # fmt: skip
    r = client.post(f"{API}/self/team/leaves", json=body, headers=ha)
    assert r.status_code == 201, r.text
    lv = r.json()["leave"]
    assert _hods(lv) == {a.full_name: "approved", b.full_name: "waiting"}
    url = f"{API}/leaves/{lv['id']}/approve"
    assert client.post(url, json={"step": "hr", **HR_OK}, headers=as_hr).status_code == 409
    assert client.post(f"{API}/self/team/leaves/{lv['id']}/approve", json={}, headers=hb).status_code == 200
    assert client.post(url, json={"step": "hr", **HR_OK}, headers=as_hr).status_code == 200
    # the other head is on leave that day: straight to HR. A head who is on leave can still record one
    _away(db, b, -1, 1)
    answered(db, lv["id"])
    lv = client.post(f"{API}/self/team/leaves", json=body | {"startDate": _in(40), "endDate": _in(41)}, headers=ha)
    assert _hods(lv.json()["leave"]) == {a.full_name: "approved", b.full_name: "skipped"}
    answered(db, lv.json()["leave"]["id"])
    lv = client.post(f"{API}/self/team/leaves", json=body | {"startDate": _in(50), "endDate": _in(51)}, headers=hb)
    assert _hods(lv.json()["leave"]) == {a.full_name: "waiting", b.full_name: "approved"}


def test_head_on_leave_is_looked_at_on_the_day_of_the_request(  # type: ignore[no-untyped-def]
    client: TestClient, db: Session, as_hr, headers_for
) -> None:
    a, b, member = _free_employees(db, 3)
    ha, hb = headers_for(_make_head(db, a)), headers_for(_make_head(db, b))
    member.heads = [a, b]
    _away(db, a, -2, 3)  # away today
    _away(db, b, 5, 60)  # away on the days of the leave, but not today
    lv = _leave(client, as_hr, member, _in(30), _in(31))
    assert _hods(lv) == {a.full_name: "skipped", b.full_name: "waiting"}
    assert client.get(f"{API}/self/team", headers=ha).json()["waiting"] == []
    # later a is back and b is on leave: nothing changes for this request
    for x in db.scalars(select(LeaveRequest).where(LeaveRequest.employee_id.in_([a.id, b.id]))):
        x.status = "cancelled"
    _away(db, b, -1, 1)
    lv = client.get(f"{API}/leaves/{lv['id']}", headers=as_hr).json()
    assert _hods(lv) == {a.full_name: "skipped", b.full_name: "waiting"}
    # new dates are a new request: looked at again on the day of the change
    r = client.patch(f"{API}/leaves/{lv['id']}", json={"endDate": _in(33)}, headers=as_hr)
    assert r.status_code == 200, r.text
    assert _hods(r.json()["leave"]) == {a.full_name: "waiting", b.full_name: "skipped"}
    assert client.post(f"{API}/self/team/leaves/{lv['id']}/approve", json={}, headers=hb).status_code == 409


def test_administrator_and_a_switched_off_login(client: TestClient, db: Session, as_hr, as_admin, headers_for) -> None:  # type: ignore[no-untyped-def]
    a, b, member = _free_employees(db, 3)
    name = _make_head(db, a)
    _make_head(db, b)
    member.heads = [a, b]
    db.flush()
    lv = _leave(client, as_hr, member, _in(30), _in(31))
    r = client.post(f"{API}/leaves/{lv['id']}/approve", json={"step": "hod"}, headers=as_admin)  # for both heads
    assert r.status_code == 200 and list(_hods(r.json()).values()) == ["approved", "approved"]
    assert r.json()["status"] == "pending"
    u = db.scalar(select(User).where(User.username == name))
    assert u is not None
    u.is_active = False
    answered(db, lv["id"])
    lv = _leave(client, as_hr, member, _in(40), _in(41))
    assert _hods(lv) == {b.full_name: "waiting"}  # a head who cannot sign in is not waited for


def test_who_has_no_head_of_department(client: TestClient, db: Session, as_hr, as_manager, headers_for) -> None:  # type: ignore[no-untyped-def]
    """S, 2026-12-25: the SPE and SPW under no head, by division; SPP and people who left are not on it."""
    head, a, b, c, spp, left = _free_employees(db, 6)
    db.execute(update(Employee).values(status="inactive"))
    for e, cat, div in ((head, "A", "TRADING"), (a, "A", "PLASTIC"), (b, "B", "PLASTIC"), (c, "B", ""), (spp, "C", "")):
        e.category, e.division, e.status = cat, div, "active"
    left.category, left.status, left.leaving_date = "B", "left", clock.today()
    db.flush()
    username = _make_head(db, head)
    b.heads = [head]
    db.flush()

    def get(h: dict[str, str], **q: str) -> dict:
        r = client.get(f"{API}/heads/missing", params=q, headers=h)
        assert r.status_code == 200, r.text
        return {d["division"]: [(x["empNo"], x["note"]) for x in d["people"]] for d in r.json()["divisions"]}

    is_head = "Is a head of department"
    assert get(as_hr) == {"PLASTIC": [(a.emp_no, "")], "TRADING": [(head.emp_no, is_head)], "": [(c.emp_no, "")]}
    assert list(get(as_hr))[-1] == ""  # no division: at the end
    assert get(as_hr, division="plastic") == {"PLASTIC": [(a.emp_no, "")]}
    assert get(as_hr, country="QATAR") == {}
    r = client.get(f"{API}/heads/missing", headers=as_hr).json()
    assert (r["executives"], r["workers"]) == (2, 1)
    # a head whose login is switched off cannot approve: their people are on the list, and it says why
    u = db.scalars(select(User).where(User.username == username)).one()
    u.is_active = False
    db.flush()
    note = f"Under {head.full_name}, who cannot approve: no active Head of department login"
    assert (b.emp_no, note) in get(as_hr)["PLASTIC"]
    # a manager limited to a division sees that division only
    db.execute(update(User).where(User.username == "manager").values(divisions=["TRADING"]))
    db.expire_all()
    assert list(get(as_manager)) == ["TRADING"]
    own, _ = seed_employee_login(db, a.emp_no, "Secret-123")
    assert client.get(f"{API}/heads/missing", headers=headers_for(own)).status_code == 403


def test_one_waiting_leave_and_days_left(client: TestClient, db: Session, as_hr, headers_for) -> None:  # type: ignore[no-untyped-def]
    """S, 2026-12-25: no new leave while one waits (employee, head of department and HR), sick and emergency leave
    excepted. Annual leave without enough days left: refused for the employee and the head, a warning for HR."""
    head, member = _free_employees(db, 2)
    hh = headers_for(_make_head(db, head))
    username, _ = seed_employee_login(db, member.emp_no, "Secret-123")
    hm = headers_for(username)
    member.heads = [head]
    db.execute(update(LeaveRequest).where(LeaveRequest.employee_id == member.id).values(status="cancelled"))
    db.commit()
    form = {**LEAVE_FORM, "contactHome": "1", "leaveType": "annual"}
    ways = (
        (f"{API}/self/leaves", form, hm),
        (f"{API}/self/team/leaves", form | {"employeeId": member.id}, hh),
        (f"{API}/leaves", form | {"employeeId": member.id}, as_hr),
    )

    def dates(first: int, last: int, kind: str = "annual") -> dict[str, str]:
        return {"startDate": _in(first), "endDate": _in(last), "leaveType": kind}

    # more days than anyone has
    for url, body, h in ways:
        long = body | dates(50, 180)
        pre = client.post(f"{url}/preview", json=long, headers=h).json()
        r = client.post(url, json=long, headers=h)
        if h is as_hr:
            assert pre["ok"] and "are left for" in pre["warnings"][0]
            assert r.status_code == 201 and r.json()["warnings"] == pre["warnings"]
            waiting = r.json()["leave"]
        else:
            assert not pre["ok"] and "ask HR" in pre["errors"][0]
            assert r.status_code == 422 and "are left for" in r.json()["error"]["message"]
    # that leave waits now
    for n, (url, body, h) in enumerate(ways):
        for kind in ("annual", "other", "maternity"):
            later = body | dates(200, 201, kind)
            assert (
                "is still waiting for approval"
                in client.post(f"{url}/preview", json=later, headers=h).json()["errors"][0]
            )
            assert client.post(url, json=later, headers=h).status_code == 422
        r = client.post(url, json=body | dates(10 + n, 10 + n, "sick" if n else "emergency"), headers=h)
        assert r.status_code == 201, r.text
        extra = r.json()["leave"]["id"]
    # HR can change the waiting one, but not turn the sick leave into an annual leave meanwhile
    r = client.patch(f"{API}/leaves/{waiting['id']}", json={"endDate": _in(55)}, headers=as_hr)
    assert r.status_code == 200, r.text
    r = client.patch(f"{API}/leaves/{extra}", json={"leaveType": "annual"}, headers=as_hr)
    assert r.status_code == 422 and "is still waiting" in r.json()["error"]["message"]
    for x in db.scalars(select(LeaveRequest).where(LeaveRequest.employee_id == member.id)):
        x.status = "cancelled"
    db.commit()
    assert client.post(ways[0][0], json=form | dates(200, 201), headers=hm).status_code == 201


def test_who_signs_where_on_the_printed_form(client: TestClient, db: Session, as_hr, headers_for) -> None:  # type: ignore[no-untyped-def]
    """S, 2026-12-26: every approval is signed on the form with name and date. The Manager signs as DGM for PLASTIC
    and as GM for the other divisions."""
    head, plastic, trading = _free_employees(db, 3)
    plastic.division, trading.division = "PLASTIC", "TRADING"
    hh = headers_for(_make_head(db, head))
    client.put(f"{API}/heads/{head.id}/team", json={"employeeIds": [plastic.id, trading.id]}, headers=as_hr)
    t = clock.today()
    boxes = {}
    for e in (plastic, trading):
        lv = _leave(client, as_hr, e, (t + timedelta(days=30)).isoformat(), (t + timedelta(days=34)).isoformat())
        boxes[e.id] = [x["signBox"] for x in lv["approvals"]]
        assert all(x["signedOn"] is None and x["decidedBy"] is None for x in lv["approvals"])
    assert boxes[plastic.id] == ["department_head", "hr_manager", "finance", "dgm"]
    assert boxes[trading.id] == ["department_head", "hr_manager", "finance", "gm"]
    # the head signs one leave; the administrator signs the other in their place
    ids = {x["employeeId"]: x["id"] for x in client.get(f"{API}/leaves?status=pending", headers=as_hr).json()["items"]}
    assert client.post(f"{API}/self/team/leaves/{ids[plastic.id]}/approve", json={}, headers=hh).status_code == 200
    r = client.post(f"{API}/leaves/{ids[trading.id]}/approve", json={"step": "hod"}, headers=headers_for("admin"))
    assert r.status_code == 200, r.text
    own, stood_in = (client.get(f"{API}/leaves/{ids[e.id]}", headers=as_hr).json() for e in (plastic, trading))
    assert own["approvals"][0]["decidedBy"] and own["approvals"][0]["signedFor"] == ""
    assert own["approvals"][0]["signedOn"] is not None and own["approvals"][1]["signedOn"] is None
    assert stood_in["approvals"][0]["signedFor"] == head.full_name
