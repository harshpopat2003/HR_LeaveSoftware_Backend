"""Uploaded documents (S, 2026-12-12): document types, folders for employees and visit visa people, upload,
open and remove. See app.services.files for the upload steps and app.services.storage for where files live.
files.view opens folders, files.upload uploads, files.private opens private types; document types and the
naming pattern are set by the System Administrator only."""

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import schemas as S
from app.db import get_db
from app.deps import Principal, current_principal, require
from app.errors import AppError, conflict, forbidden, not_found
from app.models import Employee, FileType, VisitVisa
from app.rules import file_rules as F
from app.services import files as svc
from app.services import refs
from app.services.storage import LocalStorage, disposition, get_storage

router = APIRouter(tags=["files"])
Kind = Literal["employee", "visit_visa"]


def _admin(p: Principal = Depends(current_principal)) -> Principal:
    if not p.is_admin:
        raise forbidden("Only the System Administrator can change this.")
    return p


# ---------------------------------------------------------------- document types and naming
@router.get("/file-types", response_model=list[S.FileTypeOut])
def list_types(_: Principal = Depends(require("files.view")), db: Session = Depends(get_db)) -> list[FileType]:
    return list(db.scalars(select(FileType).order_by(FileType.sort_order, FileType.name)))


@router.post("/file-types", response_model=S.FileTypeOut, status_code=201)
def create_type(body: S.FileTypeIn, p: Principal = Depends(_admin), db: Session = Depends(get_db)) -> FileType:
    try:
        t = svc.save_type(db, p, None, body.model_dump())
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise conflict("A document type with this code already exists.") from exc
    return t


@router.patch("/file-types/{type_id}", response_model=S.FileTypeOut)
def patch_type(
    type_id: int, body: S.FileTypePatch, p: Principal = Depends(_admin), db: Session = Depends(get_db)
) -> FileType:
    t = db.get(FileType, type_id)
    if t is None:
        raise not_found("Document type")
    try:
        t = svc.save_type(db, p, t, body.model_dump(exclude_unset=True))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise conflict("A document type with this code already exists.") from exc
    return t


@router.get("/file-naming", response_model=S.FileNamingOut)
def get_naming(_: Principal = Depends(require("files.view")), db: Session = Depends(get_db)) -> S.FileNamingOut:
    pats = svc.patterns(db)
    return S.FileNamingOut(
        patterns=S.NamingPair(**pats),
        defaults=S.NamingPair(**F.DEFAULT_PATTERNS),
        tokens=F.TOKENS,
        examples=S.NamingPair(**svc.examples(pats)),
    )


@router.put("/file-naming", response_model=S.FileNamingOut)
def put_naming(body: S.FileNamingIn, p: Principal = Depends(_admin), db: Session = Depends(get_db)) -> S.FileNamingOut:
    pats = svc.save_patterns(db, p, body)
    db.commit()
    return S.FileNamingOut(
        patterns=S.NamingPair(**pats),
        defaults=S.NamingPair(**F.DEFAULT_PATTERNS),
        tokens=F.TOKENS,
        examples=S.NamingPair(**svc.examples(pats)),
    )


# ---------------------------------------------------------------- folders
@router.get("/files/folders", response_model=S.Page[S.FolderSummaryOut])
def list_folders(
    kind: Kind = "employee",
    company_id: int | None = None,
    q: str | None = None,
    status: str | None = None,
    missing: bool = False,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=500),
    p: Principal = Depends(require("files.view")),
    db: Session = Depends(get_db),
) -> S.Page[S.FolderSummaryOut]:
    return svc.folders(db, p, kind, company_id, q, status, missing, page, size)


@router.get("/employees/{key}/files", response_model=S.FolderOut)
def employee_folder(
    key: str, p: Principal = Depends(require("files.view")), db: Session = Depends(get_db)
) -> S.FolderOut:
    """key is the employee's ref from the page address (or their id)."""
    owner_id = refs.resolve(db, Employee, key, "Employee")
    return svc.folder(db, p, svc.owner_of(db, p, "employee", owner_id))


@router.get("/visit-visas/{key}/files", response_model=S.FolderOut)
def visit_folder(key: str, p: Principal = Depends(require("files.view")), db: Session = Depends(get_db)) -> S.FolderOut:
    """key is the visit visa person's ref from the page address (or their id)."""
    owner_id = refs.resolve(db, VisitVisa, key, "Visit visa person")
    return svc.folder(db, p, svc.owner_of(db, p, "visit_visa", owner_id))


