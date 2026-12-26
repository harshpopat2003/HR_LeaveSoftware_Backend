from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.main import app
from app.models import AuditLog, EmailQueue, Employee, LeaveRequest, LeaveType, User
from app.services import passports
from tests.conftest import LEAVE_FORM, STEP_ANSWERS, _headers, answered, approve_all


def _leave(db: Session, emp_no: str, status: str = "pending") -> LeaveRequest:
    from app.models import Employee

    lv = db.scalar(
        select(LeaveRequest)
        .join(Employee, Employee.id == LeaveRequest.employee_id)
        .where(Employee.emp_no == emp_no, LeaveRequest.status == status)
        .limit(1)
    )
    assert lv is not None
    return lv


def test_preview(client: TestClient, as_hr: dict[str, str], emp) -> None:
    e = emp("SPE156")
    ok = client.post(
        "/api/v1/leaves/preview",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "annual",
            "startDate": "2027-01-04",
            "endDate": "2027-01-08",
        },
        headers=as_hr,
    )
    assert ok.json() == {"ok": True, "errors": [], "warnings": [], "days": 5}
    long = client.post(
        "/api/v1/leaves/preview",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "emergency",
            "startDate": "2027-01-04",
            "endDate": "2027-01-20",
        },
        headers=as_hr,
    )
    assert long.json()["ok"] is True and long.json()["warnings"] == []  # emergency leave has no limit
    bad = client.post(
        "/api/v1/leaves/preview",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "annual",
            "startDate": "2027-01-08",
            "endDate": "2027-01-04",
        },
        headers=as_hr,
    )
    assert bad.json()["ok"] is False
    unknown = client.post(
        "/api/v1/leaves/preview",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "holiday",
            "startDate": "2027-01-04",
            "endDate": "2027-01-04",
        },
        headers=as_hr,
    )
    assert unknown.status_code == 422


def test_create_edit_approve_flow(
    client: TestClient, as_hr: dict[str, str], as_manager: dict[str, str], emp, db: Session
) -> None:
    e = emp("SPE156")
    r = client.post(
        "/api/v1/leaves",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "annual",
            "startDate": "2027-01-04",
            "endDate": "2027-01-08",
            "reason": "Family",
        },
        headers=as_hr,
    )
    assert r.status_code == 201, r.text
    lv = r.json()["leave"]
    assert (
        lv["status"] == "pending"
        and lv["days"] == 5
        and lv["leaveTypeName"] == "Annual leave"
        and lv["empNo"] == "SPE156"
    )
    url = f"/api/v1/leaves/{lv['id']}"
    edited = client.patch(url, json={"endDate": "2027-01-10"}, headers=as_hr)
    assert edited.status_code == 200 and edited.json()["leave"]["days"] == 7
    assert client.patch(url, json={"startDate": None}, headers=as_hr).status_code == 422
    # balance shows it as pending
    bal = client.get(f"/api/v1/employees/{e.id}/balances", headers=as_hr).json()
    assert bal[0]["pending"] == 0  # 2027 leave does not touch the 2026 period
    # S, 2026-12-12: the Manager approves at the end, after HR and Finance
    early = client.post(f"{url}/approve", json={"note": "OK", "step": "manager"}, headers=as_manager)
    assert early.status_code == 409 and "waiting for HR and Finance" in early.json()["error"]["message"]
    assert client.post(f"{url}/approve", json={}, headers=as_manager).status_code == 409
    approve_all_rest(client, db, lv["id"], "OK")
    # the manager cannot sign HR's part
    assert client.post(f"{url}/approve", json={"step": "hr"}, headers=as_manager).status_code == 409
    assert client.post(f"{url}/approve", json={"step": "boss"}, headers=as_manager).status_code == 422
    approved = client.post(f"{url}/approve", json={"note": "OK", "step": "manager"}, headers=as_manager)
    body = approved.json()
    steps = {x["step"]: x for x in body["approvals"]}
    assert steps["manager"]["status"] == "approved" and steps["manager"]["decidedBy"] == "Operations Manager"
    assert (
        body["status"] == "approved"
        and body["decidedBy"] == "Operations Manager"
        and body["decidedAt"]
        and body["decisionNote"] == "OK"
    )
    assert client.post(f"{url}/approve", headers=as_manager).status_code == 409
    assert client.post(f"{url}/reject", json={"note": "x"}, headers=as_manager).status_code == 409
    assert client.patch(url, json={"reason": "x"}, headers=as_hr).status_code == 409
    cancelled = client.post(f"{url}/cancel", json={"note": "Plans changed"}, headers=as_hr)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert client.post(f"{url}/cancel", headers=as_hr).status_code == 409
    actions = db.scalars(
        select(AuditLog.action)
        .where(AuditLog.entity == "leave_request", AuditLog.entity_id == lv["id"])
        .order_by(AuditLog.id)
    ).all()
    # HR and Finance answers are saved as updates before the last approval
    assert actions == ["create", "update", "update", "update", "approve", "cancel"]


def test_reject_needs_a_note(client: TestClient, as_hr: dict[str, str], db: Session) -> None:
    lv = _leave(db, "SPE160")
    assert client.post(f"/api/v1/leaves/{lv.id}/reject", json={"note": ""}, headers=as_hr).status_code == 422
    assert client.post(f"/api/v1/leaves/{lv.id}/reject", headers=as_hr).status_code == 422
    r = client.post(f"/api/v1/leaves/{lv.id}/reject", json={"note": "Busy period"}, headers=as_hr)
    assert r.status_code == 200 and r.json()["status"] == "rejected"


