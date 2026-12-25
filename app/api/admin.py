"""Users, roles and permissions, rules and the audit trail."""

from fastapi import APIRouter, Depends, Response
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import schemas as S
from app.db import get_db
from app.deps import Principal, current_principal, ensure_company, require
from app.errors import conflict, forbidden, invalid, not_found
from app.models import (
    VISIT_ACTIVE,
    AssetCategory,
    AssetCategoryApprover,
    AuditLog,
    Company,
    Employee,
    Permission,
    Role,
    RolePermission,
    RuleSet,
    User,
    UserCompanyAccess,
    VisitVisa,
)
from app.rules import permission_guide
from app.rules.leave_rules import RulesConfig
from app.services import accounts, audit, present
from app.services import rules as rules_svc
from app.services.auth import revoke_all

router = APIRouter(tags=["admin"])

ADMIN_ROLE = "administrator"


# ---------------------------------------------------------------- users
def _get_user(db: Session, user_id: int) -> User:
    u = db.get(User, user_id)
    if u is None:
        raise not_found("User")
    return u


def _role(db: Session, role_id: int) -> Role:
    r = db.get(Role, role_id)
    if r is None:
        raise invalid("Unknown role.", {"field": "roleId"})
    return r


def _companies(db: Session, ids: list[int]) -> list[Company]:
    ids = sorted(set(ids))
    rows = list(db.scalars(select(Company).where(Company.id.in_(ids)))) if ids else []
    if len(rows) != len(ids):
        raise invalid("Unknown company.", {"field": "companyIds"})
    return rows


def _division_options(db: Session) -> list[S.DivisionOption]:
    """The divisions written on active employees."""
    name = func.upper(func.btrim(Employee.division))
    rows = db.execute(
        select(name, func.count()).where(Employee.status == "active", name != "").group_by(name).order_by(name)
    )
    return [S.DivisionOption(key=k, name=k.capitalize(), people=n) for k, n in rows]


def _set_divisions(db: Session, u: User, role: Role, wanted: list[str]) -> None:
    """S, 2026-12-23: a login can be limited to some divisions (Sanket Plastic, Paul Sign). Empty = every
    division. The System Administrator always sees everything."""
    new = sorted({x.strip().upper() for x in wanted if x.strip()})
    if new and role.key == ADMIN_ROLE:
        raise invalid("The System Administrator sees every division.", {"field": "divisions"})
    known = {o.key for o in _division_options(db)} | set(u.divisions or [])
    unknown = [x for x in new if x not in known]
    if unknown:
        raise invalid(f"No employee is in the division {', '.join(unknown)}.", {"field": "divisions"})
    u.divisions = new


def _active_admins(db: Session, exclude: int | None = None) -> int:
    q = select(func.count()).select_from(User).join(Role).where(Role.key == ADMIN_ROLE, User.is_active.is_(True))
    if exclude is not None:
        q = q.where(User.id != exclude)
    return db.scalar(q) or 0


EMPLOYEE_ROLE = "employee"


def _own_login(role: Role) -> bool:
    """Roles only for an employee's own login (Employee, Head of department, IT asset handler): they see their own
    details and no dashboard, so they must be made from an employee code. S, 2026-12-22: a staff role that also has
    "See own details" (Manager, Finance, HR) stays open to email logins such as the owners."""
    keys = {x.key for x in role.permissions}
    return role.key == EMPLOYEE_ROLE or ("self.view" in keys and "dashboard.view" not in keys)


def _needs_employee(role: Role) -> bool:
    """Roles a visit visa person cannot have: their pages show an employee record. A head of department works without
    one: they see only their team (S, 2026-12-25)."""
    return _own_login(role) and "team.leaves" not in {x.key for x in role.permissions}


