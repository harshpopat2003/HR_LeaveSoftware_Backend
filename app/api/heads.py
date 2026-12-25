"""Heads of department (S, 2026-12-12): who heads which employees, and the head's own team pages.

Assigning (team.assign: System Administrator, Manager, HR, Finance): GET /heads, PUT /heads/{employee_id}/team.
The head's pages (team.leaves, their own login): GET /self/team, approve or reject a team leave first, and record a
leave for a team member, which is approved by them at once and goes on to HR and Finance, then the Manager."""

from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import clock
from app import schemas as S
from app.api.leaves import list_leave_types
from app.db import get_db
from app.deps import Principal, ensure_person, require, scope
from app.errors import conflict, invalid, not_found
from app.models import Company, Employee, LeaveApproval, LeaveRequest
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


# ---------------------------------------------------------------- assigning
@router.get("/heads", response_model=list[S.HeadOut])
def list_heads(p: Principal = Depends(require("team.assign")), db: Session = Depends(get_db)) -> list[S.HeadOut]:
    """Every head of department (a login with the Head of department role) with the employees assigned to them."""
    out = []
    for u in heads.head_logins(db):
        h = db.get(Employee, u.employee_id)
        if h is None or not p.sees_person(h):
            continue
        team = [e for e in heads.team_of(db, h.id) if p.sees_person(e)]
        out.append(S.HeadOut(head=_person(h), username=u.username, team=[_person(e) for e in team]))
    return out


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


@router.put("/heads/{employee_id}/team", response_model=S.HeadOut)
def set_team(
    employee_id: int,
    body: S.HeadTeamIn,
    p: Principal = Depends(require("team.assign")),
    db: Session = Depends(get_db),
) -> S.HeadOut:
    """Sets the employees this head of department approves leave for. An employee can have several heads: adding
    them here keeps their other heads, and all of them approve (S, 2026-12-24)."""
    if not heads.is_head(db, employee_id):
        raise not_found("Head of department")
    h = db.get(Employee, employee_id)
    assert h is not None
    ensure_person(p, h, "Head of department")
    want = set(body.employee_ids)
    if employee_id in want:
        raise invalid("A head of department cannot head themselves.", {"field": "employeeIds"})
    found = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(want))).unique()} if want else {}
    if len(found) != len(want) or not all(p.sees_person(e) for e in found.values()):
        raise invalid("One of the employees was not found.", {"field": "employeeIds"})
    current = {e.id for e in heads.team_of(db, h.id)}
    for e in heads.team_of(db, h.id):
        if e.id not in want and p.sees_person(e):  # people the login does not see stay in the team
            e.heads.remove(h)
    added = [e for e in found.values() if e.id not in current]
    for e in added:
        e.heads.append(h)
    db.flush()
    notify.head_added(db, h, added)
    audit.record(
        db, p.id, "update", "employee", h.id, h.company_id,
        label=f"Team of head of department {h.emp_no} {h.full_name}: {len(want)} employees",
    )  # fmt: skip
    db.commit()
    u = next(x for x in heads.head_logins(db) if x.employee_id == h.id)
    team = [e for e in heads.team_of(db, h.id) if p.sees_person(e)]
    return S.HeadOut(head=_person(h), username=u.username, team=[_person(e) for e in team])


# ---------------------------------------------------------------- the head's own pages
def _me(db: Session, p: Principal) -> Employee:
    e = db.get(Employee, p.user.employee_id) if p.user.employee_id else None
    if e is None:
        raise not_found("Your employee record")
    return e


def _member(db: Session, me: Employee, employee_id: int) -> Employee:
    e = db.get(Employee, employee_id)
    if e is None or not heads.heads_of(me.id, e):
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
    me = _me(db, p)
    team = heads.team_of(db, me.id)
    ids = [e.id for e in team if e.id != me.id]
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
        members=[S.TeamMemberOut(person=_person(e), away=away.get(e.id)) for e in team if e.id != me.id],
    )


@router.post("/self/team/leaves/{leave_id}/approve", response_model=S.TeamLeaveOut)
def approve_team_leave(
    leave_id: int, body: S.DecisionIn, p: Principal = Depends(require("team.leaves")), db: Session = Depends(get_db)
) -> S.TeamLeaveOut:
    me = _me(db, p)
    lv = db.get(LeaveRequest, leave_id)
    if lv is None or not heads.heads_of(me.id, lv.employee):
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
    me = _me(db, p)
    lv = db.get(LeaveRequest, leave_id)
    if lv is None or not heads.heads_of(me.id, lv.employee):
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
    e = _member(db, _me(db, p), employee_id)
    t = clock.today()
    rules = RulesCache(db)
    b = facts.load(db, [e.id], tickets=False)[e.id]
    rows = db.scalars(
        select(Employee)
        .where(Employee.company_id == e.company_id, Employee.status == "active", Employee.id != e.id)
        .order_by(Employee.emp_no)
    ).unique()
    return S.TeamLeaveForm(
        person=_person(e),
        joining_date=e.joining_date,
        balances=[present.balance_out(x) for x in facts.balances(e, b, t, rules)],
        leave_types=list_leave_types(False, p, db),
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
    e = _member(db, _me(db, p), body.employee_id)
    lt = leave_svc.leave_type(db, body.leave_type)
    v = leave_svc.validate(db, e, lt.code, body.start_date, body.end_date)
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
    me = _me(db, p)
    e = _member(db, me, body.employee_id)
    if e.status != "active":
        raise conflict("Only active employees can have leave recorded here. Ask HR.")
    if body.end_date < body.start_date:
        raise invalid("The last day is before the first day.", {"field": "endDate"})
    leave_svc.check_cover(db, e, body.alternate_employee_id, body.alternate_visit_visa_id)
    lv, warnings = leave_svc.create(db, p, e, S.LeaveIn(**body.model_dump()))
    own = next((a for a in lv.approvals if a.head_id == me.id), None)  # passed over: they are on leave themselves
    if own is None:
        own = LeaveApproval(step="hod", head_id=me.id)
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
