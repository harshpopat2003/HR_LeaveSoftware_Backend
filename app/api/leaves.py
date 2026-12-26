from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Select, case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from app import schemas as S
from app.db import get_db
from app.deps import PageParams, Principal, current_principal, paging, require, require_leave_approver, scope
from app.errors import AppError, conflict, not_found
from app.models import LeaveAdjustment, LeaveRequest, LeaveType
from app.services import audit, employees, facts, notify, present, salary_requests
from app.services import leaves as svc
from app.services.rules import RulesCache

router = APIRouter(tags=["leaves"])

Status = Literal["pending", "approved", "rejected", "cancelled"]


# ---------------------------------------------------------------- leave types
def _out(p: Principal, lv: LeaveRequest) -> S.LeaveOut:
    """The leave with the approval steps and the HR / Finance parts this login can act on."""
    db = object_session(lv)
    assert db is not None
    out = present.leave_out(lv, svc.signable_steps(db, p, lv), svc.updatable_parts(p, lv))
    out.answers_leave_salary = "finance" in out.my_steps and svc.answers_salary(p, lv) is not None
    if lv.status == "pending" and p.can(svc.STAND_IN):
        now = svc.open_steps(db, lv)
        for s in out.approvals:
            head = (s.head_kind, s.head_id) if s.head_id is not None else None
            s.in_place = s.status == "waiting" and s.step in now and svc.in_place(db, p, lv, s.step, head)
    return out


