"""Append-only activity log. Every change made through the API writes one row, plus sign-ins, failed sign-ins,
sign-outs, exports and refused attempts. Each row keeps who did it and, in words, what it was about, so the
System Administrator can read the log without knowing the database."""

from contextvars import ContextVar
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.deps import client_ip
from app.models import (
    AirTicket,
    AuditLog,
    Cancellation,
    Company,
    Department,
    Employee,
    EmployeeDocument,
    LeaveAdjustment,
    LeaveRequest,
    LeaveSalaryPayment,
    LeaveSalaryRequest,
    LeaveType,
    Role,
    User,
    VisitVisa,
)

_HIDDEN = {"password_hash", "token_hash"}

# Set by the request middleware to a list; record() appends to it, so the middleware knows whether the request
# already wrote a log row (and writes a plain one if it did not).
written: ContextVar[list[int] | None] = ContextVar("audit_written", default=None)

DOC_NAMES = {
    "passport": "Passport",
    "emirates_id": "Emirates ID",
    "residence_visa": "Residence visa",
    "work_permit": "Work permit",
    "visit_visa": "Visit visa",
}


SIGN_IN_ACTIONS = {"login", "logout", "login_failed", "lock", "token_reuse", "change_password"}
AREAS = {
    "user": "Users and roles",
    "role": "Users and roles",
    "employee": "Employees",
    "department": "Employees",
    "employee_document": "Passports and IDs",
    "leave_request": "Leaves",
    "leave_adjustment": "Leaves",
    "leave_type": "Leaves",
    "air_ticket": "Air tickets",
    "leave_salary_payment": "Leave salary",
    "leave_salary_request": "Leave salary",
    "visit_visa": "Visas",
    "cancellation": "Visas",
    "rule_set": "Rules",
    "export": "Exports",
    "asset": "Assets",
    "asset_category": "Assets",
    "asset_movement": "Assets",
    "accommodation": "Accommodation",
    "accommodation_room": "Accommodation",
    "stored_file": "Documents",
    "file_type": "Documents",
    "app_setting": "Documents",
    "license": "Trade licenses",
    "license_document": "Trade licenses",
}


def area_of(entity: str, action: str) -> str:
    if entity == "user" and action in SIGN_IN_ACTIONS:
        return "Sign-in"
    return AREAS.get(entity, "Other")


