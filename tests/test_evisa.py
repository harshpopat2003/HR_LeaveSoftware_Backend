"""Division on visit visas and the E-Visa stage between visit visa and employee (S, 2026-12-23)."""

from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Company, Employee, FileType, VisitVisa
from app.services.storage import LocalStorage
from tests.conftest import company_id
from tests.test_files import storage, upload  # noqa: F401 - storage is a fixture
from tests.test_visas import FORM, PAPERS, V, _visit, add_papers

API = "/api/v1"
Headers = dict[str, str]


def _form(client: TestClient, h: Headers, vid: int, **extra: object) -> None:
    assert client.put(f"{V}/{vid}/joining-form", json=FORM | extra, headers=h).status_code == 200


def _emp(client: TestClient, h: Headers, db: Session, emp_no: str, **extra: object) -> dict[str, Any]:
    cid = company_id(db, "SPL")
    dept = client.get(f"{API}/departments", params={"company_id": cid}, headers=h).json()[0]
    return {"companyId": cid, "departmentId": dept["id"], "empNo": emp_no, "firstName": "Amarjit", "category": "B",
            "joiningDate": "2026-11-27", **extra}  # fmt: skip


def test_division_is_needed(client: TestClient, as_hr: Headers, db: Session) -> None:
    r = client.post(V, json={"fullName": "No Division"}, headers=as_hr)
    assert r.status_code == 422 and "Choose the division" in r.text
    assert client.post(V, json={"fullName": "X", "division": "NOWHERE"}, headers=as_hr).status_code == 422
    v = _visit(client, as_hr, division="sign")
    assert v["division"] == "SIGN"
    # once chosen it cannot be emptied
    assert client.put(f"{V}/{v['id']}", json={"fullName": "A"}, headers=as_hr).status_code == 422
    # someone from before this rule can still be saved without one, but not moved on
    old = VisitVisa(code="SPV700", full_name="Old One", company="Sabin Plastic")
    db.add(old)
    db.flush()
    assert client.put(f"{V}/{old.id}", json={"fullName": "Old One", "mobile": "1"}, headers=as_hr).status_code == 200
    keys = [d["key"] for d in client.get(f"{V}/options", headers=as_hr).json()["divisions"]]
    assert {"PLASTIC", "SIGN", "TRADING"} <= set(keys)


def test_visit_visa_needs_the_form_before_evisa(client: TestClient, as_hr: Headers, db: Session) -> None:
    v = _visit(client, as_hr, designation="")
    assert [(n["key"], n["done"]) for n in v["needs"]] == [("details", False), ("form", False)] and not v["ready"]
    r = client.post(f"{V}/{v['id']}/e-visa", json={"category": "B"}, headers=as_hr)
    assert r.status_code == 409 and "designation" in r.text and "Employee detail form" in r.text
    _form(client, as_hr, v["id"])
    row = db.get(VisitVisa, v["id"])
    assert row is not None
    row.designation = "HELPER"
    db.flush()
    assert client.get(f"{V}/{v['id']}", headers=as_hr).json()["ready"] is True
    out = client.post(f"{V}/{v['id']}/e-visa", json={"category": "B"}, headers=as_hr).json()
    assert (out["stage"], out["empNo"], out["category"], out["evisaOn"]) == ("e_visa", "SPW034", "B", "2026-11-27")
    # in the E-Visa list, not in the visit visa list, and not an employee yet
    assert client.get(V, headers=as_hr).json() == []
    assert [x["empNo"] for x in client.get(V, params={"stage": "e_visa"}, headers=as_hr).json()] == ["SPW034"]
    assert [x["id"] for x in client.get(V, params={"stage": "active"}, headers=as_hr).json()] == [v["id"]]
    assert db.scalar(select(Employee.id).where(Employee.emp_no == "SPW034")) is None


def test_the_employee_id_is_kept_for_them(client: TestClient, as_hr: Headers, db: Session) -> None:
    v = _visit(client, as_hr)
    _form(client, as_hr, v["id"])
    client.post(f"{V}/{v['id']}/e-visa", json={"category": "B"}, headers=as_hr)
    nxt = client.get(f"{API}/employees/next-number", params={"category": "B"}, headers=as_hr).json()
    assert nxt["code"] == "SPW035"
    r = client.post(f"{API}/employees", json=_emp(client, as_hr, db, "spw034"), headers=as_hr)
    assert r.status_code == 409 and "Amarjit Singh" in r.text
    # another category: another ID; the same one again keeps the ID
    out = client.post(f"{V}/{v['id']}/e-visa", json={"category": "A"}, headers=as_hr).json()
    assert out["empNo"] == "SPE167"
    assert client.post(f"{V}/{v['id']}/e-visa", json={"category": "A"}, headers=as_hr).json()["empNo"] == "SPE167"
    # an ID someone has is refused, and outside the UAE the ID is typed
    r = client.post(f"{V}/{v['id']}/e-visa", json={"category": "A", "empNo": "SPE156"}, headers=as_hr)
    assert r.status_code == 409
    assert (
        client.post(f"{V}/{v['id']}/e-visa", json={"category": "A", "country": "KSA"}, headers=as_hr).status_code == 422
    )
    # moved by mistake: back, and the ID is free
    assert client.delete(f"{V}/{v['id']}", headers=as_hr).status_code == 409
    back = client.post(f"{V}/{v['id']}/e-visa/undo", headers=as_hr).json()
    assert back["stage"] == "open" and back["empNo"] == "" and back["evisaOn"] is None
    nxt = client.get(f"{API}/employees/next-number", params={"category": "A"}, headers=as_hr).json()
    assert nxt["code"] == "SPE167"
    assert client.post(f"{V}/{v['id']}/e-visa/undo", headers=as_hr).status_code == 409


