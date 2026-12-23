"""Salary increments with up to 3 documents (S, 2026-12-14)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import Employee
from app.services import increments
from app.services.storage import LocalStorage

API = "/api/v1"
PDF = b"%PDF-1.7\n" + b"i" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 50


@pytest.fixture(autouse=True)
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LocalStorage]:
    from app.api import files as files_api

    st = LocalStorage(str(tmp_path))
    monkeypatch.setattr(increments, "get_storage", lambda: st)
    monkeypatch.setattr(files_api, "get_storage", lambda: st)
    yield st


def record(client: TestClient, h: dict[str, str], emp_id: int, when: str, bodies: list[bytes], note: str = ""):  # type: ignore[no-untyped-def]
    files = [
        {"contentType": "application/pdf", "size": len(b), "fileName": f"letter{i}.pdf"} for i, b in enumerate(bodies)
    ]
    r = client.post(
        f"{API}/employees/{emp_id}/increments", json={"incrementDate": when, "note": note, "files": files}, headers=h
    )
    if r.status_code != 201:
        return r
    s = r.json()
    for u, b in zip(s["uploads"], bodies, strict=True):
        assert client.put(u["upload"]["url"], content=b, headers=u["upload"]["headers"]).status_code == 204
    return client.post(f"{API}/increments/{s['incrementId']}/finish", headers=h)


def test_record_increment_with_documents(
    client: TestClient, db: Session, emp, as_hr_manager, headers_for, storage
) -> None:  # type: ignore[no-untyped-def]
    e: Employee = emp("SPE156")
    r = record(client, as_hr_manager, e.id, "2026-05-01", [PDF, PDF, PDF], note="Yearly review")
    assert r.status_code == 200, r.text
    out = r.json()["increments"]
    assert len(out) == 1 and out[0]["note"] == "Yearly review" and len(out[0]["files"]) == 3
    assert client.get(out[0]["files"][0]["url"]).content == PDF
    db.refresh(e)
    assert str(e.last_increment_date) == "2026-05-01"
    # a newer one moves the last increment date; the date can't be typed by hand any more
    assert record(client, as_hr_manager, e.id, "2026-10-01", [PDF]).status_code == 200
    db.refresh(e)
    assert str(e.last_increment_date) == "2026-10-01"
    r = client.patch(f"{API}/employees/{e.id}", json={"lastIncrementDate": "2026-11-01"}, headers=as_hr_manager)
    assert r.status_code == 422
    # removing the newest goes back to the one before
    newest = client.get(f"{API}/employees/{e.id}/increments", headers=as_hr_manager).json()["increments"][0]
    assert client.delete(f"{API}/increments/{newest['id']}", headers=as_hr_manager).status_code == 204
    kept = [x.name for x in (storage.root / "deleted").rglob("*") if x.is_file()]  # kept, not deleted (S)
    assert len(kept) == 1 and kept[0].startswith("SPE156_") and "_INCREMENT-2026-10-01_1_DELETED-" in kept[0]
    db.refresh(e)
    assert str(e.last_increment_date) == "2026-05-01"
    # finance and manager may record; an employee's own login may not
    assert record(client, headers_for("finance1"), e.id, "2026-12-01", [PDF]).status_code == 200


def test_increment_needs_one_to_three_good_documents(client: TestClient, emp, as_hr_manager) -> None:  # type: ignore[no-untyped-def]
    e: Employee = emp("SPE156")
    assert record(client, as_hr_manager, e.id, "2026-05-01", []).status_code == 422
    assert record(client, as_hr_manager, e.id, "2026-05-01", [PDF] * 4).status_code == 422
    assert record(client, as_hr_manager, e.id, "1990-01-01", [PDF]).status_code == 422  # before joining
    r = record(client, as_hr_manager, e.id, "2026-05-01", [PDF, PNG])  # says PDF, is a PNG
    assert r.status_code == 422 and "not a" in r.json()["error"]["message"]
    assert client.get(f"{API}/employees/{e.id}/increments", headers=as_hr_manager).json()["increments"] == []
