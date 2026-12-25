"""Visit visas (people not yet employees), turning them into employees, and cancelled visas.

The flow:
- a person arrives on a visit visa and is added to the visit visa list (code SPV###);
- S, 2026-12-23: once the job details and the Employee Detail Form are filled, they move to E-Visa ('e_visa'):
  the employment visa is in process and they get their real employee ID (SPE / SPW / SPP ...);
- when the visa and the documents have come and are uploaded with their numbers and expiry dates, HR makes them
  an employee: the record is marked 'converted', linked to the new employee, who now shows on the Employees page;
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

from app import clock
from app import schemas as S
from app.deps import Principal, company_name_check, ensure_person, visit_check
from app.errors import conflict, invalid, not_found
from app.models import VISIT_ACTIVE, Asset, AssetMovement, Cancellation, Employee, VisitVisa
from app.rules import form_rules
from app.rules import leave_rules as R
from app.services import accommodation, audit, files, heads
from app.services import employees as emp_svc
from app.services.rules import effective

PREFIX = {"A": "SPE", "B": "SPW", "C": "SPP"}
VISIT_PREFIX = "SPV"
DIVISIONS = ("PLASTIC", "SIGN", "TRADING")  # always offered; others come from the employees


def _next(codes: list[str], prefix: str) -> str:
    nums = [int(m.group(1)) for c in codes if (m := re.fullmatch(rf"{prefix}(\d+)", c.upper()))]
    # only codes that are the prefix plus digits set the width: SPWC001 (KSA) must not make SPW0231 (S, 2026-12-22)
    width = max((len(c) - len(prefix) for c in codes if re.fullmatch(rf"{prefix}\d+", c.upper())), default=3)
    return f"{prefix}{(max(nums, default=0) + 1):0{width}d}"


def next_employee_no(db: Session, category: str) -> str:
    """Next number for the category's prefix (SPE / SPW / SPP), counting current, former and cancelled people."""
    return next_with_prefix(db, PREFIX[category])


def next_with_prefix(db: Session, prefix: str) -> str:
    codes = list(db.scalars(select(Employee.emp_no).where(Employee.emp_no.ilike(f"{prefix}%"))))
    codes += list(db.scalars(select(Cancellation.emp_code).where(Cancellation.emp_code.ilike(f"{prefix}%"))))
    codes += list(db.scalars(select(VisitVisa.emp_no).where(VisitVisa.emp_no.ilike(f"{prefix}%"))))  # E-Visa
    return _next(codes, prefix)


def number_check(
    db: Session, p: Principal, emp_no: str, category: str, country: str, employee_id: int | None, visit_id: int | None
) -> S.NumberCheck:
    """While an employee number is typed: whether someone has it, and the next free one (S, 2026-12-25). In the UAE
    that is the category's next number; elsewhere the next one that begins like the number typed (SPWC, SPEQ ...)."""
    e = db.get(Employee, employee_id) if employee_id else None
    same = e is not None and e.emp_no.lower() == emp_no.lower()
    taken = "" if same or not emp_no else emp_svc.emp_no_taken(db, p, emp_no, employee_id, visit_id)
    if country == R.HOME_COUNTRY:
        free = next_employee_no(db, category)
    else:
        m = re.fullmatch(r"([A-Z]+)\d*", emp_no.upper())
        free = next_with_prefix(db, m.group(1)) if m else ""
    return S.NumberCheck(taken=taken, next=free)


def next_visit_code(db: Session) -> str:
    codes = list(db.scalars(select(VisitVisa.code)))
    codes += list(db.scalars(select(Cancellation.emp_code).where(Cancellation.emp_code.ilike(f"{VISIT_PREFIX}%"))))
    return _next(codes, VISIT_PREFIX)


