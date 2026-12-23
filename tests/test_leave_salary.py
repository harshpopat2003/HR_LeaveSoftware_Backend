from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import LeaveSalaryPayment
from app.seed import add_leave_salary, load_leave_salary


def test_record_list_edit_delete(client: TestClient, as_finance: dict[str, str], emp) -> None:
    e = emp("SPW004")
    body = {"periodFrom": "2024-05-01", "periodTo": "2025-04-30", "paidOn": "2025-05-31", "voucher": "SAL-1"}
    r = client.post(f"/api/v1/employees/{e.id}/leave-salary", json=body, headers=as_finance)
    assert r.status_code == 201, r.text
    x = r.json()
    assert x["empNo"] == "SPW004" and x["periodTo"] == "2025-04-30" and x["recordedBy"]
    rows = client.get(f"/api/v1/leave-salary?employee_id={e.id}", headers=as_finance).json()
    assert rows["total"] == 1 and rows["items"][0]["voucher"] == "SAL-1"
    r = client.patch(
        f"/api/v1/leave-salary/{x['id']}", json={"note": "Two vouchers", "voucher": None}, headers=as_finance
    )
    assert r.status_code == 200 and r.json()["note"] == "Two vouchers" and r.json()["voucher"] == ""
    bad = client.patch(f"/api/v1/leave-salary/{x['id']}", json={"periodTo": "2020-01-01"}, headers=as_finance)
    assert bad.status_code == 422
    assert client.patch(f"/api/v1/leave-salary/{x['id']}", json={"paidOn": None}, headers=as_finance).status_code == 422
    assert client.delete(f"/api/v1/leave-salary/{x['id']}", headers=as_finance).status_code == 204
    assert client.delete(f"/api/v1/leave-salary/{x['id']}", headers=as_finance).status_code == 404


def test_all_categories(client: TestClient, as_finance: dict[str, str], emp, db: Session) -> None:
    from app.models import Employee

    c = db.scalar(select(Employee).limit(1))
    assert c is not None
    c.category = "C"
    db.flush()
    body = {"periodFrom": "2024-05-01", "periodTo": "2025-04-30", "paidOn": "2025-05-31"}
    r = client.post(f"/api/v1/employees/{c.id}/leave-salary", json=body, headers=as_finance)
    assert r.status_code == 201, r.text  # SPP (category C) staff get leave salary too


def test_seed_loader(db: Session) -> None:
    data = {
        "leaveSalary": [
            {"empNo": "SPW004", "periodFrom": "2024-05-01", "periodTo": "2025-04-30", "paidOn": "2025-05-31"},
            {"empNo": "NOPE", "periodFrom": "2024-05-01", "periodTo": "2025-04-30", "paidOn": "2025-05-31"},
        ]
    }
    assert load_leave_salary(db, data) == (1, ["NOPE"])
    assert load_leave_salary(db, data) is None  # runs once
    assert db.scalar(select(LeaveSalaryPayment.voucher)) == ""


def test_seed_loader_replace(db: Session, client: TestClient, as_finance: dict[str, str], emp) -> None:
    e = emp("SPW004")
    data = {
        "leaveSalary": [
            {"empNo": "SPW004", "periodFrom": "2024-05-01", "periodTo": "2025-04-30", "paidOn": "2025-05-31"}
        ]
    }
    assert load_leave_salary(db, data) == (1, [])
    db.commit()
    body = {"periodFrom": "2025-05-01", "periodTo": "2026-04-30", "paidOn": "2026-05-31"}
    assert client.post(f"/api/v1/employees/{e.id}/leave-salary", json=body, headers=as_finance).status_code == 201
    db.expire_all()
    data["leaveSalary"][0]["voucher"] = "V-2"
    assert load_leave_salary(db, data, replace=True) == (1, [])  # the loaded row is replaced, HR's row kept
    rows = db.scalars(select(LeaveSalaryPayment).order_by(LeaveSalaryPayment.period_from)).all()
    assert [(r.voucher, r.created_by is None) for r in rows] == [("V-2", True), ("", False)]


