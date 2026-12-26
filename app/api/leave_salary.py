"""Leave salary payments: list, record, edit, delete. The due dates are worked out in the browser. Leave salary
requests (S, 2026-12-26): ask, approve or reject, take back, fill in the payment.

A payment belongs to an employee, or, for someone who left before the app and is only on the cancelled
visa list, to their cancelled visa record."""

from fastapi import APIRouter, Depends, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import schemas as S
from app.db import get_db
from app.deps import PageParams, Principal, ensure_person, paging, require, require_any, scope
from app.errors import invalid, not_found
from app.models import Cancellation, Employee, LeaveSalaryPayment, LeaveSalaryRequest
from app.services import audit, employees, notify
from app.services import salary_requests as svc

router = APIRouter(tags=["leave salary"])


def _out(x: LeaveSalaryPayment, users: dict[int, str], e: Employee | None, c: Cancellation | None) -> S.LeaveSalaryOut:
    if e is not None:
        no, name, status = e.emp_no, e.full_name, "left" if e.status == "left" else "active"
    else:
        assert c is not None  # noqa: S101 - the check constraint guarantees one of them
        no, name, status = c.emp_code, c.full_name, "cancelled"
    return S.LeaveSalaryOut(
        id=x.id,
        employee_id=x.employee_id,
        cancellation_id=x.cancellation_id,
        emp_no=no,
        person_name=name,
        person_status=status,
        period_from=x.period_from,
        period_to=x.period_to,
        paid_on=x.paid_on,
        voucher=x.voucher,
        note=x.note,
        recorded_by=users.get(x.created_by) if x.created_by else None,
    )


def _get(db: Session, p: Principal, payment_id: int) -> tuple[LeaveSalaryPayment, Employee | None, Cancellation | None]:
    x = db.get(LeaveSalaryPayment, payment_id)
    if x is None:
        raise not_found("Leave salary payment")
    e = db.get(Employee, x.employee_id) if x.employee_id else None
    c = db.get(Cancellation, x.cancellation_id) if x.cancellation_id else None
    if e is not None:
        ensure_person(p, e, "Leave salary payment")
    elif scope(p, None) is not None:  # no company or division link: only logins that see everyone
        raise not_found("Leave salary payment")
    return x, e, c


def _check(x: LeaveSalaryPayment) -> None:
    if (x.period_from is None) != (x.period_to is None):
        field = "periodFrom" if x.period_from is None else "periodTo"
        raise invalid("Give both months of the period, or leave both empty.", {"field": field})
    if x.period_from and x.period_to and x.period_to < x.period_from:
        raise invalid("The period ends before it starts.", {"field": "periodTo"})


def _create(db: Session, p: Principal, x: LeaveSalaryPayment, company_id: int | None) -> None:
    _check(x)
    db.add(x)
    db.flush()
    audit.record(db, p.id, "create", "leave_salary_payment", x.id, company_id, after=audit.snap(x))
    svc.paid_directly(db, p, x)
    db.commit()


@router.get("/leave-salary", response_model=S.Page[S.LeaveSalaryOut])
def list_payments(
    company_id: int | None = None,
    employee_id: int | None = None,
    cancellation_id: int | None = None,
    pp: PageParams = Depends(paging),
    p: Principal = Depends(require("leave_salary.view")),
    db: Session = Depends(get_db),
) -> S.Page[S.LeaveSalaryOut]:
    stmt = (
        select(LeaveSalaryPayment, Employee, Cancellation)
        .outerjoin(Employee, Employee.id == LeaveSalaryPayment.employee_id)
        .outerjoin(Cancellation, Cancellation.id == LeaveSalaryPayment.cancellation_id)
    )
    people = scope(p, company_id)
    if people is not None:  # people only on the cancelled visa list have no company, so they drop out here
        stmt = people.on(stmt)
    if employee_id is not None:
        stmt = stmt.where(LeaveSalaryPayment.employee_id == employee_id)
    if cancellation_id is not None:
        stmt = stmt.where(LeaveSalaryPayment.cancellation_id == cancellation_id)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.execute(
        stmt.order_by(LeaveSalaryPayment.paid_on.desc(), LeaveSalaryPayment.id.desc()).offset(pp.offset).limit(pp.size)
    ).all()
    names = employees.user_names(db, {x.created_by for x, _, _ in rows})
    return S.Page(items=[_out(x, names, e, c) for x, e, c in rows], total=total, page=pp.page, size=pp.size)


