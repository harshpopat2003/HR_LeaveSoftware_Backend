"""Heads of department (S, 2026-12-12).

A head of department is an employee with their own login whose role lets them approve team leave (team.leaves).
Employees are assigned to them (employee_heads) by the System Administrator, Manager, HR or Finance. An employee can
have several heads (S, 2026-12-24): all of them approve the leave before HR and Finance, in any order. A head who is on
leave on the day the leave is requested is passed over; a head who goes on leave later still has to approve."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import now_utc, today
from app.models import Employee, LeaveApproval, LeaveRequest, Permission, Role, User, employee_heads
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


def heads_for(db: Session, e: Employee) -> list[Employee]:
    """The employee's heads of department who can approve: those with an active login."""
    if not e.heads:
        return []
    active = {u.employee_id for u in head_logins(db)}
    return [h for h in e.heads if h.id in active and h.id != e.id]


def waiting(db: Session, lv: LeaveRequest) -> list[Employee]:
    """The heads who still have to approve this leave. Once HR, Finance or the Manager has decided, a head added to
    the employee later is not asked any more."""
    if lv.status != "pending" or any(a.step != "hod" for a in lv.approvals):
        return []
    done = {a.head_id for a in lv.approvals}
    return [h for h in heads_for(db, lv.employee) if h.id not in done]


def pass_over_away(db: Session, lv: LeaveRequest) -> None:
    """On the day a leave is requested: the heads on leave that day are not asked, and it is noted."""
    for h in waiting(db, lv):
        if on_leave(db, h.id, today()):
            lv.approvals.append(
                LeaveApproval(step="hod", head_id=h.id, status="skipped", note=R.HOD_AWAY_NOTE, decided_at=now_utc())
            )
    db.flush()


def heads_of(p_employee_id: int | None, e: Employee) -> bool:
    """This login's employee is a head of department of e."""
    return p_employee_id is not None and e.id != p_employee_id and any(h.id == p_employee_id for h in e.heads)


def team_of(db: Session, head_id: int) -> list[Employee]:
    """The employees under this head of department."""
    return list(
        db.scalars(
            select(Employee)
            .join(employee_heads, employee_heads.c.employee_id == Employee.id)
            .where(employee_heads.c.head_id == head_id)
            .order_by(Employee.emp_no)
        ).unique()
    )
