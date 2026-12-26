"""The Employee role's own pages (S, 2026-12-11): an employee sees only their own details, leave and the assets they
have. They can apply for leave and ask to hand an asset back; both wait for approval as usual (leaves.approve,
assets.approve), so nothing changes for HR and managers. Nothing here lets an employee see anyone else."""

from fastapi import APIRouter, Depends
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import clock
from app import schemas as S
from app.api.assets import _asset, _asset_out, _label, _move, _move_out, _pending
from app.api.leaves import list_leave_types
from app.db import get_db
from app.deps import Principal, current_principal, require
from app.errors import conflict, invalid, not_found
from app.models import Asset, AssetCategory, AssetMovement, Employee, LeaveRequest, LeaveSalaryRequest
from app.rules import leave_rules as R
from app.services import asset_files, audit, notify, people, present, refs, salary_requests
from app.services import employees as emp_svc
from app.services import leaves as leave_svc
from app.services.rules import RulesCache, for_company

router = APIRouter(prefix="/self", tags=["self"])


def _me(db: Session, p: Principal) -> Employee:
    e = db.get(Employee, p.user.employee_id) if p.user.employee_id else None
    if e is None:
        raise not_found("Your employee record")
    return e


@router.get("/employee", response_model=S.EmployeeOut)
def my_details(p: Principal = Depends(require("self.view")), db: Session = Depends(get_db)) -> S.EmployeeOut:
    """The employee's own record, private fields included (it is their own data)."""
    return present.employee_out(_me(db, p), clock.today(), RulesCache(db), True)


@router.get("/assets", response_model=list[S.AssetOut])
def my_assets(p: Principal = Depends(require("self.view")), db: Session = Depends(get_db)) -> list[S.AssetOut]:
    e = _me(db, p)
    rows = list(
        db.scalars(select(Asset).where(Asset.employee_id == e.id, Asset.status == "assigned").order_by(Asset.code))
    )
    return _asset_out(db, rows)


HAND_BACK_REASONS = [
    "Leaving the company",
    "Going on leave",
    "No longer needed for work",
    "Not working / damaged",
    "Other",
]
HAND_BACK_LATEST_DAYS = 90


@router.get("/hand-back-options", response_model=S.HandBackOptions)
def hand_back_options(_: Principal = Depends(require("self.view"))) -> S.HandBackOptions:
    return asset_files.hand_over_options(HAND_BACK_REASONS, HAND_BACK_LATEST_DAYS)


@router.post("/assets/{asset_id}/hand-back", response_model=S.AssetMoveOut, status_code=201)
def ask_hand_back(
    asset_id: int, body: S.SelfHandBackIn, p: Principal = Depends(require("self.view")), db: Session = Depends(get_db)
) -> S.AssetMoveOut:
    """Asks to hand back one of the employee's own assets. A manager approves it, as for HR's requests."""
    e = _me(db, p)
    a = _asset(db, asset_id)
    if a.employee_id != e.id or a.status != "assigned":
        raise not_found("Asset")  # someone else's asset is not shown, not even as "not yours"
    if _pending(db, a.id):
        raise conflict("This asset already has a hand-over waiting for approval.")
    today = clock.today()
    if body.on_date < today or (body.on_date - today).days > HAND_BACK_LATEST_DAYS:
        raise invalid(f"Pick a date from today up to {HAND_BACK_LATEST_DAYS} days ahead.", {"field": "onDate"})
    if body.reason not in HAND_BACK_REASONS:
        raise invalid("Pick a reason from the list.", {"field": "reason"})
    condition = asset_files.check_condition(body.condition, True)
    if body.reason == "Other" and not body.note.strip():
        raise invalid("Write the reason in the note.", {"field": "note"})
    photos = asset_files.take_photos(db, p, a, body.photo_ids, "returned", condition)
    note = " · ".join(x for x in (f"Reason: {body.reason}", f"Condition: {body.condition}", body.note.strip()) if x)
    m = _move(
        db, p, asset_id=a.id, category_id=a.category_id, kind="returned", status="pending",
        from_employee_id=e.id, to_employee_id=None, on_date=body.on_date, note=note,
    )  # fmt: skip
    m.condition = condition
    asset_files.attach(photos, m.id)
    audit.record(
        db, p.id, "create", "asset_movement", m.id, None, label=f"Asset {_label(a)}: return asked for by the employee"
    )
    db.commit()
    return _move_out(db, [m])[0]


