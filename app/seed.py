"""Loads the starting data. Safe to run more than once (existing rows are left alone).

python -m app.seed                      permissions, roles, leave types, rules, admin login
python -m app.seed --demo               the above plus demo companies, logins (password demo123) and employees
python -m app.seed --admin-password X   set the admin password (otherwise a random one is printed once)
python -m app.seed --data FILE          load real employees, leaves and tickets from a JSON file
                                        (same layout as seed_data/demo.json, made by build_master_data.py).
                                        Companies are created from the employees' "company" names.
python -m app.seed --visas FILE         load the visit visa and cancelled visa lists (made by build_visas_data.py),
                                        once: skipped when either list already has records
python -m app.seed --leave-salary FILE  load leave salary payments (made by build_leave_salary.py), once:
                                        skipped when payments are already recorded
python -m app.seed --add-leave-salary FILE  add more leave salary payments (same format; "paidOn" may be empty);
    payments already recorded for the same person and months are skipped, so it is safe to rerun. A later
    --replace-leave-salary removes these too: run --add-leave-salary again after it.
python -m app.seed --replace-leave-salary FILE   load them again: removes the payments loaded from a file
                                        before (payments HR recorded in the app are kept) and loads the file
python -m app.seed --bank FILE          fill in bank details (mode, bank name, IBAN / card no) of existing employees
                                        by emp no (made by build_bank_data.py); can be run again
python -m app.seed --home-bank FILE     fill in home country bank details of existing employees by emp no
                                        (made by build_home_bank_data.py); can be run again
python -m app.seed --assets FILE        add assets from the old asset list (made by build_assets_data.py); assets whose
                                        ID is already in the app are left alone, so it can be run again
python -m app.seed --employee-login SPE097 [--employee-password X]   a login with the Employee role for that
                                        employee (username = emp no in small letters); sees only their own details
                                        and assets. A random password is printed once when none is given.
python -m app.seed --logins             also create the manager, hr1 and hr2 logins with random passwords
python -m app.seed --logins --logins-password X   the same, all three with password X
python -m app.seed --owner-logins owners.json --passwords-out Login_Passwords.xlsx   the owners' email logins
                                        (Manager role, username = email), e.g. in the same run as the admin
python -m app.seed --staff-logins FILE --passwords-out Login_Passwords.xlsx   a login for every active category A
                                        employee (username = employee code, own strong password) and the owners,
                                        emails from FILE (made by import/build_staff_logins.py); new passwords are
                                        added to the Excel file. Can be run again: existing logins are kept.
"""

import argparse
import json
import secrets
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic.alias_generators import to_snake
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from app.clock import today
from app.db import SessionLocal
from app.models import (
    AirTicket,
    Asset,
    AssetCategory,
    AssetMovement,
    Cancellation,
    Company,
    Department,
    DocumentRenewal,
    Employee,
    EmployeeDocument,
    LeaveRequest,
    LeaveSalaryPayment,
    LeaveType,
    Permission,
    Role,
    RolePermission,
    RuleSet,
    User,
    VisitVisa,
)
from app.rules.leave_rules import DEFAULT_RULES, leave_days, leave_salary_by_default, open_end
from app.schemas import check_bank_account
from app.security import hash_password

DEMO_COMPANIES = [("SPL", "Sabin Plastic"), ("SSG", "Sabin Signs"), ("TRD", "Trading")]

PERMISSIONS = [
    ("dashboard.view", "View dashboard", "Dashboard"),
    ("employees.view", "View employees and search", "Employees"),
    ("employees.edit", "Add and edit employees", "Employees"),
    ("assets.people", "Find people by name or number only: on the leave form, or to give them an asset", "Employees"),
    ("leaves.view", "View leaves", "Leave"),
    ("leaves.edit", "Add and edit leaves", "Leave"),
    ("leaves.stand_in", "Approve leave in the place of someone else", "Leave"),
    ("users.manage", "Manage user logins", "Administration"),
    ("roles.manage", "Create roles and set permissions", "Administration"),
    ("rules.edit", "Edit leave and ticket rules", "Administration"),
    ("data.export", "Export data to Excel", "Reports"),
    ("documents.view", "View passport, Emirates ID and visa expiry", "Documents"),
    ("documents.edit", "Update and renew passports, Emirates IDs and visas", "Documents"),
    ("visas.manage", "Manage visit visas, make employees and cancel visas", "Visas"),
    ("reports.view", "View and download reports", "Reports"),
    ("assets.view", "View assets and who has them", "Assets"),
    ("assets.manage", "Add, edit and give out assets; ask for returns and transfers", "Assets"),
    ("assets.approve", "Approve asset returns and transfers", "Assets"),
    ("assets.history", "See the full history of an asset", "Assets"),
    ("assets.documents", "Renew asset documents (Mulkiya, insurance) with the new date and scan", "Assets"),
    ("files.view", "Open employee and visit visa document folders", "Documents"),
    ("files.upload", "Upload, replace and remove documents", "Documents"),
    ("files.private", "Open private documents", "Documents"),
    ("self.view", "See own details and assets, ask to hand back own assets", "My account"),
    ("team.leaves", "Approve first and record leave for the employees they head", "My account"),
    ("team.assign", "Assign employees to a head of department", "Leave"),
    ("increments.manage", "See and record salary increments with their documents", "Increments"),
    ("leave_salary.view", "See leave salary: who is paid, until when, and what is due", "Leave salary"),
    ("leave_salary.manage", "Record and correct leave salary payments", "Leave salary"),
    ("leave_salary.request", "Request leave salary for an employee", "Leave salary"),
    ("licenses.view", "View trade licenses and their documents", "Company"),
    ("licenses.manage", "Add trade licenses, upload and renew their documents", "Company"),
]
# about the person's own employee record or team: the administrator's login is not an employee's
SELF_ONLY = {"self.view", "team.leaves"}

