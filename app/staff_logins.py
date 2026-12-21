"""Creates the staff logins in one go and keeps their first passwords in an Excel file (S, 2026-12-18).

- Every active category A employee (SPE, and the KSA/Qatar executives) gets a login: username = employee code,
  a strong password of its own, the Employee role unless the sheet gives another. SPW / SPP get one only when the
  sheet gives their email (S, 2026-12-21); the others never use the app, their Head of department applies for them.
- A login without an email is still made: HR hands the details over in person (S, 2026-12-21).
- The email from the checked sheet is put on the login (and on the employee when it has none). It is only used to
  send the login details and reset links; people sign in with the employee code.
- The owners (and the visit visa people S said to give credentials to) sign in with their email: username = email.
- Safe to run again: a login that is already there keeps its password; a missing email is filled in."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Company, Employee, Role, User
from app.services import accounts


@dataclass
class Made:
    username: str
    full_name: str
    emp_no: str
    role: str
    email: str
    password: str


@dataclass
class Result:
    made: list[Made] = field(default_factory=list)
    already: int = 0
    emails_added: list[str] = field(default_factory=list)
    no_email: list[Employee] = field(default_factory=list)
    not_made: list[str] = field(default_factory=list)  # sheet rows that got no login, with the reason


def _free_email(db: Session, email: str, user: User | None = None) -> bool:
    other = db.scalar(select(User).where(User.email == email))
    return other is None or other is user


def create(db: Session, data: dict[str, Any], others_only: bool = False) -> Result:
    """others_only: only the email logins in data["others"] (the owners with the admin, S 2026-12-21), no staff."""
    roles = {r.key: r for r in db.scalars(select(Role))}
    for need in [
        "employee",
        *(x.get("role") or "employee" for x in data.get("employees", []) + data.get("others", [])),
    ]:
        if need not in roles:
            raise SystemExit(f"The role {need} is missing: run alembic upgrade head first.")
    sheet = {x["empNo"].strip().upper(): x for x in data.get("employees", [])}
    res = Result()
    staff = (
        []
        if others_only
        else db.scalars(select(Employee).where(Employee.status == "active").order_by(Employee.emp_no)).all()
    )
    by_no = {e.emp_no: e for e in staff}
    for no, x in sheet.items():
        e = by_no.get(no)
        if e is None:
            res.not_made.append(f"{no} {x.get('email', '')}: no active employee with this code")

    for e in staff:
        # S, 2026-12-21: SPW / SPP with an email on the sheet get a login too; the rest of SPW / SPP do not
        if e.category != "A" and e.emp_no not in sheet:
            continue
        x = sheet.get(e.emp_no, {})
        email = (x.get("email") or "").strip().lower()
        if email and not e.email:
            e.email = email
        u = db.scalar(select(User).where(User.employee_id == e.id))
        if u is not None:
            res.already += 1
            if email and not u.email and _free_email(db, email, u):
                u.email = email
                res.emails_added.append(f"{u.username}: {email}")
            if not u.email:
                res.no_email.append(e)
            continue
        if db.scalar(select(User.id).where(User.username == e.emp_no)) is not None:
            res.not_made.append(f"{e.emp_no}: a login with this username belongs to someone else")
            continue
        if email and not _free_email(db, email):
            res.not_made.append(f"{e.emp_no}: {email} is already on another login, made without email")
            email = ""
        role = x.get("role") or "employee"
        pw = accounts.make_password()
        u = User(
            username=e.emp_no,
            full_name=e.full_name,
            email=email or None,
            role_id=roles[role].id,
            employee_id=e.id,
            role_checked=False,  # S, 2026-12-21: the System Administrator assigns the role before emailing
        )
        accounts.set_password(u, pw, keep_to_send=True)
        db.add(u)
        db.flush()
        res.made.append(Made(e.emp_no, e.full_name, e.emp_no, roles[role].name, email, pw))
        if not email:
            res.no_email.append(e)

    for o in data.get("others", []):
        username = o["username"].strip().lower()
        if db.scalar(select(User.id).where(User.username == username)) is not None:
            res.already += 1
            continue
        email = (o.get("email") or "").strip().lower()
        if email and not _free_email(db, email):
            res.not_made.append(f"{username}: {email} is already on another login")
            continue
        role = o.get("role") or "employee"
        pw = accounts.make_password()
        u = User(
            username=username,
            full_name=o["fullName"].title(),
            email=email or None,
            role_id=roles[role].id,
            role_checked=False,
        )
        accounts.set_password(u, pw, keep_to_send=True)
        db.add(u)
        db.flush()
        res.made.append(Made(username, u.full_name, o.get("note", ""), roles[role].name, email, pw))
    db.flush()
    return res


HEAD = ["Username", "Name", "Employee code / note", "Role", "Email", "Password", "Created on"]


def write_excel(db: Session, path: Path, res: Result, on: date) -> None:
    """Adds the new logins to the Passwords sheet (kept from earlier runs) and rewrites the "No email" sheet."""
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font, PatternFill

    bold = Font(bold=True)
    if path.exists():
        wb = load_workbook(path)
    else:
        wb = Workbook()
        wb.remove(wb.worksheets[0])
    if "Passwords" not in wb.sheetnames:
        ws = wb.create_sheet("Passwords", 0)
        ws.append(HEAD)
        for c in ws[1]:
            c.font = bold
        for letter, width in zip("ABCDEFG", [30, 32, 22, 22, 36, 18, 12], strict=True):
            ws.column_dimensions[letter].width = width
        ws.freeze_panes = "A2"
    ws = wb["Passwords"]
    for m in res.made:
        ws.append([m.username, m.full_name, m.emp_no, m.role, m.email or "(no email yet)", m.password, on])
        ws.cell(ws.max_row, 7).number_format = "yyyy-mm-dd"
        if not m.email:
            ws.cell(ws.max_row, 5).fill = PatternFill("solid", fgColor="FFF2CC")

    if "No email" in wb.sheetnames:
        del wb["No email"]
    ne = wb.create_sheet("No email")
    ne.append(["Logins without an email: give these people their login details in person (Passwords sheet)."])
    ne.append(["Employee code", "Name", "Designation", "Company"])
    for c in ne[2]:
        c.font = bold
    names = {c.id: c.name for c in db.scalars(select(Company))}
    for e in sorted(res.no_email, key=lambda e: e.emp_no):
        ne.append([e.emp_no, e.full_name, e.designation, names.get(e.company_id, "")])
    for letter, width in zip("ABCD", [16, 36, 30, 28], strict=True):
        ne.column_dimensions[letter].width = width
    wb.save(path)