def test_overlap_is_refused(client: TestClient, as_hr: dict[str, str], emp) -> None:
    e = emp("SPW033")  # pending annual 2026-12-15 to 2027-02-12
    r = client.post(
        "/api/v1/leaves",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "emergency",
            "startDate": "2027-01-01",
            "endDate": "2027-01-02",
        },
        headers=as_hr,
    )
    assert r.status_code == 422 and "Overlaps" in r.json()["error"]["message"]
    before_joining = client.post(
        "/api/v1/leaves",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "other",
            "startDate": "2010-01-01",
            "endDate": "2010-01-02",
        },
        headers=as_hr,
    )
    assert before_joining.status_code == 422


def test_database_also_blocks_overlap(db: Session, emp) -> None:
    """Even if two requests slip past the check at the same moment, the exclusion constraint stops the second."""
    e = emp("SPE156")
    lt = db.scalar(select(LeaveType).where(LeaveType.code == "annual"))
    assert lt is not None
    db.add(
        LeaveRequest(
            employee_id=e.id,
            leave_type_id=lt.id,
            start_date=date(2027, 3, 1),
            end_date=date(2027, 3, 5),
            days=5,
            status="approved",
        )
    )
    db.flush()
    db.add(
        LeaveRequest(
            employee_id=e.id,
            leave_type_id=lt.id,
            start_date=date(2027, 3, 5),
            end_date=date(2027, 3, 6),
            days=2,
            status="pending",
        )
    )
    with pytest.raises(IntegrityError) as err:
        db.flush()
    assert "ex_leave_requests_no_overlap" in str(err.value)
    db.rollback()


def test_rejected_leave_does_not_block_dates(db: Session, emp) -> None:
    e = emp("SPE157")
    lt = db.scalar(select(LeaveType).where(LeaveType.code == "annual"))
    assert lt is not None
    db.add(
        LeaveRequest(
            employee_id=e.id,
            leave_type_id=lt.id,
            start_date=date(2027, 3, 1),
            end_date=date(2027, 3, 5),
            days=5,
            status="rejected",
        )
    )
    db.add(
        LeaveRequest(
            employee_id=e.id,
            leave_type_id=lt.id,
            start_date=date(2027, 3, 1),
            end_date=date(2027, 3, 5),
            days=5,
            status="pending",
        )
    )
    db.flush()


def test_lists_and_filters(client: TestClient, as_manager: dict[str, str], emp) -> None:
    all_ = client.get("/api/v1/leaves?size=500", headers=as_manager).json()
    assert all_["total"] == 69
    starts = [x["startDate"] for x in all_["items"]]
    assert starts == sorted(starts, reverse=True)
    pending = client.get("/api/v1/leaves?status=pending", headers=as_manager).json()
    assert pending["total"] == 4
    em = client.get("/api/v1/leaves?leave_type=emergency&size=100", headers=as_manager).json()
    assert em["total"] == 7 and {x["leaveType"] for x in em["items"]} == {"emergency"}
    dec = client.get("/api/v1/leaves?from=2026-12-01&to=2026-12-31", headers=as_manager).json()
    assert (
        all(x["startDate"] <= "2026-12-31" and x["endDate"] >= "2026-12-01" for x in dec["items"]) and dec["total"] >= 4
    )
    e = emp("SPW013")
    mine = client.get(f"/api/v1/employees/{e.id}/leaves", headers=as_manager).json()
    assert mine["total"] > 0 and {x["empNo"] for x in mine["items"]} == {"SPW013"}
    one = client.get(f"/api/v1/leaves/{mine['items'][0]['id']}", headers=as_manager)
    assert one.status_code == 200
    assert client.get("/api/v1/leaves/999999", headers=as_manager).status_code == 404
    assert client.get("/api/v1/leaves?status=unknown", headers=as_manager).status_code == 422


def test_approvals_queue(client: TestClient, as_manager: dict[str, str]) -> None:
    rows = client.get("/api/v1/approvals", headers=as_manager).json()
    assert [r["leave"]["empNo"] for r in rows] == ["SPW022", "SPE160", "SPW033", "SPE166"]
    assert rows[0]["balance"]["leaveType"] == "emergency"


def test_adjustments_change_the_balance(
    client: TestClient, as_hr: dict[str, str], as_manager: dict[str, str], emp
) -> None:
    e = emp("SPW013")
    url = f"/api/v1/employees/{e.id}/adjustments"
    assert (
        client.post(
            url, json={"leaveType": "annual", "days": 0, "effectiveDate": "2026-01-01", "reason": "x"}, headers=as_hr
        ).status_code
        == 422
    )
    assert (
        client.post(
            url, json={"leaveType": "annual", "days": 1.3, "effectiveDate": "2026-01-01", "reason": "x"}, headers=as_hr
        ).status_code
        == 422
    )
    assert (
        client.post(
            url, json={"leaveType": "annual", "days": 2, "effectiveDate": "2026-01-01", "reason": ""}, headers=as_hr
        ).status_code
        == 422
    )
    assert (
        client.post(
            url, json={"leaveType": "annual", "days": 2, "effectiveDate": "2001-01-01", "reason": "x"}, headers=as_hr
        ).status_code
        == 422
    )
    r = client.post(
        url,
        json={"leaveType": "annual", "days": 4.5, "effectiveDate": "2026-01-01", "reason": "Carried over by approval"},
        headers=as_hr,
    )
    assert r.status_code == 201 and r.json()["days"] == 4.5
    assert (
        client.post(
            url,
            json={"leaveType": "annual", "days": 1, "effectiveDate": "2026-01-01", "reason": "x"},
            headers=as_manager,
        ).status_code
        == 403
    )
    bal = client.get(f"/api/v1/employees/{e.id}/balances", headers=as_hr).json()[0]
    assert bal["adjusted"] == 4.5 and bal["remaining"] == 18.5
    assert [a["reason"] for a in client.get(url, headers=as_manager).json()] == ["Carried over by approval"]


