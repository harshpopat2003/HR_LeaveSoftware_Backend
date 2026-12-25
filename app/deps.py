"""Request dependencies: the signed-in user, permission checks and the company filter."""

import re
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from fastapi import Depends, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import AppError, forbidden
from app.models import Company, Employee, User, VisitVisa
from app.security import decode_access_token

client_ip: ContextVar[str] = ContextVar("client_ip", default="")

_bearer = HTTPBearer(auto_error=False)


@dataclass
class Principal:
    """The signed-in user plus what they may do and which companies they may see."""

    user: User
    permissions: frozenset[str]
    company_ids: frozenset[int] | None = field(default=None)  # None = every company
    divisions: frozenset[str] | None = field(default=None)  # S, 2026-12-23: None = every division

    @property
    def id(self) -> int:
        return self.user.id

    @property
    def asset_types(self) -> frozenset[int] | None:
        """The asset categories this login works with (S, 2026-12-22), or None for every one."""
        if self.is_admin or not self.user.role.asset_categories:
            return None
        return frozenset(c.id for c in self.user.role.asset_categories)

    def sees_asset_type(self, category_id: int | None) -> bool:
        t = self.asset_types
        return t is None or category_id in t

    def can(self, permission: str) -> bool:
        return permission in self.permissions

    @property
    def is_admin(self) -> bool:
        return self.user.role.key == ADMIN_ROLE

    @property
    def expiry_reminder(self) -> bool:
        """The daily "Passport and ID reminder" pop-up: only HR and the HR manager (S, 2026-12-25)."""
        return self.user.role.key in HR_ROLES

    @property
    def leave_step(self) -> str | None:
        """The leave approval this person gives: manager | hr | finance, or None."""
        return self.user.leave_approval

    @property
    def approves_leave(self) -> bool:
        return self.is_admin or self.user.leave_approval is not None or self.can("leaves.stand_in")

    def sees(self, company_id: int | None) -> bool:
        return self.company_ids is None or company_id in self.company_ids

    def sees_division(self, division: str) -> bool:
        return self.divisions is None or division.strip().upper() in self.divisions

    def sees_person(self, e: Employee) -> bool:
        """An employee of a company and a division this login may see."""
        return self.sees(e.company_id) and self.sees_division(e.division)


def principal_for(user: User) -> Principal:
    perms = frozenset(p.key for p in user.role.permissions)
    companies = frozenset(c.id for c in user.companies) if user.companies else None
    # the System Administrator always sees every division
    limited = user.divisions and user.role.key != ADMIN_ROLE
    return Principal(user, perms, companies, frozenset(user.divisions) if limited else None)


