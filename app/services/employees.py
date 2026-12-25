"""Employees: list, search, create, update, and the summary/stats views."""

from collections import Counter
from datetime import date, timedelta

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app import schemas as S
from app.clock import today
from app.deps import PageParams, Principal, Scope, ensure_company, ensure_person
from app.errors import conflict, invalid, not_found
from app.models import (
    Accommodation,
    AccommodationRoom,
    Cancellation,
    Company,
    Department,
    Employee,
    EmployeeDocument,
    EmployeeIncrement,
    User,
    VisitVisa,
)
from app.rules import leave_rules as R
from app.services import audit, facts, passports, present
from app.services.rules import RulesCache

SORTS = {
    "emp_no": Employee.emp_no,
    "name": Employee.first_name,
    "joining_date": Employee.joining_date,
    "department": Employee.department_id,
    "company": Company.name,
}


def get(db: Session, p: Principal, employee_id: int) -> Employee:
    e = db.get(Employee, employee_id)
    if e is None:
        raise not_found("Employee")
    ensure_person(p, e)
    return e


def filtered(
    people: Scope | None,
    q: str | None = None,
    department_id: int | None = None,
    category: str | None = None,
    status: str | None = None,
) -> Select[Employee]:
    stmt = select(Employee)
    if people is not None:
        stmt = people.on(stmt)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(Employee.first_name + " " + Employee.last_name).like(like),
                func.lower(Employee.legal_name).like(like),
                func.lower(Employee.emp_no).like(like),
                func.lower(Employee.designation).like(like),
            )
        )
    if department_id is not None:
        stmt = stmt.where(Employee.department_id == department_id)
    if category:
        stmt = stmt.where(Employee.category == category)
    if status:
        stmt = stmt.where(Employee.status == status)
    return stmt


def list_page(db: Session, stmt: Select[Employee], pp: PageParams, sort: str) -> tuple[list[Employee], int]:
    total = db.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    desc = sort.startswith("-")
    key = sort.lstrip("-")
    col = SORTS.get(key, Employee.emp_no)
    if key == "company":
        stmt = stmt.join(Company, Company.id == Employee.company_id)
    rows = db.scalars(stmt.order_by(col.desc() if desc else col, Employee.id).offset(pp.offset).limit(pp.size)).unique()
    return list(rows), total


def _check_department(db: Session, company_id: int, department_id: int) -> None:
    d = db.get(Department, department_id)
    if d is None or d.company_id != company_id:
        raise invalid("The department does not belong to this company.", {"field": "departmentId"})


def emp_no_taken(
    db: Session,
    p: Principal,
    emp_no: str,
    employee_id: int | None = None,
    visit_id: int | None = None,
    cancellation_id: int | None = None,
    what: str = "Employee number",
) -> str:
    """Why this employee number cannot be given, or "" when it is free. S, 2026-12-25: a number is never used twice,
    so it also counts employees who left, people at the E-Visa stage and cancelled visas. The ids are the person it is
    for: their own records do not count."""
    no = emp_no.strip().lower()

    def used(by: str, note: str = "") -> str:
        # a login limited to some companies or divisions is not told the name
        who = by.strip() if p.company_ids is None and p.divisions is None and by.strip() else "another person"
        return f"{what} {emp_no.strip()} is already used by {who}{f' ({note})' if note else ''}."

    e = db.scalar(select(Employee).where(func.lower(Employee.emp_no) == no, Employee.id != (employee_id or 0)))
    if e is not None:
        return used(e.full_name or f"{e.first_name} {e.last_name}", "left the company" if e.status == "left" else "")
    visits = select(VisitVisa).where(
        # the number given at E-Visa, also when that visa was cancelled later; and the visit visa codes
        (func.lower(VisitVisa.emp_no) == no) & VisitVisa.stage.in_(("e_visa", "cancelled"))
        | (func.lower(VisitVisa.code) == no)
    )
    for v in db.scalars(visits):
        if v.id == visit_id or (employee_id and v.employee_id == employee_id):
            continue
        return used(v.full_name, {"e_visa": "E-Visa", "cancelled": "cancelled visa"}.get(v.stage, "visit visa"))
    for c in db.scalars(select(Cancellation).where(func.lower(func.btrim(Cancellation.emp_code)) == no)):
        own = (employee_id and c.employee_id == employee_id) or (visit_id and c.visit_visa_id == visit_id)
        if own or c.id == cancellation_id:
            continue
        return used(c.full_name, "cancelled visa")
    return ""


