"""Trade licenses (S, 2026-12-14): the group's trade licenses, each with the documents kept with it (the license
itself, establishment card, Ejari, insurance, ISO certificates ...) and their expiry dates. A copy is uploaded with
its expiry date; once a copy exists the expiry date changes only by renewing: a later expiry date and the new copy
(older copies are kept). Cards of a person kept on the same list (customs card, PRO card) are kind 'card'.
Stored in licenses/<ref>/ in the same storage as the other documents."""

from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import schemas as S
from app.clock import today
from app.deps import Principal
from app.errors import AppError, conflict, forbidden, invalid, not_found
from app.models import License, LicenseDocument, LicenseExtraFile, LicenseFile
from app.rules import file_rules as F
from app.rules import leave_rules as R
from app.services import archive, audit, employees
from app.services.storage import Storage, get_storage


# ---------------------------------------------------------------- reading
def _extra_out(x: LicenseExtraFile, label: str, n: int, users: dict[int, str]) -> S.LicenseExtraOut:
    st = get_storage()
    ext = F.CONTENT_TYPES.get(x.content_type, "bin")
    return S.LicenseExtraOut(
        id=x.id, original_name=x.original_name, content_type=x.content_type, size_bytes=x.size_bytes,
        url=st.open_url(x.storage_key, x.content_type, f"{label}_EXTRA-{n}.{ext}", False),
        preview_url=st.open_url(x.preview_key, "image/jpeg", "preview.jpg", False) if x.preview_key else None,
        uploaded_by=users.get(x.uploaded_by) if x.uploaded_by else None, uploaded_at=x.created_at,
    )  # fmt: skip


def _file_out(
    f: LicenseFile, label: str, users: dict[int, str], extras: list[LicenseExtraFile] | None = None
) -> S.LicenseFileOut:
    st = get_storage()
    ext = F.CONTENT_TYPES.get(f.content_type, "bin")
    when = f"_EXP-{f.expiry_date:%Y-%m-%d}" if f.expiry_date else ""
    mine = extras or []
    return S.LicenseFileOut(
        id=f.id, is_current=f.is_current, expiry_date=f.expiry_date, note=f.note, original_name=f.original_name,
        content_type=f.content_type, size_bytes=f.size_bytes,
        url=st.open_url(f.storage_key, f.content_type, f"{label}{when}.{ext}", False),
        preview_url=st.open_url(f.preview_key, "image/jpeg", "preview.jpg", False) if f.preview_key else None,
        uploaded_by=users.get(f.uploaded_by) if f.uploaded_by else None, uploaded_at=f.created_at,
        extras=[_extra_out(x, f"{label}{when}", i, users) for i, x in enumerate(mine, start=1)],
        extras_left=max(0, F.LICENSE_MAX_EXTRAS - len(mine)) if f.is_current else 0,
    )  # fmt: skip


def _label(lic: License, doc: LicenseDocument) -> str:
    return "".join(c if c.isalnum() else "_" for c in f"{lic.name} {doc.name}").strip("_")[:120]


def outs(db: Session, rows: list[License]) -> list[S.LicenseOut]:
    doc_ids = [d.id for lic in rows for d in lic.documents]
    files = (
        list(
            db.scalars(
                select(LicenseFile)
                .where(LicenseFile.document_id.in_(doc_ids), LicenseFile.status == "ready")
                .order_by(LicenseFile.id.desc())
            )
        )
        if doc_ids
        else []
    )
    extras: dict[int, list[LicenseExtraFile]] = {}
    if files:
        for x in db.scalars(
            select(LicenseExtraFile)
            .where(LicenseExtraFile.file_id.in_([f.id for f in files]), LicenseExtraFile.status == "ready")
            .order_by(LicenseExtraFile.id)
        ):
            extras.setdefault(x.file_id, []).append(x)
    users = employees.user_names(
        db, {f.uploaded_by for f in files} | {x.uploaded_by for xs in extras.values() for x in xs}
    )
    now = today()
    out = []
    for lic in rows:
        docs = []
        for d in lic.documents:
            mine = [f for f in files if f.document_id == d.id]
            cur = next((f for f in mine if f.is_current), None)
            left, level = R.license_status(d.expiry_date, now)
            docs.append(
                S.LicenseDocumentOut(
                    id=d.id, name=d.name, expiry_date=d.expiry_date, days_left=left, level=level, note=d.note,
                    position=d.position, missing=cur is None,
                    current=_file_out(cur, _label(lic, d), users, extras.get(cur.id)) if cur else None,
                    older=[_file_out(f, _label(lic, d), users, extras.get(f.id)) for f in mine if f is not cur],
                )
            )  # fmt: skip
        out.append(
            S.LicenseOut(
                id=lic.id, ref=lic.ref, name=lic.name, kind=lic.kind, holder=lic.holder, note=lic.note,
                position=lic.position, documents=docs,
                attention=sum(1 for x in docs if x.level in ("expired", "soon")),
            )
        )  # fmt: skip
    return out


