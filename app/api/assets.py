"""Assets (S, 2026-12-10): categories with their own fields, assets and who has them, and the hand-over history.

- Giving a free asset to an employee, adding, editing and retiring happen at once (assets.manage).
- A return or a transfer to another employee is asked for (assets.manage) and only happens when a manager
  approves it (assets.approve). Until then the asset stays with the person who has it.
- 'stock' categories (keyboard and mouse) only count what is left in the store: giving one out makes an asset row
  for that employee and takes one from the stock; an approved return puts it back.
- The full history of an asset needs assets.history."""

import re
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import clock
from app import schemas as S
from app.db import get_db
from app.deps import Principal, current_principal, require, scope, visit_check
from app.errors import conflict, forbidden, invalid, not_found
from app.models import (
    VISIT_ACTIVE,
    Asset,
    AssetCategory,
    AssetCategoryApprover,
    AssetMovement,
    Employee,
    Role,
    VisitVisa,
)
from app.rules import file_rules as F
from app.services import asset_files, asset_scope, audit, employees, refs, visas

router = APIRouter(tags=["assets"])

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ---------------------------------------------------------------- helpers
def _person(e: Employee | None) -> S.PersonRef | None:
    return S.PersonRef(id=e.id, ref=e.ref, emp_no=e.emp_no, name=e.full_name) if e else None


def _people(db: Session, ids: set[int | None]) -> dict[int, Employee]:
    ids2 = {i for i in ids if i}
    return {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(ids2)))} if ids2 else {}


def _visas(db: Session, ids: set[int | None]) -> dict[int, S.PersonRef]:
    """Visit visa people holding or handing over assets (S, 2026-12-16), shown like employees."""
    ids2 = {i for i in ids if i}
    rows = list(db.scalars(select(VisitVisa).where(VisitVisa.id.in_(ids2)))) if ids2 else []
    return {v.id: S.PersonRef(id=v.id, ref=v.ref, emp_no=v.code, name=v.full_name, kind="visit_visa") for v in rows}


def _who(
    people: dict[int, Employee], visas: dict[int, S.PersonRef], emp: int | None, visa: int | None
) -> S.PersonRef | None:
    if emp:
        return _person(people.get(emp))
    return visas.get(visa) if visa else None


def _open_visa(db: Session, p: Principal, visit_id: int) -> VisitVisa:
    v = db.get(VisitVisa, visit_id)
    if v is None or v.stage not in VISIT_ACTIVE or not visit_check(db, p)(v):
        raise invalid("Choose someone on the visit visa list.", {"field": "visitVisaId"})
    if v.cancel_waiting:
        raise conflict(f"{v.full_name}'s visa is being cancelled.")
    return v


def _key(label: str) -> str:
    words = re.sub(r"[^A-Za-z0-9 ]", " ", label).lower().split()
    return "".join(w.capitalize() if i else w for i, w in enumerate(words)) or "field"


