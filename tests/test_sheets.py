"""Fill-in sheets (S, 2026-12-16): download, fill in Excel, check, apply."""

from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Asset, AssetCategory, EmployeeDocument, Role, User
from app.services.sheets import parse_date

API = "/api/v1"


def test_dates_people_type() -> None:
    for raw in (
        "2026-12-16",
        "16/12/2026",
        "16-12-2026",
        "16.12.2026",
        "16 Dec 2026",
        "16-Dec-2026",
        "2026-12-16T00:00",
    ):
        assert parse_date(raw) == date(2026, 12, 16), raw


def test_employee_sheet_fill_check_apply(client: TestClient, db: Session, as_hr, as_manager, emp) -> None:
    e = emp("SPE156")
    e.designation, e.gender = "", ""
    for d in list(e.documents):
        if d.doc_type == "emirates_id":
            e.documents.remove(d)
    db.flush()
    passport = next((d for d in e.documents if d.doc_type == "passport"), None)
    if passport is None:
        passport = EmployeeDocument(doc_type="passport", doc_number="P123", expiry_date=date(2030, 1, 1))
        e.documents.append(passport)
        db.flush()

    assert client.get(f"{API}/sheets/employees", headers=as_manager).status_code == 403
    sheet = client.get(f"{API}/sheets/employees?only_missing=true", headers=as_hr).json()
    keys = [c["key"] for c in sheet["columns"]]
    assert keys[:2] == ["emp_no", "name"] and "passport_expiry" in keys
    row = next(r for r in sheet["rows"] if r["key"] == "SPE156")
    assert {"designation", "gender", "eid_no", "eid_expiry"} <= set(row["missing"])
    assert "passport_no" in row["locked"]

    body = {
        "rows": [
            {
                "line": 2,
                "values": {
                    "emp_no": "SPE156",
                    "designation": "Storekeeper",
                    "gender": "male",
                    "eid_no": "784-1990-1234567-1",
                    "eid_expiry": "01/06/2028",
                    "passport_no": passport.doc_number,  # unchanged: fine
                    "mobile": "",  # empty never removes
                },
            },
            {"line": 3, "values": {"emp_no": "SPE156", "designation": "x"}},
            {"line": 4, "values": {"emp_no": "NOPE1"}},
            {"line": 5, "values": {"emp_no": "SPW004", "date_of_birth": "31/02/1990", "gender": "Robot"}},
            {"line": 6, "values": {"emp_no": "SPW004", "passport_expiry": "01/01/2099"}},
            {"line": 7, "values": {"emp_no": "", "name": ""}},  # blank row: skipped
        ]
    }
    # SPW004 twice: the second is a duplicate; give it its own passport so the renewal rule shows instead
    body["rows"][4]["values"]["emp_no"] = "SPW013"
    spe1 = emp("SPW013")
    if not any(d.doc_type == "passport" for d in spe1.documents):
        spe1.documents.append(EmployeeDocument(doc_type="passport", doc_number="X1", expiry_date=date(2029, 1, 1)))
        db.flush()

    r = client.post(f"{API}/sheets/employees/check", json=body, headers=as_hr)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["applied"] is False and out["updated"] == 1 and out["errors"] == 4
    by_line = {x["line"]: x for x in out["rows"]}
    ok = by_line[2]
    assert ok["action"] == "update"
    assert {(c["column"], c["new"]) for c in ok["changes"]} == {
        ("designation", "Storekeeper"), ("gender", "Male"), ("eid_no", "784-1990-1234567-1"),
        ("eid_expiry", "2028-06-01"),
    }  # fmt: skip
    assert "also on row 2" in by_line[3]["errors"][0]
    assert "No current employee" in by_line[4]["errors"][0]
    assert len(by_line[5]["errors"]) == 2
    assert "Renew" in by_line[6]["errors"][0]
    # nothing saved by the check
    db.refresh(e)
    assert e.designation == ""

    r = client.post(f"{API}/sheets/employees/apply", json=body, headers=as_hr)
    assert r.json()["applied"] is True and r.json()["updated"] == 1
    db.expire_all()
    e = emp("SPE156")
    assert e.designation == "Storekeeper" and e.gender == "Male"
    eid = next(d for d in e.documents if d.doc_type == "emirates_id")
    assert eid.expiry_date == date(2028, 6, 1) and eid.doc_number == "784-1990-1234567-1"
    # the same sheet again: nothing left to change
    again = client.post(f"{API}/sheets/employees/check", json={"rows": body["rows"][:1]}, headers=as_hr).json()
    assert again["unchanged"] == 1 and again["rows"] == []


def test_employee_department_must_belong_to_company(client: TestClient, as_hr) -> None:
    body = {"rows": [{"line": 2, "values": {"emp_no": "SPE156", "department": "No Such Dept"}}]}
    out = client.post(f"{API}/sheets/employees/check", json=body, headers=as_hr).json()
    assert out["errors"] == 1


