"""Accommodation (S, 2026-12-11): shaping rows for the API. Days left on a tenancy are worked out here, on the
server, with rules.leave_rules.tenancy_status."""

from datetime import date
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session, object_session

from app import schemas as S
from app.models import VISIT_ACTIVE, Accommodation, AccommodationOther, AccommodationRoom, Employee, VisitVisa
from app.rules import leave_rules as R


def address(a: Accommodation) -> str:
    flat = (
        f"Flat {a.flat_no}" if a.flat_no and not a.flat_no.lower().startswith(("flat", "villa", "room")) else a.flat_no
    )
    return ", ".join(x for x in (flat, a.building, a.street, a.area, a.city) if x)


def brief(e: Employee, today: date) -> S.AccommodationBrief | None:
    return place_brief(e.accommodation, e.accommodation_room, today)


def place_brief(a: Accommodation | None, room: AccommodationRoom | None, today: date) -> S.AccommodationBrief | None:
    """Where one person lives (an employee or a visit visa person)."""
    if a is None:
        return None
    left, level = R.tenancy_status(a.tenancy_end, today)
    contract = None
    db = object_session(a)
    if db is not None:
        from app.services import tenancy_files

        contract = tenancy_files.by_place(db, [a.id])[a.id][0]
    return S.AccommodationBrief(
        id=a.id, kind=a.kind, name=a.name, room_id=room.id if room else None, room_no=room.room_no if room else "",
        address=address(a), map_link=a.map_link, contact_no=a.contact_no,
        tenancy_start=a.tenancy_start, tenancy_end=a.tenancy_end, tenancy_days_left=left,
        tenancy_level=level, contract=contract,
    )  # fmt: skip


def _room_order(r: AccommodationRoom) -> tuple[bool, int, str]:
    """Room 3 before room 10; named rooms after the numbered ones."""
    return (not r.room_no.isdigit(), int(r.room_no) if r.room_no.isdigit() else 0, r.room_no)


def out(
    a: Accommodation,
    people: list[Employee],
    today: date,
    visits: list[VisitVisa] | None = None,
    others: list[AccommodationOther] | None = None,
) -> S.AccommodationOut:
    """One place with everyone living there: employees, visit visa people (open visas) and people not in the app
    kept by name. Each counts in the room's and the place's numbers."""
    left, level = R.tenancy_status(a.tenancy_end, today)
    if a.closed_on is not None:
        left, level = None, "none"  # a closed place has nothing to renew
    rooms = {r.id: r for r in a.rooms}
    count = {r.id: 0 for r in a.rooms}

    def room_no(room_id: int | None) -> str:
        return rooms[room_id].room_no if room_id in rooms else ""

    occupants = [
        S.OccupantOut(
            id=e.id, ref=e.ref, emp_no=e.emp_no, name=e.full_name, room_id=e.accommodation_room_id,
            room_no=room_no(e.accommodation_room_id),
        )
        for e in sorted(people, key=lambda x: x.emp_no)
    ]  # fmt: skip
    occupants += [
        S.OccupantOut(
            kind="visit_visa", id=v.id, ref=v.ref, emp_no=v.code, name=v.full_name, room_id=v.accommodation_room_id,
            room_no=room_no(v.accommodation_room_id), note="Visit visa",
        )
        for v in sorted(visits or [], key=lambda x: x.code)
    ]  # fmt: skip
    occupants += [
        S.OccupantOut(
            kind="other", id=o.id, ref="", emp_no="", name=o.name, room_id=o.room_id, room_no=room_no(o.room_id),
            note=o.note,
        )
        for o in sorted(others or [], key=lambda x: x.id)
    ]  # fmt: skip
    for o in occupants:
        if o.room_id in count:
            count[o.room_id] += 1
    beds = [r.beds for r in a.rooms if r.count_beds]
    if not a.rooms:
        beds = [a.beds] if a.beds else []
    return S.AccommodationOut(
        id=a.id, kind=a.kind, name=a.name, building=a.building, flat_no=a.flat_no, street=a.street, area=a.area,
        city=a.city, address=address(a), map_link=a.map_link, contact_no=a.contact_no, contract_no=a.contract_no,
        tenancy_start=a.tenancy_start, tenancy_end=a.tenancy_end, tenancy_days_left=left, tenancy_level=level,
        notes=a.notes, landlord=a.landlord, in_charge=a.in_charge, in_charge_phone=a.in_charge_phone,
        rooms=[
            S.RoomOut(
                id=r.id, room_no=r.room_no, beds=r.beds, occupants=count[r.id], in_charge=r.in_charge,
                in_charge_phone=r.in_charge_phone, label=r.label, notes=r.notes, count_beds=r.count_beds,
            )  # fmt: skip
            for r in sorted(a.rooms, key=_room_order)
        ],
        beds=sum(b for b in beds if b) if beds and all(beds) else None, place_beds=a.beds,
        occupants=occupants, closed_on=a.closed_on, closed_note=a.closed_note, moved_to_id=a.moved_to_id,
    )  # fmt: skip


