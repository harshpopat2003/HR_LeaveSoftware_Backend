"""The IT asset handler (S, 2026-12-22): a role limited to some asset types, giving assets by name and number only."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.models import AssetCategory, AssetCategoryApprover, Role
from app.seed import IT_ROLE, seed_employee_login

API = "/api/v1"


@pytest.fixture(autouse=True)
def no_photos(db: Session) -> None:
    db.execute(update(AssetCategory).values(photo_slots=[]))
    db.flush()


def _cat(client: TestClient, h: dict[str, str], name: str) -> dict:
    return next(c for c in client.get(f"{API}/asset-categories", headers=h).json() if c["name"] == name)


def test_it_asset_handler(client: TestClient, db: Session, as_hr, as_admin, headers_for, emp) -> None:
    role = db.scalar(select(Role).where(Role.key == IT_ROLE))
    assert role is not None and role.name == "IT asset handler"
    assert [c.code for c in role.asset_categories] == ["LAP", "MOB", "TAB", "KBM"]
    lap_row = db.scalar(select(AssetCategory).where(AssetCategory.code == "LAP"))
    assert lap_row is not None and {r.key for r in lap_row.approver_roles} == {IT_ROLE, "manager"}

    seed_employee_login(db, "SPE156", "x", IT_ROLE)
    it = headers_for("spe156")
    me = client.get(f"{API}/auth/me", headers=it).json()
    assert sorted(me["assetTypes"]) == sorted(c.id for c in role.asset_categories) and me["approvesAssets"]

    # only the IT types show; a car is out of reach
    names = [c["name"] for c in client.get(f"{API}/asset-categories", headers=it).json()]
    assert names == ["Laptop", "Mobile", "Tablet", "Keyboard and mouse"]
    car = _cat(client, as_hr, "Car")
    body = {"categoryId": car["id"], "code": "CAR-009", "details": {"plateNumber": "X 1"}}
    r = client.post(f"{API}/assets", json=body, headers=as_hr)
    assert r.status_code == 201, r.text
    car_id = r.json()["id"]
    assert client.get(f"{API}/assets/{car_id}", headers=it).status_code == 404
    assert all(a["category"]["name"] != "Car" for a in client.get(f"{API}/assets", headers=it).json())
    assert client.post(f"{API}/assets/{car_id}/retire", json={"note": ""}, headers=it).status_code == 404
    # categories are changed only by people who handle every type
    lap = _cat(client, it, "Laptop")
    assert client.patch(f"{API}/asset-categories/{lap['id']}", json={"name": "Laptops"}, headers=it).status_code == 403

    # no employee details, but people by name and number to give a laptop
    assert client.get(f"{API}/employees", headers=it).status_code == 403
    people = client.get(f"{API}/asset-people", headers=it).json()
    taker = emp("SPW004")
    p = next(x for x in people if x["empNo"] == "SPW004")
    assert set(p) == {"id", "ref", "empNo", "name", "kind"} and p["kind"] == "employee"
    r = client.post(f"{API}/assets", json={"categoryId": lap["id"], "code": "LAP-777", "details": {}}, headers=it)
    assert r.status_code == 201, r.text
    r = client.post(f"{API}/assets/{r.json()['id']}/give", json={"employeeId": taker.id}, headers=it)
    assert r.status_code == 200 and r.json()["employee"]["empNo"] == "SPW004", r.text

    # the Employee role cannot use the people list
    seed_employee_login(db, "SPW004", "x")
    assert client.get(f"{API}/asset-people", headers=headers_for("spw004")).status_code == 403

    # the Roles page sets the types; the System Administrator always has all
    roles = client.get(f"{API}/roles", headers=as_admin).json()
    it_out = next(x for x in roles if x["key"] == IT_ROLE)
    assert len(it_out["assetCategoryIds"]) == 4
    # (it approves the other three too: take it off those first, S 2026-12-23)
    db.execute(
        delete(AssetCategoryApprover).where(
            AssetCategoryApprover.role_id == role.id, AssetCategoryApprover.category_id != lap["id"]
        )
    )
    db.flush()
    r = client.patch(f"{API}/roles/{role.id}", json={"assetCategoryIds": [lap["id"]]}, headers=as_admin)
    assert r.status_code == 200 and r.json()["assetCategoryIds"] == [lap["id"]]
    assert [c["name"] for c in client.get(f"{API}/asset-categories", headers=it).json()] == ["Laptop"]
    admin_role = next(x for x in roles if x["key"] == "administrator")
    r = client.patch(f"{API}/roles/{admin_role['id']}", json={"assetCategoryIds": [lap["id"]]}, headers=as_admin)
    assert r.status_code == 409


def test_limited_role_cannot_approve_other_types(client: TestClient, db: Session, as_admin) -> None:
    """S, 2026-12-23: the IT asset handler (laptops etc.) cannot be set to approve cars by mistake, and cannot lose a
    type it approves on the Roles page."""
    role = db.scalar(select(Role).where(Role.key == IT_ROLE))
    assert role is not None
    car, lap = _cat(client, as_admin, "Car"), _cat(client, as_admin, "Laptop")
    with_it = {"approverRoleIds": [*car["approverRoleIds"], role.id]}
    r = client.patch(f"{API}/asset-categories/{car['id']}", json=with_it, headers=as_admin)
    assert r.status_code == 422 and "works only with" in r.json()["error"]["message"]
    opts = {o["name"]: o for o in client.get(f"{API}/asset-categories/approver-options", headers=as_admin).json()}
    assert lap["id"] in opts["IT asset handler"]["assetCategoryIds"] and opts["Manager"]["assetCategoryIds"] is None
    others = [c.id for c in role.asset_categories if c.id != lap["id"]]
    r = client.patch(f"{API}/roles/{role.id}", json={"assetCategoryIds": others}, headers=as_admin)
    assert r.status_code == 422 and "approves hand-overs for Laptop" in r.json()["error"]["message"]
    # ticking Car for the role first makes it allowed
    r = client.patch(
        f"{API}/roles/{role.id}", json={"assetCategoryIds": [*others, lap["id"], car["id"]]}, headers=as_admin
    )
    assert r.status_code == 200, r.text
    ok = client.patch(f"{API}/asset-categories/{car['id']}", json=with_it, headers=as_admin)
    assert ok.status_code == 200, ok.text
