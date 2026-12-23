import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import AssetCategory

API = "/api/v1"


@pytest.fixture(autouse=True)
def no_photos(db: Session) -> None:
    """These tests are about the hand-over flow; photos are tested in test_asset_photos.py."""
    db.execute(update(AssetCategory).values(photo_slots=[]))
    db.flush()


def _cat(client: TestClient, h: dict[str, str], name: str) -> dict:
    cats = client.get(f"{API}/asset-categories", headers=h).json()
    return next(c for c in cats if c["name"] == name)


def test_starting_categories_and_permissions(client: TestClient, as_hr, as_manager) -> None:
    cats = client.get(f"{API}/asset-categories", headers=as_hr).json()
    assert [c["name"] for c in cats] == [
        "Laptop", "Mobile", "Tablet", "Keyboard and mouse", "SIM card", "Car", "Number plate",
    ]  # fmt: skip
    car = _cat(client, as_hr, "Car")
    assert [f["label"] for f in car["fields"] if f["alert"]] == ["Mulkiya expiry", "Insurance expiry"]
    # managers see, approve and (S, 2026-12-23) add; a plain employee does not
    assert client.get(f"{API}/assets", headers=as_manager).status_code == 200
    body = {"categoryId": car["id"], "code": "CAR-001", "details": {"plateNumber": "DXB A 1"}}
    assert client.post(f"{API}/assets", json=body, headers=as_manager).status_code == 201


def test_add_give_transfer_return_with_approval(client: TestClient, as_hr, as_manager, emp) -> None:
    lap = _cat(client, as_hr, "Laptop")
    assert client.get(f"{API}/assets/next-code?category_id={lap['id']}", headers=as_hr).json()["code"] == "LAP-001"
    a1, a2 = emp("SPE156"), emp("SPW004")
    r = client.post(
        f"{API}/assets",
        json={
            "categoryId": lap["id"],
            "code": "LAP-001",
            "name": "Dell Latitude 5440",
            "details": {"specifications": "i5, 16 GB", "junk": "x"},
        },
        headers=as_hr,
    )
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["status"] == "free" and a["details"] == {"specifications": "i5, 16 GB"}
    assert (
        client.post(f"{API}/assets", json={"categoryId": lap["id"], "code": "lap-001"}, headers=as_hr).status_code
        == 409
    )

    r = client.post(f"{API}/assets/{a['id']}/give", json={"employeeId": a1.id}, headers=as_hr)
    assert r.json()["status"] == "assigned" and r.json()["employee"]["empNo"] == "SPE156"
    assert client.post(f"{API}/assets/{a['id']}/give", json={"employeeId": a2.id}, headers=as_hr).status_code == 409

    # transfer: waits for a manager
    r = client.post(
        f"{API}/assets/{a['id']}/requests", json={"kind": "transferred", "toEmployeeId": a2.id}, headers=as_hr
    )
    assert r.status_code == 201, r.text
    req = r.json()
    assert req["status"] == "pending"
    again = client.post(f"{API}/assets/{a['id']}/requests", json={"kind": "returned"}, headers=as_hr)
    assert again.status_code == 409
    got = client.get(f"{API}/assets/{a['id']}", headers=as_hr).json()
    assert got["employee"]["empNo"] == "SPE156" and got["pending"]["id"] == req["id"]
    assert client.post(f"{API}/asset-requests/{req['id']}/approve", json={}, headers=as_hr).status_code == 403
    r = client.post(f"{API}/asset-requests/{req['id']}/approve", json={"note": "Checked"}, headers=as_manager)
    assert r.json()["status"] == "approved" and r.json()["decidedBy"]
    assert client.get(f"{API}/assets/{a['id']}", headers=as_hr).json()["employee"]["empNo"] == "SPW004"

    # return, rejected, then approved
    req = client.post(f"{API}/assets/{a['id']}/requests", json={"kind": "returned"}, headers=as_hr).json()
    client.post(f"{API}/asset-requests/{req['id']}/reject", json={"note": "Still needed"}, headers=as_manager)
    assert client.get(f"{API}/assets/{a['id']}", headers=as_hr).json()["status"] == "assigned"
    req = client.post(f"{API}/assets/{a['id']}/requests", json={"kind": "returned"}, headers=as_hr).json()
    client.post(f"{API}/asset-requests/{req['id']}/approve", json={}, headers=as_manager)
    assert client.get(f"{API}/assets/{a['id']}", headers=as_hr).json()["status"] == "free"

    hist = client.get(f"{API}/assets/{a['id']}/history", headers=as_manager).json()
    assert [(m["kind"], m["status"]) for m in hist] == [
        ("returned", "approved"),
        ("returned", "rejected"),
        ("transferred", "approved"),
        ("assigned", "done"),
        ("added", "done"),
    ]
    # recent decisions for the Approvals page: latest first, with what happened (withdrawn included)
    w = client.post(f"{API}/assets/{a['id']}/give", json={"employeeId": a1.id}, headers=as_hr)
    assert w.status_code == 200, w.text
    req = client.post(f"{API}/assets/{a['id']}/requests", json={"kind": "returned"}, headers=as_hr).json()
    client.post(f"{API}/asset-requests/{req['id']}/cancel", json={}, headers=as_hr)
    done = client.get(f"{API}/asset-requests", params={"status": "decided", "limit": 4}, headers=as_manager).json()
    assert [x["outcome"] for x in done] == ["withdrawn", "approved", "rejected", "approved"]
    req = client.post(f"{API}/assets/{a['id']}/requests", json={"kind": "returned"}, headers=as_hr).json()
    client.post(f"{API}/asset-requests/{req['id']}/approve", json={}, headers=as_manager)
    r = client.post(f"{API}/assets/{a['id']}/retire", json={"note": "Broken screen"}, headers=as_hr)
    assert r.json()["status"] == "retired"


