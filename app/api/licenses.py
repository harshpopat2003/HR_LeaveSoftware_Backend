"""Trade licenses under Company (S, 2026-12-14). View: licenses.view; changes: licenses.manage (Manager and
Finance, with the System Administrator)."""

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app import schemas as S
from app.db import get_db
from app.deps import Principal, require
from app.services import licenses as svc

router = APIRouter(tags=["licenses"])
VIEW, MANAGE = "licenses.view", "licenses.manage"


def _one(db: Session, lic_id: int) -> S.LicenseOut:
    return svc.outs(db, [svc.get(db, lic_id)])[0]


@router.get("/licenses", response_model=S.LicenseList)
def list_licenses(p: Principal = Depends(require(VIEW)), db: Session = Depends(get_db)) -> S.LicenseList:
    return svc.listing(db, p)


@router.post("/licenses", response_model=S.LicenseOut, status_code=201)
def create_license(
    body: S.LicenseIn, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.LicenseOut:
    lic = svc.create(db, p, body)
    db.commit()
    return _one(db, lic.id)


@router.patch("/licenses/{lic_id}", response_model=S.LicenseOut)
def update_license(
    lic_id: int, body: S.LicensePatch, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.LicenseOut:
    svc.update(db, p, svc.get(db, lic_id), body)
    db.commit()
    return _one(db, lic_id)


@router.delete("/licenses/{lic_id}", status_code=204)
def remove_license(lic_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)) -> Response:
    svc.remove(db, p, svc.get(db, lic_id))
    db.commit()
    return Response(status_code=204)


@router.post("/licenses/{lic_id}/documents", response_model=S.LicenseOut, status_code=201)
def add_document(
    lic_id: int, body: S.LicenseDocumentIn, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.LicenseOut:
    svc.add_document(db, p, svc.get(db, lic_id), body)
    db.commit()
    return _one(db, lic_id)


@router.patch("/license-documents/{doc_id}", response_model=S.LicenseOut)
def update_document(
    doc_id: int, body: S.LicenseDocumentPatch, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.LicenseOut:
    d, lic = svc.get_document(db, doc_id)
    svc.update_document(db, p, d, body)
    db.commit()
    return _one(db, lic.id)


@router.delete("/license-documents/{doc_id}", response_model=S.LicenseOut)
def remove_document(
    doc_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.LicenseOut:
    d, lic = svc.get_document(db, doc_id)
    lic_id = lic.id
    svc.remove_document(db, p, d)
    db.commit()
    return _one(db, lic_id)


@router.post("/license-documents/{doc_id}/file", response_model=S.LicenseFileStartOut, status_code=201)
def start_file(
    doc_id: int, body: S.LicenseFileStartIn, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.LicenseFileStartOut:
    """Step 1: the expiry date and a 5-minute link to upload the copy to (a renewal needs a later date)."""
    d, _ = svc.get_document(db, doc_id)
    out = svc.start_file(db, p, d, body)
    db.commit()
    return out


@router.post("/license-files/{file_id}/finish", response_model=S.LicenseOut)
def finish_file(file_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)) -> S.LicenseOut:
    f, d = svc.get_file(db, file_id)
    lic_id = d.license_id
    try:
        svc.finish_file(db, p, f, d)
    except Exception:
        db.commit()  # a bad upload is removed
        raise
    db.commit()
    return _one(db, lic_id)


@router.post("/license-files/{file_id}/extras", response_model=S.LicenseExtraStartOut, status_code=201)
def start_extra(
    file_id: int, body: S.LicenseExtraStartIn, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)
) -> S.LicenseExtraStartOut:
    """One more document kept with the current copy (up to 3): a 5-minute link to upload it to."""
    f, d = svc.get_file(db, file_id)
    out = svc.start_extra(db, p, f, d, body)
    db.commit()
    return out


@router.post("/license-extras/{extra_id}/finish", response_model=S.LicenseOut)
def finish_extra(extra_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)) -> S.LicenseOut:
    x, f, d = svc.get_extra(db, extra_id)
    lic_id = d.license_id
    try:
        svc.finish_extra(db, p, x, f, d)
    except Exception:
        db.commit()  # a bad upload is removed
        raise
    db.commit()
    return _one(db, lic_id)


@router.delete("/license-extras/{extra_id}", response_model=S.LicenseOut)
def remove_extra(extra_id: int, p: Principal = Depends(require(MANAGE)), db: Session = Depends(get_db)) -> S.LicenseOut:
    x, f, d = svc.get_extra(db, extra_id)
    lic_id = d.license_id
    svc.remove_extra(db, p, x, f, d)
    db.commit()
    return _one(db, lic_id)