def current_principal(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> Principal:
    unauthorized = AppError(401, "unauthorized", "Please sign in.")
    if creds is None or creds.scheme.lower() != "bearer":
        raise unauthorized
    user_id = decode_access_token(creds.credentials)
    if user_id is None:
        raise AppError(401, "unauthorized", "Your session has expired. Please sign in again.")
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise unauthorized
    if user.must_change_password and not request.url.path.endswith(_FIRST_SIGN_IN_PATHS):
        # S, 2026-12-21: a password made by the app or the administrator must be changed before anything else
        raise AppError(403, "password_change_required", "Choose your own password first.")
    p = principal_for(user)
    request.state.principal = p
    request.state.user_id = user.id  # for the log after the request, when the user itself can no longer be read
    return p


# what a login may use before it has chosen its own password
_FIRST_SIGN_IN_PATHS = ("/auth/me", "/auth/change-password")


def require(permission: str) -> Callable[..., Principal]:
    """Dependency: the signed-in user must hold this permission."""

    def check(p: Principal = Depends(current_principal)) -> Principal:
        if not p.can(permission):
            raise forbidden()
        return p

    check.__name__ = f"require_{permission.replace('.', '_')}"
    return check


def require_leave_approver(p: Principal = Depends(current_principal)) -> Principal:
    """Dependency: a person who gives a leave approval (Manager, HR or Finance), who may approve in someone's place,
    or the System Administrator."""
    if not p.approves_leave:
        raise forbidden("Only the people who approve leave can do this.")
    return p


def require_any(*permissions: str) -> Callable[..., Principal]:
    """Dependency: the signed-in user must hold at least one of these permissions."""

    def check(p: Principal = Depends(current_principal)) -> Principal:
        if not any(p.can(x) for x in permissions):
            raise forbidden()
        return p

    check.__name__ = "require_any_" + "_".join(x.replace(".", "_") for x in permissions)
    return check


@dataclass(frozen=True)
class Scope:
    """The employees a list may show: of these companies and these divisions (None = every one)."""

    companies: tuple[int, ...] | None
    divisions: tuple[str, ...] | None

    def people(self) -> ColumnElement[bool]:
        cond: ColumnElement[bool] = Employee.id.is_not(None)
        if self.companies is not None:
            cond = cond & Employee.company_id.in_(self.companies)
        if self.divisions is not None:
            cond = cond & func.upper(func.btrim(Employee.division)).in_(self.divisions)
        return cond

    def companies_with_people(self) -> ColumnElement[bool]:
        """For company lists: these companies; with a division limit, only those with people in the divisions."""
        if self.divisions is not None:
            return Company.id.in_(self.on(select(Employee.company_id)))
        return Company.id.in_(self.companies or ())

    def on(self, stmt: Any) -> Any:
        """Limits a query that already reads from the employees table."""
        return stmt.where(self.people())


def company_scope(p: Principal, company_id: int | None) -> list[int] | None:
    """Companies a list may show. None = no filter (all companies).
    Asking for a company the user may not see is refused."""
    if company_id is not None:
        if not p.sees(company_id):
            raise forbidden("You do not have access to this company.")
        return [company_id]
    return None if p.company_ids is None else sorted(p.company_ids)


def scope(p: Principal, company_id: int | None) -> Scope | None:
    """Whose records a list may show. None = no filter (every employee)."""
    companies = company_scope(p, company_id)
    if companies is None and p.divisions is None:
        return None
    return Scope(
        tuple(companies) if companies is not None else None,
        tuple(sorted(p.divisions)) if p.divisions is not None else None,
    )


def ensure_company(p: Principal, company_id: int | None, what: str = "Record") -> None:
    """For one record: a company the user may not see looks like it does not exist."""
    if not p.sees(company_id):
        raise AppError(404, "not_found", f"{what} not found.")


def ensure_person(p: Principal, e: Employee, what: str = "Employee") -> None:
    """For one employee, or a record of theirs: outside the login's companies or divisions it looks missing."""
    if not p.sees_person(e):
        raise AppError(404, "not_found", f"{what} not found.")


def visible_companies(db: Session, p: Principal) -> list[Company]:
    """A login limited to some divisions gets the companies that have people in them."""
    q = select(Company).order_by(Company.id)
    if p.company_ids is not None:
        q = q.where(Company.id.in_(p.company_ids))
    if p.divisions is not None:
        people = Scope(None, tuple(sorted(p.divisions)))
        q = q.where(Company.id.in_(people.on(select(Employee.company_id))))
    return list(db.scalars(q))


def _plain_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def company_name_check(db: Session, p: Principal) -> Callable[[str], bool]:
    """Visit visa people and most cancelled visas have no division, only a company name in words. A login limited to
    some divisions sees those whose company has people in its divisions; with no company written they stay hidden.
    The login without that limit sees them all, as before."""
    if p.divisions is None:
        return lambda name: True
    names = {_plain_name(c.name) for c in visible_companies(db, p)}
    return lambda name: _plain_name(name) in names


def visit_check(db: Session, p: Principal) -> Callable[[VisitVisa], bool]:
    """Visit visa people a login may see: by their division (S, 2026-12-23); someone added before divisions were
    asked for has none yet and goes by the company written on the visa."""
    if p.divisions is None:
        return lambda v: True
    by_name = company_name_check(db, p)
    return lambda v: p.sees_division(v.division) if v.division.strip() else by_name(v.company)


@dataclass
class PageParams:
    page: int
    size: int

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.size


def paging(page: int = Query(1, ge=1, le=100000), size: int = Query(50, ge=1, le=500)) -> PageParams:
    return PageParams(page, size)


ADMIN_ROLE = "administrator"
HR_ROLES = ("hr", "hr_manager")


def require_admin(p: Principal = Depends(current_principal)) -> Principal:
    """Dependency: only the System Administrator role (the activity log)."""
    if p.user.role.key != ADMIN_ROLE:
        raise forbidden("Only the System Administrator can see this.")
    return p
