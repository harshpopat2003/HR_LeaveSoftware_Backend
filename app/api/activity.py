"""Activity log: who did what and when. Readable by the System Administrator only."""

from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

from app import schemas as S
from app.config import get_settings
from app.db import get_db
from app.deps import PageParams, Principal, paging, require, require_admin
from app.models import (
    AuditLog,
    Cancellation,
    Company,
    Department,
    Employee,
    LeaveRequest,
    LeaveType,
    Role,
    User,
    VisitVisa,
)
from app.services import audit

router = APIRouter(tags=["activity"])

# Fields in before/after that hold the id of another record: shown by name instead.
_REFS: dict[str, Any] = {
    "employee_id": Employee,
    "converted_employee_id": Employee,
    "company_id": Company,
    "department_id": Department,
    "leave_type_id": LeaveType,
    "leave_id": LeaveRequest,
    "role_id": Role,
    "cancellation_id": Cancellation,
    "visit_visa_id": VisitVisa,
    "user_id": User,
    "created_by": User,
    "updated_by": User,
    "decided_by": User,
    "issued_by": User,
    "renewed_by": User,
    "requested_by": User,
}


def _name(obj: Any) -> str:
    if isinstance(obj, Employee):
        return f"{obj.emp_no} {obj.full_name}"
    if isinstance(obj, User):
        return obj.username
    if isinstance(obj, Cancellation | VisitVisa):
        code = obj.emp_code if isinstance(obj, Cancellation) else obj.code
        return f"{code} {obj.full_name}".strip()
    if isinstance(obj, LeaveRequest):
        return f"{obj.leave_type.name} leave from {obj.start_date:%d %b %Y}"
    return str(getattr(obj, "name", "") or "")


def _names(db: Session, rows: list[AuditLog]) -> dict[str, dict[str, str]]:
    """{field: {id: name}} for every id field in the rows' before/after, plus company lists of logins."""
    wanted: dict[str, set[int]] = {}
    for a in rows:
        for d in (a.before or {}, a.after or {}):
            for k, v in d.items():
                if k in _REFS and isinstance(v, int):
                    wanted.setdefault(k, set()).add(v)
                elif k == "companies" and isinstance(v, list):
                    wanted.setdefault("company_id", set()).update(x for x in v if isinstance(x, int))
    out: dict[str, dict[str, str]] = {}
    for k, ids in wanted.items():
        model = _REFS[k]
        out[k] = {str(o.id): _name(o) for o in db.scalars(select(model).where(model.id.in_(ids)))}
    return out


def _filtered(
    q: Select[Any],
    user: str | None,
    area: str | None,
    action: str | None,
    search: str | None,
    date_from: date | None,
    date_to: date | None,
) -> Select[Any]:
    tz = ZoneInfo(get_settings().timezone)
    if user:
        q = q.where(AuditLog.actor == user)
    if area:
        q = q.where(AuditLog.area == area)
    if action:
        q = q.where(AuditLog.action == action)
    if search:
        like = f"%{search}%"
        q = q.where(or_(AuditLog.label.ilike(like), AuditLog.actor.ilike(like), AuditLog.ip.ilike(like)))
    if date_from:
        q = q.where(AuditLog.at >= datetime.combine(date_from, time(), tz))
    if date_to:
        q = q.where(AuditLog.at < datetime.combine(date_to + timedelta(days=1), time(), tz))
    return q


@router.get("/activity", response_model=S.ActivityPage)
def list_activity(
    user: str | None = Query(None, max_length=100),
    area: str | None = Query(None, max_length=40),
    action: str | None = Query(None, max_length=30),
    q: str | None = Query(None, max_length=100),
    date_from: date | None = None,
    date_to: date | None = None,
    entity: str | None = Query(None, max_length=40),
    entity_id: int | None = None,
    pp: PageParams = Depends(paging),
    _: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> S.ActivityPage:
    base = _filtered(select(AuditLog), user, area, action, q, date_from, date_to)
    if entity:
        base = base.where(AuditLog.entity == entity)
    if entity_id is not None:
        base = base.where(AuditLog.entity_id == entity_id)
    total = db.scalar(select(func.count()).select_from(base.order_by(None).subquery())) or 0
    rows = list(db.scalars(base.order_by(AuditLog.at.desc(), AuditLog.id.desc()).offset(pp.offset).limit(pp.size)))
    items = [
        S.ActivityOut(
            id=a.id,
            at=a.at,
            user_id=a.user_id,
            actor=a.actor,
            action=a.action,
            area=a.area or audit.area_of(a.entity, a.action),
            entity=a.entity,
            entity_id=a.entity_id,
            label=a.label or audit.describe(db, a.entity, a.entity_id, a.after or a.before),
            before=a.before,
            after=a.after,
            ip=a.ip,
        )
        for a in rows
    ]
    return S.ActivityPage(items=items, total=total, page=pp.page, size=pp.size, names=_names(db, rows))


@router.get("/activity/summary", response_model=S.ActivitySummary)
def activity_summary(
    user: str | None = Query(None, max_length=100),
    area: str | None = Query(None, max_length=40),
    action: str | None = Query(None, max_length=30),
    q: str | None = Query(None, max_length=100),
    date_from: date | None = None,
    date_to: date | None = None,
    _: Principal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> S.ActivitySummary:
    """Counts for the same filters, grouped by part of the app, by action and by user."""

    def count(col: Any) -> list[S.ActivityCount]:
        q2 = _filtered(select(col, func.count()), user, area, action, q, date_from, date_to)
        rows = db.execute(q2.group_by(col).order_by(func.count().desc(), col)).all()
        return [S.ActivityCount(key=k or "", count=n) for k, n in rows]

    total = db.scalar(_filtered(select(func.count(AuditLog.id)), user, area, action, q, date_from, date_to)) or 0
    every_user = sorted(x for x in db.scalars(select(AuditLog.actor).distinct()) if x)
    return S.ActivitySummary(
        total=total,
        by_area=count(AuditLog.area),
        by_action=count(AuditLog.action),
        by_user=count(AuditLog.actor),
        users=every_user,
    )


@router.post("/activity/export", status_code=204)
def log_export(
    body: S.ExportLogIn,
    p: Principal = Depends(require("data.export")),
    db: Session = Depends(get_db),
) -> None:
    """The Excel files are made in the browser; the browser reports each download here so it is logged."""
    audit.record(db, p.id, "export", "export", after={"file": body.file, "rows": body.rows}, label=body.file)
    db.commit()