ROLES: list[tuple[str, str, str, list[str]]] = [
    (
        "administrator",
        "System Administrator",
        "Full access. Manages logins, roles and permissions, and leave rules.",
        [p[0] for p in PERMISSIONS if p[0] not in SELF_ONLY],
    ),
    # S, 2026-12-23: the office roles as S approved them on the permission map (migration 0059 sets them live)
    (
        "manager",
        "Manager",
        "Views everyone in their divisions, renews documents, gives out assets and approves hand-overs.",
        [
            "dashboard.view",
            "employees.view",
            "leaves.view",
            "team.assign",
            "leave_salary.view",
            "increments.manage",
            "documents.view",
            "documents.edit",
            "files.view",
            "files.upload",
            "assets.view",
            "assets.manage",
            "assets.approve",
            "assets.history",
            "assets.documents",
            "licenses.view",
            "licenses.manage",
            "reports.view",
            "data.export",
            "self.view",
        ],
    ),
    (
        "hr_manager",
        "HR manager",
        "Everything HR does, and also sees leave salary, handles increments and approves asset hand-overs.",
        [
            "dashboard.view",
            "employees.view",
            "employees.edit",
            "visas.manage",
            "leaves.view",
            "leaves.edit",
            "leaves.stand_in",
            "team.assign",
            "leave_salary.view",
            "leave_salary.request",
            "increments.manage",
            "documents.view",
            "documents.edit",
            "files.view",
            "files.upload",
            "files.private",
            "assets.view",
            "assets.manage",
            "assets.approve",
            "assets.history",
            "assets.documents",
            "reports.view",
            "data.export",
            "self.view",
        ],
    ),
    (
        "hr",
        "HR",
        "Enters and edits employees and leaves, and tracks document renewals. Asks for leave salary, but does not see "
        "payments or increments.",
        [
            "dashboard.view",
            "employees.view",
            "employees.edit",
            "visas.manage",
            "leaves.view",
            "leaves.edit",
            "team.assign",
            "leave_salary.request",
            "documents.view",
            "documents.edit",
            "files.view",
            "files.upload",
            "files.private",
            "assets.view",
            "assets.manage",
            "assets.history",
            "assets.documents",
            "reports.view",
            "data.export",
            "self.view",
        ],
    ),
    (
        "finance",
        "Finance",
        "Views employees and leaves, records leave salary and increments, renews documents and handles assets.",
        [
            "dashboard.view",
            "employees.view",
            "leaves.view",
            "team.assign",
            "leave_salary.view",
            "leave_salary.manage",
            "increments.manage",
            "documents.view",
            "documents.edit",
            "files.view",
            "files.upload",
            "assets.view",
            "assets.manage",
            "assets.approve",
            "assets.history",
            "assets.documents",
            "licenses.view",
            "licenses.manage",
            "reports.view",
            "data.export",
            "self.view",
        ],
    ),
]

ROLES.append(
    (
        "employee",
        "Employee",
        "An employee's own login: sees only their own details and assets, and can ask to hand back an asset.",
        ["self.view", "assets.people"],
    )
)

# S, 2026-12-22: an employee who handles the IT assets (Deepak, SPE013): sees and gives out only the IT asset types,
# finds people by name and number without seeing their details, and approves those types' hand-backs
IT_ROLE = "it_asset_handler"
IT_ASSET_TYPES = ("LAP", "MOB", "TAB", "KBM")  # Laptop, Mobile, Tablet, Keyboard and mouse
ROLES.append(
    (
        IT_ROLE,
        "IT asset handler",
        "An employee's own login that also gives out the IT assets (laptops, mobiles, tablets, keyboard and mouse) "
        "and approves their hand-backs. Finds people by name and number only.",
        ["self.view", "assets.view", "assets.manage", "assets.people"],
    )
)

ROLES.append(
    (
        "head_of_department",
        "Head of department",
        "An employee's own login that also approves first, and records, leave for the employees they head.",
        ["self.view", "team.leaves", "assets.people"],
    )
)

LEAVE_TYPES = [
    ("annual", "Annual leave"),
    ("emergency", "Emergency leave"),
    ("sick", "Sick leave"),
    ("maternity", "Maternity leave"),
    ("other", "Other leave"),
]

DEMO_USERS = [
    ("manager", "Operations Manager", "manager@example.com", "manager"),
    ("hr1", "HR Officer 1", "hr1@example.com", "hr"),
    ("hr2", "HR Officer 2", "hr2@example.com", "hr"),
    ("finance1", "Finance Officer", "finance1@example.com", "finance"),
]
REAL_LOGINS = ("manager", "hr1", "finance1")  # made by --logins for live use; the rest are demo/test logins only
# which leave approval each demo login gives (set per person on the Users page)
DEMO_LEAVE_APPROVAL = {"manager": "manager", "hr1": "hr", "finance1": "finance"}
DEMO_PASSWORD = "demo123"  # noqa: S105 - demo logins only, never used with --demo off

DEMO_FILE = Path(__file__).parent / "seed_data" / "demo.json"


def _get_or_add(db: Session, model: Any, lookup: dict[str, Any], **values: Any) -> Any:
    row = db.scalar(select(model).filter_by(**lookup))
    if row is None:
        row = model(**lookup, **values)
        db.add(row)
        db.flush()
    return row


def _seed_it_role(db: Session) -> None:
    """The IT asset handler works with the IT asset types and approves their hand-backs (S, 2026-12-22). Only fills
    in what is not set yet, so changes made on the Roles and Asset categories pages stay. A category that had no
    approver roles also gets the Manager, so managers keep approving it as before."""
    role = db.scalar(select(Role).where(Role.key == IT_ROLE))
    manager = db.scalar(select(Role).where(Role.key == "manager"))
    cats = list(db.scalars(select(AssetCategory).where(AssetCategory.code.in_(IT_ASSET_TYPES))))
    if role is None or not cats:
        return
    if not role.asset_categories:
        role.asset_categories = cats
    for c in cats:
        if role not in c.approver_roles:
            c.approver_roles = [*c.approver_roles, *([manager] if manager and not c.approver_roles else []), role]
    db.flush()


def seed_base(db: Session, admin_password: str | None) -> str | None:
    """Returns the generated admin password when one was made up."""
    perms = {
        key: _get_or_add(db, Permission, {"key": key}, label=label, group_name=group)
        for key, label, group in PERMISSIONS
    }
    # S, 2026-12-23: a permission unticked on the Roles page must stay unticked when a seed command is run again, so
    # only a new role (or a new installation) gets the default list; the administrator always gets everything
    first_time = db.scalar(select(User.id).limit(1)) is None
    for key, name, desc, keys in ROLES:
        is_new = db.scalar(select(Role.id).where(Role.key == key)) is None
        same_name = db.scalar(select(Role).where(Role.name == name, Role.key != key))
        if same_name is not None and db.scalar(select(Role.id).where(Role.key == key)) is None:
            same_name.key, same_name.is_system = key, True  # a role made by hand with this name before (S's IT role)
            db.flush()
        role = _get_or_add(db, Role, {"key": key}, name=name, description=desc, is_system=True)
        if not (first_time or is_new or key == "administrator"):
            continue
        have = set(db.scalars(select(RolePermission.permission_id).where(RolePermission.role_id == role.id)))
        for k in keys:
            if perms[k].id not in have:
                db.add(RolePermission(role_id=role.id, permission_id=perms[k].id))
    _seed_it_role(db)
    for code, name in LEAVE_TYPES:
        _get_or_add(db, LeaveType, {"code": code}, name=name)
    if db.scalar(select(RuleSet.id).where(RuleSet.company_id.is_(None))) is None:
        db.add(RuleSet(company_id=None, config=DEFAULT_RULES.model_dump(mode="json"), version=1))
    db.flush()
    generated = None
    if db.scalar(select(User.id).where(User.username == "admin")) is None:
        if not admin_password:
            admin_password = generated = secrets.token_urlsafe(12)
        admin_role = db.scalar(select(Role).where(Role.key == "administrator"))
        assert admin_role is not None  # noqa: S101
        db.add(
            User(
                username="admin",
                full_name="System Administrator",
                email="admin@example.com",
                password_hash=hash_password(admin_password),
                role_id=admin_role.id,
            )
        )
    elif admin_password:
        admin = db.scalar(select(User).where(User.username == "admin"))
        assert admin is not None  # noqa: S101
        admin.password_hash = hash_password(admin_password)
    db.flush()
    return generated


