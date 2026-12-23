"""Visit visas (people not yet employees), turning them into employees, and cancelled visas.

The flow:
- a person arrives on a visit visa and is added to the visit visa list (code SPV###);
- when their employment visa is done, HR makes them an employee: the visit visa record is marked
  'converted' and linked to the new employee;
- or their visa is cancelled: the visit visa record is marked 'cancelled' and copied to the cancelled list.
  S, 2026-12-16: someone who still has company assets first hands them back (each hand-back approved by a
  manager); until the last one is approved the visa waits ("Waiting for asset return") and then moves on its own;
- an employee whose visa is cancelled is marked 'left' and copied to the cancelled list with the
  last working day and the residence cancel date.
"""

import re
from collections.abc import Callable
from datetime import date
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, object_session

from app import schemas as S
from app.deps import Principal, company_name_check, ensure_person
from app.errors import conflict, invalid, not_found
from app.models import Asset, AssetMovement, Cancellation, Employee, VisitVisa
from app.services import accommodation, audit, files
from app.services import employees as emp_svc

PREFIX = {"A": "SPE", "B": "SPW", "C": "SPP"}
VISIT_PREFIX = "SPV"


def _next(codes: list[str], prefix: str) -> str:
    nums = [int(m.group(1)) for c in codes if (m := re.fullmatch(rf"{prefix}(\d+)", c.upper()))]
    # only codes that are the prefix plus digits set the width: SPWC001 (KSA) must not make SPW0231 (S, 2026-12-22)
    width = max((len(c) - len(prefix) for c in codes if re.fullmatch(rf"{prefix}\d+", c.upper())), default=3)
    return f"{prefix}{(max(nums, default=0) + 1):0{width}d}"


def next_employee_no(db: Session, category: str) -> str:
    """Next number for the category's prefix (SPE / SPW / SPP), counting current, former and cancelled people."""
    prefix = PREFIX[category]
    codes = list(db.scalars(select(Employee.emp_no).where(Employee.emp_no.ilike(f"{prefix}%"))))
    codes += list(db.scalars(select(Cancellation.emp_code).where(Cancellation.emp_code.ilike(f"{prefix}%"))))
    return _next(codes, prefix)


def next_visit_code(db: Session) -> str:
    codes = list(db.scalars(select(VisitVisa.code)))
    codes += list(db.scalars(select(Cancellation.emp_code).where(Cancellation.emp_code.ilike(f"{VISIT_PREFIX}%"))))
    return _next(codes, VISIT_PREFIX)


def remaining_days(v: VisitVisa, today: date) -> int | None:
    return (v.visa_expiry_date - today).days if v.visa_expiry_date else None


def held_assets(db: Session, visit_id: int) -> list[Asset]:
    """The company assets a visit visa person has now (S, 2026-12-16)."""
    stmt = select(Asset).where(Asset.visit_visa_id == visit_id, Asset.status == "assigned").order_by(Asset.code)
    return list(db.scalars(stmt))


def visit_out(v: VisitVisa, today: date) -> S.VisitVisaOut:
    out = S.VisitVisaOut.model_validate(v)
    sess = object_session(v)
    if v.stage == "open" and sess is not None:
        out.assets_held = len(held_assets(sess, v.id))
    if v.cancel_waiting:
        w = v.cancel_waiting
        out.cancel_waiting = S.CancelWaitingOut(
            last_working_day=w.get("last_working_day"), comments=w.get("comments", ""), asked_on=w.get("asked_on")
        )
    out.remaining_days = remaining_days(v, today) if v.stage == "open" else None
    if v.stage == "open":
        out.place = accommodation.place_brief(v.accommodation, v.accommodation_room, today)
    else:
        out.accommodation_id = out.accommodation_room_id = None
    if v.employee_id:
        e = sess.get(Employee, v.employee_id) if sess else None
        out.employee_ref = e.ref if e else None
    return out


# ---------------------------------------------------------------- visit visas
def list_visits(db: Session, p: Principal, stage: str | None, q: str | None) -> list[VisitVisa]:
    stmt = select(VisitVisa)
    if stage:
        stmt = stmt.where(VisitVisa.stage == stage)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(or_(func.lower(VisitVisa.full_name).like(like), func.lower(VisitVisa.code).like(like)))
    ok = company_name_check(db, p)
    rows = db.scalars(stmt.order_by(VisitVisa.visa_expiry_date.asc().nulls_last(), VisitVisa.code))
    return [v for v in rows if ok(v.company)]


def get_visit(db: Session, p: Principal, visit_id: int) -> VisitVisa:
    v = db.get(VisitVisa, visit_id)
    if v is None or not company_name_check(db, p)(v.company):
        raise not_found("Visit visa record")
    return v


