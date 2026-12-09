"""Leave requests: preview, create, edit, cancel, approve, reject; adjustments."""

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import schemas as S
from app.clock import now_utc, today
from app.deps import Principal, ensure_company
from app.errors import conflict, invalid, not_found
from app.models import AirTicket, Employee, LeaveAdjustment, LeaveRequest, LeaveType
from app.rules import leave_rules as R
from app.services import audit, facts
from app.services.present import FORM_FIELDS
from app.services.rules import for_company


def leave_type(db: Session, code: str, *, active_only: bool = True) -> LeaveType:
    lt = db.scalar(select(LeaveType).where(LeaveType.code == code))
    if lt is None or (active_only and not lt.is_active):
        raise invalid(f"Unknown leave type '{code}'.", {"field": "leaveType"})
    return lt


def get(db: Session, p: Principal, leave_id: int) -> LeaveRequest:
    lv = db.get(LeaveRequest, leave_id)
    if lv is None:
        raise not_found("Leave")
    ensure_company(p, lv.employee.company_id, "Leave")
    return lv


def validate(
    db: Session, e: Employee, code: str, start: date, end: date | None, exclude_id: int | None = None
) -> R.Validation:
    """An empty end means the employee is not back yet: checked as if the leave ran until today."""
    rules = for_company(db, e.company_id)
    b = facts.load(db, [e.id], tickets=False)[e.id]
    eff = end or R.open_end(start, today())
    v = R.validate_leave(facts.emp_facts(e), code, start, eff, b.leaves, rules, b.adjustments, exclude_id)
    if end is None:
        later = next(
            (
                lv
                for lv in b.leaves
                if lv.id != exclude_id and lv.status in ("pending", "approved") and lv.start > start
            ),
            None,
        )
        if later is not None:
            v.errors.append(f"There is a later leave from {later.start.isoformat()}. Give a return date before it.")
            v.ok = False
    if e.leaving_date and eff > e.leaving_date and end is not None:
        v.errors.append("The leave ends after the employee's leaving date.")
        v.ok = False
    if e.status != "active":
        v.warnings.append(f"This employee is marked {e.status}.")
    return v


