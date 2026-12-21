"""Salary increments (S, 2026-12-14): HR, Manager or Finance record an increment from the employee page with its
date and 1 to 3 documents (the increment letter and the like). Step 1 saves the date and gives 5-minute upload
links; step 2 checks the files arrived and are what they say. The newest increment date becomes the employee's
last increment date. Stored in employees/<emp no>/increments/ in the same storage as the other documents."""

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import schemas as S
from app.deps import Principal
from app.errors import AppError, forbidden, invalid, not_found
from app.models import Employee, EmployeeIncrement, IncrementFile
from app.rules import file_rules as F
from app.services import archive, audit, employees
from app.services.files import storage_folder
from app.services.storage import get_storage


def _file_out(f: IncrementFile, emp_no: str, when: str) -> S.IncrementFileOut:
    st = get_storage()
    ext = F.CONTENT_TYPES.get(f.content_type, "bin")
    name = f"{emp_no}_INCREMENT_{when}_{f.position}.{ext}"
    return S.IncrementFileOut(
        id=f.id, position=f.position, original_name=f.original_name, content_type=f.content_type,
        size_bytes=f.size_bytes, url=st.open_url(f.storage_key, f.content_type, name, False),
        preview_url=st.open_url(f.preview_key, "image/jpeg", "preview.jpg", False) if f.preview_key else None,
    )  # fmt: skip


def list_for(db: Session, e: Employee) -> list[S.IncrementOut]:
    rows = list(
        db.scalars(
            select(EmployeeIncrement)
            .where(EmployeeIncrement.employee_id == e.id, EmployeeIncrement.status == "ready")
            .order_by(EmployeeIncrement.increment_date.desc(), EmployeeIncrement.id.desc())
        )
    )
    users = employees.user_names(db, {r.created_by for r in rows})
    return [
        S.IncrementOut(
            id=r.id, increment_date=r.increment_date, note=r.note,
            files=[_file_out(f, e.emp_no, f"{r.increment_date:%Y-%m-%d}") for f in r.files],
            recorded_by=users.get(r.created_by) if r.created_by else None, recorded_at=r.created_at,
        )
        for r in rows
    ]  # fmt: skip


def start(db: Session, p: Principal, e: Employee, body: S.IncrementIn) -> S.IncrementStartOut:
    if len(body.files) > F.INCREMENT_MAX_FILES:
        raise invalid(f"Up to {F.INCREMENT_MAX_FILES} documents per increment.", {"field": "files"})
    if body.increment_date < e.joining_date:
        raise invalid("The increment date is before the joining date.", {"field": "incrementDate"})
    for x in body.files:
        if x.content_type not in F.CONTENT_TYPES:
            raise invalid(f"Upload a {F.ACCEPT_LABEL} file.", {"field": "files"})
        if x.size > F.MAX_BYTES:
            raise invalid(f"A file is larger than {F.MAX_BYTES // (1024 * 1024)} MB.", {"field": "files"})
        if x.preview_size and x.preview_size > F.PREVIEW_MAX_BYTES:
            raise invalid("A preview is too large.", {"field": "files"})
    inc = EmployeeIncrement(
        employee_id=e.id, increment_date=body.increment_date, note=body.note.strip(), created_by=p.id
    )
    folder = f"{storage_folder('employee', e.emp_no, e.id)}/increments"
    for i, x in enumerate(body.files, start=1):
        name = f"{e.emp_no}_{e.full_name}_INCREMENT-{body.increment_date.isoformat()}_{i}"
        key = archive.new_key(folder, name, x.content_type)
        inc.files.append(
            IncrementFile(
                position=i, storage_key=key, preview_key=f"{key}-p" if x.preview_size else None,
                original_name=x.file_name, content_type=x.content_type, size_bytes=x.size,
            )
        )  # fmt: skip
    db.add(inc)
    db.flush()
    st = get_storage()
    uploads = []
    for f in inc.files:
        main = st.upload_target(f.storage_key, f.content_type, F.MAX_BYTES)
        prev = st.upload_target(f.preview_key, "image/jpeg", F.PREVIEW_MAX_BYTES) if f.preview_key else None
        uploads.append(
            S.IncrementUploadOut(
                position=f.position,
                upload=S.UploadTargetOut(url=main.url, method=main.method, headers=main.headers),
                preview_upload=S.UploadTargetOut(url=prev.url, method=prev.method, headers=prev.headers)
                if prev
                else None,
            )
        )
    return S.IncrementStartOut(increment_id=inc.id, uploads=uploads)


