from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditLog, Cancellation, Employee, FileType, StoredFile, VisitVisa
from tests.conftest import company_id

V = "/api/v1/visit-visas"
# the mandatory fields of the Employee Detail Form (S, 2026-12-24)
FORM = {
    "dateOfBirth": "1990-05-04",
    "gender": "Male",
    "maritalStatus": "Married",
    "emergencyContact1": "Wife +91 98250 12345",
    "homeAddress": "12 Hill Road",
    "homeCityCountry": "682001, Kochi, India",
    "passportExpiry": "2031-01-01",
    "homeBankAccountNo": "123456789012",
    "homeBankName": "State Bank of India",
    "homeBankCode": "SBIN0001234",
}
PAPERS = ("PASSPORT", "VISA", "LABOUR", "EID", "INSURANCE")  # required, with an expiry date


def to_evisa(client: TestClient, h: dict[str, str], db: Session, visit_id: int, **extra: object) -> dict:
    """Move to E-Visa with everything filled, and the documents the last step needs already there."""
    row = db.get(VisitVisa, visit_id)
    assert row is not None
    for k, val in {"company": "Sabin Plastic", "department": "PRODUCTION", "designation": "HELPER"}.items():
        setattr(row, k, getattr(row, k) or val)
    row.joining_date = row.joining_date or date(2026, 11, 12)
    db.flush()
    assert client.put(f"{V}/{visit_id}/joining-form", json=FORM, headers=h).status_code == 200
    r = client.post(f"{V}/{visit_id}/e-visa", json={"category": "B", **extra}, headers=h)
    assert r.status_code == 200, r.text
    add_papers(db, visit_id)
    return r.json()


def add_papers(db: Session, visit_id: int, *codes: str) -> None:
    for t in db.scalars(select(FileType).where(FileType.code.in_(codes or PAPERS))):
        db.add(
            StoredFile(
                file_type_id=t.id, visit_visa_id=visit_id, doc_number=f"{t.code}-1", expiry_date=date(2028, 12, 1),
                storage_key=f"employees/T{visit_id}/{t.code}", original_name="a.pdf", is_current=True,
                content_type="application/pdf", size_bytes=9, status="ready", uploaded_on=date(2026, 11, 27),
            )
        )  # fmt: skip
    db.flush()


