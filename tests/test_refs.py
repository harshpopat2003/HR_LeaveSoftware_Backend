"""Page addresses use a random ref, not the counting id (S, 2026-12-12)."""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import REF_ALPHABET, Asset, Employee, new_ref

API = "/api/v1"


def test_new_refs_are_random_codes() -> None:
    refs = {new_ref() for _ in range(500)}
    assert len(refs) == 500
    assert all(len(r) == 10 and not r.isdigit() and set(r) <= set(REF_ALPHABET) for r in refs)


def test_outputs_carry_refs_and_pages_open_by_ref(client: TestClient, db: Session, as_hr, as_admin) -> None:  # type: ignore[no-untyped-def]
    emps = client.get(f"{API}/employees", params={"size": 5}, headers=as_hr).json()["items"]
    assert emps and all(e["ref"] and e["ref"] != str(e["id"]) for e in emps)
    leaves = client.get(f"{API}/leaves", params={"size": 5}, headers=as_hr).json()["items"]
    assert leaves and all(lv["ref"] and lv["employeeRef"] for lv in leaves)
    e = db.scalar(select(Employee).where(Employee.ref == emps[0]["ref"]))
    assert e is not None and e.id == emps[0]["id"]
    folder = client.get(f"{API}/employees/{e.ref}/files", headers=as_admin)
    assert folder.status_code == 200 and folder.json()["ref"] == e.ref
    assert client.get(f"{API}/employees/nosuchref1/files", headers=as_admin).status_code == 404
    a = db.scalars(select(Asset).limit(1)).first()
    if a is not None:
        r = client.get(f"{API}/assets/{a.ref}", headers=as_admin)
        assert r.status_code == 200 and r.json()["id"] == a.id and r.json()["ref"] == a.ref