def test_payment_for_cancelled_visa_person(client: TestClient, as_finance: dict[str, str], db: Session) -> None:
    from app.models import Cancellation

    c = Cancellation(source="employee", emp_code="SPW999", full_name="LEFT LONG AGO")
    db.add(c)
    db.flush()
    body = {"periodFrom": "2019-05-01", "periodTo": "2020-04-30", "paidOn": "2020-05-31", "voucher": "OLD-1"}
    r = client.post(f"/api/v1/cancellations/{c.id}/leave-salary", json=body, headers=as_finance)
    assert r.status_code == 201, r.text
    x = r.json()
    assert x["employeeId"] is None and x["cancellationId"] == c.id
    assert x["personStatus"] == "cancelled" and x["personName"] == "LEFT LONG AGO" and x["empNo"] == "SPW999"
    rows = client.get(f"/api/v1/leave-salary?cancellation_id={c.id}", headers=as_finance).json()
    assert rows["total"] == 1
    assert client.patch(f"/api/v1/leave-salary/{x['id']}", json={"note": "ok"}, headers=as_finance).status_code == 200
    assert client.post("/api/v1/cancellations/999999/leave-salary", json=body, headers=as_finance).status_code == 404
    # seed rows can name a cancelled visa person by code or by name
    data = {
        "leaveSalary": [
            {
                "cancelCode": "",
                "cancelName": "Left Long Ago",
                "periodFrom": "2020-05-01",
                "periodTo": "2021-04-30",
                "paidOn": "2021-05-31",
            },
        ]
    }
    db.execute(LeaveSalaryPayment.__table__.delete())
    assert load_leave_salary(db, data) == (1, [])
    assert db.scalar(select(LeaveSalaryPayment.cancellation_id)) == c.id


def test_payment_without_months(client: TestClient, as_finance: dict[str, str], emp) -> None:
    e = emp("SPW004")
    body = {"paidOn": "2021-06-30", "note": "Leave Salary for 2019-20, 2020-21"}
    r = client.post(f"/api/v1/employees/{e.id}/leave-salary", json=body, headers=as_finance)
    assert r.status_code == 201, r.text
    x = r.json()
    assert x["periodFrom"] is None and x["periodTo"] is None
    half = client.patch(f"/api/v1/leave-salary/{x['id']}", json={"periodFrom": "2019-06-01"}, headers=as_finance)
    assert half.status_code == 422  # both months or neither
    full = {"periodFrom": "2019-06-01", "periodTo": "2021-05-31"}
    assert client.patch(f"/api/v1/leave-salary/{x['id']}", json=full, headers=as_finance).status_code == 200
    empty = {"periodFrom": None, "periodTo": None}
    r = client.patch(f"/api/v1/leave-salary/{x['id']}", json=empty, headers=as_finance)
    assert r.status_code == 200 and r.json()["periodTo"] is None


def test_add_payments_without_paid_date(db: Session, client: TestClient, as_finance: dict[str, str], emp) -> None:
    e = emp("SPW004")
    first = {"empNo": "SPW004", "periodFrom": "2023-05-01", "periodTo": "2024-04-30", "paidOn": "2024-05-31"}
    assert load_leave_salary(db, {"leaveSalary": [first]}) == (1, [])
    more = [
        first,  # already recorded: skipped
        {"empNo": "SPW004", "periodFrom": "2024-05-01", "periodTo": "2025-04-30", "paidOn": None, "voucher": "SAL-9"},
        {"empNo": "NOPE", "periodFrom": "2024-05-01", "periodTo": "2025-04-30"},
    ]
    assert add_leave_salary(db, {"leaveSalary": more}) == (1, 1, ["NOPE"])
    assert add_leave_salary(db, {"leaveSalary": more}) == (0, 2, ["NOPE"])  # safe to rerun
    db.commit()
    rows = client.get(f"/api/v1/leave-salary?employee_id={e.id}", headers=as_finance).json()["items"]
    blank = next(x for x in rows if x["voucher"] == "SAL-9")
    assert blank["paidOn"] is None
    # the payment with no date can be edited and keep no date, or be given one
    r = client.patch(f"/api/v1/leave-salary/{blank['id']}", json={"note": "x", "paidOn": None}, headers=as_finance)
    assert r.status_code == 200 and r.json()["paidOn"] is None
    r = client.patch(f"/api/v1/leave-salary/{blank['id']}", json={"paidOn": "2026-11-30"}, headers=as_finance)
    assert r.status_code == 200 and r.json()["paidOn"] == "2026-11-30"