def _start(db: Session, p: Principal, kind: str, owner_id: int, body: S.FileStartIn) -> S.FileStartOut:
    o = svc.owner_of(db, p, kind, owner_id)
    f, _ = svc.start(db, p, o, body)
    upload, preview = svc.targets(f)
    db.commit()
    out = svc.file_out(p, f, f.original_name or f.file_type.name, {})
    return S.FileStartOut(file=out, upload=upload, preview_upload=preview)


@router.post("/employees/{owner_id}/files", response_model=S.FileStartOut, status_code=201)
def start_employee_upload(
    owner_id: int, body: S.FileStartIn, p: Principal = Depends(require("files.upload")), db: Session = Depends(get_db)
) -> S.FileStartOut:
    return _start(db, p, "employee", owner_id, body)


@router.post("/visit-visas/{owner_id}/files", response_model=S.FileStartOut, status_code=201)
def start_visit_upload(
    owner_id: int, body: S.FileStartIn, p: Principal = Depends(require("files.upload")), db: Session = Depends(get_db)
) -> S.FileStartOut:
    return _start(db, p, "visit_visa", owner_id, body)


@router.post("/files/{file_id}/finish", response_model=S.StoredFileOut)
def finish_upload(
    file_id: int, p: Principal = Depends(require("files.upload")), db: Session = Depends(get_db)
) -> S.StoredFileOut:
    f, o = svc.get_file(db, p, file_id)
    try:
        svc.finish(db, p, f, o)
    except AppError:
        db.commit()  # a bad upload's record and file are removed
        raise
    db.commit()
    names = svc.display_names(svc._ready(db, o), o, svc.patterns(db))
    return svc.file_out(p, f, names.get(f.id, ""), svc._users(db, [f]))


@router.get("/files/{file_id}/link", response_model=S.FileLinkOut)
def file_link(
    file_id: int,
    download: bool = False,
    preview: bool = False,
    p: Principal = Depends(require("files.view")),
    db: Session = Depends(get_db),
) -> S.FileLinkOut:
    f, o = svc.get_file(db, p, file_id)
    out = svc.link(db, p, f, o, download, preview)
    db.commit()
    return out


@router.post("/files/{file_id}/remove", status_code=204)
def remove_file(
    file_id: int,
    body: S.FileRemoveIn,
    p: Principal = Depends(require("files.upload")),
    db: Session = Depends(get_db),
) -> Response:
    f, o = svc.get_file(db, p, file_id)
    svc.remove(db, p, f, o, body.note)
    db.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------- local storage (development only)
def _local() -> LocalStorage:
    st = get_storage()
    if not isinstance(st, LocalStorage):
        raise not_found()
    return st


@router.put("/files/blob/{token}", status_code=204, include_in_schema=False)
async def put_blob(token: str, request: Request) -> Response:
    st = _local()
    claims = st.read_token(token)
    if claims is None or claims.get("op") != "put":
        raise AppError(403, "forbidden", "This upload link has expired. Please try again.")
    if request.headers.get("content-type", "").split(";")[0].strip() != claims.get("ct"):
        raise AppError(400, "invalid", "The file type does not match the upload link.")
    limit = int(claims.get("max", F.MAX_BYTES))
    path: Path = st.path(str(claims["k"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    got = 0
    tmp = path.with_name(path.name + ".part")
    with tmp.open("wb") as out:
        async for chunk in request.stream():
            got += len(chunk)
            if got > limit:
                out.close()
                tmp.unlink(missing_ok=True)
                raise AppError(413, "too_large", "The file is too large.")
            out.write(chunk)
    tmp.replace(path)
    return Response(status_code=204)


@router.get("/files/blob/{token}", include_in_schema=False)
def get_blob(token: str) -> FileResponse:
    st = _local()
    claims = st.read_token(token)
    if claims is None or claims.get("op") != "get":
        raise AppError(403, "forbidden", "This link has expired. Open the file again from the app.")
    path = st.path(str(claims["k"]))
    if not path.is_file():
        raise not_found("File")
    name = str(claims.get("fn", "file"))
    return FileResponse(
        path,
        media_type=str(claims.get("ct", "application/octet-stream")),
        headers={
            "Content-Disposition": disposition(name, bool(claims.get("dl"))),
            "Cache-Control": "private, max-age=300",
        },
    )
