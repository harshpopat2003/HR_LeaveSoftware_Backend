"""Trade licenses with their documents, copies and renewals (S, 2026-12-14)."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.services import licenses
from app.services.storage import LocalStorage

API = "/api/v1"
PDF = b"%PDF-1.7\n" + b"l" * 100


@pytest.fixture(autouse=True)
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LocalStorage]:
    from app.api import files as files_api

    st = LocalStorage(str(tmp_path))
    monkeypatch.setattr(licenses, "get_storage", lambda: st)
    monkeypatch.setattr(files_api, "get_storage", lambda: st)
    yield st


def upload(client: TestClient, h: dict[str, str], doc_id: int, body: bytes = PDF, **extra: object):  # type: ignore[no-untyped-def]
    r = client.post(
        f"{API}/license-documents/{doc_id}/file",
        json={"contentType": "application/pdf", "size": len(body), "fileName": "copy.pdf", **extra},
        headers=h,
    )
    if r.status_code != 201:
        return r
    s = r.json()
    assert client.put(s["upload"]["url"], content=body, headers=s["upload"]["headers"]).status_code == 204
    return client.post(f"{API}/license-files/{s['file']['id']}/finish", headers=h)


def extra(client: TestClient, h: dict[str, str], file_id: int, body: bytes = PDF):  # type: ignore[no-untyped-def]
    r = client.post(
        f"{API}/license-files/{file_id}/extras",
        json={"contentType": "application/pdf", "size": len(body), "fileName": "more.pdf"},
        headers=h,
    )
    if r.status_code != 201:
        return r
    s = r.json()
    assert client.put(s["upload"]["url"], content=body, headers=s["upload"]["headers"]).status_code == 204
    return client.post(f"{API}/license-extras/{s['id']}/finish", headers=h)


def test_license_documents_upload_and_renew(client: TestClient, as_hr, as_manager, headers_for, storage) -> None:  # type: ignore[no-untyped-def]
    # S: only Manager and Finance (and the System Administrator) see and manage licenses
    assert client.get(f"{API}/licenses", headers=as_hr).status_code == 403
    assert client.post(f"{API}/licenses", json={"name": "X"}, headers=as_hr).status_code == 403
    lic = client.post(f"{API}/licenses", json={"name": "SABIN TEST LLC"}, headers=as_manager)
    assert lic.status_code == 201, lic.text
    assert client.post(f"{API}/licenses", json={"name": "SABIN TEST LLC"}, headers=as_manager).status_code == 409
    lid = lic.json()["id"]
    r = client.post(
        f"{API}/licenses/{lid}/documents", json={"name": "LICENSE", "expiryDate": "2026-12-20"}, headers=as_manager
    )
    doc = r.json()["documents"][0]
    assert doc["level"] == "soon" and doc["current"] is None and doc["missing"] and r.json()["attention"] == 1
    # first copy keeps the date; the date can be typed until a copy exists
    r = upload(client, as_manager, doc["id"], note="first copy")
    assert r.status_code == 200, r.text
    doc = r.json()["documents"][0]
    assert doc["expiryDate"] == "2026-12-20" and doc["current"]["expiryDate"] == "2026-12-20"
    assert not doc["missing"] and doc["current"]["note"] == "first copy" and doc["current"]["extrasLeft"] == 3
    assert client.get(doc["current"]["url"]).content == PDF
    r = client.patch(f"{API}/license-documents/{doc['id']}", json={"expiryDate": "2027-12-20"}, headers=as_manager)
    assert r.status_code == 422
    # up to 3 more documents with the current copy
    first = doc["current"]["id"]
    for _ in range(3):
        r = extra(client, as_manager, first)
        assert r.status_code == 200, r.text
    cur = r.json()["documents"][0]["current"]
    assert len(cur["extras"]) == 3 and cur["extrasLeft"] == 0
    assert extra(client, as_manager, first).status_code == 422  # a fourth
    assert client.get(cur["extras"][0]["url"]).content == PDF
    r = client.delete(f"{API}/license-extras/{cur['extras'][0]['id']}", headers=as_manager)
    assert r.status_code == 200 and len(r.json()["documents"][0]["current"]["extras"]) == 2
    # renewal (by Finance): a later date with the new copy and a note; the old copy keeps its documents
    fin = headers_for("finance1")
    assert upload(client, fin, doc["id"]).status_code == 422  # no new date
    assert upload(client, fin, doc["id"], expiryDate="2026-11-01").status_code == 422  # not later
    r = upload(client, fin, doc["id"], expiryDate="2027-12-20", note="renewed for 1 year")
    assert r.status_code == 200, r.text
    doc = r.json()["documents"][0]
    assert doc["expiryDate"] == "2027-12-20" and doc["level"] == "ok" and len(doc["older"]) == 1
    assert doc["current"]["note"] == "renewed for 1 year" and doc["current"]["extras"] == []
    old = doc["older"][0]
    assert len(old["extras"]) == 2 and old["extrasLeft"] == 0
    assert extra(client, fin, old["id"]).status_code == 422  # only the current copy takes more
    assert client.delete(f"{API}/license-extras/{old['extras'][0]['id']}", headers=fin).status_code == 422
    # a wrong file type is refused and removed
    r = upload(client, fin, doc["id"], body=b"\x89PNG\r\n\x1a\n" + b"x" * 20, expiryDate="2028-12-20")
    assert r.status_code == 422
    r = extra(client, fin, doc["current"]["id"], body=b"\x89PNG\r\n\x1a\n" + b"x" * 20)
    assert r.status_code == 422
    seen = client.get(f"{API}/licenses", headers=fin).json()
    mine = next(x for x in seen["licenses"] if x["id"] == lid)
    assert seen["canManage"] and seen["maxExtras"] == 3 and mine["documents"][0]["current"]["extras"] == []
    assert client.delete(f"{API}/licenses/{lid}", headers=as_manager).status_code == 204
    # nothing saved is deleted from the bucket: the removed extra, both copies and the old copy's extras (S)
    kept = sorted(x.name for x in (storage.root / "deleted").rglob("*") if x.is_file())
    assert len(kept) == 5 and all("_DELETED-" in k for k in kept)
    assert sum("_OLD-COPY" in k for k in kept) == 3 and sum("_EXTRA_" in k for k in kept) == 3


def test_load_tracker_once(db: Session, tmp_path: Path) -> None:
    data = [
        {
            "name": "A LLC",
            "documents": [
                {"name": "LICENSE", "expiry": "2027-04-12"},
                {"name": "MOEI", "expiry": "2023-08-10", "note": "Not renewed"},
            ],
        },
        {
            "name": "CUSTOMS CARD - X",
            "kind": "card",
            "holder": "X",
            "documents": [{"name": "CUSTOMS CARD", "expiry": None}],
        },
    ]
    assert licenses.load(db, json.loads(json.dumps(data))) == 2
    assert licenses.load(db, data) == 0
    rows = licenses.outs(db, licenses.all_licenses(db))
    assert [r.name for r in rows] == ["A LLC", "CUSTOMS CARD - X"]
    assert rows[0].documents[1].level == "expired" and rows[0].documents[1].note == "Not renewed"
    assert rows[1].kind == "card" and rows[1].documents[0].level == "none"
