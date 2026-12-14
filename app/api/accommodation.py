"""Accommodation (S, 2026-12-11). Company accommodation: a place with rooms (beds per room later). Outside
accommodation: address, contact number and tenancy contract with its end date, so HR knows when to renew.
Viewing needs employees.view; adding and changing needs employees.edit. Employees are placed from the employee
form (accommodation and room)."""

from fastapi import APIRouter, Depends, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import clock
from app import schemas as S
from app.db import get_db
from app.deps import Principal, require
from app.errors import conflict, invalid, not_found
from app.models import Accommodation, AccommodationOther, AccommodationRoom, Employee, VisitVisa
from app.services import accommodation as svc
from app.services import audit, tenancy_files

router = APIRouter(tags=["accommodation"])


def _get(db: Session, acc_id: int) -> Accommodation:
    a = db.get(Accommodation, acc_id)
    if a is None:
        raise not_found("Accommodation")
    return a


def _room(db: Session, room_id: int) -> AccommodationRoom:
    r = db.get(AccommodationRoom, room_id)
    if r is None:
        raise not_found("Room")
    return r


def _residents(db: Session, ids: list[int]) -> dict[int, list[Employee]]:
    """Active employees by accommodation (people who left are not counted)."""
    out: dict[int, list[Employee]] = {i: [] for i in ids}
    if not ids:
        return out
    rows = db.scalars(select(Employee).where(Employee.accommodation_id.in_(ids), Employee.status == "active"))
    for e in rows:
        if e.accommodation_id is not None:
            out[e.accommodation_id].append(e)
    return out


def _visitors(db: Session, ids: list[int]) -> dict[int, list[VisitVisa]]:
    """Visit visa people (open visas) by accommodation."""
    out: dict[int, list[VisitVisa]] = {i: [] for i in ids}
    if ids:
        for v in db.scalars(
            select(VisitVisa).where(VisitVisa.accommodation_id.in_(ids), VisitVisa.stage == "open")
        ).unique():
            if v.accommodation_id is not None:
                out[v.accommodation_id].append(v)
    return out


def _others(db: Session, ids: list[int]) -> dict[int, list[AccommodationOther]]:
    out: dict[int, list[AccommodationOther]] = {i: [] for i in ids}
    if ids:
        for o in db.scalars(select(AccommodationOther).where(AccommodationOther.accommodation_id.in_(ids))):
            out[o.accommodation_id].append(o)
    return out


def _with_contract(db: Session, outs: list[S.AccommodationOut]) -> list[S.AccommodationOut]:
    files = tenancy_files.by_place(db, [o.id for o in outs])
    for o in outs:
        if o.id in files:
            o.contract, o.older_contracts = files[o.id]
    return outs


def _one(db: Session, a: Accommodation) -> S.AccommodationOut:
    db.refresh(a)
    ids = [a.id]
    out = svc.out(a, _residents(db, ids)[a.id], clock.today(), _visitors(db, ids)[a.id], _others(db, ids)[a.id])
    return _with_contract(db, [out])[0]


def _flush(db: Session, what: str) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise conflict(what) from exc


@router.get("/accommodations", response_model=list[S.AccommodationOut])
def list_accommodations(
    p: Principal = Depends(require("employees.view")), db: Session = Depends(get_db)
) -> list[S.AccommodationOut]:
    rows = list(db.scalars(select(Accommodation).order_by(Accommodation.kind, Accommodation.name)))
    ids = [a.id for a in rows]
    people, visits, others = _residents(db, ids), _visitors(db, ids), _others(db, ids)
    t = clock.today()
    return _with_contract(db, [svc.out(a, people[a.id], t, visits[a.id], others[a.id]) for a in rows])


@router.get("/accommodation-options", response_model=S.AccommodationOptions)
def accommodation_options(p: Principal = Depends(require("employees.view"))) -> S.AccommodationOptions:
    from app.rules import leave_rules as R

    return S.AccommodationOptions(cities=list(R.EMIRATES))


