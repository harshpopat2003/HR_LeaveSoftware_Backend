"""Asset photos and documents (S, 2026-12-12).

Photos: every hand-over step (given, handed back, transferred) needs one photo per photo slot of the asset's
category (most have one "Photo"; a laptop 3; a car 6). More photos and damage photos may be added; a damage
condition needs at least one damage photo. The
browser uploads them first, then sends their ids with the hand-over; they are then tied to that hand-over.

Documents: kept on the asset (a car's Mulkiya and insurance). A new upload for a slot becomes the current one;
older ones stay.

Files are stored in assets/<asset ID>/ (e.g. assets/CAR-1-52106/...), in the same storage as employee documents."""

from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from app import schemas as S
from app.clock import now_utc, today
from app.deps import Principal
from app.errors import AppError, forbidden, invalid, not_found
from app.models import Asset, AssetCategory, AssetFile
from app.rules import file_rules as F
from app.services import archive, asset_scope, audit, employees
from app.services.storage import get_storage, thumb_url


def folder(a: Asset) -> str:
    import re

    seg = re.sub(r"[^A-Za-z0-9_-]", "", a.code or "")
    return f"assets/{seg or a.id}"


def slots(c: AssetCategory, kind: str) -> list[dict[str, str]]:
    return list(c.photo_slots if kind == "photo" else c.doc_slots)


def upload_slots(c: AssetCategory, kind: str) -> list[dict[str, str]]:
    """Slots a file may be uploaded to: the category's own, plus "More" (when the category allows extra photos)
    and "Damage" for a category that takes photos (S, 2026-12-12)."""
    out = slots(c, kind)
    if kind == "photo" and out:
        if c.extra_photos:
            out.append(dict(F.EXTRA_SLOT))
        out.append(dict(F.DAMAGE_SLOT))
    return out


def may_upload(p: Principal, a: Asset, kind: str) -> bool:
    """Documents: whoever may renew them (assets.documents, S: the manager or a role given the access).
    Photos: HR (assets.manage), or an employee for an asset they have (their hand-back)."""
    if p.is_admin:
        return True
    if p.user.employee_id is not None and a.employee_id == p.user.employee_id and kind != "document":
        return True  # their own hand-back
    if not p.sees_asset_type(a.category_id):  # S, 2026-12-22: a role limited to some asset types
        return False
    db = object_session(a)
    if db is not None and not asset_scope.sees_asset(db, p, a.id):  # with someone of another division
        return False
    if kind == "document":
        return p.can("assets.documents")
    return p.can("assets.manage")


def _field(c: AssetCategory, key: str | None) -> dict[str, Any] | None:
    return next((f for f in c.fields if f["key"] == key), None) if key else None


def _as_date(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)) if v else None
    except ValueError:
        return None


def file_out(f: AssetFile, users: dict[int, str]) -> S.AssetFileOut:
    st = get_storage()
    ext = F.CONTENT_TYPES.get(f.content_type, "bin")
    name = f"{f.slot_label or f.slot}.{ext}"
    return S.AssetFileOut(
        id=f.id,
        kind=f.kind,
        slot=f.slot,
        slot_label=f.slot_label,
        original_name=f.original_name,
        content_type=f.content_type,
        size_bytes=f.size_bytes,
        url=st.open_url(f.storage_key, f.content_type, name, False),
        preview_url=thumb_url(st, f.preview_key, f.storage_key, f.content_type),
        is_current=f.is_current,
        uploaded_by=users.get(f.uploaded_by) if f.uploaded_by else None,
        uploaded_at=f.created_at,
        doc_number=f.doc_number,
        note=f.note,
        start_date=f.start_date,
        expiry_date=f.expiry_date,
    )


def outs(db: Session, files: list[AssetFile]) -> list[S.AssetFileOut]:
    users = employees.user_names(db, {f.uploaded_by for f in files})
    return [file_out(f, users) for f in files]


