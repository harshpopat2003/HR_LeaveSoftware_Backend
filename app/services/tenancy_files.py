"""Tenancy contracts of outside accommodation (S, 2026-12-12): the contract is uploaded with its end date (and the
contract number and start date if known). A renewal needs the new end date, later than the current one, and the new
contract. The dates go onto the accommodation, so the "tenancy ending" warning follows them. Older contracts stay.
Stored in accommodation/<id>/ in the same storage as the other documents."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import schemas as S
from app.clock import today
from app.deps import Principal
from app.errors import AppError, forbidden, invalid, not_found
from app.models import Accommodation, TenancyFile
from app.rules import file_rules as F
from app.services import archive, audit, employees
from app.services.storage import get_storage


def _out(f: TenancyFile, users: dict[int, str]) -> S.TenancyFileOut:
    st = get_storage()
    ext = F.CONTENT_TYPES.get(f.content_type, "bin")
    return S.TenancyFileOut(
        id=f.id, is_current=f.is_current, contract_no=f.contract_no, tenancy_start=f.tenancy_start,
        tenancy_end=f.tenancy_end, original_name=f.original_name, content_type=f.content_type, size_bytes=f.size_bytes,
        url=st.open_url(f.storage_key, f.content_type, f"Tenancy contract {f.tenancy_end:%Y-%m-%d}.{ext}", False),
        preview_url=st.open_url(f.preview_key, "image/jpeg", "preview.jpg", False) if f.preview_key else None,
        uploaded_by=users.get(f.uploaded_by) if f.uploaded_by else None, uploaded_at=f.created_at,
    )  # fmt: skip


def outs(db: Session, files: list[TenancyFile]) -> list[S.TenancyFileOut]:
    users = employees.user_names(db, {f.uploaded_by for f in files})
    return [_out(f, users) for f in files]


def by_place(db: Session, ids: list[int]) -> dict[int, tuple[S.TenancyFileOut | None, list[S.TenancyFileOut]]]:
    """Current contract and older ones, per accommodation."""
    if not ids:
        return {}
    files = list(
        db.scalars(
            select(TenancyFile)
            .where(TenancyFile.accommodation_id.in_(ids), TenancyFile.status == "ready")
            .order_by(TenancyFile.id.desc())
        )
    )
    done = dict(zip([f.id for f in files], outs(db, files), strict=True))
    result: dict[int, tuple[S.TenancyFileOut | None, list[S.TenancyFileOut]]] = {}
    for i in ids:
        mine = [f for f in files if f.accommodation_id == i]
        cur = next((f for f in mine if f.is_current), None)
        result[i] = (done[cur.id] if cur else None, [done[f.id] for f in mine if f is not cur])
    return result


def has_contract(db: Session, acc_id: int) -> bool:
    return (
        db.scalar(
            select(TenancyFile.id).where(
                TenancyFile.accommodation_id == acc_id, TenancyFile.status == "ready", TenancyFile.is_current.is_(True)
            )
        )
        is not None
    )


def start(db: Session, p: Principal, a: Accommodation, body: S.TenancyStartIn) -> S.TenancyStartOut:
    # S, 2026-12-14: rented company accommodation (labour flats, the Sabin Sign villa) has a contract too; a place
    # the company owns (Accommodation 100) simply has none
    if body.content_type not in F.CONTENT_TYPES:
        raise invalid(f"Upload a {F.ACCEPT_LABEL} file.", {"field": "contentType"})
    if body.size > F.MAX_BYTES:
        raise invalid(f"The file is larger than {F.MAX_BYTES // (1024 * 1024)} MB.", {"field": "size"})
    if body.preview_size and body.preview_size > F.PREVIEW_MAX_BYTES:
        raise invalid("The preview is too large.", {"field": "previewSize"})
    if has_contract(db, a.id) and a.tenancy_end and body.tenancy_end <= a.tenancy_end:
        raise invalid(
            f"The new tenancy end date must be later than the current one ({a.tenancy_end:%d %b %Y}).",
            {"field": "tenancyEnd"},
        )
    if body.tenancy_start and body.tenancy_start >= body.tenancy_end:
        raise invalid("The start date must be before the end date.", {"field": "tenancyStart"})
    name = f"{a.name}_TENANCY-CONTRACT_END-{body.tenancy_end.isoformat()}"
    key = archive.new_key(f"accommodation/{a.id}", name, body.content_type)
    f = TenancyFile(
        accommodation_id=a.id, contract_no=body.contract_no.strip() or a.contract_no, tenancy_start=body.tenancy_start,
        tenancy_end=body.tenancy_end, storage_key=key, preview_key=f"{key}-p" if body.preview_size else None,
        original_name=body.file_name, content_type=body.content_type, size_bytes=body.size, uploaded_by=p.id,
    )  # fmt: skip
    db.add(f)
    db.flush()
    st = get_storage()
    main = st.upload_target(f.storage_key, f.content_type, F.MAX_BYTES)
    prev = st.upload_target(f.preview_key, "image/jpeg", F.PREVIEW_MAX_BYTES) if f.preview_key else None
    return S.TenancyStartOut(
        file=outs(db, [f])[0],
        upload=S.UploadTargetOut(url=main.url, method=main.method, headers=main.headers),
        preview_upload=S.UploadTargetOut(url=prev.url, method=prev.method, headers=prev.headers) if prev else None,
    )


def get(db: Session, file_id: int) -> tuple[TenancyFile, Accommodation]:
    f = db.get(TenancyFile, file_id)
    if f is None or f.status == "removed":
        raise not_found("File")
    a = db.get(Accommodation, f.accommodation_id)
    assert a is not None
    return f, a


def _bad(db: Session, f: TenancyFile, message: str) -> AppError:
    st = get_storage()
    st.delete(f.storage_key)
    if f.preview_key:
        st.delete(f.preview_key)
    db.delete(f)
    db.flush()
    return invalid(message)


def finish(db: Session, p: Principal, f: TenancyFile, a: Accommodation) -> None:
    if f.status != "uploading":
        raise invalid("This upload is already finished.")
    if f.uploaded_by != p.id and not p.is_admin:
        raise forbidden()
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
    renewed = has_contract(db, a.id)
    for old in db.scalars(
        select(TenancyFile).where(
            TenancyFile.accommodation_id == a.id, TenancyFile.is_current.is_(True), TenancyFile.id != f.id
        )
    ):
        old.is_current = False
        old.storage_key, old.preview_key = archive.rename(
            db, get_storage(), old.storage_key,
            f"{a.name}_TENANCY-CONTRACT_END-{old.tenancy_end.isoformat()}_RENEWED-{today().isoformat()}",
            old.content_type, old.preview_key,
        )  # fmt: skip
    f.status, f.is_current = "ready", True
    before = audit.snap(a)
    a.tenancy_end = f.tenancy_end
    if f.tenancy_start:
        a.tenancy_start = f.tenancy_start
    if f.contract_no:
        a.contract_no = f.contract_no
    a.updated_by = p.id
    db.flush()
    audit.record(
        db, p.id, "upload", "accommodation", a.id, before=before, after=audit.snap(a),
        label=f"Tenancy contract of {a.name} {'renewed' if renewed else 'uploaded'} (ends {f.tenancy_end:%d %b %Y})",
    )  # fmt: skip


def keep_all(db: Session, a: Accommodation) -> None:
    """Before a place is deleted: its tenancy contracts are kept in the bucket under deleted/ (S, 2026-12-18);
    unfinished uploads are deleted."""
    st = get_storage()
    for f in db.scalars(select(TenancyFile).where(TenancyFile.accommodation_id == a.id)):
        if f.status == "ready":
            end = f"_END-{f.tenancy_end.isoformat()}" if f.tenancy_end else ""
            archive.keep(db, st, f.storage_key, f"{a.name}_TENANCY-CONTRACT{end}", f.content_type, f.preview_key)
        else:
            st.delete(f.storage_key)
            if f.preview_key:
                st.delete(f.preview_key)
