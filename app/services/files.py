"""Uploaded documents in each person's folder (S, 2026-12-12).

An upload is two steps so the file goes straight from the browser to storage:
1. start: the backend checks permission, type and size, saves the record as "uploading" and returns a link
   that works for 5 minutes;
2. finish: after the browser has sent the file, the backend checks it arrived with the right size and really is a
   PDF or a picture, makes it the current file (the previous one becomes an older version) and names it.
Opening a file gives a 5-minute link under the name built from the naming pattern."""

import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import ColumnElement, event, func, select
from sqlalchemy.orm import Session

from app import schemas as S
from app.clock import now_utc, today
from app.deps import Principal, scope, visit_check
from app.errors import AppError, forbidden, invalid, not_found
from app.models import VISIT_ACTIVE, AppSetting, Employee, FileType, StoredFile, User, VisitVisa
from app.rules import file_rules as F
from app.rules.leave_rules import uae_papers
from app.services import archive, audit
from app.services import documents as docs
from app.services import employees as emp_svc
from app.services.storage import get_storage, thumb_url

log = logging.getLogger(__name__)
NAMING_KEY = "file_naming"


@dataclass
class Owner:
    kind: str  # employee | visit_visa
    id: int
    ref: str
    code: str
    name: str
    subtitle: str
    company_id: int | None
    employee: Employee | None = None
    visit: VisitVisa | None = None


def employee_owner(e: Employee) -> Owner:
    sub = " · ".join(x for x in (e.designation, e.company.name if e.company else "") if x)
    return Owner("employee", e.id, e.ref, e.emp_no, e.full_name, sub, e.company_id, employee=e)


def visit_owner(v: VisitVisa) -> Owner:
    stage = f"E-Visa, {v.emp_no}" if v.stage == "e_visa" else "Visit visa"
    sub = " · ".join(x for x in (stage, v.designation, v.company) if x)
    return Owner("visit_visa", v.id, v.ref, v.code, v.full_name, sub, None, visit=v)


def owner_of(db: Session, p: Principal, kind: str, owner_id: int) -> Owner:
    if kind == "employee":
        return employee_owner(emp_svc.get(db, p, owner_id))
    v = db.get(VisitVisa, owner_id)
    if v is None or not visit_check(db, p)(v):
        raise not_found("Visit visa person")
    return visit_owner(v)


def _owner_filter(o: Owner) -> ColumnElement[bool]:
    return StoredFile.employee_id == o.id if o.kind == "employee" else StoredFile.visit_visa_id == o.id


def _for_kind(t: FileType, kind: str) -> bool:
    return t.for_employee if kind == "employee" else t.for_visit_visa


def _in_folder(t: FileType, o: Owner) -> bool:
    """E-Visa (S, 2026-12-23): the visa and the other employee documents arrive, so the folder also has their types."""
    if o.visit is not None and o.visit.stage == "e_visa":
        return t.for_employee or t.for_visit_visa
    return _for_kind(t, o.kind)


def _required(t: FileType, o: Owner) -> bool:
    if o.visit is not None and o.visit.stage == "e_visa":
        uae_only = t.linked_doc in ("residence_visa", "work_permit") and not uae_papers(o.visit.country)
        return t.required and t.for_employee and not uae_only
    return t.required and _for_kind(t, o.kind)


def evisa_papers(db: Session, v: VisitVisa) -> tuple[list[S.VisitNeed], list[str]]:
    """What must be uploaded before someone at the E-Visa stage is made an employee (S, 2026-12-23): every required
    document that has an expiry date, with its number. Then the other required documents still missing; those can
    come later. A number typed on the visit visa record or the detail form counts when the copy has none."""
    o = visit_owner(v)
    form = v.joining_form or {}
    typed = {
        "passport": v.passport_number,
        "residence_visa": form.get("visa_number", ""),
        "emirates_id": form.get("emirates_id_number", ""),
    }
    have = {f.file_type_id: f for f in _ready(db, o) if f.is_current}
    needs: list[S.VisitNeed] = []
    later: list[str] = []
    for t in db.scalars(
        select(FileType).where(FileType.is_active.is_(True)).order_by(FileType.sort_order, FileType.name)
    ):
        if not _required(t, o):
            continue
        f = have.get(t.id)
        if not t.has_expiry:
            if f is None:
                later.append(t.name)
            continue
        number = ((f.doc_number if f else "") or typed.get(t.linked_doc or "", "") or "").strip()
        detail = "Not uploaded yet" if f is None else "Number missing" if t.has_number and not number else ""
        needs.append(
            S.VisitNeed(
                key=t.code, label=t.name, done=not detail, detail=detail, doc_type=t.linked_doc, number=number,
                expiry_date=f.expiry_date if f else None,
            )
        )  # fmt: skip
    return needs, later


