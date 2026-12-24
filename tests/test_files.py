"""Uploaded documents: types, two-step upload, versions, naming, private types, removal, folders."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import files as files_api
from app.models import DocumentRenewal, EmployeeDocument, FileType, StoredFile
from app.services import files as files_svc
from app.services.storage import LocalStorage

PDF = b"%PDF-1.7\n" + b"x" * 200
JPG = b"\xff\xd8\xff\xe0" + b"y" * 100


@pytest.fixture(autouse=True)
def storage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LocalStorage]:
    st = LocalStorage(str(tmp_path))
    monkeypatch.setattr(files_svc, "get_storage", lambda: st)
    monkeypatch.setattr(files_api, "get_storage", lambda: st)
    yield st


def _type(db: Session, code: str) -> FileType:
    t = db.scalar(select(FileType).where(FileType.code == code))
    assert t is not None
    return t


def upload(
    client: TestClient,
    h: dict[str, str],
    path: str,
    type_id: int,
    data: bytes = PDF,
    ct: str = "application/pdf",
    **extra: object,
):  # type: ignore[no-untyped-def]
    r = client.post(
        f"/api/v1/{path}/files",
        json={"fileTypeId": type_id, "fileName": "scan.pdf", "contentType": ct, "size": len(data), **extra},
        headers=h,
    )
    assert r.status_code == 201, r.text
    start = r.json()
    put = client.put(start["upload"]["url"], content=data, headers=start["upload"]["headers"])
    assert put.status_code == 204, put.text
    return client.post(f"/api/v1/files/{start['file']['id']}/finish", headers=h)


def test_starter_types_follow_the_hr_folder(client: TestClient, as_hr: dict[str, str]) -> None:
    types = client.get("/api/v1/file-types", headers=as_hr).json()
    emp = [t["name"] for t in types if t["forEmployee"]]
    visit = [t["name"] for t in types if t["forVisitVisa"]]
    assert len(emp) == 17 and len(visit) == 10
    assert "Visit visa or cancelled visa copy" in visit and "Visit visa or cancelled visa copy" not in emp
    optional = {t["name"] for t in types if not t["required"]}
    assert optional == {"Certificate", "Driving licence", "Family", "Others"}


def test_upload_versions_and_naming(client: TestClient, as_hr: dict[str, str], emp, db: Session) -> None:  # type: ignore[no-untyped-def]
    e = emp("SPE156")
    passport = _type(db, "PASSPORT")
    path = f"employees/{e.id}"
    # the expiry is required for a passport
    r = client.post(
        f"/api/v1/{path}/files",
        json={"fileTypeId": passport.id, "contentType": "application/pdf", "size": 10},
        headers=as_hr,
    )
    assert r.status_code == 422
    r = upload(client, as_hr, path, passport.id, docNumber="K111", expiryDate="2027-01-31")
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["displayName"] == "SPE156_PASSPORT_K111_EXP-2027-01-31.pdf" and first["version"] == 1
    # a second copy is a renewal (or a correction), never just another upload
    r = client.post(
        f"/api/v1/{path}/files",
        json={"fileTypeId": passport.id, "contentType": "application/pdf", "size": 10, "expiryDate": "2036-01-31"},
        headers=as_hr,
    )
    assert r.status_code == 422 and "Renew" in r.json()["error"]["message"]
    r = client.post(
        f"/api/v1/{path}/files",
        json={
            "fileTypeId": passport.id,
            "contentType": "application/pdf",
            "size": 10,
            "expiryDate": "2026-12-31",
            "reason": "renewal",
        },
        headers=as_hr,
    )
    assert r.status_code == 422 and "later than the current one" in r.json()["error"]["message"]
    r = upload(
        client,
        as_hr,
        path,
        passport.id,
        docNumber="N222",
        expiryDate="2036-01-31",
        reason="renewal",
        renewedOn="2026-11-20",
    )
    second = r.json()
    assert second["version"] == 2 and second["isCurrent"]
    folder = client.get(f"/api/v1/{path}/files", headers=as_hr).json()
    p = next(t for t in folder["types"] if t["type"]["code"] == "PASSPORT")
    assert [f["id"] for f in p["files"]] == [second["id"]]
    assert p["older"][0]["displayName"] == "SPE156_PASSPORT_K111_EXP-2027-01-31_RENEWED-2026-11-27.pdf"
    assert "Passport Front" not in folder["missing"] and folder["required"] == 13
    # the passport record behind the expiry reminders follows the newest copy
    doc = db.scalar(
        select(EmployeeDocument).where(EmployeeDocument.employee_id == e.id, EmployeeDocument.doc_type == "passport")
    )
    assert doc is not None and doc.doc_number == "N222" and str(doc.expiry_date) == "2036-01-31"
    ren = db.scalar(select(DocumentRenewal).where(DocumentRenewal.employee_document_id == doc.id))
    assert ren is not None and ren.old_number == "K111" and str(ren.renewed_on) == "2026-11-20"
    assert p["older"][0]["replacedHow"] == "renewal" and p["older"][0]["replacedOn"] == "2026-11-27"
    # open: a 5-minute link under the convention name; the file comes back as uploaded
    link = client.get(f"/api/v1/files/{second['id']}/link", params={"download": True}, headers=as_hr).json()
    assert link["fileName"] == "SPE156_PASSPORT_N222_EXP-2036-01-31.pdf"
    got = client.get(link["url"])
    assert got.status_code == 200 and got.content == PDF
    assert "attachment" in got.headers["content-disposition"]


def test_bad_uploads_are_refused(
    client: TestClient, as_hr: dict[str, str], emp, db: Session, storage: LocalStorage
) -> None:  # type: ignore[no-untyped-def]
    e = emp("SPE156")
    photo = _type(db, "PHOTO")
    path = f"employees/{e.id}"
    # says PDF but is not
    r = upload(client, as_hr, path, photo.id, data=b"MZ" + b"0" * 50)
    assert r.status_code == 422 and "not a PDF" in r.json()["error"]["message"]
    assert db.scalar(select(StoredFile).where(StoredFile.employee_id == e.id)) is None
    # a word document is not accepted
    r = client.post(
        f"/api/v1/{path}/files",
        json={"fileTypeId": photo.id, "contentType": "application/msword", "size": 10},
        headers=as_hr,
    )
    assert r.status_code == 422
    # too large
    r = client.post(
        f"/api/v1/{path}/files",
        json={"fileTypeId": photo.id, "contentType": "image/jpeg", "size": 16 * 1024 * 1024},
        headers=as_hr,
    )
    assert r.status_code == 422
    # a type that is not for employees
    r = client.post(
        f"/api/v1/{path}/files",
        json={
            "fileTypeId": _type(db, "VISITVISA").id,
            "contentType": "image/jpeg",
            "size": 10,
            "expiryDate": "2027-01-01",
        },
        headers=as_hr,
    )
    assert r.status_code == 422
    # finishing before the file arrived
    r = client.post(
        f"/api/v1/{path}/files",
        json={"fileTypeId": photo.id, "contentType": "image/jpeg", "size": len(JPG)},
        headers=as_hr,
    )
    assert client.post(f"/api/v1/files/{r.json()['file']['id']}/finish", headers=as_hr).status_code == 422
    # an expired or forged link is refused
    assert (
        client.put("/api/v1/files/blob/not-a-token", content=JPG, headers={"Content-Type": "image/jpeg"}).status_code
        == 403
    )


def test_photo_is_its_own_preview_and_several_certificates(
    client: TestClient, as_hr: dict[str, str], emp, db: Session
) -> None:  # type: ignore[no-untyped-def]
    e = emp("SPE156")
    path = f"employees/{e.id}"
    r = client.post(
        f"/api/v1/{path}/files",
        json={
            "fileTypeId": _type(db, "PHOTO").id,
            "contentType": "image/jpeg",
            "size": len(JPG),
            "previewSize": len(JPG),
        },
        headers=as_hr,
    ).json()
    # S, 2026-12-22: one copy per file, no separate preview in the bucket; the photo itself is the thumbnail
    assert r["previewUpload"] is None and r["file"].get("previewUrl") is None
    client.put(r["upload"]["url"], content=JPG, headers=r["upload"]["headers"])
    done = client.post(f"/api/v1/files/{r['file']['id']}/finish", headers=as_hr).json()
    assert done["hasPreview"] and done["displayName"] == "SPE156_PHOTO_2026-11-27.jpg"
    prev = client.get(f"/api/v1/files/{done['id']}/link", params={"preview": True}, headers=as_hr).json()
    assert client.get(prev["url"]).content == JPG
    cert = _type(db, "CERT").id
    a = upload(client, as_hr, path, cert).json()
    b = upload(client, as_hr, path, cert).json()
    assert a["isCurrent"] and b["isCurrent"]
    folder = client.get(f"/api/v1/{path}/files", headers=as_hr).json()
    c = next(t for t in folder["types"] if t["type"]["code"] == "CERT")
    assert [f["displayName"] for f in c["files"]] == ["SPE156_CERT_2026-11-27.pdf", "SPE156_CERT_2026-11-27_2.pdf"]
    # replacing one certificate keeps the other
    r2 = upload(client, as_hr, path, cert, replacesId=a["id"]).json()
    folder = client.get(f"/api/v1/{path}/files", headers=as_hr).json()
    c = next(t for t in folder["types"] if t["type"]["code"] == "CERT")
    assert {f["id"] for f in c["files"]} == {b["id"], r2["id"]} and c["older"][0]["id"] == a["id"]


def test_private_types_and_permissions(
    client: TestClient,
    as_hr: dict[str, str],
    as_admin: dict[str, str],
    as_manager: dict[str, str],
    emp,
    db: Session,
    headers_for,
) -> None:  # type: ignore[no-untyped-def]
    e = emp("SPE156")
    path = f"employees/{e.id}"
    family = _type(db, "FAMILY")
    # only the System Administrator changes document types
    assert client.patch(f"/api/v1/file-types/{family.id}", json={"isPrivate": True}, headers=as_hr).status_code == 403
    assert client.patch(f"/api/v1/file-types/{family.id}", json={"isPrivate": True}, headers=as_admin).json()[
        "isPrivate"
    ]
    f = upload(client, as_hr, path, family.id).json()
    # Manager and Finance open the folders and upload (S, 2026-12-23), but not the private files
    folder = client.get(f"/api/v1/{path}/files", headers=as_manager).json()
    fam = next(t for t in folder["types"] if t["type"]["code"] == "FAMILY")
    assert fam["hidden"] and fam["files"] == [] and folder["canUpload"]
    assert client.get(f"/api/v1/files/{f['id']}/link", headers=as_manager).status_code == 403
    assert client.post(f"/api/v1/files/{f['id']}/remove", json={"note": "x"}, headers=as_manager).status_code == 403
    for h in (as_manager, headers_for("finance1")):
        body = {"fileTypeId": family.id, "fileName": "a.pdf", "contentType": "application/pdf", "size": len(PDF)}
        assert client.post(f"/api/v1/{path}/files", json=body, headers=h).status_code == 403
    assert upload(client, as_manager, path, _type(db, "CONTRACT").id).status_code == 200
    assert upload(client, headers_for("finance1"), path, _type(db, "OFFER").id).status_code == 200


def test_remove_brings_back_the_previous_version(  # type: ignore[no-untyped-def]
    client: TestClient, as_hr: dict[str, str], emp, db: Session, storage: LocalStorage
) -> None:
    e = emp("SPE156")
    path = f"employees/{e.id}"
    contract = _type(db, "CONTRACT").id
    a = upload(client, as_hr, path, contract).json()
    b = upload(client, as_hr, path, contract, reason="correction").json()
    folder = client.get(f"/api/v1/{path}/files", headers=as_hr).json()
    c = next(t for t in folder["types"] if t["type"]["code"] == "CONTRACT")
    assert c["older"][0]["displayName"] == "SPE156_CONTRACT_2026-11-27_WRONG-FILE-2026-11-27.pdf"
    # readable names in the bucket too (S): the new copy, and the replaced one says it was a wrong file
    first, second = db.get(StoredFile, a["id"]), db.get(StoredFile, b["id"])
    assert first is not None and second is not None
    db.refresh(first)
    db.refresh(second)
    assert re.fullmatch(r"employees/SPE156/SPE156_CONTRACT_2026-11-27_[0-9a-f]{8}\.pdf", second.storage_key)
    assert first.storage_key.startswith("employees/SPE156/SPE156_CONTRACT_2026-11-27_WRONG-FILE-2026-11-27_")
    assert storage.size(first.storage_key) == len(PDF)
    assert len([x for x in (storage.root / "employees" / "SPE156").iterdir() if x.is_file()]) == 2
    assert (
        client.post(f"/api/v1/files/{b['id']}/remove", json={"note": "wrong person"}, headers=as_hr).status_code == 204
    )
    folder = client.get(f"/api/v1/{path}/files", headers=as_hr).json()
    c = next(t for t in folder["types"] if t["type"]["code"] == "CONTRACT")
    assert [x["id"] for x in c["files"]] == [a["id"]] and c["older"] == []
    assert client.get(f"/api/v1/files/{b['id']}/link", headers=as_hr).status_code == 404
    # the removed file is not deleted: it is kept in the bucket under deleted/ with a readable name (S)
    kept = [x.name for x in (storage.root / "deleted" / "employees" / "SPE156").iterdir()]
    assert len(kept) == 1 and kept[0].startswith("SPE156_CONTRACT_2026-11-27_DELETED-") and kept[0].endswith(".pdf")
    removed = db.get(StoredFile, b["id"])
    assert removed is not None and removed.storage_key.startswith("deleted/employees/SPE156/")
    assert storage.size(removed.storage_key) == len(PDF)


def test_naming_pattern(client: TestClient, as_hr: dict[str, str], as_admin: dict[str, str], emp, db: Session) -> None:  # type: ignore[no-untyped-def]
    body = {"withExpiry": "{code}_{name}_{type}_EXP-{expiry}", "withoutExpiry": "{code}_{type}"}
    assert client.put("/api/v1/file-naming", json=body, headers=as_hr).status_code == 403
    assert (
        client.put("/api/v1/file-naming", json={**body, "withoutExpiry": "{type}"}, headers=as_admin).status_code == 422
    )
    assert (
        client.put(
            "/api/v1/file-naming", json={**body, "withoutExpiry": "{code}_{type}_{oops}"}, headers=as_admin
        ).status_code
        == 422
    )
    r = client.put("/api/v1/file-naming", json=body, headers=as_admin).json()
    assert r["examples"]["withoutExpiry"] == "SPE097_CONTRACT.pdf"
    e = emp("SPE156")
    f = upload(client, as_hr, f"employees/{e.id}", _type(db, "EID").id, docNumber="784", expiryDate="2028-02-01").json()
    assert f["displayName"] == f"SPE156_{e.full_name.upper().replace(' ', '-')}_EID_EXP-2028-02-01.pdf"


def test_folders_list_and_visit_visa_files_move_on_make_employee(
    client: TestClient, as_hr: dict[str, str], db: Session, storage: LocalStorage
) -> None:
    from tests.test_visas import V, _visit, company_id, to_evisa

    v = _visit(client, as_hr)
    noc = _type(db, "NOC").id
    upload(client, as_hr, f"visit-visas/{v['id']}", noc)
    folders = client.get("/api/v1/files/folders", params={"kind": "visit_visa"}, headers=as_hr).json()
    row = next(x for x in folders["items"] if x["id"] == v["id"])
    assert row["uploaded"] == 1 and row["required"] == 8 and "Passport Front" in row["missing"]
    to_evisa(client, as_hr, db, v["id"])
    cid = company_id(db, "SPL")
    dept = client.get("/api/v1/departments", params={"company_id": cid}, headers=as_hr).json()[0]
    new = client.post(
        f"{V}/{v['id']}/convert",
        json={
            "companyId": cid,
            "departmentId": dept["id"],
            "empNo": "SPW034",
            "firstName": "Amarjit",
            "lastName": "Singh",
            "category": "B",
            "joiningDate": "2026-11-12",
        },
        headers=as_hr,
    ).json()
    folder = client.get(f"/api/v1/employees/{new['id']}/files", headers=as_hr).json()
    n = next(t for t in folder["types"] if t["type"]["code"] == "NOC")
    assert n["files"][0]["displayName"].startswith("SPW034_NOC_")
    # the stored file moved from the visit visa folder to the emp no folder (S, 2026-12-12)
    key = db.scalar(select(StoredFile.storage_key).where(StoredFile.id == n["files"][0]["id"]))
    assert key is not None and key.startswith("employees/SPW034/")
    assert storage.size(key) == len(PDF)
    assert not [x for x in (storage.root / "visit_visas").rglob("*") if x.is_file()]
    emps = client.get("/api/v1/files/folders", params={"missing": True, "size": 500}, headers=as_hr).json()
    assert emps["total"] > 0 and all(x["missing"] for x in emps["items"])


def test_renewal_from_passports_page_with_first_copy(
    client: TestClient, as_hr: dict[str, str], emp, db: Session
) -> None:  # type: ignore[no-untyped-def]
    """Renewing on Passports & IDs uploads the new copy; with no copy in the folder yet it is still a renewal."""
    e = emp("SPE156")
    doc = db.scalar(
        select(EmployeeDocument).where(EmployeeDocument.employee_id == e.id, EmployeeDocument.doc_type == "emirates_id")
    )
    assert doc is not None
    old_expiry = doc.expiry_date
    new = old_expiry.replace(year=old_expiry.year + 2).isoformat()
    r = upload(client, as_hr, f"employees/{e.id}", _type(db, "EID").id, expiryDate=new, reason="renewal")
    assert r.status_code == 200, r.text
    db.refresh(doc)
    assert doc.expiry_date.isoformat() == new
    assert db.scalar(select(DocumentRenewal).where(DocumentRenewal.employee_document_id == doc.id)) is not None


def test_passport_and_emirates_id_have_a_type_for_each_side(
    client: TestClient,
    as_hr: dict[str, str],
    emp,  # type: ignore[no-untyped-def]
) -> None:
    """S, 2026-12-24: Passport Front, Cover and Back; Emirates ID Front and Back. All are
    required; only the front has the number and expiry."""
    from tests.test_visas import _visit

    e = emp("SPE157")
    path = f"employees/{e.id}"
    types = client.get(f"/api/v1/{path}/files", headers=as_hr).json()["types"]
    names = [t["type"]["name"] for t in types]
    at = names.index("Passport Front")
    assert names[at : at + 3] == ["Passport Front", "Passport Cover", "Passport Back"]
    at = names.index("Emirates ID Front")
    assert names[at : at + 2] == ["Emirates ID Front", "Emirates ID Back"]
    assert "Passport copy" not in names and "Emirates ID" not in names
    by_code = {t["type"]["code"]: t for t in types}
    for code in ("PASSPORT-COVER", "PASSPORT-BACK", "EID-BACK"):
        t = by_code[code]
        assert t["missing"] and t["type"]["required"] and not t["type"]["multiple"] and not t["type"]["hasExpiry"]
        r = upload(client, as_hr, path, t["type"]["id"])
        assert r.status_code == 200, r.text
        assert r.json()["displayName"] == f"SPE157_{code}_2026-11-27.pdf"
    folder = client.get(f"/api/v1/{path}/files", headers=as_hr).json()
    assert not {"Passport Cover", "Passport Back", "Emirates ID Back"} & set(folder["missing"])
    # one file each: a second one is a new version, not another file
    again = client.post(
        f"/api/v1/{path}/files",
        json={"fileTypeId": by_code["EID-BACK"]["type"]["id"], "contentType": "application/pdf", "size": 10},
        headers=as_hr,
    )
    assert again.status_code == 422
    # several files stay side by side
    for _ in range(2):
        assert upload(client, as_hr, path, by_code["FAMILY"]["type"]["id"]).status_code == 200
    family = next(
        t for t in client.get(f"/api/v1/{path}/files", headers=as_hr).json()["types"] if t["type"]["code"] == "FAMILY"
    )
    assert family["type"]["multiple"] and len(family["files"]) == 2
    # a visit visa person has the passport sides, not the Emirates ID
    v = _visit(client, as_hr)
    codes = [
        t["type"]["code"] for t in client.get(f"/api/v1/visit-visas/{v['id']}/files", headers=as_hr).json()["types"]
    ]
    assert {"PASSPORT", "PASSPORT-COVER", "PASSPORT-BACK"} <= set(codes) and "EID-BACK" not in codes