def divisions(db: Session, p: Principal) -> list[S.DivisionOption]:
    """The divisions to choose from: those of the active employees, and the three main ones. A login limited to
    some divisions gets only its own."""
    name = func.upper(func.btrim(Employee.division))
    found = select(name, func.count()).where(Employee.status == "active", name != "").group_by(name)
    count = dict.fromkeys(DIVISIONS, 0) | {k: n for k, n in db.execute(found)}
    return [S.DivisionOption(key=k, name=k.capitalize(), people=count[k]) for k in sorted(count) if p.sees_division(k)]


def options(db: Session, p: Principal) -> S.VisitOptions:
    """What the visit visa and E-Visa forms offer. Employee IDs outside the UAE have no single rule for their
    beginning, so HR types them; the last ones given help."""
    last: dict[str, dict[str, tuple[int, str]]] = {}
    for country, no in db.execute(select(Employee.country, Employee.emp_no).where(Employee.country != R.HOME_COUNTRY)):
        m = re.fullmatch(r"([A-Z]+)(\d+)", no.upper())
        if m:
            best = last.setdefault(country, {})
            best[m.group(1)] = max(best.get(m.group(1), (0, "")), (int(m.group(2)), no.upper()))
    return S.VisitOptions(
        divisions=divisions(db, p),
        countries=[
            S.VisitCountry(
                code=c, label=label, auto_number=c == R.HOME_COUNTRY,
                last_numbers=sorted(no for _, no in last.get(c, {}).values()),
            )
            for c, label in R.COUNTRIES.items()
        ],
    )  # fmt: skip


def remaining_days(v: VisitVisa, today: date) -> int | None:
    return (v.visa_expiry_date - today).days if v.visa_expiry_date else None


def notice_days(db: Session) -> int:
    """How long before the end a visit visa needs attention: the "visit visa" days of the Leave rules page."""
    return effective(db, None)[0].visitVisaWarnDays


def ending_soon(v: VisitVisa, today: date, notice: int) -> bool:
    """Ended or about to end, and not an employee yet: the weekly HR email and its link (S, 2026-12-23)."""
    left = remaining_days(v, today)
    return v.stage in VISIT_ACTIVE and left is not None and left <= notice


def held_assets(db: Session, visit_id: int) -> list[Asset]:
    """The company assets a visit visa person has now (S, 2026-12-16)."""
    stmt = select(Asset).where(Asset.visit_visa_id == visit_id, Asset.status == "assigned").order_by(Asset.code)
    return list(db.scalars(stmt))


def visit_out(v: VisitVisa, today: date) -> S.VisitVisaOut:
    out = S.VisitVisaOut.model_validate(v)
    sess = object_session(v)
    if v.stage in VISIT_ACTIVE and sess is not None:
        out.assets_held = len(held_assets(sess, v.id))
    if v.stage == "open":
        out.needs = evisa_needs(v)
    elif v.stage == "e_visa" and sess is not None:
        out.needs, out.also_missing = files.evisa_papers(sess, v)
    out.ready = v.stage in VISIT_ACTIVE and not v.cancel_waiting and all(n.done for n in out.needs)
    if v.cancel_waiting:
        w = v.cancel_waiting
        out.cancel_waiting = S.CancelWaitingOut(
            last_working_day=w.get("last_working_day"), comments=w.get("comments", ""), asked_on=w.get("asked_on")
        )
    out.remaining_days = remaining_days(v, today) if v.stage in VISIT_ACTIVE else None
    out.ending_soon = sess is not None and v.stage in VISIT_ACTIVE and ending_soon(v, today, notice_days(sess))
    if v.stage in VISIT_ACTIVE:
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
        stmt = stmt.where(VisitVisa.stage.in_(VISIT_ACTIVE if stage == "active" else [stage]))
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(or_(func.lower(VisitVisa.full_name).like(like), func.lower(VisitVisa.code).like(like),
                              func.lower(VisitVisa.emp_no).like(like)))  # fmt: skip
    ok = visit_check(db, p)
    rows = db.scalars(stmt.order_by(VisitVisa.visa_expiry_date.asc().nulls_last(), VisitVisa.code))
    return [v for v in rows if ok(v)]