def test_leave_types(client: TestClient, as_admin: dict[str, str], as_hr: dict[str, str], db: Session) -> None:
    assert [t["code"] for t in client.get("/api/v1/leave-types", headers=as_hr).json()] == [
        "annual",
        "emergency",
        "sick",
        "maternity",
        "other",
    ]
    r = client.post("/api/v1/leave-types", json={"code": "study", "name": "Study leave"}, headers=as_admin)
    assert r.status_code == 201
    assert (
        client.post("/api/v1/leave-types", json={"code": "study", "name": "Again"}, headers=as_admin).status_code == 409
    )
    assert (
        client.post("/api/v1/leave-types", json={"code": "Bad Code", "name": "x"}, headers=as_admin).status_code == 422
    )
    tid = r.json()["id"]
    off = client.patch(f"/api/v1/leave-types/{tid}", json={"isActive": False}, headers=as_admin)
    assert off.status_code == 200 and off.json()["isActive"] is False
    assert "study" not in [t["code"] for t in client.get("/api/v1/leave-types", headers=as_hr).json()]
    assert "study" in [t["code"] for t in client.get("/api/v1/leave-types?include_inactive=true", headers=as_hr).json()]
    annual = db.scalar(select(LeaveType.id).where(LeaveType.code == "annual"))
    assert client.patch(f"/api/v1/leave-types/{annual}", json={"isActive": False}, headers=as_admin).status_code == 409
    assert client.patch("/api/v1/leave-types/99999", json={"name": "x"}, headers=as_admin).status_code == 404


def test_leave_for_employee_who_left(client: TestClient, as_hr: dict[str, str], emp) -> None:
    e = emp("SPE157")
    client.patch(f"/api/v1/employees/{e.id}", json={"status": "left", "leavingDate": "2026-12-31"}, headers=as_hr)
    r = client.post(
        "/api/v1/leaves/preview",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "annual",
            "startDate": "2026-12-30",
            "endDate": "2027-01-02",
        },
        headers=as_hr,
    )
    body = r.json()
    assert body["ok"] is False and "leaving date" in body["errors"][0] and "marked left" in body["warnings"][-1]


def test_race_between_two_requests_returns_409(client: TestClient, as_hr: dict[str, str], emp, monkeypatch) -> None:
    """If the overlap check is passed by two requests at once, the database constraint answers with 409."""
    from app.rules import leave_rules as R
    from app.services import leaves as svc

    e = emp("SPW033")  # pending annual 2026-12-15 to 2027-02-12
    monkeypatch.setattr(svc, "validate", lambda *a, **k: R.Validation(True, [], [], 2))
    body = {"employeeId": e.id, **LEAVE_FORM, "leaveType": "other", "startDate": "2027-01-01", "endDate": "2027-01-02"}
    r = client.post("/api/v1/leaves", json=body, headers=as_hr)
    assert r.status_code == 409 and "overlaps" in r.json()["error"]["message"]


def approve_all_rest(client: TestClient, db: Session, leave_id: int, note: str):  # type: ignore[no-untyped-def]
    """HR and Finance approve (the Manager comes after them)."""
    r = None
    for user, step in (("hr1", "hr"), ("finance1", "finance")):
        r = client.post(
            f"/api/v1/leaves/{leave_id}/approve",
            json={"note": note, "step": step, **STEP_ANSWERS[step]},
            headers=_headers(db, user),
        )
        assert r.status_code == 200, r.text
    return r