@router.get("/asset-history", response_model=list[S.AssetMoveOut])
def my_asset_history(
    p: Principal = Depends(require("self.view")), db: Session = Depends(get_db)
) -> list[S.AssetMoveOut]:
    """Everything that happened between the employee and company assets: given, handed back, moved, and each
    hand-back request with its answer (waiting, approved, not approved). Assets already returned stay listed here."""
    e = _me(db, p)
    moves = list(
        db.scalars(
            select(AssetMovement)
            .where(or_(AssetMovement.from_employee_id == e.id, AssetMovement.to_employee_id == e.id))
            .order_by(AssetMovement.created_at.desc(), AssetMovement.id.desc())
        )
    )
    return _move_out(db, moves)


@router.get("/assets/{key}", response_model=S.SelfAssetOut)
def my_asset(key: str, p: Principal = Depends(require("self.view")), db: Session = Depends(get_db)) -> S.SelfAssetOut:
    """One asset the employee has now (key = its ref from the page address, or its id): its details with labels,
    and only the movements that involve them."""
    e = _me(db, p)
    a = db.get(Asset, refs.resolve(db, Asset, key, "Asset"))
    if a is None or a.employee_id != e.id or a.status != "assigned":
        raise not_found("Asset")
    cat = db.get(AssetCategory, a.category_id)
    fields = [
        S.AssetFieldValue(key=f["key"], label=f["label"], type=f.get("type", "text"), value=a.details.get(f["key"]))
        for f in (cat.fields if cat else [])
        if a.details.get(f["key"]) not in (None, "")
    ]
    moves = list(
        db.scalars(
            select(AssetMovement)
            .where(
                AssetMovement.asset_id == a.id,
                or_(AssetMovement.from_employee_id == e.id, AssetMovement.to_employee_id == e.id),
            )
            .order_by(AssetMovement.id.desc())
        )
    )
    return S.SelfAssetOut(
        asset=_asset_out(db, [a])[0],
        fields=fields,
        history=_move_out(db, moves),
        photo_slots=list(cat.photo_slots) if cat else [],
        extra_photos=cat.extra_photos if cat else 0,
    )


# ---------------------------------------------------------------- leave
def _my_leaves(db: Session, e: Employee) -> list[S.LeaveOut]:
    rows = db.scalars(
        select(LeaveRequest).where(LeaveRequest.employee_id == e.id).order_by(LeaveRequest.start_date.desc())
    )
    return [present.own_leave_out(lv) for lv in rows]


def _asked_by_hr(db: Session, e: Employee) -> S.LeaveSalaryBrief | None:
    """The last leave salary request without a leave; one made with a leave shows on that leave."""
    r = db.scalar(salary_requests.list_stmt(None, e.id).order_by(LeaveSalaryRequest.id.desc()).limit(1))
    return salary_requests.brief(r) if r is not None and r.leave_id is None and r.source == "hr" else None


@router.get("/overview", response_model=S.SelfOverview)
def my_overview(p: Principal = Depends(require("self.view")), db: Session = Depends(get_db)) -> S.SelfOverview:
    """Leave balances, air ticket, last and next leave, all the employee's leaves and the types they can apply for."""
    e = _me(db, p)
    return S.SelfOverview(
        summary=emp_svc.summary(db, e, True),
        leaves=_my_leaves(db, e),
        leave_salary=_asked_by_hr(db, e),
        leave_salary_eligible=e.leave_salary_eligible,
        leave_types=list_leave_types(False, p, db),
        can_apply=e.status == "active",
    )


@router.get("/colleagues", response_model=list[S.Colleague])
def colleagues(p: Principal = Depends(require("self.view")), db: Session = Depends(get_db)) -> list[S.Colleague]:
    """Active staff of the employee's own company (name, emp no, designation only), to choose the alternate staff
    who covers the work during the leave."""
    e = _me(db, p)
    rows = db.scalars(
        select(Employee)
        .where(Employee.company_id == e.company_id, Employee.status == "active", Employee.id != e.id)
        .order_by(Employee.emp_no)
    ).unique()
    out = [S.Colleague(id=x.id, emp_no=x.emp_no, name=x.full_name, designation=x.designation) for x in rows]
    # S, 2026-12-22: someone on a visit visa can cover too
    return out + [
        S.Colleague(id=v.id, emp_no=v.code, name=v.full_name, designation=v.designation, kind="visit_visa")
        for v in leave_svc.cover_visas(db, e)
    ]


