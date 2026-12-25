"""Visit visa people as logins and as alternate staff on leave forms (S, 2026-12-22)."""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Role
from app.seed import seed_employee_login
from tests.conftest import LEAVE_FORM

API = "/api/v1"


def _visit(client: TestClient, h: dict[str, str], name: str, company: str = "") -> dict:
    body = {"fullName": name, "visaInDate": "2026-10-10", "visaExpiryDate": "2026-12-16", "company": company,
            "division": "PLASTIC", "department": "SALES", "designation": "SALES EXECUTIVE",
            "joiningDate": "2026-11-12"}  # fmt: skip
    r = client.post(f"{API}/visit-visas", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def _role(db: Session, key: str) -> int:
    r = db.scalar(select(Role).where(Role.key == key))
    assert r is not None
    return r.id


def test_login_for_a_visit_visa_person(client: TestClient, db: Session, as_admin, as_hr) -> None:
    v = _visit(client, as_hr, "Visa Exec")
    body = {"loginType": "employee", "visitVisaId": v["id"], "fullName": "Visa Exec", "password": "Made-By-Admin-1",
            "roleId": _role(db, "manager")}  # fmt: skip
    r = client.post(f"{API}/users", json=body, headers=as_admin)
    assert r.status_code == 201, r.text
    u = r.json()
    assert u["username"] == v["code"] and u["visitVisa"]["empNo"] == v["code"] and u["employee"] is None
    # one login per person
    again = client.post(f"{API}/users", json=body | {"fullName": "Again"}, headers=as_admin)
    assert again.status_code == 409
    # roles that need an employee record are refused
    w = _visit(client, as_hr, "Visa Two")
    emp_role = body | {"visitVisaId": w["id"], "roleId": _role(db, "employee")}
    assert client.post(f"{API}/users", json=emp_role, headers=as_admin).status_code == 422
    # the login signs in with the SPV code and has no "My" pages
    me = client.post(f"{API}/auth/login", json={"username": v["code"], "password": "Made-By-Admin-1"}).json()
    assert me["user"]["employeeId"] is None


def test_visit_visa_person_as_alternate_staff(client: TestClient, db: Session, as_hr, emp, headers_for) -> None:
    me_emp = emp("SPW004")
    v = _visit(client, as_hr, "Cover Person", company="")  # no company typed yet: offered to everyone
    seed_employee_login(db, "SPW004", "Secret-123")
    db.flush()
    h = headers_for("spw004")
    cols = client.get(f"{API}/self/colleagues", headers=h).json()
    pick = next(c for c in cols if c["kind"] == "visit_visa" and c["id"] == v["id"])
    assert pick["empNo"] == v["code"]
    body = {**LEAVE_FORM,
            "leaveType": "emergency", "startDate": "2030-03-02", "endDate": "2030-03-04", "contactHome": "+91 98",
            "alternateVisitVisaId": v["id"]}  # fmt: skip
    r = client.post(f"{API}/self/leaves", json=body, headers=h)
    assert r.status_code == 201, r.text
    lv = r.json()["leave"]
    assert lv["alternateVisitVisaId"] == v["id"] and lv["alternateEmployee"] == f"{v['code']} Cover Person"
    # both at once is refused
    both = body | {"startDate": "2030-05-02", "endDate": "2030-05-03", "alternateEmployeeId": emp("SPE156").id}
    assert client.post(f"{API}/self/leaves", json=both, headers=h).status_code == 422
    # HR's form takes a visit visa person too
    hr = {"employeeId": me_emp.id, **LEAVE_FORM,
            "leaveType": "emergency", "startDate": "2030-06-02", "endDate": "2030-06-03",
          "alternateVisitVisaId": v["id"]}  # fmt: skip
    r = client.post(f"{API}/leaves", json=hr, headers=as_hr)
    assert r.status_code == 201, r.text
    alts = client.get(f"{API}/leaves/alternates/{me_emp.id}", headers=as_hr).json()
    assert v["id"] in [a["id"] for a in alts] and alts[0]["kind"] == "visit_visa"
