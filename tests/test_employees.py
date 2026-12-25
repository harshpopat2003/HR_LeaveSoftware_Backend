from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditLog, Cancellation, Department, VisitVisa
from tests.conftest import company_id


def _dept(db: Session, code: str, name: str) -> int:
    d = db.scalar(select(Department.id).where(Department.company_id == company_id(db, code), Department.name == name))
    assert d is not None
    return d


def new_employee(db: Session, **over: object) -> dict[str, object]:
    body: dict[str, object] = {
        "companyId": company_id(db, "SPL"),
        "departmentId": _dept(db, "SPL", "Production"),
        "empNo": "SPW900",
        "firstName": "Test",
        "lastName": "Person",
        "category": "B",
        "joiningDate": "2024-05-01",
        "ticketEligible": True,
        "documents": [{"docType": "passport", "docNumber": "P1", "expiryDate": "2027-01-10"}],
    }
    body.update(over)
    return body


def test_list_paginates_filters_and_sorts(client: TestClient, as_hr: dict[str, str], db: Session) -> None:
    r = client.get("/api/v1/employees?size=5&page=2", headers=as_hr).json()
    assert r["total"] == 23 and r["page"] == 2 and len(r["items"]) == 5
    spl = client.get(f"/api/v1/employees?company_id={company_id(db, 'SPL')}&size=100", headers=as_hr).json()
    assert spl["total"] == 9
    b = client.get("/api/v1/employees?category=B&size=100", headers=as_hr).json()
    assert b["total"] == 12 and all(x["category"] == "B" for x in b["items"])
    q = client.get("/api/v1/employees?q=spw01", headers=as_hr).json()
    assert {x["empNo"] for x in q["items"]} == {"SPW010", "SPW011", "SPW013"}
    newest = client.get("/api/v1/employees?sort=-joining_date&size=1", headers=as_hr).json()["items"][0]
    assert newest["empNo"] == "SPE165"
    assert client.get("/api/v1/employees?size=1000", headers=as_hr).status_code == 422
    assert client.get("/api/v1/employees?sort=password", headers=as_hr).status_code == 422


def test_employee_shape(client: TestClient, as_hr: dict[str, str], emp) -> None:
    e = client.get(f"/api/v1/employees/{emp('SPW013').id}", headers=as_hr).json()
    assert (
        e["fullName"].startswith(e["firstName"])
        and e["company"]["code"] == "SPL"
        and e["department"]["name"] == "Production"
    )
    assert e["service"] == "15 years 2 months"
    docs = {d["docType"]: d for d in e["documents"]}
    assert docs["emirates_id"]["level"] == "soon" and docs["emirates_id"]["daysLeft"] == 31
    assert docs["passport"]["level"] == "ok"


def test_create_employee_with_documents(client: TestClient, as_hr: dict[str, str], db: Session) -> None:
    r = client.post("/api/v1/employees", json=new_employee(db), headers=as_hr)
    assert r.status_code == 201, r.text
    e = r.json()
    assert e["empNo"] == "SPW900" and e["status"] == "active" and e["documents"][0]["docNumber"] == "P1"
    assert db.scalar(
        select(AuditLog).where(
            AuditLog.entity == "employee", AuditLog.entity_id == e["id"], AuditLog.action == "create"
        )
    )


def test_create_rejects_bad_input(client: TestClient, as_hr: dict[str, str], db: Session) -> None:
    url = "/api/v1/employees"
    dup = client.post(url, json=new_employee(db, empNo="spw013"), headers=as_hr)
    assert dup.status_code == 409 and "already used" in dup.json()["error"]["message"]
    wrong_dept = client.post(url, json=new_employee(db, departmentId=_dept(db, "SSG", "Production")), headers=as_hr)
    assert wrong_dept.status_code == 422 and "department" in wrong_dept.json()["error"]["message"]
    assert client.post(url, json=new_employee(db, category="D"), headers=as_hr).status_code == 422
    assert client.post(url, json=new_employee(db, firstName=""), headers=as_hr).status_code == 422
    assert client.post(url, json=new_employee(db, email="not-an-email"), headers=as_hr).status_code == 422
    assert client.post(url, json=new_employee(db, empNo="bad no!"), headers=as_hr).status_code == 422
    left = client.post(url, json=new_employee(db, status="left"), headers=as_hr)
    assert left.status_code == 422 and "leaving date" in left.json()["error"]["message"]
    before = client.post(url, json=new_employee(db, leavingDate="2020-01-01"), headers=as_hr)
    assert before.status_code == 422
    twice = new_employee(db, documents=[{"docType": "passport", "expiryDate": "2030-01-01"}] * 2)
    assert client.post(url, json=twice, headers=as_hr).status_code == 422
    assert client.post(url, json=new_employee(db, companyId=99999), headers=as_hr).status_code in (404, 422)