def load(db: Session, data: list[dict[str, Any]]) -> dict[str, Any]:
    """Loads the accommodation sheets (import/build_accommodation.py, S 2026-12-14). Safe to run again: places and
    rooms are matched by name / room number, each listed person is moved to the listed place and room, and the
    names of people not in the app are replaced place by place. A code that is not an active employee or an open
    visit visa is kept as a name, with the code in its note."""
    from sqlalchemy import delete, select

    from app.services import tenancy_files

    done: dict[str, Any] = {"places": 0, "people": 0, "others": 0, "removed": 0, "not_found": [], "closed": []}
    moved_to: dict[str, str] = {}  # closed place -> where its people went
    for x in data:
        a = db.scalar(select(Accommodation).where(Accommodation.name == x["name"]))
        if a is None:
            a = Accommodation(kind=x["kind"], name=x["name"])
            db.add(a)
            done["places"] += 1
        a.kind = x["kind"]
        if x.get("tenancy_end") and a.id is not None and not tenancy_files.has_contract(db, a.id):
            a.tenancy_end = date.fromisoformat(x["tenancy_end"])  # once a contract is uploaded, Renew changes it
        elif x.get("tenancy_end") and a.id is None:
            a.tenancy_end = date.fromisoformat(x["tenancy_end"])
        for k in ("building", "flat_no", "street", "area", "city", "landlord", "in_charge", "in_charge_phone"):
            if x.get(k) and not getattr(a, k):
                setattr(a, k, x[k])
        if x.get("notes") and not a.notes:
            a.notes = x["notes"]
        if x.get("closed") and a.closed_on is None:
            a.closed_on = date.fromisoformat(x["closed"]["on"])
            a.closed_note = x["closed"].get("note", "")
            moved_to[a.name] = x["closed"].get("moved_to", "")
        db.flush()
        rooms = {r.room_no: r for r in a.rooms}
        for r in x.get("rooms", []):
            if r["room_no"] not in rooms:
                room = AccommodationRoom(accommodation_id=a.id, room_no=r["room_no"], beds=r.get("beds") or None)
                db.add(room)
                rooms[r["room_no"]] = room
            room = rooms[r["room_no"]]
            if "beds_set" in r:  # S gave the beds again (S, 2026-12-16): the file wins
                room.beds = r["beds_set"] or None
            elif room.beds is None:
                room.beds = r.get("beds") or None
            for k in ("label", "notes", "count_beds"):
                if k in r:
                    setattr(room, k, r[k])
            if "in_charge_set" in r:
                room.in_charge, room.in_charge_phone = r["in_charge_set"]
            elif r.get("in_charge") and not room.in_charge:
                room.in_charge, room.in_charge_phone = r["in_charge"], r.get("in_charge_phone", "")
        db.flush()

        def room_id(no: str, rooms: dict[str, AccommodationRoom] = rooms) -> int | None:
            return rooms[no].id if no and no in rooms else None

        db.execute(delete(AccommodationOther).where(AccommodationOther.accommodation_id == a.id))
        others = list(x.get("others", []))
        for code in x.get("remove", []):  # people the sheet no longer has here (S, 2026-12-16)
            code = code.upper()
            for row in (
                db.scalar(select(Employee).where(func.upper(Employee.emp_no) == code)),
                db.scalar(select(VisitVisa).where(func.upper(VisitVisa.code) == code)),
            ):
                if row is not None and row.accommodation_id == a.id:
                    row.accommodation_id, row.accommodation_room_id = None, None
                    done["removed"] += 1
        for pr in x.get("people", []):
            code = pr["code"].upper()
            e = db.scalar(select(Employee).where(func.upper(Employee.emp_no) == code, Employee.status == "active"))
            if e is not None:
                e.accommodation_id, e.accommodation_room_id = a.id, room_id(pr.get("room", ""))
                done["people"] += 1
                continue
            v = db.scalar(
                select(VisitVisa).where(func.upper(VisitVisa.code) == code, VisitVisa.stage.in_(VISIT_ACTIVE))
            )
            if v is not None:
                v.accommodation_id, v.accommodation_room_id = a.id, room_id(pr.get("room", ""))
                done["people"] += 1
                continue
            done["not_found"].append(code)
            others.append(
                {"name": pr.get("name") or code, "room": pr.get("room", ""), "note": f"{code}, not in the app"}
            )
        for o in others:
            db.add(AccommodationOther(accommodation_id=a.id, room_id=room_id(o.get("room", "")), name=o["name"],
                                      note=o.get("note", "")))  # fmt: skip
            done["others"] += 1
        db.flush()
    for name, target in moved_to.items():
        a = db.scalar(select(Accommodation).where(Accommodation.name == name))
        to = db.scalar(select(Accommodation).where(Accommodation.name == target)) if target else None
        if a is not None:
            a.moved_to_id = to.id if to else None
            done["closed"].append(name)
    db.flush()
    return done
