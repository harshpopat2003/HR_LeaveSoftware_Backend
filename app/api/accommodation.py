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
from app.deps import Principal, require, scope, visit_check
from app.errors import conflict, forbidden, invalid, not_found
from app.models import VISIT_ACTIVE, Accommodation, AccommodationOther, AccommodationRoom, Employee, VisitVisa
from app.services import accommodation as svc
from app.services import asset_scope, audit, tenancy_files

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
            select(VisitVisa).where(VisitVisa.accommodation_id.in_(ids), VisitVisa.stage.in_(VISIT_ACTIVE))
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


def _sees(db: Session, p: Principal, person: Employee | VisitVisa | AccommodationOther) -> bool:
    if isinstance(person, Employee):
        return p.sees_person(person)
    return not isinstance(person, VisitVisa) or visit_check(db, p)(person)


def _hide(db: Session, p: Principal, outs: list[S.AccommodationOut]) -> None:
    """S, 2026-12-23: a login limited to some divisions sees the names of its own people only. The others still
    count, so the free beds are right."""
    if p.divisions is None:
        return
    people = scope(p, None)
    assert people is not None
    seen = {
        "employee": set(db.scalars(people.on(select(Employee.id)))),
        "visit_visa": set(asset_scope.visa_ids(db, p)),
    }
    for o in outs:
        keep = [x for x in o.occupants if x.kind == "other" or x.id in seen[x.kind]]
        o.hidden_occupants = len(o.occupants) - len(keep)
        o.occupants = keep


def _someone_elses(o: S.AccommodationOut) -> bool:
    """A person's own flat (outside accommodation, named after them) when that person is of another division."""
    return o.kind == "outside" and o.hidden_occupants > 0 and not o.occupants


def _one(db: Session, p: Principal, a: Accommodation) -> S.AccommodationOut:
    db.refresh(a)
    ids = [a.id]
    out = svc.out(a, _residents(db, ids)[a.id], clock.today(), _visitors(db, ids)[a.id], _others(db, ids)[a.id])
    _hide(db, p, [out])
    _moved_names(db, [out])
    return _with_contract(db, [out])[0]


def _flush(db: Session, what: str) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise conflict(what) from exc


@router.get("/accommodations", response_model=list[S.AccommodationOut])
def list_accommodations(
    include_closed: bool = False,
    p: Principal = Depends(require("employees.view")),
    db: Session = Depends(get_db),
) -> list[S.AccommodationOut]:
    """Open places. Closed places (S, 2026-12-15) only with include_closed, for the Accommodation page's history:
    they are left out of place lists, counts and renewal reminders everywhere else."""
    q = select(Accommodation).order_by(Accommodation.kind, Accommodation.name)
    if not include_closed:
        q = q.where(Accommodation.closed_on.is_(None))
    rows = list(db.scalars(q))
    ids = [a.id for a in rows]
    people, visits, others = _residents(db, ids), _visitors(db, ids), _others(db, ids)
    t = clock.today()
    outs = [svc.out(a, people[a.id], t, visits[a.id], others[a.id]) for a in rows]
    _hide(db, p, outs)
    outs = [o for o in outs if not _someone_elses(o)]
    _moved_names(db, outs)
    return _with_contract(db, outs)


def _moved_names(db: Session, outs: list[S.AccommodationOut]) -> None:
    ids = {o.moved_to_id for o in outs if o.moved_to_id}
    if ids:
        rows = db.execute(select(Accommodation.id, Accommodation.name).where(Accommodation.id.in_(ids))).all()
        names: dict[int, str] = {i: n for i, n in rows}
        for o in outs:
            o.moved_to_name = names.get(o.moved_to_id, "") if o.moved_to_id else ""


@router.get("/accommodation-options", response_model=S.AccommodationOptions)
def accommodation_options(p: Principal = Depends(require("employees.view"))) -> S.AccommodationOptions:
    from app.rules import leave_rules as R

    return S.AccommodationOptions(cities=list(R.EMIRATES))


@router.get("/accommodations/{acc_id}", response_model=S.AccommodationOut)
def get_accommodation(
    acc_id: int, p: Principal = Depends(require("employees.view")), db: Session = Depends(get_db)
) -> S.AccommodationOut:
    out = _one(db, p, _get(db, acc_id))
    if _someone_elses(out):
        raise not_found("Accommodation")
    return out