def may_open(p: Principal, t: FileType) -> bool:
    return p.can("files.view") and (not t.is_private or p.can("files.private"))


# ---------------------------------------------------------------- naming
def patterns(db: Session) -> dict[str, str]:
    row = db.get(AppSetting, NAMING_KEY)
    got = row.value if row is not None and isinstance(row.value, dict) else {}
    return {k: str(got.get(k) or F.DEFAULT_PATTERNS[k]) for k in F.PATTERN_KEYS}


def save_patterns(db: Session, p: Principal, body: S.FileNamingIn) -> dict[str, str]:
    new = {"with_expiry": body.with_expiry, "without_expiry": body.without_expiry}
    for k, v in new.items():
        problem = F.check_pattern(v)
        if problem:
            raise invalid(problem, {"field": "withExpiry" if k == "with_expiry" else "withoutExpiry"})
    row = db.get(AppSetting, NAMING_KEY)
    before = patterns(db)
    if row is None:
        db.add(AppSetting(key=NAMING_KEY, value=new, updated_by=p.id))
    else:
        row.value, row.updated_by = new, p.id
    db.flush()
    audit.record(
        db, p.id, "update", "app_setting", None, before=before, after=new, label="File naming", area="Documents"
    )
    return new


def examples(pats: dict[str, str]) -> dict[str, str]:
    t = today()
    with_exp = F.NameParts("SPE097", "Yash Lalith", "PASSPORT", "N1234567", t.replace(year=t.year + 5), None, t)
    without = F.NameParts("SPE097", "Yash Lalith", "CONTRACT", "", None, None, t)
    return {
        "with_expiry": F.file_name(pats["with_expiry"], with_exp, "pdf"),
        "without_expiry": F.file_name(pats["without_expiry"], without, "pdf"),
    }


def successors(files: list[StoredFile]) -> dict[int, tuple[date, str]]:
    """For each replaced file: the day the newer file came and why (renewal or correction)."""
    return {
        f.replaces_id: (f.uploaded_on, "correction" if f.reason == "correction" else "renewal")
        for f in files
        if f.replaces_id
    }


def display_names(files: list[StoredFile], o: Owner, pats: dict[str, str]) -> dict[int, str]:
    """Names for one owner's files. The 2nd, 3rd ... current file of a type that holds several gets _2, _3. An
    older file's name says when it was replaced (the day the newer one was uploaded) and its expiry."""
    out: dict[int, str] = {}
    seen: dict[int, int] = {}
    after = successors(files)
    for f in sorted(files, key=lambda x: x.id):
        t = f.file_type
        parts = F.NameParts(o.code, o.name, t.code, f.doc_number, f.expiry_date, f.issue_date, f.uploaded_on)
        ext = F.CONTENT_TYPES.get(f.content_type, "bin")
        pattern = F.pattern_for(pats, f.expiry_date is not None)
        if f.is_current:
            seen[t.id] = seen.get(t.id, 0) + 1
            n = seen[t.id]
            out[f.id] = F.file_name(pattern, parts, ext, index=n if n > 1 else None)
        elif f.id in after:
            on, how = after[f.id]
            label = "WRONG-FILE" if how == "correction" else "RENEWED"
            out[f.id] = F.file_name(pattern, parts, ext, replaced_on=on, replaced_label=label)
        else:
            out[f.id] = F.file_name(pattern, parts, ext, version=f.version)
    taken: dict[str, int] = {}
    for f in sorted(files, key=lambda x: x.id):  # two older files with the same name: tell them apart
        if not f.is_current and f.id in after:
            taken[out[f.id]] = taken.get(out[f.id], 0) + 1
    for f in files:
        if not f.is_current and taken.get(out[f.id], 0) > 1:
            stem, ext = out[f.id].rsplit(".", 1)
            out[f.id] = f"{stem}_v{f.version}.{ext}"
    return out