def test_documents_then_employee(
    client: TestClient,
    as_hr: Headers,
    db: Session,
    storage: LocalStorage,  # noqa: F811
) -> None:
    v = _visit(client, as_hr, passportNumber="P123")
    path = f"visit-visas/{v['id']}"
    ids = {t.code: t.id for t in db.scalars(select(FileType))}
    # the passport copy came at the visit visa stage, without its number: the one on the record counts
    upload(client, as_hr, path, ids["PASSPORT"], expiryDate="2031-01-01")
    _form(client, as_hr, v["id"], passportCollected=True)
    out = client.post(f"{V}/{v['id']}/e-visa", json={"category": "B"}, headers=as_hr).json()
    assert {n["key"]: n["done"] for n in out["needs"]} == dict.fromkeys(PAPERS, False) | {"PASSPORT": True}
    assert not out["ready"] and "Contract copy" in out["alsoMissing"]
    emp = _emp(client, as_hr, db, "SPW034")
    r = client.post(f"{V}/{v['id']}/convert", json=emp, headers=as_hr)
    assert r.status_code == 409 and "Labour card copy" in r.text and "Passport" not in r.text
    # the folder takes the visa now, but not without its number or expiry date
    folder = client.get(f"{API}/{path}/files", headers=as_hr).json()
    assert folder["numberNeeded"] and folder["required"] == 13 and "E-Visa, SPW034" in folder["subtitle"]
    body = {"fileTypeId": ids["VISA"], "fileName": "a.pdf", "contentType": "application/pdf", "size": 9}
    for extra in ({"expiryDate": "2028-11-01"}, {"docNumber": "201/1"}):
        assert client.post(f"{API}/{path}/files", json=body | extra, headers=as_hr).status_code == 422
    upload(client, as_hr, path, ids["VISA"], docNumber="201/1", expiryDate="2028-11-01")
    add_papers(db, v["id"], "LABOUR", "EID", "INSURANCE")
    out = client.get(f"{V}/{v['id']}", headers=as_hr).json()
    assert out["ready"] is True
    rows = client.get(f"{API}/files/folders", params={"kind": "visit_visa"}, headers=as_hr).json()["items"]
    assert [(x["uploaded"], x["required"]) for x in rows if x["id"] == v["id"]] == [(5, 13)]
    r = client.post(f"{V}/{v['id']}/convert", json=emp, headers=as_hr)
    assert r.status_code == 201, r.text
    # now on the Employees page, with the numbers and expiry dates of the uploaded documents
    e = db.scalar(select(Employee).where(Employee.emp_no == "SPW034"))
    assert e is not None
    db.refresh(e)
    assert e.passport_collected is True  # S, 2026-12-25: the answer on the detail form moves along
    got = {d.doc_type: (d.doc_number, d.expiry_date) for d in e.documents}
    assert got["passport"] == ("P123", date(2031, 1, 1)) and got["residence_visa"] == ("201/1", date(2028, 11, 1))
    assert set(got) == {"passport", "residence_visa", "work_permit", "emirates_id"}
    done = client.get(V, params={"stage": "converted"}, headers=as_hr).json()
    assert [(x["empNo"], x["employeeId"]) for x in done] == [("SPW034", e.id)]


def test_no_uae_papers_outside_the_uae(client: TestClient, as_hr: Headers) -> None:
    v = _visit(client, as_hr)
    _form(client, as_hr, v["id"])
    body = {"category": "A", "country": "KSA", "empNo": "spec006"}
    out = client.post(f"{V}/{v['id']}/e-visa", json=body, headers=as_hr).json()
    assert out["empNo"] == "SPEC006" and [n["key"] for n in out["needs"]] == ["PASSPORT", "EID", "INSURANCE"]


def test_cancel_and_undo_at_evisa(client: TestClient, as_hr: Headers) -> None:
    v = _visit(client, as_hr)
    _form(client, as_hr, v["id"])
    client.post(f"{V}/{v['id']}/e-visa", json={"category": "B"}, headers=as_hr)
    c = client.post(f"{V}/{v['id']}/cancel", json={}, headers=as_hr).json()["cancelled"]
    assert c["category"] == "B" and "SPW034" in c["comments"]
    nxt = client.get(f"{API}/employees/next-number", params={"category": "B"}, headers=as_hr).json()
    assert nxt["code"] == "SPW035"  # not given out again
    assert client.delete(f"{API}/cancellations/{c['id']}", headers=as_hr).status_code == 204
    out = client.get(f"{V}/{v['id']}", headers=as_hr).json()
    assert out["stage"] == "e_visa" and out["empNo"] == "SPW034"


def test_only_their_division(client: TestClient, db: Session, as_hr: Headers) -> None:
    """The division decides, also when the company has people of the login's division."""
    from app.models import User

    name = db.scalar(select(Company.name).where(Company.id == company_id(db, "SPL")))
    mine = _visit(client, as_hr, fullName="Mine", company=name, division="PLASTIC")
    _visit(client, as_hr, fullName="Other", company=name, division="SIGN")
    u = db.scalar(select(User).where(User.username == "hr1"))
    assert u is not None
    u.divisions = ["PLASTIC"]
    db.flush()
    assert [x["id"] for x in client.get(V, headers=as_hr).json()] == [mine["id"]]
    assert client.post(V, json={"fullName": "X", "division": "SIGN"}, headers=as_hr).status_code == 422
    assert [d["key"] for d in client.get(f"{V}/options", headers=as_hr).json()["divisions"]] == ["PLASTIC"]


@pytest.mark.parametrize("path", ["options"])
def test_needs_the_visa_permission(client: TestClient, as_manager: Headers, path: str) -> None:
    assert client.get(f"{V}/{path}", headers=as_manager).status_code == 403
