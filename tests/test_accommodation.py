"""Accommodation (S, 2026-12-11): company accommodation with rooms, outside accommodation with a tenancy contract
(days left worked out on the server), and where each employee lives."""

from datetime import timedelta

from fastapi.testclient import TestClient

from app.clock import today

API = "/api/v1"


def test_company_accommodation_rooms_and_employees(client: TestClient, as_hr, as_manager, emp) -> None:
    body = {"kind": "company", "name": "Sajja camp", "area": "Sajja", "city": "Sharjah"}
    assert client.post(f"{API}/accommodations", json=body, headers=as_manager).status_code == 403  # view only
    r = client.post(f"{API}/accommodations", json=body, headers=as_hr)
    assert r.status_code == 201, r.text
    acc = r.json()
    assert acc["address"] == "Sajja, Sharjah" and acc["tenancyLevel"] == "none" and acc["rooms"] == []
    acc = client.post(f"{API}/accommodations/{acc['id']}/rooms", json={"roomNo": "12"}, headers=as_hr).json()
    acc = client.post(f"{API}/accommodations/{acc['id']}/rooms", json={"roomNo": "14", "beds": 6}, headers=as_hr).json()
    assert (
        client.post(f"{API}/accommodations/{acc['id']}/rooms", json={"roomNo": "12"}, headers=as_hr).status_code == 409
    )
    room12 = next(x for x in acc["rooms"] if x["roomNo"] == "12")
    assert acc["beds"] is None  # room 12's beds not given yet
    # place an employee from the employee form: the room is enough
    e = emp("SPW004")
    r = client.patch(f"{API}/employees/{e.id}", json={"accommodationRoomId": room12["id"]}, headers=as_hr)
    assert r.status_code == 200, r.text
    a = r.json()["accommodation"]
    assert a["id"] == acc["id"] and a["roomNo"] == "12" and a["kind"] == "company"
    got = client.get(f"{API}/accommodations/{acc['id']}", headers=as_manager).json()
    assert [o["empNo"] for o in got["occupants"]] == ["SPW004"] and got["rooms"][0]["occupants"] == 1
    # a room of another accommodation is refused
    other = client.post(f"{API}/accommodations", json={"kind": "company", "name": "Other"}, headers=as_hr).json()
    bad = {"accommodationId": other["id"], "accommodationRoomId": room12["id"]}
    assert client.patch(f"{API}/employees/{e.id}", json=bad, headers=as_hr).status_code == 422
    # cannot remove a room or place with people in it
    assert client.delete(f"{API}/accommodation-rooms/{room12['id']}", headers=as_hr).status_code == 409
    assert client.delete(f"{API}/accommodations/{acc['id']}", headers=as_hr).status_code == 409
    # moving to another place drops the old room
    r = client.patch(f"{API}/employees/{e.id}", json={"accommodationId": other["id"]}, headers=as_hr)
    assert r.json()["accommodation"]["id"] == other["id"] and r.json()["accommodation"]["roomId"] is None
    assert client.delete(f"{API}/accommodation-rooms/{room12['id']}", headers=as_hr).status_code == 200
    r = client.patch(f"{API}/accommodation-rooms/{acc['rooms'][1]['id']}", json={"beds": 4}, headers=as_hr)
    assert r.json()["beds"] == 4


