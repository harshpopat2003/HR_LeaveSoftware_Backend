"""Does the company have the employee's passport (S, 2026-12-25)?

The answer is on the employee: passport_collected (Yes, No, or empty when nobody said). It comes from the employee
detail form, from HR on the employee page, and from the leaves: "Passport released" on a leave makes it No from that
day, "Passport collected" makes it Yes again."""

from datetime import date

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from app.clock import today
from app.deps import Principal
from app.models import Employee, LeaveRequest
from app.services import audit


def with_company(e: Employee, on: date) -> bool | None:
    """Yes, No or not answered, on that day."""
    if e.passport_out_on is not None and e.passport_out_on <= on:
        return False
    return e.passport_collected


def is_out(on: date) -> ColumnElement[bool]:
    """The same as a condition: employees whose passport is not with the company on that day."""
    return or_(Employee.passport_out_on <= on, Employee.passport_collected.is_(False))


def answer(e: Employee, value: bool | None, on: date) -> None:
    """HR's own answer. One that only repeats what is shown changes nothing, so a planned release date stays."""
    if value != with_company(e, on):
        e.passport_collected, e.passport_out_on = value, None


def follow_leave(db: Session, p: Principal, lv: LeaveRequest, before: tuple[date | None, date | None]) -> None:
    """After a leave was saved: the employee's answer follows its passport dates (released, collected), when they
    changed. An older leave does not overrule a later one on which the passport was handed out."""
    released, collected = lv.passport_released_on, lv.passport_collected_on
    if (released, collected) == before:
        return
    later = select(LeaveRequest.id).where(
        LeaveRequest.employee_id == lv.employee_id,
        LeaveRequest.id != lv.id,
        LeaveRequest.start_date > lv.start_date,
        LeaveRequest.status.in_(("pending", "approved")),
        LeaveRequest.passport_released_on.is_not(None),
    )
    if db.scalar(later.limit(1)) is not None:
        return
    if released is None and collected is None and before[0] is None and lv.start_date <= today():
        # HR takes back "collected" (S, 2026-12-26: Yes / No): the employee has it again, also without a release date
        _save(db, p, lv.employee, False, None)
        return
    out = released if released is not None and collected is None else None
    planned = out is not None and out > today()
    _save(db, p, lv.employee, out is None or planned, out if planned else None)


def leave_dropped(db: Session, p: Principal, lv: LeaveRequest) -> None:
    """A rejected or cancelled leave: the passport is not handed out on its planned date."""
    e = lv.employee
    if e.passport_out_on is not None and e.passport_out_on == lv.passport_released_on and e.passport_out_on > today():
        _save(db, p, e, e.passport_collected, None)


def _save(db: Session, p: Principal, e: Employee, value: bool | None, out_on: date | None) -> None:
    if (value, out_on) == (e.passport_collected, e.passport_out_on):
        return
    before = audit.snap(e)
    e.passport_collected, e.passport_out_on, e.updated_by = value, out_on, p.id
    db.flush()
    db.refresh(e, ["updated_at"])
    audit.record(db, p.id, "update", "employee", e.id, e.company_id, before=before, after=audit.snap(e))