def start(db: Session, p: Principal, a: Asset, body: S.AssetFileStartIn) -> tuple[AssetFile, S.AssetFileStartOut]:
    if not may_upload(p, a, body.kind):
        raise forbidden()
    c = db.get(AssetCategory, a.category_id)
    assert c is not None
    slot = next((s for s in upload_slots(c, body.kind) if s["key"] == body.slot), None)
    if slot is None:
        raise invalid(f"{c.name} has no {body.kind} called {body.slot}.", {"field": "slot"})
    allowed = F.ASSET_PHOTO_TYPES if body.kind == "photo" else set(F.CONTENT_TYPES)
    if body.content_type not in allowed:
        raise invalid("Upload a photo." if body.kind == "photo" else f"Upload a {F.ACCEPT_LABEL} file.")
    if body.size > F.MAX_BYTES:
        raise invalid(f"The file is larger than {F.MAX_BYTES // (1024 * 1024)} MB.", {"field": "size"})
    if body.preview_size and body.preview_size > F.PREVIEW_MAX_BYTES:
        raise invalid("The preview is too large.", {"field": "previewSize"})
    number, start_on, expiry = "", None, None
    if body.kind == "document":
        # S, 2026-12-14: the first copy is uploaded with its date as it is (any date, e.g. already expired);
        # a renewal needs a later date; an update replaces the copy and may keep or correct the dates
        cur = current_document(db, a.id, slot["key"])
        renewing = cur is not None and body.mode == "renew"
        exp_f, num_f, start_f = (_field(c, slot.get(k)) for k in ("expiry_field", "number_field", "start_field"))
        if exp_f is not None:
            now = _as_date(a.details.get(exp_f["key"]))
            expiry = body.expiry_date or (now if cur is not None and not renewing else None)
            if expiry is None:
                what = "new " if renewing else ""
                raise invalid(f"Enter the {what}{exp_f['label'].lower()}.", {"field": "expiryDate"})
            if renewing and now is not None and expiry <= now:
                raise invalid(
                    f"The new {exp_f['label'].lower()} must be later than the current one ({now:%d %b %Y}).",
                    {"field": "expiryDate"},
                )
        if num_f is not None:
            number = body.doc_number.strip() or str(a.details.get(num_f["key"]) or "")
        if start_f is not None:
            start_on = body.start_date or (cur.start_date if cur is not None and not renewing else None)
            if start_on and expiry and start_on >= expiry:
                raise invalid("The start date must be before the expiry date.", {"field": "startDate"})
    if body.kind == "document":
        what = f"{a.code}_{slot['label']}" + (f"_EXP-{expiry.isoformat()}" if expiry else "")
    else:
        what = f"{a.code}_PHOTO_{slot['label']}_{today().isoformat()}"
    key = archive.new_key(folder(a), what, body.content_type)
    f = AssetFile(
        asset_id=a.id, kind=body.kind, slot=slot["key"], slot_label=slot["label"], storage_key=key,
        preview_key=F.preview_key(key, body.preview_size), original_name=body.file_name,
        content_type=body.content_type, size_bytes=body.size, uploaded_by=p.id,
        doc_number=number, start_date=start_on, expiry_date=expiry,
        note=body.note.strip() if body.kind == "document" else "",
    )  # fmt: skip
    db.add(f)
    db.flush()
    st = get_storage()
    main = st.upload_target(f.storage_key, f.content_type, F.MAX_BYTES)
    prev = st.upload_target(f.preview_key, "image/jpeg", F.PREVIEW_MAX_BYTES) if f.preview_key else None
    return f, S.AssetFileStartOut(
        file=outs(db, [f])[0],
        upload=S.UploadTargetOut(url=main.url, method=main.method, headers=main.headers),
        preview_upload=S.UploadTargetOut(url=prev.url, method=prev.method, headers=prev.headers) if prev else None,
    )


def current_document(db: Session, asset_id: int, slot: str) -> AssetFile | None:
    q = select(AssetFile).where(
        AssetFile.asset_id == asset_id, AssetFile.kind == "document", AssetFile.slot == slot,
        AssetFile.status == "ready", AssetFile.is_current.is_(True),
    )  # fmt: skip
    return db.scalar(q.limit(1))


def get(db: Session, file_id: int) -> tuple[AssetFile, Asset]:
    f = db.get(AssetFile, file_id)
    if f is None or f.status == "removed":
        raise not_found("File")
    a = db.get(Asset, f.asset_id)
    assert a is not None
    return f, a


def _bad(db: Session, f: AssetFile, message: str) -> AppError:
    st = get_storage()
    st.delete(f.storage_key)
    if f.preview_key:
        st.delete(f.preview_key)
    db.delete(f)
    db.flush()
    return invalid(message)