# ---------------------------------------------------------------- output
def _level(f: StoredFile) -> str | None:
    if f.expiry_date is None:
        return None
    days = (f.expiry_date - today()).days
    return "expired" if days < 0 else "soon" if days <= F.EXPIRY_WARN_DAYS else "ok"


def _can_remove(p: Principal, f: StoredFile) -> bool:
    if f.status != "ready" or not p.can("files.upload") or not may_open(p, f.file_type):
        return False
    if not f.is_current and not p.is_admin:  # an older version stays as the record of what was replaced
        return False
    return p.is_admin or now_utc() - f.created_at <= timedelta(hours=F.REMOVE_HOURS)


def _users(db: Session, files: list[StoredFile]) -> dict[int, str]:
    ids = {f.uploaded_by for f in files if f.uploaded_by}
    if not ids:
        return {}
    return {u.id: u.full_name for u in db.scalars(select(User).where(User.id.in_(ids)))}


def file_out(
    p: Principal,
    f: StoredFile,
    name: str,
    users: dict[int, str],
    after: dict[int, tuple[date, str]] | None = None,
) -> S.StoredFileOut:
    replaced = (after or {}).get(f.id) if not f.is_current else None
    return S.StoredFileOut(
        id=f.id,
        file_type_id=f.file_type_id,
        type_code=f.file_type.code,
        type_name=f.file_type.name,
        display_name=name,
        original_name=f.original_name,
        content_type=f.content_type,
        size_bytes=f.size_bytes,
        version=f.version,
        is_current=f.is_current,
        doc_number=f.doc_number,
        issue_date=f.issue_date,
        expiry_date=f.expiry_date,
        expiry_level=_level(f),
        note=f.note,
        reason=f.reason,
        renewed_on=f.renewed_on,
        replaced_on=replaced[0] if replaced else None,
        replaced_how=replaced[1] if replaced else None,
        has_preview=f.preview_key is not None or f.content_type.startswith("image/"),
        preview_url=thumb_url(get_storage(), f.preview_key, f.storage_key, f.content_type)
        if f.status == "ready"
        else None,
        status=f.status,
        uploaded_on=f.uploaded_on,
        uploaded_by_name=users.get(f.uploaded_by or 0, ""),
        can_remove=_can_remove(p, f),
    )


def _type_out(t: FileType) -> S.FileTypeOut:
    return S.FileTypeOut.model_validate(t)


def _ready(db: Session, o: Owner) -> list[StoredFile]:
    return list(db.scalars(select(StoredFile).where(_owner_filter(o), StoredFile.status == "ready")))


def folder(db: Session, p: Principal, o: Owner) -> S.FolderOut:
    files = _ready(db, o)
    names = display_names(files, o, patterns(db))
    after = successors(files)
    users = _users(db, files)
    used = {f.file_type_id for f in files}
    types = [
        t
        for t in db.scalars(select(FileType).order_by(FileType.sort_order, FileType.name))
        if (t.is_active and _in_folder(t, o)) or t.id in used
    ]
    out: list[S.FolderTypeOut] = []
    missing: list[str] = []
    required = uploaded = 0
    for t in types:
        mine = [f for f in files if f.file_type_id == t.id]
        current = sorted((f for f in mine if f.is_current), key=lambda f: f.id)
        older = sorted((f for f in mine if not f.is_current), key=lambda f: f.id, reverse=True)
        is_missing = _required(t, o) and not current
        if _required(t, o):
            required += 1
            uploaded += 0 if is_missing else 1
        if is_missing:
            missing.append(t.name)
        hidden = not may_open(p, t)
        out.append(
            S.FolderTypeOut(
                type=_type_out(t),
                files=[] if hidden else [file_out(p, f, names[f.id], users, after) for f in current],
                older=[] if hidden else [file_out(p, f, names[f.id], users, after) for f in older],
                missing=is_missing,
                hidden=hidden,
            )
        )
    return S.FolderOut(
        kind=o.kind,
        id=o.id,
        ref=o.ref,
        code=o.code,
        name=o.name,
        subtitle=o.subtitle,
        can_upload=p.can("files.upload"),
        number_needed=o.visit is not None and o.visit.stage == "e_visa",
        uploaded=uploaded,
        required=required,
        missing=missing,
        types=out,
    )


