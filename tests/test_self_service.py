"""The Employee role (S, 2026-12-11): an employee sees only their own details and assets, and can ask to hand an
asset back; a manager approves it as usual. HR, manager and admin are unchanged."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import clock
from app.models import AssetCategory, Employee, Role, User
from app.seed import seed_employee_login
from tests.conftest import LEAVE_FORM, answered

API = "/api/v1"


@pytest.fixture(autouse=True)
def no_photos(db: Session) -> None:
    """These tests are about the hand-over flow; photos are tested in test_asset_photos.py."""
    db.execute(update(AssetCategory).values(photo_slots=[]))
    db.flush()


def _role_id(db: Session, key: str) -> int:
    rid = db.scalar(select(Role.id).where(Role.key == key))
    assert rid is not None
    return rid


def _asset_for(client: TestClient, h: dict[str, str], emp_id: int, code: str) -> dict:
    cats = client.get(f"{API}/asset-categories", headers=h).json()
    lap = next(c for c in cats if c["name"] == "Laptop")
    a = client.post(f"{API}/assets", json={"categoryId": lap["id"], "code": code, "name": "Dell"}, headers=h).json()
    r = client.post(f"{API}/assets/{a['id']}/give", json={"employeeId": emp_id}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def test_employee_login_sees_only_own_details_and_assets(
    client: TestClient, db: Session, as_hr, as_manager, as_admin, emp, headers_for
) -> None:
    me_emp, other = emp("SPW004"), emp("SPE156")
    username, pw = seed_employee_login(db, "spw004", "Secret-123")
    assert username == "spw004" and pw == "Secret-123"
    assert seed_employee_login(db, "SPW004") == ("spw004", None)  # once
    db.flush()
    h = headers_for("spw004")
    me = client.get(f"{API}/auth/me", headers=h).json()
    assert (
        sorted(me["permissions"]) == ["assets.people", "self.view"]
        and me["employeeId"] == me_emp.id
        and me["role"]["key"] == "employee"
    )
    r = client.get(f"{API}/self/employee", headers=h)
    assert r.status_code == 200 and r.json()["empNo"] == "SPW004"
    # nothing else
    for url in ("/employees", f"/employees/{other.id}", f"/employees/{me_emp.id}", "/leaves", "/assets", "/dashboard",
                "/leave-salary", "/documents", "/users", "/asset-requests", "/reports/employees"):  # fmt: skip
        assert client.get(f"{API}{url}", headers=h).status_code == 403, url
    # own assets, and a hand-back request that a manager approves
    mine = _asset_for(client, as_hr, me_emp.id, "LAP-901")
    theirs = _asset_for(client, as_hr, other.id, "LAP-902")
    assert [a["code"] for a in client.get(f"{API}/self/assets", headers=h).json()] == ["LAP-901"]
    opts = client.get(f"{API}/self/hand-back-options", headers=h).json()
    hb = {"onDate": clock.today().isoformat(), "reason": opts["reasons"][0], "condition": opts["conditions"][0],
          "note": "Leaving the team"}  # fmt: skip
    assert client.post(f"{API}/self/assets/{theirs['id']}/hand-back", json=hb, headers=h).status_code == 404
    past = hb | {"onDate": (clock.today() - timedelta(days=1)).isoformat()}
    assert client.post(f"{API}/self/assets/{mine['id']}/hand-back", json=past, headers=h).status_code == 422
    assert (
        client.post(f"{API}/self/assets/{mine['id']}/hand-back", json=hb | {"reason": "x"}, headers=h).status_code
        == 422
    )
    r = client.post(f"{API}/self/assets/{mine['id']}/hand-back", json=hb, headers=h)
    assert r.status_code == 201, r.text
    move = r.json()
    assert move["kind"] == "returned" and move["status"] == "pending" and move["requestedBy"] == me_emp.full_name
    assert move["note"].startswith("Reason: Leaving the company · Condition: ")
    assert client.post(f"{API}/self/assets/{mine['id']}/hand-back", json=hb, headers=h).status_code == 409
    assert client.get(f"{API}/self/assets", headers=h).json()[0]["pending"]["id"] == move["id"]
    pending = client.get(f"{API}/asset-requests?status=pending", headers=as_manager).json()
    assert move["id"] in [m["id"] for m in pending]
    r = client.post(f"{API}/asset-requests/{move['id']}/approve", json={}, headers=as_manager)
    assert r.status_code == 200, r.text
    assert client.get(f"{API}/self/assets", headers=h).json() == []
    # the answer stays visible in the employee's asset history, the other person's asset does not
    hist = client.get(f"{API}/self/asset-history", headers=h).json()
    assert [(m["assetCode"], m["kind"], m["status"]) for m in hist] == [
        ("LAP-901", "returned", "approved"),
        ("LAP-901", "assigned", "done"),
    ]


def test_admin_links_a_login_to_an_employee(client: TestClient, db: Session, as_admin, emp) -> None:
    e = emp("SPE156")
    body = {"username": "spe156", "fullName": "Test", "password": "Secret-123", "roleId": _role_id(db, "employee")}
    r = client.post(f"{API}/users", json=body, headers=as_admin)
    assert r.status_code == 422 and r.json()["error"]["details"]["field"] == "employeeId"
    r = client.post(f"{API}/users", json=body | {"employeeId": e.id}, headers=as_admin)
    assert r.status_code == 201, r.text
    assert r.json()["employee"] == {
        "id": e.id,
        "ref": e.ref,
        "empNo": "SPE156",
        "name": e.full_name,
        "kind": "employee",
    }
    again = body | {"username": "spe156b", "employeeId": e.id}
    assert client.post(f"{API}/users", json=again, headers=as_admin).status_code == 409  # one login per employee
    assert r.json()["username"] == "SPE156"  # the username is the employee code (S, 2026-12-21)
    # another role keeps the employee (an SPE can be HR or Manager); the employee itself cannot change
    uid = r.json()["id"]
    r = client.patch(f"{API}/users/{uid}", json={"roleId": _role_id(db, "hr")}, headers=as_admin)
    assert r.status_code == 200 and r.json()["employee"]["empNo"] == "SPE156"
    other = emp("SPW004")
    r = client.patch(f"{API}/users/{uid}", json={"employeeId": other.id}, headers=as_admin)
    assert r.status_code == 422 and r.json()["error"]["details"]["field"] == "employeeId"
    # the admin role does not get the employee's own permission
    admin = db.scalar(select(User).where(User.username == "admin"))
    assert admin is not None
    me = client.get(f"{API}/auth/me", headers=as_admin).json()
    assert "self.view" not in me["permissions"] and me["employeeId"] is None


def test_employee_applies_for_leave_and_sees_own_asset(
    client: TestClient, db: Session, as_hr, as_manager, emp, headers_for
) -> None:
    me_emp, other = emp("SPW004"), emp("SPE156")
    seed_employee_login(db, "SPW004", "Secret-123")
    db.flush()
    h = headers_for("spw004")
    me = client.get(f"{API}/auth/me", headers=h).json()
    assert me["subtitle"].startswith("SPW004")
    assert client.get(f"{API}/auth/me", headers=as_hr).json()["subtitle"] == "HR"
    ov = client.get(f"{API}/self/overview", headers=h).json()
    assert ov["canApply"] and ov["summary"]["employee"]["empNo"] == "SPW004"
    assert "annual" in [b["leaveType"] for b in ov["summary"]["balances"]]
    assert "annual" in [t["code"] for t in ov["leaveTypes"]]
    body = {**LEAVE_FORM,
            "leaveType": "emergency", "startDate": "2030-03-02", "endDate": "2030-03-04", "reason": "Family",
            "contactHome": "+91 98", "supervisorName": "Mr Boss", "lastWorkingDate": "2030-03-01"}  # fmt: skip
    cols = client.get(f"{API}/self/colleagues", headers=h).json()
    assert me_emp.id not in [c["id"] for c in cols] and set(cols[0]) == {"id", "empNo", "name", "designation", "kind"}
    assert client.post(f"{API}/self/leaves", json=body | {"contactHome": ""}, headers=h).status_code == 422
    for empty in ({"supervisorName": ""}, {"leaveSalaryRequested": None}):
        assert client.post(f"{API}/self/leaves", json=body | empty, headers=h).status_code == 422
    r = client.post(f"{API}/self/leaves/preview", json=body, headers=h)
    assert r.status_code == 200 and r.json()["days"] == 3
    bad = body | {"endDate": "2030-03-01"}
    assert client.post(f"{API}/self/leaves", json=bad, headers=h).status_code == 422
    # no employeeId: the leave is always the employee's own
    assert client.post(f"{API}/self/leaves", json=body | {"employeeId": other.id}, headers=h).status_code == 422
    r = client.post(f"{API}/self/leaves", json=body, headers=h)
    assert r.status_code == 201, r.text
    lv = r.json()["leave"]
    assert lv["employeeId"] == me_emp.id and lv["status"] == "pending"
    mine_ids = [x["id"] for x in client.get(f"{API}/self/overview", headers=h).json()["leaves"]]
    assert mine_ids[0] == lv["id"]  # newest first; the test data has older leaves too
    # the manager sees it in approvals as usual
    assert lv["id"] in [a["leave"]["id"] for a in client.get(f"{API}/approvals", headers=as_manager).json()]
    # withdraw while pending; not someone else's
    r2 = client.post(f"{API}/leaves", json=body | {"employeeId": other.id}, headers=as_hr)
    assert r2.status_code == 201, r2.text
    assert client.post(f"{API}/self/leaves/{r2.json()['leave']['id']}/cancel", headers=h).status_code == 404
    r = client.post(f"{API}/self/leaves/{lv['id']}/cancel", headers=h)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert client.post(f"{API}/self/leaves/{lv['id']}/cancel", headers=h).status_code == 409
    # asset details: own only
    mine = _asset_for(client, as_hr, me_emp.id, "LAP-911")
    theirs = _asset_for(client, as_hr, other.id, "LAP-912")
    assert client.get(f"{API}/self/assets/{theirs['id']}", headers=h).status_code == 404
    r = client.get(f"{API}/self/assets/{mine['id']}", headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["asset"]["code"] == "LAP-911" and [m["kind"] for m in d["history"]] == ["assigned"]


def test_annual_leave_needs_45_days_notice(client: TestClient, db: Session, as_hr, emp, headers_for) -> None:
    """S, 2026-12-22: from their own portal, annual leave must start at least 45 days after today (2026-11-27)."""
    me_emp = emp("SPW004")
    seed_employee_login(db, "SPW004", "Secret-123")
    db.flush()
    h = headers_for("spw004")
    body = {
        **LEAVE_FORM,
        "leaveType": "annual",
        "startDate": "2027-01-10",
        "endDate": "2027-01-12",
        "contactHome": "+91 98",
    }
    r = client.post(f"{API}/self/leaves/preview", json=body, headers=h).json()
    assert not r["ok"] and "45 days ahead" in r["errors"][0] and "11 Jan 2027" in r["errors"][0]
    assert client.post(f"{API}/self/leaves", json=body, headers=h).status_code == 422
    ok = body | {"startDate": "2027-01-11", "endDate": "2027-01-12"}
    assert not any(
        "days ahead" in e for e in client.post(f"{API}/self/leaves/preview", json=ok, headers=h).json()["errors"]
    )
    # other leave types and HR's own form are not held to it
    soon = body | {"leaveType": "emergency"}
    r = client.post(f"{API}/self/leaves", json=soon, headers=h)
    assert r.status_code == 201
    answered(db, r.json()["leave"]["id"])
    hr = {
        "employeeId": me_emp.id,
        **LEAVE_FORM,
        "leaveType": "annual",
        "startDate": "2026-12-20",
        "endDate": "2026-12-21",
    }
    assert client.post(f"{API}/leaves", json=hr, headers=as_hr).status_code == 201


def test_find_the_supervisor_by_name(client: TestClient, db: Session, as_hr, as_admin, emp, headers_for) -> None:
    """S, 2026-12-25: every employee can search the manager / supervisor by name, and sees nothing else of them."""
    seed_employee_login(db, "SPW004", "Secret-123")
    other = emp("SPE156")
    db.flush()
    h = headers_for("spw004")
    found = client.get(f"{API}/self/people", headers=h).json()
    assert set(found[0]) == {"id", "empNo", "name", "designation", "kind"}
    active = db.scalar(select(func.count()).select_from(Employee).where(Employee.status == "active"))
    assert len([x for x in found if x["kind"] == "employee"]) == active and other.id in [x["id"] for x in found]
    # HR's form uses the same search; it opens neither the employee list nor the assets
    assert len(client.get(f"{API}/self/people", headers=as_hr).json()) == len(found)
    for path in ("employees", f"employees/{other.id}", "asset-people", "assets"):
        assert client.get(f"{API}/{path}", headers=h).status_code == 403
    # unticked on the Roles page: no search
    role = db.scalars(select(Role).where(Role.key == "employee")).one()
    r = client.patch(f"{API}/roles/{role.id}", json={"permissions": ["self.view"]}, headers=as_admin)
    assert r.status_code == 200, r.text
    db.expire_all()
    assert client.get(f"{API}/self/people", headers=h).status_code == 403
