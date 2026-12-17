"""Country an employee works in (S, 2026-12-17): UAE, KSA, Qatar."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Employee
from app.seed import add_employees
from app.services import documents

API = "/api/v1"

ROW = {
    "empNo": "SPEQ99", "country": "QATAR", "company": "SABIN QATAR", "category": "A", "fullName": "Test Person",
    "firstName": "Test", "lastName": "Person", "dateOfBirth": "1990-01-01", "gender": "Male",
    "maritalStatus": "Single", "nationality": "INDIAN", "joiningDate": "2024-01-01", "division": "TRADING",
    "department": "SALES", "designation": "DRIVER", "branch": "QATAR", "visaSponsor": "SABIN PLASTIC TRADING WLL",
    "idNumber": "28152445045", "idExpiry": "2028-01-09", "passportNumber": "P1", "passportExpiry": "2030-01-01",
}  # fmt: skip


def test_options_and_default(client: TestClient, as_hr, emp) -> None:
    o = client.get(f"{API}/employees/options", headers=as_hr).json()
    assert [c["code"] for c in o["countries"]] == ["UAE", "KSA", "QATAR"]
    assert next(c for c in o["countries"] if c["code"] == "KSA")["idCard"].startswith("Iqama")
    e = emp("SPE156")
    r = client.get(f"{API}/employees/{e.id}", headers=as_hr).json()
    assert r["country"] == "UAE"
    assert client.patch(f"{API}/employees/{e.id}", json={"country": "KSA"}, headers=as_hr).json()["country"] == "KSA"
    assert client.patch(f"{API}/employees/{e.id}", json={"country": "Mars"}, headers=as_hr).status_code == 422
    assert client.patch(f"{API}/employees/{e.id}", json={"country": None}, headers=as_hr).status_code == 422


def test_add_employees_rerunnable(db: Session) -> None:
    out = add_employees(db, {"employees": [ROW]})
    assert out == {"added": 1, "skipped": []}
    e = db.query(Employee).filter_by(emp_no="SPEQ99").one()
    assert e.country == "QATAR" and e.company.name == "SABIN QATAR" and e.department.name == "SALES"
    assert {d.doc_type: d.doc_number for d in e.documents} == {"passport": "P1", "emirates_id": "28152445045"}
    # no UAE residence visa or labour card expected outside the UAE
    assert not documents.needs(e, "residence_visa") and not documents.needs(e, "work_permit")
    assert add_employees(db, {"employees": [ROW]}) == {"added": 0, "skipped": ["SPEQ99"]}


def test_saudi_locals_get_no_leave_salary(db: Session) -> None:
    add_employees(db, {"employees": [dict(ROW, empNo="SPEC98", nationality="SAUDI", division="SAUDIS", country="KSA")]})
    e = db.query(Employee).filter_by(emp_no="SPEC98").one()
    assert e.leave_salary_eligible is False