def test_update_employee(client: TestClient, as_hr: dict[str, str], emp, db: Session) -> None:
    e = emp("SPE156")
    url = f"/api/v1/employees/{e.id}"
    r = client.patch(url, json={"designation": "Senior Accountant", "mobile": "+971500000000"}, headers=as_hr)
    assert r.status_code == 200 and r.json()["designation"] == "Senior Accountant"
    log = db.scalar(
        select(AuditLog).where(AuditLog.entity == "employee", AuditLog.entity_id == e.id, AuditLog.action == "update")
    )
    assert log is not None and log.after == {"designation": "Senior Accountant", "mobile": "+971500000000"}
    # move to another company: the department must move too
    ssg = company_id(db, "SSG")
    assert client.patch(url, json={"companyId": ssg}, headers=as_hr).status_code == 422
    moved = client.patch(url, json={"companyId": ssg, "departmentId": _dept(db, "SSG", "Quality")}, headers=as_hr)
    assert moved.status_code == 200 and moved.json()["company"]["code"] == "SSG"
    assert client.patch(url, json={"empNo": "SPW013"}, headers=as_hr).status_code == 409
    assert client.patch(url, json={"firstName": None}, headers=as_hr).status_code == 422
    left = client.patch(url, json={"status": "left", "leavingDate": "2026-11-30"}, headers=as_hr)
    assert left.status_code == 200 and left.json()["status"] == "left"
    assert client.get("/api/v1/employees/999999", headers=as_hr).status_code == 404


def test_search_returns_hr_view(client: TestClient, as_manager: dict[str, str]) -> None:
    hits = client.get("/api/v1/employees/search?q=SPW013", headers=as_manager).json()
    assert hits[0]["empNo"] == "SPW013"
    h = hits[0]
    assert h["department"] == "Production" and h["annualRemaining"] == 14.0
    assert h["lastLeave"]["leaveType"] == "annual" and h["lastLeave"]["days"] == 60
    assert h["ticket"]["nextDue"] == "2027-09-05"
    by_name = client.get("/api/v1/employees/search?q=srini", headers=as_manager).json()
    assert {h["empNo"] for h in by_name} == {"SPE156", "SPW008"}
    typo = client.get("/api/v1/employees/search?q=srinivasan palanipilai", headers=as_manager).json()
    assert typo and typo[0]["empNo"] == "SPE156"
    assert client.get("/api/v1/employees/search?q=", headers=as_manager).status_code == 422


def test_summary_balances_and_stats(client: TestClient, as_manager: dict[str, str], emp) -> None:
    eid = emp("SPW013").id
    s = client.get(f"/api/v1/employees/{eid}/summary", headers=as_manager).json()
    annual = s["balances"][0]
    assert annual == {
        "leaveType": "annual",
        "entitled": 60.0,
        "used": 46,
        "pending": 0,
        "adjusted": 0.0,
        "remaining": 14.0,
        "period": "2025-09-05 to 2027-09-04",
        "periodStart": "2025-09-05",
        "periodEnd": "2027-09-04",
    }
    assert s["ticket"]["nextDue"] == "2027-09-05" and s["nextLeavePlan"] == "2027-10-20"
    assert client.get(f"/api/v1/employees/{eid}/balances", headers=as_manager).json()[0] == annual
    st = client.get(f"/api/v1/employees/{eid}/stats", headers=as_manager).json()
    assert st["byYear"][0]["year"] == 2011 and st["byYear"][-1]["year"] == 2026
    assert len(st["last12Months"]) == 12 and st["last12Months"][-1]["month"] == "2026-11"
    assert st["byType"]["annual"] > 0 and st["byStatus"]["approved"] > 0