def get_visit(db: Session, p: Principal, visit_id: int) -> VisitVisa:
    v = db.get(VisitVisa, visit_id)
    if v is None or not visit_check(db, p)(v):
        raise not_found("Visit visa record")
    return v


def _check_code(db: Session, p: Principal, code: str, v: VisitVisa | None = None) -> None:
    """A visit visa code is never used twice either, nor the same as an employee number (S, 2026-12-25)."""
    if v is not None and v.code.lower() == code.lower():
        return
    if taken := emp_svc.emp_no_taken(db, p, code, visit_id=v.id if v else None, what="Code"):
        raise conflict(taken, {"field": "code"})


def _check_division(db: Session, p: Principal, body: S.VisitVisaIn, v: VisitVisa | None = None) -> None:
    """S, 2026-12-23: a new person needs a division. Someone added before that may still have none, but once it is
    chosen (and at the E-Visa stage) it cannot be emptied."""
    body.division = body.division.upper()
    if not body.division:
        if v is None or v.division or v.stage == "e_visa":
            raise invalid("Choose the division.", {"field": "division"})
        _check_company(db, p, body.company)
        return
    if v is not None and body.division == v.division:
        return
    emp_svc.check_division(p, body.division)
    known = [d.key for d in divisions(db, p)]
    if body.division not in known:
        raise invalid("Choose a division from the list.", {"field": "division"})


def _check_company(db: Session, p: Principal, company: str) -> None:
    """Without a division, a login limited to some divisions must choose one of its companies, or the visa would
    vanish from its list."""
    if not company_name_check(db, p)(company):
        raise invalid("Choose a company of your division.", {"field": "company"})


def _check_open(v: VisitVisa) -> None:
    if v.stage not in VISIT_ACTIVE:
        what = "made an employee" if v.stage == "converted" else "cancelled"
        raise conflict(f"{v.full_name} has already been {what}.")


def _check_not_leaving(v: VisitVisa) -> None:
    if v.cancel_waiting:
        raise conflict(f"{v.full_name}'s visa is being cancelled (waiting for asset return). Stop the cancel first.")


def create_visit(db: Session, p: Principal, body: S.VisitVisaIn) -> VisitVisa:
    code = body.code.upper() or next_visit_code(db)
    _check_code(db, p, code)
    _check_division(db, p, body)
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
    _check_code(db, p, code, v)
    _check_division(db, p, body, v)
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
    """Saves the Employee Detail Form of a visit visa person (replaces what was there). S, 2026-12-24: only once the
    mandatory fields are filled."""
    if v.stage == "cancelled":
        raise conflict("This visa was cancelled.")
    form = body.model_dump(mode="json")
    if empty := form_rules.missing(form, form_rules.required(v.category)):
        raise invalid(f"Fill in the mandatory fields: {', '.join(empty)}.")
    before = {"joining_form": v.joining_form}
    v.joining_form = form
    v.updated_by = p.id
    db.flush()
    audit.record(db, p.id, "update", "visit_visa", v.id, before=before, after={"joining_form": v.joining_form})
    return v


def delete_visit(db: Session, p: Principal, v: VisitVisa) -> None:
    _check_open(v)
    if v.stage == "e_visa":
        raise conflict(f"{v.full_name} is at the E-Visa stage. Move them back to visit visa first.")
    if held_assets(db, v.id):
        raise conflict(f"{v.full_name} has company assets. Get them handed back first.")
    audit.record(db, p.id, "delete", "visit_visa", v.id, before=audit.snap(v))
    files.keep_for_visit(db, v)
    db.delete(v)
    db.flush()