def test_outside_accommodation_tenancy(client: TestClient, as_hr, emp) -> None:
    end = today() + timedelta(days=30)
    body = {
        "kind": "outside", "name": "Al Nahda flat", "building": "Al Noor Tower", "flatNo": "1204", "street": "Street 5",
        "area": "Al Nahda", "city": "Dubai", "contactNo": "+971 50 000 0000", "contractNo": "T-1",
        "tenancyStart": str(end - timedelta(days=365)), "tenancyEnd": str(end),
    }  # fmt: skip
    acc = client.post(f"{API}/accommodations", json=body, headers=as_hr).json()
    assert acc["address"] == "Flat 1204, Al Noor Tower, Street 5, Al Nahda, Dubai"
    assert acc["tenancyDaysLeft"] == 30 and acc["tenancyLevel"] == "soon"
    r = client.patch(
        f"{API}/accommodations/{acc['id']}", json={"tenancyEnd": str(today() - timedelta(days=1))}, headers=as_hr
    )
    assert r.json()["tenancyLevel"] == "expired" and r.json()["tenancyDaysLeft"] == -1
    r = client.patch(
        f"{API}/accommodations/{acc['id']}", json={"tenancyEnd": str(today() + timedelta(days=200))}, headers=as_hr
    )
    assert r.json()["tenancyLevel"] == "ok"
    e = emp("SPE156")
    r = client.patch(f"{API}/employees/{e.id}", json={"accommodationId": acc["id"]}, headers=as_hr)
    assert (
        r.json()["accommodation"]["contactNo"] == "+971 50 000 0000"
        and r.json()["accommodation"]["tenancyDaysLeft"] == 200
    )
    # clearing
    r = client.patch(f"{API}/employees/{e.id}", json={"accommodationId": None}, headers=as_hr)
    assert r.json()["accommodation"] is None


def test_visit_visa_people_and_names_not_in_the_app(client: TestClient, as_hr, db) -> None:
    """S, 2026-12-14: visit visa people and people not in the app live in rooms too, count in the numbers, and a
    visit visa person's place moves to the employee when converted."""
    from tests.conftest import company_id
    from tests.test_visas import to_evisa

    acc = client.post(f"{API}/accommodations", json={"kind": "company", "name": "Acc 100"}, headers=as_hr).json()
    acc = client.post(f"{API}/accommodations/{acc['id']}/rooms", json={"roomNo": "3", "beds": 6}, headers=as_hr).json()
    room = acc["rooms"][0]["id"]
    body = {"fullName": "Rajesh Natarajan", "code": "SPV187", "accommodationRoomId": room, "division": "PLASTIC"}
    v = client.post(f"{API}/visit-visas", json=body, headers=as_hr)
    assert v.status_code == 201, v.text
    assert v.json()["accommodationId"] == acc["id"] and v.json()["place"]["roomNo"] == "3"
    r = client.post(f"{API}/accommodations/{acc['id']}/others", json={"name": "Pramid", "roomId": room}, headers=as_hr)
    assert r.status_code == 201, r.text
    got = r.json()
    assert [(o["kind"], o["name"]) for o in got["occupants"]] == [
        ("visit_visa", "Rajesh Natarajan"),
        ("other", "Pramid"),
    ]
    assert got["rooms"][0]["occupants"] == 2
    assert client.delete(f"{API}/accommodation-rooms/{room}", headers=as_hr).status_code == 409
    # an outside flat kept without rooms has its own beds
    flat = client.post(f"{API}/accommodations", json={"kind": "outside", "name": "Flat 63", "beds": 7}, headers=as_hr)
    assert flat.json()["beds"] == 7 and flat.json()["placeBeds"] == 7
    # converting the visit visa moves the place to the employee
    cid = company_id(db, "SPL")
    dept = client.get(f"{API}/departments", params={"company_id": cid}, headers=as_hr).json()[0]
    emp = {"companyId": cid, "departmentId": dept["id"], "empNo": "SPW300", "firstName": "Rajesh",
           "lastName": "Natarajan", "category": "B", "joiningDate": "2026-11-12"}  # fmt: skip
    to_evisa(client, as_hr, db, v.json()["id"])
    e = client.post(f"{API}/visit-visas/{v.json()['id']}/convert", json=emp, headers=as_hr)
    assert e.status_code == 201, e.text
    assert e.json()["accommodation"]["roomNo"] == "3"
    got = client.get(f"{API}/accommodations/{acc['id']}", headers=as_hr).json()
    assert sorted(o["kind"] for o in got["occupants"]) == ["employee", "other"]
    other = next(o for o in got["occupants"] if o["kind"] == "other")
    assert (
        client.delete(f"{API}/accommodation-others/{other['id']}", headers=as_hr).json()["rooms"][0]["occupants"] == 1
    )