def _link_employee(db: Session, u: User, role: Role, employee_id: int | None) -> None:
    """A login made from an employee code belongs to that employee (one login per employee); its username is the
    code. An employee's own login (Employee, Head of department) must be one of these. Email logins (owners, visit
    visa people) belong to no employee (S, 2026-12-21)."""
    if employee_id is None:
        if _own_login(role):
            raise invalid(
                f"A {role.name} login must be made from an employee code. Choose the employee.",
                {"field": "employeeId"},
            )
        u.employee_id = None
        return
    e = db.get(Employee, employee_id)
    if e is None:
        raise invalid("This employee code is not in the app.", {"field": "employeeId"})
    if e.status != "active":
        raise invalid(f"{e.emp_no} {e.full_name} is not an active employee.", {"field": "employeeId"})
    other = db.scalar(select(User.username).where(User.employee_id == employee_id, User.id != u.id))
    if other:
        raise conflict(f"{e.emp_no} already has a login ({other}).")
    u.employee_id = employee_id
    u.username = e.emp_no


# S, 2026-12-22: staff in Finance, HR or management sign in with their own employee code and may still approve
# leave; only the plain Employee and Head of department roles never give the Manager / HR / Finance approval
NO_LEAVE_APPROVAL = (EMPLOYEE_ROLE, "head_of_department")


def _link_visit_visa(db: Session, u: User, visit_id: int) -> None:
    """S, 2026-12-22: a visit visa person (for example an executive) can get a login before they are an employee; its
    username is their SPV code. Once they are made an employee, the System Administrator removes this login and adds
    one with the employee code."""
    v = db.get(VisitVisa, visit_id)
    if v is None or v.stage not in VISIT_ACTIVE:
        raise invalid("Choose someone on the visit visa list.", {"field": "employeeId"})
    other = db.scalar(select(User.username).where(User.visit_visa_id == visit_id, User.id != u.id))
    if other:
        raise conflict(f"{v.code} already has a login ({other}).")
    u.visit_visa_id, u.employee_id, u.username = v.id, None, v.code


def _check_approval(u: User, role: Role) -> None:
    if u.leave_approval and role.key in NO_LEAVE_APPROVAL:
        raise invalid(
            f"A {role.name} login cannot approve leave as Manager, HR or Finance. A head of department approves "
            "their team's leave first.",
            {"field": "leaveApproval"},
        )