def test_fields_checked_and_custom_category(client: TestClient, as_hr) -> None:
    car = _cat(client, as_hr, "Car")
    bad = client.post(
        f"{API}/assets", json={"categoryId": car["id"], "code": "CAR-001", "details": {"year": "2020"}}, headers=as_hr
    )
    assert bad.status_code == 422  # plate number is required
    bad = client.post(
        f"{API}/assets",
        json={
            "categoryId": car["id"],
            "code": "CAR-001",
            "details": {"plateNumber": "A 1", "mulkiyaExpiry": "31/12/2026"},
        },
        headers=as_hr,
    )
    assert bad.status_code == 422
    body = {
        "name": "Printer",
        "code": "prn",
        "fields": [{"label": "Model"}, {"label": "Warranty until", "type": "date", "alert": True}],
    }
    r = client.post(f"{API}/asset-categories", json=body, headers=as_hr)
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["code"] == "PRN" and [f["key"] for f in c["fields"]] == ["model", "warrantyUntil"]
    assert client.post(f"{API}/asset-categories", json=body, headers=as_hr).status_code == 409
    r = client.patch(
        f"{API}/asset-categories/{c['id']}", json={"fields": [*body["fields"], {"label": "Location"}]}, headers=as_hr
    )
    assert len(r.json()["fields"]) == 3


def test_stock_category(client: TestClient, as_hr, as_manager, emp) -> None:
    kbm = _cat(client, as_hr, "Keyboard and mouse")
    e = emp("SPW004")
    assert (
        client.post(f"{API}/asset-categories/{kbm['id']}/give", json={"employeeId": e.id}, headers=as_hr).status_code
        == 422
    )
    r = client.post(f"{API}/asset-categories/{kbm['id']}/stock", json={"change": 5, "note": "Bought"}, headers=as_hr)
    assert r.json()["stockCount"] == 5
    a = client.post(f"{API}/asset-categories/{kbm['id']}/give", json={"employeeId": e.id}, headers=as_hr).json()
    assert a["code"] == "KBM-001" and a["employee"]["empNo"] == "SPW004"
    assert _cat(client, as_hr, "Keyboard and mouse")["stockCount"] == 4
    req = client.post(f"{API}/assets/{a['id']}/requests", json={"kind": "returned"}, headers=as_hr).json()
    client.post(f"{API}/asset-requests/{req['id']}/approve", json={}, headers=as_manager)
    assert _cat(client, as_hr, "Keyboard and mouse")["stockCount"] == 5
    assert (
        client.post(f"{API}/asset-categories/{kbm['id']}/stock", json={"change": -9}, headers=as_hr).status_code == 422
    )
    mine = client.get(f"{API}/assets?employee_id={e.id}&status=current", headers=as_hr).json()
    assert mine == []