def _plain(v: Any) -> Any:
    if isinstance(v, datetime | date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def snap(obj: Any) -> dict[str, Any]:
    """Column values of a row, safe to store as JSON (secrets left out)."""
    return {c.key: _plain(getattr(obj, c.key)) for c in inspect(obj).mapper.column_attrs if c.key not in _HIDDEN}


def _day(v: Any) -> str:
    if isinstance(v, str) and len(v) >= 10:
        try:
            v = date.fromisoformat(v[:10])
        except ValueError:
            return v
    return v.strftime("%d %b %Y") if isinstance(v, date) else ""


def _emp(db: Session, emp_id: Any) -> str:
    e = db.get(Employee, emp_id) if emp_id else None
    return f"{e.emp_no} {e.full_name}" if e else ""


def describe(db: Session, entity: str, entity_id: int | None, data: dict[str, Any] | None) -> str:
    """The thing a log row is about, in words. Falls back to the stored values when the row is gone."""
    d = data or {}
    try:
        if entity == "employee":
            return _emp(db, entity_id)
        if entity == "user":
            u = db.get(User, entity_id) if entity_id else None
            return f"{u.username} ({u.full_name})" if u else str(d.get("username", ""))
        if entity == "leave_request":
            lv = db.get(LeaveRequest, entity_id) if entity_id else None
            if lv is None:
                return ""
            to = _day(lv.end_date) if lv.end_date else "open"
            return f"{lv.leave_type.name} leave of {_emp(db, lv.employee_id)}, {_day(lv.start_date)} to {to}"
        if entity == "leave_adjustment":
            a = db.get(LeaveAdjustment, entity_id) if entity_id else None
            return f"{a.leave_type.name} balance of {_emp(db, a.employee_id)}, {a.days:g} days" if a else ""
        if entity == "air_ticket":
            t = db.get(AirTicket, entity_id) if entity_id else None
            emp, day = (t.employee_id, t.issued_on) if t else (d.get("employee_id"), d.get("issued_on"))
            return f"Air ticket of {_emp(db, emp)}, {_day(day)}"
        if entity == "employee_document":
            doc = db.get(EmployeeDocument, entity_id) if entity_id else None
            kind, emp = (doc.doc_type, doc.employee_id) if doc else (d.get("doc_type", ""), d.get("employee_id"))
            return f"{DOC_NAMES.get(kind, kind)} of {_emp(db, emp)}"
        if entity == "leave_salary_payment":
            x = db.get(LeaveSalaryPayment, entity_id) if entity_id else None
            emp, cid = (x.employee_id, x.cancellation_id) if x else (d.get("employee_id"), d.get("cancellation_id"))
            c = db.get(Cancellation, cid) if cid else None
            who = _emp(db, emp) or (f"{c.emp_code} {c.full_name}".strip() if c else "")
            return f"Leave salary of {who}"
        if entity == "leave_salary_request":
            ask = db.get(LeaveSalaryRequest, entity_id) if entity_id else None
            return f"Leave salary request of {_emp(db, ask.employee_id if ask else d.get('employee_id'))}"
        if entity == "visit_visa":
            v = db.get(VisitVisa, entity_id) if entity_id else None
            return f"{v.code} {v.full_name}" if v else f"{d.get('code', '')} {d.get('full_name', '')}".strip()
        if entity == "cancellation":
            c = db.get(Cancellation, entity_id) if entity_id else None
            if c:
                return f"{c.emp_code} {c.full_name}".strip()
            return f"{d.get('emp_code', '')} {d.get('full_name', '')}".strip()
        if entity == "role":
            r = db.get(Role, entity_id) if entity_id else None
            return r.name if r else str(d.get("name", ""))
        if entity == "department":
            dep = db.get(Department, entity_id) if entity_id else None
            return f"{dep.name} ({dep.company.name})" if dep else str(d.get("name", ""))
        if entity == "leave_type":
            lt = db.get(LeaveType, entity_id) if entity_id else None
            return lt.name if lt else str(d.get("name", ""))
        if entity == "rule_set":
            co = db.get(Company, d.get("company_id")) if d.get("company_id") else None
            return f"Leave and ticket rules ({co.name})" if co else "Leave and ticket rules (all companies)"
    except Exception:  # noqa: BLE001 - a missing name must never stop the change itself
        return ""
    return ""


def record(
    db: Session,
    user_id: int | None,
    action: str,
    entity: str,
    entity_id: int | None = None,
    company_id: int | None = None,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    *,
    label: str | None = None,
    actor: str | None = None,
    area: str | None = None,
) -> None:
    if before is not None and after is not None:
        changed = {k for k in after if before.get(k) != after.get(k)} - {"updated_at", "updated_by"}
        before = {k: before.get(k) for k in changed}
        after = {k: after[k] for k in changed}
    if actor is None:
        u = db.get(User, user_id) if user_id else None
        actor = u.username if u else ""
    if label is None:
        label = describe(db, entity, entity_id, after or before)
    db.add(
        AuditLog(
            user_id=user_id,
            action=action,
            entity=entity,
            entity_id=entity_id,
            company_id=company_id,
            before=before,
            after=after,
            ip=client_ip.get()[:64],
            actor=actor[:100],
            label=label[:300],
            area=area or area_of(entity, action),
        )
    )
    w = written.get()
    if w is not None:
        w.append(1)


# Requests that change nothing worth logging, or that log themselves in more detail (sign-in, export).
_QUIET = (
    "/auth/login",
    "/auth/refresh",
    "/auth/logout",
    "/leaves/preview",
    "/reminders/today/seen",
    "/activity/export",
    "/files",  # starting an upload: the finished upload logs itself
    "/me/avatar",  # starting a profile picture upload
    "/finish",  # a finished upload logs itself (documents) or is logged with its hand-over (photos)
)
_WRITES = {"POST", "PUT", "PATCH", "DELETE"}
# first part of the address -> (part of the app, what it is about), for the catch-all rows
_PATHS = {
    "users": ("Users and roles", "a login"),
    "roles": ("Users and roles", "a role"),
    "permissions": ("Users and roles", "permissions"),
    "employees": ("Employees", "an employee"),
    "departments": ("Employees", "a department"),
    "documents": ("Passports and IDs", "a passport or ID"),
    "leaves": ("Leaves", "a leave"),
    "approvals": ("Leaves", "leave approvals"),
    "adjustments": ("Leaves", "a leave balance"),
    "leave-types": ("Leaves", "a leave type"),
    "tickets": ("Air tickets", "an air ticket"),
    "leave-salary": ("Leave salary", "a leave salary payment"),
    "leave-salary-requests": ("Leave salary", "a leave salary request"),
    "visit-visas": ("Visas", "a visit visa"),
    "cancellations": ("Visas", "a cancelled visa"),
    "cancel": ("Visas", "a visa cancellation"),
    "rules": ("Rules", "the leave rules"),
    "activity": ("Other", "the activity log"),
    "reports": ("Exports", "a report"),
    "dashboard": ("Other", "the dashboard"),
    "accommodations": ("Accommodation", "an accommodation"),
    "accommodation-rooms": ("Accommodation", "a room"),
    "files": ("Documents", "an uploaded document"),
    "file-types": ("Documents", "a document type"),
    "file-naming": ("Documents", "the file naming"),
}


def after_request(db: Session, method: str, path: str, status: int, user_id: int | None, wrote: bool) -> bool:
    """Catch-all run after each API request, so nothing goes unlogged:
    - a refused attempt (403) is logged as "denied";
    - a change that went through but wrote no log row of its own gets a plain row with the address used.
    Returns True when it wrote a row (the caller commits)."""
    if any(path.endswith(x) for x in _QUIET) or "/files/blob/" in path:
        return False
    if status == 403 and (method in _WRITES or "/activity" in path):
        action = "denied"
    elif method in _WRITES and status < 400 and not wrote:
        action = method.lower()
    else:
        return False
    parts = [x for x in path.split("/") if x and x not in ("api", "v1")]
    head = parts[0] if parts else ""
    area, noun = _PATHS.get(head, ("Other", head.replace("-", " ")))
    if head == "employees" and len(parts) > 2:  # /employees/{id}/documents/..., /employees/{id}/tickets, ...
        area, noun = _PATHS.get(parts[2], (area, noun))
    verb = {"POST": "add or change", "PUT": "save", "PATCH": "change", "DELETE": "delete"}.get(method, "open")
    what = f"{verb} {noun}".strip()
    label = f"Tried to {what} without permission" if action == "denied" else what.capitalize()
    record(db, user_id, action, "request", after={"address": f"{method} {path}"}, label=label, area=area)
    return True
