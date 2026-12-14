"""Tenancy contract of outside accommodation (S, 2026-12-12): uploaded with its end date; a renewal needs the new
end date and the new contract."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.services import tenancy_files
from app.services.storage import LocalStorage

API = "/api/v1"
PDF = b"%PDF-1.7\n" + b"t" * 100


@pytest.fixture(autouse=True)
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LocalStorage]:
    from app.api import files as files_api

    st = LocalStorage(str(tmp_path))
    monkeypatch.setattr(tenancy_files, "get_storage", lambda: st)
    monkeypatch.setattr(files_api, "get_storage", lambda: st)
    yield st


def contract(client: TestClient, h: dict[str, str], acc_id: int, **dates: object):  # type: ignore[no-untyped-def]
    r = client.post(
        f"{API}/accommodations/{acc_id}/contract",
        json={"contentType": "application/pdf", "size": len(PDF), "fileName": "tenancy.pdf", **dates},
        headers=h,
    )
    if r.status_code != 201:
        return r
    s = r.json()
    assert client.put(s["upload"]["url"], content=PDF, headers=s["upload"]["headers"]).status_code == 204
    return client.post(f"{API}/tenancy-files/{s['file']['id']}/finish", headers=h)


def test_upload_and_renew_contract(client: TestClient, as_hr, as_manager) -> None:  # type: ignore[no-untyped-def]
    flat = client.post(
        f"{API}/accommodations",
        json={"kind": "outside", "name": "Al Nahda flat", "tenancyEnd": "2026-12-31"},
        headers=as_hr,
    ).json()
    camp = client.post(f"{API}/accommodations", json={"kind": "company", "name": "Camp"}, headers=as_hr).json()
    # S, 2026-12-14: rented company accommodation has a contract too
    assert contract(client, as_hr, camp["id"], tenancyEnd="2027-01-01").status_code == 200
    assert contract(client, as_manager, flat["id"], tenancyEnd="2027-01-01").status_code == 403  # view only
    r = contract(client, as_hr, flat["id"], tenancyEnd="2027-06-30", contractNo="TC-1")
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["tenancyEnd"] == "2027-06-30" and a["contractNo"] == "TC-1" and a["contract"]["tenancyEnd"] == "2027-06-30"
    assert client.get(a["contract"]["url"]).content == PDF
    # the end date changes only with a new contract
    r = client.patch(f"{API}/accommodations/{flat['id']}", json={"tenancyEnd": "2028-01-01"}, headers=as_hr)
    assert r.status_code == 422
    r = contract(client, as_hr, flat["id"], tenancyEnd="2027-05-01")
    assert r.status_code == 422 and "later than the current one" in r.json()["error"]["message"]
    r = contract(client, as_hr, flat["id"], tenancyEnd="2028-06-30", tenancyStart="2027-07-01")
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["tenancyEnd"] == "2028-06-30" and a["tenancyStart"] == "2027-07-01" and len(a["olderContracts"]) == 1
    assert a["contractNo"] == "TC-1"  # kept when not given