@router.get("/leave-types", response_model=list[S.LeaveTypeOut])
def list_leave_types(
    include_inactive: bool = False, _: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> list[S.LeaveTypeOut]:
    # the order of the paper leave form; types added later come after, oldest first
    order = case(
        {c: i for i, c in enumerate(("annual", "emergency", "sick", "maternity", "other"))},
        value=LeaveType.code,
        else_=99,
    )
    q = select(LeaveType).order_by(order, LeaveType.id)
    if not include_inactive:
        q = q.where(LeaveType.is_active.is_(True))
    return [S.LeaveTypeOut.model_validate(x) for x in db.scalars(q)]


@router.post("/leave-types", response_model=S.LeaveTypeOut, status_code=201)
def create_leave_type(
    body: S.LeaveTypeIn, p: Principal = Depends(require("rules.edit")), db: Session = Depends(get_db)
) -> S.LeaveTypeOut:
    lt = LeaveType(code=body.code, name=body.name, created_by=p.id, updated_by=p.id)
    db.add(lt)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise conflict(f"Leave type '{body.code}' already exists.") from exc
    audit.record(db, p.id, "create", "leave_type", lt.id, after=audit.snap(lt))
    db.commit()
    return S.LeaveTypeOut.model_validate(lt)


@router.patch("/leave-types/{leave_type_id}", response_model=S.LeaveTypeOut)
def update_leave_type(
    leave_type_id: int,
    body: S.LeaveTypePatch,
    p: Principal = Depends(require("rules.edit")),
    db: Session = Depends(get_db),
) -> S.LeaveTypeOut:
    lt = db.get(LeaveType, leave_type_id)
    if lt is None:
        raise not_found("Leave type")
    if body.is_active is False and lt.code == "annual":
        raise conflict("Annual leave cannot be switched off.")
    before = audit.snap(lt)
    for k, v in body.model_dump(exclude_unset=True, exclude_none=True).items():
        setattr(lt, k, v)
    lt.updated_by = p.id
    db.flush()
    audit.record(db, p.id, "update", "leave_type", lt.id, before=before, after=audit.snap(lt))
    db.commit()
    return S.LeaveTypeOut.model_validate(lt)


# ---------------------------------------------------------------- leaves
def _page(
    db: Session, p: Principal, stmt: Select[LeaveRequest], pp: PageParams, newest_first: bool = True
) -> S.Page[S.LeaveOut]:
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    order = (
        (LeaveRequest.start_date.desc(), LeaveRequest.id.desc())
        if newest_first
        else (LeaveRequest.start_date, LeaveRequest.id)
    )
    rows = db.scalars(stmt.order_by(*order).offset(pp.offset).limit(pp.size)).unique()
    return S.Page(items=[_out(p, lv) for lv in rows], total=total, page=pp.page, size=pp.size)


@router.get("/leaves", response_model=S.Page[S.LeaveOut])
def list_leaves(
    company_id: int | None = None,
    employee_id: int | None = None,
    status: Status | None = None,
    leave_type: str | None = Query(None, max_length=30),
    date_from: date | None = Query(None, alias="from"),
    date_to: date | None = Query(None, alias="to"),
    pp: PageParams = Depends(paging),
    p: Principal = Depends(require("leaves.view")),
    db: Session = Depends(get_db),
) -> S.Page[S.LeaveOut]:
    return _page(db, p, svc.list_stmt(scope(p, company_id), employee_id, status, leave_type, date_from, date_to), pp)


@router.post("/leaves/preview", response_model=S.ValidationOut)
def preview_leave(
    body: S.LeavePreviewIn, p: Principal = Depends(require("leaves.edit")), db: Session = Depends(get_db)
) -> S.ValidationOut:
    """Checks a leave without saving it: day count, overlaps and balance warnings."""
    e = employees.get(db, p, body.employee_id)
    lt = svc.leave_type(db, body.leave_type)
    v = svc.validate(db, e, lt.code, body.start_date, body.end_date, body.exclude_id)
    return S.ValidationOut(ok=v.ok, errors=v.errors, warnings=v.warnings, days=v.days)


@router.get("/leaves/alternates/{employee_id}", response_model=list[S.Colleague])
def leave_alternates(
    employee_id: int, p: Principal = Depends(require("leaves.edit")), db: Session = Depends(get_db)
) -> list[S.Colleague]:
    """S, 2026-12-22: who can be the alternate staff on HR's leave form for this employee: the employee list (HR
    picks from every employee, as before) is on the page already; this gives the visit visa people who can cover."""
    e = employees.get(db, p, employee_id)
    return [
        S.Colleague(id=v.id, emp_no=v.code, name=v.full_name, designation=v.designation, kind="visit_visa")
        for v in svc.cover_visas(db, e)
    ]


def _decide_or_undo(db: Session, p: Principal, lv: LeaveRequest, decision: str) -> LeaveRequest:
    try:
        return svc.decide_with_save(db, p, lv, decision)
    except AppError:
        db.rollback()  # the leave itself is not saved either
        raise


@router.post("/leaves", response_model=S.LeaveSaved, status_code=201)
def create_leave(
    body: S.LeaveSaveIn, p: Principal = Depends(require("leaves.edit")), db: Session = Depends(get_db)
) -> S.LeaveSaved:
    """Records a leave, with the approver's own approval when they give it on the form. All of it is saved or
    nothing (S, 2026-12-25: a leave saved without its approval was refused as an overlap at the next try)."""
    e = employees.get(db, p, body.employee_id)
    svc.check_required(body.model_dump(), e)
    lv, warnings = svc.create(db, p, e, body)
    if body.decision:
        lv = _decide_or_undo(db, p, lv, body.decision)
    notify.leave_moved(db, lv, [])
    db.commit()
    db.refresh(lv)
    return S.LeaveSaved(leave=_out(p, lv), warnings=warnings)


@router.get("/leaves/{leave_id}", response_model=S.LeaveOut)
def get_leave(
    leave_id: int, p: Principal = Depends(require("leaves.view")), db: Session = Depends(get_db)
) -> S.LeaveOut:
    return _out(p, svc.get(db, p, leave_id))


@router.patch("/leaves/{leave_id}", response_model=S.LeaveSaved)
def update_leave(
    leave_id: int, body: S.LeaveSavePatch, p: Principal = Depends(require("leaves.edit")), db: Session = Depends(get_db)
) -> S.LeaveSaved:
    lv = svc.get(db, p, leave_id)
    was = (lv.leave_type_id, lv.start_date, lv.end_date)
    lv, warnings = svc.update(db, p, lv, body)
    before = svc.open_steps(db, lv)
    if body.decision:
        lv = _decide_or_undo(db, p, lv, body.decision)
    if lv.status == "pending" and was != (lv.leave_type_id, lv.start_date, lv.end_date):
        notify.leave_waits(db, lv, svc.open_steps(db, lv), changed=True)  # everyone approves again
    elif body.decision:
        notify.leave_moved(db, lv, before)
    db.commit()
    return S.LeaveSaved(leave=_out(p, lv), warnings=warnings)


@router.post("/leaves/{leave_id}/cancel", response_model=S.LeaveOut)
def cancel_leave(
    leave_id: int,
    body: S.DecisionIn | None = None,
    p: Principal = Depends(require("leaves.edit")),
    db: Session = Depends(get_db),
) -> S.LeaveOut:
    lv = svc.cancel(db, p, svc.get(db, p, leave_id), body.note if body else "")
    db.commit()
    return _out(p, lv)


@router.post("/leaves/{leave_id}/approve", response_model=S.LeaveOut)
def approve_leave(
    leave_id: int,
    body: S.DecisionIn | None = None,
    p: Principal = Depends(require_leave_approver),
    db: Session = Depends(get_db),
) -> S.LeaveOut:
    """Signs the Manager, HR or Finance approval (body.step), or every open step this login can sign."""
    lv = svc.get(db, p, leave_id)
    before = svc.open_steps(db, lv)
    salary = salary_requests.of_leave(lv)
    asked = salary is not None and salary.status == "waiting"
    head = (body.head_kind, body.head_id) if body and body.head_id is not None else None
    lv = svc.approve(db, p, lv, body.note if body else "", body.step if body else None, body, head)
    notify.leave_moved(db, lv, before)
    if salary is not None and asked and salary.decided_at is not None:
        notify.leave_salary_answered(db, salary)
    db.commit()
    return _out(p, lv)


@router.post("/leaves/{leave_id}/reject", response_model=S.LeaveOut)
def reject_leave(
    leave_id: int,
    body: S.RejectIn,
    p: Principal = Depends(require_leave_approver),
    db: Session = Depends(get_db),
) -> S.LeaveOut:
    lv = svc.reject(db, p, svc.get(db, p, leave_id), body.note, body.step)
    db.commit()
    return _out(p, lv)


@router.patch("/leaves/{leave_id}/parts/{step}", response_model=S.LeaveOut)
def update_leave_part(
    leave_id: int,
    step: str,
    body: S.StepPartIn,
    p: Principal = Depends(require_leave_approver),
    db: Session = Depends(get_db),
) -> S.LeaveOut:
    """HR or Finance fills in its part of an approved leave later (rejoining date, ticket, passport collected)."""
    lv = svc.update_part(db, p, svc.get(db, p, leave_id), step, body)
    db.commit()
    return _out(p, lv)


@router.get("/approvals/follow-ups", response_model=list[S.FollowUp])
def approval_follow_ups(
    company_id: int | None = None,
    p: Principal = Depends(require_leave_approver),
    db: Session = Depends(get_db),
) -> list[S.FollowUp]:
    """Approved leaves with details this login's department still has to fill: HR the date of rejoining once the
    person should be back, and the passport collected date."""
    return [
        S.FollowUp(leave=_out(p, lv), step=st, missing=missing)
        for lv, st, missing in svc.follow_ups(db, p, scope(p, company_id))
    ]


@router.get("/approvals", response_model=list[S.ApprovalRow])
def approvals(
    company_id: int | None = None,
    p: Principal = Depends(require_leave_approver),
    db: Session = Depends(get_db),
) -> list[S.ApprovalRow]:
    """Pending leaves, oldest start first, each with the balance it would use."""
    rows = list(
        db.scalars(
            svc.list_stmt(scope(p, company_id), status="pending").order_by(LeaveRequest.start_date, LeaveRequest.id)
        ).unique()
    )
    bundles = facts.load(db, [lv.employee_id for lv in rows], tickets=False)
    rules = RulesCache(db)
    out = []
    for lv in rows:
        bal = next(
            (
                b
                for b in facts.balances(lv.employee, bundles[lv.employee_id], lv.start_date, rules)
                if b.type_code == lv.leave_type.code
            ),
            None,
        )
        out.append(S.ApprovalRow(leave=_out(p, lv), balance=present.balance_out(bal) if bal else None))
    return out


@router.get("/employees/{employee_id}/leaves", response_model=S.Page[S.LeaveOut])
def employee_leaves(
    employee_id: int,
    status: Status | None = None,
    pp: PageParams = Depends(paging),
    p: Principal = Depends(require("leaves.view")),
    db: Session = Depends(get_db),
) -> S.Page[S.LeaveOut]:
    e = employees.get(db, p, employee_id)
    return _page(db, p, svc.list_stmt(None, e.id, status), pp)


# ---------------------------------------------------------------- adjustments
@router.get("/employees/{employee_id}/adjustments", response_model=list[S.AdjustmentOut])
def list_adjustments(
    employee_id: int, p: Principal = Depends(require("leaves.view")), db: Session = Depends(get_db)
) -> list[S.AdjustmentOut]:
    e = employees.get(db, p, employee_id)
    rows = db.scalars(
        select(LeaveAdjustment)
        .where(LeaveAdjustment.employee_id == e.id)
        .order_by(LeaveAdjustment.effective_date.desc(), LeaveAdjustment.id.desc())
    )
    return [svc.adjustment_out(a) for a in rows]


@router.post("/employees/{employee_id}/adjustments", response_model=S.AdjustmentOut, status_code=201)
def add_adjustment(
    employee_id: int,
    body: S.AdjustmentIn,
    p: Principal = Depends(require("leaves.edit")),
    db: Session = Depends(get_db),
) -> S.AdjustmentOut:
    a = svc.add_adjustment(db, p, employees.get(db, p, employee_id), body)
    db.commit()
    db.refresh(a)
    return svc.adjustment_out(a)
