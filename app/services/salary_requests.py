"""Leave salary requests (S, 2026-12-26). Someone asks for the leave salary, Finance approves or rejects it, and when
the money is paid Finance fills in the months, the date and the voucher. Then it is a payment like any other.

A request starts in two ways:
- a leave form with "Leave salary request: Yes" makes it by itself, and Finance answers it together with the leave;
- HR asks without a leave, and it goes straight to Finance.
One request per person is open (waiting or approved) at a time."""

from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import schemas as S
from app.clock import local_date, now_utc
from app.deps import Principal, Scope, ensure_person
from app.errors import conflict, forbidden, invalid, not_found
from app.models import Employee, LeaveRequest, LeaveSalaryPayment, LeaveSalaryRequest
from app.services import audit, heads

ASK = "leave_salary.request"
VIEW = "leave_salary.view"
MANAGE = "leave_salary.manage"
OPEN = ("waiting", "approved")
ANSWER_FIRST = "Answer first whether the leave salary is approved: yes or no."


def open_of(db: Session, employee_id: int) -> LeaveSalaryRequest | None:
    return db.scalar(
        select(LeaveSalaryRequest).where(
            LeaveSalaryRequest.employee_id == employee_id, LeaveSalaryRequest.status.in_(OPEN)
        )
    )


def of_leave(lv: LeaveRequest) -> LeaveSalaryRequest | None:
    """The request this leave stands for: the open one, else the last one."""
    rows = lv.salary_requests
    return next((r for r in rows if r.status in OPEN), rows[-1] if rows else None)


def get(db: Session, p: Principal, request_id: int, *, lock: bool = True) -> LeaveSalaryRequest:
    stmt = select(LeaveSalaryRequest).where(LeaveSalaryRequest.id == request_id)
    r = db.scalar(stmt.with_for_update(of=LeaveSalaryRequest) if lock else stmt)
    if r is None:
        raise not_found("Leave salary request")
    ensure_person(p, r.employee, "Leave salary request")
    return r


# ---------------------------------------------------------------- who may do what
def answered_with_leave(r: LeaveSalaryRequest) -> bool:
    """The leave still waits for Finance (or for the heads of department before that): the leave salary is answered in
    the same window as the leave."""
    lv = r.leave
    return (
        r.status == "waiting"
        and lv is not None
        and lv.status == "pending"
        and not any(a.step == "finance" for a in lv.approvals)
    )


def handles(p: Principal, r: LeaveSalaryRequest) -> bool:
    """Finance and the System Administrator, but nobody for themselves."""
    return p.can(MANAGE) and heads.login_key(p.user) != heads.key(r.employee)


def can_decide(p: Principal, r: LeaveSalaryRequest) -> bool:
    return r.status == "waiting" and handles(p, r) and not answered_with_leave(r)


def can_withdraw(p: Principal, r: LeaveSalaryRequest) -> bool:
    return r.status == "waiting" and r.source == "hr" and p.can(ASK)


def can_delete(p: Principal, r: LeaveSalaryRequest) -> bool:
    """A paid one has its payment on record: that is deleted first, which opens the request again."""
    return p.is_admin and r.status != "paid"


def _must_handle(p: Principal, r: LeaveSalaryRequest) -> None:
    if not handles(p, r):
        raise forbidden(
            "You cannot approve your own leave salary. Someone else in Finance or the System Administrator does it."
            if p.can(MANAGE)
            else "Only Finance can do this."
        )


# ---------------------------------------------------------------- the steps
def _log(db: Session, p: Principal, action: str, r: LeaveSalaryRequest, before: dict[str, object] | None) -> None:
    db.flush()
    company = r.employee.company_id
    audit.record(db, p.id, action, "leave_salary_request", r.id, company, before=before, after=audit.snap(r))


def _add(db: Session, p: Principal, r: LeaveSalaryRequest) -> LeaveSalaryRequest:
    db.add(r)
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError as exc:  # asked twice in the same second
        raise conflict("There is already an open leave salary request for this employee.") from exc
    db.refresh(r)
    _log(db, p, "create", r, None)
    return r


def ask(db: Session, p: Principal, e: Employee, note: str) -> LeaveSalaryRequest:
    """HR asks for an employee, without a leave."""
    db.execute(select(Employee.id).where(Employee.id == e.id).with_for_update())
    if e.status != "active":
        raise conflict("Only an active employee can have a leave salary request.")
    if not e.leave_salary_eligible:
        raise conflict("This employee does not get leave salary.")
    now = open_of(db, e.id)
    if now is not None:
        what = "waiting for Finance" if now.status == "waiting" else "approved and waiting to be paid"
        raise conflict(f"There is already a leave salary request for this employee, {what}.")
    return _add(
        db, p, LeaveSalaryRequest(employee_id=e.id, source="hr", note=note.strip(), created_by=p.id, updated_by=p.id)
    )


