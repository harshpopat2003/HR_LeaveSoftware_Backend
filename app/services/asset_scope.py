"""Assets and hand-overs a login limited to some divisions sees (S, 2026-12-23: a manager sees only their division):
assets with their own people, and assets nobody in the app has (free ones, or with someone outside). A login that
sees every division is not limited here."""

from typing import Any

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from app.deps import Principal, company_name_check, scope
from app.models import Asset, AssetMovement, Employee, VisitVisa


def visa_ids(db: Session, p: Principal) -> list[int]:
    """Visit visa people of the login's divisions (by the company written on the visa)."""
    ok = company_name_check(db, p)
    return [i for i, company in db.execute(select(VisitVisa.id, VisitVisa.company)) if ok(company)]


Column = InstrumentedAttribute[Any]


def _held(db: Session, p: Principal, *holders: tuple[Column, Column]) -> ColumnElement[bool] | None:
    if p.divisions is None:
        return None
    people = scope(p, None)
    assert people is not None
    emp_ids = people.on(select(Employee.id))
    visas = visa_ids(db, p)
    return or_(*(e.in_(emp_ids) | v.in_(visas) for e, v in holders))


def assets(db: Session, p: Principal) -> ColumnElement[bool] | None:
    """The condition for asset lists; None = no limit."""
    held = _held(db, p, (Asset.employee_id, Asset.visit_visa_id))
    return None if held is None else held | (Asset.employee_id.is_(None) & Asset.visit_visa_id.is_(None))


def moves(db: Session, p: Principal) -> ColumnElement[bool] | None:
    """The condition for hand-overs: one of the two people is of the login's divisions; None = no limit."""
    m = AssetMovement
    return _held(db, p, (m.from_employee_id, m.from_visit_visa_id), (m.to_employee_id, m.to_visit_visa_id))


def sees_asset(db: Session, p: Principal, asset_id: int) -> bool:
    cond = assets(db, p)
    return cond is None or db.scalar(select(Asset.id).where(Asset.id == asset_id, cond)) is not None


def sees_move(db: Session, p: Principal, move_id: int) -> bool:
    cond = moves(db, p)
    return cond is None or db.scalar(select(AssetMovement.id).where(AssetMovement.id == move_id, cond)) is not None