# ---------------------------------------------------------------- upload
def start(db: Session, p: Principal, o: Owner, body: S.FileStartIn) -> tuple[StoredFile, str]:
    t = db.get(FileType, body.file_type_id)
    if t is None or not t.is_active or not _in_folder(t, o):
        raise invalid("Choose a document type for this folder.", {"field": "fileTypeId"})
    if not may_open(p, t):
        raise forbidden("This document is private. Your role does not open private files.")
    ext = F.CONTENT_TYPES.get(body.content_type)
    if ext is None:
        raise invalid(f"Upload a {F.ACCEPT_LABEL} file.", {"field": "contentType"})
    if body.size > F.MAX_BYTES:
        raise invalid(f"The file is larger than {F.MAX_BYTES // (1024 * 1024)} MB.", {"field": "size"})
    if body.preview_size is not None and (ext == "pdf" or body.preview_size > F.PREVIEW_MAX_BYTES):
        raise invalid("The preview is too large.", {"field": "previewSize"})
    if t.has_expiry and body.expiry_date is None:
        raise invalid(f"Enter the expiry date of the {t.name.lower()}.", {"field": "expiryDate"})
    if t.has_number and not body.doc_number.strip() and o.visit is not None and o.visit.stage == "e_visa":
        raise invalid(f"Enter the number of the {t.name.lower()}.", {"field": "docNumber"})
    if body.issue_date and body.expiry_date and body.expiry_date <= body.issue_date:
        raise invalid("The expiry date must be after the issue date.", {"field": "expiryDate"})
    replaces: StoredFile | None = None
    if body.replaces_id is not None:
        replaces = db.get(StoredFile, body.replaces_id)
        if replaces is None or replaces.file_type_id != t.id or replaces.status != "ready" or not replaces.is_current:
            raise invalid("The file to replace is not a current file of this document.", {"field": "replacesId"})
        if (o.kind == "employee" and replaces.employee_id != o.id) or (
            o.kind == "visit_visa" and replaces.visit_visa_id != o.id
        ):
            raise invalid("The file to replace is not in this folder.", {"field": "replacesId"})
    reason, base = _reason(db, o, t, body, replaces)
    renewed_on = None
    if reason == "renewal":
        renewed_on = body.renewed_on or today()
        if renewed_on > today():
            raise invalid("The renewal date cannot be in the future.", {"field": "renewedOn"})
        later_than = [d for d in (base.expiry_date if base else None, _linked_expiry(o, t)) if d is not None]
        if t.has_expiry and body.expiry_date is not None and later_than and body.expiry_date <= max(later_than):
            raise invalid(
                f"The new expiry date must be later than the current one ({max(later_than):%d %b %Y}).",
                {"field": "expiryDate"},
            )
    # readable name in the bucket, the same name the app gives it today (S, 2026-12-18)
    expiry = body.expiry_date if t.has_expiry else None
    parts = F.NameParts(
        o.code, o.name, t.code, body.doc_number if t.has_number else "", expiry,
        body.issue_date if t.has_expiry else None, today(),
    )  # fmt: skip
    name = F.file_name(F.pattern_for(patterns(db), expiry is not None), parts, "x")[:-2]
    key = archive.new_key(storage_folder(o.kind, o.code, o.id), name, body.content_type)
    f = StoredFile(
        file_type_id=t.id,
        employee_id=o.id if o.kind == "employee" else None,
        visit_visa_id=o.id if o.kind == "visit_visa" else None,
        replaces_id=replaces.id if replaces else None,
        doc_number=body.doc_number if t.has_number else "",
        issue_date=body.issue_date if t.has_expiry else None,
        expiry_date=body.expiry_date if t.has_expiry else None,
        note=body.note,
        reason=reason,
        renewed_on=renewed_on,
        storage_key=key,
        preview_key=F.preview_key(key, body.preview_size),
        original_name=body.file_name,
        content_type=body.content_type,
        size_bytes=body.size,
        status="uploading",
        uploaded_on=today(),
        uploaded_by=p.id,
    )
    db.add(f)
    db.flush()
    db.refresh(f)
    return f, ext