def _save_user(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise conflict("This username or email is already used.") from exc


@router.get("/users", response_model=list[S.UserOut])
def list_users(_: Principal = Depends(require("users.manage")), db: Session = Depends(get_db)) -> list[S.UserOut]:
    return [present.user_out(u) for u in db.scalars(select(User).order_by(User.id)).unique()]


@router.get("/users/division-options", response_model=list[S.DivisionOption])
def division_options(
    _: Principal = Depends(require("users.manage")), db: Session = Depends(get_db)
) -> list[S.DivisionOption]:
    return _division_options(db)


@router.post("/users", response_model=S.UserOut, status_code=201)
def create_user(
    body: S.UserIn, p: Principal = Depends(require("users.manage")), db: Session = Depends(get_db)
) -> S.UserOut:
    role = _role(db, body.role_id)
    kind = body.login_type or ("employee" if body.employee_id is not None or _own_login(role) else "email")
    if kind == "email" and _own_login(role):
        raise invalid(f"A {role.name} login must be made from an employee code.", {"field": "employeeId"})
    if kind == "email":
        if not body.email:
            raise invalid("Type the email this person signs in with.", {"field": "email"})
        if body.employee_id is not None:
            raise invalid("An email login is not linked to an employee.", {"field": "employeeId"})
    elif body.visit_visa_id is not None:
        if body.employee_id is not None:
            raise invalid("Choose the employee or the visit visa person, not both.", {"field": "employeeId"})
        if _needs_employee(role):
            raise invalid(
                f"A {role.name} login needs an employee record. Give a visit visa person another role, or add the "
                "login once they are an employee.",
                {"field": "roleId"},
            )
    elif body.employee_id is None:
        raise invalid("Choose the employee code this login is for.", {"field": "employeeId"})
    email = str(body.email).lower() if body.email else None
    if not body.password and not email:
        raise invalid(
            "Without an email the login details can't be sent. Type a first password and give it to them in person.",
            {"field": "password"},
        )
    u = User(
        username=email or "",  # an employee login gets its employee code in _link_employee
        full_name=body.full_name,
        email=email,
        password_hash="",
        role_id=role.id,
        role_checked=True,
        leave_approval=body.leave_approval,
        leave_emails=body.leave_emails,
    )
    # emailed later with "Send login details"; changed at the first sign-in
    accounts.set_password(u, body.password or accounts.make_password(), keep_to_send=True)
    u.companies = _companies(db, body.company_ids)
    _set_divisions(db, u, role, body.divisions)
    if body.visit_visa_id is not None and kind != "email":
        _link_visit_visa(db, u, body.visit_visa_id)
    else:
        _link_employee(db, u, role, body.employee_id)
    _check_approval(u, role)
    db.add(u)
    _save_user(db)
    audit.record(db, p.id, "create", "user", u.id, after=audit.snap(u) | {"companies": body.company_ids})
    db.commit()
    db.refresh(u)
    return present.user_out(u)


@router.get("/users/{user_id}", response_model=S.UserOut)
def get_user(user_id: int, _: Principal = Depends(require("users.manage")), db: Session = Depends(get_db)) -> S.UserOut:
    return present.user_out(_get_user(db, user_id))


@router.patch("/users/{user_id}", response_model=S.UserOut)
def update_user(
    user_id: int, body: S.UserPatch, p: Principal = Depends(require("users.manage")), db: Session = Depends(get_db)
) -> S.UserOut:
    u = _get_user(db, user_id)
    before = audit.snap(u)
    changes = body.model_dump(exclude_unset=True)
    losing_admin = (
        changes.get("is_active") is False or ("role_id" in changes and _role(db, changes["role_id"]).key != ADMIN_ROLE)
    ) and u.role.key == ADMIN_ROLE
    if losing_admin and _active_admins(db, exclude=u.id) == 0:
        raise conflict("At least one active System Administrator must remain.")
    if u.id == p.id and changes.get("is_active") is False:
        raise conflict("You cannot switch off your own account.")
    if "full_name" in changes and changes["full_name"]:
        u.full_name = changes["full_name"]
    if "email" in changes:
        u.email = str(changes["email"]).lower() if changes["email"] else None
        if u.employee_id is None and "@" in u.username:  # an email login signs in with its email
            if not u.email:
                raise invalid("An email login needs its email.", {"field": "email"})
            u.username = u.email
    if changes.get("role_id"):
        u.role_id = _role(db, changes["role_id"]).id
        u.role_checked = True  # the System Administrator assigned the role (S, 2026-12-21)
    if u.visit_visa_id is not None and changes.get("role_id") and _needs_employee(_role(db, changes["role_id"])):
        raise invalid(f"A {_role(db, changes['role_id']).name} login needs an employee record.", {"field": "roleId"})
    if "employee_id" in changes and changes["employee_id"] != u.employee_id:
        raise invalid(
            "The employee of a login cannot change (the username is the employee code). Remove the login and add "
            "a new one.",
            {"field": "employeeId"},
        )
    if changes.get("role_id") and u.visit_visa_id is None:
        _link_employee(db, u, _role(db, u.role_id), u.employee_id)
    if "leave_approval" in changes:
        u.leave_approval = changes["leave_approval"]
    if changes.get("leave_emails") is not None:
        u.leave_emails = changes["leave_emails"]
    if changes.get("divisions") is not None:
        _set_divisions(db, u, _role(db, u.role_id), changes["divisions"])
    elif u.divisions and _role(db, u.role_id).key == ADMIN_ROLE:
        u.divisions = []  # made System Administrator: sees every division
    if changes.get("is_active") is not None:
        u.is_active = changes["is_active"]
        if not u.is_active:
            revoke_all(db, u.id)
    _check_approval(u, _role(db, u.role_id))
    if changes.get("unlock"):
        u.locked_until = None
        u.failed_logins = 0
    _save_user(db)
    db.refresh(u)
    audit.record(db, p.id, "update", "user", u.id, before=before, after=audit.snap(u))
    db.commit()
    return present.user_out(u)


@router.delete("/users/{user_id}", response_model=S.UserRemoved)
def delete_user(
    user_id: int, p: Principal = Depends(require("users.manage")), db: Session = Depends(get_db)
) -> S.UserRemoved:
    """Removes a login (S, 2026-12-11: e.g. a second HR officer not needed). A login that already has entries in
    the activity log cannot be deleted (the log never changes), so it is switched off instead and no longer listed."""
    u = _get_user(db, user_id)
    if u.id == p.id:
        raise conflict("You cannot remove your own login.")
    if u.role.key == ADMIN_ROLE and _active_admins(db, exclude=u.id) == 0:
        raise conflict("At least one active System Administrator must remain.")
    used = db.scalar(select(AuditLog.id).where(AuditLog.user_id == u.id).limit(1)) is not None
    if used:
        before = audit.snap(u)
        u.is_active = False
        u.leave_approval = None
        revoke_all(db, u.id)
        db.flush()
        audit.record(
            db,
            p.id,
            "update",
            "user",
            u.id,
            before=before,
            after=audit.snap(u),
            label=f"Login {u.username} removed (switched off)",
        )
    else:
        audit.record(db, p.id, "delete", "user", u.id, before=audit.snap(u), label=f"Login {u.username} removed")
        db.delete(u)
    db.commit()
    return S.UserRemoved(removed=not used, switched_off=used)


@router.post("/users/{user_id}/reset-password", status_code=204)
def reset_password(
    user_id: int,
    body: S.ResetPasswordIn,
    p: Principal = Depends(require("users.manage")),
    db: Session = Depends(get_db),
) -> Response:
    u = _get_user(db, user_id)
    accounts.set_password(u, body.new_password, keep_to_send=True)  # "Send login details" can email it
    revoke_all(db, u.id)
    audit.record(db, p.id, "reset_password", "user", u.id)
    db.commit()
    return Response(status_code=204)


@router.post("/users/send-login-details", response_model=list[S.LoginDetailsLine])
def send_login_details(
    body: S.LoginDetailsIn, p: Principal = Depends(require("users.manage")), db: Session = Depends(get_db)
) -> list[S.LoginDetailsLine]:
    """Emails the chosen logins their username and password (S, 2026-12-18)."""
    return [S.LoginDetailsLine.model_validate(x) for x in accounts.send_login_details(db, p, body.user_ids)]


@router.post("/users/{user_id}/send-reset-link", response_model=S.EmailSentOut)
def send_reset_link(
    user_id: int, p: Principal = Depends(require("users.manage")), db: Session = Depends(get_db)
) -> S.EmailSentOut:
    """Emails the person a password reset link, valid for 10 minutes (S, 2026-12-18)."""
    return S.EmailSentOut(to=accounts.admin_send_reset(db, p, user_id))


@router.put("/users/{user_id}/companies", response_model=S.UserOut)
def set_user_companies(
    user_id: int, body: S.CompanyIdsIn, p: Principal = Depends(require("users.manage")), db: Session = Depends(get_db)
) -> S.UserOut:
    """Limit a user to some companies. An empty list means every company."""
    u = _get_user(db, user_id)
    before = [c.id for c in u.companies]
    comps = _companies(db, body.company_ids)
    db.execute(delete(UserCompanyAccess).where(UserCompanyAccess.user_id == u.id))
    db.add_all(UserCompanyAccess(user_id=u.id, company_id=c.id) for c in comps)
    db.flush()
    db.expire(u, ["companies"])
    audit.record(
        db,
        p.id,
        "set_companies",
        "user",
        u.id,
        before={"companies": before},
        after={"companies": [c.id for c in comps]},
    )
    db.commit()
    return present.user_out(u)


# ---------------------------------------------------------------- roles and permissions
def _role_out(db: Session, r: Role) -> S.RoleOut:
    people = list(db.scalars(select(User).where(User.role_id == r.id).order_by(User.full_name, User.id)).unique())
    keys = {x.key for x in r.permissions}
    approves = db.scalars(
        select(AssetCategory.name)
        .join(AssetCategoryApprover, AssetCategoryApprover.category_id == AssetCategory.id)
        .where(AssetCategoryApprover.role_id == r.id)
        .order_by(AssetCategory.id)
    )
    return S.RoleOut(
        id=r.id,
        key=r.key,
        name=r.name,
        description=r.description,
        is_system=r.is_system,
        permissions=[x.key for x in r.permissions],
        user_count=len(people),
        asset_category_ids=[c.id for c in r.asset_categories],
        special=permission_guide.is_special(keys),
        people=[
            S.RolePerson(
                id=u.id, name=u.full_name, username=u.username, is_active=u.is_active, leave_approval=u.leave_approval
            )
            for u in people
        ],
        asset_types=[c.name for c in r.asset_categories],
        approves_assets=list(approves),
        how_it_works=[
            S.RoleStep(text=t, link_label=label, link=link)
            for t, label, link in permission_guide.how_it_works(keys, bool(r.asset_categories))
        ],
    )


def _asset_types(db: Session, r: Role, ids: list[int]) -> None:
    """S, 2026-12-22: limit a role to some asset types (empty = every type). Not for the System Administrator."""
    ids = sorted(set(ids))
    if ids and r.key == ADMIN_ROLE:
        raise conflict("The System Administrator role always handles every asset type.")
    rows = list(db.scalars(select(AssetCategory).where(AssetCategory.id.in_(ids)))) if ids else []
    if len(rows) != len(ids):
        raise invalid("Unknown asset type.", {"field": "assetCategoryIds"})
    if ids and r.id is not None:
        # S, 2026-12-23: the role must keep every type it approves hand-overs for (Asset categories page)
        approves = db.scalars(
            select(AssetCategory)
            .join(AssetCategoryApprover, AssetCategoryApprover.category_id == AssetCategory.id)
            .where(AssetCategoryApprover.role_id == r.id, AssetCategory.id.not_in(ids))
            .order_by(AssetCategory.name)
        ).all()
        if approves:
            names = ", ".join(x.name for x in approves)
            raise invalid(
                f"{r.name} approves hand-overs for {names}. Tick {names} here too, or first take {r.name} off "
                '"Approved by roles" for it on the Asset categories page.',
                {"field": "assetCategoryIds"},
            )
    r.asset_categories = rows


def _permissions(db: Session, keys: list[str]) -> list[Permission]:
    keys = sorted(set(keys))
    rows = list(db.scalars(select(Permission).where(Permission.key.in_(keys)))) if keys else []
    unknown = set(keys) - {r.key for r in rows}
    if unknown:
        raise invalid("Unknown permission.", {"field": "permissions", "unknown": sorted(unknown)})
    return rows


def _set_permissions(db: Session, r: Role, perms: list[Permission]) -> None:
    db.execute(delete(RolePermission).where(RolePermission.role_id == r.id))
    db.add_all(RolePermission(role_id=r.id, permission_id=x.id) for x in perms)
    db.flush()
    db.expire(r, ["permissions"])


@router.get("/permissions", response_model=list[S.PermissionOut])
def list_permissions(
    _: Principal = Depends(require("roles.manage")), db: Session = Depends(get_db)
) -> list[S.PermissionOut]:
    return [S.PermissionOut.model_validate(x) for x in db.scalars(select(Permission).order_by(Permission.id))]


@router.get("/permissions/guide", response_model=list[S.PermissionSection])
def permissions_guide(_: Principal = Depends(require("roles.manage"))) -> list[S.PermissionSection]:
    """The permissions in the order and words the Roles page shows them (S, 2026-12-23)."""
    return [
        S.PermissionSection(
            key=s.key,
            title=s.title,
            about=s.about,
            items=[S.PermissionItem(key=i.key, title=i.title, help=i.help, needs=list(i.needs)) for i in s.items],
        )
        for s in permission_guide.SECTIONS
    ]


@router.get("/roles", response_model=list[S.RoleOut])
def list_roles(_: Principal = Depends(require("roles.manage")), db: Session = Depends(get_db)) -> list[S.RoleOut]:
    return [_role_out(db, r) for r in db.scalars(select(Role).order_by(Role.id)).unique()]


@router.post("/roles", response_model=S.RoleOut, status_code=201)
def create_role(
    body: S.RoleIn, p: Principal = Depends(require("roles.manage")), db: Session = Depends(get_db)
) -> S.RoleOut:
    perms = _permissions(db, body.permissions)
    r = Role(key=body.key, name=body.name, description=body.description, is_system=False)
    db.add(r)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise conflict("A role with this key or name already exists.") from exc
    _set_permissions(db, r, perms)
    _asset_types(db, r, body.asset_category_ids)
    audit.record(db, p.id, "create", "role", r.id, after=audit.snap(r) | {"permissions": [x.key for x in perms]})
    db.commit()
    return _role_out(db, r)


@router.patch("/roles/{role_id}", response_model=S.RoleOut)
def update_role(
    role_id: int, body: S.RolePatch, p: Principal = Depends(require("roles.manage")), db: Session = Depends(get_db)
) -> S.RoleOut:
    r = db.get(Role, role_id)
    if r is None:
        raise not_found("Role")
    if r.key == ADMIN_ROLE and body.permissions is not None:
        raise conflict("The System Administrator role always has every permission.")
    before = audit.snap(r) | {"permissions": [x.key for x in r.permissions]}
    if body.name:
        r.name = body.name
    if body.description is not None:
        r.description = body.description
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise conflict("A role with this name already exists.") from exc
    if body.permissions is not None:
        _set_permissions(db, r, _permissions(db, body.permissions))
    if body.asset_category_ids is not None:
        _asset_types(db, r, body.asset_category_ids)
        db.flush()
    audit.record(
        db,
        p.id,
        "update",
        "role",
        r.id,
        before=before,
        after=audit.snap(r) | {"permissions": [x.key for x in r.permissions]},
    )
    db.commit()
    return _role_out(db, r)


@router.delete("/roles/{role_id}", status_code=204)
def delete_role(
    role_id: int, p: Principal = Depends(require("roles.manage")), db: Session = Depends(get_db)
) -> Response:
    r = db.get(Role, role_id)
    if r is None:
        raise not_found("Role")
    if r.is_system:
        raise conflict("Built-in roles cannot be deleted.")
    if db.scalar(select(func.count()).select_from(User).where(User.role_id == r.id)):
        raise conflict("Move the users of this role to another role first.")
    audit.record(db, p.id, "delete", "role", r.id, before=audit.snap(r))
    db.delete(r)
    db.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------- rules
def _rules_out(r: RuleSet | None, config: RulesConfig, company_id: int | None, inherited: bool) -> S.RulesOut:
    return S.RulesOut(
        company_id=company_id,
        version=r.version if r else 0,
        inherited=inherited,
        config=config,
        created_at=r.created_at if r else None,
    )


@router.get("/rules", response_model=S.RulesOut)
def get_rules(
    company_id: int | None = None, p: Principal = Depends(current_principal), db: Session = Depends(get_db)
) -> S.RulesOut:
    """Rules in force for a company (its own override, else the group set). Without company_id: the group set."""
    if company_id is not None:
        ensure_company(p, company_id, "Company")
    config, row, inherited = rules_svc.effective(db, company_id)
    return _rules_out(row, config, company_id, inherited)


@router.put("/rules", response_model=S.RulesOut)
def put_rules(
    body: S.RulesIn, p: Principal = Depends(require("rules.edit")), db: Session = Depends(get_db)
) -> S.RulesOut:
    if body.company_id is not None:
        if db.get(Company, body.company_id) is None:
            raise not_found("Company")
        ensure_company(p, body.company_id, "Company")
    elif p.company_ids is not None:
        raise forbidden("Only users with access to every company can change the group rules.")
    before, _, _ = rules_svc.effective(db, body.company_id)
    row = rules_svc.save(db, body.company_id, body.config, p.id)
    audit.record(
        db,
        p.id,
        "update",
        "rule_set",
        row.id,
        body.company_id,
        before=before.model_dump(mode="json"),
        after=body.config.model_dump(mode="json"),
        label=audit.describe(db, "rule_set", row.id, {"company_id": body.company_id}),
    )
    db.commit()
    return _rules_out(row, body.config, body.company_id, False)


@router.get("/rules/history", response_model=list[S.RulesOut])
def rules_history(
    company_id: int | None = None, p: Principal = Depends(require("rules.edit")), db: Session = Depends(get_db)
) -> list[S.RulesOut]:
    if company_id is not None:
        ensure_company(p, company_id, "Company")
    return [
        _rules_out(r, RulesConfig.model_validate(r.config), company_id, False)
        for r in rules_svc.history(db, company_id)
    ]