@router.post("/employees/{employee_id}/leave-salary", response_model=S.LeaveSalaryOut, status_code=201)
def record_payment(
    employee_id: int,
    body: S.LeaveSalaryIn,
    p: Principal = Depends(require("leave_salary.manage")),
    db: Session = Depends(get_db),
) -> S.LeaveSalaryOut:
    e = employees.get(db, p, employee_id)
    x = LeaveSalaryPayment(employee_id=e.id, **body.model_dump(), created_by=p.id, updated_by=p.id)
    _create(db, p, x, e.company_id)
    return _out(x, {p.id: p.user.full_name}, e, None)


@router.post("/cancellations/{cancel_id}/leave-salary", response_model=S.LeaveSalaryOut, status_code=201)
def record_payment_cancelled(
    cancel_id: int,
    body: S.LeaveSalaryIn,
    p: Principal = Depends(require("leave_salary.manage")),
    db: Session = Depends(get_db),
) -> S.LeaveSalaryOut:
    """For someone who left: on their employee record if they have one, else on the cancelled visa."""
    c = db.get(Cancellation, cancel_id)
    if c is None:
        raise not_found("Cancelled visa")
    if c.employee_id:
        e = employees.get(db, p, c.employee_id)
        x = LeaveSalaryPayment(employee_id=e.id, **body.model_dump(), created_by=p.id, updated_by=p.id)
        _create(db, p, x, e.company_id)
        return _out(x, {p.id: p.user.full_name}, e, None)
    if scope(p, None) is not None:
        raise not_found("Cancelled visa")
    x = LeaveSalaryPayment(cancellation_id=c.id, **body.model_dump(), created_by=p.id, updated_by=p.id)
    _create(db, p, x, None)
    return _out(x, {p.id: p.user.full_name}, None, c)


@router.patch("/leave-salary/{payment_id}", response_model=S.LeaveSalaryOut)
def update_payment(
    payment_id: int,
    body: S.LeaveSalaryPatch,
    p: Principal = Depends(require("leave_salary.manage")),
    db: Session = Depends(get_db),
) -> S.LeaveSalaryOut:
    x, e, c = _get(db, p, payment_id)
    before = audit.snap(x)
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is None and k == "paid_on" and x.paid_on is not None:  # a payment loaded without a date may stay so
            raise invalid(f"{k} cannot be empty.", {"field": k})
        setattr(x, k, v if v is not None or k in ("period_from", "period_to", "paid_on") else "")
    _check(x)
    x.updated_by = p.id
    db.flush()
    company = e.company_id if e else None
    audit.record(db, p.id, "update", "leave_salary_payment", x.id, company, before=before, after=audit.snap(x))
    db.commit()
    return _out(x, employees.user_names(db, {x.created_by}), e, c)


@router.delete("/leave-salary/{payment_id}", status_code=204)
def delete_payment(
    payment_id: int, p: Principal = Depends(require("leave_salary.manage")), db: Session = Depends(get_db)
) -> Response:
    x, e, _ = _get(db, p, payment_id)
    company = e.company_id if e else None
    audit.record(db, p.id, "delete", "leave_salary_payment", x.id, company, before=audit.snap(x))
    svc.payment_deleted(db, p, x)
    db.delete(x)
    db.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------- requests