def _current(db: Session, o: Owner, t: FileType) -> StoredFile | None:
    return db.scalar(
        select(StoredFile)
        .where(_owner_filter(o), StoredFile.file_type_id == t.id, StoredFile.status == "ready")
        .where(StoredFile.is_current.is_(True))
        .order_by(StoredFile.id.desc())
        .limit(1)
    )


def _reason(
    db: Session, o: Owner, t: FileType, body: S.FileStartIn, replaces: StoredFile | None
) -> tuple[str, StoredFile | None]:
    """Why this file comes, and the file it takes the place of (S, 2026-12-12: a new file comes for a renewal or
    because the one there is wrong). A document's first copy is "new"."""
    if t.multiple:
        if replaces is None:
            if body.reason != "new":
                raise invalid("Choose the file to replace.", {"field": "replacesId"})
            return "new", None
        return ("renewal" if body.reason == "renewal" else "correction"), replaces
    current = _current(db, o, t)
    if current is None:  # nothing uploaded yet: a renewal still counts as one (the passport record is renewed)
        return ("renewal" if body.reason == "renewal" else "new"), None
    if body.reason == "new":
        raise invalid(
            f"This folder already has a {t.name.lower()}. Use Renew for a renewed document, or Wrong file to put "
            "the right file in its place.",
            {"field": "reason"},
        )
    return body.reason, current


def _linked_expiry(o: Owner, t: FileType) -> date | None:
    if o.employee is None or not t.linked_doc:
        return None
    d = docs.find(o.employee, t.linked_doc)
    return d.expiry_date if d else None


def targets(f: StoredFile) -> tuple[S.UploadTargetOut, S.UploadTargetOut | None]:
    st = get_storage()
    main = st.upload_target(f.storage_key, f.content_type, F.MAX_BYTES)
    prev = st.upload_target(f.preview_key, "image/jpeg", F.PREVIEW_MAX_BYTES) if f.preview_key else None
    return (
        S.UploadTargetOut(url=main.url, method=main.method, headers=main.headers),
        S.UploadTargetOut(url=prev.url, method=prev.method, headers=prev.headers) if prev else None,
    )


def get_file(db: Session, p: Principal, file_id: int) -> tuple[StoredFile, Owner]:
    f = db.get(StoredFile, file_id)
    if f is None or f.status == "removed":
        raise not_found("File")
    if f.employee_id is not None:
        e = db.get(Employee, f.employee_id)
        if e is None or not p.sees_person(e):
            raise not_found("File")
        return f, employee_owner(e)
    v = db.get(VisitVisa, f.visit_visa_id)
    if v is None or not visit_check(db, p)(v):
        raise not_found("File")
    return f, visit_owner(v)


def _bad_upload(db: Session, f: StoredFile, message: str) -> AppError:
    st = get_storage()
    for k in (f.storage_key, f.preview_key):
        if k:
            st.delete(k)
    db.delete(f)
    db.flush()
    return invalid(message)