def test_load_accommodation_sheet(db, emp) -> None:
    from app.services import accommodation as svc

    emp("SPW004")
    data = [{"kind": "company", "name": "Accommodation 100", "city": "Sharjah", "notes": "Room 3: Hetti",
             "rooms": [{"room_no": "3", "beds": 6}],
             "people": [{"code": "SPW004", "room": "3"}, {"code": "SPV999", "room": "3", "name": "Amit Kumar"}],
             "others": [{"name": "Hitesh", "room": "3"}]}]  # fmt: skip
    first = svc.load(db, data)
    assert first == {"places": 1, "people": 1, "others": 2, "removed": 0, "not_found": ["SPV999"], "closed": []}
    again = svc.load(db, data)  # safe to run again: names replaced, nothing doubled
    assert again["places"] == 0 and again["others"] == 2


def test_close_place_moves_everyone(client: TestClient, as_hr, as_manager, emp) -> None:
    """S, 2026-12-15: Flat 310 is given back; everyone moves to Flat 201. The closed flat is kept as history and
    leaves the lists, the renewal reminders and the place choices."""
    end = str(today() + timedelta(days=20))
    old = client.post(f"{API}/accommodations", json={"kind": "company", "name": "Flat 310", "tenancyEnd": end},
                      headers=as_hr).json()  # fmt: skip
    new = client.post(f"{API}/accommodations", json={"kind": "company", "name": "Flat 201"}, headers=as_hr).json()
    e = emp("SPW004")
    client.patch(f"{API}/employees/{e.id}", json={"accommodationId": old["id"]}, headers=as_hr)
    client.post(f"{API}/accommodations/{old['id']}/others", json={"name": "Siva"}, headers=as_hr)
    url = f"{API}/accommodations/{old['id']}/close"
    assert client.post(url, json={"moveToId": new["id"]}, headers=as_manager).status_code == 403
    assert client.post(url, json={}, headers=as_hr).status_code == 422  # people live here: say where they go
    assert client.post(url, json={"moveToId": old["id"]}, headers=as_hr).status_code == 422
    r = client.post(url, json={"moveToId": new["id"], "note": "Flat given back"}, headers=as_hr)
    assert r.status_code == 200, r.text
    closed = r.json()
    assert closed["closedOn"] == str(today()) and closed["movedToName"] == "Flat 201" and closed["occupants"] == []
    assert closed["tenancyLevel"] == "none"  # nothing to renew
    got = client.get(f"{API}/accommodations/{new['id']}", headers=as_hr).json()
    assert sorted(o["name"] for o in got["occupants"]) == sorted(["Siva", e.full_name])
    # left out of the normal list, kept in the history
    assert old["id"] not in [a["id"] for a in client.get(f"{API}/accommodations", headers=as_hr).json()]
    full = client.get(f"{API}/accommodations", params={"include_closed": True}, headers=as_hr).json()
    assert old["id"] in [a["id"] for a in full]
    # nobody can be placed in a closed place
    r = client.patch(f"{API}/employees/{e.id}", json={"accommodationId": old["id"]}, headers=as_hr)
    assert r.status_code == 422
    assert client.post(url, json={"moveToId": new["id"]}, headers=as_hr).status_code == 409
    r = client.post(f"{API}/accommodations/{old['id']}/reopen", headers=as_hr)
    assert r.status_code == 200 and r.json()["closedOn"] is None