def test_departments(client: TestClient, as_hr: dict[str, str], as_manager: dict[str, str], db: Session) -> None:
    spl = company_id(db, "SPL")
    deps = client.get(f"/api/v1/departments?company_id={spl}", headers=as_manager).json()
    assert {d["name"] for d in deps} >= {"Production", "Maintenance"}
    r = client.post("/api/v1/departments", json={"companyId": spl, "name": "IT"}, headers=as_hr)
    assert r.status_code == 201
    assert client.post("/api/v1/departments", json={"companyId": spl, "name": "IT"}, headers=as_hr).status_code == 409
    did = r.json()["id"]
    off = client.patch(f"/api/v1/departments/{did}", json={"isActive": False}, headers=as_hr)
    assert off.status_code == 200 and off.json()["isActive"] is False
    assert did not in [d["id"] for d in client.get("/api/v1/departments", headers=as_hr).json()]
    assert did in [d["id"] for d in client.get("/api/v1/departments?include_inactive=true", headers=as_hr).json()]
    assert client.patch("/api/v1/departments/999999", json={"name": "x"}, headers=as_hr).status_code == 404
    assert (
        client.post("/api/v1/departments", json={"companyId": spl, "name": "IT2"}, headers=as_manager).status_code
        == 403
    )


MASTER_FIELDS = {
    "legalName": "Test Kumar Person",
    "dateOfBirth": "1990-04-02",
    "visaSponsor": "SABIN PLASTIC-DXB",
    "division": "PLASTIC",
    "visaFileNumber": "201/2024/1234567",
    "personCode": "10012345678901",
    "insuranceCategory": "Basic",
    "insuranceNumber": "MED-55443",
    "insuranceIssuer": "Daman",
    "homeState": "KERALA",
    "religion": "HINDU",
    "family": "1+2",
    "foodPreference": "VEG",
}


def test_master_sheet_fields_and_new_documents(
    client: TestClient, as_hr: dict[str, str], as_manager: dict[str, str], db: Session
) -> None:
    docs = [
        {"docType": "residence_visa", "docNumber": "784199012345678", "expiryDate": "2027-03-01"},
        {"docType": "work_permit", "docNumber": "137349439", "expiryDate": "2026-07-01"},
    ]
    r = client.post("/api/v1/employees", json=new_employee(db, documents=docs, **MASTER_FIELDS), headers=as_hr)
    assert r.status_code == 201, r.text
    e = r.json()
    assert {k: e[k] for k in MASTER_FIELDS} == MASTER_FIELDS
    assert e["fullName"] == "Test Kumar Person"  # the full name from the master wins over first + last
    labels = {d["docType"]: d["label"] for d in e["documents"]}
    assert labels == {"residence_visa": "Residence visa", "work_permit": "Work permit"}
    # religion is personal: the manager role sees everything else but not that
    seen = client.get(f"/api/v1/employees/{e['id']}", headers=as_manager).json()
    assert seen["religion"] == "" and seen["visaSponsor"] == "SABIN PLASTIC-DXB"
    summary = client.get(f"/api/v1/employees/{e['id']}/summary", headers=as_manager).json()
    assert summary["employee"]["religion"] == ""
    patched = client.patch(
        f"/api/v1/employees/{e['id']}", json={"visaSponsor": "OWN VISA", "division": "TRADING"}, headers=as_hr
    ).json()
    assert patched["visaSponsor"] == "OWN VISA" and patched["division"] == "TRADING"
    assert (patched["insuranceCategory"], patched["insuranceNumber"], patched["insuranceIssuer"]) == (
        "Basic",
        "MED-55443",
        "Daman",
    )
    # found by the full name, and the search result shows the visa sponsor
    hits = client.get("/api/v1/employees/search?q=kumar person", headers=as_hr).json()
    assert hits[0]["empNo"] == "SPW900" and hits[0]["visaSponsor"] == "OWN VISA" and hits[0]["division"] == "TRADING"


def test_sort_by_company(client: TestClient, as_hr: dict[str, str]) -> None:
    names = [
        x["company"]["name"]
        for x in client.get("/api/v1/employees?sort=company&size=100", headers=as_hr).json()["items"]
    ]
    assert names == sorted(names)
    last = client.get("/api/v1/employees?sort=-company&size=1", headers=as_hr).json()["items"][0]
    assert last["company"]["name"] == max(names)