def test_load_assets_from_old_list(client: TestClient, db: Session, as_hr: dict[str, str]) -> None:
    from app.models import Asset, AssetCategory
    from app.seed import load_assets

    data = {
        "fields": [{"key": "specifications", "label": "Specifications", "type": "text"},
                   {"key": "brand", "label": "Brand", "type": "text"}],
        "assets": [
            {"code": "SP-SH-LP-099", "category": "Laptop", "name": "HP 15", "details": {"brand": "HP"},
             "empNo": "SPE156", "addedOn": "2025-01-02", "assignedOn": "2025-02-03", "notes": ""},
            {"code": "SP-SH-LP-098", "category": "Laptop", "name": "Asus", "details": {}, "empNo": None,
             "addedOn": "", "assignedOn": "", "notes": "Old asset list: assigned to X"},
        ],
    }  # fmt: skip
    assert load_assets(db, data) == {"added": 2, "given": 1, "skipped": 0, "no_employee": 0}
    assert load_assets(db, data)["skipped"] == 2
    db.flush()
    cat = db.scalar(select(AssetCategory).where(AssetCategory.name == "Laptop"))
    assert cat is not None and [f["key"] for f in cat.fields].count("brand") == 1
    a = db.scalar(select(Asset).where(Asset.code == "SP-SH-LP-099"))
    assert a is not None and a.status == "assigned"
    r = client.get(f"/api/v1/assets/{a.id}/history", headers=as_hr)
    assert r.status_code == 200, r.text
    assert [m["kind"] for m in r.json()] == ["assigned", "added"] or [m["kind"] for m in r.json()] == [
        "added",
        "assigned",
    ]


def test_asset_with_a_holder_who_is_not_an_employee(client: TestClient, db: Session, as_hr: dict[str, str]) -> None:
    from app.seed import load_assets

    data = {
        "assets": [
            {"code": "CAR-1-0001", "category": "Car", "name": "Lexus", "details": {"plateNumber": "1 0001"},
             "empNo": None, "holder": "Self (personal, private): Owner", "addedOn": "2020-01-01", "assignedOn": ""},
        ]
    }  # fmt: skip
    assert load_assets(db, data)["added"] == 1
    db.flush()
    a = next(x for x in client.get(f"{API}/assets", headers=as_hr).json() if x["code"] == "CAR-1-0001")
    assert (a["status"], a["employee"], a["holderName"]) == ("assigned", None, "Self (personal, private): Owner")
    # it can't be handed back through a manager like an employee's asset, but HR can clear the holder
    r = client.patch(f"{API}/assets/{a['id']}", headers=as_hr, json={"holderName": ""})
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["holderName"]) == ("free", "")
    r = client.patch(f"{API}/assets/{a['id']}", headers=as_hr, json={"holderName": "Pool"})
    assert (r.json()["status"], r.json()["holderName"]) == ("assigned", "Pool")