def test_leave_without_return_date(
    client: TestClient, as_hr: dict[str, str], as_manager: dict[str, str], emp, db: Session
) -> None:
    from app.models import Employee

    busy = select(LeaveRequest.employee_id).where(LeaveRequest.end_date >= date(2026, 10, 1))
    e = db.scalar(select(Employee).where(Employee.status == "active", Employee.id.not_in(busy)).limit(1))
    assert e is not None
    body = {"employeeId": e.id, **LEAVE_FORM, "leaveType": "annual", "startDate": "2026-11-23"}
    pre = client.post("/api/v1/leaves/preview", json=body, headers=as_hr).json()
    assert pre["ok"] is True and pre["days"] == 5  # 23 to 27 Nov (today) so far
    r = client.post("/api/v1/leaves", json=body, headers=as_hr)
    assert r.status_code == 201, r.text
    lv = r.json()["leave"]
    assert lv["endDate"] is None and lv["days"] == 5
    answered(db, lv["id"], "approved")

    # nothing later can be added while the employee is not back
    later = client.post(
        "/api/v1/leaves",
        json={**body, "startDate": "2027-01-10", "endDate": "2027-01-12"},
        headers=as_hr,
    )
    assert later.status_code == 422 and "not back yet" in later.text
    other = db.scalar(
        select(Employee)
        .join(LeaveRequest, LeaveRequest.employee_id == Employee.id)
        .where(LeaveRequest.start_date > date(2026, 12, 1))
        .limit(1)
    )
    assert other is not None
    before = client.post(
        "/api/v1/leaves/preview",
        json={"employeeId": other.id, **LEAVE_FORM, "leaveType": "annual", "startDate": "2026-11-30"},
        headers=as_hr,
    ).json()
    assert before["ok"] is False and any("Give a return date" in x for x in before["errors"])

    # shown as on leave today
    answered(db, lv["id"], "pending")
    approve_all(client, db, lv["id"])
    away = client.get("/api/v1/dashboard/on-leave", headers=as_manager).json()
    assert any(x["id"] == lv["id"] and x["endDate"] is None for x in away)
    assert client.get("/api/v1/dashboard", headers=as_manager).status_code == 200

    # approved leave: only the return date can be added
    url = f"/api/v1/leaves/{lv['id']}"
    assert client.patch(url, json={"startDate": "2026-11-24"}, headers=as_hr).status_code == 409
    assert client.patch(f"/api/v1/leaves/{lv['id']}", json={"endDate": None}, headers=as_hr).status_code == 422
    done = client.patch(f"/api/v1/leaves/{lv['id']}", json={"endDate": "2026-12-05"}, headers=as_hr)
    assert done.status_code == 200, done.text
    saved = done.json()["leave"]
    assert (saved["endDate"], saved["days"], saved["status"]) == ("2026-12-05", 13, "approved")
    # once it has a return date, the approved leave is locked again
    assert client.patch(f"/api/v1/leaves/{lv['id']}", json={"endDate": "2026-12-06"}, headers=as_hr).status_code == 409


def test_company_ticket_on_leave(
    client: TestClient, as_hr: dict[str, str], as_manager: dict[str, str], emp, db: Session
) -> None:
    from app.models import AirTicket

    e = emp("SPW004")
    e.ticket_eligible = True
    db.flush()
    r = client.post(
        "/api/v1/leaves",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "annual",
            "startDate": "2026-03-02",
            "endDate": "2026-03-20",
        },
        headers=as_hr,
    )
    assert r.status_code == 201, r.text
    lv = r.json()["leave"]
    assert lv["ticketProvided"] is None and lv["ticketNote"] == ""
    url = f"/api/v1/leaves/{lv['id']}"

    def linked() -> AirTicket | None:
        return db.scalar(select(AirTicket).where(AirTicket.leave_id == lv["id"]))

    assert linked() is None
    approve_all(client, db, lv["id"])
    # HR records the ticket after approval: an air ticket is recorded on the leave's first day.
    r = client.patch(url, json={"ticketProvided": True, "ticketNote": "Dubai - Kochi return"}, headers=as_hr)
    assert r.status_code == 200, r.text
    assert r.json()["leave"]["ticketProvided"] is True and r.json()["leave"]["ticketNote"] == "Dubai - Kochi return"
    t = linked()
    assert t is not None and t.issued_on == date(2026, 3, 2) and t.note == "Dubai - Kochi return"
    hist = client.get(f"/api/v1/employees/{e.id}/tickets", headers=as_hr).json()
    assert hist["info"]["lastIssued"] == "2026-03-02"
    # Dates cannot change on an approved leave, only the ticket fields.
    assert client.patch(url, json={"ticketProvided": False, "reason": "x"}, headers=as_hr).status_code == 409
    r = client.patch(url, json={"ticketProvided": False, "ticketNote": "Own ticket"}, headers=as_hr)
    assert r.status_code == 200 and r.json()["leave"]["ticketProvided"] is False
    assert linked() is None
    client.patch(url, json={"ticketProvided": True}, headers=as_hr)
    assert linked() is not None
    # Cancelling the leave takes its ticket back off the record.
    assert client.post(f"{url}/cancel", json={"note": ""}, headers=as_hr).status_code == 200
    assert linked() is None


def test_ticket_not_recorded_for_ineligible(client: TestClient, as_hr: dict[str, str], emp, db: Session) -> None:
    from app.models import AirTicket

    e = emp("SPW004")
    e.ticket_eligible = False
    db.flush()
    r = client.post(
        "/api/v1/leaves",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "annual",
            "startDate": "2026-03-02",
            "endDate": "2026-03-06",
            "ticketProvided": True,
            "ticketNote": "One-off",
        },
        headers=as_hr,
    )
    assert r.status_code == 201 and r.json()["leave"]["ticketProvided"] is True
    assert db.scalar(select(AirTicket).where(AirTicket.leave_id == r.json()["leave"]["id"])) is None