def finish(db: Session, p: Principal, f: StoredFile, o: Owner) -> StoredFile:
    if f.status != "uploading":
        raise invalid("This upload is already finished.")
    if f.uploaded_by != p.id and not p.is_admin:
        raise forbidden()
    st = get_storage()
    size = st.size(f.storage_key)
    if size is None:
        raise invalid("The file has not arrived yet. Please upload it again.")
    if size != f.size_bytes or size > F.MAX_BYTES:
        raise _bad_upload(db, f, "The file did not arrive complete. Please upload it again.")
    kind = F.sniff(st.head_bytes(f.storage_key))
    if kind is None or kind != F.CONTENT_TYPES.get(f.content_type):
        raise _bad_upload(db, f, f"This is not a {F.ACCEPT_LABEL} file.")
    if f.preview_key:
        psize = st.size(f.preview_key)
        if (
            psize is None
            or psize > F.PREVIEW_MAX_BYTES
            or F.sniff(st.head_bytes(f.preview_key)) not in ("jpg", "png", "webp")
        ):
            if psize is not None:
                st.delete(f.preview_key)
            f.preview_key = None
    t = f.file_type
    same = select(StoredFile).where(
        _owner_filter(o), StoredFile.file_type_id == t.id, StoredFile.status == "ready", StoredFile.id != f.id
    )
    if t.multiple:
        old = db.get(StoredFile, f.replaces_id) if f.replaces_id else None
        if old is not None and old.is_current:
            old.is_current = False
            f.version = old.version + 1
    else:
        current = db.scalars(same.where(StoredFile.is_current.is_(True))).all()
        top = db.scalar(
            select(func.max(StoredFile.version)).where(
                _owner_filter(o), StoredFile.file_type_id == t.id, StoredFile.id != f.id
            )
        )
        for c in current:
            c.is_current = False
        f.replaces_id = current[0].id if current else None
        f.version = (top or 0) + 1
    f.is_current = True
    f.status = "ready"
    db.flush()
    _rename_replaced(db, o, f)
    if o.employee is not None and t.linked_doc and f.expiry_date is not None:
        _sync_document(db, p, o.employee, t.linked_doc, f)
    audit.record(
        db,
        p.id,
        "upload",
        "stored_file",
        f.id,
        o.company_id,
        after={
            "type": t.code,
            "version": f.version,
            "number": f.doc_number,
            "expiry": f.expiry_date.isoformat() if f.expiry_date else None,
        },
        label=f"{t.name} of {o.code} {o.name}",
        area="Documents",
    )
    return f


def _sync_document(db: Session, p: Principal, e: Employee, doc_type: str, f: StoredFile) -> None:
    """Keep the passport / ID record (expiry reminders) in step with the newest upload: a renewal is recorded as
    a renewal (kept in the renewal history); a first copy or a corrected file corrects the record."""
    assert f.expiry_date is not None
    existing = docs.find(e, doc_type)
    if existing is not None and f.reason == "renewal" and f.expiry_date > existing.expiry_date:
        docs.renew(
            db,
            p,
            e,
            doc_type,
            S.DocumentRenewIn(
                new_expiry=f.expiry_date,
                new_number=f.doc_number,
                renewed_on=f.renewed_on,
                note=f.note or "Renewed copy uploaded",
            ),
        )
        return
    number = f.doc_number or (existing.doc_number if existing else "")
    if existing is None or f.expiry_date != existing.expiry_date or number != existing.doc_number:
        docs.put(db, p, e, doc_type, S.DocumentPut(doc_number=number, expiry_date=f.expiry_date))


# ---------------------------------------------------------------- open and remove
def link(db: Session, p: Principal, f: StoredFile, o: Owner, download: bool, preview: bool) -> S.FileLinkOut:
    if f.status != "ready":
        raise not_found("File")
    if not may_open(p, f.file_type):
        raise forbidden("This document is private. Your role does not open private files.")
    siblings = _ready(db, o)
    name = display_names(siblings, o, patterns(db)).get(f.id) or f"file-{f.id}"
    st = get_storage()
    if preview:
        url = thumb_url(st, f.preview_key, f.storage_key, f.content_type)
        if url is None:
            raise not_found("Preview")
        return S.FileLinkOut(url=url, file_name=name)
    audit.record(
        db,
        p.id,
        "download" if download else "view",
        "stored_file",
        f.id,
        o.company_id,
        label=f"{name} ({o.code} {o.name})",
        area="Documents",
    )
    return S.FileLinkOut(url=st.open_url(f.storage_key, f.content_type, name, download), file_name=name)


def remove(db: Session, p: Principal, f: StoredFile, o: Owner, note: str) -> None:
    if not _can_remove(p, f):
        raise forbidden(
            f"A file can be removed within {F.REMOVE_HOURS} hours of upload; after that only the System Administrator "
            "can remove it."
        )
    was_current = f.is_current
    # kept in the bucket under deleted/ with a readable name (S, 2026-12-18), never deleted
    name = display_names([f], o, patterns(db))[f.id]
    kept = archive.keep(db, get_storage(), f.storage_key, name.rsplit(".", 1)[0], f.content_type, f.preview_key)
    if kept:
        f.storage_key = kept
    f.preview_key = None
    f.status, f.is_current = "removed", False
    f.removed_by, f.removed_at, f.remove_note = p.id, now_utc(), note
    if was_current and f.replaces_id:
        prev = db.get(StoredFile, f.replaces_id)
        if prev is not None and prev.status == "ready":
            prev.is_current = True
    db.flush()
    audit.record(
        db,
        p.id,
        "remove",
        "stored_file",
        f.id,
        o.company_id,
        after={"type": f.file_type.code, "note": note},
        label=f"{f.file_type.name} of {o.code} {o.name}",
        area="Documents",
    )