def check_emp_no(
    db: Session, p: Principal, emp_no: str, employee_id: int | None = None, visit_id: int | None = None
) -> None:
    """Refuses a number someone else has or had (the ids are the person it is for)."""
    if taken := emp_no_taken(db, p, emp_no, employee_id, visit_id):
        raise conflict(taken, {"field": "empNo"})


def _check_dates(joining: date, leaving: date | None, status: str) -> None:
    if leaving and leaving < joining:
        raise invalid("The leaving date is before the joining date.", {"field": "leavingDate"})
    if status == "left" and not leaving:
        raise invalid("Enter the leaving date for an employee who has left.", {"field": "leavingDate"})


def has_increments(db: Session, employee_id: int) -> bool:
    """Once an increment is recorded (with its documents), the last increment date follows the increments."""
    q = select(EmployeeIncrement.id).where(
        EmployeeIncrement.employee_id == employee_id, EmployeeIncrement.status == "ready"
    )
    return db.scalar(q.limit(1)) is not None


def _check_increment(joining: date, increment: date | None) -> None:
    if increment is not None and increment < joining:
        raise invalid("The last increment date is before the joining date.", {"field": "lastIncrementDate"})


def check_accommodation(db: Session, acc_id: int | None, room_id: int | None) -> int | None:
    """The room must be in the chosen accommodation. Returns the accommodation id (taken from the room when only
    the room is given)."""
    if room_id is not None:
        room = db.get(AccommodationRoom, room_id)
        if room is None:
            raise invalid("Unknown room.", {"field": "accommodationRoomId"})
        if acc_id is not None and room.accommodation_id != acc_id:
            raise invalid("That room is in another accommodation.", {"field": "accommodationRoomId"})
        acc_id = room.accommodation_id
    if acc_id is not None:
        a = db.get(Accommodation, acc_id)
        if a is None:
            raise invalid("Unknown accommodation.", {"field": "accommodationId"})
        if a.closed_on is not None:
            raise invalid(f"{a.name} is closed. Choose another place.", {"field": "accommodationId"})
    return acc_id


def check_division(p: Principal, division: str) -> None:
    """A login limited to some divisions adds and keeps people only in those (S, 2026-12-23)."""
    if not p.sees_division(division):
        names = " or ".join(x.capitalize() for x in sorted(p.divisions or ()))
        raise invalid(f"Your login works with {names} only. Choose that division.", {"field": "division"})


def create(db: Session, p: Principal, body: S.EmployeeCreate, visit_id: int | None = None) -> Employee:
    ensure_company(p, body.company_id, "Company")
    check_division(p, body.division)
    _check_department(db, body.company_id, body.department_id)
    check_emp_no(db, p, body.emp_no, visit_id=visit_id)
    _check_dates(body.joining_date, body.leaving_date, body.status)
    _check_increment(body.joining_date, body.last_increment_date)
    types = [d.doc_type for d in body.documents]
    if len(types) != len(set(types)):
        raise invalid("Each document type can be given once.", {"field": "documents"})
    data = body.model_dump(exclude={"documents"})
    if not p.can("increments.manage"):
        data["last_increment_date"] = None
    data["accommodation_id"] = check_accommodation(db, body.accommodation_id, body.accommodation_room_id)
    if data["leave_salary_eligible"] is None or not p.can("leave_salary.view"):
        data["leave_salary_eligible"] = R.leave_salary_by_default(body.emp_no, body.nationality, body.division)
    e = Employee(**data, created_by=p.id, updated_by=p.id)
    e.documents = [EmployeeDocument(**d.model_dump(), created_by=p.id, updated_by=p.id) for d in body.documents]
    db.add(e)
    db.flush()
    audit.record(db, p.id, "create", "employee", e.id, e.company_id, after=audit.snap(e))
    return e