def test_update_employees_from_master(db: Session) -> None:
    from app.models import Employee
    from app.seed import update_employees

    e = db.scalar(select(Employee).where(Employee.emp_no == "SPW004"))
    assert e is not None
    data = {
        "employees": [
            {
                "empNo": "SPW004",
                "company": e.company.name,
                "department": "Fabrication",
                "division": "SIGN",
                "designation": "CARPENTER",
                "gender": "Male",
                "maritalStatus": "Married",
            },
            {"empNo": "NOPE", "company": "X", "department": "Y"},
        ]
    }
    assert update_employees(db, data) == {"employees": 1, "changed": 1, "not_found": 1}
    db.refresh(e)
    assert (e.designation, e.marital_status, e.department.name) == ("CARPENTER", "Married", "Fabrication")
    assert update_employees(db, data)["changed"] == 0  # running it again changes nothing


def test_bank_details(client: TestClient, db: Session, as_hr: dict[str, str], as_manager: dict[str, str]) -> None:
    from app.models import Employee
    from app.seed import load_bank_details

    hr, mgr = as_hr, as_manager
    e = db.scalar(select(Employee).where(Employee.emp_no == "SPW004"))
    assert e is not None
    url = f"/api/v1/employees/{e.id}"
    # a valid UAE IBAN, spaces removed
    r = client.patch(
        url, headers=hr, json={"bankMode": "WPS", "bankName": "ADCB", "bankIban": "AE07 0331 2345 6789 0123 456"}
    )
    assert r.status_code == 200, r.text
    assert (r.json()["bankMode"], r.json()["bankIban"]) == ("WPS", "AE070331234567890123456")
    # managers don't see bank details
    assert client.get(url, headers=mgr).json()["bankIban"] == ""
    # a typing mistake in the IBAN is refused, a salary card number is accepted, NA clears it
    assert client.patch(url, headers=hr, json={"bankIban": "AE070331234567890123457"}).status_code == 422
    assert client.patch(url, headers=hr, json={"bankIban": "AE07033123"}).status_code == 422
    assert client.patch(url, headers=hr, json={"bankIban": "5331910104471098"}).json()["bankIban"] == "5331910104471098"
    assert client.patch(url, headers=hr, json={"bankIban": "NA"}).json()["bankIban"] == ""
    # loading from the sheet
    data = {
        "bank": [{"empNo": "SPW004", "mode": "Cash", "bankName": "Not Applicable", "iban": "NA"}, {"empNo": "NOPE"}]
    }
    db.expire_all()
    assert load_bank_details(db, data) == {"employees": 1, "changed": 1, "not_found": 1}
    assert load_bank_details(db, data)["changed"] == 0


def test_home_bank_details(client: TestClient, db: Session, as_hr: dict[str, str], as_manager: dict[str, str]) -> None:
    from app.models import Employee
    from app.seed import load_home_bank_details

    e = db.scalar(select(Employee).where(Employee.emp_no == "SPW004"))
    assert e is not None
    url = f"/api/v1/employees/{e.id}"
    body = {
        "homeBankAccountNo": "27701000005137",
        "homeBankHolder": "AMEENA BIWI",
        "homeBankName": "INDIAN OVERSEAS BANK",
        "homeBankBranch": "VEERACHOLAN",
        "homeBankCode": "IOBA0000277",
        "homeBankCurrency": "INR",
    }
    r = client.patch(url, headers=as_hr, json=body)
    assert r.status_code == 200, r.text
    assert {k: r.json()[k] for k in body} == body
    # private: managers don't see it
    assert client.get(url, headers=as_manager).json()["homeBankAccountNo"] == ""
    # loading from the sheet
    data = {"homeBank": [{"empNo": "SPW004", "accountNo": "1", "currency": "INR"}, {"empNo": "NOPE"}]}
    db.expire_all()
    assert load_home_bank_details(db, data) == {"employees": 1, "changed": 1, "not_found": 1}
    assert load_home_bank_details(db, data)["changed"] == 0
    db.expire_all()
    assert client.get(url, headers=as_hr).json()["homeBankHolder"] == ""


