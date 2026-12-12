"""Profile pictures: optional, each login its own."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import files as files_api
from app.services import avatars
from app.services.storage import LocalStorage

JPG = b"\xff\xd8\xff\xe0" + b"p" * 300


@pytest.fixture(autouse=True)
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LocalStorage]:
    st = LocalStorage(str(tmp_path))
    monkeypatch.setattr(avatars, "get_storage", lambda: st)
    monkeypatch.setattr(files_api, "get_storage", lambda: st)
    yield st


def _put(client: TestClient, h: dict[str, str], data: bytes = JPG) -> dict:
    r = client.post("/api/v1/auth/me/avatar", json={"contentType": "image/jpeg", "size": len(data)}, headers=h)
    assert r.status_code == 200, r.text
    s = r.json()
    assert client.put(s["upload"]["url"], content=data, headers=s["upload"]["headers"]).status_code == 204
    return s


def test_upload_change_and_remove_picture(client: TestClient, as_hr: dict[str, str], storage: LocalStorage) -> None:
    assert client.get("/api/v1/auth/me", headers=as_hr).json()["avatarUrl"] is None
    first = _put(client, as_hr)
    r = client.post("/api/v1/auth/me/avatar/finish", json={"key": first["key"]}, headers=as_hr)
    assert r.status_code == 200, r.text
    me = r.json()
    assert client.get(me["avatarUrl"]).content == JPG
    second = _put(client, as_hr)
    client.post("/api/v1/auth/me/avatar/finish", json={"key": second["key"]}, headers=as_hr)
    assert storage.size(first["key"]) is None  # the old picture is deleted
    me = client.delete("/api/v1/auth/me/avatar", headers=as_hr).json()
    assert me["avatarUrl"] is None and storage.size(second["key"]) is None


def test_picture_checks(client: TestClient, as_hr: dict[str, str], as_manager: dict[str, str]) -> None:
    r = client.post("/api/v1/auth/me/avatar", json={"contentType": "application/pdf", "size": 10}, headers=as_hr)
    assert r.status_code == 422
    r = client.post("/api/v1/auth/me/avatar", json={"contentType": "image/jpeg", "size": 10_000_000}, headers=as_hr)
    assert r.status_code == 422
    bad = _put(client, as_hr, b"%PDF-1.4 not a picture")
    assert client.post("/api/v1/auth/me/avatar/finish", json={"key": bad["key"]}, headers=as_hr).status_code == 422
    # someone else's upload cannot be taken
    mine = _put(client, as_hr)
    assert (
        client.post("/api/v1/auth/me/avatar/finish", json={"key": mine["key"]}, headers=as_manager).status_code == 422
    )