def _d(s: str) -> date | None:
    return date.fromisoformat(s) if s else None


def company_code(name: str, taken: set[str]) -> str:
    """A short unique code from the initials, e.g. SABIN PLASTIC WORKSHOP -> SPW."""
    words = [w for w in "".join(ch if ch.isalnum() else " " for ch in name.upper()).split() if w]
    base = ("".join(w[0] for w in words) if len(words) > 1 else (words[0][:4] if words else "CO"))[:8] or "CO"
    code, n = base, 2
    while code in taken:
        code, n = f"{base[:8]}{n}", n + 1
    taken.add(code)
    return code


def ensure_companies(db: Session, names: list[str]) -> dict[str, Company]:
    """Companies by exact name, creating the ones that do not exist yet."""
    have = {c.name: c for c in db.scalars(select(Company))}
    taken = {c.code for c in have.values()}
    for name in names:
        if name not in have:
            have[name] = Company(code=company_code(name, taken), name=name)
            db.add(have[name])
    db.flush()
    return have


def seed_demo(db: Session) -> None:
    for code, name in DEMO_COMPANIES:
        _get_or_add(db, Company, {"code": code}, name=name)
    roles = {r.key: r for r in db.scalars(select(Role))}
    for username, full, email, role in DEMO_USERS:
        _get_or_add(
            db,
            User,
            {"username": username},
            full_name=full,
            email=email,
            password_hash=hash_password(DEMO_PASSWORD),
            role_id=roles[role].id,
            leave_approval=DEMO_LEAVE_APPROVAL.get(username),
        )
    admin = db.scalar(select(User).where(User.username == "admin"))
    if admin is not None and db.scalar(select(Employee.id).limit(1)) is None:
        admin.password_hash = hash_password(DEMO_PASSWORD)
    db.flush()
    load_data(db, json.loads(DEMO_FILE.read_text(encoding="utf-8")))


def seed_logins(db: Session, password: str | None = None) -> dict[str, str]:
    """Creates the manager and hr1 logins that do not exist yet, with the given password or a random one
    (S, 2026-12-11: one HR officer for now). Returns {username: new password}."""
    roles = {r.key: r for r in db.scalars(select(Role))}
    made: dict[str, str] = {}
    for username, full, email, role in DEMO_USERS:
        if username not in REAL_LOGINS:
            continue
        if db.scalar(select(User.id).where(User.username == username)) is None:
            made[username] = password or secrets.token_urlsafe(9)
            db.add(
                User(
                    username=username,
                    full_name=full,
                    email=email,
                    password_hash=hash_password(made[username]),
                    role_id=roles[role].id,
                    leave_approval=DEMO_LEAVE_APPROVAL.get(username),  # so Approvals shows for them
                )
            )
    db.flush()
    return made


def load_data(db: Session, data: dict[str, Any]) -> bool:
    """Loads employees, leaves, renewals and tickets. Does nothing (returns False) if any employee exists,
    so real and demo data are never mixed."""
    if db.scalar(select(Employee.id).limit(1)) is not None:
        return False
    users = {u.full_name: u.id for u in db.scalars(select(User))}
    companies = ensure_companies(db, list(dict.fromkeys(x["company"] for x in data["employees"])))
    types = {t.code: t for t in db.scalars(select(LeaveType))}
    by_no: dict[str, Employee] = {}
    for x in data["employees"]:
        comp = companies[x["company"]]
        dept = _get_or_add(db, Department, {"company_id": comp.id, "name": x["department"]})
        e = Employee(
            company_id=comp.id,
            department_id=dept.id,
            emp_no=x["empNo"],
            first_name=x["firstName"],
            last_name=x["lastName"],
            gender=x["gender"],
            nationality=x["nationality"],
            designation=x["designation"],
            category=x["category"],
            joining_date=date.fromisoformat(x["joiningDate"]),
            ticket_eligible=x["ticketEligible"],
            mobile=x["mobile"],
            email=x["email"],
            status=x["status"].lower(),
            leaving_date=_d(x.get("leavingDate", "")),
            legal_name=x.get("fullName", ""),
            date_of_birth=_d(x.get("dateOfBirth", "")),
            visa_sponsor=x.get("visaSponsor", ""),
            division=x.get("division", ""),
            leave_salary_eligible=leave_salary_by_default(x["empNo"], x["nationality"], x.get("division", "")),
            visa_file_number=x.get("visaFileNumber", ""),
            person_code=x.get("personCode", ""),
            home_state=x.get("homeState", ""),
            religion=x.get("religion", ""),
            family=x.get("family", ""),
            food_preference=x.get("foodPreference", ""),
            marital_status=x.get("maritalStatus", ""),
            branch=x.get("branch", ""),
        )
        for doc_type, num, exp in (
            ("passport", "passportNumber", "passportExpiry"),
            ("emirates_id", "emiratesIdNumber", "emiratesIdExpiry"),
            ("visit_visa", "visitVisaNumber", "visitVisaExpiry"),
            ("residence_visa", "residenceVisaNumber", "residenceVisaExpiry"),
            ("work_permit", "workPermitNumber", "workPermitExpiry"),
        ):
            expiry = _d(x.get(exp, ""))
            if expiry:
                e.documents.append(EmployeeDocument(doc_type=doc_type, doc_number=x.get(num, ""), expiry_date=expiry))
        db.add(e)
        by_no[e.emp_no] = e
    db.flush()
    hr1 = users.get("HR Officer 1")
    manager = users.get("Operations Manager")
    for lv in data["leaves"]:
        e = by_no[lv["empNo"]]
        start, end = date.fromisoformat(lv["from"]), _d(lv.get("to", ""))  # empty "to" = not back yet
        decided = lv["status"] in ("approved", "rejected")
        imported = lv.get("source") == "excel"  # from the old sheet: nobody in the app recorded or approved it
        db.add(
            LeaveRequest(
                employee_id=e.id,
                leave_type_id=types[lv["type"]].id,
                start_date=start,
                end_date=end,
                days=leave_days(start, end or open_end(start, today())),
                status=lv["status"],
                reason=lv.get("reason", ""),
                requested_by=None if imported else hr1,
                decided_by=manager if decided and not imported else None,
                decided_at=datetime.now(UTC) if decided else None,
                decision_note="Imported from the HR sheet" if imported else "",
            )
        )
    for r in data["renewals"]:
        e = by_no[r["empNo"]]
        doc = next(d for d in e.documents if d.doc_type == r["doc"])
        db.add(
            DocumentRenewal(
                employee_document_id=doc.id,
                old_number=doc.doc_number,
                new_number=r["newNumber"] or doc.doc_number,
                old_expiry=date.fromisoformat(r["oldExpiry"]),
                new_expiry=date.fromisoformat(r["newExpiry"]),
                renewed_on=date.fromisoformat(r["renewedOn"]),
                renewed_by=users.get(r["by"]),
                note=r["note"],
            )
        )
    for t in data["tickets"]:
        e = by_no[t["empNo"]]
        db.add(
            AirTicket(
                employee_id=e.id,
                issued_on=date.fromisoformat(t["issuedOn"]),
                destination=t["destination"],
                note=t["note"],
                issued_by=users.get(t["by"]),
            )
        )
    db.flush()
    # Each ticket on record belongs to the leave that starts that day: mark that leave's ticket as given.
    for stmt in LINK_TICKETS_SQL:
        db.execute(text(stmt))
    return True