def test_employee_detail_form(
    client: TestClient, db: Session, as_hr: dict[str, str], as_manager: dict[str, str]
) -> None:
    from app.models import Employee

    e = db.scalar(select(Employee).where(Employee.emp_no == "SPW004"))
    assert e is not None
    url = f"/api/v1/employees/{e.id}"
    body = {
        "emergencyContact1": "+91 98765 43210",
        "medicalAlerts": "Asthma",
        "visaType": "Employment",
        "visaIssuedAt": "Sharjah",
        "homeAddress": "12 Main Road",
        "homeCityCountry": "682001, Kochi, India",
        "bankAddress": "Al Qasimia, Sharjah",
        "documentsSubmitted": "Passport copy, photos",
        "passportCollected": False,
        "dependants": [{"name": "Anu", "relation": "Wife", "age": "34", "profession": "Teacher"}],
    }
    r = client.patch(url, headers=as_hr, json=body)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["medicalAlerts"] == "Asthma" and got["dependants"][0]["relation"] == "Wife"
    assert got["passportCollected"] is False
    # managers don't see the private ones; whether the company has the passport is for everyone who sees the employee
    m = client.get(url, headers=as_manager).json()
    assert m["medicalAlerts"] == "" and m["dependants"] == [] and m["passportCollected"] is False
    # at most 10 dependants
    many = {"dependants": [{"name": f"x{i}"} for i in range(11)]}
    assert client.patch(url, headers=as_hr, json=many).status_code == 422


def test_leave_salary_eligible(client: TestClient, db: Session, as_hr_manager: dict[str, str]) -> None:
    # set by the rule when not given: no leave salary for SPE001, SPE003 and Emirati staff
    r = client.post("/api/v1/employees", json=new_employee(db), headers=as_hr_manager)
    assert r.status_code == 201 and r.json()["leaveSalaryEligible"] is True
    r = client.post(
        "/api/v1/employees", json=new_employee(db, empNo="SPW901", nationality="EMIRATI"), headers=as_hr_manager
    )
    assert r.json()["leaveSalaryEligible"] is False
    r = client.post("/api/v1/employees", json=new_employee(db, empNo="SPE003"), headers=as_hr_manager)
    assert r.json()["leaveSalaryEligible"] is False
    body = new_employee(db, empNo="SPW902", division="EMIRATI", leaveSalaryEligible=True)
    r = client.post("/api/v1/employees", json=body, headers=as_hr_manager)
    assert r.json()["leaveSalaryEligible"] is True  # what the HR manager chose wins
    # the HR manager can change it; it cannot be emptied
    url = f"/api/v1/employees/{r.json()['id']}"
    assert (
        client.patch(url, json={"leaveSalaryEligible": False}, headers=as_hr_manager).json()["leaveSalaryEligible"]
        is False
    )
    assert client.patch(url, json={"leaveSalaryEligible": None}, headers=as_hr_manager).status_code == 422


def test_hr_leaves_leave_salary_to_the_rule(client: TestClient, db: Session, as_hr: dict[str, str]) -> None:
    body = new_employee(db, empNo="SPW903", nationality="EMIRATI", leaveSalaryEligible=True)
    r = client.post("/api/v1/employees", json=body, headers=as_hr)
    assert r.status_code == 201 and r.json()["leaveSalaryEligible"] is False


def test_last_increment_date(client: TestClient, as_hr_manager: dict[str, str], emp) -> None:
    e = emp("SPE156")
    url = f"/api/v1/employees/{e.id}"
    day = (e.joining_date + timedelta(days=1)).isoformat()
    r = client.patch(url, json={"lastIncrementDate": day}, headers=as_hr_manager)
    assert r.status_code == 200, r.text
    assert r.json()["lastIncrementDate"] == day
    assert client.get(url, headers=as_hr_manager).json()["lastIncrementDate"] == day
    before_joining = client.patch(url, json={"lastIncrementDate": "1990-01-01"}, headers=as_hr_manager)
    assert before_joining.status_code == 422


