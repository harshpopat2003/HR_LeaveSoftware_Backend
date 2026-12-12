"""Heads of department (S, 2026-12-12).

A head of department is an employee with their own login whose role lets them approve team leave (team.leaves).
Employees are assigned to them (employees.head_id) by the System Administrator, Manager, HR or Finance. The head
approves their team's leave first; while the head is on leave, HR and Finance go ahead without them."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import today
from app.models import Employee, LeaveRequest, Permission, Role, User
from app.rules import leave_rules as R

HEAD_PERMISSION = "team.leaves"


def head_logins(db: Session) -> list[User]:
    """Active logins that head a department and belong to an employee."""
    return list(
        db.scalars(
            select(User)
            .join(Role, Role.id == User.role_id)
            .where(
                User.is_active.is_(True),
                User.employee_id.is_not(None),
                Role.permissions.any(Permission.key == HEAD_PERMISSION),
            )
            .order_by(User.full_name)
        ).unique()
    )


def is_head(db: Session, employee_id: int | None) -> bool:
    if employee_id is None:
        return False
    return any(u.employee_id == employee_id for u in head_logins(db))


def on_leave(db: Session, employee_id: int, day: date) -> bool:
    """Away on an approved leave that day: HR's dates once they rejoined, else the requested dates (an open leave
    counts until they are back)."""
    rows = db.scalars(
        select(LeaveRequest).where(LeaveRequest.employee_id == employee_id, LeaveRequest.status == "approved")
    )
    for lv in rows:
        start, end = R.taken_dates(lv.start_date, lv.end_date, lv.last_working_date, lv.rejoining_date)
        if start <= day and (end is None or day <= end):
            return True
    return False


def head_state(db: Session, e: Employee) -> str:
    """'none' (no head of department with a login), 'here', or 'away' (on leave today)."""
    if e.head_id is None or e.head_id == e.id or not is_head(db, e.head_id):
        return "none"
    return "away" if on_leave(db, e.head_id, today()) else "here"


def heads_of(p_employee_id: int | None, e: Employee) -> bool:
    """This login's employee is the head of department of e."""
    return p_employee_id is not None and e.head_id == p_employee_id and e.id != p_employee_id