LINK_TICKETS_SQL = (
    """UPDATE air_tickets t SET leave_id = l.id FROM leave_requests l
       WHERE t.leave_id IS NULL AND l.employee_id = t.employee_id AND l.start_date = t.issued_on
         AND l.status IN ('pending', 'approved')""",
    """UPDATE leave_requests l SET ticket_provided = true,
         ticket_note = CASE WHEN l.ticket_note = '' THEN t.note ELSE l.ticket_note END
       FROM air_tickets t WHERE t.leave_id = l.id AND l.ticket_provided IS NULL""",
)


def load_leave_salary(db: Session, data: dict[str, Any], replace: bool = False) -> tuple[int, list[str]] | None:
    """Loads leave salary payments. Does nothing (returns None) if any payment is already recorded.
    With replace, first removes the payments an earlier load made (no created_by); payments HR
    recorded in the app have created_by and are kept.
    A row names an employee ("empNo") or someone on the cancelled visa list ("cancelCode", else
    "cancelName"), so load the visas first. Returns the number loaded and the people not found."""
    if replace:
        db.execute(delete(LeaveSalaryPayment).where(LeaveSalaryPayment.created_by.is_(None)))
    elif db.scalar(select(LeaveSalaryPayment.id).limit(1)):
        return None
    emp_ids = {no: i for no, i in db.execute(select(Employee.emp_no, Employee.id))}
    cancelled = list(db.execute(select(Cancellation.id, Cancellation.emp_code, Cancellation.full_name)))
    by_code = {code.upper(): cid for cid, code, _ in cancelled if code}
    by_name = {name.upper(): cid for cid, _, name in cancelled}
    missing: list[str] = []
    n = 0
    for x in data["leaveSalary"]:
        emp_id = emp_ids.get(x.get("empNo", ""))
        cancel_id = None
        if emp_id is None:
            code, name = x.get("cancelCode", ""), x.get("cancelName", "")
            cancel_id = by_code.get(code.upper()) if code else None
            cancel_id = cancel_id or by_name.get(name.upper())
        if emp_id is None and cancel_id is None:
            missing.append(x.get("empNo") or x.get("cancelCode") or x.get("cancelName", "?"))
            continue
        db.add(
            LeaveSalaryPayment(
                employee_id=emp_id,
                cancellation_id=cancel_id,
                period_from=date.fromisoformat(x["periodFrom"]) if x.get("periodFrom") else None,
                period_to=date.fromisoformat(x["periodTo"]) if x.get("periodTo") else None,
                paid_on=date.fromisoformat(x["paidOn"]) if x.get("paidOn") else None,
                voucher=x.get("voucher", ""),
                note=x.get("note", ""),
            )
        )
        n += 1
    db.flush()
    return n, sorted(set(missing))


def add_leave_salary(db: Session, data: dict[str, Any]) -> tuple[int, int, list[str]]:
    """Adds leave salary payments to those already recorded (S, 2026-12-10: new entries after the first load).
    Same file format as load_leave_salary; "paidOn" may be empty when the paid date is not known. A row whose
    person already has a payment for the same months is skipped, so this is safe to rerun.
    Returns (added, skipped, people not found)."""
    emp_ids = {no: i for no, i in db.execute(select(Employee.emp_no, Employee.id))}
    cancelled = list(db.execute(select(Cancellation.id, Cancellation.emp_code, Cancellation.full_name)))
    by_code = {code.upper(): cid for cid, code, _ in cancelled if code}
    by_name = {name.upper(): cid for cid, _, name in cancelled}
    have = {
        (e, c, f, t)
        for e, c, f, t in db.execute(
            select(
                LeaveSalaryPayment.employee_id,
                LeaveSalaryPayment.cancellation_id,
                LeaveSalaryPayment.period_from,
                LeaveSalaryPayment.period_to,
            )
        )
    }
    added, skipped, missing = 0, 0, []
    for x in data["leaveSalary"]:
        emp_id = emp_ids.get(x.get("empNo", ""))
        cancel_id = None
        if emp_id is None:
            code, name = x.get("cancelCode", ""), x.get("cancelName", "")
            cancel_id = by_code.get(code.upper()) if code else None
            cancel_id = cancel_id or by_name.get(name.upper())
        if emp_id is None and cancel_id is None:
            missing.append(x.get("empNo") or x.get("cancelCode") or x.get("cancelName", "?"))
            continue
        start = date.fromisoformat(x["periodFrom"]) if x.get("periodFrom") else None
        end = date.fromisoformat(x["periodTo"]) if x.get("periodTo") else None
        if (emp_id, cancel_id, start, end) in have:
            skipped += 1
            continue
        have.add((emp_id, cancel_id, start, end))
        db.add(
            LeaveSalaryPayment(
                employee_id=emp_id,
                cancellation_id=cancel_id,
                period_from=start,
                period_to=end,
                paid_on=date.fromisoformat(x["paidOn"]) if x.get("paidOn") else None,
                voucher=x.get("voucher", ""),
                note=x.get("note", ""),
            )
        )
        added += 1
    db.flush()
    return added, skipped, sorted(set(missing))


def seed_employee_login(
    db: Session, emp_no: str, password: str | None = None, role_key: str = "employee"
) -> tuple[str, str | None]:
    """A login with the Employee role (or role_key) for one employee (S, 2026-12-11: one for now, to see how it
    looks). Returns (username, password made up or None when the login was already there)."""
    e = db.scalar(select(Employee).where(Employee.emp_no == emp_no.strip().upper()))
    if e is None:
        raise SystemExit(f"No employee {emp_no} in the app.")
    have = db.scalar(select(User).where(User.employee_id == e.id))
    if have is not None:
        return have.username, None
    role = db.scalar(select(Role).where(Role.key == role_key))
    if role is None:
        raise SystemExit(f"The role {role_key} is missing: run alembic upgrade head first.")
    pw = password or secrets.token_urlsafe(12)
    username = e.emp_no.lower()
    db.add(
        User(
            username=username, full_name=e.full_name, password_hash=hash_password(pw), role_id=role.id, employee_id=e.id
        )
    )
    db.flush()
    return username, pw


