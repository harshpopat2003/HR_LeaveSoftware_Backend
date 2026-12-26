"""Leave salary requests (S, 2026-12-26): HR or a leave form asks, Finance approves, then fills in the payment."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import EmailQueue, Employee, LeaveSalaryPayment, LeaveSalaryRequest, User
from tests.conftest import LEAVE_FORM

API = "/api/v1"
ASKED = f"{API}/leave-salary-requests"
PAID = {
    "periodFrom": "2025-11-01",
    "periodTo": "2026-10-31",
    "paidOn": "2026-11-27",
    "voucher": "SAL : SP-26-0125",
}


def ask(client: TestClient, e: Employee, who: dict[str, str], note: str = ""):  # type: ignore[no-untyped-def]
    return client.post(f"{API}/employees/{e.id}/leave-salary-requests", json={"note": note}, headers=who)


def leave(client: TestClient, e: Employee, who: dict[str, str], wants: bool = True, **more: object):  # type: ignore[no-untyped-def]
    body = {
        **LEAVE_FORM, "employeeId": e.id, "leaveType": "other", "startDate": "2027-03-01", "endDate": "2027-03-05",
        "leaveSalaryRequested": wants, **more,
    }  # fmt: skip
    r = client.post(f"{API}/leaves", json=body, headers=who)
    assert r.status_code == 201, r.text
    return r.json()["leave"]


def rows(db: Session, e: Employee) -> list[LeaveSalaryRequest]:
    db.expire_all()
    return list(db.scalars(select(LeaveSalaryRequest).where(LeaveSalaryRequest.employee_id == e.id).order_by("id")))


def as_finance_leave(client: TestClient, leave_id: int, who: dict[str, str], **more: object):  # type: ignore[no-untyped-def]
    body = {"step": "finance", "liabilitiesOutstanding": False, **more}
    return client.post(f"{API}/leaves/{leave_id}/approve", json=body, headers=who)


# ---------------------------------------------------------------- HR asks, Finance approves and pays
def test_whole_flow_from_hr(client: TestClient, db: Session, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    r = ask(client, e, as_hr, "Going home in March")
    assert r.status_code == 201, r.text
    x = r.json()
    assert (x["status"], x["source"], x["note"]) == ("waiting", "hr", "Going home in March")
    assert not x["canDecide"] and not x["canPay"] and x["canWithdraw"]

    mine = client.get(ASKED, headers=as_finance).json()["items"][0]
    assert mine["canDecide"] and not mine["canPay"] and not mine["withLeave"]
    assert client.post(f"{ASKED}/{x['id']}/pay", json=PAID, headers=as_finance).status_code == 409  # approve first

    r = client.post(f"{ASKED}/{x['id']}/approve", json={"note": "Fine"}, headers=as_finance)
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["canPay"], r.json()["decisionNote"]) == ("approved", True, "Fine")
    assert client.post(f"{ASKED}/{x['id']}/approve", headers=as_finance).status_code == 409

    r = client.post(f"{ASKED}/{x['id']}/pay", json={**PAID, "note": "Bank"}, headers=as_finance)
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["paidOn"], r.json()["periodTo"]) == ("paid", "2026-11-27", "2026-10-31")
    pay = db.scalars(select(LeaveSalaryPayment).where(LeaveSalaryPayment.employee_id == e.id)).one()
    assert (pay.voucher, pay.note, pay.period_from) == ("SAL : SP-26-0125", "Bank", date(2025, 11, 1))
    assert pay.id == r.json()["paymentId"]
    assert client.post(f"{ASKED}/{x['id']}/pay", json=PAID, headers=as_finance).status_code == 409  # not twice
    assert ask(client, e, as_hr).status_code == 201  # the next one can be asked for


@pytest.mark.parametrize("missing", ["periodFrom", "periodTo", "paidOn", "voucher"])
def test_payment_needs_every_detail(client: TestClient, as_hr, as_finance, emp, missing: str) -> None:
    i = ask(client, emp("SPW004"), as_hr).json()["id"]
    client.post(f"{ASKED}/{i}/approve", headers=as_finance)
    body = {k: v for k, v in PAID.items() if k != missing}
    assert client.post(f"{ASKED}/{i}/pay", json=body, headers=as_finance).status_code == 422
    assert client.post(f"{ASKED}/{i}/pay", json={**PAID, "voucher": "  "}, headers=as_finance).status_code == 422
    turned = {**PAID, "periodTo": "2025-01-01"}
    assert client.post(f"{ASKED}/{i}/pay", json=turned, headers=as_finance).status_code == 422


def test_reject_needs_a_reason_and_can_be_asked_again(client: TestClient, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    i = ask(client, e, as_hr).json()["id"]
    assert client.post(f"{ASKED}/{i}/reject", json={"note": " "}, headers=as_finance).status_code == 422
    r = client.post(f"{ASKED}/{i}/reject", json={"note": "Not due yet"}, headers=as_finance)
    assert (r.json()["status"], r.json()["decisionNote"]) == ("rejected", "Not due yet")
    assert ask(client, e, as_hr).status_code == 201


def test_take_back_and_withdraw(client: TestClient, as_hr, as_finance, emp) -> None:
    i = ask(client, emp("SPW004"), as_hr).json()["id"]
    assert client.post(f"{ASKED}/{i}/take-back", headers=as_finance).status_code == 409
    client.post(f"{ASKED}/{i}/approve", headers=as_finance)
    assert client.post(f"{ASKED}/{i}/withdraw", headers=as_hr).status_code == 409
    r = client.post(f"{ASKED}/{i}/take-back", headers=as_finance).json()
    assert (r["status"], r["decidedBy"], r["canDecide"]) == ("waiting", None, True)
    r = client.post(f"{ASKED}/{i}/withdraw", headers=as_hr).json()
    assert (r["status"], r["closedNote"]) == ("closed", "Withdrawn by HR")


# ---------------------------------------------------------------- who may do what
def test_one_open_request_and_who_may_ask(client: TestClient, db: Session, as_hr, as_manager, as_finance, emp) -> None:
    e = emp("SPW004")
    assert ask(client, e, as_manager).status_code == 403 and ask(client, e, as_finance).status_code == 403
    i = ask(client, e, as_hr).json()["id"]
    again = ask(client, e, as_hr)
    assert again.status_code == 409 and "already" in again.json()["error"]["message"]
    for who in (as_hr, as_manager):
        assert client.post(f"{ASKED}/{i}/approve", headers=who).status_code == 403
        assert client.post(f"{ASKED}/{i}/pay", json=PAID, headers=who).status_code == 403
    db.execute(update(Employee).where(Employee.id == emp("SPE156").id).values(leave_salary_eligible=False))
    db.expire_all()
    no = ask(client, emp("SPE156"), as_hr)
    assert no.status_code == 409 and "does not get leave salary" in no.json()["error"]["message"]


def test_hr_sees_the_status_but_not_the_payment(client: TestClient, as_hr, as_finance, as_manager, emp) -> None:
    i = ask(client, emp("SPW004"), as_hr).json()["id"]
    client.post(f"{ASKED}/{i}/approve", headers=as_finance)
    client.post(f"{ASKED}/{i}/pay", json=PAID, headers=as_finance)
    x = client.get(ASKED, headers=as_hr).json()["items"][0]
    assert (x["status"], x["paidOn"]) == ("paid", "2026-11-27")
    assert (x["voucher"], x["periodFrom"], x["periodTo"], x["paymentId"]) == ("", None, None, None)
    assert client.get(ASKED, headers=as_manager).json()["items"][0]["voucher"] == PAID["voucher"]
    assert client.get(f"{API}/leave-salary", headers=as_hr).status_code == 403


def test_nobody_answers_their_own(client: TestClient, db: Session, as_hr, as_finance, as_admin, emp) -> None:
    e = emp("SPE160")
    db.execute(update(User).where(User.username == "finance1").values(employee_id=e.id))
    db.expire_all()
    i = ask(client, e, as_hr).json()["id"]
    assert not client.get(ASKED, headers=as_finance).json()["items"][0]["canDecide"]
    r = client.post(f"{ASKED}/{i}/approve", headers=as_finance)
    assert r.status_code == 403 and "your own" in r.json()["error"]["message"]
    assert client.post(f"{ASKED}/{i}/approve", headers=as_admin).status_code == 200
    assert client.post(f"{ASKED}/{i}/pay", json=PAID, headers=as_finance).status_code == 403


def test_only_their_divisions(client: TestClient, db: Session, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    i = ask(client, e, as_hr).json()["id"]
    db.execute(update(User).where(User.username == "finance1").values(divisions=["NOWHERE"]))
    db.expire_all()
    assert client.get(ASKED, headers=as_finance).json()["total"] == 0
    assert client.post(f"{ASKED}/{i}/approve", headers=as_finance).status_code == 404


# ---------------------------------------------------------------- with a leave
def test_leave_with_yes_makes_a_request(client: TestClient, db: Session, as_hr, as_finance, as_manager, emp) -> None:
    e = emp("SPW004")
    lv = leave(client, e, as_hr)
    assert lv["leaveSalary"]["status"] == "waiting"
    x = client.get(ASKED, headers=as_finance).json()["items"][0]
    assert x["withLeave"] and not x["canDecide"] and x["leaveRef"] == lv["ref"]
    alone = client.post(f"{ASKED}/{x['id']}/approve", headers=as_finance)
    assert alone.status_code == 409 and "with a leave" in alone.json()["error"]["message"]
    seen = client.get(f"{API}/leaves/{lv['id']}", headers=as_finance).json()
    assert seen["answersLeaveSalary"]
    assert not client.get(f"{API}/leaves/{lv['id']}", headers=as_manager).json()["answersLeaveSalary"]

    r = as_finance_leave(client, lv["id"], as_finance)  # without the answer
    assert r.status_code == 422 and r.json()["error"]["details"]["field"] == "leaveSalary"
    r = as_finance_leave(client, lv["id"], as_finance, leaveSalary="rejected")
    assert r.status_code == 422  # a reason is needed
    assert rows(db, e)[0].status == "waiting"
    r = as_finance_leave(client, lv["id"], as_finance, leaveSalary="approved")
    assert r.status_code == 200, r.text
    assert r.json()["leaveSalary"]["status"] == "approved" and r.json()["status"] == "pending"
    assert client.get(ASKED, headers=as_finance).json()["items"][0]["canPay"]


def test_leave_approved_but_not_the_leave_salary(client: TestClient, as_hr, as_finance, emp) -> None:
    lv = leave(client, emp("SPW004"), as_hr)
    r = as_finance_leave(client, lv["id"], as_finance, leaveSalary="rejected", leaveSalaryNote="Paid in June")
    assert r.status_code == 200, r.text
    assert r.json()["leaveSalary"]["status"] == "rejected" and r.json()["leaveSalary"]["reason"] == "Paid in June"
    assert next(s for s in r.json()["approvals"] if s["step"] == "finance")["status"] == "approved"


def test_no_makes_nothing_and_old_answers_stay_quiet(client: TestClient, db: Session, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    lv = leave(client, e, as_hr, wants=False)
    assert lv["leaveSalary"] is None and rows(db, e) == []
    assert as_finance_leave(client, lv["id"], as_finance).status_code == 200  # nothing to answer
    client.patch(f"{API}/leaves/{lv['id']}", json={"leaveSalaryRequested": True, "supervisorName": "R"}, headers=as_hr)
    assert [r.status for r in rows(db, e)] == ["waiting"]
    # Finance has signed the leave already, so this one is answered on its own
    assert client.get(ASKED, headers=as_finance).json()["items"][0]["canDecide"]
    # an old leave that said Yes before there were requests: changing a date starts nothing
    db.delete(rows(db, e)[0])
    db.flush()
    db.expire_all()
    body = {"leaveSalaryRequested": True, "supervisorName": "R", "contactHome": "123"}
    assert client.patch(f"{API}/leaves/{lv['id']}", json=body, headers=as_hr).status_code == 200
    assert rows(db, e) == []


def test_changed_to_no_rejected_or_cancelled_closes_it(client: TestClient, db: Session, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    lv = leave(client, e, as_hr)
    client.patch(f"{API}/leaves/{lv['id']}", json={"leaveSalaryRequested": False, "supervisorName": "R"}, headers=as_hr)
    assert [(r.status, r.closed_note) for r in rows(db, e)] == [("closed", "The leave form was changed to No")]
    client.patch(f"{API}/leaves/{lv['id']}", json={"leaveSalaryRequested": True, "supervisorName": "R"}, headers=as_hr)
    assert as_finance_leave(client, lv["id"], as_finance, leaveSalary="approved").status_code == 200
    r = client.post(f"{API}/leaves/{lv['id']}/cancel", json={"note": ""}, headers=as_hr).json()
    assert (r["leaveSalary"]["status"], r["leaveSalary"]["reason"]) == ("closed", "The leave was cancelled")

    lv = leave(client, e, as_hr)
    r = client.post(
        f"{API}/leaves/{lv['id']}/reject", json={"note": "Too many away", "step": "finance"}, headers=as_finance
    ).json()
    assert (r["status"], r["leaveSalary"]["reason"]) == ("rejected", "The leave was rejected")


def test_paid_stays_paid_when_the_leave_is_cancelled(client: TestClient, db: Session, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    lv = leave(client, e, as_hr)
    as_finance_leave(client, lv["id"], as_finance, leaveSalary="approved")
    assert client.post(f"{ASKED}/{rows(db, e)[0].id}/pay", json=PAID, headers=as_finance).status_code == 200
    r = client.post(f"{API}/leaves/{lv['id']}/cancel", json={"note": ""}, headers=as_hr).json()
    assert (r["status"], r["leaveSalary"]["status"]) == ("cancelled", "paid")


def test_leave_joins_the_request_hr_made(client: TestClient, db: Session, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    ask(client, e, as_hr)
    lv = leave(client, e, as_hr)
    (r,) = rows(db, e)
    assert (r.source, r.leave_id, lv["leaveSalary"]["status"]) == ("hr", lv["id"], "waiting")
    client.post(f"{API}/leaves/{lv['id']}/cancel", json={"note": ""}, headers=as_hr)
    (r,) = rows(db, e)
    assert (r.status, r.leave_id) == ("waiting", None)  # HR asked apart from the leave, so it goes on


def test_not_asked_of_someone_without_leave_salary(client: TestClient, db: Session, as_hr, emp) -> None:
    e = emp("SPW004")
    db.execute(update(Employee).where(Employee.id == e.id).values(leave_salary_eligible=False))
    db.expire_all()
    lv = leave(client, e, as_hr, leaveSalaryRequested=None)
    assert lv["leaveSalaryRequested"] is False and rows(db, e) == []


def test_in_place_of_finance_leaves_the_question_to_finance(
    client: TestClient, db: Session, as_hr, as_hr_manager, as_finance, emp
) -> None:
    lv = leave(client, emp("SPW004"), as_hr)
    r = as_finance_leave(client, lv["id"], as_hr_manager)
    assert r.status_code == 200, r.text
    x = client.get(ASKED, headers=as_finance).json()["items"][0]
    assert x["status"] == "waiting" and x["canDecide"] and not x["withLeave"]
    assert client.post(f"{ASKED}/{x['id']}/approve", headers=as_finance).status_code == 200


# ---------------------------------------------------------------- payments recorded directly
def test_direct_payment_answers_the_open_request(client: TestClient, db: Session, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    ask(client, e, as_hr)
    url = f"{API}/employees/{e.id}/leave-salary"
    made = db.scalars(select(LeaveSalaryRequest)).one().created_at.date()
    assert client.post(url, json={"paidOn": "2020-01-31"}, headers=as_finance).status_code == 201
    assert rows(db, e)[0].status == "waiting"  # an old payment recorded late
    pay = client.post(url, json={**PAID, "paidOn": f"{made.year + 1}-01-31"}, headers=as_finance).json()
    r = rows(db, e)[0]
    assert (r.status, r.payment_id, r.closed_note) == ("paid", pay["id"], "Payment recorded directly")
    assert client.delete(f"{API}/leave-salary/{pay['id']}", headers=as_finance).status_code == 204
    r = rows(db, e)[0]
    assert (r.status, r.payment_id, r.closed_note) == ("waiting", None, "")


def test_deleted_payment_opens_the_request_again(client: TestClient, db: Session, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    i = ask(client, e, as_hr).json()["id"]
    client.post(f"{ASKED}/{i}/approve", headers=as_finance)
    pay = client.post(f"{ASKED}/{i}/pay", json=PAID, headers=as_finance).json()["paymentId"]
    client.delete(f"{API}/leave-salary/{pay}", headers=as_finance)
    assert rows(db, e)[0].status == "approved"
    pay = client.post(f"{ASKED}/{i}/pay", json=PAID, headers=as_finance).json()["paymentId"]
    ask(client, e, as_hr)
    client.delete(f"{API}/leave-salary/{pay}", headers=as_finance)
    assert [r.status for r in rows(db, e)] == ["closed", "waiting"]


# ---------------------------------------------------------------- emails, the employee's own page, the log
def test_emails(client: TestClient, db: Session, as_hr, as_finance, emp) -> None:
    db.execute(update(User).where(User.username == "finance1").values(email="fin@example.com"))
    db.execute(update(User).where(User.username == "hr1").values(email="hr@example.com"))
    db.expire_all()
    i = ask(client, emp("SPW004"), as_hr, "Before March").json()["id"]
    (m,) = db.scalars(select(EmailQueue).where(EmailQueue.kind == "leave_salary"))
    assert m.to_address == "fin@example.com" and "Before March" in m.text and "/approvals" in m.text
    client.post(f"{ASKED}/{i}/reject", json={"note": "Not due"}, headers=as_finance)
    m = db.scalars(select(EmailQueue).where(EmailQueue.kind == "leave_salary").order_by(EmailQueue.id.desc())).first()
    assert m is not None and m.to_address == "hr@example.com"
    assert "not approved" in m.subject and "Not due" in m.text and "view=requests" in m.text


def test_no_email_when_it_is_approved(client: TestClient, db: Session, as_admin, as_hr, as_finance, emp) -> None:
    """S, 2026-12-26: not for a request of HR, and not when it is approved with a leave."""
    db.execute(update(User).where(User.username == "hr1").values(email="hr@example.com"))
    db.expire_all()
    e = emp("SPW004")
    i = ask(client, e, as_hr).json()["id"]
    assert client.post(f"{ASKED}/{i}/approve", headers=as_finance).status_code == 200
    client.delete(f"{ASKED}/{i}", headers=as_admin)
    lv = leave(client, e, as_hr)
    assert as_finance_leave(client, lv["id"], as_finance, leaveSalary="approved").status_code == 200
    assert rows(db, e)[0].status == "approved"
    steps = db.scalars(select(EmailQueue.step).where(EmailQueue.kind == "leave_salary")).all()
    assert "answered" not in steps


def test_employee_sees_only_the_status(client: TestClient, db: Session, as_hr, as_finance, emp, headers_for) -> None:
    e = emp("SPW004")
    role = db.scalar(select(User.role_id).where(User.username == "hr2"))
    from app.models import Role

    role = db.scalar(select(Role.id).where(Role.key == "employee"))
    db.add(User(username="spw004", full_name=e.full_name, password_hash="x", role_id=role, employee_id=e.id))
    db.flush()
    me = headers_for("spw004")
    assert client.get(f"{API}/self/overview", headers=me).json()["leaveSalary"] is None
    i = ask(client, e, as_hr, "Private note to Finance").json()["id"]
    r = client.get(f"{API}/self/overview", headers=me)
    assert r.json()["leaveSalary"]["status"] == "waiting" and "Private note" not in r.text
    client.post(f"{ASKED}/{i}/approve", headers=as_finance)
    client.post(f"{ASKED}/{i}/pay", json=PAID, headers=as_finance)
    r = client.get(f"{API}/self/overview", headers=me)
    assert r.json()["leaveSalary"]["paidOn"] == "2026-11-27" and PAID["voucher"] not in r.text
    assert client.get(ASKED, headers=me).status_code == 403


def test_activity_log(client: TestClient, as_admin, as_hr, as_finance, emp) -> None:
    i = ask(client, emp("SPW004"), as_hr).json()["id"]
    client.post(f"{ASKED}/{i}/approve", headers=as_finance)
    log = client.get(f"{API}/activity?area=Leave salary", headers=as_admin).json()["items"]
    assert [x["action"] for x in log[:2]] == ["approve", "create"]
    assert all("Leave salary request of SPW004" in x["label"] for x in log[:2])


# ---------------------------------------------------------------- the System Administrator deletes one
def test_only_the_administrator_deletes(client: TestClient, db: Session, as_admin, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    x = ask(client, e, as_hr).json()
    assert not x["canDelete"]
    for who in (as_hr, as_finance):
        assert client.delete(f"{ASKED}/{x['id']}", headers=who).status_code == 403
    assert client.get(ASKED, headers=as_admin).json()["items"][0]["canDelete"]
    assert client.delete(f"{ASKED}/{x['id']}", headers=as_admin).status_code == 204
    assert rows(db, e) == []
    assert client.delete(f"{ASKED}/{x['id']}", headers=as_admin).status_code == 404
    log = client.get(f"{API}/activity?area=Leave salary", headers=as_admin).json()["items"][0]
    assert log["action"] == "delete" and "Leave salary request of SPW004" in log["label"]
    assert ask(client, e, as_hr).status_code == 201  # a new one can be made


@pytest.mark.parametrize("answer", ["approve", "reject"])
def test_delete_after_an_answer(client: TestClient, db: Session, as_admin, as_hr, as_finance, emp, answer: str) -> None:
    e = emp("SPW004")
    i = ask(client, e, as_hr).json()["id"]
    assert client.post(f"{ASKED}/{i}/{answer}", json={"note": "Test"}, headers=as_finance).status_code == 200
    assert client.delete(f"{ASKED}/{i}", headers=as_admin).status_code == 204
    assert rows(db, e) == []


def test_delete_a_paid_one_after_its_payment(client: TestClient, db: Session, as_admin, as_hr, as_finance, emp) -> None:
    e = emp("SPW004")
    i = ask(client, e, as_hr).json()["id"]
    client.post(f"{ASKED}/{i}/approve", headers=as_finance)
    paid = client.post(f"{ASKED}/{i}/pay", json=PAID, headers=as_finance).json()["paymentId"]
    assert client.delete(f"{ASKED}/{i}", headers=as_admin).status_code == 409
    assert db.get(LeaveSalaryPayment, paid) is not None
    assert client.delete(f"{API}/leave-salary/{paid}", headers=as_admin).status_code == 204
    assert client.delete(f"{ASKED}/{i}", headers=as_admin).status_code == 204
    assert rows(db, e) == []


def test_delete_one_from_a_leave(client: TestClient, db: Session, as_admin, as_hr, as_finance, emp) -> None:
    """The leave stays, says No, and Finance is not asked about a leave salary any more."""
    e = emp("SPW004")
    lv = leave(client, e, as_hr)
    assert client.delete(f"{ASKED}/{rows(db, e)[0].id}", headers=as_admin).status_code == 204
    assert rows(db, e) == []
    now = client.get(f"{API}/leaves/{lv['id']}", headers=as_hr).json()
    assert now["status"] == "pending" and now["leaveSalaryRequested"] is False and now["leaveSalary"] is None
    r = as_finance_leave(client, lv["id"], as_finance)
    assert r.status_code == 200, r.text
    assert rows(db, e) == []