# ---------------------------------------------------------------- E-Visa (S, 2026-12-23)
def evisa_needs(v: VisitVisa) -> list[S.VisitNeed]:
    """What must be filled before the person moves to E-Visa: the job details and the Employee Detail Form."""
    empty = [
        label
        for label, value in (
            ("company", v.company), ("division", v.division), ("department", v.department),
            ("designation", v.designation), ("joining date", v.joining_date),
        )
        if not value
    ]  # fmt: skip
    # a form saved before a field became mandatory is not complete either
    form = "Not filled yet"
    if v.joining_form is not None:
        left = form_rules.missing(v.joining_form, form_rules.REQUIRED)
        form = f"Missing: {', '.join(left)}" if left else ""
    return [
        S.VisitNeed(
            key="details", label="Job details", done=not empty,
            detail=f"Missing: {', '.join(empty)}" if empty else "",
        ),
        S.VisitNeed(
            key="form", label="Employee detail form", done=not form, detail=form,
        ),
    ]  # fmt: skip


def move_to_evisa(db: Session, p: Principal, v: VisitVisa, body: S.EVisaIn) -> VisitVisa:
    """The employment visa is started and the person gets their real employee ID. For someone already at this stage
    it corrects the category, the country or the ID."""
    _check_open(v)
    _check_not_leaving(v)
    missing = [n for n in evisa_needs(v) if not n.done]
    if v.stage == "open" and missing:
        what = "; ".join(f"{n.label}: {n.detail[0].lower()}{n.detail[1:]}" for n in missing)
        raise conflict(f"Fill these first. {what}.", {"needs": [n.key for n in missing]})
    # S, 2026-12-24: the home country bank details are mandatory for SPW and SPP
    bank = form_rules.HOME_BANK if body.category in form_rules.HOME_BANK_CATEGORIES else ()
    if body.category != v.category and (empty := form_rules.missing(v.joining_form or {}, bank)):
        raise conflict(
            f"Mandatory for {PREFIX[body.category]}: {', '.join(empty)}. "
            "Fill them in on the Employee detail form first.",
            {"needs": ["form"]},
        )
    emp_no = body.emp_no.upper()
    if not emp_no:
        if body.country != R.HOME_COUNTRY:
            raise invalid("Type the employee ID.", {"field": "empNo"})
        emp_no = v.emp_no if v.emp_no and v.category == body.category else next_employee_no(db, body.category)
    emp_svc.check_emp_no(db, p, emp_no, visit_id=v.id)
    before = audit.snap(v)
    was_open = v.stage == "open"
    v.stage, v.emp_no, v.category, v.country, v.updated_by = "e_visa", emp_no, body.category, body.country, p.id
    if was_open:
        v.evisa_on = clock.today()
    db.flush()
    label = f"{v.code} {v.full_name}: " + (f"moved to E-Visa as {emp_no}" if was_open else f"E-Visa, {emp_no}")
    audit.record(db, p.id, "update", "visit_visa", v.id, before=before, after=audit.snap(v), label=label)
    return v


def back_to_visit(db: Session, p: Principal, v: VisitVisa) -> VisitVisa:
    """Moved to E-Visa by mistake: back on the visit visa list, and the employee ID is free again."""
    if v.stage != "e_visa":
        raise conflict(f"{v.full_name} is not at the E-Visa stage.")
    _check_not_leaving(v)
    before = audit.snap(v)
    v.stage, v.emp_no, v.category, v.country, v.evisa_on = "open", "", "", R.HOME_COUNTRY, None
    v.updated_by = p.id
    db.flush()
    audit.record(db, p.id, "update", "visit_visa", v.id, before=before, after=audit.snap(v),
                 label=f"{v.code} {v.full_name}: moved back to visit visa")  # fmt: skip
    return v


def _with_papers(body: S.EmployeeCreate, papers: list[S.VisitNeed]) -> S.EmployeeCreate:
    """The numbers and expiry dates of the uploaded documents go to Passports & IDs. What HR typed on the form wins;
    a number left empty there comes from the document."""
    docs = {d.doc_type: d for d in body.documents}
    for n in papers:
        if n.doc_type is None or n.expiry_date is None:
            continue
        d = docs.get(n.doc_type)  # type: ignore[call-overload]
        if d is None:
            body.documents.append(
                S.DocumentInline.model_validate(
                    {"doc_type": n.doc_type, "doc_number": n.number, "expiry_date": n.expiry_date}
                )
            )
        elif not d.doc_number:
            d.doc_number = n.number
    return body