DEMO_HEAD = ("SPE105", ("SPE007",))  # S, 2026-12-12: demo head of department Favas with SPE007 in his team


def seed_head(db: Session, emp_no: str, team: tuple[str, ...], password: str | None = None) -> dict[str, Any]:
    """A Head of department login for one employee and puts the team employees under them.
    Returns username, password (None when the login was already there), team (emp nos put under) and missing."""
    username, pw = seed_employee_login(db, emp_no, password, role_key="head_of_department")
    head = db.scalar(select(Employee).where(Employee.emp_no == emp_no.strip().upper()))
    assert head is not None  # seed_employee_login stops when missing
    placed, missing = [], []
    for no in team:
        e = db.scalar(select(Employee).where(Employee.emp_no == no.strip().upper()))
        if e is None or e.id == head.id:
            missing.append(no)
            continue
        if head not in e.heads:
            e.heads.append(head)
        placed.append(e.emp_no)
    db.flush()
    return {"username": username, "password": pw, "team": placed, "missing": missing}


UPDATE_FIELDS = {  # master JSON key -> employee column, for --update-employees
    "division": "division",
    "designation": "designation",
    "nationality": "nationality",
    "gender": "gender",
    "maritalStatus": "marital_status",
    "branch": "branch",
}


def add_employees(db: Session, data: dict[str, Any]) -> dict[str, Any]:
    """Adds employees from another master list (S, 2026-12-17: KSA and Qatar staff) without touching anyone already
    in the app: an emp no that exists is skipped. Rerunnable. Returns counts and the skipped emp nos.
    For people outside the UAE that are already loaded, only the category is brought in line with the file
    (S, 2026-12-17: Qatar drivers and store staff are category B, decided after the first load)."""
    have = set(db.scalars(select(Employee.emp_no)))
    rows = [x for x in data["employees"] if x["empNo"] not in have]
    by_no = {x["empNo"]: x for x in data["employees"]}
    fixed = []
    for old in db.scalars(select(Employee).where(Employee.emp_no.in_(have & by_no.keys()), Employee.country != "UAE")):
        if old.category != by_no[old.emp_no]["category"]:
            old.category = by_no[old.emp_no]["category"]
            fixed.append(old.emp_no)
    companies = ensure_companies(db, list(dict.fromkeys(x["company"] for x in rows)))
    for x in rows:
        comp = companies[x["company"]]
        dept = _get_or_add(db, Department, {"company_id": comp.id, "name": x["department"]})
        e = Employee(
            company_id=comp.id, department_id=dept.id, emp_no=x["empNo"], first_name=x["firstName"],
            last_name=x["lastName"], legal_name=x.get("fullName", ""), gender=x["gender"],
            nationality=x["nationality"], designation=x["designation"], category=x["category"],
            joining_date=date.fromisoformat(x["joiningDate"]), date_of_birth=_d(x.get("dateOfBirth", "")),
            marital_status=x.get("maritalStatus", ""), division=x.get("division", ""), branch=x.get("branch", ""),
            visa_sponsor=x.get("visaSponsor", ""), country=x["country"], status="active",
            leave_salary_eligible=leave_salary_by_default(x["empNo"], x["nationality"], x.get("division", "")),
        )  # fmt: skip
        for doc_type, num, exp in (
            ("passport", "passportNumber", "passportExpiry"),
            ("emirates_id", "idNumber", "idExpiry"),
        ):
            expiry = _d(x.get(exp, ""))
            if expiry:
                e.documents.append(EmployeeDocument(doc_type=doc_type, doc_number=x.get(num, ""), expiry_date=expiry))
        db.add(e)
    db.flush()
    skipped = sorted(x["empNo"] for x in data["employees"] if x["empNo"] in have)
    return {"added": len(rows), "skipped": skipped, "category_changed": sorted(fixed)}


def add_leaves(db: Session, data: dict[str, Any]) -> dict[str, Any]:
    """Adds leaves from another tracker (S, 2026-12-17: the Qatar annual leave tracker) to employees already in
    the app. A leave of the same employee starting the same day is skipped, so it is rerunnable. Returns counts.
    S, 2026-12-17: every tracker leave is already approved. A leave an earlier load put in as pending (reason
    "Planned in the ... leave tracker") is approved now; a pending leave entered in the app is never touched."""
    emps = {e.emp_no: e for e in db.scalars(select(Employee))}
    types = {t.code: t for t in db.scalars(select(LeaveType))}
    have = {(e, d) for e, d in db.execute(select(LeaveRequest.employee_id, LeaveRequest.start_date))}
    planned = {
        (lr.employee_id, lr.start_date): lr
        for lr in db.scalars(
            select(LeaveRequest).where(LeaveRequest.status == "pending", LeaveRequest.reason.like("Planned in the %"))
        )
    }
    out: dict[str, Any] = {"added": 0, "already": 0, "approved_now": 0, "no_employee": []}
    for lv in data["leaves"]:
        e = emps.get(lv["empNo"])
        if e is None:
            out["no_employee"].append(lv["empNo"])
            continue
        start, end = date.fromisoformat(lv["from"]), _d(lv.get("to", ""))
        if (e.id, start) in have:
            old = planned.pop((e.id, start), None)
            if old is not None and lv["status"] == "approved":
                old.status, old.decided_at, old.decision_note = (
                    "approved",
                    datetime.now(UTC),
                    "Imported from the HR sheet",
                )
                old.reason = lv.get("reason", "")
                out["approved_now"] += 1
            else:
                out["already"] += 1
            continue
        decided = lv["status"] in ("approved", "rejected")
        db.add(
            LeaveRequest(
                employee_id=e.id, leave_type_id=types[lv["type"]].id, start_date=start, end_date=end,
                days=leave_days(start, end or open_end(start, today())), status=lv["status"],
                reason=lv.get("reason", ""), decided_at=datetime.now(UTC) if decided else None,
                decision_note="Imported from the HR sheet" if decided else "",
            )
        )  # fmt: skip
        have.add((e.id, start))
        out["added"] += 1
    db.flush()
    out["no_employee"] = sorted(set(out["no_employee"]))
    return out


