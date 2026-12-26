"""Heads of department (S, 2026-12-12): who heads which employees, and the head's own team pages. A head is an employee
or, since 2026-12-25, someone on a visit visa.

Assigning (team.assign: System Administrator, Manager, HR, Finance): GET /heads, PUT /heads/{head_id}/team.
The head's pages (team.leaves, their own login): GET /self/team, approve or reject a team leave first, and record a
leave for a team member, which is approved by them at once and goes on to HR and Finance, then the Manager."""

from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import clock
from app import schemas as S
from app.api.leaves import list_leave_types
from app.db import get_db
from app.deps import Principal, require, scope, visit_check
from app.errors import conflict, invalid, not_found
from app.models import Company, Employee, LeaveRequest, VisitVisa
from app.rules import leave_rules as R
from app.services import audit, facts, heads, notify, present
from app.services import employees as emp_svc
from app.services import leaves as leave_svc
from app.services.rules import RulesCache

router = APIRouter(tags=["heads"])


def _person(e: Employee) -> S.TeamPerson:
    return S.TeamPerson(
        id=e.id,
        ref=e.ref,
        emp_no=e.emp_no,
        name=e.full_name,
        designation=e.designation,
        department=e.department.name if e.department else "",
        branch=(e.branch or "").strip(),
        company=e.company.name if e.company else "",
        division=(e.division or "").strip(),
    )


def _head(h: heads.Head) -> S.TeamPerson:
    if isinstance(h, Employee):
        return _person(h)
    return S.TeamPerson(
        id=h.id,
        ref=h.ref,
        emp_no=h.code,
        name=h.full_name,
        designation=h.designation,
        department=h.department,
        branch="",
        company=h.company,
        division=h.division.strip(),
        kind="visit_visa",
    )


def _sees_head(db: Session, p: Principal, h: heads.Head) -> bool:
    return visit_check(db, p)(h) if isinstance(h, VisitVisa) else p.sees_person(h)


# ---------------------------------------------------------------- assigning
@router.get("/heads", response_model=list[S.HeadOut])
def list_heads(p: Principal = Depends(require("team.assign")), db: Session = Depends(get_db)) -> list[S.HeadOut]:
    """Every head of department (a login with the Head of department role) with the employees assigned to them."""
    out = []
    shown = set()
    # someone just made an employee can have two logins for a while: listed once, with the one of the employee code
    for u in sorted(heads.head_logins(db), key=lambda x: (x.full_name, x.employee_id is None)):
        k = heads.login_key(u)
        h = heads.person(db, k)
        if k is None or h is None or k in shown or not _sees_head(db, p, h):
            continue
        shown.add(k)
        out.append(_head_out(db, p, h, u.username))
    return out


def _head_out(db: Session, p: Principal, h: heads.Head, username: str) -> S.HeadOut:
    team = [_person(e) for e in heads.team_of(db, heads.key(h)) if p.sees_person(e)]
    return S.HeadOut(head=_head(h), username=username, team=team)


@router.get("/heads/missing", response_model=S.NoHeadOut)
def without_head(
    country: S.Country | None = None,
    division: str | None = Query(None, max_length=60),
    company: str | None = Query(None, max_length=120),
    p: Principal = Depends(require("team.assign")),
    db: Session = Depends(get_db),
) -> S.NoHeadOut:
    """The SPE and SPW who are not under any head of department, division by division (S, 2026-12-25)."""
    stmt = emp_svc.filtered(scope(p, None))
    if country:
        stmt = stmt.where(Employee.country == country)
    if division:
        stmt = stmt.where(func.upper(func.btrim(Employee.division)) == division.strip().upper())
    if company:
        stmt = stmt.where(Employee.company.has(func.lower(Company.name) == company.strip().lower()))
    groups: dict[str, list[S.NoHeadPerson]] = {}
    for e, note in heads.without_head(db, stmt):
        person = S.NoHeadPerson(**_person(e).model_dump(), category=e.category, country=e.country, note=note)
        groups.setdefault(person.division.upper(), []).append(person)

    def count(people: list[S.NoHeadPerson], category: str) -> int:
        return sum(x.category == category for x in people)

    divisions = [
        S.NoHeadDivision(division=k, executives=count(v, "A"), workers=count(v, "B"), people=v)
        for k, v in sorted(groups.items(), key=lambda x: (not x[0], x[0]))  # without a division: last
    ]
    return S.NoHeadOut(
        executives=sum(d.executives for d in divisions), workers=sum(d.workers for d in divisions), divisions=divisions
    )


