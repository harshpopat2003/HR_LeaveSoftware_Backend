"""Finding people by name only (permission assets.people; S, 2026-12-22 and 2026-12-25)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.deps import Principal, scope, visit_check
from app.errors import forbidden
from app.models import VISIT_ACTIVE, Employee, VisitVisa


def findable(db: Session, p: Principal) -> tuple[list[Employee], list[VisitVisa]]:
    """Active employees and the people on the visit visa list (not those being cancelled), within the companies and
    divisions of this login."""
    if not (p.can("assets.people") or p.can("employees.view")):
        raise forbidden()
    q = select(Employee).where(Employee.status == "active")
    mine = scope(p, None)
    if mine is not None:
        q = mine.on(q)
    visas = db.scalars(
        select(VisitVisa)
        .where(VisitVisa.stage.in_(VISIT_ACTIVE), VisitVisa.cancel_waiting.is_(None))
        .order_by(VisitVisa.code)
    )
    ok = visit_check(db, p)
    return list(db.scalars(q.order_by(Employee.emp_no)).unique()), [v for v in visas if ok(v)]