def update_employees(db: Session, data: dict[str, Any]) -> dict[str, int]:
    """Updates company, division, department, designation, nationality, gender, marital status and branch of employees
    that already exist (by emp no) from a master JSON file, without touching anything else (leaves, tickets,
    edits made in the app to other fields). Employees not in the database are skipped. Returns counts."""
    emps = {e.emp_no: e for e in db.scalars(select(Employee))}
    rows = [x for x in data["employees"] if x["empNo"] in emps]
    companies = ensure_companies(db, list(dict.fromkeys(x["company"] for x in rows)))
    counts = {"employees": 0, "changed": 0, "not_found": len(data["employees"]) - len(rows)}
    for x in rows:
        e = emps[x["empNo"]]
        comp = companies[x["company"]]
        dept = _get_or_add(db, Department, {"company_id": comp.id, "name": x["department"]})
        before = (e.company_id, e.department_id, *(getattr(e, c) for c in UPDATE_FIELDS.values()))
        e.company_id, e.department_id = comp.id, dept.id
        for k, c in UPDATE_FIELDS.items():
            if k in x:
                setattr(e, c, x[k])
        counts["employees"] += 1
        counts["changed"] += before != (e.company_id, e.department_id, *(getattr(e, c) for c in UPDATE_FIELDS.values()))
    db.flush()
    return counts


def load_bank_details(db: Session, data: dict[str, Any]) -> dict[str, int]:
    """Sets bank mode, bank name and IBAN / card number of existing employees (by emp no) from a JSON file made by
    build_bank_data.py. Overwrites what is there; nothing else on the employee changes. Returns counts."""
    emps = {e.emp_no: e for e in db.scalars(select(Employee))}
    counts = {"employees": 0, "changed": 0, "not_found": 0}
    for x in data["bank"]:
        e = emps.get(x["empNo"])
        if e is None:
            counts["not_found"] += 1
            continue
        new = (x.get("mode", ""), x.get("bankName", ""), check_bank_account(x.get("iban", "")))
        counts["employees"] += 1
        if (e.bank_mode, e.bank_name, e.bank_iban) != new:
            e.bank_mode, e.bank_name, e.bank_iban = new
            counts["changed"] += 1
    db.flush()
    return counts


HOME_BANK_FIELDS = {
    "accountNo": "home_bank_account_no",
    "holder": "home_bank_holder",
    "bankName": "home_bank_name",
    "branch": "home_bank_branch",
    "code": "home_bank_code",
    "currency": "home_bank_currency",
}


def load_home_bank_details(db: Session, data: dict[str, Any]) -> dict[str, int]:
    """Sets the home country bank details of existing employees (by emp no) from a JSON file made by
    build_home_bank_data.py. Overwrites those six fields; nothing else on the employee changes. Returns counts."""
    emps = {e.emp_no: e for e in db.scalars(select(Employee))}
    counts = {"employees": 0, "changed": 0, "not_found": 0}
    for x in data["homeBank"]:
        e = emps.get(x["empNo"])
        if e is None:
            counts["not_found"] += 1
            continue
        counts["employees"] += 1
        new = {c: str(x.get(k, "")).strip() for k, c in HOME_BANK_FIELDS.items()}
        if any(getattr(e, c) != v for c, v in new.items()):
            for c, v in new.items():
                setattr(e, c, v)
            counts["changed"] += 1
    db.flush()
    return counts


def load_assets(db: Session, data: dict[str, Any]) -> dict[str, int]:
    """Adds assets from a JSON file made by build_assets_data.py or build_vehicles_data.py. Adds the file's fields to
    the category when it does not have them yet, and renames the category's fields the file lists.
    An asset whose ID is already in the app is skipped. Each asset gets an "added" history line,
    and an "assigned" one when it is with an employee. Returns counts."""
    cats = {c.name.lower(): c for c in db.scalars(select(AssetCategory))}
    emps = {no: i for no, i in db.execute(select(Employee.emp_no, Employee.id))}
    have = {c.lower() for c in db.scalars(select(Asset.code))}
    counts = {"added": 0, "given": 0, "skipped": 0, "no_employee": 0}
    for x in data["assets"]:
        cat = cats.get(x["category"].lower())
        if cat is None:
            raise SystemExit(f"No asset category called {x['category']!r} in the app.")
        wanted = {f["key"]: f for f in data.get("fields", [])}
        # the category's own fields keep their place and settings but take the file's label (S renames them)
        fields = [{**f, "label": wanted[f["key"]]["label"]} if f["key"] in wanted else f for f in cat.fields]
        # a new field goes right after the field before it in the file, so related fields stay together
        prev = None
        for f in data.get("fields", []):
            if f["key"] not in {x["key"] for x in fields}:
                at = 0 if prev is None else next((i + 1 for i, x in enumerate(fields) if x["key"] == prev), len(fields))
                fields.insert(at, {"required": False, **f, "alert": bool(f.get("alert")) and f.get("type") == "date"})
            prev = f["key"]
        if fields != cat.fields:
            cat.fields = fields
        if x["code"].lower() in have:
            counts["skipped"] += 1
            continue
        have.add(x["code"].lower())
        emp_id = emps.get(x["empNo"]) if x.get("empNo") else None
        if x.get("empNo") and emp_id is None:
            counts["no_employee"] += 1
        added_on = date.fromisoformat(x["addedOn"]) if x.get("addedOn") else date.today()
        given_on = date.fromisoformat(x["assignedOn"]) if x.get("assignedOn") else added_on
        holder = "" if emp_id else x.get("holder", "")  # with someone who is not an employee
        a = Asset(
            category_id=cat.id, code=x["code"], name=x.get("name", ""), details=x.get("details", {}),
            notes=x.get("notes", ""), status="assigned" if emp_id or holder else "free", employee_id=emp_id,
            holder_name=holder, assigned_on=given_on if emp_id or holder else None,
        )  # fmt: skip
        db.add(a)
        db.flush()
        note = data.get("note", "Loaded from the old asset list")
        db.add(AssetMovement(asset_id=a.id, category_id=cat.id, kind="added", on_date=added_on, note=note))
        if emp_id:
            db.add(
                AssetMovement(
                    asset_id=a.id,
                    category_id=cat.id,
                    kind="assigned",
                    to_employee_id=emp_id,
                    on_date=given_on,
                    note=note,
                )  # fmt: skip
            )
            counts["given"] += 1
        counts["added"] += 1
    db.flush()
    return counts


