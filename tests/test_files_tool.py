"""The local check-and-clean tool for uploaded files."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import files_tool
from app.api import files as files_api
from app.models import StoredFile, User
from app.services import avatars
from app.services import files as files_svc
from app.services.storage import LocalStorage

JPG = b"\xff\xd8\xff\xe0" + b"p" * 300


@pytest.fixture(autouse=True)
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LocalStorage]:
    st = LocalStorage(str(tmp_path))
    for mod in (avatars, files_api, files_svc):
        monkeypatch.setattr(mod, "get_storage", lambda: st)
    yield st


def test_check_local_storage(storage: LocalStorage) -> None:
    said: list[str] = []
    assert files_tool.check(storage, "http://localhost:5173", said.append)
    assert said[-1] == "All good."
    assert not any(p.is_file() for p in storage.root.rglob("*"))  # the test file is gone


def test_clean_removes_uploads(client: TestClient, db: Session, as_hr: dict[str, str], storage: LocalStorage) -> None:
    s = client.post(
        "/api/v1/auth/me/avatar", json={"contentType": "image/jpeg", "size": len(JPG)}, headers=as_hr
    ).json()
    client.put(s["upload"]["url"], content=JPG, headers=s["upload"]["headers"])
    assert client.post("/api/v1/auth/me/avatar/finish", json={"key": s["key"]}, headers=as_hr).status_code == 200
    assert files_tool.counts(db)[1] == 1
    files, pictures, removed = files_tool.clean(db, storage)
    assert (pictures, removed) == (1, 1)
    assert db.query(StoredFile).count() == 0
    assert db.query(User).filter(User.avatar_key.is_not(None)).count() == 0
    assert not any(p.is_file() for p in storage.root.rglob("*"))


def test_clean_refuses_live_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = files_tool.get_settings()
    monkeypatch.setattr(settings, "database_url", "postgresql+psycopg://u:p@db.railway.internal:5432/x")
    assert "not on this computer" in (files_tool.refuse_reason() or "")
    monkeypatch.setattr(settings, "database_url", "postgresql+psycopg://u:p@localhost:5432/x")
    monkeypatch.setattr(settings, "storage_backend", "r2")
    monkeypatch.setattr(settings, "storage_bucket", "hrms-sabin-files")
    assert "-dev" in (files_tool.refuse_reason() or "")
    monkeypatch.setattr(settings, "storage_bucket", "hrms-sabin-files-dev")
    assert files_tool.refuse_reason() is None


def test_move_old_id_folders_to_emp_no(
    client: TestClient, db: Session, as_hr: dict[str, str], emp, storage: LocalStorage
) -> None:  # type: ignore[no-untyped-def]
    """Files uploaded before 2026-12-12 sat in employees/<database id>; move puts them in employees/<emp no>."""
    from tests.test_files import PDF, _type, upload

    e = emp("SPE156")
    f = upload(client, as_hr, f"employees/{e.id}", _type(db, "NOC").id).json()
    row = db.get(StoredFile, f["id"])
    assert row is not None and row.storage_key.startswith("employees/SPE156/")
    old = f"employees/{e.id}/{row.storage_key.rsplit('/', 1)[-1]}"
    storage.copy(row.storage_key, old)
    storage.delete(row.storage_key)
    row.storage_key = old
    db.commit()
    assert files_tool.move(db, storage) == 1
    assert row.storage_key.startswith("employees/SPE156/") and storage.size(row.storage_key) == len(PDF)
    assert storage.size(old) is None and not (storage.root / "employees" / str(e.id)).exists()
    assert files_tool.move(db, storage) == 0