def decide(db: Session, p: Principal, r: LeaveSalaryRequest, status: str, note: str) -> LeaveSalaryRequest:
    _must_handle(p, r)
    if r.status != "waiting":
        raise conflict(f"This leave salary request is already {r.status}.")
    if status == "rejected" and not note.strip():
        raise invalid("Give a reason for rejecting the leave salary.", {"field": "leaveSalaryNote"})
    before = audit.snap(r)
    r.status, r.decision_note = status, note.strip()
    r.decided_by, r.decided_at, r.updated_by = p.id, now_utc(), p.id
    _log(db, p, "approve" if status == "approved" else "reject", r, before)
    db.refresh(r)
    return r


def answer(db: Session, p: Principal, r: LeaveSalaryRequest, status: str, note: str) -> LeaveSalaryRequest:
    """Finance answers a request on its own, not with a leave."""
    _must_handle(p, r)
    if answered_with_leave(r):
        raise conflict("This was asked for with a leave. Answer it when you approve that leave as Finance.")
    return decide(db, p, r, status, note)


def take_back(db: Session, p: Principal, r: LeaveSalaryRequest) -> LeaveSalaryRequest:
    """Approved by mistake: it waits for Finance again."""
    _must_handle(p, r)
    if r.status != "approved":
        raise conflict("Only an approved leave salary that is not paid yet can be taken back.")
    before = audit.snap(r)
    r.status, r.decision_note, r.decided_by, r.decided_at, r.updated_by = "waiting", "", None, None, p.id
    _log(db, p, "update", r, before)
    db.refresh(r)
    return r


def withdraw(db: Session, p: Principal, r: LeaveSalaryRequest) -> LeaveSalaryRequest:
    if not can_withdraw(p, r):
        raise conflict("Only a request made by HR that still waits for Finance can be withdrawn.")
    _close(db, p, r, "Withdrawn by HR")
    return r


def delete(db: Session, p: Principal, r: LeaveSalaryRequest) -> None:
    """Made by mistake or as a test: the request is gone everywhere (S, 2026-12-26). Only the activity log, which only
    the System Administrator opens, still says who deleted it. A leave that asked for it says No from now on."""
    if not p.is_admin:
        raise forbidden("Only the System Administrator can delete a leave salary request.")
    if r.status == "paid":
        raise conflict("This leave salary is paid. Delete the payment first, then the request.")
    lv = r.leave
    company = r.employee.company_id
    audit.record(db, p.id, "delete", "leave_salary_request", r.id, company, before=audit.snap(r))
    db.delete(r)
    db.flush()
    if lv is None:
        return
    db.refresh(lv, ["salary_requests"])
    if lv.salary_requests or not lv.leave_salary_requested:
        return
    before = audit.snap(lv)
    lv.leave_salary_requested, lv.updated_by = False, p.id
    db.flush()
    audit.record(
        db, p.id, "update", "leave_request", lv.id, lv.employee.company_id, before=before, after=audit.snap(lv)
    )


def pay(db: Session, p: Principal, r: LeaveSalaryRequest, body: S.LeaveSalaryPayIn) -> LeaveSalaryRequest:
    """Finance fills in the payment of an approved request: the months, the date and the voucher."""
    _must_handle(p, r)
    if r.status != "approved":
        raise conflict(
            "Approve the leave salary first, then fill in the payment."
            if r.status == "waiting"
            else f"This leave salary request is {r.status}."
        )
    if body.period_to < body.period_from:
        raise invalid("The period ends before it starts.", {"field": "periodTo"})
    if not body.voucher.strip():
        raise invalid("Fill in the voucher code.", {"field": "voucher"})
    x = LeaveSalaryPayment(
        employee_id=r.employee_id, period_from=body.period_from, period_to=body.period_to, paid_on=body.paid_on,
        voucher=body.voucher.strip(), note=body.note.strip(), created_by=p.id, updated_by=p.id,
    )  # fmt: skip
    db.add(x)
    db.flush()
    audit.record(db, p.id, "create", "leave_salary_payment", x.id, r.employee.company_id, after=audit.snap(x))
    before = audit.snap(r)
    r.status, r.payment_id, r.updated_by = "paid", x.id, p.id
    _log(db, p, "update", r, before)
    db.refresh(r)
    return r


def _close(db: Session, p: Principal, r: LeaveSalaryRequest, why: str) -> None:
    before = audit.snap(r)
    r.status, r.closed_note, r.updated_by = "closed", why, p.id
    _log(db, p, "cancel", r, before)


# ---------------------------------------------------------------- what else changes a request
def paid_directly(db: Session, p: Principal, x: LeaveSalaryPayment) -> None:
    """A payment recorded without going through the request answers the open one, so nobody pays twice. A payment from
    before the request was made (an old one recorded late) does not."""
    r = open_of(db, x.employee_id) if x.employee_id else None
    if r is None or x.paid_on is None or x.paid_on < local_date(r.created_at):
        return
    before = audit.snap(r)
    r.status, r.payment_id, r.closed_note, r.updated_by = "paid", x.id, "Payment recorded directly", p.id
    _log(db, p, "update", r, before)