def _flush_or_overlap(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        name = getattr(getattr(exc.orig, "diag", None), "constraint_name", "")
        if name == "ex_leave_requests_no_overlap":
            raise conflict("This leave overlaps another pending or approved leave of the same employee.") from exc
        raise


def _check_form(db: Session, e: Employee, f: dict[str, Any]) -> None:
    """The paper-form fields: the alternate staff must be another employee; dates in a sensible order."""
    alt = f.get("alternate_employee_id")
    if alt is not None:
        if alt == e.id:
            raise invalid("The alternate staff must be someone else.", {"field": "alternateEmployeeId"})
        if db.get(Employee, alt) is None:
            raise invalid("The alternate staff was not found.", {"field": "alternateEmployeeId"})
    dep, arr = f.get("departure_date"), f.get("arrival_date")
    if dep and arr and arr < dep:
        raise invalid("The date of arrival is before the date of departure.", {"field": "arrivalDate"})
    rel, col = f.get("passport_released_on"), f.get("passport_collected_on")
    if rel and col and col < rel:
        raise invalid("The passport is collected before it was released.", {"field": "passportCollectedOn"})


def create(db: Session, p: Principal, e: Employee, body: S.LeaveIn) -> tuple[LeaveRequest, list[str]]:
    _check_form(db, e, body.model_dump())
    lt = leave_type(db, body.leave_type)
    v = validate(db, e, lt.code, body.start_date, body.end_date)
    if not v.ok:
        raise invalid(" ".join(v.errors), {"errors": v.errors})
    lv = LeaveRequest(
        employee_id=e.id,
        leave_type_id=lt.id,
        start_date=body.start_date,
        end_date=body.end_date,
        days=v.days,
        status="pending",
        reason=body.reason,
        ticket_provided=body.ticket_provided,
        ticket_note=body.ticket_note,
        **{k: getattr(body, k) for k in FORM_FIELDS},
        requested_by=p.id,
        created_by=p.id,
        updated_by=p.id,
    )
    db.add(lv)
    _flush_or_overlap(db)
    sync_ticket(db, p, lv)
    audit.record(db, p.id, "create", "leave_request", lv.id, e.company_id, after=audit.snap(lv))
    return lv, v.warnings


TICKET_FIELDS = {"ticket_provided", "ticket_note"}
# Parts of the form filled while the leave runs or after it (contacts, finance, travel, passport): HR can
# change these and the ticket at any time, also on an approved leave. Dates and type stay locked.
LATER_FIELDS = TICKET_FIELDS | set(FORM_FIELDS)


def _apply_form(lv: LeaveRequest, changes: dict[str, Any]) -> None:
    for k in FORM_FIELDS:
        if k in changes:
            v = changes[k]
            setattr(lv, k, "" if v is None and isinstance(getattr(lv, k), str) else v)


def sync_ticket(db: Session, p: Principal, lv: LeaveRequest) -> None:
    """Keeps the air ticket record in step with the leave: a ticket marked as given on a live leave of an
    eligible employee is recorded on the leave's first day (so the ticket cycle moves on); otherwise the
    ticket made for this leave is removed."""
    t = db.scalar(select(AirTicket).where(AirTicket.leave_id == lv.id))
    e = lv.employee
    want = lv.ticket_provided is True and lv.status in ("pending", "approved") and e.ticket_eligible
    if not want:
        if t is not None:
            audit.record(db, p.id, "delete", "air_ticket", t.id, e.company_id, before=audit.snap(t))
            db.delete(t)
            db.flush()
        return
    note = lv.ticket_note
    if t is None:  # a ticket already on record for that day belongs to this leave
        t = db.scalar(
            select(AirTicket).where(
                AirTicket.employee_id == e.id, AirTicket.issued_on == lv.start_date, AirTicket.leave_id.is_(None)
            )
        )
    if t is None:
        t = AirTicket(employee_id=e.id, issued_on=lv.start_date, note=note, issued_by=p.id, created_by=p.id)
        db.add(t)
    before = audit.snap(t) if t.id else None
    t.leave_id, t.issued_on, t.note, t.updated_by = lv.id, lv.start_date, note or t.note, p.id
    db.flush()
    audit.record(
        db, p.id, "update" if before else "create", "air_ticket", t.id, e.company_id, before=before, after=audit.snap(t)
    )


def update(db: Session, p: Principal, lv: LeaveRequest, body: S.LeavePatch) -> tuple[LeaveRequest, list[str]]:
    changes = body.model_dump(exclude_unset=True)
    _check_form(db, lv.employee, {k: changes.get(k, getattr(lv, k)) for k in FORM_FIELDS})
    if lv.status == "approved" and changes and set(changes) <= LATER_FIELDS:
        # HR records the company ticket and the later parts of the form at any time, also after approval.
        before = audit.snap(lv)
        _apply_form(lv, changes)
        if "ticket_provided" in changes:
            lv.ticket_provided = changes["ticket_provided"]
        if "ticket_note" in changes:
            lv.ticket_note = changes["ticket_note"] or ""
        lv.updated_by = p.id
        db.flush()
        sync_ticket(db, p, lv)
        audit.record(
            db, p.id, "update", "leave_request", lv.id, lv.employee.company_id, before=before, after=audit.snap(lv)
        )
        return lv, []
    adding_return = (
        lv.status == "approved" and lv.end_date is None and set(changes) <= {"end_date", "reason"} | LATER_FIELDS
    )
    if lv.status != "pending" and not adding_return:
        raise conflict(f"Only pending leaves can be edited. This leave is {lv.status}.")
    if adding_return and changes.get("end_date") is None and "end_date" in changes:
        raise invalid("Give the return date.", {"field": "end_date"})
    for k in ("leave_type", "start_date"):
        if k in changes and changes[k] is None:
            raise invalid(f"{k} cannot be empty.", {"field": k})
    before = audit.snap(lv)
    lt = leave_type(db, changes["leave_type"]) if "leave_type" in changes else lv.leave_type
    start = changes.get("start_date", lv.start_date)
    end = changes.get("end_date", lv.end_date)
    v = validate(db, lv.employee, lt.code, start, end, exclude_id=lv.id)
    if not v.ok:
        raise invalid(" ".join(v.errors), {"errors": v.errors})
    lv.leave_type_id, lv.start_date, lv.end_date, lv.days = lt.id, start, end, v.days
    if "reason" in changes:
        lv.reason = changes["reason"] or ""
    if "ticket_provided" in changes:
        lv.ticket_provided = changes["ticket_provided"]
    if "ticket_note" in changes:
        lv.ticket_note = changes["ticket_note"] or ""
    _apply_form(lv, changes)
    lv.updated_by = p.id
    _flush_or_overlap(db)
    db.refresh(lv)
    sync_ticket(db, p, lv)
    audit.record(
        db, p.id, "update", "leave_request", lv.id, lv.employee.company_id, before=before, after=audit.snap(lv)
    )
    return lv, v.warnings


def _decide(
    db: Session, p: Principal, lv: LeaveRequest, status: str, note: str, allowed_from: tuple[str, ...]
) -> LeaveRequest:
    if lv.status not in allowed_from:
        raise conflict(f"This leave is already {lv.status}.")
    before = audit.snap(lv)
    lv.status = status
    lv.decision_note = note
    lv.updated_by = p.id
    if status in ("approved", "rejected"):
        lv.decided_by = p.id
        lv.decided_at = now_utc()
    db.flush()
    db.refresh(lv)
    sync_ticket(db, p, lv)  # a rejected or cancelled leave gives back its ticket
    audit.record(
        db,
        p.id,
        {"approved": "approve", "rejected": "reject", "cancelled": "cancel"}[status],
        "leave_request",
        lv.id,
        lv.employee.company_id,
        before=before,
        after=audit.snap(lv),
    )
    return lv


def approve(db: Session, p: Principal, lv: LeaveRequest, note: str) -> LeaveRequest:
    return _decide(db, p, lv, "approved", note, ("pending",))


def reject(db: Session, p: Principal, lv: LeaveRequest, note: str) -> LeaveRequest:
    if not note.strip():
        raise invalid("Give a reason for rejecting.", {"field": "note"})
    return _decide(db, p, lv, "rejected", note, ("pending",))


def cancel(db: Session, p: Principal, lv: LeaveRequest, note: str) -> LeaveRequest:
    return _decide(db, p, lv, "cancelled", note, ("pending", "approved"))


def list_stmt(
    companies: list[int] | None,
    employee_id: int | None = None,
    status: str | None = None,
    type_code: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> Select[LeaveRequest]:
    stmt = select(LeaveRequest).join(Employee, Employee.id == LeaveRequest.employee_id)
    if companies is not None:
        stmt = stmt.where(Employee.company_id.in_(companies))
    if employee_id is not None:
        stmt = stmt.where(LeaveRequest.employee_id == employee_id)
    if status:
        stmt = stmt.where(LeaveRequest.status == status)
    if type_code:
        stmt = stmt.join(LeaveType, LeaveType.id == LeaveRequest.leave_type_id).where(LeaveType.code == type_code)
    if date_from:
        stmt = stmt.where(or_(LeaveRequest.end_date >= date_from, LeaveRequest.end_date.is_(None)))
    if date_to:
        stmt = stmt.where(LeaveRequest.start_date <= date_to)
    return stmt


def add_adjustment(db: Session, p: Principal, e: Employee, body: S.AdjustmentIn) -> LeaveAdjustment:
    lt = leave_type(db, body.leave_type)
    if body.effective_date < e.joining_date:
        raise invalid("The effective date is before the joining date.", {"field": "effectiveDate"})
    a = LeaveAdjustment(
        employee_id=e.id,
        leave_type_id=lt.id,
        days=Decimal(str(body.days)),
        effective_date=body.effective_date,
        reason=body.reason,
        created_by=p.id,
        updated_by=p.id,
    )
    db.add(a)
    db.flush()
    audit.record(db, p.id, "create", "leave_adjustment", a.id, e.company_id, after=audit.snap(a))
    return a


def adjustment_out(a: LeaveAdjustment) -> S.AdjustmentOut:
    return S.AdjustmentOut(
        id=a.id,
        employee_id=a.employee_id,
        leave_type=a.leave_type.code,
        days=float(a.days),
        effective_date=a.effective_date,
        reason=a.reason,
        created_at=a.created_at,
    )