def test_one_approver_role_per_category(
    client: TestClient, db: Session, as_hr, as_manager, as_admin, emp, headers_for
) -> None:
    """S: each category's hand-overs are approved by one role (not a person). Without one set, anyone with
    assets.approve does."""
    from app.models import Role

    lap = _cat(client, as_hr, "Laptop")
    fin = db.scalar(select(Role).where(Role.key == "finance"))
    assert fin is not None
    opts = client.get(f"{API}/asset-categories/approver-options", headers=as_hr).json()
    assert any(o["id"] == fin.id for o in opts) and all(o["name"] != "Employee" for o in opts)
    hr_role = db.scalar(select(Role).where(Role.key == "hr"))
    assert hr_role is not None
    # only the System Administrator sets who approves; several roles are allowed
    refused = client.patch(f"{API}/asset-categories/{lap['id']}", json={"approverRoleIds": [fin.id]}, headers=as_hr)
    assert refused.status_code == 403
    r = client.patch(
        f"{API}/asset-categories/{lap['id']}", json={"approverRoleIds": [fin.id, hr_role.id]}, headers=as_admin
    )
    assert r.status_code == 200 and r.json()["approverRoleNames"] == ["Finance", "HR"]
    # HR may still edit the category's other details
    assert (
        client.patch(f"{API}/asset-categories/{lap['id']}", json={"name": "Laptop"}, headers=as_hr).status_code == 200
    )
    a = client.post(
        f"{API}/assets", json={"categoryId": lap["id"], "code": "LAP-077", "name": "X"}, headers=as_hr
    ).json()
    client.post(f"{API}/assets/{a['id']}/give", json={"employeeId": emp("SPE156").id}, headers=as_hr)
    req = client.post(f"{API}/assets/{a['id']}/requests", json={"kind": "returned"}, headers=as_hr).json()
    # the manager (assets.approve) cannot approve this category any more; Finance and HR can
    listed = client.get(f"{API}/asset-requests", headers=as_manager).json()
    assert next(x for x in listed if x["id"] == req["id"])["canDecide"] is False
    no = client.post(f"{API}/asset-requests/{req['id']}/approve", json={}, headers=as_manager)
    assert no.status_code == 403 and "Finance, HR" in no.json()["error"]["message"]
    mine = client.get(f"{API}/asset-requests", headers=headers_for("finance1")).json()
    assert [x["id"] for x in mine] == [req["id"]] and mine[0]["canDecide"] is True
    assert client.get("/api/v1/auth/me", headers=headers_for("finance1")).json()["approvesAssets"] is True
    users = client.get(f"{API}/users", headers=as_admin).json()
    assert next(u for u in users if u["username"] == "finance1")["assetCategories"] == ["Laptop"]
    ok = client.post(f"{API}/asset-requests/{req['id']}/approve", json={}, headers=headers_for("finance1"))
    assert ok.status_code == 200 and ok.json()["status"] == "approved"
    assert next(u for u in users if u["username"] == "hr1")["assetCategories"] == ["Laptop"]


def test_number_plates_grouped_by_company(client: TestClient, as_hr) -> None:
    """S, 2026-12-15: plates registered in a company's name but on no vehicle, with an expiry and an optional
    document; the list is grouped by the company."""
    cat = _cat(client, as_hr, "Number plate")
    assert cat["code"] == "PLT" and cat["groupField"] == "registeredTo" and cat["photoSlots"] == []
    assert [d["key"] for d in cat["docSlots"]] == ["plate_document"]
    expiry = next(f for f in cat["fields"] if f["key"] == "expiryDate")
    assert expiry["type"] == "date" and expiry["alert"] and expiry["required"]
    body = {
        "categoryId": cat["id"], "code": "PLT-SHJ-1-9753", "name": "Sharjah 1 9753",
        "details": {"emirate": "Sharjah", "plateCode": "1", "plateNumber": "9753",
                    "registeredTo": "SABIN PLASTIC IND. LLC", "expiryDate": "2027-11-16"},
    }  # fmt: skip
    r = client.post(f"{API}/assets", json=body, headers=as_hr)
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "free"
    # the group field must be one of the category's text fields
    url = f"{API}/asset-categories/{cat['id']}"
    assert client.patch(url, json={"groupField": "expiryDate"}, headers=as_hr).status_code == 422
    assert client.patch(url, json={"groupField": ""}, headers=as_hr).json()["groupField"] == ""
