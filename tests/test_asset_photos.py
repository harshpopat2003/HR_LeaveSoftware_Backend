"""Asset photos at each hand-over and documents on the asset (S, 2026-12-12)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import clock
from app.api import files as files_api
from app.models import User
from app.seed import seed_employee_login
from app.services import asset_files, avatars
from app.services.storage import LocalStorage

API = "/api/v1"
JPG = b"\xff\xd8\xff\xe0" + b"z" * 200
PDF = b"%PDF-1.7\n" + b"x" * 100
GOOD = "Good, working"
LAPTOP = ["front", "back", "opened"]


@pytest.fixture(autouse=True)
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LocalStorage]:
    st = LocalStorage(str(tmp_path))
    for mod in (asset_files, files_api, avatars):
        monkeypatch.setattr(mod, "get_storage", lambda: st)
    yield st


def _cat(client: TestClient, h: dict[str, str], name: str) -> dict:
    return next(c for c in client.get(f"{API}/asset-categories", headers=h).json() if c["name"] == name)


def photo(
    client: TestClient,
    h: dict[str, str],
    asset_id: int,
    slot: str,
    kind: str = "photo",
    data: bytes = JPG,
    **extra: object,
) -> int:
    ct = "image/jpeg" if data is JPG else "application/pdf"
    r = client.post(
        f"{API}/assets/{asset_id}/files",
        json={"kind": kind, "slot": slot, "contentType": ct, "size": len(data), "fileName": f"{slot}.jpg", **extra},
        headers=h,
    )
    assert r.status_code == 201, r.text
    s = r.json()
    assert client.put(s["upload"]["url"], content=data, headers=s["upload"]["headers"]).status_code == 204
    r = client.post(f"{API}/asset-files/{s['file']['id']}/finish", headers=h)
    assert r.status_code == 200, r.text
    return int(s["file"]["id"])


def _new(client: TestClient, h: dict[str, str], cat: str, code: str) -> dict:
    c = _cat(client, h, cat)
    r = client.post(
        f"{API}/assets",
        json={
            "categoryId": c["id"],
            "code": code,
            "name": code,
            "details": {"plateNumber": "DXB 1", "phoneNumber": "0501234567"},
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_slots_per_category(client: TestClient, as_hr) -> None:  # type: ignore[no-untyped-def]
    car, lap, kbm = (_cat(client, as_hr, n) for n in ("Car", "Laptop", "Keyboard and mouse"))
    assert [s["label"] for s in car["photoSlots"]] == [
        "Interior: front", "Interior: back seat", "Exterior: front", "Exterior: back",
        "Exterior: left side", "Exterior: right side",
    ]  # fmt: skip
    assert [s["label"] for s in car["docSlots"]] == ["Mulkiya", "Insurance"]
    assert [s["label"] for s in lap["photoSlots"]] == ["Front (closed)", "Back", "Opened"] and kbm["photoSlots"] == []
    assert car["extraPhotos"] == 6 and lap["extraPhotos"] == 6 and kbm["extraPhotos"] == 0


def test_give_and_hand_back_need_photos(client: TestClient, as_hr, as_manager, emp, storage) -> None:  # type: ignore[no-untyped-def]
    e = emp("SPE156")
    car = _new(client, as_hr, "Car", "CAR-9-1")
    lap = _cat(client, as_hr, "Laptop")
    body = {"categoryId": lap["id"], "code": "LAP-77", "employeeId": e.id}
    assert client.post(f"{API}/assets", json=body, headers=as_hr).status_code == 422  # give it with photos instead
    r = client.post(f"{API}/assets/{car['id']}/give", json={"employeeId": e.id}, headers=as_hr)
    assert r.status_code == 422 and r.json()["error"]["details"]["field"] == "condition"
    r = client.post(f"{API}/assets/{car['id']}/give", json={"employeeId": e.id, "condition": GOOD}, headers=as_hr)
    assert r.status_code == 422 and "Interior: front" in r.json()["error"]["message"]
    slots = ["interior_front", "interior_back", "exterior_front", "exterior_back", "exterior_left", "exterior_right"]
    ids = [photo(client, as_hr, car["id"], s) for s in slots]
    r = client.post(
        f"{API}/assets/{car['id']}/give",
        json={"employeeId": e.id, "photoIds": ids[:5], "condition": GOOD},
        headers=as_hr,
    )
    assert r.status_code == 422 and "Exterior: right side" in r.json()["error"]["message"]
    r = client.post(
        f"{API}/assets/{car['id']}/give", json={"employeeId": e.id, "photoIds": ids, "condition": GOOD}, headers=as_hr
    )
    assert r.status_code == 200, r.text
    hist = client.get(f"{API}/assets/{car['id']}/history", headers=as_hr).json()
    given = next(m for m in hist if m["kind"] == "assigned")
    assert len(given["photos"]) == 6 and given["photos"][5]["slotLabel"] == "Exterior: right side"
    assert client.get(given["photos"][0]["url"]).content == JPG
    assert next(storage.root.glob("assets/CAR-9-1/*"))  # stored under the asset ID
    # a photo cannot be used twice
    req = {"kind": "returned", "photoIds": ids, "condition": GOOD}
    assert client.post(f"{API}/assets/{car['id']}/requests", json=req, headers=as_hr).status_code == 422
    new = [photo(client, as_hr, car["id"], s) for s in slots]
    r = client.post(f"{API}/assets/{car['id']}/requests", json=req | {"photoIds": new}, headers=as_hr)
    assert r.status_code == 201, r.text
    pending = client.get(f"{API}/asset-requests", headers=as_manager).json()
    assert len(next(m for m in pending if m["id"] == r.json()["id"])["photos"]) == 6
    # a slot the category does not have
    bad = {"kind": "photo", "slot": "roof", "contentType": "image/jpeg", "size": 10}
    assert client.post(f"{API}/assets/{car['id']}/files", json=bad, headers=as_hr).status_code == 422


def test_car_documents_renewed_with_date_and_scan(
    client: TestClient, as_hr, as_manager, db: Session, emp, headers_for
) -> None:  # type: ignore[no-untyped-def]
    """S: a renewed Mulkiya or insurance needs the new date (entered by the manager or a role given the access)
    and the new scan; the date goes onto the car so the expiry warning follows it."""
    car = _new(client, as_hr, "Car", "CAR-9-2")
    r = client.post(
        f"{API}/assets/{car['id']}/files",
        json={"kind": "document", "slot": "mulkiya", "contentType": "application/pdf", "size": 10},
        headers=as_manager,
    )
    assert r.status_code == 422 and r.json()["error"]["details"]["field"] == "expiryDate"
    photo(client, as_manager, car["id"], "mulkiya", "document", PDF, expiryDate="2027-03-01", docNumber="M-1")
    r = client.post(
        f"{API}/assets/{car['id']}/files",
        json={"kind": "document", "slot": "mulkiya", "contentType": "application/pdf", "size": 10,
              "expiryDate": "2027-02-01"},
        headers=as_manager,
    )  # fmt: skip
    assert r.status_code == 422 and "later than the current one" in r.json()["error"]["message"]
    second = photo(client, as_manager, car["id"], "mulkiya", "document", PDF, expiryDate="2028-03-01")
    asset = client.get(f"{API}/assets/{car['id']}", headers=as_hr).json()
    assert asset["details"]["mulkiyaExpiry"] == "2028-03-01" and asset["details"]["mulkiyaNumber"] == "M-1"
    docs = client.get(f"{API}/assets/{car['id']}/documents", headers=as_manager).json()
    m = next(d for d in docs if d["key"] == "mulkiya")
    assert m["current"]["id"] == second and len(m["older"]) == 1 and m["expiry"] == "2028-03-01" and m["canRenew"]
    assert next(d for d in docs if d["key"] == "insurance")["current"] is None
    # the date cannot be changed by editing the car, only by renewing with the scan
    r = client.patch(
        f"{API}/assets/{car['id']}", json={"details": asset["details"] | {"mulkiyaExpiry": "2030-01-01"}}, headers=as_hr
    )
    assert r.status_code == 422 and "Renew or update the Mulkiya" in r.json()["error"]["message"]
    # S, 2026-12-14: update = a corrected copy that keeps the dates, or the details corrected without a file
    third = photo(client, as_manager, car["id"], "mulkiya", "document", PDF, mode="replace", note="clearer scan")
    docs = client.get(f"{API}/assets/{car['id']}/documents", headers=as_manager).json()
    m = next(d for d in docs if d["key"] == "mulkiya")
    assert m["current"]["id"] == third and m["current"]["expiryDate"] == "2028-03-01"
    assert m["current"]["note"] == "clearer scan" and len(m["older"]) == 2
    r = client.patch(
        f"{API}/asset-files/{third}", json={"expiryDate": "2028-02-01", "note": "date was wrong"}, headers=as_manager
    )
    assert r.status_code == 200 and r.json()["expiryDate"] == "2028-02-01" and r.json()["note"] == "date was wrong"
    asset = client.get(f"{API}/assets/{car['id']}", headers=as_hr).json()
    assert asset["details"]["mulkiyaExpiry"] == "2028-02-01"
    assert client.patch(f"{API}/asset-files/{second}", json={"note": "x"}, headers=as_manager).status_code == 422
    # the first copy is uploaded with the date it has, even an earlier or past one
    photo(client, as_manager, car["id"], "insurance", "document", PDF, expiryDate="2026-01-01", note="old policy")
    # an employee login cannot renew
    emp("SPW004")
    seed_employee_login(db, "spw004", "Secret-123")
    db.flush()
    r = client.post(
        f"{API}/assets/{car['id']}/files",
        json={"kind": "document", "slot": "insurance", "contentType": "application/pdf", "size": 10,
              "expiryDate": "2029-01-01"},
        headers=headers_for("spw004"),
    )  # fmt: skip
    assert r.status_code == 404


def test_employee_hand_back_with_photo(client: TestClient, db: Session, as_hr, emp, headers_for) -> None:  # type: ignore[no-untyped-def]
    me, other = emp("SPW004"), emp("SPE156")
    seed_employee_login(db, "spw004", "Secret-123")
    db.flush()
    h = headers_for("spw004")
    mine, theirs = _new(client, as_hr, "Laptop", "LAP-81"), _new(client, as_hr, "Laptop", "LAP-82")
    for a, e in ((mine, me), (theirs, other)):
        ids = [photo(client, as_hr, a["id"], s) for s in LAPTOP]
        give = {"employeeId": e.id, "photoIds": ids, "condition": GOOD}
        assert client.post(f"{API}/assets/{a['id']}/give", json=give, headers=as_hr).status_code == 200
    bad = {"kind": "photo", "slot": "front", "contentType": "image/jpeg", "size": 10}
    assert client.post(f"{API}/assets/{theirs['id']}/files", json=bad, headers=h).status_code == 404
    opts = client.get(f"{API}/self/hand-back-options", headers=h).json()
    hb = {"onDate": clock.today().isoformat(), "reason": opts["reasons"][0], "condition": opts["conditions"][0]}
    r = client.post(f"{API}/self/assets/{mine['id']}/hand-back", json=hb, headers=h)
    assert r.status_code == 422 and "Front (closed)" in r.json()["error"]["message"]
    pids = [photo(client, h, mine["id"], s) for s in LAPTOP]
    r = client.post(f"{API}/self/assets/{mine['id']}/hand-back", json=hb | {"photoIds": pids}, headers=h)
    assert r.status_code == 201, r.text
    assert [x["id"] for x in r.json()["photos"]] == pids and r.json()["condition"] == GOOD


def test_more_photos_and_damage_photos(client: TestClient, as_hr, emp) -> None:  # type: ignore[no-untyped-def]
    """S: more photos may be added (up to the category's limit); damage photos are optional, but a damage
    condition needs at least one."""
    e = emp("SPE156")
    lap = _new(client, as_hr, "Laptop", "LAP-91")
    opts = client.get(f"{API}/asset-hand-over-options", headers=as_hr).json()
    assert opts["conditions"][0] == GOOD and opts["damageConditions"] == opts["conditions"][1:]
    assert opts["damageMax"] == 6
    base = [photo(client, as_hr, lap["id"], s) for s in LAPTOP]
    more = [photo(client, as_hr, lap["id"], "extra") for _ in range(7)]
    give = {"employeeId": e.id, "condition": opts["damageConditions"][0]}
    r = client.post(f"{API}/assets/{lap['id']}/give", json=give | {"photoIds": base + more}, headers=as_hr)
    assert r.status_code == 422 and "Up to 6 more photos" in r.json()["error"]["message"]
    r = client.post(f"{API}/assets/{lap['id']}/give", json=give | {"photoIds": base + more[:6]}, headers=as_hr)
    assert r.status_code == 422 and "photo of the damage" in r.json()["error"]["message"]
    dmg = [photo(client, as_hr, lap["id"], "damage") for _ in range(2)]
    r = client.post(f"{API}/assets/{lap['id']}/give", json=give | {"photoIds": base + more[:6] + dmg}, headers=as_hr)
    assert r.status_code == 200, r.text
    hist = client.get(f"{API}/assets/{lap['id']}/history", headers=as_hr).json()
    given = next(m for m in hist if m["kind"] == "assigned")
    assert len(given["photos"]) == 11 and given["condition"] == give["condition"]
    # a category without extra photos refuses them; the named slots "extra" and "damage" are kept
    sim = _new(client, as_hr, "SIM card", "SIM-91")
    x = {"kind": "photo", "slot": "extra", "contentType": "image/jpeg", "size": 10}
    assert client.post(f"{API}/assets/{sim['id']}/files", json=x, headers=as_hr).status_code == 422
    assert client.post(f"{API}/assets/{sim['id']}/files", json=x | {"slot": "damage"}, headers=as_hr).status_code == 201
    cat = _cat(client, as_hr, "SIM card")
    r = client.patch(
        f"{API}/asset-categories/{cat['id']}",
        json={"photoSlots": [{"key": "damage", "label": "Damage"}]},
        headers=as_hr,
    )
    assert r.status_code == 422


def test_employee_profile_picture_in_employee_folder(client: TestClient, db: Session, emp, headers_for) -> None:  # type: ignore[no-untyped-def]
    emp("SPW004")
    seed_employee_login(db, "spw004", "Secret-123")
    db.flush()
    h = headers_for("spw004")
    r = client.post(f"{API}/auth/me/avatar", json={"contentType": "image/jpeg", "size": len(JPG)}, headers=h).json()
    assert r["key"].startswith("employees/SPW004/profile-")
    client.put(r["upload"]["url"], content=JPG, headers=r["upload"]["headers"])
    assert client.post(f"{API}/auth/me/avatar/finish", json={"key": r["key"]}, headers=h).status_code == 200
    u = db.query(User).filter(User.username == "spw004").one()
    assert u.avatar_key == r["key"]
