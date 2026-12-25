"""The HR manager approves a leave in the place of someone who is away (S, 2026-12-25)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import LeaveApproval, LeaveRequest, Role, User
from tests.test_heads import API, FIN_OK, HR_OK, _away, _free_employees, _in, _leave, _make_head


@pytest.fixture
def hr_manager(db: Session, as_hr: dict[str, str]) -> dict[str, str]:
    """The login hr1 as HR manager: approves leave as HR, like Thushara."""
    u = db.scalars(select(User).where(User.username == "hr1")).one()
    u.role_id = db.scalars(select(Role.id).where(Role.key == "hr_manager")).one()
    u.leave_approval = "hr"
    db.flush()
    db.expire(u)
    return as_hr


def _rows(lv: dict) -> list[tuple[str, str, bool]]:
    return [(x["person"] or x["step"], x["status"], x["inPlace"]) for x in lv["approvals"]]


def test_a_head_who_went_on_leave_later(client: TestClient, db: Session, hr_manager, headers_for) -> None:  # type: ignore[no-untyped-def]
    a, b, member = _free_employees(db, 3)
    _make_head(db, a)
    hb = headers_for(_make_head(db, b))
    member.heads = [a, b]
    db.flush()
    lv = _leave(client, hr_manager, member, _in(30), _in(31))
    _away(db, a, 0, 5)  # after the request: it still waits for them
    url = f"{API}/leaves/{lv['id']}"
    lv = client.get(url, headers=hr_manager).json()
    assert sorted(_rows(lv)[:2]) == sorted([(a.full_name, "waiting", True), (b.full_name, "waiting", True)])
    assert [x[2] for x in _rows(lv)[2:]] == [False, False, False]  # HR, Finance and the Manager come later
    assert lv["mySteps"] == []  # not counted as waiting for them
    r = client.post(f"{url}/approve", json={"step": "finance", **FIN_OK}, headers=hr_manager)
    assert r.status_code == 409  # the order stays
    r = client.post(f"{url}/approve", json={"step": "hod"}, headers=hr_manager)
    assert r.status_code == 422 and "Choose the head" in r.json()["error"]["message"]
    r = client.post(f"{url}/approve", json={"step": "hod", "headId": a.id}, headers=hr_manager).json()
    row = next(x for x in r["approvals"] if x["person"] == a.full_name)
    assert row["status"] == "approved" and row["note"] == f"In place of {a.full_name}."
    assert row["decidedBy"] and r["status"] == "pending"
    assert client.post(f"{url}/approve", json={"step": "hod", "headId": a.id}, headers=hr_manager).status_code == 422
    # the other head answers for themselves, then the HR manager still gives the HR approval
    assert client.post(f"{API}/self/team/leaves/{lv['id']}/approve", json={}, headers=hb).status_code == 200
    r = client.get(url, headers=hr_manager).json()
    assert r["mySteps"] == ["hr"]
    assert {x["step"]: x["inPlace"] for x in r["approvals"]} == {
        "hod": False, "hr": False, "finance": True, "manager": False
    }  # fmt: skip
    r = client.post(f"{url}/approve", json={"step": "hr", **HR_OK}, headers=hr_manager).json()
    assert next(x for x in r["approvals"] if x["step"] == "hr")["note"] == ""


def test_finance_and_the_manager_too(client: TestClient, db: Session, hr_manager) -> None:  # type: ignore[no-untyped-def]
    (member,) = _free_employees(db, 1)
    lv = _leave(client, hr_manager, member, _in(30), _in(31))
    url = f"{API}/leaves/{lv['id']}/approve"
    assert client.post(url, json={"step": "hr", **HR_OK}, headers=hr_manager).status_code == 200
    r = client.post(url, json={"step": "finance"}, headers=hr_manager)
    assert r.status_code == 422  # what Finance has to answer is still asked
    r = client.post(url, json={"step": "finance", "note": "By phone", **FIN_OK}, headers=hr_manager).json()
    assert next(x for x in r["approvals"] if x["step"] == "finance")["note"] == "In place of Finance. By phone"
    r = client.post(url, json={"step": "manager"}, headers=hr_manager).json()
    assert r["status"] == "approved"
    # rejecting stays with the person themselves
    lv = _leave(client, hr_manager, member, _in(50), _in(51))
    r = client.post(f"{API}/leaves/{lv['id']}/reject", json={"step": "finance", "note": "No"}, headers=hr_manager)
    assert r.status_code == 403


def test_hr_cannot_and_nobody_approves_their_own(client: TestClient, db: Session, as_hr, as_manager) -> None:  # type: ignore[no-untyped-def]
    head, member = _free_employees(db, 2)
    _make_head(db, head)
    member.heads = [head]
    db.flush()
    lv = _leave(client, as_hr, member, _in(30), _in(31))
    for h in (as_hr, as_manager):  # HR without the permission, and a Manager
        assert not any(x[2] for x in _rows(client.get(f"{API}/leaves/{lv['id']}", headers=h).json()))
        r = client.post(f"{API}/leaves/{lv['id']}/approve", json={"step": "hod", "headId": head.id}, headers=h)
        assert r.status_code == 403
    u = db.scalars(select(User).where(User.username == "hr1")).one()
    u.role_id = db.scalars(select(Role.id).where(Role.key == "hr_manager")).one()
    u.leave_approval, u.employee_id = None, member.id  # also without an approval of their own
    db.flush()
    db.expire(u)
    r = client.post(f"{API}/leaves/{lv['id']}/approve", json={"step": "hod", "headId": head.id}, headers=as_hr)
    assert r.status_code == 403  # their own leave
    u.employee_id = None
    db.flush()
    r = client.post(f"{API}/leaves/{lv['id']}/approve", json={"step": "hod"}, headers=as_hr)
    assert r.status_code == 200, r.text
    a = db.scalars(select(LeaveApproval).where(LeaveApproval.leave_id == lv["id"])).one()
    assert (a.head_id, a.decided_by) == (head.id, u.id)
    assert db.get(LeaveRequest, lv["id"]).status == "pending"  # type: ignore[union-attr]