@router.get("/leave-salary-requests", response_model=S.Page[S.LeaveSalaryRequestOut])
def list_requests(
    company_id: int | None = None,
    employee_id: int | None = None,
    status: S.LeaveSalaryRequestStatus | None = None,
    pp: PageParams = Depends(paging),
    p: Principal = Depends(require_any(svc.VIEW, svc.ASK)),
    db: Session = Depends(get_db),
) -> S.Page[S.LeaveSalaryRequestOut]:
    """Newest first. HR sees the request and its status; the months and the voucher only with "See leave salary"."""
    stmt = svc.list_stmt(scope(p, company_id), employee_id, status)
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = db.scalars(stmt.order_by(LeaveSalaryRequest.id.desc()).offset(pp.offset).limit(pp.size)).unique()
    return S.Page(items=[svc.out(p, r) for r in rows], total=total, page=pp.page, size=pp.size)


@router.post("/employees/{employee_id}/leave-salary-requests", response_model=S.LeaveSalaryRequestOut, status_code=201)
def ask_for_leave_salary(
    employee_id: int,
    body: S.LeaveSalaryRequestIn,
    p: Principal = Depends(require(svc.ASK)),
    db: Session = Depends(get_db),
) -> S.LeaveSalaryRequestOut:
    """HR asks for an employee's leave salary without a leave. It goes straight to Finance."""
    r = svc.ask(db, p, employees.get(db, p, employee_id), body.note)
    notify.leave_salary_asked(db, r)
    db.commit()
    return svc.out(p, r)


@router.post("/leave-salary-requests/{request_id}/approve", response_model=S.LeaveSalaryRequestOut)
def approve_request(
    request_id: int,
    body: S.LeaveSalaryDecisionIn | None = None,
    p: Principal = Depends(require(svc.MANAGE)),
    db: Session = Depends(get_db),
) -> S.LeaveSalaryRequestOut:
    r = svc.answer(db, p, svc.get(db, p, request_id), "approved", body.note if body else "")
    db.commit()
    return svc.out(p, r)


@router.post("/leave-salary-requests/{request_id}/reject", response_model=S.LeaveSalaryRequestOut)
def reject_request(
    request_id: int,
    body: S.LeaveSalaryDecisionIn,
    p: Principal = Depends(require(svc.MANAGE)),
    db: Session = Depends(get_db),
) -> S.LeaveSalaryRequestOut:
    r = svc.answer(db, p, svc.get(db, p, request_id), "rejected", body.note)
    notify.leave_salary_rejected(db, r)
    db.commit()
    return svc.out(p, r)


@router.post("/leave-salary-requests/{request_id}/take-back", response_model=S.LeaveSalaryRequestOut)
def take_back_approval(
    request_id: int, p: Principal = Depends(require(svc.MANAGE)), db: Session = Depends(get_db)
) -> S.LeaveSalaryRequestOut:
    """Approved by mistake and not paid yet: the request waits for Finance again."""
    r = svc.take_back(db, p, svc.get(db, p, request_id))
    db.commit()
    return svc.out(p, r)


@router.post("/leave-salary-requests/{request_id}/withdraw", response_model=S.LeaveSalaryRequestOut)
def withdraw_request(
    request_id: int, p: Principal = Depends(require(svc.ASK)), db: Session = Depends(get_db)
) -> S.LeaveSalaryRequestOut:
    r = svc.withdraw(db, p, svc.get(db, p, request_id))
    db.commit()
    return svc.out(p, r)


@router.delete("/leave-salary-requests/{request_id}", status_code=204)
def delete_request(
    request_id: int, p: Principal = Depends(require(svc.ASK)), db: Session = Depends(get_db)
) -> Response:
    """Made by mistake: the System Administrator removes it for good."""
    svc.delete(db, p, svc.get(db, p, request_id))
    db.commit()
    return Response(status_code=204)


@router.post("/leave-salary-requests/{request_id}/pay", response_model=S.LeaveSalaryRequestOut)
def pay_request(
    request_id: int,
    body: S.LeaveSalaryPayIn,
    p: Principal = Depends(require(svc.MANAGE)),
    db: Session = Depends(get_db),
) -> S.LeaveSalaryRequestOut:
    """Fills in the payment of an approved request; it then counts as a leave salary payment."""
    r = svc.pay(db, p, svc.get(db, p, request_id), body)
    db.commit()
    return svc.out(p, r)