def _check_code(db: Session, code: str, exclude: int | None = None) -> None:
    stmt = select(VisitVisa.id).where(func.lower(VisitVisa.code) == code.lower())
    if exclude:
        stmt = stmt.where(VisitVisa.id != exclude)
    if db.scalar(stmt):
        raise conflict(f"Code {code} is already used.", {"field": "code"})


def _check_company(db: Session, p: Principal, company: str) -> None:
    """A login limited to some divisions must choose one of its companies, or the visa would vanish from its list."""
    if not company_name_check(db, p)(company):
        raise invalid("Choose a company of your division.", {"field": "company"})


def _check_open(v: VisitVisa) -> None:
    if v.stage != "open":
        what = "made an employee" if v.stage == "converted" else "cancelled"
        raise conflict(f"{v.full_name} has already been {what}.")


def _check_not_leaving(v: VisitVisa) -> None:
    if v.cancel_waiting:
        raise conflict(f"{v.full_name}'s visa is being cancelled (waiting for asset return). Stop the cancel first.")


def create_visit(db: Session, p: Principal, body: S.VisitVisaIn) -> VisitVisa:
    code = body.code.upper() or next_visit_code(db)
    _check_code(db, code)
    _check_company(db, p, body.company)
    data = body.model_dump(exclude={"code"})
    data["accommodation_id"] = emp_svc.check_accommodation(db, body.accommodation_id, body.accommodation_room_id)
    v = VisitVisa(**data, code=code, created_by=p.id, updated_by=p.id)
    db.add(v)
    db.flush()
    audit.record(db, p.id, "create", "visit_visa", v.id, after=audit.snap(v))
    return v


def update_visit(db: Session, p: Principal, v: VisitVisa, body: S.VisitVisaIn) -> VisitVisa:
    before = audit.snap(v)
    code = body.code.upper() or v.code
    _check_code(db, code, exclude=v.id)
    _check_company(db, p, body.company)
    data = body.model_dump(exclude={"code"})
    data["accommodation_id"] = emp_svc.check_accommodation(db, body.accommodation_id, body.accommodation_room_id)
    for k, val in data.items():
        setattr(v, k, val)
    v.code = code
    v.updated_by = p.id
    db.flush()
    audit.record(db, p.id, "update", "visit_visa", v.id, before=before, after=audit.snap(v))
    return v


def save_joining_form(db: Session, p: Principal, v: VisitVisa, body: S.JoiningForm) -> VisitVisa:
    """Saves the Employee Detail Form of a visit visa person (replaces what was there)."""
    if v.stage == "cancelled":
        raise conflict("This visa was cancelled.")
    before = {"joining_form": v.joining_form}
    v.joining_form = body.model_dump(mode="json")
    v.updated_by = p.id
    db.flush()
    audit.record(db, p.id, "update", "visit_visa", v.id, before=before, after={"joining_form": v.joining_form})
    return v


def delete_visit(db: Session, p: Principal, v: VisitVisa) -> None:
    _check_open(v)
    if held_assets(db, v.id):
        raise conflict(f"{v.full_name} has company assets. Get them handed back first.")
    audit.record(db, p.id, "delete", "visit_visa", v.id, before=audit.snap(v))
    files.keep_for_visit(db, v)
    db.delete(v)
    db.flush()


def convert(db: Session, p: Principal, v: VisitVisa, body: S.EmployeeCreate) -> Employee:
    """Make the visit visa person an employee. The employee details come from the form, which starts
    from the visit visa details."""
    _check_open(v)
    _check_not_leaving(v)
    e = emp_svc.create(db, p, body)
    if e.accommodation_id is None and v.accommodation_id is not None:
        # where the person stays moves to the employee (S, 2026-12-14), unless the form placed them elsewhere
        e.accommodation_id, e.accommodation_room_id = v.accommodation_id, v.accommodation_room_id
    v.accommodation_id = v.accommodation_room_id = None
    # the assets they have move to the employee too, and so do hand-backs waiting for approval (S, 2026-12-16)
    for a in held_assets(db, v.id):
        a.visit_visa_id, a.employee_id = None, e.id
    for m in db.scalars(select(AssetMovement).where(AssetMovement.from_visit_visa_id == v.id,
                                                    AssetMovement.status == "pending")):  # fmt: skip
        m.from_visit_visa_id, m.from_employee_id = None, e.id
    v.stage, v.employee_id, v.updated_by = "converted", e.id, p.id
    files.move_to_employee(db, v.id, e.id)
    db.flush()
    audit.record(db, p.id, "convert", "visit_visa", v.id, after={"employee_id": e.id, "emp_no": e.emp_no})
    return e