@router.get("/people", response_model=list[S.Colleague])
def find_people(p: Principal = Depends(current_principal), db: Session = Depends(get_db)) -> list[S.Colleague]:
    """S, 2026-12-25: the name search for the manager / supervisor on every leave form. Name, number and designation
    only, for a login with "Find people by name only" (all employees) or "See employees"."""
    found, visas = people.findable(db, p)
    return [S.Colleague(id=x.id, emp_no=x.emp_no, name=x.full_name, designation=x.designation) for x in found] + [
        S.Colleague(id=v.id, emp_no=v.code, name=v.full_name, designation=v.designation, kind="visit_visa")
        for v in visas
    ]


def _as_leave(e: Employee, body: S.SelfLeaveIn) -> S.LeaveIn:
    return S.LeaveIn(employee_id=e.id, **body.model_dump())


@router.post("/leaves/preview", response_model=S.ValidationOut)
def preview_my_leave(
    body: S.SelfLeaveIn, p: Principal = Depends(require("self.view")), db: Session = Depends(get_db)
) -> S.ValidationOut:
    """Day count, overlaps and balance warnings for a leave the employee is about to apply for."""
    e = _me(db, p)
    lt = leave_svc.leave_type(db, body.leave_type)
    v = leave_svc.validate(db, e, lt.code, body.start_date, body.end_date, within_balance=True)
    if body.end_date < body.start_date:
        v.errors.append("The last day is before the first day.")
        v.ok = False
    notice = R.notice_error(lt.code, body.start_date, clock.today(), for_company(db, e.company_id))
    if notice:
        v.errors.insert(0, notice)
        v.ok = False
    return S.ValidationOut(ok=v.ok, errors=v.errors, warnings=v.warnings, days=v.days)


@router.post("/leaves", response_model=S.LeaveSaved, status_code=201)
def apply_for_leave(
    body: S.SelfLeaveIn, p: Principal = Depends(require("self.view")), db: Session = Depends(get_db)
) -> S.LeaveSaved:
    """Applies for leave. It is saved as pending, recorded as asked for by this login, and a manager approves it."""
    e = _me(db, p)
    if e.status != "active":
        raise conflict("Only active employees can apply for leave. Ask HR.")
    if body.end_date < body.start_date:
        raise invalid("The last day is before the first day.", {"field": "endDate"})
    if not body.contact_home.strip():
        raise invalid("Give a contact number for while you are away.", {"field": "contactHome"})
    notice = R.notice_error(
        leave_svc.leave_type(db, body.leave_type).code, body.start_date, clock.today(), for_company(db, e.company_id)
    )
    if notice:
        raise invalid(notice, {"field": "startDate"})
    leave_svc.check_required(body.model_dump(), e)
    leave_svc.check_cover(db, e, body.alternate_employee_id, body.alternate_visit_visa_id)
    lv, warnings = leave_svc.create(db, p, e, _as_leave(e, body), within_balance=True)
    notify.leave_waits(db, lv, leave_svc.open_steps(db, lv))
    db.commit()
    db.refresh(lv)
    return S.LeaveSaved(leave=present.own_leave_out(lv), warnings=warnings)


@router.post("/leaves/{leave_id}/cancel", response_model=S.LeaveOut)
def cancel_my_leave(
    leave_id: int, p: Principal = Depends(require("self.view")), db: Session = Depends(get_db)
) -> S.LeaveOut:
    """Withdraws one of the employee's own leaves while it is still waiting for approval."""
    e = _me(db, p)
    lv = db.get(LeaveRequest, leave_id)
    if lv is None or lv.employee_id != e.id:
        raise not_found("Leave")
    if lv.status != "pending":
        raise conflict(f"This leave is {lv.status}. Ask HR to change it.")
    lv = leave_svc.cancel(db, p, lv, "Withdrawn by the employee")
    db.commit()
    return present.own_leave_out(lv)
