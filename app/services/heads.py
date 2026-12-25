"""Heads of department (S, 2026-12-12).

A head of department is an employee with their own login whose role lets them approve team leave (team.leaves).
Employees are assigned to them (employee_heads) by the System Administrator, Manager, HR or Finance. An employee can
have several heads (S, 2026-12-24): all of them approve the leave before HR and Finance, in any order. A head who is on
leave on the day the leave is requested is passed over; a head who goes on leave later still has to approve.

A head can also be on a visit visa (S, 2026-12-25), with a login made from their SPV code. Their leave is not in the
app, so they are never passed over. Made an employee, their team and approvals move with them; when their visa is
cancelled they are no longer a head."""

from datetime import date
from typing import Any

from sqlalchemy import Select, or_, select
from sqlalchemy.orm import Session, selectinload

from app.clock import now_utc, today
from app.models import (
    VISIT_ACTIVE,
    Employee,
    LeaveApproval,
    LeaveRequest,
    Permission,
    Role,
    User,
    VisitVisa,
    employee_heads,
    employee_visit_heads,
)
from app.rules import leave_rules as R

HEAD_PERMISSION = "team.leaves"

Head = Employee | VisitVisa
HeadKey = tuple[str, int]  # ("employee" | "visit_visa", id)


def key(h: Head) -> HeadKey:
    return ("visit_visa" if isinstance(h, VisitVisa) else "employee", h.id)


def login_key(u: User) -> HeadKey | None:
    """The person a login belongs to. The login of someone who was on a visit visa and is now an employee counts as
    that employee until it is replaced by one with the employee code; after a cancelled visa it is nobody's."""
    if u.employee_id is not None:
        return ("employee", u.employee_id)
    v = u.visit_visa
    if v is None:
        return None
    if v.stage == "converted":
        return ("employee", v.employee_id) if v.employee_id is not None else None
    return ("visit_visa", v.id) if v.stage in VISIT_ACTIVE else None


def approval_key(a: LeaveApproval) -> HeadKey | None:
    """Which head of department an approval is from."""
    if a.head_id is not None:
        return ("employee", a.head_id)
    return ("visit_visa", a.head_visit_visa_id) if a.head_visit_visa_id is not None else None


def approval_of(h: Head | None, **fields: Any) -> LeaveApproval:
    """The head of department approval row of this head."""
    visit = isinstance(h, VisitVisa)
    return LeaveApproval(
        step="hod",
        head_id=h.id if h is not None and not visit else None,
        head_visit_visa_id=h.id if h is not None and visit else None,
        **fields,
    )


def head_logins(db: Session) -> list[User]:
    """Active logins that head a department and belong to an employee or someone on the visit visa list."""
    rows = db.scalars(
        select(User)
        .join(Role, Role.id == User.role_id)
        .where(
            User.is_active.is_(True),
            or_(User.employee_id.is_not(None), User.visit_visa_id.is_not(None)),
            Role.permissions.any(Permission.key == HEAD_PERMISSION),
        )
        .order_by(User.full_name)
    ).unique()
    return [u for u in rows if login_key(u) is not None]


def person(db: Session, k: HeadKey | None) -> Head | None:
    if k is None:
        return None
    return db.get(VisitVisa, k[1]) if k[0] == "visit_visa" else db.get(Employee, k[1])


def is_head(db: Session, k: HeadKey) -> bool:
    return any(login_key(u) == k for u in head_logins(db))


def all_heads(e: Employee) -> list[Head]:
    """Everyone set as a head of department of this employee, whether they can sign in or not."""
    return [*e.heads, *e.visit_heads]


def add(e: Employee, h: Head) -> None:
    if isinstance(h, VisitVisa):
        e.visit_heads.append(h)
    else:
        e.heads.append(h)


def remove(e: Employee, h: Head) -> None:
    if isinstance(h, VisitVisa):
        e.visit_heads.remove(h)
    else:
        e.heads.remove(h)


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


def heads_for(db: Session, e: Employee) -> list[Head]:
    """The employee's heads of department who can approve: those with an active login."""
    mine = all_heads(e)
    if not mine:
        return []
    active = {login_key(u) for u in head_logins(db)}
    return [h for h in mine if key(h) in active and key(h) != key(e)]


def waiting(db: Session, lv: LeaveRequest) -> list[Head]:
    """The heads who still have to approve this leave. Once HR, Finance or the Manager has decided, a head added to
    the employee later is not asked any more."""
    if lv.status != "pending" or any(a.step != "hod" for a in lv.approvals):
        return []
    done = {approval_key(a) for a in lv.approvals}
    return [h for h in heads_for(db, lv.employee) if key(h) not in done]


def pass_over_away(db: Session, lv: LeaveRequest) -> None:
    """On the day a leave is requested: the heads on leave that day are not asked, and it is noted. The app has no
    leave of someone on a visit visa, so they are always asked."""
    for h in waiting(db, lv):
        if isinstance(h, Employee) and on_leave(db, h.id, today()):
            lv.approvals.append(approval_of(h, status="skipped", note=R.HOD_AWAY_NOTE, decided_at=now_utc()))
    db.flush()


def without_head(db: Session, stmt: Select[Employee]) -> list[tuple[Employee, str]]:
    """The active SPE and SPW whose leave no head of department approves, with a note where it needs one (S,
    2026-12-25). SPP (home staff) are left out: S asked for SPE and SPW."""
    active = {login_key(u) for u in head_logins(db)}
    rows = db.scalars(
        stmt.where(Employee.status == "active", Employee.category.in_(("A", "B")))
        .options(selectinload(Employee.heads), selectinload(Employee.visit_heads))
        .order_by(Employee.category, Employee.emp_no)
    ).unique()
    out = []
    for e in rows:
        mine = all_heads(e)
        if any(key(h) in active and key(h) != key(e) for h in mine):
            continue
        names = " and ".join(h.full_name for h in mine)
        if names:
            note = f"Under {names}, who cannot approve: no active Head of department login"
        else:
            note = "Is a head of department" if key(e) in active else ""
        out.append((e, note))
    return out


def heads_of(k: HeadKey | None, e: Employee) -> bool:
    """This person is a head of department of e."""
    return k is not None and key(e) != k and any(key(h) == k for h in all_heads(e))


def team_of(db: Session, k: HeadKey) -> list[Employee]:
    """The employees under this head of department."""
    if k[0] == "visit_visa":
        table, column = employee_visit_heads, employee_visit_heads.c.visit_visa_id
    else:
        table, column = employee_heads, employee_heads.c.head_id
    stmt = select(Employee).join(table, table.c.employee_id == Employee.id).where(column == k[1])
    return list(db.scalars(stmt.order_by(Employee.emp_no)).unique())


def made_employee(db: Session, v: VisitVisa, e: Employee) -> None:
    """A head on a visit visa became an employee: their team, and the approvals they gave, are now the employee's."""
    for member in team_of(db, key(v)):
        remove(member, v)
        if member.id != e.id:
            add(member, e)
    for a in db.scalars(select(LeaveApproval).where(LeaveApproval.head_visit_visa_id == v.id)):
        a.head_visit_visa_id, a.head_id = None, e.id
    db.flush()


def visa_cancelled(db: Session, v: VisitVisa) -> list[str]:
    """Someone whose visit visa is cancelled is no longer a head of department. Returns the codes of their team."""
    team = team_of(db, key(v))
    for member in team:
        remove(member, v)
    db.flush()
    return [e.emp_no for e in team]