def cancel_visit(db: Session, p: Principal, v: VisitVisa, body: S.CancelVisitVisaIn) -> Cancellation | None:
    """Cancels a visit visa. Someone who still has company assets must have a hand-back asked for each one;
    the visa then waits (None is returned) and moves to cancelled visas when the last hand-back is approved."""
    _check_open(v)
    _check_not_leaving(v)
    held = held_assets(db, v.id)
    if held:
        waiting = {m.asset_id for m in db.scalars(select(AssetMovement).where(
            AssetMovement.asset_id.in_([a.id for a in held]), AssetMovement.status == "pending",
            AssetMovement.kind == "returned"))}  # fmt: skip
        missing = [a.code for a in held if a.id not in waiting]
        if missing:
            raise conflict(f"Ask for the hand back of {', '.join(missing)} first.", {"assets": missing})
        v.cancel_waiting = {
            "last_working_day": body.last_working_day.isoformat() if body.last_working_day else None,
            "comments": body.comments, "asked_on": date.today().isoformat(), "by": p.id,
        }  # fmt: skip
        v.updated_by = p.id
        db.flush()
        audit.record(db, p.id, "update", "visit_visa", v.id, after={"cancel_waiting": v.cancel_waiting},
                     label=f"{v.code} {v.full_name}: visa cancel waiting for asset return")  # fmt: skip
        return None
    return _cancel(db, p, v, body)


def finish_waiting_cancel(db: Session, p: Principal, visit_id: int | None) -> Cancellation | None:
    """After a hand-back is approved: a visa waiting to be cancelled moves on once nothing is left with them."""
    v = db.get(VisitVisa, visit_id) if visit_id else None
    if v is None or v.stage != "open" or not v.cancel_waiting or held_assets(db, v.id):
        return None
    w: dict[str, Any] = v.cancel_waiting
    body = S.CancelVisitVisaIn(last_working_day=w.get("last_working_day"), comments=w.get("comments", ""))
    v.cancel_waiting = None
    return _cancel(db, p, v, body)


def stop_waiting_cancel(db: Session, p: Principal, v: VisitVisa) -> VisitVisa:
    """Stops a cancel that waits for assets (the person stays on the visit visa list). Hand-backs already
    asked for stay as they are."""
    if not v.cancel_waiting:
        raise conflict("This visa is not waiting to be cancelled.")
    before = {"cancel_waiting": v.cancel_waiting}
    v.cancel_waiting, v.updated_by = None, p.id
    db.flush()
    audit.record(db, p.id, "update", "visit_visa", v.id, before=before, after={"cancel_waiting": None},
                 label=f"{v.code} {v.full_name}: visa cancel stopped")  # fmt: skip
    return v


def _cancel(db: Session, p: Principal, v: VisitVisa, body: S.CancelVisitVisaIn) -> Cancellation:
    c = Cancellation(
        source="visit_visa",
        visit_visa_id=v.id,
        emp_code=v.code,
        full_name=v.full_name,
        nationality=v.nationality,
        home_state=v.home_state,
        passport_number=v.passport_number,
        mobile=v.mobile,
        company=v.company,
        department=v.department,
        designation=v.designation,
        joining_date=v.joining_date,
        visa_in_date=v.visa_in_date,
        visa_expiry=v.visa_expiry_date,
        visa_status=v.visa_status,
        family=v.family,
        last_working_day=body.last_working_day,
        comments="\n".join(x for x in (v.comments, body.comments) if x),
        created_by=p.id,
        updated_by=p.id,
    )
    db.add(c)
    v.stage, v.updated_by = "cancelled", p.id
    v.accommodation_id = v.accommodation_room_id = None
    db.flush()
    audit.record(db, p.id, "cancel", "visit_visa", v.id, after={"cancellation_id": c.id})
    return c