def test_employee_number_is_never_used_twice(client: TestClient, as_hr: dict[str, str], emp, db: Session) -> None:  # type: ignore[no-untyped-def]
    """S, 2026-12-25: not when adding, not when editing, and cancelled visas count too."""
    e = emp("SPW013")
    url = f"/api/v1/employees/{e.id}"

    def check(no: str, **q: object) -> dict:
        q = {"emp_no": no, "category": "B", "employee_id": e.id} | q
        r = client.get("/api/v1/employees/number-check", params=q, headers=as_hr)
        assert r.status_code == 200, r.text
        return r.json()

    db.add(Cancellation(source="employee", emp_code="SPW450", full_name="Old Worker", category="B"))
    db.add(VisitVisa(code="SPV300", full_name="Given Before", stage="cancelled", emp_no="SPW451"))
    db.flush()
    # an employee, a cancelled visa (typed in small letters too), a number given at E-Visa before, a visit visa code
    for no, who in (
        ("SPW010", "Employee number SPW010 is already used by"),
        ("spw450", "Employee number spw450 is already used by Old Worker (cancelled visa)."),
        ("SPW451", "Employee number SPW451 is already used by Given Before (cancelled visa)."),
        ("SPV300", "already used by Given Before"),
    ):
        assert who in check(no)["taken"]
        r = client.patch(url, json={"empNo": no}, headers=as_hr)
        assert r.status_code == 409 and who in r.json()["error"]["message"]
        r = client.post("/api/v1/employees", json=new_employee(db, empNo=no), headers=as_hr)
        assert r.status_code == 409 and who in r.json()["error"]["message"]
    # their own number is fine, and the next free one counts the cancelled ones
    assert check("SPW013") == {"taken": "", "next": "SPW452"}
    assert client.patch(url, json={"empNo": "SPW013", "mobile": "+971500000001"}, headers=as_hr).status_code == 200
    assert check("SPWC001", country="KSA") == {"taken": "", "next": "SPWC001"}
    assert client.patch(url, json={"empNo": "SPW452"}, headers=as_hr).json()["empNo"] == "SPW452"
    assert check("SPW013")["taken"] == ""  # nobody has it now
    # a cancelled record cannot take someone's number either
    c = db.scalar(select(Cancellation).where(Cancellation.emp_code == "SPW450"))
    assert c is not None
    body = {"fullName": "Old Worker", "empCode": "SPW010"}
    r = client.put(f"/api/v1/cancellations/{c.id}", json=body, headers=as_hr)
    assert r.status_code == 409 and "SPW010 is already used" in r.json()["error"]["message"]


def test_a_visit_visa_code_is_not_an_employee_number(client: TestClient, as_hr: dict[str, str], db: Session) -> None:
    """S, 2026-12-25: the same check where a visit visa code is typed; a code that is not changed is left alone."""
    db.add(Cancellation(source="employee", emp_code="SPW450", full_name="Old Worker", category="B"))
    v = VisitVisa(code="SPV300", full_name="New Person", division="TRADING")
    db.add(v)
    db.flush()
    for no in ("SPW010", "spw450"):
        body = {"code": no, "fullName": "New Person", "division": "TRADING"}
        r = client.post("/api/v1/visit-visas", json=body, headers=as_hr)
        assert r.status_code == 409 and f"Code {no.upper()} is already used by" in r.json()["error"]["message"], r.text
        r = client.put(f"/api/v1/visit-visas/{v.id}", json=body, headers=as_hr)
        assert r.status_code == 409 and f"Code {no.upper()} is already used by" in r.json()["error"]["message"], r.text
    body = {"code": "SPV300", "fullName": "New Person", "division": "TRADING", "mobile": "+971500000001"}
    assert client.put(f"/api/v1/visit-visas/{v.id}", json=body, headers=as_hr).status_code == 200


def test_a_former_employee_keeps_the_number(client: TestClient, as_hr: dict[str, str], emp, db: Session) -> None:  # type: ignore[no-untyped-def]
    e = emp("SPW013")
    r = client.post(f"/api/v1/employees/{e.id}/cancel", json={"lastWorkingDay": "2026-11-20"}, headers=as_hr)
    assert r.status_code == 201, r.text
    r = client.post("/api/v1/employees", json=new_employee(db, empNo="SPW013"), headers=as_hr)
    assert r.status_code == 409 and "(left the company)" in r.json()["error"]["message"]
    # editing the former employee's own record is not stopped by their own cancelled visa
    assert client.patch(f"/api/v1/employees/{e.id}", json={"empNo": "spw013"}, headers=as_hr).status_code == 200
