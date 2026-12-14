"""Accommodation (S, 2026-12-11): shaping rows for the API. Days left on a tenancy are worked out here, on the
server, with rules.leave_rules.tenancy_status."""

from datetime import date

from sqlalchemy.orm import object_session

from app import schemas as S
from app.models import Accommodation, AccommodationRoom, Employee
from app.rules import leave_rules as R


def address(a: Accommodation) -> str:
    flat = (
        f"Flat {a.flat_no}" if a.flat_no and not a.flat_no.lower().startswith(("flat", "villa", "room")) else a.flat_no
    )
    return ", ".join(x for x in (flat, a.building, a.street, a.area, a.city) if x)


def brief(e: Employee, today: date) -> S.AccommodationBrief | None:
    a = e.accommodation
    if a is None:
        return None
    room: AccommodationRoom | None = e.accommodation_room
    left, level = R.tenancy_status(a.tenancy_end, today)
    contract = None
    db = object_session(e)
    if a.kind == "outside" and db is not None:
        from app.services import tenancy_files

        contract = tenancy_files.by_place(db, [a.id])[a.id][0]
    return S.AccommodationBrief(
        id=a.id, kind=a.kind, name=a.name, room_id=room.id if room else None, room_no=room.room_no if room else "",
        address=address(a), map_link=a.map_link, contact_no=a.contact_no, tenancy_end=a.tenancy_end,
        tenancy_days_left=left, tenancy_level=level, contract=contract,
    )  # fmt: skip


def out(a: Accommodation, people: list[Employee], today: date) -> S.AccommodationOut:
    left, level = R.tenancy_status(a.tenancy_end, today)
    rooms = {r.id: r for r in a.rooms}
    count = {r.id: 0 for r in a.rooms}
    for e in people:
        if e.accommodation_room_id in count:
            count[e.accommodation_room_id] += 1
    beds = [r.beds for r in a.rooms]
    return S.AccommodationOut(
        id=a.id, kind=a.kind, name=a.name, building=a.building, flat_no=a.flat_no, street=a.street, area=a.area,
        city=a.city, address=address(a), map_link=a.map_link, contact_no=a.contact_no, contract_no=a.contract_no,
        tenancy_start=a.tenancy_start, tenancy_end=a.tenancy_end, tenancy_days_left=left, tenancy_level=level,
        notes=a.notes,
        rooms=[S.RoomOut(id=r.id, room_no=r.room_no, beds=r.beds, occupants=count[r.id]) for r in a.rooms],
        beds=sum(b for b in beds if b) if beds and all(beds) else None,
        occupants=[
            S.OccupantOut(
                id=e.id, ref=e.ref, emp_no=e.emp_no, name=e.full_name, room_id=e.accommodation_room_id,
                room_no=rooms[e.accommodation_room_id].room_no if e.accommodation_room_id in rooms else "",
            )
            for e in sorted(people, key=lambda x: x.emp_no)
        ],
    )  # fmt: skip
