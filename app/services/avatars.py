"""Profile pictures (S, 2026-12-12): optional; each login uploads, changes or removes its own. Same two steps as
documents: a 5-minute upload link, then finish (the backend checks size and that it is a picture)."""

import re
import uuid

from sqlalchemy.orm import Session

from app.errors import invalid
from app.models import Employee, User
from app.rules import file_rules as F
from app.services import audit
from app.services.storage import UploadTarget, get_storage

PICTURE_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def url(user: User) -> str | None:
    if not user.avatar_key:
        return None
    return get_storage().open_url(user.avatar_key, "image/jpeg", "picture.jpg", False, F.AVATAR_LINK_SECONDS)


def folder(db: Session, user: User) -> str:
    """S, 2026-12-12: an employee's login keeps its picture in that employee's folder (employees/SPE121/profile-...);
    other logins (admin, HR...) in users/<login id>/."""
    if user.employee_id:
        from app.services.files import storage_folder

        e = db.get(Employee, user.employee_id)
        if e is not None:
            return f"{storage_folder('employee', e.emp_no, e.id)}/profile-"
    return f"users/{user.id}/"


def start(db: Session, user: User, content_type: str, size: int) -> tuple[str, UploadTarget]:
    if content_type not in PICTURE_TYPES:
        raise invalid("Upload a JPG, PNG or WEBP picture.", {"field": "contentType"})
    if size > F.AVATAR_MAX_BYTES:
        raise invalid("The picture is too large.", {"field": "size"})
    key = f"{folder(db, user)}{uuid.uuid4().hex}"
    return key, get_storage().upload_target(key, content_type, F.AVATAR_MAX_BYTES)


def finish(db: Session, user: User, key: str) -> None:
    if not re.fullmatch(re.escape(folder(db, user)) + "[0-9a-f]{32}", key):
        raise invalid("This is not your upload.", {"field": "key"})
    st = get_storage()
    size = st.size(key)
    if size is None:
        raise invalid("The picture has not arrived. Please try again.")
    if size > F.AVATAR_MAX_BYTES or F.sniff(st.head_bytes(key)) not in ("jpg", "png", "webp"):
        st.delete(key)
        raise invalid("This is not a JPG, PNG or WEBP picture.")
    old = user.avatar_key
    user.avatar_key = key
    db.flush()
    if old and old != key:
        st.delete(old)
    audit.record(db, user.id, "update", "user", user.id, label="Profile picture changed", area="Users and roles")


def remove(db: Session, user: User) -> None:
    if user.avatar_key:
        get_storage().delete(user.avatar_key)
        user.avatar_key = None
        db.flush()
        audit.record(db, user.id, "update", "user", user.id, label="Profile picture removed", area="Users and roles")