@router.put("/heads/{head_id}/team", response_model=S.HeadOut)
def set_team(
    head_id: int,
    body: S.HeadTeamIn,
    kind: Literal["employee", "visit_visa"] = "employee",
    p: Principal = Depends(require("team.assign")),
    db: Session = Depends(get_db),
) -> S.HeadOut:
    """Sets the employees this head of department approves leave for. An employee can have several heads: adding
    them here keeps their other heads, and all of them approve (S, 2026-12-24)."""
    k = (kind, head_id)
    h = heads.person(db, k)
    if h is None or not heads.is_head(db, k) or not _sees_head(db, p, h):
        raise not_found("Head of department")
    want = set(body.employee_ids)
    if kind == "employee" and head_id in want:
        raise invalid("A head of department cannot head themselves.", {"field": "employeeIds"})
    found = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(want))).unique()} if want else {}
    if len(found) != len(want) or not all(p.sees_person(e) for e in found.values()):
        raise invalid("One of the employees was not found.", {"field": "employeeIds"})
    team = heads.team_of(db, k)
    current = {e.id for e in team}
    for e in team:
        if e.id not in want and p.sees_person(e):  # people the login does not see stay in the team
            heads.remove(e, h)
    added = [e for e in found.values() if e.id not in current]
    for e in added:
        heads.add(e, h)
    db.flush()
    notify.head_added(db, h, added)
    out = _head(h)
    audit.record(
        db, p.id, "update", kind, h.id, h.company_id if isinstance(h, Employee) else None,
        label=f"Team of head of department {out.emp_no} {out.name}: {len(want)} employees",
    )  # fmt: skip
    db.commit()
    u = next(x for x in heads.head_logins(db) if heads.login_key(x) == k)
    return _head_out(db, p, h, u.username)


# ---------------------------------------------------------------- the head's own pages
OWN_LEAVE = "To apply for your own leave, contact HR."  # S, 2026-12-25: the app has no leave of visit visa people


def _me(p: Principal) -> heads.HeadKey:
    k = heads.login_key(p.user)
    if k is None:
        raise not_found("Your employee record")
    return k


def _member(db: Session, me: heads.HeadKey, employee_id: int) -> Employee:
    e = db.get(Employee, employee_id)
    if e is None or not heads.heads_of(me, e):
        raise not_found("Employee")  # someone outside the team is not shown
    return e


def _team_leave(db: Session, p: Principal, lv: LeaveRequest, rules: RulesCache, bundles: dict) -> S.TeamLeaveOut:
    bal = next(
        (
            b
            for b in facts.balances(lv.employee, bundles[lv.employee_id], lv.start_date, rules)
            if b.type_code == lv.leave_type.code
        ),
        None,
    )
    o = present.leave_out(lv)
    return S.TeamLeaveOut(
        id=lv.id,
        employee=_person(lv.employee),
        leave_type=o.leave_type,
        leave_type_name=o.leave_type_name,
        start_date=o.start_date,
        end_date=o.end_date,
        days=o.days,
        taken_from=o.taken_from,
        taken_to=o.taken_to,
        rejoined=o.rejoined,
        status=o.status,
        reason=o.reason,
        decision_note=o.decision_note,
        approvals=o.approvals,
        balance=present.balance_out(bal) if bal else None,
        can_decide="hod" in leave_svc.signable_steps(db, p, lv),
        created_at=o.created_at,
    )


@router.get("/self/team", response_model=S.TeamOut)
def my_team(p: Principal = Depends(require("team.leaves")), db: Session = Depends(get_db)) -> S.TeamOut:
    """The head's team: leave waiting for their approval, every team leave of the last 90 days and ahead, and who is
    away today."""
    me = _me(p)
    team = [e for e in heads.team_of(db, me) if heads.key(e) != me]
    ids = [e.id for e in team]
    t = clock.today()
    rows = (
        list(
            db.scalars(
                select(LeaveRequest)
                .where(
                    LeaveRequest.employee_id.in_(ids),
                    LeaveRequest.status.in_(("pending", "approved", "rejected")),
                )
                .order_by(LeaveRequest.start_date.desc(), LeaveRequest.id.desc())
            ).unique()
        )
        if ids
        else []
    )
    bundles = facts.load(db, ids, tickets=False)
    rules = RulesCache(db)
    leaves = [_team_leave(db, p, lv, rules, bundles) for lv in rows]
    since = t - timedelta(days=90)
    recent = [x for x in leaves if x.status == "pending" or (x.taken_to or t) >= since]
    away = {
        x.employee.id: x
        for x in leaves
        if x.status == "approved" and x.taken_from and x.taken_from <= t and (x.taken_to is None or t <= x.taken_to)
    }
    return S.TeamOut(
        waiting=[x for x in leaves if x.can_decide],
        leaves=recent,
        members=[S.TeamMemberOut(person=_person(e), away=away.get(e.id)) for e in team],
        own_leave=OWN_LEAVE if p.user.visit_visa_id is not None else "",
    )


@router.post("/self/team/leaves/{leave_id}/approve", response_model=S.TeamLeaveOut)
def approve_team_leave(
    leave_id: int, body: S.DecisionIn, p: Principal = Depends(require("team.leaves")), db: Session = Depends(get_db)
) -> S.TeamLeaveOut:
    me = _me(p)
    lv = db.get(LeaveRequest, leave_id)
    if lv is None or not heads.heads_of(me, lv.employee):
        raise not_found("Leave")
    before = leave_svc.open_steps(db, lv)
    lv = leave_svc.approve(db, p, lv, body.note, "hod")
    notify.leave_moved(db, lv, before)
    db.commit()
    return _team_leave(db, p, lv, RulesCache(db), facts.load(db, [lv.employee_id], tickets=False))