def update(db: Session, p: Principal, e: Employee, body: S.EmployeePatch) -> Employee:
    changes = body.model_dump(exclude_unset=True)
    # S, 2026-12-23: a login that cannot see these gets them empty, so what its form sends back must not change them
    if not p.can("increments.manage"):
        changes.pop("last_increment_date", None)
    if not p.can("leave_salary.view"):
        changes.pop("leave_salary_eligible", None)
    for k in (
        "company_id",
        "department_id",
        "emp_no",
        "first_name",
        "category",
        "joining_date",
        "status",
        "leave_salary_eligible",
        "country",
    ):
        if k in changes and changes[k] is None:
            raise invalid(f"{k} cannot be empty.", {"field": k})
    before = audit.snap(e)
    company_id = changes.get("company_id", e.company_id)
    department_id = changes.get("department_id", e.department_id)
    if "division" in changes:
        check_division(p, changes["division"] or "")
    if "company_id" in changes:
        ensure_company(p, company_id, "Company")
    if "company_id" in changes or "department_id" in changes:
        _check_department(db, company_id, department_id)
    if "emp_no" in changes and changes["emp_no"].lower() != e.emp_no.lower():
        check_emp_no(db, p, changes["emp_no"], employee_id=e.id)
    _check_dates(
        changes.get("joining_date", e.joining_date),
        changes.get("leaving_date", e.leaving_date),
        changes.get("status", e.status),
    )
    _check_increment(
        changes.get("joining_date", e.joining_date), changes.get("last_increment_date", e.last_increment_date)
    )
    if changes.get("last_increment_date", e.last_increment_date) != e.last_increment_date and has_increments(db, e.id):
        raise invalid(
            "The last increment date comes from the increments recorded on the employee page.",
            {"field": "lastIncrementDate"},
        )
    if "accommodation_id" in changes or "accommodation_room_id" in changes:
        acc = changes.get("accommodation_id", e.accommodation_id)
        room = changes.get("accommodation_room_id", e.accommodation_room_id)
        if "accommodation_id" in changes and "accommodation_room_id" not in changes and acc != e.accommodation_id:
            room = None  # moved to another accommodation: the old room no longer applies
        changes["accommodation_id"] = check_accommodation(db, acc, room)
        changes["accommodation_room_id"] = room
    if "passport_collected" in changes:
        passports.answer(e, changes.pop("passport_collected"), today())
    for k, v in changes.items():
        setattr(e, k, v)
    e.updated_by = p.id
    db.flush()
    db.refresh(e)
    audit.record(db, p.id, "update", "employee", e.id, e.company_id, before=before, after=audit.snap(e))
    return e


def last_and_next_leave(b: facts.Bundle, on: date) -> tuple[R.LeaveFacts | None, R.LeaveFacts | None]:
    approved = [lv for lv in b.leaves if lv.status == "approved"]
    past = sorted((lv for lv in approved if lv.start <= on), key=lambda lv: lv.start, reverse=True)
    future = sorted(
        (lv for lv in b.leaves if lv.status in ("approved", "pending") and lv.start > on), key=lambda lv: lv.start
    )
    return (past[0] if past else None), (future[0] if future else None)


def summary(db: Session, e: Employee, private: bool = True, increments: bool = True) -> S.EmployeeSummary:
    t = today()
    rules = RulesCache(db)
    b = facts.load(db, [e.id])[e.id]
    r = rules.get(e.company_id)
    last, nxt = last_and_next_leave(b, t)
    last_annual = next(
        (
            lv
            for lv in sorted(b.leaves, key=lambda x: x.start, reverse=True)
            if lv.type_code == "annual" and lv.status == "approved" and lv.start <= t
        ),
        None,
    )
    return S.EmployeeSummary(
        employee=present.employee_out(e, t, rules, private, increments),
        balances=[present.balance_out(x) for x in facts.balances(e, b, t, rules)],
        ticket=present.ticket_info_out(facts.ticket(e, b, t, rules)),
        last_leave=present.leave_brief(last, R.leave_days(last.start, last.end, r)) if last else None,
        next_leave=present.leave_brief(nxt, R.leave_days(nxt.start, nxt.end, r)) if nxt else None,
        next_leave_plan=R.next_leave_plan(e.category, last_annual.end, r) if last_annual else None,
    )