def test_place_people_and_move_between_rooms(client: TestClient, as_hr, as_manager, emp) -> None:
    """S, 2026-12-15: "+" on a room adds an employee or a plain name (GAMA staff); names are dragged between rooms."""
    acc = client.post(f"{API}/accommodations", json={"kind": "company", "name": "Acc 100"}, headers=as_hr).json()
    acc = client.post(f"{API}/accommodations/{acc['id']}/rooms", json={"roomNo": "3", "beds": 1}, headers=as_hr).json()
    acc = client.post(f"{API}/accommodations/{acc['id']}/rooms", json={"roomNo": "4", "beds": 4}, headers=as_hr).json()
    r3, r4 = (x["id"] for x in acc["rooms"])
    e = emp("SPW004")
    url = f"{API}/accommodations/{acc['id']}/place"
    body = {"kind": "employee", "id": e.id, "roomId": r3}
    assert client.post(url, json=body, headers=as_manager).status_code == 403
    got = client.post(url, json=body, headers=as_hr)
    assert got.status_code == 200, got.text
    assert [(o["empNo"], o["roomNo"]) for o in got.json()["occupants"]] == [("SPW004", "3")]
    name = {"name": "Ramesh", "roomId": r3, "note": "GAMA"}
    gama = client.post(f"{API}/accommodations/{acc['id']}/others", json=name, headers=as_hr).json()
    other = next(o for o in gama["occupants"] if o["kind"] == "other")
    assert gama["rooms"][0]["occupants"] == 2  # room 3 is over (1 bed)
    # drag both to room 4
    client.post(url, json={"kind": "other", "id": other["id"], "roomId": r4}, headers=as_hr)
    got = client.post(url, json={"kind": "employee", "id": e.id, "roomId": r4}, headers=as_hr).json()
    assert [x["occupants"] for x in got["rooms"]] == [0, 2]
    # a room of another place is refused
    flat = client.post(f"{API}/accommodations", json={"kind": "company", "name": "Flat 63"}, headers=as_hr).json()
    bad = client.post(f"{API}/accommodations/{flat['id']}/place", json={"kind": "employee", "id": e.id, "roomId": r4},
                      headers=as_hr)  # fmt: skip
    assert bad.status_code == 422


def test_remove_person_from_place(client: TestClient, as_hr, as_manager, emp) -> None:
    """S, 2026-12-16: "Remove" next to a name takes an employee out of the place; a plain name is deleted."""
    acc = client.post(f"{API}/accommodations", json={"kind": "company", "name": "Flat 401"}, headers=as_hr).json()
    e = emp("SPW004")
    client.post(f"{API}/accommodations/{acc['id']}/place", json={"kind": "employee", "id": e.id}, headers=as_hr)
    acc = client.post(f"{API}/accommodations/{acc['id']}/others", json={"name": "Taksin"}, headers=as_hr).json()
    other = next(o for o in acc["occupants"] if o["kind"] == "other")
    url = f"{API}/accommodations/{acc['id']}/remove"
    assert client.post(url, json={"kind": "employee", "id": e.id}, headers=as_manager).status_code == 403
    got = client.post(url, json={"kind": "employee", "id": e.id}, headers=as_hr)
    assert got.status_code == 200, got.text
    assert [o["name"] for o in got.json()["occupants"]] == ["Taksin"]
    assert client.post(url, json={"kind": "employee", "id": e.id}, headers=as_hr).status_code == 409
    got = client.post(url, json={"kind": "other", "id": other["id"]}, headers=as_hr).json()
    assert got["occupants"] == []


def test_room_name_note_and_uncounted_beds(client: TestClient, as_hr) -> None:
    """S, 2026-12-16: room 8 is the kitchen; GAMA rooms' beds are not counted in the place's beds."""
    acc = client.post(f"{API}/accommodations", json={"kind": "company", "name": "Acc 100"}, headers=as_hr).json()
    body = {"roomNo": "7", "beds": 5, "notes": "Sasidharan Gopalan has a single bed."}
    acc = client.post(f"{API}/accommodations/{acc['id']}/rooms", json=body, headers=as_hr).json()
    gama = {"roomNo": "20", "beds": 6, "countBeds": False}
    acc = client.post(f"{API}/accommodations/{acc['id']}/rooms", json=gama, headers=as_hr).json()
    assert acc["beds"] == 5  # room 20 is not counted
    r20 = acc["rooms"][1]
    got = client.patch(f"{API}/accommodation-rooms/{r20['id']}", json={"label": "GAMA room"}, headers=as_hr).json()
    assert [(r["roomNo"], r["label"], r["countBeds"], r["notes"]) for r in got["rooms"]] == [
        ("7", "", True, "Sasidharan Gopalan has a single bed."),
        ("20", "GAMA room", False, ""),
    ]