def test_leave_form_fields(
    client: TestClient, as_hr: dict[str, str], as_manager: dict[str, str], emp, db: Session
) -> None:
    """The paper leave application form: HR fills it in; the later parts can be filled after approval."""
    e, alt = emp("SPE156"), emp("SPE157")
    body = {
        "employeeId": e.id,
        **LEAVE_FORM,
        "leaveType": "sick",
        "startDate": "2027-02-01",
        "endDate": "2027-02-03",
        "reason": "Fever",
        "contactHome": "+91 98765 43210",
        "contactAlternate": "+971 50 000 0000",
        "leaveSalaryRequested": False,
        "travelFrom": "Dubai",
        "travelTo": "Kochi",
        "supervisorName": "Ravi",
        "supervisorDesignation": "Accounts Manager",
        "alternateEmployeeId": alt.id,
        "lastWorkingDate": "2027-01-31",
        "rejoiningDate": "2027-02-04",
    }
    r = client.post("/api/v1/leaves", json=body, headers=as_hr)
    assert r.status_code == 201, r.text
    lv = r.json()["leave"]
    assert lv["leaveType"] == "sick" and lv["leaveTypeName"] == "Sick leave"
    assert lv["travelTo"] == "Kochi" and lv["alternateEmployee"] == f"SPE157 {alt.full_name}"
    approve_all(client, db, lv["id"])
    later = {
        "departureDate": "2027-02-01",
        "arrivalDate": "2027-02-03",
        "passportReleasedOn": "2027-01-30",
        "passportCollectedOn": "2027-02-04",
        "liabilitiesOutstanding": True,
        "liabilitiesNote": "Advance 500",
    }
    r = client.patch(f"/api/v1/leaves/{lv['id']}", json=later, headers=as_hr)
    assert r.status_code == 200, r.text
    assert r.json()["leave"]["liabilitiesNote"] == "Advance 500"
    # dates of an approved leave stay locked
    assert (
        client.patch(f"/api/v1/leaves/{lv['id']}", json={"startDate": "2027-02-02"}, headers=as_hr).status_code == 409
    )
    bad = client.patch(f"/api/v1/leaves/{lv['id']}", json={"arrivalDate": "2027-01-01"}, headers=as_hr)
    assert bad.status_code == 422
    body2 = body | {"startDate": "2027-03-01", "endDate": "2027-03-02", "alternateEmployeeId": e.id}
    assert client.post("/api/v1/leaves", json=body2, headers=as_hr).status_code == 422


def test_three_step_approval(
    client: TestClient, as_hr: dict[str, str], as_admin: dict[str, str], emp, db: Session, headers_for
) -> None:
    """HR, Finance and then the Manager approve (S, 2026-12-11/12). One rejection rejects; new dates start again."""
    e = emp("SPE156")
    body = {"employeeId": e.id, **LEAVE_FORM, "leaveType": "annual", "startDate": "2027-03-01", "endDate": "2027-03-05"}
    lv = client.post("/api/v1/leaves", json=body, headers=as_hr).json()["leave"]
    assert [x["status"] for x in lv["approvals"]] == ["waiting", "waiting", "waiting"]
    url = f"/api/v1/leaves/{lv['id']}"
    # HR signs its part from the leave form (no step given = every open step of the login)
    assert client.post(f"{url}/approve", json={}, headers=as_hr).status_code == 422  # ticket answer missing
    r = client.post(f"{url}/approve", json={"ticketProvided": False}, headers=as_hr).json()
    assert r["status"] == "pending" and [x["status"] for x in r["approvals"]] == ["approved", "waiting", "waiting"]
    assert [x["step"] for x in r["approvals"]] == ["hr", "finance", "manager"]
    # changing the dates of a pending leave clears the approvals
    r = client.patch(url, json={"endDate": "2027-03-06"}, headers=as_hr).json()["leave"]
    assert [x["status"] for x in r["approvals"]] == ["waiting", "waiting", "waiting"]
    # the listing is open to every approver
    assert client.get("/api/v1/approvals", headers=headers_for("finance1")).status_code == 200
    # Finance rejects: the whole leave is rejected with the reason
    r = client.post(
        f"{url}/reject", json={"note": "Payroll closed", "step": "finance"}, headers=headers_for("finance1")
    )
    assert r.status_code == 200
    out = r.json()
    assert out["status"] == "rejected" and out["decisionNote"] == "Payroll closed"
    assert out["approvals"][1]["status"] == "rejected" and out["approvals"][1]["note"] == "Payroll closed"
    assert client.post(f"{url}/approve", json={"ticketProvided": False}, headers=as_hr).status_code == 409
    # the administrator holds all three: one click signs them all
    lv2 = client.post(
        "/api/v1/leaves", json={**body, "startDate": "2027-04-01", "endDate": "2027-04-02"}, headers=as_hr
    ).json()["leave"]
    done = client.post(
        f"/api/v1/leaves/{lv2['id']}/approve",
        json={"ticketProvided": False, "liabilitiesOutstanding": False},
        headers=as_admin,
    ).json()
    assert done["status"] == "approved" and all(x["status"] == "approved" for x in done["approvals"])
    # a leave decided before the three steps shows none
    old = db.scalar(select(LeaveRequest).where(LeaveRequest.status == "approved", ~LeaveRequest.approvals.any()))
    if old is not None:
        assert client.get(f"/api/v1/leaves/{old.id}", headers=as_hr).json()["approvals"] == []