def payment_deleted(db: Session, p: Principal, x: LeaveSalaryPayment) -> None:
    """The payment was a mistake: its request is open again, unless a newer one is."""
    r = db.scalar(select(LeaveSalaryRequest).where(LeaveSalaryRequest.payment_id == x.id))
    if r is None:
        return
    before = audit.snap(r)
    r.payment_id, r.closed_note, r.updated_by = None, "", p.id
    if open_of(db, r.employee_id) is not None:
        r.status, r.closed_note = "closed", "The payment was deleted"
    else:
        r.status = "approved" if r.decided_at is not None else "waiting"
    _log(db, p, "update", r, before)


WHY_CLOSED = {"rejected": "The leave was rejected", "cancelled": "The leave was cancelled"}


def follow_leave(db: Session, p: Principal, lv: LeaveRequest, asked_before: bool | None = None) -> None:
    """Keeps the request in step with the leave form. A Yes that was already there (asked_before) makes nothing new, so
    an old leave does not start a request when HR only fills in a date. A paid request stays as it is."""
    r = next((x for x in lv.salary_requests if x.status in OPEN), None)
    want = lv.leave_salary_requested is True and lv.status in ("pending", "approved")
    if want:
        if r is not None or asked_before is True or not lv.employee.leave_salary_eligible:
            return
        now = open_of(db, lv.employee_id)
        if now is None:
            _add(
                db, p,
                LeaveSalaryRequest(
                    employee_id=lv.employee_id, source="leave", leave_id=lv.id, created_by=p.id, updated_by=p.id
                ),
            )  # fmt: skip
        elif now.leave_id is None:  # HR asked already: the leave joins that request
            before = audit.snap(now)
            now.leave_id, now.updated_by = lv.id, p.id
            _log(db, p, "update", now, before)
        db.refresh(lv, ["salary_requests"])
    elif r is not None:
        if r.source == "hr":  # HR asked for it apart from the leave, so it goes on without it
            before = audit.snap(r)
            r.leave_id, r.updated_by = None, p.id
            _log(db, p, "update", r, before)
        else:
            _close(db, p, r, WHY_CLOSED.get(lv.status, "The leave form was changed to No"))
        db.refresh(lv, ["salary_requests"])


# ---------------------------------------------------------------- lists
def list_stmt(
    people: Scope | None, employee_id: int | None = None, status: str | None = None
) -> Select[LeaveSalaryRequest]:
    stmt = select(LeaveSalaryRequest).join(Employee, Employee.id == LeaveSalaryRequest.employee_id)
    if people is not None:
        stmt = people.on(stmt)
    if employee_id is not None:
        stmt = stmt.where(LeaveSalaryRequest.employee_id == employee_id)
    if status:
        stmt = stmt.where(LeaveSalaryRequest.status == status)
    return stmt


def out(p: Principal, r: LeaveSalaryRequest) -> S.LeaveSalaryRequestOut:
    e, lv, x = r.employee, r.leave, r.payment
    sees = p.can(VIEW)  # HR sees the request and its status, not the months or the voucher
    return S.LeaveSalaryRequestOut(
        id=r.id,
        employee_id=e.id,
        emp_no=e.emp_no,
        person_name=e.full_name,
        source=r.source,
        status=r.status,
        note=r.note,
        requested_by=r.asker.full_name if r.asker else None,
        requested_at=r.created_at,
        leave_ref=lv.ref if lv else None,
        leave_type=lv.leave_type.code if lv else None,
        leave_from=lv.start_date if lv else None,
        leave_to=lv.end_date if lv else None,
        leave_status=lv.status if lv else None,
        with_leave=answered_with_leave(r),
        decided_by=r.decider.full_name if r.decider else None,
        decided_at=r.decided_at,
        decision_note=r.decision_note,
        closed_note=r.closed_note,
        payment_id=r.payment_id if sees else None,
        paid_on=x.paid_on if x else None,
        period_from=x.period_from if x and sees else None,
        period_to=x.period_to if x and sees else None,
        voucher=x.voucher if x and sees else "",
        can_decide=can_decide(p, r),
        can_pay=r.status == "approved" and handles(p, r),
        can_withdraw=can_withdraw(p, r),
        can_delete=can_delete(p, r),
    )


def brief(r: LeaveSalaryRequest) -> S.LeaveSalaryBrief:
    """What the employee, and anyone who sees the leave, may know: the status, and the reason when it is not paid."""
    return S.LeaveSalaryBrief(
        status=r.status,
        reason=r.decision_note if r.status == "rejected" else r.closed_note if r.status == "closed" else "",
        paid_on=r.payment.paid_on if r.payment else None,
        requested_on=local_date(r.created_at),
        with_leave=r.leave_id is not None,
    )
