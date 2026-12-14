"""Page addresses carry a record's random ref, not its counting id (S, 2026-12-12). Endpoints that a page opens
from its address take either."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import not_found


def resolve(db: Session, model: Any, key: str, what: str) -> int:
    """The id of the record whose ref (or id, for older callers) is key; 404 when there is none."""
    if key.isdigit():
        return int(key)
    rid = db.scalar(select(model.id).where(model.ref == key))
    if rid is None:
        raise not_found(what)
    return int(rid)