def storage_folder(kind: str, code: str, owner_id: int) -> str:
    """Folder in the storage (S, 2026-12-12): named by the emp no or visit visa code, e.g. employees/SPE121.
    Falls back to the database id only if the code has no usable characters."""
    seg = re.sub(r"[^A-Za-z0-9_-]", "", code or "")
    return f"{'employees' if kind == 'employee' else 'visit_visas'}/{seg or owner_id}"


def _rename_replaced(db: Session, o: Owner, f: StoredFile) -> None:
    """The copy this upload replaced gets its "older" name in the bucket too: ..._RENEWED-date or
    ..._WRONG-FILE-date (S, 2026-12-18)."""
    if f.replaces_id is None:
        return
    files = list(db.scalars(select(StoredFile).where(_owner_filter(o), StoredFile.status == "ready")))
    old = next((x for x in files if x.id == f.replaces_id), None)
    if old is None or old.is_current:
        return
    name = display_names(files, o, patterns(db))[old.id].rsplit(".", 1)[0]
    old.storage_key, old.preview_key = archive.rename(
        db, get_storage(), old.storage_key, name, old.content_type, old.preview_key
    )
    db.flush()


def move_to_employee(db: Session, visit_visa_id: int, employee_id: int) -> None:
    """Make employee: the visit visa person's files go into the new employee's folder, in the database and in
    the storage (copied now, the old copies deleted once the change is saved)."""
    e = db.get(Employee, employee_id)
    v = db.get(VisitVisa, visit_visa_id)
    folder = storage_folder("employee", e.emp_no if e else "", employee_id)
    storage = get_storage()
    old: list[str] = []
    for f in db.scalars(select(StoredFile).where(StoredFile.visit_visa_id == visit_visa_id)):
        f.employee_id = employee_id
        if f.status != "ready" or f.storage_key.startswith(folder + "/"):
            continue
        base = f.storage_key.rsplit("/", 1)[-1]
        if v is not None and e is not None and v.code:  # SPV203_PASSPORT_... becomes SPE170_PASSPORT_...
            base = base.replace(v.code.upper(), e.emp_no.upper(), 1)
        new_key = f"{folder}/{base}"
        try:
            storage.copy(f.storage_key, new_key)
            if f.preview_key:
                storage.copy(f.preview_key, f"{new_key}-p")
        except Exception:  # the file stays where it is; its key still works
            log.warning("could not move %s to %s", f.storage_key, new_key, exc_info=True)
            continue
        old += [f.storage_key] + ([f.preview_key] if f.preview_key else [])
        f.storage_key, f.preview_key = new_key, (f"{new_key}-p" if f.preview_key else None)
    db.flush()

    def _drop_old(_: Session) -> None:
        for k in old:
            try:
                storage.delete(k)
            except Exception:  # pragma: no cover - a leftover copy does no harm
                log.warning("could not delete the old copy %s", k, exc_info=True)

    if old:
        event.listen(db, "after_commit", _drop_old, once=True)


