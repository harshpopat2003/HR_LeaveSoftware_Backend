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