def get(db: Session, inc_id: int) -> tuple[EmployeeIncrement, Employee]:
    inc = db.get(EmployeeIncrement, inc_id)
    if inc is None:
        raise not_found("Increment")
    e = db.get(Employee, inc.employee_id)
    assert e is not None
    return inc, e


def _drop(db: Session, inc: EmployeeIncrement, keep: Employee | None = None) -> None:
    """Deletes the increment. With keep (the employee), its documents are kept in the bucket under deleted/
    (S, 2026-12-18); without it (an upload that failed) they are deleted."""
    st = get_storage()
    for f in inc.files:
        if keep is not None:
            name = f"{keep.emp_no}_{keep.full_name}_INCREMENT-{inc.increment_date.isoformat()}_{f.position}"
            archive.keep(db, st, f.storage_key, name, f.content_type, f.preview_key)
            continue
        st.delete(f.storage_key)
        if f.preview_key:
            st.delete(f.preview_key)
    db.delete(inc)
    db.flush()


def _bad(db: Session, inc: EmployeeIncrement, message: str) -> AppError:
    _drop(db, inc)
    return invalid(message)


def _refresh_last(db: Session, e: Employee, removed: date | None = None) -> None:
    newest = db.scalar(
        select(func.max(EmployeeIncrement.increment_date)).where(
            EmployeeIncrement.employee_id == e.id, EmployeeIncrement.status == "ready"
        )
    )
    if newest is not None:
        e.last_increment_date = newest
    elif removed is not None and e.last_increment_date == removed:
        e.last_increment_date = None


def finish(db: Session, p: Principal, inc: EmployeeIncrement, e: Employee) -> None:
    if inc.status != "uploading":
        raise invalid("This increment is already saved.")
    if inc.created_by != p.id and not p.is_admin:
        raise forbidden()
    st = get_storage()
    for f in inc.files:
        size = st.size(f.storage_key)
        if size is None:
            raise _bad(db, inc, "A document did not arrive. Please save the increment again.")
        if size != f.size_bytes or size > F.MAX_BYTES:
            raise _bad(db, inc, "A document did not arrive complete. Please save the increment again.")
        if F.sniff(st.head_bytes(f.storage_key)) != F.CONTENT_TYPES.get(f.content_type):
            raise _bad(db, inc, f"{f.original_name or 'A document'} is not a {F.ACCEPT_LABEL} file.")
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
    before = audit.snap(e)
    inc.status = "ready"
    db.flush()
    _refresh_last(db, e)
    e.updated_by = p.id
    db.flush()
    audit.record(
        db, p.id, "create", "employee", e.id, e.company_id, before=before, after=audit.snap(e),
        label=f"Increment of {e.full_name} on {inc.increment_date:%d %b %Y} recorded ({len(inc.files)} documents)",
    )  # fmt: skip


def remove(db: Session, p: Principal, inc: EmployeeIncrement, e: Employee) -> None:
    """For an increment recorded by mistake: its documents are deleted too."""
    before = audit.snap(e)
    when = inc.increment_date
    _drop(db, inc, keep=e if inc.status == "ready" else None)
    _refresh_last(db, e, when)
    e.updated_by = p.id
    db.flush()
    audit.record(
        db, p.id, "delete", "employee", e.id, e.company_id, before=before, after=audit.snap(e),
        label=f"Increment of {e.full_name} on {when:%d %b %Y} removed",
    )  # fmt: skip