def _visit(client: TestClient, h: dict[str, str], **extra: object) -> dict:
    body = {
        "fullName": "Amarjit Singh",
        "homeState": "PUNJAB",
        "visaInDate": "2026-10-10",
        "visaExpiryDate": "2026-12-16",
        "company": "Sabin Plastic",
        "division": "Plastic",
        "department": "PRODUCTION",
        "designation": "HELPER",
        "joiningDate": "2026-11-12",
        **extra,
    }
    r = client.post(V, json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


def test_visit_visa_add_edit_delete(client: TestClient, as_hr: dict[str, str], db: Session) -> None:
    assert client.get(f"{V}/next-code", headers=as_hr).json()["code"] == "SPV001"
    v = _visit(client, as_hr)
    assert v["code"] == "SPV001" and v["stage"] == "open" and v["remainingDays"] == 19  # today is 2026-11-27
    assert _visit(client, as_hr, code="spv200", fullName="Rahul MK")["code"] == "SPV200"
    assert client.get(f"{V}/next-code", headers=as_hr).json()["code"] == "SPV201"
    assert (
        client.post(V, json={"fullName": "X", "code": "SPV200", "division": "SIGN"}, headers=as_hr).status_code == 409
    )
    body = {"fullName": "Amarjit Singh", "visaStatus": "old_company_visa", "division": "PLASTIC"}
    r = client.put(f"{V}/{v['id']}", json=body, headers=as_hr)
    assert r.status_code == 200 and r.json()["visaStatus"] == "old_company_visa" and r.json()["code"] == "SPV001"
    assert [x["fullName"] for x in client.get(V, params={"q": "rahul"}, headers=as_hr).json()] == ["Rahul MK"]
    assert client.delete(f"{V}/{v['id']}", headers=as_hr).status_code == 204
    assert db.get(VisitVisa, v["id"]) is None
    assert client.put(f"{V}/1", json={"fullName": "X", "visaStatus": "tourist"}, headers=as_hr).status_code == 422


def test_visit_visa_needs_permission(client: TestClient, as_manager: dict[str, str]) -> None:
    assert client.get(V, headers=as_manager).status_code == 403
    assert client.get("/api/v1/cancellations", headers=as_manager).status_code == 403


def test_next_employee_number(client: TestClient, as_hr: dict[str, str]) -> None:
    get = lambda c: client.get("/api/v1/employees/next-number", params={"category": c}, headers=as_hr).json()["code"]  # noqa: E731
    assert get("A") == "SPE167" and get("B") == "SPW034" and get("C") == "SPP001"


def test_convert_visit_visa_to_employee(client: TestClient, as_hr: dict[str, str], db: Session) -> None:
    v = _visit(client, as_hr)
    cid = company_id(db, "SPL")
    dept = client.get("/api/v1/departments", params={"company_id": cid}, headers=as_hr).json()[0]
    emp = {
        "companyId": cid,
        "departmentId": dept["id"],
        "empNo": "SPW034",
        "firstName": "Amarjit",
        "lastName": "Singh",
        "category": "B",
        "joiningDate": "2026-11-12",
        "homeState": "PUNJAB",
    }
    # S, 2026-12-23: from visit visa straight to employee is not possible any more
    assert client.post(f"{V}/{v['id']}/convert", json=emp, headers=as_hr).status_code == 409
    to_evisa(client, as_hr, db, v["id"])
    r = client.post(f"{V}/{v['id']}/convert", json=emp, headers=as_hr)
    assert r.status_code == 201, r.text
    assert r.json()["empNo"] == "SPW034"
    row = db.get(VisitVisa, v["id"])
    assert row is not None and row.stage == "converted" and row.employee_id == r.json()["id"]
    # no longer in the open list, and cannot be converted or cancelled twice
    assert client.get(V, headers=as_hr).json() == []
    assert client.post(f"{V}/{v['id']}/convert", json={**emp, "empNo": "SPW035"}, headers=as_hr).status_code == 409
    assert client.post(f"{V}/{v['id']}/cancel", json={}, headers=as_hr).status_code == 409
    assert client.delete(f"{V}/{v['id']}", headers=as_hr).status_code == 409


def test_cancel_visit_visa(client: TestClient, as_hr: dict[str, str], db: Session) -> None:
    v = _visit(client, as_hr, comments="Did not pass medical")
    r = client.post(f"{V}/{v['id']}/cancel", json={"comments": "Went home"}, headers=as_hr)
    assert r.status_code == 201, r.text
    assert r.json()["waiting"] is False
    c = r.json()["cancelled"]
    assert c["source"] == "visit_visa" and c["empCode"] == "SPV001" and c["fullName"] == "Amarjit Singh"
    assert c["visaInDate"] == "2026-10-10" and c["visaExpiry"] == "2026-12-16" and c["visaStatus"] == "visit_visa"
    assert c["comments"] == "Did not pass medical\nWent home"
    assert [x["id"] for x in client.get("/api/v1/cancellations", params={"q": "amarjit"}, headers=as_hr).json()] == [
        c["id"]
    ]
    # undo: the visit visa reopens
    assert client.delete(f"/api/v1/cancellations/{c['id']}", headers=as_hr).status_code == 204
    row = db.get(VisitVisa, v["id"])
    assert row is not None and row.stage == "open"


def test_cancel_employee(client: TestClient, as_hr: dict[str, str], emp, db: Session) -> None:
    e = emp("SPE156")
    url = f"/api/v1/employees/{e.id}/cancel"
    assert client.post(url, json={"lastWorkingDay": "2000-01-01"}, headers=as_hr).status_code == 422
    body = {
        "lastWorkingDay": "2026-11-30",
        "residenceCancelDate": "2026-12-05",
        "maritalStatus": "MARRIED",
        "branch": "SHARJAH",
        "visaIssuanceEmirates": "SHARJAH",
        "workEmirates": "SHARJAH",
    }
    r = client.post(url, json=body, headers=as_hr)
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["source"] == "employee" and c["empCode"] == "SPE156" and c["employeeId"] == e.id
    assert c["passportNumber"] and c["company"] and c["category"] == e.category
    assert c["lastWorkingDay"] == "2026-11-30" and c["residenceCancelDate"] == "2026-12-05"
    assert c["branch"] == "SHARJAH" and "salaryBracket" not in c
    db.refresh(e)
    assert e.status == "left" and str(e.leaving_date) == "2026-11-30"
    assert client.post(url, json=body, headers=as_hr).status_code == 409
    # the former employee counts in the attrition chart's leavers, with both dates
    gone = [x for x in client.get("/api/v1/dashboard/leavers", headers=as_hr).json() if x["empCode"] == "SPE156"]
    assert gone == [
        {
            "empCode": "SPE156",
            "fullName": c["fullName"],
            "company": c["company"],
            "visaSponsor": c["visaSponsor"],
            "department": c["department"],
            "category": e.category,
            "joiningDate": c["joiningDate"],
            "lastWorkingDay": "2026-11-30",
        }
    ]
    # the number is not given out again
    nxt = client.get("/api/v1/employees/next-number", params={"category": "A"}, headers=as_hr).json()
    assert nxt["code"] == "SPE167"
    # edit the cancelled record, then undo it: the employee is active again
    r = client.put(f"/api/v1/cancellations/{c['id']}", json={**c, "comments": "Resigned"}, headers=as_hr)
    assert r.status_code == 422  # read-only fields are refused
    patch = {k: v for k, v in c.items() if k not in ("id", "source", "employeeId", "visitVisaId", "createdAt")}
    r = client.put(f"/api/v1/cancellations/{c['id']}", json={**patch, "comments": "Resigned"}, headers=as_hr)
    assert r.status_code == 200 and r.json()["comments"] == "Resigned"
    assert client.delete(f"/api/v1/cancellations/{c['id']}", headers=as_hr).status_code == 204
    db.refresh(e)
    assert e.status == "active" and e.leaving_date is None
    assert db.scalar(select(Cancellation).where(Cancellation.id == c["id"])) is None
    assert db.scalars(select(AuditLog.action).where(AuditLog.entity == "cancellation")).all() == ["update", "delete"]
    assert db.scalar(select(Employee.status).where(Employee.id == e.id)) == "active"


def test_load_visas_once(db: Session) -> None:
    from app import seed

    data = {
        "visitVisas": [
            {
                "code": "SPV186",
                "fullName": "Thasthageer",
                "visaInDate": "2026-10-01",
                "visaExpiryDate": "2026-12-27",
                "visaStatus": "visit_visa",
                "company": "SABIN PLASTIC WORKSHOP",
                "joiningDate": "",
                "convertedEmpNo": "",
            },
            {
                "code": "SPV192",
                "fullName": "Already Employee",
                "visaStatus": "visit_visa",
                "convertedEmpNo": "SPE156",
                "cancelled": True,
            },
            {
                "code": "SPV188",
                "fullName": "Ansar Mallick",
                "visaStatus": "visit_visa",
                "cancelled": True,
                "convertedEmpNo": "",
                "visaExpiryDate": "2026-12-06",
            },
        ],
        "cancellations": [
            {
                "empCode": "SPW040",
                "fullName": "Rajeshbhai Khant",
                "dateOfBirth": "1989-07-17",
                "gender": "MALE",
                "lastWorkingDay": "2020-07-16",
                "residenceCancelDate": "",
                "category": "B",
                "comments": "exit date",
            },
        ],
    }
    assert seed.load_visas(db, data) is True
    v = {x.code: x for x in db.scalars(select(VisitVisa))}
    assert v["SPV186"].stage == "open" and str(v["SPV186"].visa_expiry_date) == "2026-12-27"
    assert v["SPV192"].stage == "converted" and v["SPV192"].employee_id is not None
    assert v["SPV188"].stage == "cancelled"
    vc = db.scalars(select(Cancellation).where(Cancellation.source == "visit_visa")).one()
    assert vc.emp_code == "SPV188" and vc.visit_visa_id == v["SPV188"].id and str(vc.visa_expiry) == "2026-12-06"
    c = db.scalars(select(Cancellation).where(Cancellation.source == "employee")).one()
    assert c.source == "employee" and str(c.last_working_day) == "2020-07-16" and c.residence_cancel_date is None
    assert seed.load_visas(db, data) is False


def test_joining_form(client: TestClient, as_hr: dict[str, str]) -> None:
    v = _visit(client, as_hr)
    assert v["joiningForm"] is None
    form = FORM | {
        "visaType": "Employment",
        "visaIssuedAt": "Sharjah",
        "bankMode": "WPS",
        "bankName": "ADCB",
        "bankIban": "AE07 0331 2345 6789 0123 456",
        "dependants": [{"name": "Anu", "relation": "Wife", "age": "30", "profession": ""}],
        "homeBankCurrency": "INR",  # S, 2026-12-22: home country bank on the detail form
    }
    r = client.put(f"{V}/{v['id']}/joining-form", headers=as_hr, json=form)
    assert r.status_code == 200, r.text
    jf = r.json()["joiningForm"]
    assert jf["dateOfBirth"] == "1990-05-04" and jf["bankIban"] == "AE070331234567890123456"
    assert jf["dependants"][0]["relation"] == "Wife" and jf["homeBankCode"] == "SBIN0001234"
    # S, 2026-12-25: passport collected, Yes or No; it may be left open
    assert jf["passportCollected"] is None
    for answer in (True, False):
        r = client.put(f"{V}/{v['id']}/joining-form", headers=as_hr, json=form | {"passportCollected": answer})
        assert r.status_code == 200 and r.json()["joiningForm"]["passportCollected"] is answer
    # saving the visit visa details keeps the form
    again = client.get(f"{V}/{v['id']}", headers=as_hr).json()
    assert again["joiningForm"]["visaType"] == "Employment"
    # a wrong IBAN is refused
    bad = client.put(f"{V}/{v['id']}/joining-form", headers=as_hr, json=FORM | {"bankIban": "AE070331234567890123457"})
    assert bad.status_code == 422


def test_joining_form_mandatory_fields(client: TestClient, as_hr: dict[str, str], db: Session) -> None:
    """S, 2026-12-24: the page marks the mandatory fields with a *, and the form is saved only with all of them. The
    home country bank details are mandatory only for SPW and SPP, which is chosen on the move to E-Visa."""
    v = _visit(client, as_hr)
    path = f"{V}/{v['id']}"
    bank = {"homeBankAccountNo", "homeBankName", "homeBankCode"}
    everyone = {k: x for k, x in FORM.items() if k not in bank}
    fields = client.get(f"{path}/joining-form/fields", headers=as_hr).json()
    assert set(fields["required"]) == set(everyone) and set(fields["workersOnly"]) == bank
    for field in everyone:
        r = client.put(f"{path}/joining-form", json={k: x for k, x in FORM.items() if k != field}, headers=as_hr)
        assert r.status_code == 422 and "mandatory" in r.json()["error"]["message"], field
    r = client.put(f"{path}/joining-form", json=FORM | {"homeAddress": "   "}, headers=as_hr)
    assert r.status_code == 422 and r.json()["error"]["message"] == "Fill in the mandatory fields: home address."

    def form_need() -> dict:
        return next(n for n in client.get(path, headers=as_hr).json()["needs"] if n["key"] == "form")

    # a form saved earlier with one of them empty is not enough for E-Visa any more
    row = db.get(VisitVisa, v["id"])
    assert row is not None
    row.joining_form = {"gender": "Male"}
    db.flush()
    assert not form_need()["done"] and form_need()["detail"].startswith("Missing: date of birth, marital status")
    # without the bank details: saved, and fine for SPE, but not for SPW or SPP
    assert client.put(f"{path}/joining-form", json=everyone, headers=as_hr).status_code == 200
    assert form_need()["done"] and form_need()["detail"] == ""
    for category, prefix in (("B", "SPW"), ("C", "SPP")):
        r = client.post(f"{path}/e-visa", json={"category": category}, headers=as_hr)
        assert r.status_code == 409 and f"Mandatory for {prefix}: home country bank" in r.json()["error"]["message"]
    assert client.post(f"{path}/e-visa", json={"category": "A"}, headers=as_hr).status_code == 200
    fields = client.get(f"{path}/joining-form/fields", headers=as_hr).json()
    assert set(fields["required"]) == set(everyone) and fields["workersOnly"] == []
    # changed to a worker later: the same rule
    assert client.post(f"{path}/e-visa", json={"category": "B"}, headers=as_hr).status_code == 409
    assert client.put(f"{path}/joining-form", json=FORM, headers=as_hr).status_code == 200
    assert client.post(f"{path}/e-visa", json={"category": "B"}, headers=as_hr).status_code == 200
    fields = client.get(f"{path}/joining-form/fields", headers=as_hr).json()
    assert set(fields["required"]) == set(FORM) and fields["workersOnly"] == []
    assert client.put(f"{path}/joining-form", json=everyone, headers=as_hr).status_code == 422


def test_next_number_ignores_longer_prefixes(client: TestClient, as_hr: dict[str, str], db: Session) -> None:
    """S, 2026-12-22: a KSA code like SPWC001 made the next UAE worker number SPW0034 instead of SPW034."""
    from app.services.visas import _next

    assert _next(["SPW230", "SPWC001", "SPW010"], "SPW") == "SPW231"
    assert _next(["SPWC001"], "SPW") == "SPW001"