def test_each_login_signs_only_its_own_step(
    client: TestClient, as_hr: dict[str, str], as_admin: dict[str, str], emp, db: Session, headers_for
) -> None:
    """S: who approves is set per person on the Users page, apart from the role. Only the System Administrator can
    sign any step."""
    from app.models import User

    hr2 = db.scalar(select(User).where(User.username == "hr2"))
    assert hr2 is not None
    e = emp("SPE156")
    lv = client.post(
        "/api/v1/leaves",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "annual",
            "startDate": "2027-05-03",
            "endDate": "2027-05-04",
        },
        headers=as_hr,
    ).json()["leave"]
    url = f"/api/v1/leaves/{lv['id']}"
    # hr2 has the HR role but gives no leave approval: no approving, no Approvals list
    assert client.get(url, headers=headers_for("hr2")).json()["mySteps"] == []
    assert client.get("/api/v1/approvals", headers=headers_for("hr2")).status_code == 403
    # the administrator sets hr2 to approve as Finance: the role stays HR
    r = client.patch(f"/api/v1/users/{hr2.id}", json={"leaveApproval": "finance"}, headers=as_admin)
    assert r.status_code == 200 and r.json()["leaveApproval"] == "finance" and r.json()["role"]["key"] == "hr"
    assert client.get(url, headers=headers_for("hr2")).json()["mySteps"] == ["finance"]
    assert client.get(url, headers=headers_for("finance1")).json()["mySteps"] == ["finance"]
    assert client.get(url, headers=as_admin).json()["mySteps"] == ["hr", "finance"]  # the Manager comes last
    assert client.get("/api/v1/auth/me", headers=headers_for("hr2")).json()["approvesLeave"] is True
    # hr2 cannot sign the HR step, only Finance
    bad = client.post(f"{url}/approve", json={"step": "hr", "ticketProvided": False}, headers=headers_for("hr2"))
    assert bad.status_code == 403
    ok = client.post(f"{url}/approve", json={"liabilitiesOutstanding": False}, headers=headers_for("hr2"))
    assert ok.status_code == 200 and [x["status"] for x in ok.json()["approvals"]] == ["waiting", "approved", "waiting"]
    # an employee's own login cannot be set to approve
    spe = client.get("/api/v1/users", headers=as_admin).json()
    emp_login = next((u for u in spe if u["role"]["key"] == "employee"), None)
    if emp_login is not None:
        r = client.patch(f"/api/v1/users/{emp_login['id']}", json={"leaveApproval": "hr"}, headers=as_admin)
        assert r.status_code == 422


def test_hr_and_finance_fill_their_parts(
    client: TestClient, as_hr: dict[str, str], emp, db: Session, headers_for
) -> None:
    """HR gives the ticket and dates when approving; the date of rejoining can wait (a reminder shows once the
    person should be back), and the passport (S, 2026-12-25); passport collected comes later. Finance gives only the
    liabilities."""
    e = emp("SPE156")
    lv = client.post(
        "/api/v1/leaves",
        json={
            "employeeId": e.id,
            **LEAVE_FORM,
            "leaveType": "annual",
            "startDate": "2026-11-01",
            "endDate": "2026-11-05",
        },
        headers=as_hr,
    ).json()["leave"]
    url = f"/api/v1/leaves/{lv['id']}"
    fin = headers_for("finance1")
    r = client.post(
        url + "/approve",
        json={
            "step": "hr",
            "ticketProvided": False,
            "ticketNote": "Own ticket",
            "lastWorkingDate": "2026-10-31",
            "passportReleasedOn": "2026-10-31",
            "liabilitiesOutstanding": True,
        },
        headers=as_hr,
    ).json()
    assert r["lastWorkingDate"] == "2026-10-31" and r["ticketNote"] == "Own ticket"
    assert r["liabilitiesOutstanding"] is None  # HR cannot answer Finance's part
    bad = client.post(url + "/approve", json={"step": "finance"}, headers=fin)
    assert bad.status_code == 422
    r = client.post(
        url + "/approve",
        json={"step": "finance", "liabilitiesOutstanding": False, "passportCollectedOn": "2026-11-01"},
        headers=fin,
    ).json()
    assert r["status"] == "pending"
    assert r["passportReleasedOn"] == "2026-10-31" and r["passportCollectedOn"] is None  # the passport is HR's
    r = client.post(url + "/approve", json={"step": "manager"}, headers=headers_for("manager")).json()
    assert r["status"] == "approved"
    assert client.get(url, headers=fin).json()["myParts"] == ["finance"]
    # reminders: the leave ended, so HR fills the date of rejoining and the passport collected date
    hr_due = client.get("/api/v1/approvals/follow-ups", headers=as_hr).json()
    assert any(
        x["leave"]["id"] == lv["id"] and x["missing"] == ["Date of rejoining", "Passport collected"] for x in hr_due
    )
    # Finance cannot fill HR's part
    assert client.patch(url + "/parts/hr", json={"rejoiningDate": "2026-11-06"}, headers=fin).status_code == 403
    assert client.patch(url + "/parts/hr", json={"rejoiningDate": "2026-10-30"}, headers=as_hr).status_code == 422
    assert client.patch(url + "/parts/hr", json={"rejoiningDate": "2026-11-06"}, headers=as_hr).status_code == 200
    ok = client.patch(url + "/parts/hr", json={"passportCollectedOn": "2026-11-06"}, headers=as_hr)
    assert ok.status_code == 200 and ok.json()["passportCollectedOn"] == "2026-11-06"
    assert not any(
        x["leave"]["id"] == lv["id"] for x in client.get("/api/v1/approvals/follow-ups", headers=as_hr).json()
    )
    assert not any(x["leave"]["id"] == lv["id"] for x in client.get("/api/v1/approvals/follow-ups", headers=fin).json())