@router.post("/self/team/leaves/{leave_id}/reject", response_model=S.TeamLeaveOut)
def reject_team_leave(
    leave_id: int, body: S.DecisionIn, p: Principal = Depends(require("team.leaves")), db: Session = Depends(get_db)
) -> S.TeamLeaveOut:
    me = _me(p)
    lv = db.get(LeaveRequest, leave_id)
    if lv is None or not heads.heads_of(me, lv.employee):
        raise not_found("Leave")
    lv = leave_svc.reject(db, p, lv, body.note, "hod")
    db.commit()
    return _team_leave(db, p, lv, RulesCache(db), facts.load(db, [lv.employee_id], tickets=False))


@router.get("/self/team/{employee_id}/form", response_model=S.TeamLeaveForm)
def team_leave_form(
    employee_id: int, p: Principal = Depends(require("team.leaves")), db: Session = Depends(get_db)
) -> S.TeamLeaveForm:
    """What the head needs to record a leave for a team member: their job facts, balances, the leave types and the
    colleagues who could cover."""
    e = _member(db, _me(p), employee_id)
    t = clock.today()
    rules = RulesCache(db)
    b = facts.load(db, [e.id], tickets=False)[e.id]
    last, _ = emp_svc.last_and_next_leave(b, t)
    rows = db.scalars(
        select(Employee)
        .where(Employee.company_id == e.company_id, Employee.status == "active", Employee.id != e.id)
        .order_by(Employee.emp_no)
    ).unique()
    return S.TeamLeaveForm(
        person=_person(e),
        joining_date=e.joining_date,
        last_leave=present.leave_brief(last, R.leave_days(last.start, last.end, rules.get(e.company_id)))
        if last
        else None,
        balances=[present.balance_out(x) for x in facts.balances(e, b, t, rules)],
        leave_types=list_leave_types(False, p, db),
        leave_salary_eligible=e.leave_salary_eligible,
        colleagues=[S.Colleague(id=x.id, emp_no=x.emp_no, name=x.full_name, designation=x.designation) for x in rows]
        + [
            S.Colleague(id=v.id, emp_no=v.code, name=v.full_name, designation=v.designation, kind="visit_visa")
            for v in leave_svc.cover_visas(db, e)
        ],
        can_apply=e.status == "active",
    )


@router.post("/self/team/leaves/preview", response_model=S.ValidationOut)
def preview_team_leave(
    body: S.TeamLeaveIn, p: Principal = Depends(require("team.leaves")), db: Session = Depends(get_db)
) -> S.ValidationOut:
    e = _member(db, _me(p), body.employee_id)
    lt = leave_svc.leave_type(db, body.leave_type)
    v = leave_svc.validate(db, e, lt.code, body.start_date, body.end_date, within_balance=True)
    if body.end_date < body.start_date:
        v.errors.append("The last day is before the first day.")
        v.ok = False
    return S.ValidationOut(ok=v.ok, errors=v.errors, warnings=v.warnings, days=v.days)


@router.post("/self/team/leaves", response_model=S.LeaveSaved, status_code=201)
def record_team_leave(
    body: S.TeamLeaveIn, p: Principal = Depends(require("team.leaves")), db: Session = Depends(get_db)
) -> S.LeaveSaved:
    """Records a leave for a team member. The head's approval is given at once (S, 2026-12-12). The employee's other
    heads of department still approve it (S, 2026-12-24); then HR and Finance, and the Manager at the end."""
    me = _me(p)
    e = _member(db, me, body.employee_id)
    if e.status != "active":
        raise conflict("Only active employees can have leave recorded here. Ask HR.")
    if body.end_date < body.start_date:
        raise invalid("The last day is before the first day.", {"field": "endDate"})
    leave_svc.check_required(body.model_dump(), e)
    leave_svc.check_cover(db, e, body.alternate_employee_id, body.alternate_visit_visa_id)
    lv, warnings = leave_svc.create(db, p, e, S.LeaveIn(**body.model_dump()), within_balance=True)
    # already there when they are on leave themselves (passed over)
    own = next((a for a in lv.approvals if heads.approval_key(a) == me), None)
    if own is None:
        own = heads.approval_of(heads.person(db, me))
        lv.approvals.append(own)
    own.status, own.note = "approved", "Recorded by the head of department"
    own.decided_by, own.decided_at = p.id, clock.now_utc()
    db.flush()
    audit.record(
        db, p.id, "approve", "leave_approval", lv.id, e.company_id,
        after={"step": "hod", "status": "approved", "note": "Recorded by the head of department"},
    )  # fmt: skip
    notify.leave_waits(db, lv, leave_svc.open_steps(db, lv))
    db.commit()
    db.refresh(lv)
    return S.LeaveSaved(leave=present.leave_out(lv), warnings=warnings)
