"""S, 2026-12-16: visit visa people can hold assets. Cancelling their visa first needs a hand-back for each
asset; the visa waits for the approvals, then moves to cancelled visas on its own."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models import AssetCategory, VisitVisa
from tests.conftest import company_id
from tests.test_visas import to_evisa

API = "/api/v1"
V = f"{API}/visit-visas"
NEW = {"fullName": "Ajo George Mani", "visaExpiryDate": "2027-01-10", "division": "PLASTIC"}


@pytest.fixture(autouse=True)
def no_photos(db: Session) -> None:
    db.execute(update(AssetCategory).values(photo_slots=[]))
    db.flush()


def _setup(client: TestClient, h: dict[str, str]) -> tuple[dict, dict]:
    v = client.post(V, json=NEW, headers=h).json()
    cats = client.get(f"{API}/asset-categories", headers=h).json()
    lap = next(c for c in cats if c["name"] == "Laptop")
    a = client.post(f"{API}/assets", json={"categoryId": lap["id"], "code": "LAP-009"}, headers=h).json()
    r = client.post(f"{API}/assets/{a['id']}/give", json={"visitVisaId": v["id"]}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["employee"] == {"id": v["id"], "ref": v["ref"], "empNo": v["code"], "name": "Ajo George Mani",
                                    "kind": "visit_visa"}  # fmt: skip
    return v, r.json()


def test_cancel_waits_for_asset_return(client: TestClient, as_hr, as_manager, db: Session) -> None:
    v, a = _setup(client, as_hr)
    assert client.get(f"{V}/{v['id']}", headers=as_hr).json()["assetsHeld"] == 1
    held = client.get(f"{API}/assets", params={"visit_visa_id": v["id"]}, headers=as_hr).json()
    assert [x["code"] for x in held] == ["LAP-009"]
    # no hand-back asked yet: refused, and the asset is named
    r = client.post(f"{V}/{v['id']}/cancel", json={"comments": "Not joining"}, headers=as_hr)
    assert r.status_code == 409 and "LAP-009" in r.text
    req = client.post(f"{API}/assets/{a['id']}/requests", json={"kind": "returned"}, headers=as_hr).json()
    assert req["fromEmployee"]["kind"] == "visit_visa"
    r = client.post(f"{V}/{v['id']}/cancel", json={"comments": "Not joining"}, headers=as_hr)
    assert r.status_code == 201 and r.json() == {"cancelled": None, "waiting": True}
    out = client.get(f"{V}/{v['id']}", headers=as_hr).json()
    assert out["stage"] == "open" and out["cancelWaiting"]["comments"] == "Not joining"
    # cannot be made an employee or cancelled again while waiting
    assert client.post(f"{V}/{v['id']}/cancel", json={}, headers=as_hr).status_code == 409
    # the manager approves the hand-back: the visa moves to cancelled visas
    assert client.post(f"{API}/asset-requests/{req['id']}/approve", json={}, headers=as_manager).status_code == 200
    row = db.get(VisitVisa, v["id"])
    db.refresh(row)
    assert row.stage == "cancelled" and row.cancel_waiting is None
    c = client.get(f"{API}/cancellations", params={"q": "ajo"}, headers=as_hr).json()
    assert [x["comments"] for x in c] == ["Not joining"]
    assert client.get(f"{API}/assets/{a['id']}", headers=as_hr).json()["status"] == "free"


def test_stop_waiting_and_assets_move_on_convert(client: TestClient, as_hr, db: Session) -> None:
    v, a = _setup(client, as_hr)
    client.post(f"{API}/assets/{a['id']}/requests", json={"kind": "returned"}, headers=as_hr)
    client.post(f"{V}/{v['id']}/cancel", json={}, headers=as_hr)
    r = client.post(f"{V}/{v['id']}/cancel/stop", headers=as_hr)
    assert r.status_code == 200 and r.json()["cancelWaiting"] is None
    # made an employee: the laptop and its waiting hand-back go with them
    cid = company_id(db, "SPL")
    dept = client.get(f"{API}/departments", params={"company_id": cid}, headers=as_hr).json()[0]
    emp = {"companyId": cid, "departmentId": dept["id"], "empNo": "SPW300", "firstName": "Ajo", "lastName": "Mani",
           "category": "B", "joiningDate": "2026-12-01"}  # fmt: skip
    to_evisa(client, as_hr, db, v["id"])
    r = client.post(f"{V}/{v['id']}/convert", json=emp, headers=as_hr)
    assert r.status_code == 201, r.text
    got = client.get(f"{API}/assets/{a['id']}", headers=as_hr).json()
    assert got["employee"]["empNo"] == "SPW300" and got["employee"]["kind"] == "employee"
    assert got["pending"]["fromEmployee"]["empNo"] == "SPW300"