def _fields(fields: list[S.AssetField]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for f in fields:
        key = f.key or _key(f.label)
        if key in seen:
            raise invalid(f'Two fields are called "{f.label}". Give each field its own name.', {"field": "fields"})
        seen.add(key)
        out.append(
            {
                "key": key,
                "label": f.label,
                "type": f.type,
                "required": f.required,
                "alert": f.alert and f.type == "date",
            }
        )
    return out


def _slots(slots: list[S.AssetSlot], what: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for x in slots:
        key = x.key or _key(x.label)
        if key in F.RESERVED_SLOTS:
            raise invalid(f'"{x.label}" is kept for the optional photos. Use another name.', {"field": what})
        if key in {o["key"] for o in out}:
            raise invalid(f'Two {what} are called "{x.label}". Give each its own name.', {"field": what})
        item = {"key": key, "label": x.label.strip()}
        for k in ("expiry_field", "number_field", "start_field"):
            if getattr(x, k):
                item[k] = getattr(x, k)
        out.append(item)
    return out


def _clean_details(cat: AssetCategory, details: dict[str, Any]) -> dict[str, Any]:
    """Keeps only the category's fields; checks required fields, numbers and dates."""
    out: dict[str, Any] = {}
    for f in cat.fields:
        v = details.get(f["key"])
        v = "" if v is None else str(v).strip()
        if not v:
            if f.get("required"):
                raise invalid(f"{f['label']} is required.", {"field": f["key"]})
            continue
        if f["type"] == "number" and not re.fullmatch(r"-?\d+(\.\d+)?", v):
            raise invalid(f"{f['label']} must be a number.", {"field": f["key"]})
        if f["type"] == "date":
            try:
                if not DATE_RE.match(v):
                    raise ValueError
                date.fromisoformat(v)
            except ValueError:
                raise invalid(f"{f['label']} must be a date (YYYY-MM-DD).", {"field": f["key"]}) from None
        out[f["key"]] = v[:500]
    return out


def _category(db: Session, cat_id: int, p: Principal | None = None) -> AssetCategory:
    """With p: also refuses a category outside the asset types the person's role works with (S, 2026-12-22)."""
    c = db.get(AssetCategory, cat_id)
    if c is None or (p is not None and not p.sees_asset_type(c.id)):
        raise not_found("Asset category")
    return c


def _asset(db: Session, asset_id: int, p: Principal | None = None) -> Asset:
    a = db.get(Asset, asset_id)
    if a is None or (p is not None and not p.sees_asset_type(a.category_id)):
        raise not_found("Asset")
    if p is not None and not asset_scope.sees_asset(db, p, a.id):  # with someone of another division
        raise not_found("Asset")
    return a


def _every_type(p: Principal) -> None:
    """Changing asset categories is for people who handle every asset type (S, 2026-12-22)."""
    if p.asset_types is not None:
        raise forbidden("Only people who handle every asset type can change asset categories.")


def _check_code(db: Session, code: str, exclude: int | None = None) -> None:
    q = select(Asset.id).where(func.lower(Asset.code) == code.lower())
    if exclude:
        q = q.where(Asset.id != exclude)
    if db.scalar(q):
        raise conflict(f"Another asset already has the ID {code}.", {"field": "code"})


def _next_code(db: Session, cat: AssetCategory) -> str:
    n = 0
    for code in db.scalars(select(Asset.code).where(Asset.code.ilike(f"{cat.code}-%"))):
        m = re.fullmatch(rf"{re.escape(cat.code)}-(\d+)", code, re.I)
        if m:
            n = max(n, int(m.group(1)))
    return f"{cat.code}-{n + 1:03d}"


def _pending(db: Session, asset_id: int) -> AssetMovement | None:
    return db.scalar(select(AssetMovement).where(AssetMovement.asset_id == asset_id, AssetMovement.status == "pending"))


def can_decide(p: Principal | None, c: AssetCategory | None) -> bool:
    """Who approves a hand-back or transfer (S, 2026-12-11): the person set on the asset's category; when none is
    set, anyone whose role has assets.approve. The System Administrator always can."""
    if p is None:
        return False
    if p.is_admin:
        return True
    if c is not None and not p.sees_asset_type(c.id):
        return False  # S, 2026-12-23: a role limited to other asset types never approves this one
    if c is not None and c.approver_roles:
        return p.user.role_id in {x.id for x in c.approver_roles}
    return p.can("assets.approve")


WITHDRAWN = "Withdrawn"  # cancel_request keeps a withdrawn request as rejected with this note


def _outcome(m: AssetMovement) -> str:
    """What happened to a request, as shown to people: pending, approved, rejected or withdrawn."""
    if m.status == "rejected" and m.decision_note == WITHDRAWN:
        return "withdrawn"
    return m.status


def _divisions(db: Session, model: type[Employee] | type[VisitVisa], ids: set[int | None]) -> dict[int, str]:
    rows = db.execute(select(model.id, model.division).where(model.id.in_({i for i in ids if i is not None})))
    return {i: d for i, d in rows if d}


def _move_out(db: Session, moves: list[AssetMovement], p: Principal | None = None) -> list[S.AssetMoveOut]:
    people = _people(db, {m.from_employee_id for m in moves} | {m.to_employee_id for m in moves})
    visas = _visas(db, {m.from_visit_visa_id for m in moves} | {m.to_visit_visa_id for m in moves})
    staff = _divisions(db, Employee, {m.from_employee_id for m in moves} | {m.to_employee_id for m in moves})
    visit = _divisions(db, VisitVisa, {m.from_visit_visa_id for m in moves} | {m.to_visit_visa_id for m in moves})
    users = employees.user_names(db, {m.created_by for m in moves} | {m.decided_by for m in moves})
    assets = {a.id: a for a in db.scalars(select(Asset).where(Asset.id.in_({m.asset_id for m in moves if m.asset_id})))}
    cat_rows = {c.id: c for c in db.scalars(select(AssetCategory))}
    cats = {k: c.name for k, c in cat_rows.items()}
    photos = asset_files.photos_by_move(db, {m.id for m in moves})
    out = []
    for m in moves:
        a = assets.get(m.asset_id) if m.asset_id else None
        division = [
            staff.get(m.from_employee_id or 0) or visit.get(m.from_visit_visa_id or 0),
            staff.get(m.to_employee_id or 0) or visit.get(m.to_visit_visa_id or 0),
        ]
        out.append(
            S.AssetMoveOut(
                id=m.id,
                asset_id=m.asset_id,
                asset_ref=a.ref if a else None,
                asset_code=a.code if a else "",
                asset_name=a.name if a else "",
                category_id=m.category_id,
                category_name=cats.get(m.category_id, ""),
                kind=m.kind,
                status=m.status,
                from_employee=_who(people, visas, m.from_employee_id, m.from_visit_visa_id),
                to_employee=_who(people, visas, m.to_employee_id, m.to_visit_visa_id),
                division=" to ".join(dict.fromkeys(d for d in division if d)),
                on_date=m.on_date,
                quantity=m.quantity,
                note=m.note,
                requested_by=users.get(m.created_by) if m.created_by else None,
                requested_at=m.created_at,
                decided_by=users.get(m.decided_by) if m.decided_by else None,
                decided_at=m.decided_at,
                decision_note=m.decision_note,
                outcome=_outcome(m),
                condition=m.condition,
                can_decide=m.status == "pending" and can_decide(p, cat_rows.get(m.category_id)),
                photos=photos.get(m.id, []),
            )
        )
    return out


def _asset_out(db: Session, assets: list[Asset], p: Principal | None = None) -> list[S.AssetOut]:
    people = _people(db, {a.employee_id for a in assets})
    visas = _visas(db, {a.visit_visa_id for a in assets})
    cat_rows = {c.id: c for c in db.scalars(select(AssetCategory))}
    cats = {k: c.name for k, c in cat_rows.items()}
    ids = [a.id for a in assets]
    pend = list(
        db.scalars(select(AssetMovement).where(AssetMovement.asset_id.in_(ids), AssetMovement.status == "pending"))
    )
    pend_out = {m.asset_id: o for m, o in zip(pend, _move_out(db, pend, p), strict=True)}
    return [
        S.AssetOut(
            id=a.id,
            ref=a.ref,
            category_id=a.category_id,
            category_name=cats.get(a.category_id, ""),
            category_code=cat_rows[a.category_id].code if a.category_id in cat_rows else "",
            code=a.code,
            name=a.name,
            details=a.details,
            status=a.status,
            employee=_who(people, visas, a.employee_id, a.visit_visa_id),
            holder_name=a.holder_name,
            assigned_on=a.assigned_on,
            notes=a.notes,
            pending=pend_out.get(a.id),
            updated_at=a.updated_at,
        )
        for a in assets
    ]


def _move(db: Session, p: Principal, **kw: Any) -> AssetMovement:
    m = AssetMovement(created_by=p.id, updated_by=p.id, **kw)
    db.add(m)
    db.flush()
    return m


def _label(a: Asset) -> str:
    return f"{a.code} {a.name}".strip()


def _approver_roles(db: Session, p: Principal, role_ids: list[int], c: AssetCategory | None = None) -> list[Role]:
    """Only the System Administrator sets who approves a category (S, 2026-12-11). S, 2026-12-23: a role limited to
    other asset types cannot be set (it would never see this category's hand-overs)."""
    if not p.is_admin:
        raise forbidden("Only the System Administrator can set who approves a category.")
    roles = list(db.scalars(select(Role).where(Role.id.in_(set(role_ids)))))
    if len(roles) != len(set(role_ids)) or any(x.key == "employee" for x in roles):
        raise invalid("Choose roles (not the Employee role).", {"field": "approverRoleIds"})
    for r in roles:
        if r.asset_categories and (c is None or c.id not in {x.id for x in r.asset_categories}):
            types = ", ".join(x.name for x in r.asset_categories)
            what = c.name if c is not None else "this category"
            raise invalid(
                f"{r.name} works only with {types}. To let it approve {what}, first tick {what} for it on the Roles "
                "page (Asset types this role works with).",
                {"field": "approverRoleIds"},
            )
    return roles


def _group_field(fields: list[dict[str, Any]], key: str) -> str:
    """The list may be grouped by one of the category's own text fields (S, 2026-12-15: plates by company)."""
    if key and key not in {f["key"] for f in fields if f.get("type", "text") == "text"}:
        raise invalid("Group the list by one of this category's text fields.", {"field": "groupField"})
    return key


def _category_out(db: Session, c: AssetCategory) -> S.AssetCategoryOut:
    o = S.AssetCategoryOut.model_validate(c)
    o.approver_role_ids = [x.id for x in c.approver_roles]
    o.approver_role_names = [x.name for x in c.approver_roles]
    return o


# ---------------------------------------------------------------- categories
@router.get("/asset-hand-over-options", response_model=S.HandBackOptions)
def hand_over_options(_: Principal = Depends(require("assets.view"))) -> S.HandBackOptions:
    """Conditions to pick at a hand-over and the damage photo rule (S, 2026-12-12)."""
    return asset_files.hand_over_options()


@router.get("/asset-people", response_model=list[S.PersonRef])
def asset_people(p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)) -> list[S.PersonRef]:
    """S, 2026-12-22: who an asset can be given or transferred to, by name and number only, for someone who gives out
    assets but may not see employee details (permission assets.people). Active employees in the person's companies,
    then the people on the visit visa list (not those being cancelled)."""
    if not (p.can("assets.people") or p.can("employees.view")):
        raise forbidden()
    q = select(Employee).where(Employee.status == "active")
    mine = scope(p, None)
    if mine is not None:
        q = mine.on(q)
    out = [x for x in (_person(e) for e in db.scalars(q.order_by(Employee.emp_no))) if x]
    visas = db.scalars(
        select(VisitVisa)
        .where(VisitVisa.stage.in_(VISIT_ACTIVE), VisitVisa.cancel_waiting.is_(None))
        .order_by(VisitVisa.code)
    )
    ok = visit_check(db, p)
    return out + [
        S.PersonRef(id=v.id, ref=v.ref, emp_no=v.code, name=v.full_name, kind="visit_visa") for v in visas if ok(v)
    ]


@router.get("/asset-categories/approver-options", response_model=list[S.ApproverOption])
def approver_options(
    _: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> list[S.ApproverOption]:
    """Roles that can be set to approve a category's hand-overs (all but the Employee role)."""
    rows = db.scalars(select(Role).where(Role.key != "employee").order_by(Role.name))
    return [
        S.ApproverOption(id=r.id, name=r.name, asset_category_ids=[c.id for c in r.asset_categories] or None)
        for r in rows
    ]


@router.get("/asset-categories", response_model=list[S.AssetCategoryOut])
def list_categories(
    p: Principal = Depends(require("assets.view")), db: Session = Depends(get_db)
) -> list[S.AssetCategoryOut]:
    cq = select(Asset.category_id, Asset.status, func.count()).group_by(Asset.category_id, Asset.status)
    mine = asset_scope.assets(db, p)
    if mine is not None:
        cq = cq.where(mine)
    counts: dict[tuple[int, str], int] = {(c, s): n for c, s, n in db.execute(cq)}
    out = []
    for c in db.scalars(select(AssetCategory).order_by(AssetCategory.sort_order, AssetCategory.id)):
        if not p.sees_asset_type(c.id):
            continue
        o = _category_out(db, c)
        o.free = counts.get((c.id, "free"), 0)
        o.assigned = counts.get((c.id, "assigned"), 0)
        o.total = o.free + o.assigned
        out.append(o)
    return out


@router.post("/asset-categories", response_model=S.AssetCategoryOut, status_code=201)
def create_category(
    body: S.AssetCategoryIn, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.AssetCategoryOut:
    _every_type(p)
    code = body.code.upper()
    if db.scalar(select(AssetCategory.id).where(func.lower(AssetCategory.name) == body.name.lower())):
        raise conflict(f"There is already a category called {body.name}.", {"field": "name"})
    if db.scalar(select(AssetCategory.id).where(AssetCategory.code == code)):
        raise conflict(f"Another category already uses the ID start {code}.", {"field": "code"})
    order = (db.scalar(select(func.max(AssetCategory.sort_order))) or 0) + 1
    c = AssetCategory(
        name=body.name, code=code, kind=body.kind, fields=_fields(body.fields), is_active=body.is_active,
        sort_order=order, created_by=p.id, updated_by=p.id, doc_slots=_slots(body.doc_slots, "documents"),
        photo_slots=_slots(body.photo_slots, "photos") if body.photo_slots is not None
        else ([] if body.kind == "stock" else list(F.DEFAULT_PHOTO_SLOTS)),
        extra_photos=body.extra_photos,
    )  # fmt: skip
    c.group_field = _group_field(c.fields, body.group_field)
    if body.approver_role_ids:
        c.approver_roles = _approver_roles(db, p, body.approver_role_ids, c)
    db.add(c)
    db.flush()
    audit.record(
        db, p.id, "create", "asset_category", c.id, None, after=audit.snap(c), label=f"Asset category {c.name}"
    )
    db.commit()
    return _category_out(db, c)


@router.patch("/asset-categories/{cat_id}", response_model=S.AssetCategoryOut)
def update_category(
    cat_id: int,
    body: S.AssetCategoryPatch,
    p: Principal = Depends(require("assets.manage")),
    db: Session = Depends(get_db),
) -> S.AssetCategoryOut:
    _every_type(p)
    c = _category(db, cat_id)
    before = audit.snap(c)
    if body.name is not None and body.name != c.name:
        if db.scalar(
            select(AssetCategory.id).where(
                func.lower(AssetCategory.name) == body.name.lower(), AssetCategory.id != c.id
            )
        ):
            raise conflict(f"There is already a category called {body.name}.", {"field": "name"})
        c.name = body.name
    if body.code is not None and body.code.upper() != c.code:
        code = body.code.upper()
        if db.scalar(select(AssetCategory.id).where(AssetCategory.code == code, AssetCategory.id != c.id)):
            raise conflict(f"Another category already uses the ID start {code}.", {"field": "code"})
        c.code = code
    if body.fields is not None:
        c.fields = _fields(body.fields)  # details of removed fields stay on the assets but are no longer shown
    if body.is_active is not None:
        c.is_active = body.is_active
    if body.photo_slots is not None:
        c.photo_slots = _slots(body.photo_slots, "photos")
    if body.doc_slots is not None:
        c.doc_slots = _slots(body.doc_slots, "documents")
    if body.extra_photos is not None:
        c.extra_photos = body.extra_photos
    if body.group_field is not None:
        c.group_field = _group_field(c.fields, body.group_field)
    elif body.fields is not None and c.group_field not in {f["key"] for f in c.fields}:
        c.group_field = ""  # its field was removed
    if body.approver_role_ids is not None and sorted(body.approver_role_ids) != sorted(x.id for x in c.approver_roles):
        c.approver_roles = _approver_roles(db, p, body.approver_role_ids, c)
    c.updated_by = p.id
    db.flush()
    audit.record(
        db, p.id, "update", "asset_category", c.id, None, before, audit.snap(c), label=f"Asset category {c.name}"
    )
    db.commit()
    return _category_out(db, c)


@router.post("/asset-categories/{cat_id}/stock", response_model=S.AssetCategoryOut)
def change_stock(
    cat_id: int, body: S.StockChangeIn, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.AssetCategoryOut:
    """Adds to (or, with a negative number, takes from) the store count of a stock category."""
    c = _category(db, cat_id, p)
    if c.kind != "stock":
        raise invalid("Only stock categories keep a count.")
    if body.change == 0:
        raise invalid("Give how many to add or take away.", {"field": "change"})
    if c.stock_count + body.change < 0:
        raise invalid(f"Only {c.stock_count} left in stock.", {"field": "change"})
    c.stock_count += body.change
    _move(db, p, category_id=c.id, kind="stock", quantity=body.change, note=body.note, on_date=clock.today())
    audit.record(
        db, p.id, "update", "asset_category", c.id, None, label=f"{c.name}: stock {body.change:+d}, now {c.stock_count}"
    )
    db.commit()
    return _category_out(db, c)


@router.post("/asset-categories/{cat_id}/give", response_model=S.AssetOut, status_code=201)
def give_from_stock(
    cat_id: int, body: S.AssetGiveIn, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.AssetOut:
    """Gives one from a stock category (keyboard and mouse) to an employee."""
    c = _category(db, cat_id, p)
    if c.kind != "stock":
        raise invalid("Only stock categories are given out from the store count.")
    if c.stock_count < 1:
        raise invalid(f"No {c.name.lower()} left in stock. Add stock first.")
    if body.employee_id is None:
        raise invalid("Choose the employee.", {"field": "employeeId"})
    e = employees.get(db, p, body.employee_id)
    on = body.on_date or clock.today()
    c.stock_count -= 1
    a = Asset(
        category_id=c.id, code=_next_code(db, c), name=c.name, status="assigned", employee_id=e.id, assigned_on=on,
        created_by=p.id, updated_by=p.id,
    )  # fmt: skip
    db.add(a)
    db.flush()
    _move(db, p, asset_id=a.id, category_id=c.id, kind="assigned", to_employee_id=e.id, on_date=on, note=body.note)
    audit.record(db, p.id, "create", "asset", a.id, e.company_id, label=f"{c.name} given to {e.emp_no} {e.full_name}")
    db.commit()
    return _asset_out(db, [a], p)[0]


# ---------------------------------------------------------------- assets
@router.get("/assets", response_model=list[S.AssetOut])
def list_assets(
    category_id: int | None = None,
    employee_id: int | None = None,
    visit_visa_id: int | None = None,
    status: str | None = Query(None, pattern="^(free|assigned|returned|retired|current)$"),
    p: Principal = Depends(require("assets.view")),
    db: Session = Depends(get_db),
) -> list[S.AssetOut]:
    """status=current: free and assigned (not returned stock items or retired assets)."""
    q = select(Asset)
    if p.asset_types is not None:
        q = q.where(Asset.category_id.in_(p.asset_types))
    mine = asset_scope.assets(db, p)
    if mine is not None:
        q = q.where(mine)
    if category_id is not None:
        q = q.where(Asset.category_id == category_id)
    if employee_id is not None:
        q = q.where(Asset.employee_id == employee_id)
    if visit_visa_id is not None:
        q = q.where(Asset.visit_visa_id == visit_visa_id)
    if status == "current":
        q = q.where(Asset.status.in_(("free", "assigned")))
    elif status:
        q = q.where(Asset.status == status)
    return _asset_out(db, list(db.scalars(q.order_by(Asset.category_id, Asset.code))), p)


@router.get("/assets/next-code")
def next_code(
    category_id: int, p: Principal = Depends(require("assets.view")), db: Session = Depends(get_db)
) -> dict[str, str]:
    return {"code": _next_code(db, _category(db, category_id, p))}


@router.get("/assets/{key}", response_model=S.AssetOut)
def get_asset(key: str, p: Principal = Depends(require("assets.view")), db: Session = Depends(get_db)) -> S.AssetOut:
    """key is the asset's ref from the page address (or its id)."""
    return _asset_out(db, [_asset(db, refs.resolve(db, Asset, key, "Asset"), p)], p)[0]


@router.post("/assets", response_model=S.AssetOut, status_code=201)
def create_asset(
    body: S.AssetIn, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.AssetOut:
    c = _category(db, body.category_id, p)
    if c.kind == "stock":
        raise invalid(f"{c.name} is counted as stock: add stock or give one to an employee instead.")
    _check_code(db, body.code)
    a = Asset(
        category_id=c.id, code=body.code, name=body.name, details=_clean_details(c, body.details), notes=body.notes,
        status="free", created_by=p.id, updated_by=p.id,
    )  # fmt: skip
    db.add(a)
    db.flush()
    on = body.on_date or clock.today()
    _move(db, p, asset_id=a.id, category_id=c.id, kind="added", on_date=on)
    company_id = None
    if body.employee_id:
        if c.photo_slots:
            raise invalid(
                f"A {c.name.lower()} is given with photos: add it first, then give it from its page.",
                {"field": "employeeId"},
            )
        e = employees.get(db, p, body.employee_id)
        a.status, a.employee_id, a.assigned_on, company_id = "assigned", e.id, on, e.company_id
        _move(db, p, asset_id=a.id, category_id=c.id, kind="assigned", to_employee_id=e.id, on_date=on)
    db.flush()
    audit.record(db, p.id, "create", "asset", a.id, company_id, after=audit.snap(a), label=f"Asset {_label(a)} added")
    db.commit()
    return _asset_out(db, [a], p)[0]


@router.patch("/assets/{asset_id}", response_model=S.AssetOut)
def update_asset(
    asset_id: int, body: S.AssetPatch, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.AssetOut:
    a = _asset(db, asset_id, p)
    c = _category(db, a.category_id)
    before = audit.snap(a)
    if body.code is not None and body.code != a.code:
        _check_code(db, body.code, a.id)
        a.code = body.code
    if body.name is not None:
        a.name = body.name
    if body.details is not None:
        for d in c.doc_slots:  # S, 2026-12-12: a renewed date comes with the new scan, through Renew
            k = d.get("expiry_field")
            if k and a.details.get(k) and str(body.details.get(k, a.details[k]) or "") != str(a.details[k]):
                raise invalid(f"Renew or update the {d['label']} under Documents to change this date.", {"field": k})
        kept = {k: v for k, v in a.details.items() if k not in {f["key"] for f in c.fields}}  # fields removed since
        a.details = {**kept, **_clean_details(c, body.details)}
    if body.notes is not None:
        a.notes = body.notes
    if body.holder_name is not None and body.holder_name.strip() != a.holder_name:
        if a.employee_id is not None or a.visit_visa_id is not None or a.status not in ("free", "assigned"):
            raise conflict("Only a free asset, or one not with an employee, can be given to someone outside.")
        a.holder_name = body.holder_name.strip()
        a.status = "assigned" if a.holder_name else "free"
        a.assigned_on = (a.assigned_on or clock.today()) if a.holder_name else None
    a.updated_by = p.id
    db.flush()
    audit.record(db, p.id, "update", "asset", a.id, None, before, audit.snap(a), label=f"Asset {_label(a)} edited")
    db.commit()
    return _asset_out(db, [a], p)[0]


@router.post("/assets/{asset_id}/give", response_model=S.AssetOut)
def give_asset(
    asset_id: int, body: S.AssetGiveIn, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.AssetOut:
    """Gives a free asset to an employee or a visit visa person (no approval needed: nobody had it)."""
    a = _asset(db, asset_id, p)
    if a.status != "free":
        raise conflict("Only a free asset can be given out. Ask for a transfer instead.")
    if (body.employee_id is None) == (body.visit_visa_id is None):
        raise invalid("Choose the employee or the visit visa person.", {"field": "employeeId"})
    if body.visit_visa_id is not None:
        return _give_to_visa(db, p, a, body, _open_visa(db, p, body.visit_visa_id))
    e = employees.get(db, p, body.employee_id or 0)
    cat = db.get(AssetCategory, a.category_id)
    condition = asset_files.check_condition(body.condition, bool(cat and cat.photo_slots))
    photos = asset_files.take_photos(db, p, a, body.photo_ids, "assigned", condition)
    on = body.on_date or clock.today()
    a.status, a.employee_id, a.assigned_on, a.updated_by = "assigned", e.id, on, p.id
    gm = _move(
        db,
        p,
        asset_id=a.id,
        category_id=a.category_id,
        kind="assigned",
        to_employee_id=e.id,
        on_date=on,
        note=body.note,
    )
    gm.condition = condition
    asset_files.attach(photos, gm.id)
    audit.record(
        db, p.id, "update", "asset", a.id, e.company_id, label=f"Asset {_label(a)} given to {e.emp_no} {e.full_name}"
    )
    db.commit()
    return _asset_out(db, [a], p)[0]


def _give_to_visa(db: Session, p: Principal, a: Asset, body: S.AssetGiveIn, v: VisitVisa) -> S.AssetOut:
    cat = db.get(AssetCategory, a.category_id)
    condition = asset_files.check_condition(body.condition, bool(cat and cat.photo_slots))
    photos = asset_files.take_photos(db, p, a, body.photo_ids, "assigned", condition)
    on = body.on_date or clock.today()
    a.status, a.visit_visa_id, a.assigned_on, a.updated_by = "assigned", v.id, on, p.id
    gm = _move(db, p, asset_id=a.id, category_id=a.category_id, kind="assigned", to_visit_visa_id=v.id, on_date=on,
               note=body.note)  # fmt: skip
    gm.condition = condition
    asset_files.attach(photos, gm.id)
    audit.record(db, p.id, "update", "asset", a.id, None, label=f"Asset {_label(a)} given to {v.code} {v.full_name}")
    db.commit()
    return _asset_out(db, [a], p)[0]


@router.post("/assets/{asset_id}/requests", response_model=S.AssetMoveOut, status_code=201)
def request_move(
    asset_id: int,
    body: S.AssetRequestIn,
    p: Principal = Depends(require("assets.manage")),
    db: Session = Depends(get_db),
) -> S.AssetMoveOut:
    """Asks for a return (hand back) or a transfer to another employee. A manager approves it."""
    a = _asset(db, asset_id, p)
    if a.status != "assigned" or (a.employee_id is None and a.visit_visa_id is None):
        raise conflict("Only an asset that someone has can be handed back or transferred.")
    if _pending(db, a.id):
        raise conflict("This asset already has a hand-over waiting for approval.")
    to_id = None
    if body.kind == "transferred":
        if not body.to_employee_id:
            raise invalid("Choose who gets the asset.", {"field": "toEmployeeId"})
        if body.to_employee_id == a.employee_id:
            raise invalid("The asset is already with this person.", {"field": "toEmployeeId"})
        to_id = employees.get(db, p, body.to_employee_id).id
    cat = db.get(AssetCategory, a.category_id)
    condition = asset_files.check_condition(body.condition, bool(cat and cat.photo_slots))
    photos = asset_files.take_photos(db, p, a, body.photo_ids, body.kind, condition)
    m = _move(
        db, p, asset_id=a.id, category_id=a.category_id, kind=body.kind, status="pending",
        from_employee_id=a.employee_id, from_visit_visa_id=a.visit_visa_id, to_employee_id=to_id,
        on_date=body.on_date or clock.today(), note=body.note,
    )  # fmt: skip
    m.condition = condition
    asset_files.attach(photos, m.id)
    what = "return" if body.kind == "returned" else "transfer"
    audit.record(db, p.id, "create", "asset_movement", m.id, None, label=f"Asset {_label(a)}: {what} asked for")
    db.commit()
    return _move_out(db, [m], p)[0]


@router.post("/assets/{asset_id}/retire", response_model=S.AssetOut)
def retire_asset(
    asset_id: int, body: S.AssetNoteIn, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.AssetOut:
    """Takes a free asset out of use (sold, broken, lost). Its history is kept."""
    a = _asset(db, asset_id, p)
    if a.status != "free":
        raise conflict("Only a free asset can be retired. Have it handed back first.")
    a.status, a.updated_by = "retired", p.id
    _move(db, p, asset_id=a.id, category_id=a.category_id, kind="retired", on_date=clock.today(), note=body.note)
    audit.record(db, p.id, "update", "asset", a.id, None, label=f"Asset {_label(a)} retired")
    db.commit()
    return _asset_out(db, [a], p)[0]


@router.get("/assets/{asset_id}/history", response_model=list[S.AssetMoveOut])
def asset_history(
    asset_id: int, p: Principal = Depends(require("assets.history")), db: Session = Depends(get_db)
) -> list[S.AssetMoveOut]:
    _asset(db, asset_id, p)
    moves = list(
        db.scalars(select(AssetMovement).where(AssetMovement.asset_id == asset_id).order_by(AssetMovement.id.desc()))
    )
    return _move_out(db, moves, p)


# ---------------------------------------------------------------- hand-over requests
@router.get("/asset-requests", response_model=list[S.AssetMoveOut])
def list_requests(
    status: str = Query("pending", pattern="^(pending|approved|rejected|decided)$"),
    limit: int = Query(500, ge=1, le=500),
    p: Principal = Depends(current_principal),
    db: Session = Depends(get_db),
) -> list[S.AssetMoveOut]:
    """Hand-over requests. Someone who only approves a category (and cannot view assets) sees that category's.
    status=decided: requests that were approved, rejected or withdrawn, the latest decision first (S, 2026-12-15:
    recent asset decisions on the Approvals page)."""
    mine = None
    if not (p.can("assets.view") or p.is_admin) or p.asset_types is not None:
        # only the categories this person approves, plus (S, 2026-12-22) the asset types their role works with
        mine = list(
            db.scalars(select(AssetCategoryApprover.category_id).where(AssetCategoryApprover.role_id == p.user.role_id))
        ) + sorted(p.asset_types or [])
        if not mine:
            raise forbidden()
    mine_only = asset_scope.moves(db, p)
    moves = list(
        db.scalars(
            select(AssetMovement)
            .where(
                mine_only if mine_only is not None else AssetMovement.id.is_not(None),
                (AssetMovement.status.in_(("approved", "rejected")) & AssetMovement.decided_at.is_not(None))
                if status == "decided"
                else AssetMovement.status == status,
                AssetMovement.category_id.in_(mine) if mine is not None else AssetMovement.id.is_not(None),
            )
            .order_by(AssetMovement.decided_at.desc() if status == "decided" else AssetMovement.id.desc())
            .limit(limit)
        )
    )
    return _move_out(db, moves, p)


def _check_approver(db: Session, p: Principal, m: AssetMovement) -> None:
    c = db.get(AssetCategory, m.category_id)
    if not can_decide(p, c):
        if c is not None and c.approver_roles:
            names = ", ".join(x.name for x in c.approver_roles)
            raise forbidden(f"{c.name} hand-overs are approved by: {names}.")
        raise forbidden()


def _decide(db: Session, p: Principal, move_id: int) -> tuple[AssetMovement, Asset]:
    m = db.get(AssetMovement, move_id)
    if m is None or m.asset_id is None:
        raise not_found("Hand-over request")
    a = db.get(Asset, m.asset_id)
    if a is None or not p.sees_asset_type(a.category_id) or not asset_scope.sees_move(db, p, m.id):
        raise not_found("Hand-over request")
    if m.status != "pending":
        raise conflict("This request has already been decided.")
    return m, a


@router.post("/asset-requests/{move_id}/approve", response_model=S.AssetMoveOut)
def approve_request(
    move_id: int, body: S.AssetNoteIn, p: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> S.AssetMoveOut:
    m, a = _decide(db, p, move_id)
    _check_approver(db, p, m)
    if a.employee_id != m.from_employee_id or a.visit_visa_id != m.from_visit_visa_id:
        raise conflict("The asset has changed hands since this was asked for. Reject it and ask again.")
    if m.kind == "returned":
        c = _category(db, a.category_id)
        if c.kind == "stock":
            a.status, a.employee_id, a.visit_visa_id = "returned", None, None
            c.stock_count += 1
        else:
            a.status, a.employee_id, a.visit_visa_id = "free", None, None
        a.assigned_on = None
    else:
        a.employee_id, a.visit_visa_id, a.assigned_on = m.to_employee_id, None, m.on_date
    a.updated_by = p.id
    m.status, m.decided_by, m.decided_at, m.decision_note = "approved", p.id, clock.now_utc(), body.note
    what = "return" if m.kind == "returned" else "transfer"
    audit.record(db, p.id, "approve", "asset_movement", m.id, None, label=f"Asset {_label(a)}: {what} approved")
    db.flush()
    # S, 2026-12-16: a visit visa waiting to be cancelled moves to cancelled visas once everything is back
    visas.finish_waiting_cancel(db, p, m.from_visit_visa_id)
    db.commit()
    return _move_out(db, [m], p)[0]


@router.post("/asset-requests/{move_id}/reject", response_model=S.AssetMoveOut)
def reject_request(
    move_id: int, body: S.AssetNoteIn, p: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> S.AssetMoveOut:
    m, a = _decide(db, p, move_id)
    _check_approver(db, p, m)
    m.status, m.decided_by, m.decided_at, m.decision_note = "rejected", p.id, clock.now_utc(), body.note
    what = "return" if m.kind == "returned" else "transfer"
    audit.record(db, p.id, "reject", "asset_movement", m.id, None, label=f"Asset {_label(a)}: {what} rejected")
    db.commit()
    return _move_out(db, [m], p)[0]


@router.post("/asset-requests/{move_id}/cancel", response_model=S.AssetMoveOut)
def cancel_request(
    move_id: int, p: Principal = Depends(require("assets.manage")), db: Session = Depends(get_db)
) -> S.AssetMoveOut:
    """Withdraws a request that is still waiting (by the person who asked, or anyone with assets.manage)."""
    m, a = _decide(db, p, move_id)
    m.status, m.decided_by, m.decided_at, m.decision_note = "rejected", p.id, clock.now_utc(), WITHDRAWN
    audit.record(db, p.id, "update", "asset_movement", m.id, None, label=f"Asset {_label(a)}: request withdrawn")
    db.commit()
    return _move_out(db, [m], p)[0]


# ---------------------------------------------------------------- photos and documents (S, 2026-12-12)
@router.post("/assets/{asset_id}/files", response_model=S.AssetFileStartOut, status_code=201)
def start_asset_file(
    asset_id: int, body: S.AssetFileStartIn, p: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> S.AssetFileStartOut:
    """Step 1 of a photo (for a hand-over) or a document (Mulkiya, insurance): a 5-minute link to upload it to."""
    a = db.get(Asset, asset_id)
    if a is None or not asset_files.may_upload(p, a, body.kind):
        raise not_found("Asset")
    asset_files.drop_unused(db)
    _, out = asset_files.start(db, p, a, body)
    db.commit()
    return out


@router.post("/asset-files/{file_id}/finish", response_model=S.AssetFileOut)
def finish_asset_file(
    file_id: int, p: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> S.AssetFileOut:
    f, a = asset_files.get(db, file_id)
    try:
        asset_files.finish(db, p, f, a)
    except Exception:
        db.commit()  # a bad upload is removed
        raise
    db.commit()
    return asset_files.outs(db, [f])[0]


@router.patch("/asset-files/{file_id}", response_model=S.AssetFileOut)
def update_asset_document(
    file_id: int, body: S.AssetFileDetailsIn, p: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> S.AssetFileOut:
    """Corrects the number, dates or note of a document's current copy, without a new file."""
    f, a = asset_files.get(db, file_id)
    asset_files.update_details(db, p, f, a, body)
    db.commit()
    return asset_files.outs(db, [f])[0]


@router.get("/assets/{asset_id}/documents", response_model=list[S.AssetDocSlotOut])
def asset_documents(
    asset_id: int, p: Principal = Depends(require("assets.view")), db: Session = Depends(get_db)
) -> list[S.AssetDocSlotOut]:
    return asset_files.documents(db, p, _asset(db, asset_id, p))