def search(db: Session, people: Scope | None, q: str, limit: int = 10) -> list[S.SearchHit]:
    t = today()
    rules = RulesCache(db)
    term = q.strip().lower()
    name = func.lower(Employee.first_name + " " + Employee.last_name)
    stmt = (
        filtered(people, q=term)
        .order_by((func.lower(Employee.emp_no) == term).desc(), func.similarity(name, term).desc(), Employee.emp_no)
        .limit(limit)
    )
    emps = list(db.scalars(stmt).unique())
    if not emps and len(term) >= 3:  # nothing contains the text: fall back to similar-sounding names (typos)
        sim = select(Employee).where(func.similarity(name, term) > 0.25)
        if people is not None:
            sim = people.on(sim)
        emps = list(db.scalars(sim.order_by(func.similarity(name, term).desc()).limit(limit)).unique())
    bundles = facts.load(db, [e.id for e in emps])
    out = []
    for e in emps:
        b = bundles[e.id]
        r = rules.get(e.company_id)
        last, _ = last_and_next_leave(b, t)
        annual = next((x for x in facts.balances(e, b, t, rules) if x.type_code == "annual"), None)
        out.append(
            S.SearchHit(
                id=e.id,
                emp_no=e.emp_no,
                full_name=e.full_name,
                company=present.company_ref(e.company),
                visa_sponsor=e.visa_sponsor,
                division=e.division,
                department=e.department.name,
                designation=e.designation,
                category=e.category,
                status=e.status,
                last_leave=present.leave_brief(last, R.leave_days(last.start, last.end, r)) if last else None,
                annual_remaining=annual.remaining if annual else None,
                ticket=present.ticket_info_out(facts.ticket(e, b, t, rules)),
            )
        )
    return out


def stats(db: Session, e: Employee) -> S.EmployeeStats:
    t = today()
    r = RulesCache(db).get(e.company_id)
    b = facts.load(db, [e.id], adjustments=False, tickets=False)[e.id]
    approved = [lv for lv in b.leaves if lv.status == "approved"]
    years: dict[int, Counter[str]] = {}
    for y in range(e.joining_date.year, t.year + 1):
        years[y] = Counter()
    for lv in approved:
        for y in range(lv.start.year, lv.end.year + 1):
            n = R.overlap_days(lv.start, lv.end, date(y, 1, 1), date(y, 12, 31), r)
            years.setdefault(y, Counter())[lv.type_code] += n
    months: list[S.MonthStat] = []
    y, m = t.year, t.month
    for _ in range(12):
        start = date(y, m, 1)
        end = date(y + (m == 12), m % 12 + 1, 1)
        last = end - timedelta(days=1)
        months.append(
            S.MonthStat(
                month=f"{y:04d}-{m:02d}", days=sum(R.overlap_days(lv.start, lv.end, start, last, r) for lv in approved)
            )
        )
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    by_type: Counter[str] = Counter()
    for lv in approved:
        by_type[lv.type_code] += R.leave_days(lv.start, lv.end, r)
    return S.EmployeeStats(
        by_year=[
            S.YearStat(
                year=y,
                annual=c["annual"],
                emergency=c["emergency"],
                other=c["other"],
                sick=c["sick"],
                maternity=c["maternity"],
            )
            for y, c in sorted(years.items())
        ],
        last_12_months=list(reversed(months)),
        by_type=dict(by_type),
        by_status=dict(Counter(lv.status for lv in b.leaves)),
    )


def user_names(db: Session, ids: set[int | None]) -> dict[int, str]:
    clean = {i for i in ids if i}
    if not clean:
        return {}
    return dict(db.execute(select(User.id, User.full_name).where(User.id.in_(clean))).tuples().all())