def finish(db: Session, p: Principal, f: AssetFile, a: Asset) -> AssetFile:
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
        raise _bad(db, f, "This is not a photo." if f.kind == "photo" else f"This is not a {F.ACCEPT_LABEL} file.")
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
    f.status = "ready"
    if f.kind == "document":
        prev = current_document(db, a.id, f.slot)
        if prev is None:
            verb = "uploaded"
        elif f.expiry_date and prev.expiry_date and f.expiry_date > prev.expiry_date:
            verb = "renewed"
        else:
            verb = "updated with a new copy"
        for old in db.scalars(
            select(AssetFile).where(
                AssetFile.asset_id == a.id, AssetFile.kind == "document", AssetFile.slot == f.slot,
                AssetFile.is_current.is_(True), AssetFile.id != f.id,
            )
        ):  # fmt: skip
            old.is_current = False
            exp = f"_EXP-{old.expiry_date.isoformat()}" if old.expiry_date else ""
            old.storage_key, old.preview_key = archive.rename(
                db, get_storage(), old.storage_key, f"{a.code}_{old.slot_label}{exp}_REPLACED-{today().isoformat()}",
                old.content_type, old.preview_key,
            )  # fmt: skip
        f.is_current = True
        before = dict(a.details)
        _apply_to_asset(db, a, f)
        audit.record(
            db, p.id, "upload", "asset", a.id, None, {"details": before}, {"details": dict(a.details)},
            label=f"{f.slot_label} of asset {a.code} {verb}",
        )  # fmt: skip
    db.flush()
    return f


def update_details(db: Session, p: Principal, f: AssetFile, a: Asset, body: S.AssetFileDetailsIn) -> AssetFile:
    """Corrects the number, dates or note of the current copy without a new file (S, 2026-12-14: update and
    change the expiry date). The asset's own fields follow, so the expiry warning does too."""
    if f.kind != "document" or f.status != "ready" or not f.is_current:
        raise invalid("Only the current copy of a document can be updated.")
    if not may_upload(p, a, "document"):
        raise forbidden()
    c = db.get(AssetCategory, a.category_id)
    assert c is not None
    slot = next((x for x in c.doc_slots if x["key"] == f.slot), {})
    exp_f, num_f, start_f = (_field(c, slot.get(k)) for k in ("expiry_field", "number_field", "start_field"))
    changes = body.model_dump(exclude_unset=True)
    if "expiry_date" in changes and exp_f is not None:
        if changes["expiry_date"] is None:
            raise invalid(f"Enter the {exp_f['label'].lower()}.", {"field": "expiryDate"})
        f.expiry_date = changes["expiry_date"]
    if "start_date" in changes and start_f is not None:
        f.start_date = changes["start_date"]
    if f.start_date and f.expiry_date and f.start_date >= f.expiry_date:
        raise invalid("The start date must be before the expiry date.", {"field": "startDate"})
    if changes.get("doc_number") is not None and num_f is not None:
        f.doc_number = changes["doc_number"].strip()
    if changes.get("note") is not None:
        f.note = changes["note"].strip()
    before = dict(a.details)
    _apply_to_asset(db, a, f)
    db.flush()
    audit.record(
        db, p.id, "update", "asset", a.id, None, {"details": before}, {"details": dict(a.details)},
        label=f"{f.slot_label} details of asset {a.code} updated",
    )  # fmt: skip
    return f


def _apply_to_asset(db: Session, a: Asset, f: AssetFile) -> None:
    """A renewed document updates the asset's own fields (e.g. Mulkiya expiry), so expiry warnings follow it."""
    c = db.get(AssetCategory, a.category_id)
    assert c is not None
    slot = next((x for x in c.doc_slots if x["key"] == f.slot), {})
    new = dict(a.details)
    for field_key, value in (
        (slot.get("expiry_field"), f.expiry_date.isoformat() if f.expiry_date else None),
        (slot.get("start_field"), f.start_date.isoformat() if f.start_date else None),
        (slot.get("number_field"), f.doc_number or None),
    ):
        if value and _field(c, field_key) is not None:
            new[str(field_key)] = value
    a.details = new


def hand_over_options(reasons: list[str] | None = None, latest_days: int = 0) -> S.HandBackOptions:
    return S.HandBackOptions(
        reasons=reasons or [],
        conditions=list(F.ASSET_CONDITIONS),
        latest_days=latest_days,
        damage_conditions=[k for k, v in F.ASSET_CONDITIONS.items() if v],
        damage_max=F.DAMAGE_PHOTOS_MAX,
    )


def check_condition(condition: str | None, required: bool) -> str | None:
    if condition is None or not condition.strip():
        if required:
            raise invalid("Pick the condition.", {"field": "condition"})
        return None
    if condition not in F.ASSET_CONDITIONS:
        raise invalid("Pick the condition from the list.", {"field": "condition"})
    return condition


