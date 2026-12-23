"""Leave salary and increments are seen only by the roles that are ticked for them; the Roles page guide
(S, 2026-12-23)."""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Employee, Role
from app.rules import permission_guide
from app.seed import PERMISSIONS, seed_base

API = "/api/v1"
PAY = {"leave_salary.view", "leave_salary.manage", "increments.manage"}


def _role(client: TestClient, h: dict[str, str], key: str) -> dict:
    return next(r for r in client.get(f"{API}/roles", headers=h).json() if r["key"] == key)


def test_hr_without_pay(client: TestClient, db: Session, as_admin, as_hr, as_hr_manager, emp) -> None:
    e = emp("SPE156")
    last = e.last_increment_date = e.joining_date  # any date from joining on
    e.leave_salary_eligible = True
    db.flush()
    assert client.get(f"{API}/employees/{e.id}", headers=as_hr_manager).json()["lastIncrementDate"] == last.isoformat()
    assert not set(_role(client, as_admin, "hr")["permissions"]) & PAY
    # leave salary and increments are closed
    assert client.get(f"{API}/leave-salary", headers=as_hr).status_code == 403
    body = {"periodFrom": "2026-01-01", "periodTo": "2026-01-31", "paidOn": "2026-02-01"}
    assert client.post(f"{API}/employees/{e.id}/leave-salary", json=body, headers=as_hr).status_code == 403
    assert client.get(f"{API}/employees/{e.id}/increments", headers=as_hr).status_code == 403
    # the last increment date is not sent anywhere, and saving the form does not wipe it
    assert client.get(f"{API}/employees/{e.id}", headers=as_hr).json()["lastIncrementDate"] is None
    rows = client.get(f"{API}/employees?size=200", headers=as_hr).json()["items"]
    assert all(x["lastIncrementDate"] is None for x in rows)
    r = client.patch(
        f"{API}/employees/{e.id}",
        json={"designation": "CLERK", "lastIncrementDate": None, "leaveSalaryEligible": False},
        headers=as_hr,
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    row = db.get(Employee, e.id)
    assert row is not None and row.designation == "CLERK"
    assert row.last_increment_date == last and row.leave_salary_eligible is True
    # employees and leave still work as before
    assert client.get(f"{API}/leaves", headers=as_hr).status_code == 200


def test_unticked_permission_stays_unticked_after_a_seed(client: TestClient, db: Session, as_admin) -> None:
    role = _role(client, as_admin, "manager")
    keep = [k for k in role["permissions"] if k not in PAY]
    assert len(keep) < len(role["permissions"])
    client.patch(f"{API}/roles/{role['id']}", json={"permissions": keep}, headers=as_admin)
    seed_base(db, None)
    db.expire_all()
    assert set(_role(client, as_admin, "manager")["permissions"]) == set(keep)
    admin = db.scalar(select(Role).where(Role.key == "administrator"))
    assert admin is not None and {x.key for x in admin.permissions} >= PAY


def test_guide_covers_every_permission(client: TestClient, as_admin, as_hr) -> None:
    keys = [i.key for s in permission_guide.SECTIONS for i in s.items]
    assert sorted(keys) == sorted(k for k, _, _ in PERMISSIONS) and len(keys) == len(set(keys))
    assert all(n in permission_guide.ITEMS for i in permission_guide.ITEMS.values() for n in i.needs)
    r = client.get(f"{API}/permissions/guide", headers=as_admin)
    assert r.status_code == 200 and r.json()[0]["title"] == "Employees"
    assert client.get(f"{API}/permissions/guide", headers=as_hr).status_code == 403


def test_role_explains_itself(client: TestClient, as_admin) -> None:
    it, head, hr = (_role(client, as_admin, k) for k in ("it_asset_handler", "head_of_department", "hr"))
    assert it["special"] and it["assetTypes"] == ["Laptop", "Mobile", "Tablet", "Keyboard and mouse"]
    assert it["approvesAssets"] == it["assetTypes"]
    assert head["special"] and "/heads" in [s["link"] for s in head["howItWorks"]]
    assert not hr["special"] and hr["howItWorks"] == [] and hr["userCount"] == len(hr["people"]) == 2
    assert {p["leaveApproval"] for p in hr["people"]} <= {"hr", None}