def load_visas(db: Session, data: dict[str, Any]) -> bool:
    """Loads the visit visa list and the cancelled visa list. Does nothing (returns False) if either list
    already has records, so it can only run once."""
    if db.scalar(select(VisitVisa.id).limit(1)) or db.scalar(select(Cancellation.id).limit(1)):
        return False
    emp_ids = {no: i for no, i in db.execute(select(Employee.emp_no, Employee.id))}
    date_keys = {"visaInDate", "visaExpiryDate", "joiningDate"}
    for x in data.get("visitVisas", []):
        emp_id = emp_ids.get(x.get("convertedEmpNo", ""))
        cancelled = bool(x.get("cancelled")) and not emp_id
        skip = ("convertedEmpNo", "cancelled")
        fields = {to_snake(k): (_d(v) if k in date_keys else v) for k, v in x.items() if k not in skip}
        stage = "converted" if emp_id else "cancelled" if cancelled else "open"
        v = VisitVisa(**fields, stage=stage, employee_id=emp_id)
        db.add(v)
        if cancelled:  # the sheet said CANCELLED: the person is not joining
            db.flush()
            db.add(
                Cancellation(
                    source="visit_visa",
                    visit_visa_id=v.id,
                    emp_code=v.code,
                    full_name=v.full_name,
                    home_state=v.home_state,
                    company=v.company,
                    department=v.department,
                    designation=v.designation,
                    joining_date=v.joining_date,
                    visa_in_date=v.visa_in_date,
                    visa_expiry=v.visa_expiry_date,
                    visa_status=v.visa_status,
                    family=v.family,
                    comments=v.comments,
                )
            )
    cancel_dates = {
        "dateOfBirth",
        "joiningDate",
        "passportExpiry",
        "emiratesIdExpiry",
        "visaExpiry",
        "workPermitExpiry",
        "visaInDate",
        "lastWorkingDay",
        "residenceCancelDate",
    }
    for x in data.get("cancellations", []):
        fields = {to_snake(k): (_d(v) if k in cancel_dates else v) for k, v in x.items()}
        db.add(Cancellation(**fields, source="employee", employee_id=emp_ids.get(x["empCode"])))
    db.flush()
    return True


def run(db: Session, demo: bool, admin_password: str | None = None) -> str | None:
    generated = seed_base(db, admin_password)
    if demo:
        seed_demo(db)
        generated = None
    db.commit()
    return generated