def convert(db: Session, p: Principal, v: VisitVisa, body: S.EmployeeCreate) -> Employee:
    """Make the E-Visa person an employee. The employee details come from the form, which starts from the visit visa
    details, the detail form and the uploaded documents."""
    _check_open(v)
    _check_not_leaving(v)
    if v.stage != "e_visa":
        raise conflict(f"Move {v.full_name} to E-Visa first.")
    papers, _ = files.evisa_papers(db, v)
    missing = [n for n in papers if not n.done]
    if missing:
        what = ", ".join(f"{n.label} ({n.detail.lower()})" for n in missing)
        raise conflict(f"These are needed first: {what}.", {"needs": [n.key for n in missing]})
    if body.passport_collected is None:  # S, 2026-12-25: the answer on the detail form is not lost
        body.passport_collected = (v.joining_form or {}).get("passport_collected")
    e = emp_svc.create(db, p, _with_papers(body, papers), visit_id=v.id)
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
    v.stage, v.employee_id, v.emp_no, v.updated_by = "converted", e.id, e.emp_no, p.id
    heads.made_employee(db, v, e)  # S, 2026-12-25: their team moves with them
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
    if v is None or v.stage not in VISIT_ACTIVE or not v.cancel_waiting or held_assets(db, v.id):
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
    given = f"Cancelled at the E-Visa stage, employee ID {v.emp_no}." if v.stage == "e_visa" else ""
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
        category=v.category,
        comments="\n".join(x for x in (v.comments, body.comments, given) if x),
        created_by=p.id,
        updated_by=p.id,
    )
    db.add(c)
    v.stage, v.updated_by = "cancelled", p.id
    v.accommodation_id = v.accommodation_room_id = None
    db.flush()
    team = heads.visa_cancelled(db, v)
    after: dict[str, Any] = {"cancellation_id": c.id}
    if team:
        after["was_head_of"] = team
    audit.record(db, p.id, "cancel", "visit_visa", v.id, after=after)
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
    """A former employee of a company or division the user may not see stays hidden. A cancelled visit visa goes by
    the person's division; without a record of them, by the company written on it."""
    by_name = company_name_check(db, p)
    by_visit = visit_check(db, p)

    def ok(c: Cancellation) -> bool:
        e = db.get(Employee, c.employee_id) if c.employee_id else None
        if e is not None:
            return p.sees_person(e)
        v = db.get(VisitVisa, c.visit_visa_id) if c.visit_visa_id and p.divisions is not None else None
        return by_visit(v) if v is not None else by_name(c.company)

    return ok


def get_cancellation(db: Session, p: Principal, cancel_id: int) -> Cancellation:
    c = db.get(Cancellation, cancel_id)
    if c is None or not _visible(db, p)(c):
        raise not_found("Cancelled visa record")
    return c


def update_cancellation(db: Session, p: Principal, c: Cancellation, body: S.CancellationPatch) -> Cancellation:
    before = audit.snap(c)
    changed = bool(body.emp_code) and body.emp_code.lower() != c.emp_code.strip().lower()
    # S, 2026-12-25: never one ID twice
    if changed and (taken := emp_svc.emp_no_taken(db, p, body.emp_code, c.employee_id, c.visit_visa_id, c.id)):
        raise conflict(taken, {"field": "empCode"})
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
            if v.emp_no:  # it was at the E-Visa stage: back there, with the same employee ID
                emp_svc.check_emp_no(db, p, v.emp_no, visit_id=v.id)
            v.stage, v.updated_by = "e_visa" if v.emp_no else "open", p.id
    audit.record(db, p.id, "delete", "cancellation", c.id, before=audit.snap(c))
    db.delete(c)
    db.flush()