def test_saved_with_the_approval_or_not_at_all(
    client: TestClient, as_hr: dict[str, str], as_manager: dict[str, str], emp, db: Session
) -> None:
    """S, 2026-12-25: HR recorded a leave with "Approve (my part)" and forgot the ticket. The leave was saved, the
    approval was not, and the next try was refused as an overlap with it."""
    e = emp("SPE156")
    body = {"employeeId": e.id, **LEAVE_FORM, "leaveType": "annual", "startDate": "2027-01-20", "endDate": "2027-01-29"}
    db.commit()

    def saved() -> int:
        rows = db.scalars(select(LeaveRequest).where(LeaveRequest.employee_id == e.id)).unique().all()
        return sum(x.start_date.isoformat() == "2027-01-20" for x in rows)

    def own_session():  # type: ignore[no-untyped-def]
        """Like the running app: one session per request, closed at the end."""
        with Session(bind=db.connection(), join_transaction_mode="create_savepoint", autoflush=False) as s:
            yield s

    shared = app.dependency_overrides[get_db]
    app.dependency_overrides[get_db] = own_session
    r = client.post("/api/v1/leaves", json=body | {"decision": "approved"}, headers=as_hr)
    app.dependency_overrides[get_db] = shared
    assert r.status_code == 422 and "ticket" in r.json()["error"]["message"]
    assert saved() == 0
    mails = select(func.count()).select_from(EmailQueue)
    before = db.scalar(mails)
    full = body | {"decision": "approved", "ticketProvided": True, "passportReleasedOn": "2027-01-19"}
    r = client.post("/api/v1/leaves", json=full, headers=as_hr)
    assert r.status_code == 201, r.text
    lv = r.json()["leave"]
    assert {a["step"]: a["status"] for a in lv["approvals"]} == {
        "hr": "approved", "finance": "waiting", "manager": "waiting"
    }  # fmt: skip
    assert saved() == 1 and lv["passportReleasedOn"] == "2027-01-19"
    steps = db.scalars(select(EmailQueue.step).where(EmailQueue.leave_id == lv["id"])).all()
    assert set(steps) == {"finance"} and db.scalar(mails) == (before or 0) + len(steps)  # HR is not asked again

    # changing a waiting leave: the same, all or nothing
    url = f"/api/v1/leaves/{lv['id']}"
    r = client.patch(url, json={"endDate": "2027-01-30", "ticketProvided": None, "decision": "approved"}, headers=as_hr)
    assert r.status_code == 422
    assert client.get(url, headers=as_hr).json()["endDate"] == "2027-01-29"
    r = client.patch(url, json={"endDate": "2027-01-30", "decision": "approved"}, headers=as_hr)
    assert r.status_code == 200 and r.json()["leave"]["approvals"][0]["status"] == "approved"

    # someone who does not approve leave cannot slip an approval in; a head of department still comes first
    other = body | {"startDate": "2027-03-01", "endDate": "2027-03-05", "decision": "approved", "ticketProvided": False}
    u = db.scalars(select(User).where(User.username == "hr1")).one()
    u.leave_approval = None
    answered(db, lv["id"], "approved")
    assert client.post("/api/v1/leaves", json=other, headers=as_hr).status_code == 403
    u.leave_approval = "hr"
    from tests.test_heads import _free_employees, _make_head

    head = next(x for x in _free_employees(db, 2) if x.id != e.id)
    _make_head(db, head)
    e.heads = [head]
    db.commit()
    r = client.post("/api/v1/leaves", json=other, headers=as_hr)
    assert r.status_code == 409 and "head of department approves this leave first" in r.json()["error"]["message"]
    assert client.post("/api/v1/leaves", json=other | {"decision": None}, headers=as_hr).status_code == 201


def test_leave_salary_and_supervisor_are_mandatory(client: TestClient, as_hr, emp) -> None:
    """S, 2026-12-25: on all three leave forms. An approved leave from before can still be completed without them."""
    url = "/api/v1/leaves"
    dates = {"startDate": "2027-08-02", "endDate": "2027-08-03"}
    body = {"employeeId": emp("SPE160").id, "leaveType": "emergency", **dates}
    r = client.post(url, json=body, headers=as_hr)
    assert r.status_code == 422
    text = r.json()["error"]["message"]
    assert "leave salary request" in text and "manager or supervisor" in text
    assert client.post(url, json=body | {"leaveSalaryRequested": False}, headers=as_hr).status_code == 422
    blank = body | LEAVE_FORM | {"supervisorName": "  "}
    assert client.post(url, json=blank, headers=as_hr).status_code == 422
    r = client.post(url, json=body | LEAVE_FORM, headers=as_hr)
    assert r.status_code == 201, r.text
    one = f"{url}/{r.json()['leave']['id']}"
    assert client.patch(one, json={"supervisorName": ""}, headers=as_hr).status_code == 422
    assert client.patch(one, json={"reason": "Family"}, headers=as_hr).status_code == 200
    # someone who gets no leave salary is not asked about it (S, 2026-12-26)
    none = body | {"employeeId": emp("SPE156").id, "supervisorName": "Head", "supervisorDesignation": "Manager"}
    r = client.post(url, json=none, headers=as_hr)
    assert r.status_code == 201 and r.json()["leave"]["leaveSalaryRequested"] is False, r.text