def all_licenses(db: Session) -> list[License]:
    return list(db.scalars(select(License).order_by(License.position, License.id)))


def listing(db: Session, p: Principal) -> S.LicenseList:
    items = outs(db, all_licenses(db))
    return S.LicenseList(
        licenses=items,
        can_manage=p.can("licenses.manage"),
        warn_days=R.LICENSE_WARN_DAYS,
        attention=sum(x.attention for x in items),
        missing=sum(1 for x in items for d in x.documents if d.missing),
        max_extras=F.LICENSE_MAX_EXTRAS,
    )


def get(db: Session, lic_id: int) -> License:
    lic = db.get(License, lic_id)
    if lic is None:
        raise not_found("License")
    return lic


def get_document(db: Session, doc_id: int) -> tuple[LicenseDocument, License]:
    d = db.get(LicenseDocument, doc_id)
    if d is None:
        raise not_found("Document")
    return d, d.license


def has_copy(db: Session, doc_id: int) -> bool:
    q = select(LicenseFile.id).where(
        LicenseFile.document_id == doc_id, LicenseFile.status == "ready", LicenseFile.is_current.is_(True)
    )
    return db.scalar(q.limit(1)) is not None


# ---------------------------------------------------------------- licenses and documents
def _unique(db: Session, what: str) -> AppError:
    db.rollback()
    return conflict(f"{what} already exists.")


def create(db: Session, p: Principal, body: S.LicenseIn) -> License:
    pos = (db.scalar(select(func.max(License.position))) or 0) + 1
    lic = License(
        name=body.name.strip(), kind=body.kind, holder=body.holder.strip(), note=body.note.strip(), position=pos,
        created_by=p.id, updated_by=p.id,
    )  # fmt: skip
    db.add(lic)
    try:
        db.flush()
    except IntegrityError:
        raise _unique(db, f"A license named {body.name.strip()}") from None
    audit.record(db, p.id, "create", "license", lic.id, after=audit.snap(lic), label=f"Trade license {lic.name} added")
    return lic


def update(db: Session, p: Principal, lic: License, body: S.LicensePatch) -> License:
    before = audit.snap(lic)
    changes = body.model_dump(exclude_unset=True)
    for k, v in changes.items():
        if v is not None:
            setattr(lic, k, v.strip() if isinstance(v, str) else v)
    lic.updated_by = p.id
    try:
        db.flush()
    except IntegrityError:
        raise _unique(db, "A license with this name") from None
    audit.record(
        db, p.id, "update", "license", lic.id, before=before, after=audit.snap(lic), label=f"{lic.name} changed"
    )
    return lic


def _drop_files(db: Session, doc_ids: list[int]) -> None:
    if not doc_ids:
        return
    st = get_storage()
    files = list(db.scalars(select(LicenseFile).where(LicenseFile.document_id.in_(doc_ids))))
    by_id = {f.id: f for f in files}
    if files:
        for x in db.scalars(select(LicenseExtraFile).where(LicenseExtraFile.file_id.in_(list(by_id)))):
            _keep_or_delete(db, st, x, f"{_copy_name(db, by_id[x.file_id])}_EXTRA_{x.original_name.rsplit('.', 1)[0]}")
    for f in files:
        _keep_or_delete(db, st, f, _copy_name(db, f))


def _copy_name(db: Session, f: LicenseFile) -> str:
    d = db.get(LicenseDocument, f.document_id)
    assert d is not None
    exp = f"_EXP-{f.expiry_date.isoformat()}" if f.expiry_date else ""
    return f"{d.license.name}_{d.name}{exp}{'' if f.is_current else '_OLD-COPY'}"


