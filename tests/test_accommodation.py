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

    acc = client.post(f"{API}/accommodations", json={"kind": "company", "name": "Acc 100"}, headers=as_hr).json()
    acc = client.post(f"{API}/accommodations/{acc['id']}/rooms", json={"roomNo": "3", "beds": 6}, headers=as_hr).json()
    room = acc["rooms"][0]["id"]
    body = {"fullName": "Rajesh Natarajan", "code": "SPV187", "accommodationRoomId": room}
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
    assert first == {"places": 1, "people": 1, "others": 2, "not_found": ["SPV999"]}
    again = svc.load(db, data)  # safe to run again: names replaced, nothing doubled
    assert again["places"] == 0 and again["others"] == 2
