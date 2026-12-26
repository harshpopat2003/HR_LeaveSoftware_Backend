"""The office roles as S approved them on the permission map (S, 2026-12-23)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import Asset, AssetCategory, Employee, User

API = "/api/v1"
ADMIN, MANAGER, HR_MANAGER, HR, FINANCE = "administrator", "manager", "hr_manager", "hr", "finance"
IT, EMPLOYEE, HEAD = "it_asset_handler", "employee", "head_of_department"

# permission -> every role that has it
WHO = {
    "leave_salary.view": {ADMIN, MANAGER, HR_MANAGER, FINANCE},
    "leave_salary.manage": {ADMIN, FINANCE},
    "leave_salary.request": {ADMIN, HR_MANAGER, HR},
    "increments.manage": {ADMIN, MANAGER, HR_MANAGER, FINANCE},
    "documents.view": {ADMIN, MANAGER, HR_MANAGER, HR, FINANCE},
    "documents.edit": {ADMIN, MANAGER, HR_MANAGER, HR, FINANCE},
    "files.view": {ADMIN, MANAGER, HR_MANAGER, HR, FINANCE},
    "files.upload": {ADMIN, MANAGER, HR_MANAGER, HR, FINANCE},
    "files.private": {ADMIN, HR_MANAGER, HR},
    "assets.view": {ADMIN, MANAGER, HR_MANAGER, HR, FINANCE, IT},
    "assets.manage": {ADMIN, MANAGER, HR_MANAGER, HR, FINANCE, IT},
    "assets.approve": {ADMIN, MANAGER, HR_MANAGER, FINANCE},
    "assets.people": {ADMIN, IT, EMPLOYEE, HEAD},
    "employees.edit": {ADMIN, HR_MANAGER, HR},
    "leaves.edit": {ADMIN, HR_MANAGER, HR},
    "leaves.stand_in": {ADMIN, HR_MANAGER},
    "licenses.view": {ADMIN, MANAGER, FINANCE},
    "self.view": {MANAGER, HR_MANAGER, HR, FINANCE, IT, EMPLOYEE, HEAD},
}


@pytest.mark.parametrize("key", sorted(WHO))
def test_who_has_it(client: TestClient, as_admin, key: str) -> None:
    roles = client.get(f"{API}/roles", headers=as_admin).json()
    assert {r["key"] for r in roles if key in r["permissions"]} == WHO[key]


def test_new_manager_rights_stay_in_their_division(client: TestClient, db: Session, as_manager) -> None:
    mine, other = db.scalars(select(Employee).where(Employee.status == "active").limit(2)).all()
    db.execute(update(Employee).values(division="TRADING"))
    db.execute(update(Employee).where(Employee.id == mine.id).values(division="PLASTIC"))
    db.execute(update(User).where(User.username == "manager").values(divisions=["PLASTIC"]))
    cat = db.scalars(select(AssetCategory).where(AssetCategory.code == "SIM")).one()
    cat.photo_slots = []
    free = Asset(category_id=cat.id, code="SIM-901", name="X", status="free")
    held = Asset(category_id=cat.id, code="SIM-902", name="X", status="assigned", employee_id=other.id)
    db.add_all([free, held])
    db.flush()
    db.expire_all()
    passport = {"docNumber": "P1", "expiryDate": "2035-01-01"}
    scan = {"fileTypeId": 1, "fileName": "a.pdf", "contentType": "application/pdf", "size": 100}
    calls = [
        ("PUT", f"{API}/employees/{other.id}/documents/passport", passport),
        ("POST", f"{API}/employees/{other.id}/files", scan),
        ("GET", f"{API}/employees/{other.id}/files", None),
        ("GET", f"{API}/employees/{other.id}/increments", None),
        ("POST", f"{API}/assets/{free.id}/give", {"employeeId": other.id}),
        ("POST", f"{API}/assets/{held.id}/requests", {"kind": "returned"}),
        ("PATCH", f"{API}/assets/{held.id}", {"name": "Y"}),
    ]
    for method, url, body in calls:
        r = client.request(method, url, json=body, headers=as_manager)
        assert r.status_code in (404, 405), f"{method} {url}: {r.status_code} {r.text}"
    assert client.put(calls[0][1].replace(str(other.id), str(mine.id), 1), json=passport, headers=as_manager).is_success
    assert client.post(f"{API}/assets/{free.id}/give", json={"employeeId": mine.id}, headers=as_manager).is_success


@pytest.mark.parametrize("username", ["manager", "hr1", "finance1"])
def test_office_staff_see_their_own_details(client: TestClient, db: Session, headers_for, emp, username: str) -> None:
    u = db.scalars(select(User).where(User.username == username)).one()
    e = emp("SPE156")
    assert (
        client.get(f"{API}/self/employee", headers=headers_for(username)).status_code != 200
    )  # not an employee's login
    u.employee_id, u.divisions = e.id, ["NOT THEIRS"] if username == "manager" else []
    db.flush()
    r = client.get(f"{API}/self/employee", headers=headers_for(username))
    assert r.status_code == 200 and r.json()["empNo"] == "SPE156"
    # their own leave is never signed by themselves; the ask itself goes through
    body = {"typeCode": "emergency", "startDate": "2026-12-20", "endDate": "2026-12-21"}
    assert client.post(f"{API}/self/leaves", json=body, headers=headers_for(username)).status_code != 403