def _rename_old_copy(db: Session, old: LicenseFile) -> None:
    """A copy replaced by a renewal says so in the bucket too, and so do its extra documents (S, 2026-12-18)."""
    st, name = get_storage(), f"{_copy_name(db, old)}_RENEWED-{today().isoformat()}"
    old.storage_key, old.preview_key = archive.rename(db, st, old.storage_key, name, old.content_type, old.preview_key)
    for x in db.scalars(
        select(LicenseExtraFile).where(LicenseExtraFile.file_id == old.id, LicenseExtraFile.status == "ready")
    ):
        base = (x.original_name or "file").rsplit(".", 1)[0]
        x.storage_key, x.preview_key = archive.rename(
            db, st, x.storage_key, f"{name}_EXTRA_{base}", x.content_type, x.preview_key
        )


def _keep_or_delete(db: Session, st: Storage, f: LicenseFile | LicenseExtraFile, name: str) -> None:
    """A saved copy is kept in the bucket under deleted/ (S, 2026-12-18); an unfinished upload is deleted."""
    if f.status == "ready":
        archive.keep(db, st, f.storage_key, name, f.content_type, f.preview_key)
        return
    st.delete(f.storage_key)
    if f.preview_key:
        st.delete(f.preview_key)


def remove(db: Session, p: Principal, lic: License) -> None:
    """Removes the license with its documents and their copies."""
    name, before = lic.name, audit.snap(lic)
    _drop_files(db, [d.id for d in lic.documents])
    db.delete(lic)
    db.flush()
    audit.record(db, p.id, "delete", "license", None, before=before, label=f"Trade license {name} removed")


def add_document(db: Session, p: Principal, lic: License, body: S.LicenseDocumentIn) -> LicenseDocument:
    pos = max((d.position for d in lic.documents), default=0) + 1
    d = LicenseDocument(
        license_id=lic.id, name=body.name.strip(), expiry_date=body.expiry_date, note=body.note.strip(), position=pos,
        created_by=p.id, updated_by=p.id,
    )  # fmt: skip
    db.add(d)
    try:
        db.flush()
    except IntegrityError:
        raise _unique(db, f"{body.name.strip()} on this license") from None
    db.refresh(lic)
    audit.record(
        db, p.id, "create", "license_document", d.id, after=audit.snap(d), label=f"{d.name} added to {lic.name}"
    )
    return d


def update_document(db: Session, p: Principal, d: LicenseDocument, body: S.LicenseDocumentPatch) -> LicenseDocument:
    changes = body.model_dump(exclude_unset=True)
    if "expiry_date" in changes and changes["expiry_date"] != d.expiry_date and has_copy(db, d.id):
        raise invalid("Renew the document to change its expiry date: the new date comes with the new copy.",
                      {"field": "expiryDate"})  # fmt: skip
    before = audit.snap(d)
    for k, v in changes.items():
        if k == "expiry_date":
            d.expiry_date = v
        elif v is not None:
            setattr(d, k, v.strip() if isinstance(v, str) else v)
    d.updated_by = p.id
    try:
        db.flush()
    except IntegrityError:
        raise _unique(db, "A document with this name on this license") from None
    audit.record(
        db, p.id, "update", "license_document", d.id, before=before, after=audit.snap(d),
        label=f"{d.name} of {d.license.name} changed",
    )  # fmt: skip
    return d


def remove_document(db: Session, p: Principal, d: LicenseDocument) -> None:
    label, before = f"{d.name} removed from {d.license.name}", audit.snap(d)
    _drop_files(db, [d.id])
    db.delete(d)
    db.flush()
    audit.record(db, p.id, "delete", "license_document", None, before=before, label=label)


# ---------------------------------------------------------------- copies (upload and renew)
def _check_meta(content_type: str, size: int, preview_size: int | None) -> None:
    if content_type not in F.CONTENT_TYPES:
        raise invalid(f"Upload a {F.ACCEPT_LABEL} file.", {"field": "contentType"})
    if size > F.MAX_BYTES:
        raise invalid(f"The file is larger than {F.MAX_BYTES // (1024 * 1024)} MB.", {"field": "size"})
    if preview_size and preview_size > F.PREVIEW_MAX_BYTES:
        raise invalid("The preview is too large.", {"field": "previewSize"})