# ---------------------------------------------------------------- employees
def cancel_employee(db: Session, p: Principal, e: Employee, body: S.CancelEmployeeIn) -> Cancellation:
    """Cancel an employee's visa: the employee is marked as left on the last working day (their leave and
    ticket history stays) and their details are copied to the cancelled list."""
    if e.status == "left":
        raise conflict(f"{e.full_name} has already left.")
    if body.last_working_day < e.joining_date:
        raise invalid("The last working day is before the joining date.", {"field": "lastWorkingDay"})
    docs = {d.doc_type: d for d in e.documents}

    def num(t: str) -> str:
        return docs[t].doc_number if t in docs else ""

    def exp(t: str) -> date | None:
        return docs[t].expiry_date if t in docs else None

    c = Cancellation(
        source="employee",
        employee_id=e.id,
        emp_code=e.emp_no,
        full_name=e.full_name,
        date_of_birth=e.date_of_birth,
        gender=body.gender or e.gender,
        marital_status=body.marital_status,
        nationality=e.nationality,
        home_state=e.home_state,
        joining_date=e.joining_date,
        company=e.company.name,
        department=e.department.name if e.department else "",
        designation=e.designation,
        category=e.category,
        branch=body.branch,
        visa_issuance_emirates=body.visa_issuance_emirates,
        work_emirates=body.work_emirates,
        passport_number=num("passport"),
        passport_expiry=exp("passport"),
        emirates_id_number=num("emirates_id"),
        emirates_id_expiry=exp("emirates_id"),
        visa_number=body.visa_number or num("residence_visa"),
        visa_file_number=e.visa_file_number,
        visa_sponsor=e.visa_sponsor,
        visa_expiry=exp("residence_visa"),
        work_permit_expiry=exp("work_permit"),
        person_code=e.person_code,
        card_number=num("work_permit"),
        mobile=e.mobile,
        family=e.family,
        last_working_day=body.last_working_day,
        residence_cancel_date=body.residence_cancel_date,
        comments=body.comments,
        created_by=p.id,
        updated_by=p.id,
    )
    db.add(c)
    before = audit.snap(e)
    e.status, e.leaving_date, e.updated_by = "left", body.last_working_day, p.id
    db.flush()
    audit.record(db, p.id, "update", "employee", e.id, e.company_id, before=before, after=audit.snap(e))
    audit.record(db, p.id, "cancel", "employee", e.id, e.company_id, after={"cancellation_id": c.id})
    return c


# ---------------------------------------------------------------- cancelled list
def list_cancellations(db: Session, p: Principal, q: str | None, source: str | None) -> list[Cancellation]:
    stmt = select(Cancellation)
    if source:
        stmt = stmt.where(Cancellation.source == source)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(Cancellation.full_name).like(like),
                func.lower(Cancellation.emp_code).like(like),
                func.lower(Cancellation.passport_number).like(like),
                func.lower(Cancellation.emirates_id_number).like(like),
            )
        )
    rows = db.scalars(stmt.order_by(Cancellation.last_working_day.desc().nulls_last(), Cancellation.id.desc()))
    ok = _visible(db, p)
    return [c for c in rows if ok(c)]


def leavers(db: Session, p: Principal) -> list[S.LeaverRow]:
    """Former employees (from the cancelled list) with their joining and last working dates, for attrition."""
    rows = db.scalars(select(Cancellation).where(Cancellation.source == "employee").order_by(Cancellation.id))
    ok = _visible(db, p)
    return [
        S.LeaverRow(
            emp_code=c.emp_code,
            full_name=c.full_name,
            company=c.company,
            visa_sponsor=c.visa_sponsor,
            department=c.department,
            category=c.category,
            joining_date=c.joining_date,
            last_working_day=c.last_working_day,
        )
        for c in rows
        if ok(c)
    ]


def _visible(db: Session, p: Principal) -> Callable[[Cancellation], bool]:
    """A former employee of a company or division the user may not see stays hidden. A cancelled visa without an
    employee record has no division: a login limited to some divisions sees it by the company written on it."""
    by_name = company_name_check(db, p)

    def ok(c: Cancellation) -> bool:
        e = db.get(Employee, c.employee_id) if c.employee_id else None
        return p.sees_person(e) if e is not None else by_name(c.company)

    return ok


def get_cancellation(db: Session, p: Principal, cancel_id: int) -> Cancellation:
    c = db.get(Cancellation, cancel_id)
    if c is None or not _visible(db, p)(c):
        raise not_found("Cancelled visa record")
    return c


def update_cancellation(db: Session, p: Principal, c: Cancellation, body: S.CancellationPatch) -> Cancellation:
    before = audit.snap(c)
    for k, val in body.model_dump().items():
        setattr(c, k, val)
    c.updated_by = p.id
    db.flush()
    audit.record(db, p.id, "update", "cancellation", c.id, before=before, after=audit.snap(c))
    return c


def undo_cancellation(db: Session, p: Principal, c: Cancellation) -> None:
    """For a cancellation made by mistake: the employee becomes active again, or the visit visa reopens."""
    if c.source == "employee" and c.employee_id:
        e = db.get(Employee, c.employee_id)
        if e is not None:
            ensure_person(p, e)
            e.status, e.leaving_date, e.updated_by = "active", None, p.id
    if c.source == "visit_visa" and c.visit_visa_id:
        v = db.get(VisitVisa, c.visit_visa_id)
        if v is not None:
            v.stage, v.updated_by = "open", p.id
    audit.record(db, p.id, "delete", "cancellation", c.id, before=audit.snap(c))
    db.delete(c)
    db.flush()