# ---------------------------------------------------------------- list of folders
def folders(
    db: Session,
    p: Principal,
    kind: str,
    company_id: int | None,
    q: str | None,
    status: str | None,
    missing_only: bool,
    page: int,
    size: int,
) -> S.Page[S.FolderSummaryOut]:
    types = list(db.scalars(select(FileType).where(FileType.is_active.is_(True))))
    required: dict[int, dict[int, str]] = {}  # by person: at the E-Visa stage more is needed
    owners: list[tuple[int, str, str, str, str, str]] = []  # id, code, name, subtitle, status, ref
    if kind == "employee":
        stmt = emp_svc.filtered(scope(p, company_id), q, status=status or None).order_by(Employee.emp_no)
        for e in db.scalars(stmt).unique():
            sub = " · ".join(x for x in (e.designation, e.company.name if e.company else "") if x)
            owners.append((e.id, e.emp_no, e.full_name, sub, e.status, e.ref))
        everyone = {t.id: t.name for t in types if t.required and t.for_employee}
        required = {o[0]: everyone for o in owners}
        col = StoredFile.employee_id
    else:
        vstmt = select(VisitVisa).order_by(VisitVisa.code)
        if q:
            like = f"%{q.lower()}%"
            vstmt = vstmt.where(func.lower(VisitVisa.full_name).like(like) | func.lower(VisitVisa.code).like(like))
        vstmt = vstmt.where(VisitVisa.stage.in_([status] if status else VISIT_ACTIVE))
        ok = visit_check(db, p)
        for v in (x for x in db.scalars(vstmt) if ok(x)):
            person = visit_owner(v)
            required[v.id] = {t.id: t.name for t in types if _required(t, person)}
            stage = f"E-Visa, {v.emp_no}" if v.stage == "e_visa" else ""
            sub = " · ".join(x for x in (stage, v.designation, v.company) if x)
            owners.append((v.id, v.code, v.full_name, sub, v.stage, v.ref))
        col = StoredFile.visit_visa_id
    ids = [o[0] for o in owners]
    have: dict[int, set[int]] = {i: set() for i in ids}
    counts: dict[int, int] = dict.fromkeys(ids, 0)
    expiring: dict[int, int] = dict.fromkeys(ids, 0)
    if ids:
        soon = today() + timedelta(days=F.EXPIRY_WARN_DAYS)
        rows = db.execute(
            select(col, StoredFile.file_type_id, StoredFile.expiry_date).where(
                col.in_(ids), StoredFile.status == "ready", StoredFile.is_current.is_(True)
            )
        )
        for oid, tid, exp in rows:
            if oid is None:
                continue
            have[oid].add(tid)
            counts[oid] += 1
            if exp is not None and exp <= soon:
                expiring[oid] += 1
    items: list[S.FolderSummaryOut] = []
    for oid, code, name, sub, st, ref in owners:
        miss = [n for tid, n in required[oid].items() if tid not in have[oid]]
        if missing_only and not miss:
            continue
        items.append(
            S.FolderSummaryOut(
                kind=kind,
                id=oid,
                ref=ref,
                code=code,
                name=name,
                subtitle=sub,
                status=st,
                files=counts[oid],
                uploaded=len(required[oid]) - len(miss),
                required=len(required[oid]),
                missing=miss,
                expiring=expiring[oid],
            )
        )
    total = len(items)
    start_at = (page - 1) * size
    return S.Page(items=items[start_at : start_at + size], total=total, page=page, size=size)


# ---------------------------------------------------------------- document types
def save_type(db: Session, p: Principal, t: FileType | None, data: dict[str, Any]) -> FileType:
    if "code" in data and data["code"]:
        data["code"] = F.clean(data["code"])
    if "linked_doc" in data and data["linked_doc"] == "":
        data["linked_doc"] = None
    before = audit.snap(t) if t is not None else None
    if t is None:
        t = FileType(created_by=p.id, updated_by=p.id, **data)
        db.add(t)
    else:
        for k, v in data.items():
            setattr(t, k, v)
        t.updated_by = p.id
    db.flush()
    audit.record(
        db,
        p.id,
        "create" if before is None else "update",
        "file_type",
        t.id,
        before=before,
        after=audit.snap(t),
        label=t.name,
        area="Documents",
    )
    return t


def keep_for_visit(db: Session, v: VisitVisa) -> None:
    """Before a visit visa person is deleted: their documents are kept in the bucket under deleted/ (S, 2026-12-18);
    the records go with the person (a file must belong to someone). Unfinished uploads are deleted."""
    o = visit_owner(v)
    st = get_storage()
    files = list(db.scalars(select(StoredFile).where(StoredFile.visit_visa_id == v.id)))
    names = display_names([f for f in files if f.status != "uploading"], o, patterns(db))
    for f in files:
        if f.status == "uploading":
            for k in (f.storage_key, f.preview_key):
                if k:
                    st.delete(k)
            db.delete(f)
            continue
        if f.status != "removed":  # a removed one is in deleted/ already
            archive.keep(db, st, f.storage_key, names[f.id].rsplit(".", 1)[0], f.content_type, f.preview_key)
        db.delete(f)
    db.flush()