def start_file(db: Session, p: Principal, d: LicenseDocument, body: S.LicenseFileStartIn) -> S.LicenseFileStartOut:
    """The main copy of a document, with its expiry date and a note. Every document needs one; a renewal is a
    new main copy with a later expiry date."""
    _check_meta(body.content_type, body.size, body.preview_size)
    renewing = has_copy(db, d.id)
    expiry = body.expiry_date or (None if renewing else d.expiry_date)
    if renewing and d.expiry_date is not None:
        if expiry is None:
            raise invalid("Enter the new expiry date.", {"field": "expiryDate"})
        if expiry <= d.expiry_date:
            raise invalid(
                f"The new expiry date must be later than the current one ({d.expiry_date:%d %b %Y}).",
                {"field": "expiryDate"},
            )
    exp = f"_EXP-{expiry.isoformat()}" if expiry else ""
    key = archive.new_key(f"licenses/{d.license.ref}", f"{d.license.name}_{d.name}{exp}", body.content_type)
    f = LicenseFile(
        document_id=d.id, expiry_date=expiry, storage_key=key, preview_key=f"{key}-p" if body.preview_size else None,
        original_name=body.file_name, content_type=body.content_type, size_bytes=body.size, uploaded_by=p.id,
        note=body.note.strip(),
    )  # fmt: skip
    db.add(f)
    db.flush()
    st = get_storage()
    main = st.upload_target(f.storage_key, f.content_type, F.MAX_BYTES)
    prev = st.upload_target(f.preview_key, "image/jpeg", F.PREVIEW_MAX_BYTES) if f.preview_key else None
    users = {p.id: p.user.full_name}
    return S.LicenseFileStartOut(
        file=_file_out(f, _label(d.license, d), users),
        upload=S.UploadTargetOut(url=main.url, method=main.method, headers=main.headers),
        preview_upload=S.UploadTargetOut(url=prev.url, method=prev.method, headers=prev.headers) if prev else None,
    )


def get_file(db: Session, file_id: int) -> tuple[LicenseFile, LicenseDocument]:
    f = db.get(LicenseFile, file_id)
    if f is None:
        raise not_found("File")
    d = db.get(LicenseDocument, f.document_id)
    assert d is not None
    return f, d


def _bad(db: Session, f: LicenseFile | LicenseExtraFile, message: str) -> AppError:
    st = get_storage()
    st.delete(f.storage_key)
    if f.preview_key:
        st.delete(f.preview_key)
    db.delete(f)
    db.flush()
    return invalid(message)


def _verify(db: Session, f: LicenseFile | LicenseExtraFile) -> None:
    """Checks that an uploaded file arrived whole and is what it says; a bad one is removed."""
    st = get_storage()
    size = st.size(f.storage_key)
    if size is None:
        raise invalid("The file has not arrived yet. Please upload it again.")
    if size != f.size_bytes or size > F.MAX_BYTES:
        raise _bad(db, f, "The file did not arrive complete. Please upload it again.")
    if F.sniff(st.head_bytes(f.storage_key)) != F.CONTENT_TYPES.get(f.content_type):
        raise _bad(db, f, f"This is not a {F.ACCEPT_LABEL} file.")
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


def finish_file(db: Session, p: Principal, f: LicenseFile, d: LicenseDocument) -> None:
    if f.status != "uploading":
        raise invalid("This upload is already finished.")
    if f.uploaded_by != p.id and not p.is_admin:
        raise forbidden()
    _verify(db, f)
    renewed = has_copy(db, d.id)
    for old in db.scalars(
        select(LicenseFile).where(
            LicenseFile.document_id == d.id, LicenseFile.is_current.is_(True), LicenseFile.id != f.id
        )
    ):
        old.is_current = False
        _rename_old_copy(db, old)
    f.status, f.is_current = "ready", True
    before = audit.snap(d)
    if f.expiry_date is not None:
        d.expiry_date = f.expiry_date
    d.updated_by = p.id
    db.flush()
    until = f" (expires {f.expiry_date:%d %b %Y})" if f.expiry_date else ""
    audit.record(
        db, p.id, "upload", "license_document", d.id, before=before, after=audit.snap(d),
        label=f"{d.name} of {d.license.name} {'renewed' if renewed else 'uploaded'}{until}",
    )  # fmt: skip


# ---------------------------------------------------------------- more documents with a copy (up to 3)
def _ready_extras(db: Session, file_id: int) -> int:
    q = select(func.count(LicenseExtraFile.id)).where(
        LicenseExtraFile.file_id == file_id, LicenseExtraFile.status == "ready"
    )
    return db.scalar(q) or 0