def test_asset_sheet_fill_and_add(client: TestClient, db: Session, as_hr, as_manager, headers_for) -> None:
    lap = db.scalar(select(AssetCategory).where(AssetCategory.code == "LAP"))
    assert lap is not None
    lap.fields = [
        {"key": "serial", "label": "Serial number", "type": "text", "required": True, "alert": False},
        {"key": "purchased", "label": "Purchase date", "type": "date", "required": False, "alert": False},
    ]
    db.add(Asset(category_id=lap.id, code="LAP-001", name="Dell", details={"serial": "S1"}, status="free"))
    db.flush()
    assert client.get(f"{API}/sheets/assets/{lap.id}", headers=as_manager).status_code == 200
    plain = db.scalar(select(User).where(User.username == "hr2"))  # a login that only sees its own details
    assert plain is not None
    plain.role = db.scalars(select(Role).where(Role.key == "employee")).one()
    db.flush()
    assert client.get(f"{API}/sheets/assets/{lap.id}", headers=headers_for("hr2")).status_code == 403
    sheet = client.get(f"{API}/sheets/assets/{lap.id}", headers=as_hr).json()
    assert sheet["allowNew"] is True
    assert [c["key"] for c in sheet["columns"]] == [
        "code",
        "name",
        "f:serial",
        "f:purchased",
        "notes",
        "status",
        "holder",
    ]
    assert sheet["rows"][0]["values"]["status"] == "Free"

    body = {
        "rows": [
            {"line": 2, "values": {"code": "LAP-001", "f:purchased": "05/03/2025", "status": "Junk"}},
            {"line": 3, "values": {"code": "", "name": "HP 840", "f:serial": "S2"}},
            {"line": 4, "values": {"code": "", "name": "No serial"}},
            {"line": 5, "values": {"code": "MY-LAP-9", "name": "Own ID", "f:serial": "S9"}},
        ]
    }
    out = client.post(f"{API}/sheets/assets/{lap.id}/check", json=body, headers=as_hr).json()
    assert (out["updated"], out["added"], out["errors"]) == (1, 2, 1)
    keys = {x["line"]: x["key"] for x in out["rows"]}
    assert keys[3] == "LAP-002" and keys[5] == "MY-LAP-9"
    assert "Serial number is required" in next(x for x in out["rows"] if x["line"] == 4)["errors"][0]

    out = client.post(f"{API}/sheets/assets/{lap.id}/apply", json=body, headers=as_hr).json()
    assert out["applied"] and out["added"] == 2
    codes = {a.code: a for a in db.scalars(select(Asset).where(Asset.category_id == lap.id))}
    assert codes["LAP-001"].details == {"serial": "S1", "purchased": "2025-03-05"}
    assert codes["LAP-002"].status == "free" and codes["LAP-002"].name == "HP 840"
    assert "MY-LAP-9" in codes


def test_asset_document_date_is_renewed_not_edited(client: TestClient, db: Session, as_hr) -> None:
    car = db.scalar(select(AssetCategory).where(AssetCategory.code == "CAR"))
    assert car is not None
    k = next(d["expiry_field"] for d in car.doc_slots if d.get("expiry_field"))
    db.add(Asset(category_id=car.id, code="CAR-X-1", details={k: "2026-01-01", "plateNumber": "1"}, status="free"))
    db.flush()
    body = {"rows": [{"line": 2, "values": {"code": "CAR-X-1", f"f:{k}": "2027-01-01"}}]}
    out = client.post(f"{API}/sheets/assets/{car.id}/check", json=body, headers=as_hr).json()
    assert out["errors"] == 1 and "Renew" in out["rows"][0]["errors"][0]


def test_stock_category_has_no_sheet(client: TestClient, db: Session, as_hr) -> None:
    kbm = db.scalar(select(AssetCategory).where(AssetCategory.kind == "stock"))
    assert kbm is not None
    assert client.get(f"{API}/sheets/assets/{kbm.id}", headers=as_hr).status_code == 422


def test_employee_sheet_follows_filters(client: TestClient, db: Session, as_hr, emp) -> None:
    e = emp("SPE156")
    e.country = "KSA"
    db.flush()
    keys = [r["key"] for r in client.get(f"{API}/sheets/employees?country=KSA", headers=as_hr).json()["rows"]]
    assert keys == ["SPE156"]
    uae = [r["key"] for r in client.get(f"{API}/sheets/employees?country=UAE", headers=as_hr).json()["rows"]]
    assert "SPE156" not in uae and uae
    none = client.get(f"{API}/sheets/employees?country=KSA&company=No+such", headers=as_hr).json()["rows"]
    assert none == []