def test_passport_with_the_company_follows_the_leave(client: TestClient, as_hr, as_manager, emp, db: Session) -> None:
    """S, 2026-12-25: Yes or No on the employee. A leave's passport dates change it, and so does HR by hand."""
    e = emp("SPE156")
    url = f"/api/v1/employees/{e.id}"

    def has() -> bool | None:
        db.expire_all()
        got = client.get(url, headers=as_manager).json()["passportCollected"]
        assert got == client.get(url, headers=as_hr).json()["passportCollected"]
        return got

    assert has() is None  # nobody said
    assert client.patch(url, headers=as_hr, json={"passportCollected": True}).json()["passportCollected"] is True

    def leave(start: str, end: str, **more: object) -> str:
        body = {"employeeId": e.id, **LEAVE_FORM, "leaveType": "annual", "startDate": start, "endDate": end, **more}
        r = client.post("/api/v1/leaves", json=body, headers=as_hr)
        assert r.status_code == 201, r.text
        return f"/api/v1/leaves/{r.json()['leave']['id']}"

    # today is 27 Nov 2026. Handed out on a day ahead: still here until then, and not when the leave is cancelled
    ahead = leave("2027-01-20", "2027-01-25", passportReleasedOn="2027-01-19")
    row = db.get(Employee, e.id)
    assert row is not None and has() is True and passports.with_company(row, date(2027, 1, 18)) is True
    assert passports.with_company(row, date(2027, 1, 19)) is False
    # saving the employee with the answer that is shown keeps the planned day
    assert client.patch(url, headers=as_hr, json={"passportCollected": True}).status_code == 200
    db.expire_all()
    assert row.passport_out_on == date(2027, 1, 19)
    assert client.post(ahead + "/cancel", json={"note": "Not going"}, headers=as_hr).status_code == 200
    assert has() is True and row.passport_out_on is None

    # handed out, taken back, a wrong date removed
    now = leave("2026-11-20", "2026-11-25")
    assert has() is True
    for change, expected in (
        ({"passportReleasedOn": "2026-11-19"}, False),
        ({"passportCollectedOn": "2026-11-26"}, True),
        ({"passportCollectedOn": None}, False),
        ({"passportReleasedOn": None}, True),
        ({"passportReleasedOn": "2026-11-19"}, False),
    ):
        assert client.patch(now, json=change, headers=as_hr).status_code == 200
        assert has() is expected, change
    # an older leave does not overrule the later one
    answered(db, int(now.rsplit("/", 1)[1]), "approved")
    old = leave("2026-10-01", "2026-10-03", passportReleasedOn="2026-09-30", passportCollectedOn="2026-10-04")
    assert old and has() is False
    # HR says it by hand
    client.patch(url, headers=as_hr, json={"passportCollected": True})
    assert has() is True
    log = db.scalars(select(AuditLog).where(AuditLog.entity == "employee", AuditLog.entity_id == e.id)).all()
    assert any((x.after or {}).get("passport_collected") is False for x in log)


def test_passport_reminder_for_someone_marked_no(client: TestClient, as_hr, emp, db: Session) -> None:
    """Marked No on the employee (the migration did that for everyone on leave) and back from the leave: HR is
    reminded, although no release date was written on the leave."""
    e = emp("SPE156")
    body = {
        "employeeId": e.id, **LEAVE_FORM, "leaveType": "annual", "startDate": "2026-11-20", "endDate": "2026-11-25",
        "rejoiningDate": "2026-11-26", "lastWorkingDate": "2026-11-19",
    }  # fmt: skip
    r = client.post("/api/v1/leaves", json=body, headers=as_hr)
    assert r.status_code == 201, r.text
    leave_id = r.json()["leave"]["id"]
    approve_all(client, db, leave_id)
    due = "/api/v1/approvals/follow-ups"

    def missing() -> list[str]:
        db.expire_all()
        return [m for x in client.get(due, headers=as_hr).json() if x["leave"]["id"] == leave_id for m in x["missing"]]

    assert missing() == []
    client.patch(f"/api/v1/employees/{e.id}", headers=as_hr, json={"passportCollected": False})
    assert missing() == ["Passport collected"]
    client.patch(f"/api/v1/leaves/{leave_id}", headers=as_hr, json={"passportCollectedOn": "2026-11-27"})
    assert missing() == []
    assert client.get(f"/api/v1/employees/{e.id}", headers=as_hr).json()["passportCollected"] is True


def test_passport_reminder_on_a_leave_from_before_the_approvals(client: TestClient, as_hr, emp, db: Session) -> None:
    """Leaves loaded from the old sheets have no approval steps: only the passport is asked for, and only when the
    employee still has it."""
    e = emp("SPE156")
    annual = db.scalar(select(LeaveType.id).where(LeaveType.code == "annual"))
    first, last = date(2026, 11, 1), date(2026, 11, 26)
    lv = LeaveRequest(
        employee_id=e.id, leave_type_id=annual, start_date=first, end_date=last, days=26, status="approved"
    )
    db.add(lv)
    db.flush()

    def due() -> list[list[str]]:
        db.expire_all()
        rows = client.get("/api/v1/approvals/follow-ups", headers=as_hr).json()
        return [x["missing"] for x in rows if x["leave"]["id"] == lv.id]

    assert due() == []
    e.passport_collected = False
    db.flush()
    assert due() == [["Passport collected"]]
    r = client.patch(f"/api/v1/leaves/{lv.id}/parts/hr", headers=as_hr, json={"passportCollectedOn": "2026-11-27"})
    assert r.status_code == 200, r.text
    assert due() == [] and e.passport_collected is True
    # "No" again (S, 2026-12-26): they have it, and the reminder is back
    r = client.patch(f"/api/v1/leaves/{lv.id}/parts/hr", headers=as_hr, json={"passportCollectedOn": None})
    assert r.status_code == 200, r.text
    assert due() == [["Passport collected"]] and e.passport_collected is False