def take_photos(
    db: Session, p: Principal, a: Asset, ids: list[int], step: str, condition: str | None = None
) -> list[AssetFile]:
    """Checks the photos sent with a hand-over: one per photo slot of the category, uploaded for this asset by
    this login, ready and not used before. More photos up to the category's limit; damage photos up to
    DAMAGE_PHOTOS_MAX, and at least one when the condition is a damage (S, 2026-12-12)."""
    c = db.get(AssetCategory, a.category_id)
    assert c is not None
    need = slots(c, "photo")
    files = list(db.scalars(select(AssetFile).where(AssetFile.id.in_(ids)))) if ids else []
    for f in files:
        if f.asset_id != a.id or f.kind != "photo" or f.status != "ready" or f.movement_id is not None:
            raise invalid("One of the photos does not belong to this hand-over. Add it again.", {"field": "photoIds"})
        if f.uploaded_by != p.id and not p.is_admin:
            raise invalid("Add the photos yourself.", {"field": "photoIds"})
    have = {f.slot for f in files}
    missing = [s["label"] for s in need if s["key"] not in have]
    what = F.ASSET_PHOTO_STEPS.get(step, "this step").lower()
    if missing:
        raise invalid(f"Add the photos taken when it is {what}: {', '.join(missing)}.", {"field": "photoIds"})
    count = {k: sum(1 for f in files if f.slot == k) for k in have}
    if any(count[s["key"]] > 1 for s in need):
        raise invalid("Send one photo for each named photo; add others under More photos.", {"field": "photoIds"})
    extra, damage = count.get(F.EXTRA_SLOT["key"], 0), count.get(F.DAMAGE_SLOT["key"], 0)
    if extra > c.extra_photos:
        raise invalid(f"Up to {c.extra_photos} more photos can be added.", {"field": "photoIds"})
    if damage > F.DAMAGE_PHOTOS_MAX:
        raise invalid(f"Up to {F.DAMAGE_PHOTOS_MAX} damage photos can be added.", {"field": "photoIds"})
    if need and condition and F.ASSET_CONDITIONS.get(condition) and not damage:
        raise invalid(f'The condition is "{condition}": add at least one photo of the damage.', {"field": "photoIds"})
    return files


def attach(files: list[AssetFile], movement_id: int) -> None:
    for f in files:
        f.movement_id = movement_id


def photos_by_move(db: Session, move_ids: set[int]) -> dict[int, list[S.AssetFileOut]]:
    if not move_ids:
        return {}
    files = list(
        db.scalars(
            select(AssetFile)
            .where(AssetFile.movement_id.in_(move_ids), AssetFile.status == "ready")
            .order_by(AssetFile.id)
        )
    )
    out: dict[int, list[S.AssetFileOut]] = {}
    for f, o in zip(files, outs(db, files), strict=True):
        assert f.movement_id is not None
        out.setdefault(f.movement_id, []).append(o)
    return out


def documents(db: Session, p: Principal, a: Asset) -> list[S.AssetDocSlotOut]:
    c = db.get(AssetCategory, a.category_id)
    assert c is not None
    files = list(
        db.scalars(
            select(AssetFile)
            .where(AssetFile.asset_id == a.id, AssetFile.kind == "document", AssetFile.status == "ready")
            .order_by(AssetFile.id.desc())
        )
    )
    done = dict(zip([f.id for f in files], outs(db, files), strict=True))
    result = []
    for s in slots(c, "document"):
        mine = [f for f in files if f.slot == s["key"]]
        cur = next((f for f in mine if f.is_current), None)
        exp_f, num_f, start_f = (_field(c, s.get(k)) for k in ("expiry_field", "number_field", "start_field"))
        result.append(
            S.AssetDocSlotOut(
                key=s["key"],
                label=s["label"],
                current=done[cur.id] if cur else None,
                older=[done[f.id] for f in mine if f is not cur],
                number_label=num_f["label"] if num_f else "",
                number=str(a.details.get(num_f["key"]) or "") if num_f else "",
                start_label=start_f["label"] if start_f else "",
                start=_as_date(a.details.get(start_f["key"])) if start_f else None,
                expiry_label=exp_f["label"] if exp_f else "",
                expiry=_as_date(a.details.get(exp_f["key"])) if exp_f else None,
                can_renew=may_upload(p, a, "document"),
            )
        )
    return result


def drop_unused(db: Session) -> int:
    """Photos uploaded for a hand-over that was never sent are deleted after a day."""
    cutoff = now_utc() - timedelta(hours=F.UNATTACHED_HOURS)
    old = list(
        db.scalars(
            select(AssetFile).where(
                AssetFile.kind == "photo", AssetFile.movement_id.is_(None), AssetFile.created_at < cutoff
            )
        )
    )
    st = get_storage()
    for f in old:
        st.delete(f.storage_key)
        if f.preview_key:
            st.delete(f.preview_key)
        db.delete(f)
    return len(old)
