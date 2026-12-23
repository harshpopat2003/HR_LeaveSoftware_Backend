"""Fill-in sheets (S, 2026-12-16): download an Excel sheet of employees (or of one asset category), fill the empty
cells or add rows, upload it, check the changes, then apply them.

The browser only turns the sheet into rows of text; every rule lives here:
- an empty cell never removes anything;
- a passport, Emirates ID, visa or work permit already recorded can't be changed from a sheet: that is a renewal,
  which needs the new copy (Renew on the employee page). A missing one can be filled in;
- an asset date kept with a document (Mulkiya, insurance) can't be changed either (Renew under Documents);
- new assets start free: giving one to someone stays in the app, where photos are taken.
Rows with a problem are listed and skipped; the other rows are applied."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import clock
from app import schemas as S
from app.deps import Principal, scope
from app.errors import AppError, invalid
from app.models import Asset, AssetCategory, Company, Department, Employee, VisitVisa
from app.rules import leave_rules as R
from app.services import asset_scope, audit
from app.services import documents as docs
from app.services import employees as emps

UAE = ("EMIRATI", "UAE")
MONTH_NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
MONTHS = {m: i + 1 for i, m in enumerate(MONTH_NAMES)}


def _blank(v: str | None) -> bool:
    return v is None or not v.strip() or v.strip().lower() == "not set"


def parse_date(raw: str) -> date:
    """2026-12-16, 16/12/2026, 16-12-2026, 16.12.2026, 16 Dec 2026, 16-Dec-2026."""
    s = raw.strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ].*)?", s)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", s)
    if m:
        return date(int(m[3]), int(m[2]), int(m[1]))
    m = re.fullmatch(r"(\d{1,2})[ \-]([A-Za-z]{3})[A-Za-z]*[ \-,]+(\d{4})", s)
    if m and m[2].lower() in MONTHS:
        return date(int(m[3]), MONTHS[m[2].lower()], int(m[1]))
    raise ValueError


def _norm(col: S.SheetColumn, raw: str) -> str:
    """The cell as the app keeps it, or ValueError with the reason."""
    v = raw.strip()
    if col.kind == "date":
        try:
            return parse_date(v).isoformat()
        except ValueError:
            raise ValueError(f"{col.label}: “{v}” is not a date (write it like 16/12/2026).") from None
    if col.kind == "number":
        n = v.replace(",", "")
        if not re.fullmatch(r"-?\d+(\.\d+)?", n):
            raise ValueError(f"{col.label}: “{v}” is not a number.")
        return n[:-2] if n.endswith(".0") else n
    if col.kind == "choice":
        hit = next((c for c in col.choices if c.lower() == v.lower()), None)
        if hit is None:
            raise ValueError(f"{col.label}: “{v}” is not one of {', '.join(col.choices)}.")
        return hit
    return re.sub(r"\s+", " ", v)


@dataclass
class _Line:
    line: int
    key: str
    name: str = ""
    changes: list[S.SheetChange] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    new: bool = False

    def out(self) -> S.SheetResultRow:
        action = "error" if self.errors else "new" if self.new else "update"
        return S.SheetResultRow(
            line=self.line, key=self.key, name=self.name, action=action, changes=self.changes, errors=self.errors
        )


def _result(lines: list[_Line], unchanged: int, applied: bool) -> S.SheetCheckOut:
    rows = [x for x in lines if x.errors or x.changes or x.new]
    return S.SheetCheckOut(
        applied=applied,
        updated=sum(1 for x in rows if not x.errors and not x.new),
        added=sum(1 for x in rows if not x.errors and x.new),
        unchanged=unchanged,
        errors=sum(1 for x in rows if x.errors),
        rows=[x.out() for x in sorted(rows, key=lambda x: (not x.errors, x.line))],
    )


def _savepoint(db: Session, ln: _Line, work: Callable[[], None]) -> None:
    sp = db.begin_nested()
    try:
        work()
        sp.commit()
    except AppError as err:
        sp.rollback()
        ln.errors.append(err.message)


# ---------------------------------------------------------------- employees
# (column key, label, employee attribute or "" for a special column, kind)
EMP_FIELDS: list[tuple[str, str, str, str]] = [
    ("first_name", "First name", "first_name", "text"),
    ("last_name", "Last name", "last_name", "text"),
    ("legal_name", "Full name (as in passport)", "legal_name", "text"),
    ("company", "Actual company", "", "choice"),
    ("department", "Department", "", "choice"),
    ("division", "Division", "division", "text"),
    ("designation", "Designation", "designation", "text"),
    ("branch", "Branch", "branch", "text"),
    ("date_of_birth", "Date of birth", "date_of_birth", "date"),
    ("gender", "Gender", "gender", "choice"),
    ("nationality", "Nationality", "nationality", "text"),
    ("marital_status", "Marital status", "marital_status", "choice"),
    ("mobile", "Mobile", "mobile", "text"),
    ("email", "Email", "email", "text"),
    ("home_state", "Home state / city", "home_state", "text"),
    ("family", "Family", "family", "text"),
    ("food_preference", "Veg / non veg", "food_preference", "choice"),
    ("religion", "Religion", "religion", "text"),
    ("passport_no", "Passport number", "", "text"),
    ("passport_expiry", "Passport expiry", "", "date"),
    ("eid_no", "Emirates ID number", "", "text"),
    ("eid_expiry", "Emirates ID expiry", "", "date"),
    ("visa_sponsor", "Visa sponsor", "visa_sponsor", "text"),
    ("visa_no", "Visa number", "", "text"),
    ("visa_expiry", "Visa expiry", "", "date"),
    ("visa_file_number", "Visa file number", "visa_file_number", "text"),
    ("permit_no", "Work permit (card) number", "", "text"),
    ("permit_expiry", "Work permit expiry", "", "date"),
    ("person_code", "Person code", "person_code", "text"),
    ("insurance_category", "Insurance category", "insurance_category", "text"),
    ("insurance_number", "Insurance number", "insurance_number", "text"),
    ("insurance_issuer", "Insurance company", "insurance_issuer", "text"),
    ("bank_mode", "Salary mode", "bank_mode", "choice"),
    ("bank_name", "Salary bank / exchange", "bank_name", "text"),
    ("bank_iban", "IBAN or salary card number", "bank_iban", "text"),
    ("home_bank_account_no", "Home bank account number", "home_bank_account_no", "text"),
    ("home_bank_holder", "Home bank account holder", "home_bank_holder", "text"),
    ("home_bank_name", "Home bank name", "home_bank_name", "text"),
    ("home_bank_branch", "Home bank branch", "home_bank_branch", "text"),
    ("home_bank_code", "Home bank IFSC / SWIFT", "home_bank_code", "text"),
    ("home_bank_currency", "Home bank currency", "home_bank_currency", "text"),
    ("emergency_contact_1", "Emergency contact 1", "emergency_contact_1", "text"),
    ("emergency_contact_2", "Emergency contact 2", "emergency_contact_2", "text"),
    ("home_address", "Home address", "home_address", "text"),
    ("home_city_country", "Home city and country", "home_city_country", "text"),
]
# sheet columns of the four documents: doc type -> (number column, expiry column)
DOCS = {
    "passport": ("passport_no", "passport_expiry"),
    "emirates_id": ("eid_no", "eid_expiry"),
    "residence_visa": ("visa_no", "visa_expiry"),
    "work_permit": ("permit_no", "permit_expiry"),
}
DOC_OF = {col: (t, i) for t, cols in DOCS.items() for i, col in enumerate(cols)}
DOC_NAME = {
    "passport": "passport",
    "emirates_id": "Emirates ID",
    "residence_visa": "visa",
    "work_permit": "work permit",
}
FIXED_CHOICES = {
    "gender": ["Male", "Female"],
    "marital_status": ["Single", "Married"],
    "food_preference": ["VEG", "NON VEG"],
    "bank_mode": ["WPS", "Cash", "Leave"],
}
# the fields the Missing data page asks for (same list as its checks); visa ones not for UAE nationals
MISSING = [
    "department", "designation", "company", "division", "branch", "date_of_birth", "gender", "nationality",
    "mobile", "home_state", "family", "food_preference", "marital_status", "religion", "passport_no",
    "passport_expiry", "eid_no", "eid_expiry", "visa_sponsor", "home_bank_account_no", "home_bank_name",
    "home_bank_code",
]  # fmt: skip
MISSING_VISA = ["visa_no", "visa_expiry", "visa_file_number", "permit_no", "permit_expiry", "person_code"]

EMP_RULES = [
    "Fill the empty cells. Yellow cells are the ones the Missing data page asks for.",
    "Grey cells are shown for reference: changes there are not read.",
    "An empty cell never removes anything. To clear a value, edit the employee in the app.",
    "Dates: type them like 16/12/2026 (day/month/year) or 2026-12-16.",
    "Passport, Emirates ID, visa and work permit: a missing one can be filled here, with its expiry date. "
    "One already recorded is renewed in the app (Renew on the employee page), because the new copy is needed.",
    "Don't change the Emp No column: it says which employee the row is.",
    "Upload the sheet on the Missing data page: you see every change and every problem before anything is saved.",
]


def _uae(e: Employee) -> bool:
    return e.nationality.strip().upper().startswith(UAE)


def _emp_value(e: Employee, key: str, attr: str) -> str:
    if key == "company":
        return e.company.name if e.company else ""
    if key == "department":
        return e.department.name if e.department else ""
    if key in DOC_OF:
        t, i = DOC_OF[key]
        d = docs.find(e, t)
        if d is None:
            return ""
        return d.doc_number if i == 0 else d.expiry_date.isoformat()
    v = getattr(e, attr)
    return v.isoformat() if isinstance(v, date) else str(v or "")


def _emp_columns(db: Session) -> list[S.SheetColumn]:
    companies = list(db.scalars(select(Company.name).where(Company.is_active).order_by(Company.name)))
    depts = sorted(set(db.scalars(select(Department.name).where(Department.is_active))), key=str.lower)
    choices = {**FIXED_CHOICES, "company": companies, "department": depts}
    cols = [
        S.SheetColumn(key="emp_no", label="Emp No", read_only=True, hint="Which employee the row is: don't change"),
        S.SheetColumn(key="name", label="Name in the app", read_only=True),
    ]
    for key, label, _, kind in EMP_FIELDS:
        cols.append(S.SheetColumn(key=key, label=label, kind=kind, choices=choices.get(key, [])))
    return cols


def _missing(e: Employee) -> list[str]:
    keys = MISSING + ([] if _uae(e) or not R.uae_papers(e.country) else MISSING_VISA)
    attrs = {k: a for k, _, a, _ in EMP_FIELDS}
    return [k for k in keys if _blank(_emp_value(e, k, attrs[k]))]


def _employees(db: Session, p: Principal, company_id: int | None = None) -> list[Employee]:
    stmt = emps.filtered(scope(p, company_id)).where(Employee.status != "left").order_by(Employee.emp_no)
    return list(db.scalars(stmt).unique())


def employee_sheet(
    db: Session,
    p: Principal,
    only_missing: bool,
    company_id: int | None,
    country: str | None = None,
    division: str | None = None,
    company: str | None = None,
) -> S.SheetOut:
    """The sheet follows the filters picked at the top of the app (S, 2026-12-17): country, division, company."""
    cols = _emp_columns(db)
    rows = []
    for e in _employees(db, p, company_id):
        if country and e.country != country.upper():
            continue
        if division and e.division.upper() != division.upper():
            continue
        if company and (e.company.name if e.company else "").lower() != company.lower():
            continue
        missing = _missing(e)
        if only_missing and not missing:
            continue
        values = {"emp_no": e.emp_no, "name": e.full_name}
        locked = []
        for key, _, attr, _ in EMP_FIELDS:
            values[key] = _emp_value(e, key, attr)
            if key in DOC_OF and values[key]:
                locked.append(key)
        rows.append(S.SheetRow(key=e.emp_no, values=values, missing=missing, locked=locked))
    return S.SheetOut(
        title="Employees",
        file_name=f"Employees to fill {clock.today().isoformat()}.xlsx",
        key_column="emp_no",
        allow_new=False,
        columns=cols,
        rows=rows,
        rules=EMP_RULES,
    )


@dataclass
class _EmpPlan:
    e: Employee
    patch: dict[str, Any]
    docs: dict[str, tuple[str, date]]  # doc type -> (number, expiry)


def _plan_employee(
    db: Session, e: Employee, vals: dict[str, str | None], cols: dict[str, S.SheetColumn], ln: _Line
) -> _EmpPlan:
    patch: dict[str, Any] = {}
    doc_in: dict[str, dict[int, str]] = {}

    def change(key: str, old: str, new: str) -> None:
        ln.changes.append(S.SheetChange(column=key, label=cols[key].label, old=old, new=new))

    for key, _label, attr, _ in EMP_FIELDS:
        raw = vals.get(key)
        if _blank(raw):
            continue
        try:
            v = _norm(cols[key], raw or "")
        except ValueError as err:
            ln.errors.append(str(err))
            continue
        old = _emp_value(e, key, attr)
        if key in DOC_OF:
            doc_in.setdefault(DOC_OF[key][0], {})[DOC_OF[key][1]] = v
            continue
        if v == old or (cols[key].kind != "date" and v.lower() == old.lower() and key in ("company", "department")):
            continue
        change(key, old, v)
        if key not in ("company", "department"):
            patch[attr] = v

    # company and department are names in the sheet
    comp_name = next((c.new for c in ln.changes if c.column == "company"), None)
    dept_name = next((c.new for c in ln.changes if c.column == "department"), None)
    company_id: int | None = e.company_id
    if comp_name is not None:
        company_id = db.scalar(select(Company.id).where(func.lower(Company.name) == comp_name.lower()))
        patch["company_id"] = company_id
    if comp_name is not None or dept_name is not None:
        want = dept_name if dept_name is not None else (e.department.name if e.department else "")
        dept = db.scalar(
            select(Department.id).where(
                Department.company_id == company_id, func.lower(Department.name) == want.lower(), Department.is_active
            )
        )
        if dept is None:
            comp = comp_name or (e.company.name if e.company else "")
            ln.errors.append(f"Department: {comp} has no department “{want}”.")
        else:
            patch["department_id"] = dept

    planned: dict[str, tuple[str, date]] = {}
    for t, got in doc_in.items():
        d = docs.find(e, t)
        name = DOC_NAME[t]
        num_col, exp_col = DOCS[t]
        number, expiry = got.get(0), got.get(1)
        if d is not None:
            if expiry is not None and expiry != d.expiry_date.isoformat():
                ln.errors.append(
                    f"{cols[exp_col].label}: the {name} on record expires {d.expiry_date:%d/%m/%Y}. "
                    "A renewal needs the new copy: use Renew on the employee page."
                )
            if number is not None and number != d.doc_number:
                if d.doc_number:
                    ln.errors.append(
                        f"{cols[num_col].label}: the {name} on record is {d.doc_number}. "
                        "A renewal needs the new copy: use Renew on the employee page."
                    )
                else:
                    change(num_col, "", number)
                    planned[t] = (number, d.expiry_date)
            continue
        if expiry is None:
            ln.errors.append(f"{cols[exp_col].label}: needed with the {name} number.")
            continue
        if number is not None:
            change(num_col, "", number)
        change(exp_col, "", expiry)
        planned[t] = (number or "", date.fromisoformat(expiry))

    if patch:
        try:
            S.EmployeePatch(**patch)
        except ValidationError as err:
            for x in err.errors():
                key = next((k for k, _, a, _ in EMP_FIELDS if a == x["loc"][0]), str(x["loc"][0]))
                label = cols[key].label if key in cols else key
                ln.errors.append(f"{label}: {x['msg'].removeprefix('Value error, ')}.")
    return _EmpPlan(e, patch, planned)


def employees_check(db: Session, p: Principal, body: S.SheetIn, apply: bool) -> S.SheetCheckOut:
    cols = {c.key: c for c in _emp_columns(db)}
    by_no = {e.emp_no.lower(): e for e in _employees(db, p)}
    seen: dict[str, int] = {}
    lines: list[_Line] = []
    plans: list[tuple[_Line, _EmpPlan]] = []
    unchanged = 0
    for row in body.rows:
        vals = row.values
        if all(_blank(v) for v in vals.values()):
            continue
        key = (vals.get("emp_no") or "").strip()
        ln = _Line(row.line, key)
        lines.append(ln)
        if not key:
            ln.errors.append("Emp No is empty: the row can't be matched to an employee.")
            continue
        e = by_no.get(key.lower())
        if e is None:
            ln.errors.append(f"No current employee has Emp No {key}. New employees are added in the app.")
            continue
        ln.key, ln.name = e.emp_no, e.full_name
        if key.lower() in seen:
            ln.errors.append(f"{e.emp_no} is also on row {seen[key.lower()]}: keep one row per employee.")
            continue
        seen[key.lower()] = row.line
        plan = _plan_employee(db, e, vals, cols, ln)
        if not p.sees_division(plan.patch.get("division", e.division)):
            ln.errors.append("Division: your login does not work with this division.")
        if not ln.changes and not ln.errors:
            unchanged += 1
        elif not ln.errors:
            plans.append((ln, plan))
    if apply:
        for ln, plan in plans:
            _savepoint(db, ln, lambda plan=plan: _apply_employee(db, p, plan))  # type: ignore[misc]
        db.commit()
    return _result(lines, unchanged, apply)


def _apply_employee(db: Session, p: Principal, plan: _EmpPlan) -> None:
    if plan.patch:
        emps.update(db, p, plan.e, S.EmployeePatch(**plan.patch))
    for t, (number, expiry) in plan.docs.items():
        docs.put(db, p, plan.e, t, S.DocumentPut(doc_number=number, expiry_date=expiry))


# ---------------------------------------------------------------- assets
ASSET_RULES = [
    "Fill the empty cells, correct a cell, or add new rows at the bottom.",
    "A new row: leave Asset ID empty to get the next ID, or type your own. New assets start free; give them to "
    "someone in the app (photos are taken there).",
    "Grey cells are shown for reference: changes there are not read.",
    "An empty cell never removes anything. To clear a value, edit the asset in the app.",
    "Dates: type them like 16/12/2026 (day/month/year) or 2026-12-16.",
    "A date kept with a document (for example Mulkiya or insurance expiry) is changed with Renew under Documents.",
    "Upload the sheet on the Assets page of this category: you see every change and every problem before "
    "anything is saved.",
]
STATUS_TEXT = {"free": "Free", "assigned": "Given", "returned": "Returned", "retired": "Retired"}


def _sheet_category(db: Session, cat_id: int) -> AssetCategory:
    from app.api.assets import _category

    c = _category(db, cat_id)
    if c.kind == "stock":
        raise invalid(f"{c.name} is counted as stock: there is no sheet for it.")
    return c


def _doc_dates(c: AssetCategory) -> set[str]:
    return {d["expiry_field"] for d in c.doc_slots if d.get("expiry_field")}


def _asset_columns(c: AssetCategory) -> list[S.SheetColumn]:
    cols = [
        S.SheetColumn(key="code", label="Asset ID", hint="Empty on a new row: the next ID is given"),
        S.SheetColumn(key="name", label="Name"),
    ]
    for f in c.fields:
        cols.append(
            S.SheetColumn(key=f"f:{f['key']}", label=f["label"], kind=f["type"], required=bool(f.get("required")))
        )
    cols += [
        S.SheetColumn(key="notes", label="Notes"),
        S.SheetColumn(key="status", label="Status", read_only=True),
        S.SheetColumn(key="holder", label="With", read_only=True),
    ]
    return cols


def _holders(db: Session, assets: list[Asset]) -> dict[int, str]:
    emp_ids = {a.employee_id for a in assets if a.employee_id}
    visa_ids = {a.visit_visa_id for a in assets if a.visit_visa_id}
    es = {e.id: e for e in db.scalars(select(Employee).where(Employee.id.in_(emp_ids)))} if emp_ids else {}
    vs = {v.id: v for v in db.scalars(select(VisitVisa).where(VisitVisa.id.in_(visa_ids)))} if visa_ids else {}
    out = {}
    for a in assets:
        if a.employee_id and a.employee_id in es:
            out[a.id] = f"{es[a.employee_id].emp_no} {es[a.employee_id].full_name}"
        elif a.visit_visa_id and a.visit_visa_id in vs:
            v = vs[a.visit_visa_id]
            out[a.id] = f"{v.code} {v.full_name} (visit visa)"
        else:
            out[a.id] = a.holder_name
    return out


def _cat_assets(db: Session, p: Principal, c: AssetCategory) -> list[Asset]:
    q = select(Asset).where(Asset.category_id == c.id).order_by(Asset.code)
    mine = asset_scope.assets(db, p)
    return list(db.scalars(q if mine is None else q.where(mine)))


def asset_sheet(db: Session, p: Principal, cat_id: int) -> S.SheetOut:
    c = _sheet_category(db, cat_id)
    assets = _cat_assets(db, p, c)
    holders = _holders(db, assets)
    locked_dates = _doc_dates(c)
    rows = []
    for a in assets:
        values = {"code": a.code, "name": a.name, "notes": a.notes, "status": STATUS_TEXT.get(a.status, a.status)}
        values["holder"] = holders.get(a.id, "")
        missing, locked = [], []
        for f in c.fields:
            v = a.details.get(f["key"])
            values[f"f:{f['key']}"] = "" if v is None else str(v)
            if not values[f"f:{f['key']}"] and f.get("required"):
                missing.append(f"f:{f['key']}")
            if f["key"] in locked_dates and values[f"f:{f['key']}"]:
                locked.append(f"f:{f['key']}")
        rows.append(S.SheetRow(key=a.code, values=values, missing=missing, locked=locked))
    return S.SheetOut(
        title=c.name,
        file_name=f"{c.name} {clock.today().isoformat()}.xlsx",
        key_column="code",
        allow_new=True,
        columns=_asset_columns(c),
        rows=rows,
        rules=ASSET_RULES,
    )


@dataclass
class _AssetPlan:
    a: Asset | None
    code: str
    name: str | None
    notes: str | None
    details: dict[str, Any]


def assets_check(db: Session, p: Principal, cat_id: int, body: S.SheetIn, apply: bool) -> S.SheetCheckOut:
    from app.api.assets import _clean_details, _next_code

    c = _sheet_category(db, cat_id)
    cols = {x.key: x for x in _asset_columns(c)}
    mine = {a.code.lower(): a for a in _cat_assets(db, p, c)}
    locked_dates = _doc_dates(c)
    next_n = int(_next_code(db, c).rsplit("-", 1)[1])
    width = len(_next_code(db, c).rsplit("-", 1)[1])
    seen: dict[str, int] = {}
    lines: list[_Line] = []
    plans: list[tuple[_Line, _AssetPlan]] = []
    unchanged = 0
    for row in body.rows:
        vals = {k: v for k, v in row.values.items() if k not in ("status", "holder")}
        if all(_blank(v) for v in vals.values()):
            continue
        code = (vals.get("code") or "").strip()
        ln = _Line(row.line, code)
        lines.append(ln)
        a = mine.get(code.lower()) if code else None
        if code and a is None:
            other = db.scalar(select(Asset).where(func.lower(Asset.code) == code.lower()))
            if other is not None:
                same = other.category_id == c.id  # then it is with someone of a division this login does not see
                ln.errors.append(f"{other.code} is an asset of another {'division' if same else 'category'}.")
                continue
            if len(code) > 40 or not re.fullmatch(r"[A-Za-z0-9\-/_. ]+", code):
                ln.errors.append(f"Asset ID “{code}” can only have letters, numbers and - / _ .")
                continue
        if code:
            if code.lower() in seen:
                ln.errors.append(f"{code} is also on row {seen[code.lower()]}: keep one row per asset.")
                continue
            seen[code.lower()] = row.line
        else:
            code = f"{c.code}-{next_n:0{width}d}"
            next_n += 1
            ln.key = code
        ln.new = a is None
        ln.name = (vals.get("name") or "").strip() or (a.name if a else "")
        details = dict(a.details) if a else {}
        name = notes = None
        for key, col in cols.items():
            if key == "code" or col.read_only:
                continue
            raw = vals.get(key)
            if _blank(raw):
                continue
            try:
                v = _norm(col, raw or "")
            except ValueError as err:
                ln.errors.append(str(err))
                continue
            if key == "name":
                old = a.name if a else ""
                if v != old:
                    name = v[:150]
                    ln.changes.append(S.SheetChange(column=key, label=col.label, old=old, new=name))
                continue
            if key == "notes":
                old = a.notes if a else ""
                if v != old:
                    notes = v[:2000]
                    ln.changes.append(S.SheetChange(column=key, label=col.label, old=old, new=notes))
                continue
            fk = key[2:]
            old = "" if a is None or a.details.get(fk) is None else str(a.details[fk])
            if v == old:
                continue
            if a is not None and fk in locked_dates and old:
                ln.errors.append(f"{col.label}: kept with a document. Use Renew or Update under Documents.")
                continue
            details[fk] = v
            ln.changes.append(S.SheetChange(column=key, label=col.label, old=old, new=v))
        if not ln.errors and (ln.changes or ln.new):
            try:
                _clean_details(c, details)
            except AppError as err:
                ln.errors.append(err.message if not ln.new else f"New row: {err.message}")
        if not ln.changes and not ln.errors and not ln.new:
            unchanged += 1
        elif not ln.errors:
            plans.append((ln, _AssetPlan(a, code, name, notes, details)))
    if apply:
        for ln, plan in plans:
            _savepoint(db, ln, lambda plan=plan: _apply_asset(db, p, c, plan))  # type: ignore[misc]
        db.commit()
    return _result(lines, unchanged, apply)


def _apply_asset(db: Session, p: Principal, c: AssetCategory, plan: _AssetPlan) -> None:
    from app.api.assets import _check_code, _clean_details, _label, _move

    details = _clean_details(c, plan.details)
    if plan.a is None:
        _check_code(db, plan.code)
        a = Asset(
            category_id=c.id, code=plan.code, name=plan.name or "", details=details, notes=plan.notes or "",
            status="free", created_by=p.id, updated_by=p.id,
        )  # fmt: skip
        db.add(a)
        db.flush()
        _move(db, p, asset_id=a.id, category_id=c.id, kind="added", on_date=clock.today(), note="Added from a sheet")
        audit.record(db, p.id, "create", "asset", a.id, None, after=audit.snap(a), label=f"Asset {_label(a)} added")
        return
    a = plan.a
    before = audit.snap(a)
    kept = {k: v for k, v in a.details.items() if k not in {f["key"] for f in c.fields}}
    a.details = {**kept, **details}
    if plan.name is not None:
        a.name = plan.name
    if plan.notes is not None:
        a.notes = plan.notes
    a.updated_by = p.id
    db.flush()
    label = f"Asset {_label(a)} edited from a sheet"
    audit.record(db, p.id, "update", "asset", a.id, None, before, audit.snap(a), label=label)