@router.post("/accommodations", response_model=S.AccommodationOut, status_code=201)
def create_accommodation(
    body: S.AccommodationIn, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> S.AccommodationOut:
    a = Accommodation(**body.model_dump(), created_by=p.id, updated_by=p.id)
    db.add(a)
    db.flush()
    audit.record(db, p.id, "create", "accommodation", a.id, after=audit.snap(a), label=f"Accommodation {a.name}")
    db.commit()
    return _one(db, p, a)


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
    return _one(db, p, a)


@router.delete("/accommodations/{acc_id}", status_code=204)
def delete_accommodation(
    acc_id: int, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> Response:
    a = _get(db, acc_id)
    if db.scalar(select(Employee.id).where(Employee.accommodation_id == a.id).limit(1)) or db.scalar(
        select(VisitVisa.id).where(VisitVisa.accommodation_id == a.id, VisitVisa.stage.in_(VISIT_ACTIVE)).limit(1)
    ):
        raise conflict("People are placed here. Move them first.")
    if db.scalar(select(AccommodationOther.id).where(AccommodationOther.accommodation_id == a.id).limit(1)):
        raise conflict("People not in the app are listed here. Remove them first.")
    audit.record(db, p.id, "delete", "accommodation", a.id, before=audit.snap(a), label=f"Accommodation {a.name}")
    tenancy_files.keep_all(db, a)
    db.delete(a)
    db.commit()
    return Response(status_code=204)


@router.post("/accommodations/{acc_id}/close", response_model=S.AccommodationOut)
def close_accommodation(
    acc_id: int,
    body: S.AccommodationCloseIn,
    p: Principal = Depends(require("employees.edit")),
    db: Session = Depends(get_db),
) -> S.AccommodationOut:
    """Close a place (S, 2026-12-15: "cancel Flat 310 and move all the people to Flat 201"). Everyone living there
    (employees, visit visa people and names not in the app) moves to the chosen open place and room. The closed
    place keeps its details and tenancy contracts as history, and leaves the lists and renewal reminders."""
    a = _get(db, acc_id)
    if a.closed_on is not None:
        raise conflict("This place is already closed.")
    emps = _residents(db, [a.id])[a.id]
    visits = _visitors(db, [a.id])[a.id]
    others = _others(db, [a.id])[a.id]
    if not (all(_sees(db, p, e) for e in emps) and all(_sees(db, p, v) for v in visits)):
        raise forbidden("People of another division live here. Someone who sees every division must close it.")
    to: Accommodation | None = None
    if body.move_to_id is not None:
        to = _get(db, body.move_to_id)
        if to.id == a.id:
            raise invalid("Choose another place to move the people to.", {"field": "moveToId"})
        if to.closed_on is not None:
            raise invalid("That place is closed.", {"field": "moveToId"})
    if body.move_to_room_id is not None:
        room = _room(db, body.move_to_room_id)
        if to is None or room.accommodation_id != to.id:
            raise invalid("That room is in another place.", {"field": "moveToRoomId"})
    if (emps or visits or others) and to is None:
        raise invalid("Choose where the people living here move to.", {"field": "moveToId"})
    room_id = body.move_to_room_id
    for e in emps:
        e.accommodation_id, e.accommodation_room_id = to.id, room_id  # type: ignore[union-attr]
    for v in visits:
        v.accommodation_id, v.accommodation_room_id = to.id, room_id  # type: ignore[union-attr]
    for o in others:
        o.accommodation_id, o.room_id = to.id, room_id  # type: ignore[union-attr]
    before = audit.snap(a)
    a.closed_on = body.closed_on or clock.today()
    a.closed_note = body.note.strip()
    a.moved_to_id = to.id if to else None
    a.updated_by = p.id
    db.flush()
    moved = len(emps) + len(visits) + len(others)
    audit.record(
        db, p.id, "update", "accommodation", a.id, before=before, after=audit.snap(a),
        label=f"Accommodation {a.name} closed" + (f", {moved} moved to {to.name}" if to else ""),
    )  # fmt: skip
    db.commit()
    return _one(db, p, a)


@router.post("/accommodations/{acc_id}/reopen", response_model=S.AccommodationOut)
def reopen_accommodation(
    acc_id: int, p: Principal = Depends(require("employees.edit")), db: Session = Depends(get_db)
) -> S.AccommodationOut:
    """Undo a close. The people who moved stay where they are now; move them back from their own forms."""
    a = _get(db, acc_id)
    if a.closed_on is None:
        raise conflict("This place is not closed.")
    before = audit.snap(a)
    a.closed_on, a.closed_note, a.moved_to_id, a.updated_by = None, "", None, p.id
    db.flush()
    audit.record(db, p.id, "update", "accommodation", a.id, before=before, after=audit.snap(a),
                 label=f"Accommodation {a.name} reopened")  # fmt: skip
    db.commit()
    return _one(db, p, a)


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
        label=body.label.strip(),
        notes=body.notes.strip(),
        count_beds=body.count_beds,
        created_by=p.id,
        updated_by=p.id,
    )
    db.add(r)
    _flush(db, f"Room {body.room_no} is already there.")
    audit.record(
        db, p.id, "create", "accommodation_room", r.id, after=audit.snap(r), label=f"{a.name}: room {r.room_no}"
    )
    db.commit()
    return _one(db, p, a)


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
    for k in ("in_charge", "in_charge_phone", "label", "notes"):
        if changes.get(k) is not None:
            setattr(r, k, changes[k].strip())
    if changes.get("count_beds") is not None:
        r.count_beds = changes["count_beds"]
    r.updated_by = p.id
    _flush(db, "That room number is already there.")
    audit.record(db, p.id, "update", "accommodation_room", r.id, before=before, after=audit.snap(r))
    db.commit()
    return _one(db, p, _get(db, r.accommodation_id))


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
    return _one(db, p, _get(db, acc_id))


# ---------------------------------------------------------------- placing people (S, 2026-12-15)
@router.post("/accommodations/{acc_id}/place", response_model=S.AccommodationOut)
def place_occupant(
    acc_id: int,
    body: S.PlaceOccupantIn,
    p: Principal = Depends(require("employees.edit")),
    db: Session = Depends(get_db),
) -> S.AccommodationOut:
    """Puts an employee, a visit visa person or a name not in the app in this place and room: the "+" on a room
    and dragging a name from one room to another on the map. Someone placed elsewhere moves here."""
    from app.services.employees import check_accommodation

    a = _get(db, acc_id)
    if a.closed_on is not None:
        raise conflict("This place is closed.")
    check_accommodation(db, a.id, body.room_id)
    person: Employee | VisitVisa | AccommodationOther | None
    if body.kind == "employee":
        person = db.get(Employee, body.id)
        if person is None or person.status != "active" or not _sees(db, p, person):
            raise invalid("Choose an active employee.", {"field": "id"})
        before = (person.accommodation_id, person.accommodation_room_id)
        person.accommodation_id, person.accommodation_room_id = a.id, body.room_id
        who = f"{person.emp_no} {person.full_name}"
    elif body.kind == "visit_visa":
        person = db.get(VisitVisa, body.id)
        if person is None or person.stage not in VISIT_ACTIVE or not _sees(db, p, person):
            raise invalid("Choose an open visit visa.", {"field": "id"})
        before = (person.accommodation_id, person.accommodation_room_id)
        person.accommodation_id, person.accommodation_room_id = a.id, body.room_id
        who = f"{person.code} {person.full_name}".strip()
    else:
        person = db.get(AccommodationOther, body.id)
        if person is None:
            raise not_found("Person")
        before = (person.accommodation_id, person.room_id)
        person.accommodation_id, person.room_id = a.id, body.room_id
        who = person.name
    db.flush()
    room = db.get(AccommodationRoom, body.room_id) if body.room_id else None
    audit.record(
        db, p.id, "update", "accommodation", a.id,
        before={"accommodation_id": before[0], "room_id": before[1]},
        after={"accommodation_id": a.id, "room_id": body.room_id},
        label=f"{who} placed in {a.name}" + (f", room {room.room_no}" if room else ""),
    )  # fmt: skip
    db.commit()
    return _one(db, p, a)


@router.post("/accommodations/{acc_id}/remove", response_model=S.AccommodationOut)
def remove_occupant(
    acc_id: int,
    body: S.RemoveOccupantIn,
    p: Principal = Depends(require("employees.edit")),
    db: Session = Depends(get_db),
) -> S.AccommodationOut:
    """Takes someone out of this place (S, 2026-12-16: "Remove" next to a name). An employee or visit visa person
    is left with no accommodation; a name not in the app is deleted."""
    a = _get(db, acc_id)
    person: Employee | VisitVisa | AccommodationOther | None
    if body.kind == "employee":
        person = db.get(Employee, body.id)
    elif body.kind == "visit_visa":
        person = db.get(VisitVisa, body.id)
    else:
        person = db.get(AccommodationOther, body.id)
    if person is None or not _sees(db, p, person):
        raise not_found("Person")
    if person.accommodation_id != a.id:
        raise conflict("This person does not live here.")
    if isinstance(person, AccommodationOther):
        audit.record(db, p.id, "delete", "accommodation_other", person.id, before=audit.snap(person),
                     label=f"{person.name} removed from {a.name}")  # fmt: skip
        db.delete(person)
    else:
        who = f"{person.emp_no if isinstance(person, Employee) else person.code} {person.full_name}".strip()
        audit.record(
            db, p.id, "update", "accommodation", a.id,
            before={"accommodation_id": a.id, "room_id": person.accommodation_room_id},
            after={"accommodation_id": None, "room_id": None},
            label=f"{who} removed from {a.name}",
        )  # fmt: skip
        person.accommodation_id, person.accommodation_room_id = None, None
    db.commit()
    return _one(db, p, a)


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
    if a.closed_on is not None:
        raise conflict("This place is closed.")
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
    return _one(db, p, a)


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
    return _one(db, p, _get(db, acc_id))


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
    return _one(db, p, a)