def main() -> None:  # pragma: no cover - thin command line wrapper, run() is tested
    ap = argparse.ArgumentParser(description="Load starting data into the HR database.")
    ap.add_argument("--demo", action="store_true", help="also load demo logins and demo employees")
    ap.add_argument("--admin-password", help="password for the 'admin' login")
    ap.add_argument("--data", type=Path, help="JSON file with real employees, leaves and tickets")
    ap.add_argument("--visas", type=Path, help="JSON file with the visit visa and cancelled visa lists")
    ap.add_argument("--leave-salary", type=Path, help="JSON file with leave salary payments")
    ap.add_argument("--employee-login", help="emp no: create a login with the Employee role for this employee")
    ap.add_argument("--employee-password", help="password for --employee-login (otherwise a random one is printed)")
    ap.add_argument("--licenses", type=Path, help="JSON file with the trade licenses (import/build_licenses.py), once")
    ap.add_argument(
        "--demo-head",
        action="store_true",
        help=f"demo head of department login for {DEMO_HEAD[0]} (password demo123) with {', '.join(DEMO_HEAD[1])} "
        "in the team, and an Employee login (demo123) for each team member",
    )
    ap.add_argument(
        "--add-leave-salary",
        type=Path,
        help="JSON file with more leave salary payments: adds them, skips those already recorded",
    )
    ap.add_argument(
        "--replace-leave-salary",
        type=Path,
        help="JSON file with leave salary payments: replaces the payments loaded before (keeps those HR recorded)",
    )
    ap.add_argument(
        "--add-employees",
        type=Path,
        help="JSON file with more employees (import/build_gulf_data.py, KSA and Qatar): adds new emp nos only",
    )
    ap.add_argument(
        "--add-leaves",
        type=Path,
        help="JSON file with more leaves (import/build_qatar_leaves.py): adds them, skips ones already recorded",
    )
    ap.add_argument(
        "--update-employees",
        type=Path,
        help="master JSON file: update company, division, department, designation, nationality, gender, marital "
        "status and branch "
        "of existing employees (keeps all other data)",
    )
    ap.add_argument(
        "--accommodation", type=Path, help="JSON file with who lives where (import/build_accommodation.py), rerunnable"
    )
    ap.add_argument("--assets", type=Path, help="JSON file with assets from the old asset list (build_assets_data.py)")
    ap.add_argument("--home-bank", type=Path, help="JSON file with home country bank details (build_home_bank_data.py)")
    ap.add_argument("--bank", type=Path, help="JSON file with bank details of employees (build_bank_data.py)")
    ap.add_argument("--logins", action="store_true", help="create manager, hr1 and hr2 with random passwords")
    ap.add_argument("--logins-password", help="password for manager, hr1 and hr2 instead of random ones")
    ap.add_argument("--staff-logins", type=Path, help="JSON from import/build_staff_logins.py: SPE and owner logins")
    ap.add_argument("--passwords-out", type=Path, help="Excel file the new staff passwords are added to")
    ap.add_argument(
        "--owner-logins", type=Path, help="JSON with the owners' email logins (import/owners.json), made with the admin"
    )
    args = ap.parse_args()
    if (args.staff_logins or args.owner_logins) and not args.passwords_out:
        ap.error("--staff-logins and --owner-logins need --passwords-out, so the new passwords are saved")
    if args.demo and args.data:
        ap.error("use --demo or --data, not both")
    if args.leave_salary and args.replace_leave_salary:
        ap.error("use --leave-salary or --replace-leave-salary, not both")
    with SessionLocal() as db:
        generated = run(db, args.demo, args.admin_password)
        owners = None
        if args.owner_logins:
            from app import staff_logins

            owners = staff_logins.create(
                db, json.loads(args.owner_logins.read_text(encoding="utf-8")), others_only=True
            )
            staff_logins.write_excel(db, args.passwords_out, owners, today())
            db.commit()
        made = seed_logins(db, args.logins_password) if args.logins and not args.demo else {}
        loaded = None
        if args.data:
            data = json.loads(args.data.read_text(encoding="utf-8"))
            loaded = load_data(db, data)
        visas = None
        if args.visas:
            visa_data = json.loads(args.visas.read_text(encoding="utf-8"))
            visas = load_visas(db, visa_data)
        updated = None
        leaves_added = None
        if args.add_leaves:
            leaves_added = add_leaves(db, json.loads(args.add_leaves.read_text(encoding="utf-8")))
        added = None
        if args.add_employees:
            added = add_employees(db, json.loads(args.add_employees.read_text(encoding="utf-8")))
        if args.update_employees:
            updated = update_employees(db, json.loads(args.update_employees.read_text(encoding="utf-8")))
        bank = None
        if args.bank:
            bank = load_bank_details(db, json.loads(args.bank.read_text(encoding="utf-8")))
        home_bank = None
        if args.home_bank:
            home_bank = load_home_bank_details(db, json.loads(args.home_bank.read_text(encoding="utf-8")))
        assets = None
        if args.assets:
            assets = load_assets(db, json.loads(args.assets.read_text(encoding="utf-8")))
        salary = None
        if args.leave_salary:
            salary = load_leave_salary(db, json.loads(args.leave_salary.read_text(encoding="utf-8")))
        elif args.replace_leave_salary:
            text = args.replace_leave_salary.read_text(encoding="utf-8")
            salary = load_leave_salary(db, json.loads(text), replace=True)
        emp_login = None
        if args.employee_login:
            emp_login = seed_employee_login(db, args.employee_login, args.employee_password)
        head = seed_head(db, DEMO_HEAD[0], DEMO_HEAD[1], DEMO_PASSWORD) if args.demo_head else None
        # S, 2026-12-14: the team members get an Employee login too, to try the leave flow with the head
        team_logins = [seed_employee_login(db, no, DEMO_PASSWORD) for no in head["team"]] if head else []
        licenses_added = None
        if args.licenses:
            from app.services import licenses as license_svc

            licenses_added = license_svc.load(db, json.loads(args.licenses.read_text(encoding="utf-8")))
        acc = None
        if args.accommodation:
            from app.services import accommodation as acc_svc

            acc = acc_svc.load(db, json.loads(args.accommodation.read_text(encoding="utf-8")))
        extra = None
        if args.add_leave_salary:
            extra = add_leave_salary(db, json.loads(args.add_leave_salary.read_text(encoding="utf-8")))
        staff = None
        if args.staff_logins:
            from app import staff_logins

            staff = staff_logins.create(db, json.loads(args.staff_logins.read_text(encoding="utf-8")))
            staff_logins.write_excel(db, args.passwords_out, staff, today())  # saved before the commit: never lost
        db.commit()
    print("Seed done.")  # noqa: T201
    if owners is not None:
        print(f"Owner logins made: {', '.join(m.username for m in owners.made) or 'none'}, "  # noqa: T201
              f"already there: {owners.already}. Passwords in {args.passwords_out}.")  # fmt: skip
    if staff is not None:
        print(f"Staff logins made: {len(staff.made)}, already there: {staff.already}")  # noqa: T201
        print(f"Passwords saved in {args.passwords_out} (keep this file private).")  # noqa: T201
        if staff.emails_added:
            print("Email added to: " + ", ".join(staff.emails_added))  # noqa: T201
        print(f"Logins without email, give their details in person ({len(staff.no_email)}): "  # noqa: T201
              + ", ".join(f"{e.emp_no} {e.full_name}" for e in staff.no_email))  # fmt: skip
        for line in staff.not_made:
            print("  no login: " + line)  # noqa: T201
        from app.config import DEV_SECRET, get_settings

        if get_settings().jwt_secret == DEV_SECRET:
            print("Note: JWT_SECRET is the development one. Run with the live JWT_SECRET, or Send login details "  # noqa: T201
                  "will make new passwords instead of the ones in the Excel file.")  # fmt: skip
    if args.demo:
        print("Demo logins: admin, manager, hr1, hr2 (password demo123).")  # noqa: T201
    elif generated:
        print(f"Admin login created. Username: admin  Password: {generated}  (shown once, change it after signing in)")  # noqa: T201
    if acc is not None:
        placed = f"{acc['places']} new places, {acc['people']} people placed"
        print(f"Accommodation: {placed}, {acc['others']} names not in the app, {acc['removed']} taken out.")  # noqa: T201
        if acc["not_found"]:
            print(f"Kept as names (not an active employee or open visit visa): {', '.join(acc['not_found'])}")  # noqa: T201
        if acc.get("closed"):
            print(f"Closed (people moved): {', '.join(acc['closed'])}")  # noqa: T201
    if licenses_added is not None:
        print(f"Loaded {licenses_added} trade licenses." if licenses_added else "Not loaded: licenses already exist.")  # noqa: T201
    if head is not None:
        pw_note = f"Password: {head['password']}" if head["password"] else "(login was already there)"
        print(f"Head of department login: {head['username']}  {pw_note}  Team: {', '.join(head['team']) or 'none'}")  # noqa: T201
        if head["missing"]:
            print(f"Not found: {', '.join(head['missing'])}")  # noqa: T201
        for user, pw in team_logins:
            print(f"Employee login: {user}  {f'Password: {pw}' if pw else '(login was already there)'}")  # noqa: T201
    for user, pw in made.items():
        print(f"Login created. Username: {user}  Password: {pw}  (shown once)")  # noqa: T201
    if loaded is True:
        counts = ", ".join(f"{len(data[k])} {k}" for k in ("employees", "leaves", "tickets"))
        print(f"Loaded {counts}.")  # noqa: T201
    elif loaded is False:
        print("Not loaded: the database already has employees. Reset it first (see README).")  # noqa: T201
    if visas is True:
        n = (len(visa_data["visitVisas"]), len(visa_data["cancellations"]))
        print(f"Loaded {n[0]} visit visas and {n[1]} cancelled visas.")  # noqa: T201
    elif visas is False:
        print("Visas not loaded: the visit visa or cancelled list already has records.")  # noqa: T201
    if leaves_added is not None:
        print(  # noqa: T201
            f"Leaves added: {leaves_added['added']}; pending changed to approved: {leaves_added['approved_now']}; "
            f"already recorded: {leaves_added['already']}; "
            f"emp no not in the app: {', '.join(leaves_added['no_employee']) or 'none'}."
        )
    if added is not None:
        skipped = ", ".join(added["skipped"]) or "none"
        print(f"Employees added: {added['added']}; already in the app (skipped): {skipped}.")  # noqa: T201
        if added["category_changed"]:
            print(f"Category changed: {', '.join(added['category_changed'])}.")  # noqa: T201
    if updated is not None:
        print(  # noqa: T201
            f"Employees updated: {updated['employees']} checked, {updated['changed']} changed, "
            f"{updated['not_found']} in the file but not in the app (skipped)."
        )
    if bank is not None:
        print(  # noqa: T201
            f"Bank details: {bank['employees']} employees, {bank['changed']} changed, "
            f"{bank['not_found']} in the file but not in the app (skipped)."
        )
    if assets is not None:
        print(  # noqa: T201
            f"Assets: {assets['added']} added ({assets['given']} given to employees), {assets['skipped']} already in "
            f"the app (left alone), {assets['no_employee']} for an emp no not in the app (added as free)."
        )
    if home_bank is not None:
        print(  # noqa: T201
            f"Home country bank details: {home_bank['employees']} employees, {home_bank['changed']} changed, "
            f"{home_bank['not_found']} in the file but not in the app (skipped)."
        )
    if args.leave_salary or args.replace_leave_salary:
        if salary is None:
            print("Leave salary not loaded: payments are already recorded.")  # noqa: T201
        else:
            print(f"Loaded {salary[0]} leave salary payments.")  # noqa: T201
            if salary[1]:
                print(f"Not found, skipped: {', '.join(salary[1])}")  # noqa: T201
    if emp_login is not None:
        if emp_login[1] is None:
            print(f"Employee login already there: {emp_login[0]}")  # noqa: T201
        else:
            print(f"Employee login created. Username: {emp_login[0]}  Password: {emp_login[1]}  (shown once)")  # noqa: T201
    if extra is not None:
        print(f"Added {extra[0]} leave salary payments; {extra[1]} already recorded (skipped).")  # noqa: T201
        if extra[2]:
            print(f"Not found, skipped: {', '.join(extra[2])}")  # noqa: T201


if __name__ == "__main__":
    main()