@router.get("/accommodations/{acc_id}", response_model=S.AccommodationOut)
def get_accommodation(
    acc_id: int, p: Principal = Depends(require("employees.view")), db: Session = Depends(get_db)
) -> S.AccommodationOut:
    return _one(db, _get(db, acc_id))


@router.post("/accommodations", response_model=S.AccommodationOut, status_code=201)
def create_accommodation(
    body: S.AccommodationIn, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> S.AccommodationOut:
    a = Accommodation(**body.model_dump(), created_by=p.id, updated_by=p.id)
    db.add(a)
    db.flush()
    audit.record(db, p.id, "create", "accommodation", a.id, after=audit.snap(a), label=f"Accommodation {a.name}")
    db.commit()
    return _one(db, a)


@router.patch("/accommodations/{acc_id}", response_model=S.AccommodationOut)
def update_accommodation(
    acc_id: int,
    body: S.AccommodationPatch,
    p: Principal = Depends(require("employees.edit")),
    db: Session = Depends(get_db),
) -> S.AccommodationOut:
    a = _get(db, acc_id)
    before = audit.snap(a)
    changes = body.model_dump(exclude_unset=True)
    if "tenancy_end" in changes and changes["tenancy_end"] != a.tenancy_end and tenancy_files.has_contract(db, a.id):
        # S, 2026-12-12: a new end date comes with the new contract
        raise invalid(
            "Renew the tenancy contract to change the end date, with the new contract.", {"field": "tenancyEnd"}
        )
    for k, v in changes.items():
        if v is None and k not in ("tenancy_start", "tenancy_end", "beds"):
            continue  # a text field sent empty-as-null keeps its value; send "" to clear it
        setattr(a, k, v)
    a.updated_by = p.id
    db.flush()
    audit.record(
        db, p.id, "update", "accommodation", a.id, before=before, after=audit.snap(a), label=f"Accommodation {a.name}"
    )
    db.commit()
    return _one(db, a)


@router.delete("/accommodations/{acc_id}", status_code=204)
def delete_accommodation(
    acc_id: int, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> Response:
    a = _get(db, acc_id)
    if db.scalar(select(Employee.id).where(Employee.accommodation_id == a.id).limit(1)) or db.scalar(
        select(VisitVisa.id).where(VisitVisa.accommodation_id == a.id, VisitVisa.stage == "open").limit(1)
    ):
        raise conflict("People are placed here. Move them first.")
    if db.scalar(select(AccommodationOther.id).where(AccommodationOther.accommodation_id == a.id).limit(1)):
        raise conflict("People not in the app are listed here. Remove them first.")
    audit.record(db, p.id, "delete", "accommodation", a.id, before=audit.snap(a), label=f"Accommodation {a.name}")
    db.delete(a)
    db.commit()
    return Response(status_code=204)


@router.post("/accommodations/{acc_id}/rooms", response_model=S.AccommodationOut, status_code=201)
def add_room(
    acc_id: int, body: S.RoomIn, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> S.AccommodationOut:
    a = _get(db, acc_id)
    r = AccommodationRoom(
        accommodation_id=a.id,
        room_no=body.room_no.strip(),
        beds=body.beds,
        in_charge=body.in_charge.strip(),
        in_charge_phone=body.in_charge_phone.strip(),
        created_by=p.id,
        updated_by=p.id,
    )
    db.add(r)
    _flush(db, f"Room {body.room_no} is already there.")
    audit.record(
        db, p.id, "create", "accommodation_room", r.id, after=audit.snap(r), label=f"{a.name}: room {r.room_no}"
    )
    db.commit()
    return _one(db, a)


@router.patch("/accommodation-rooms/{room_id}", response_model=S.AccommodationOut)
def update_room(
    room_id: int, body: S.RoomPatch, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> S.AccommodationOut:
    r = _room(db, room_id)
    before = audit.snap(r)
    changes = body.model_dump(exclude_unset=True)
    if changes.get("room_no"):
        r.room_no = changes["room_no"].strip()
    if "beds" in changes:
        r.beds = changes["beds"]
    for k in ("in_charge", "in_charge_phone"):
        if changes.get(k) is not None:
            setattr(r, k, changes[k].strip())
    r.updated_by = p.id
    _flush(db, "That room number is already there.")
    audit.record(db, p.id, "update", "accommodation_room", r.id, before=before, after=audit.snap(r))
    db.commit()
    return _one(db, _get(db, r.accommodation_id))


@router.delete("/accommodation-rooms/{room_id}", response_model=S.AccommodationOut)
def delete_room(
    room_id: int, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> S.AccommodationOut:
    r = _room(db, room_id)
    if (
        db.scalar(select(Employee.id).where(Employee.accommodation_room_id == r.id).limit(1))
        or db.scalar(select(VisitVisa.id).where(VisitVisa.accommodation_room_id == r.id).limit(1))
        or db.scalar(select(AccommodationOther.id).where(AccommodationOther.room_id == r.id).limit(1))
    ):
        raise conflict("People are in this room. Move them first.")
    acc_id = r.accommodation_id
    audit.record(db, p.id, "delete", "accommodation_room", r.id, before=audit.snap(r))
    db.delete(r)
    db.commit()
    return _one(db, _get(db, acc_id))


# ---------------------------------------------------------------- people not in the app (S, 2026-12-14)
@router.post("/accommodations/{acc_id}/others", response_model=S.AccommodationOut, status_code=201)
def add_other(
    acc_id: int,
    body: S.OtherOccupantIn,
    p: Principal = Depends(require("employees.edit")),
    db: Session = Depends(get_db),
) -> S.AccommodationOut:
    """Someone living here who is not in the app (a guest, another company's staff), kept by name."""
    a = _get(db, acc_id)
    if body.room_id is not None and _room(db, body.room_id).accommodation_id != a.id:
        raise invalid("That room is in another accommodation.", {"field": "roomId"})
    o = AccommodationOther(
        accommodation_id=a.id, room_id=body.room_id, name=body.name.strip(), note=body.note.strip(),
        created_by=p.id, updated_by=p.id,
    )  # fmt: skip
    db.add(o)
    db.flush()
    audit.record(db, p.id, "create", "accommodation_other", o.id, after=audit.snap(o), label=f"{a.name}: {o.name}")
    db.commit()
    return _one(db, a)


@router.delete("/accommodation-others/{other_id}", response_model=S.AccommodationOut)
def delete_other(
    other_id: int, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> S.AccommodationOut:
    o = db.get(AccommodationOther, other_id)
    if o is None:
        raise not_found("Person")
    acc_id = o.accommodation_id
    audit.record(db, p.id, "delete", "accommodation_other", o.id, before=audit.snap(o), label=o.name)
    db.delete(o)
    db.commit()
    return _one(db, _get(db, acc_id))


# ---------------------------------------------------------------- tenancy contract (S, 2026-12-12)
@router.post("/accommodations/{acc_id}/contract", response_model=S.TenancyStartOut, status_code=201)
def start_contract(
    acc_id: int,
    body: S.TenancyStartIn,
    p: Principal = Depends(require("employees.edit")),
    db: Session = Depends(get_db),
) -> S.TenancyStartOut:
    """Step 1: the dates and a 5-minute link to upload the contract to."""
    out = tenancy_files.start(db, p, _get(db, acc_id), body)
    db.commit()
    return out


@router.post("/tenancy-files/{file_id}/finish", response_model=S.AccommodationOut)
def finish_contract(
    file_id: int, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> S.AccommodationOut:
    f, a = tenancy_files.get(db, file_id)
    try:
        tenancy_files.finish(db, p, f, a)
    except Exception:
        db.commit()  # a bad upload is removed
        raise
    db.commit()
    return _one(db, a)