def start_extra(
    db: Session, p: Principal, f: LicenseFile, d: LicenseDocument, body: S.LicenseExtraStartIn
) -> S.LicenseExtraStartOut:
    """One more document kept with the current copy (S: up to 3 for each row)."""
    if f.status != "ready" or not f.is_current:
        raise invalid("More documents can be added only to the current copy.")
    if _ready_extras(db, f.id) >= F.LICENSE_MAX_EXTRAS:
        raise invalid(f"Up to {F.LICENSE_MAX_EXTRAS} more documents can be kept with a copy.")
    _check_meta(body.content_type, body.size, body.preview_size)
    base = (body.file_name or "file").rsplit(".", 1)[0]
    key = archive.new_key(f"licenses/{d.license.ref}", f"{_copy_name(db, f)}_EXTRA_{base}", body.content_type)
    x = LicenseExtraFile(
        file_id=f.id, storage_key=key, preview_key=f"{key}-p" if body.preview_size else None,
        original_name=body.file_name, content_type=body.content_type, size_bytes=body.size, uploaded_by=p.id,
    )  # fmt: skip
    db.add(x)
    db.flush()
    st = get_storage()
    main = st.upload_target(x.storage_key, x.content_type, F.MAX_BYTES)
    prev = st.upload_target(x.preview_key, "image/jpeg", F.PREVIEW_MAX_BYTES) if x.preview_key else None
    return S.LicenseExtraStartOut(
        id=x.id,
        upload=S.UploadTargetOut(url=main.url, method=main.method, headers=main.headers),
        preview_upload=S.UploadTargetOut(url=prev.url, method=prev.method, headers=prev.headers) if prev else None,
    )


def get_extra(db: Session, extra_id: int) -> tuple[LicenseExtraFile, LicenseFile, LicenseDocument]:
    x = db.get(LicenseExtraFile, extra_id)
    if x is None:
        raise not_found("File")
    f, d = get_file(db, x.file_id)
    return x, f, d


def finish_extra(db: Session, p: Principal, x: LicenseExtraFile, f: LicenseFile, d: LicenseDocument) -> None:
    if x.status != "uploading":
        raise invalid("This upload is already finished.")
    if x.uploaded_by != p.id and not p.is_admin:
        raise forbidden()
    if _ready_extras(db, f.id) >= F.LICENSE_MAX_EXTRAS:
        raise _bad(db, x, f"Up to {F.LICENSE_MAX_EXTRAS} more documents can be kept with a copy.")
    _verify(db, x)
    x.status = "ready"
    db.flush()
    audit.record(
        db, p.id, "upload", "license_document", d.id,
        label=f"Another document ({x.original_name or 'file'}) added to {d.name} of {d.license.name}",
    )  # fmt: skip


def remove_extra(db: Session, p: Principal, x: LicenseExtraFile, f: LicenseFile, d: LicenseDocument) -> None:
    """Removes a document added by mistake to the current copy; older copies keep theirs."""
    if not f.is_current:
        raise invalid("Documents of an older copy are kept.")
    _keep_or_delete(db, get_storage(), x, f"{_copy_name(db, f)}_EXTRA_{x.original_name.rsplit('.', 1)[0]}")
    name = x.original_name or "file"
    db.delete(x)
    db.flush()
    audit.record(
        db, p.id, "delete", "license_document", d.id,
        label=f"Document {name} removed from {d.name} of {d.license.name}",
    )  # fmt: skip


# ---------------------------------------------------------------- loading the tracker
def load(db: Session, data: list[dict[str, Any]]) -> int:
    """Loads the licenses from the renewals tracker (import/build_licenses.py). Does nothing when any license
    exists. Returns how many licenses were added."""
    if db.scalar(select(License.id).limit(1)) is not None:
        return 0
    for i, x in enumerate(data, start=1):
        lic = License(name=x["name"], kind=x.get("kind", "license"), holder=x.get("holder", ""), note=x.get("note", ""),
                      position=i)  # fmt: skip
        for j, doc in enumerate(x["documents"], start=1):
            exp = doc.get("expiry")
            lic.documents.append(
                LicenseDocument(
                    name=doc["name"],
                    expiry_date=date.fromisoformat(exp) if exp else None,
                    note=doc.get("note", ""),
                    position=j,
                )  # fmt: skip
            )
        db.add(lic)
    db.flush()
    return len(data)
