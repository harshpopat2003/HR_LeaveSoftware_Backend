"""Request and response bodies. JSON uses camelCase (like the frontend); Python uses snake_case."""

import re
from datetime import date, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from pydantic.alias_generators import to_camel

from app.rules.leave_rules import RulesConfig

T = TypeVar("T")

DocTypeIn = Literal["passport", "emirates_id", "visit_visa", "residence_visa", "work_permit"]
Category = Literal["A", "B", "C"]
EmployeeStatus = Literal["active", "inactive", "left"]
LeaveStatus = Literal["pending", "approved", "rejected", "cancelled"]


Country = Literal["UAE", "KSA", "QATAR"]  # rules.COUNTRIES


class Camel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class CamelIn(Camel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="forbid", str_strip_whitespace=True
    )


class Page(Camel, Generic[T]):
    items: list[T]
    total: int
    page: int
    size: int


# ---------------------------------------------------------------- auth
class LoginIn(CamelIn):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


class ChangePasswordIn(CamelIn):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class PasswordCheckIn(CamelIn):
    """A password being typed, to show which rules it meets. With the reset link token, or signed in, the name and
    username of that login are checked too."""

    password: str = Field("", max_length=200)
    token: str = Field("", max_length=200)


class PasswordRuleOut(Camel):
    key: str
    label: str
    met: bool


class PasswordCheckOut(Camel):
    ok: bool
    rules: list[PasswordRuleOut]


class RoleRef(Camel):
    id: int
    key: str
    name: str


class CompanyOut(Camel):
    id: int
    code: str
    name: str
    is_active: bool


class Preferences(CamelIn):
    """A user's own settings. theme: light or dark; company_id / division: what the app opens with
    (None = all companies / all divisions)."""

    theme: Literal["light", "dark"] = "light"
    company_id: int | None = None
    division: str | None = Field(None, max_length=60)


class MenuState(CamelIn):
    """The user's own sidebar: pages pinned (by path) and headings folded (by name). Kept on the server so
    pins follow the person to every sign-in and every computer (S, 2026-12-10)."""

    pinned: list[str] = Field(default_factory=list, max_length=50)
    folded: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("pinned", "folded")
    @classmethod
    def _short(cls, v: list[str]) -> list[str]:
        if any(len(x) > 80 for x in v):
            raise ValueError("Each entry must be at most 80 characters.")
        return list(dict.fromkeys(v))


class MeOut(Camel):
    id: int
    username: str
    full_name: str
    email: str | None
    role: RoleRef
    permissions: list[str]
    companies: list[CompanyOut]
    all_companies: bool
    last_login_at: datetime | None = None
    preferences: Preferences = Preferences()
    menu: MenuState = MenuState()
    employee_id: int | None = None  # the employee this login belongs to (Employee role)
    team_only: bool = False  # a head of department on a visit visa: sees My team and nothing else (S, 2026-12-25)
    leave_approval: str | None = None  # manager | hr | finance, or none
    approves_leave: bool = False  # gives a leave approval (or is the System Administrator)
    approves_assets: bool = False  # approves asset hand-overs (assets.approve, or set on an asset category)
    expiry_reminder: bool = False  # sees the daily passport and ID pop-up (HR and HR manager only)
    asset_types: list[int] | None = None  # S, 2026-12-22: the asset categories this login works with; None = all
    divisions: list[str] | None = None  # S, 2026-12-23: the divisions this login sees; None = all
    # the line under the name in the sidebar: "SPE122 · SALES EXECUTIVE" for an employee's login, else the role
    subtitle: str = ""
    avatar_url: str | None = None  # profile picture (optional), a link that lasts 12 hours
    # S, 2026-12-21: the first sign-in shows only "Choose your password", then the welcome tour
    first_sign_in: bool = False  # must choose their own password before anything else
    show_tour: bool = False


class TourSpot(Camel):
    """One thing the tour points at on the page: target names a place the frontend knows (nav, actions, filters,
    figures, search, list)."""

    target: str
    title: str
    text: str


class TourField(Camel):
    label: str
    value: str
    required: bool = False
    hint: str = ""


class TourFact(Camel):
    label: str
    value: str


class TourLink(Camel):
    label: str
    state: str
    you: bool = False


class TourDemo(Camel):
    """A sample screen (example data): how a request looks and what this kind of user fills in."""

    title: str
    intro: str
    heading: str
    facts: list[TourFact] = []
    chain: list[TourLink] = []
    form_title: str = ""
    fields: list[TourField] = []
    actions: list[str] = []
    footnote: str = ""


class TourStep(Camel):
    """One chapter of the welcome tour: a page, the things on it to point at, and maybe a sample screen."""

    path: str
    title: str
    where: str  # the place in the menu, e.g. "Menu, People, then Employees"
    spots: list[TourSpot]
    demos: list[TourDemo] = []  # sample screens, shown after the spots


class TourOut(Camel):
    intro: str
    steps: list[TourStep]


class AvatarStartIn(CamelIn):
    content_type: str = Field(min_length=1, max_length=100)
    size: int = Field(gt=0)


class AvatarStartOut(Camel):
    key: str
    upload: "UploadTargetOut"


class AvatarFinishIn(CamelIn):
    key: str = Field(min_length=1, max_length=200)


class TokenOut(Camel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: MeOut


# ---------------------------------------------------------------- companies and departments
class CompanyRef(Camel):
    id: int
    code: str
    name: str


class DepartmentOut(Camel):
    id: int
    company_id: int
    name: str
    is_active: bool


class DepartmentIn(CamelIn):
    company_id: int
    name: str = Field(min_length=1, max_length=100)


class DepartmentPatch(CamelIn):
    name: str | None = Field(None, min_length=1, max_length=100)
    is_active: bool | None = None


class DepartmentRef(Camel):
    id: int
    name: str


# ---------------------------------------------------------------- documents
class DocumentOut(Camel):
    doc_type: str
    label: str
    doc_number: str
    expiry_date: date
    days_left: int | None
    level: str
    level_label: str


class DocumentPut(CamelIn):
    doc_number: str = Field("", max_length=50)
    expiry_date: date | None = None  # None removes the record (e.g. no longer on a visit visa)


class DocumentRenewIn(CamelIn):
    new_expiry: date
    new_number: str = Field("", max_length=50)
    renewed_on: date | None = None
    note: str = Field("", max_length=1000)


class RenewalOut(Camel):
    id: int
    employee_id: int
    emp_no: str
    employee_name: str
    doc_type: str
    old_number: str
    new_number: str
    old_expiry: date
    new_expiry: date
    renewed_on: date
    renewed_by: str | None
    note: str


class DocumentRow(Camel):
    employee_id: int
    emp_no: str
    employee_name: str
    company: CompanyRef
    department: str
    doc_type: str
    label: str
    doc_number: str
    expiry_date: date
    days_left: int | None
    level: str
    level_label: str


class DocumentsSummaryRow(Camel):
    doc_type: str
    label: str
    expired: int
    urgent: int
    soon: int
    ok: int
    missing: int


class ReminderOut(Camel):
    date: date
    seen: bool
    documents: list[DocumentRow]
    tickets: list["TicketDueRow"]


# ---------------------------------------------------------------- employees
def check_bank_account(v: str) -> str:
    """IBAN or salary card number. Spaces are removed; "NA" means none. A UAE IBAN (starting with AE) must be
    23 characters with valid check digits; a card number must be 8 to 20 digits."""
    v = re.sub(r"\s+", "", v or "").upper()
    if v in ("", "NA", "N/A", "-"):
        return ""
    if v[:2].isalpha():
        if v.startswith("AE") and len(v) != 23:
            raise ValueError("a UAE IBAN has 23 characters (AE + 21 digits)")
        if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{8,30}", v):
            raise ValueError("not a valid IBAN")
        moved = v[4:] + v[:4]
        if int("".join(str(int(c, 36)) for c in moved)) % 97 != 1:
            raise ValueError("this IBAN has a typing mistake (the check digits don't match)")
        return v
    if not re.fullmatch(r"\d{8,20}", v):
        raise ValueError("enter an IBAN (AE...) or a salary card number (digits only)")
    return v


class Dependant(CamelIn):
    name: str = Field("", max_length=120)
    relation: str = Field("", max_length=40)
    age: str = Field("", max_length=10)
    profession: str = Field("", max_length=80)


class EmployeeBase(CamelIn):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field("", max_length=100)
    gender: str = Field("", max_length=10)
    nationality: str = Field("", max_length=60)
    designation: str = Field("", max_length=100)
    category: Category
    joining_date: date
    ticket_eligible: bool = False
    mobile: str = Field("", max_length=30)
    email: str = Field("", max_length=200)
    status: EmployeeStatus = "active"
    leaving_date: date | None = None
    last_increment_date: date | None = None
    legal_name: str = Field("", max_length=200)
    date_of_birth: date | None = None
    visa_sponsor: str = Field("", max_length=150)
    division: str = Field("", max_length=40)
    visa_file_number: str = Field("", max_length=50)
    person_code: str = Field("", max_length=30)
    insurance_category: str = Field("", max_length=60)
    insurance_number: str = Field("", max_length=60)
    insurance_issuer: str = Field("", max_length=120)
    # None: decided by the rule (no leave salary for SPE001, SPE003 and Emirati staff)
    leave_salary_eligible: bool | None = None
    accommodation_id: int | None = None
    accommodation_room_id: int | None = None
    home_state: str = Field("", max_length=60)
    religion: str = Field("", max_length=40)
    family: str = Field("", max_length=20)
    food_preference: str = Field("", max_length=20)
    marital_status: str = Field("", max_length=20)
    branch: str = Field("", max_length=60)
    country: Country = "UAE"
    bank_mode: str = Field("", max_length=20)
    bank_name: str = Field("", max_length=100)
    bank_iban: str = Field("", max_length=40)
    bank_address: str = Field("", max_length=200)
    home_bank_account_no: str = Field("", max_length=40)
    home_bank_holder: str = Field("", max_length=120)
    home_bank_name: str = Field("", max_length=120)
    home_bank_branch: str = Field("", max_length=200)
    home_bank_code: str = Field("", max_length=40)
    home_bank_currency: str = Field("", max_length=10)
    emergency_contact_1: str = Field("", max_length=60)
    emergency_contact_2: str = Field("", max_length=60)
    medical_alerts: str = Field("", max_length=300)
    visa_type: str = Field("", max_length=60)
    visa_issued_at: str = Field("", max_length=60)
    home_address: str = Field("", max_length=300)
    home_city_country: str = Field("", max_length=150)
    documents_submitted: str = Field("", max_length=500)
    passport_collected: bool | None = None  # S, 2026-12-25: None = not answered yet
    dependants: list[Dependant] = Field(default_factory=list, max_length=10)

    @field_validator("bank_iban")
    @classmethod
    def _bank_iban(cls, v: str) -> str:
        return check_bank_account(v)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        if v and ("@" not in v or " " in v):
            raise ValueError("not a valid email address")
        return v


class DocumentInline(CamelIn):
    doc_type: DocTypeIn
    doc_number: str = Field("", max_length=50)
    expiry_date: date


class EmployeeCreate(EmployeeBase):
    company_id: int
    department_id: int
    emp_no: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9\-/]+$")
    documents: list[DocumentInline] = []


class EmployeePatch(CamelIn):
    company_id: int | None = None
    department_id: int | None = None
    emp_no: str | None = Field(None, min_length=1, max_length=20, pattern=r"^[A-Za-z0-9\-/]+$")
    first_name: str | None = Field(None, min_length=1, max_length=100)
    last_name: str | None = Field(None, max_length=100)
    gender: str | None = Field(None, max_length=10)
    nationality: str | None = Field(None, max_length=60)
    designation: str | None = Field(None, max_length=100)
    category: Category | None = None
    joining_date: date | None = None
    ticket_eligible: bool | None = None
    mobile: str | None = Field(None, max_length=30)
    email: str | None = Field(None, max_length=200)
    status: EmployeeStatus | None = None
    leaving_date: date | None = None
    last_increment_date: date | None = None
    legal_name: str | None = Field(None, max_length=200)
    date_of_birth: date | None = None
    visa_sponsor: str | None = Field(None, max_length=150)
    division: str | None = Field(None, max_length=40)
    visa_file_number: str | None = Field(None, max_length=50)
    person_code: str | None = Field(None, max_length=30)
    insurance_category: str | None = Field(None, max_length=60)
    insurance_number: str | None = Field(None, max_length=60)
    insurance_issuer: str | None = Field(None, max_length=120)
    leave_salary_eligible: bool | None = None
    accommodation_id: int | None = None
    accommodation_room_id: int | None = None
    home_state: str | None = Field(None, max_length=60)
    religion: str | None = Field(None, max_length=40)
    family: str | None = Field(None, max_length=20)
    food_preference: str | None = Field(None, max_length=20)
    marital_status: str | None = Field(None, max_length=20)
    branch: str | None = Field(None, max_length=60)
    country: Country | None = None
    bank_mode: str | None = Field(None, max_length=20)
    bank_name: str | None = Field(None, max_length=100)
    bank_iban: str | None = Field(None, max_length=40)
    bank_address: str | None = Field(None, max_length=200)
    home_bank_account_no: str | None = Field(None, max_length=40)
    home_bank_holder: str | None = Field(None, max_length=120)
    home_bank_name: str | None = Field(None, max_length=120)
    home_bank_branch: str | None = Field(None, max_length=200)
    home_bank_code: str | None = Field(None, max_length=40)
    home_bank_currency: str | None = Field(None, max_length=10)
    emergency_contact_1: str | None = Field(None, max_length=60)
    emergency_contact_2: str | None = Field(None, max_length=60)
    medical_alerts: str | None = Field(None, max_length=300)
    visa_type: str | None = Field(None, max_length=60)
    visa_issued_at: str | None = Field(None, max_length=60)
    home_address: str | None = Field(None, max_length=300)
    home_city_country: str | None = Field(None, max_length=150)
    documents_submitted: str | None = Field(None, max_length=500)
    passport_collected: bool | None = None
    dependants: list[Dependant] | None = Field(None, max_length=10)

    @field_validator("bank_iban")
    @classmethod
    def _bank_iban(cls, v: str | None) -> str | None:
        return None if v is None else check_bank_account(v)


class EmployeeOut(Camel):
    id: int
    ref: str  # random code for page addresses (no counting numbers in the address)
    emp_no: str
    first_name: str
    last_name: str
    full_name: str
    gender: str
    nationality: str
    designation: str
    category: str
    joining_date: date
    ticket_eligible: bool
    mobile: str
    email: str
    status: str
    leaving_date: date | None
    last_increment_date: date | None = None
    legal_name: str
    date_of_birth: date | None
    visa_sponsor: str
    division: str
    visa_file_number: str
    person_code: str
    insurance_category: str
    insurance_number: str
    insurance_issuer: str
    leave_salary_eligible: bool
    accommodation: "AccommodationBrief | None" = None
    home_state: str
    religion: str  # empty for users who may not see it (only Admin and HR do)
    family: str
    food_preference: str
    marital_status: str
    branch: str
    country: str
    bank_mode: str  # bank fields: empty for users who may not see them (only Admin and HR do)
    bank_name: str
    bank_iban: str
    bank_address: str
    home_bank_account_no: str
    home_bank_holder: str
    home_bank_name: str
    home_bank_branch: str
    home_bank_code: str
    home_bank_currency: str
    emergency_contact_1: str
    emergency_contact_2: str
    medical_alerts: str
    visa_type: str
    visa_issued_at: str
    home_address: str
    home_city_country: str
    documents_submitted: str
    passport_collected: bool | None
    dependants: list[Dependant]
    company: CompanyRef
    department: DepartmentRef
    service: str
    documents: list[DocumentOut]


class BalanceOut(Camel):
    leave_type: str
    entitled: float
    used: int
    pending: int
    adjusted: float
    remaining: float
    period: str
    period_start: date
    period_end: date


class TicketInfoOut(Camel):
    eligible: bool
    cycle_years: int
    next_due: date | None
    due_soon: bool
    overdue: bool
    last_issued: date | None
    issued_count: int


class LeaveBrief(Camel):
    id: int
    leave_type: str
    start_date: date
    end_date: date | None
    days: int
    status: str


class EmployeeSummary(Camel):
    employee: EmployeeOut
    balances: list[BalanceOut]
    ticket: TicketInfoOut
    last_leave: LeaveBrief | None
    next_leave: LeaveBrief | None
    next_leave_plan: date | None


class SearchHit(Camel):
    id: int
    emp_no: str
    full_name: str
    company: CompanyRef
    visa_sponsor: str
    division: str
    department: str
    designation: str
    category: str
    status: str
    last_leave: LeaveBrief | None
    annual_remaining: float | None
    ticket: TicketInfoOut


class YearStat(Camel):
    year: int
    annual: int
    emergency: int
    other: int
    sick: int = 0
    maternity: int = 0


class MonthStat(Camel):
    month: str  # YYYY-MM
    days: int


class EmployeeStats(Camel):
    by_year: list[YearStat]
    last_12_months: list[MonthStat]
    by_type: dict[str, int]
    by_status: dict[str, int]


# ---------------------------------------------------------------- leave types, leaves, adjustments
class LeaveTypeOut(Camel):
    id: int
    code: str
    name: str
    is_active: bool


class LeaveTypeIn(CamelIn):
    code: str = Field(min_length=1, max_length=30, pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1, max_length=60)


class LeaveTypePatch(CamelIn):
    name: str | None = Field(None, min_length=1, max_length=60)
    is_active: bool | None = None


class LeaveIn(CamelIn):
    employee_id: int
    leave_type: str = Field(min_length=1, max_length=30)
    start_date: date
    end_date: date | None = None  # empty = not back yet; add it later
    reason: str = Field("", max_length=2000)
    ticket_provided: bool | None = None  # company ticket given for this leave; empty = not recorded yet
    ticket_note: str = Field("", max_length=2000)
    # the paper leave application form
    contact_home: str = Field("", max_length=40)
    contact_alternate: str = Field("", max_length=40)
    leave_salary_requested: bool | None = None
    travel_from: str = Field("", max_length=80)
    travel_to: str = Field("", max_length=80)
    supervisor_name: str = Field("", max_length=150)
    supervisor_designation: str = Field("", max_length=150)
    alternate_employee_id: int | None = None
    alternate_visit_visa_id: int | None = None  # S, 2026-12-22: or a visit visa person
    last_working_date: date | None = None
    rejoining_date: date | None = None
    liabilities_outstanding: bool | None = None
    liabilities_note: str = Field("", max_length=300)
    departure_date: date | None = None
    arrival_date: date | None = None
    passport_released_on: date | None = None
    passport_collected_on: date | None = None


class SelfLeaveIn(CamelIn):
    """A leave an employee applies for from their own login: the employee's part of the paper form only.
    It is saved as pending and goes to the managers' approvals like any other leave."""

    leave_type: str = Field(min_length=1, max_length=30)
    start_date: date
    end_date: date
    reason: str = Field("", max_length=2000)
    contact_home: str = Field("", max_length=40)
    contact_alternate: str = Field("", max_length=40)
    leave_salary_requested: bool | None = None
    travel_from: str = Field("", max_length=80)
    travel_to: str = Field("", max_length=80)
    supervisor_name: str = Field("", max_length=150)
    supervisor_designation: str = Field("", max_length=150)
    alternate_employee_id: int | None = None
    alternate_visit_visa_id: int | None = None  # S, 2026-12-22: or a visit visa person
    last_working_date: date | None = None
    rejoining_date: date | None = None


class TeamLeaveIn(SelfLeaveIn):
    """A leave a head of department records for someone in their team (S, 2026-12-12)."""

    employee_id: int


class TeamPerson(Camel):
    """Just enough about a team member for their head of department: no personal or pay details."""

    id: int
    ref: str  # random code for page addresses (no counting numbers in the address)
    emp_no: str
    name: str
    designation: str
    department: str
    branch: str
    company: str
    division: str
    kind: Literal["employee", "visit_visa"] = "employee"  # a head of department can be on a visit visa


class HeadOut(Camel):
    head: TeamPerson
    username: str
    team: list[TeamPerson]


class NoHeadPerson(TeamPerson):
    """An SPE or SPW without a head of department who can approve their leave (S, 2026-12-25)."""

    category: str  # A = SPE, B = SPW
    country: str
    note: str = ""


class NoHeadDivision(Camel):
    division: str  # "" = no division on the employee
    executives: int  # SPE
    workers: int  # SPW
    people: list[NoHeadPerson]


class NoHeadOut(Camel):
    executives: int
    workers: int
    divisions: list[NoHeadDivision]


class HeadTeamIn(CamelIn):
    employee_ids: list[int] = Field(default_factory=list, max_length=500)


class Colleague(Camel):
    """Just enough to pick the alternate staff on the employee's own leave form."""

    id: int
    emp_no: str
    name: str
    designation: str
    kind: Literal["employee", "visit_visa"] = "employee"  # S, 2026-12-22: visit visa people can cover too


class SelfOverview(Camel):
    """What the employee's home page shows, worked out on the server."""

    summary: "EmployeeSummary"
    leaves: list["LeaveOut"]
    leave_salary: "LeaveSalaryBrief | None" = None  # asked for by HR, apart from a leave: the last one
    leave_types: list["LeaveTypeOut"]
    leave_salary_eligible: bool = True  # someone who gets none is not asked about it on the form
    can_apply: bool  # only an active employee can apply


class LeaveSaveIn(LeaveIn):
    # S, 2026-12-25: the approver's own approval, given while saving. Saved together or not at all.
    decision: Literal["approved", "rejected"] | None = None


class LeavePreviewIn(LeaveIn):
    exclude_id: int | None = None


class LeavePatch(CamelIn):
    leave_type: str | None = Field(None, min_length=1, max_length=30)
    start_date: date | None = None
    end_date: date | None = None
    reason: str | None = Field(None, max_length=2000)
    ticket_provided: bool | None = None
    ticket_note: str | None = Field(None, max_length=2000)
    # the paper leave application form
    contact_home: str | None = Field(None, max_length=40)
    contact_alternate: str | None = Field(None, max_length=40)
    leave_salary_requested: bool | None = None
    travel_from: str | None = Field(None, max_length=80)
    travel_to: str | None = Field(None, max_length=80)
    supervisor_name: str | None = Field(None, max_length=150)
    supervisor_designation: str | None = Field(None, max_length=150)
    alternate_employee_id: int | None = None
    alternate_visit_visa_id: int | None = None  # S, 2026-12-22: or a visit visa person
    last_working_date: date | None = None
    rejoining_date: date | None = None
    liabilities_outstanding: bool | None = None
    liabilities_note: str | None = Field(None, max_length=300)
    departure_date: date | None = None
    arrival_date: date | None = None
    passport_released_on: date | None = None
    passport_collected_on: date | None = None


class LeaveSavePatch(LeavePatch):
    decision: Literal["approved", "rejected"] | None = None


class StepPartIn(CamelIn):
    """What HR or Finance fills in on a leave, when approving or later. Only the signing step's fields are used."""

    last_working_date: date | None = None
    rejoining_date: date | None = None
    departure_date: date | None = None
    arrival_date: date | None = None
    ticket_provided: bool | None = None
    ticket_note: str | None = Field(None, max_length=500)
    liabilities_outstanding: bool | None = None
    liabilities_note: str | None = Field(None, max_length=300)
    passport_released_on: date | None = None
    passport_collected_on: date | None = None


class DecisionIn(StepPartIn):
    note: str = Field("", max_length=2000)
    # Finance: the answer to the leave salary that was asked for with this leave (S, 2026-12-26)
    leave_salary: Literal["approved", "rejected"] | None = None
    leave_salary_note: str = Field("", max_length=1000)
    step: str | None = None  # manager | hr | finance; empty = every open step this login can sign
    head_id: int | None = None  # step hod, approving in someone's place: which head of department
    head_kind: Literal["employee", "visit_visa"] = "employee"


class RejectIn(CamelIn):
    note: str = Field(min_length=1, max_length=2000)
    step: str | None = None


class LeaveStepOut(Camel):
    """One department's approval of a leave."""

    step: str
    label: str
    person: str = ""  # step hod: which head of department (an employee can have several, S, 2026-12-24)
    head_id: int | None = None
    head_kind: Literal["employee", "visit_visa"] = "employee"  # S, 2026-12-25: a head can be on a visit visa
    in_place: bool = False  # waits for someone else, and the signed-in login may approve it in their place
    status: str  # waiting | approved | rejected | skipped
    decided_by: str | None = None
    decided_at: datetime | None = None
    note: str = ""
    # the printed form (S, 2026-12-26): where the step is signed, on which day, and if someone signed for the head
    sign_box: Literal["department_head", "hr_manager", "finance", "dgm", "gm"]
    signed_on: date | None = None
    signed_for: str = ""


class ValidationOut(Camel):
    ok: bool
    errors: list[str]
    warnings: list[str]
    days: int


class LeaveSalaryBrief(Camel):
    """Where a leave salary request stands, without the months or the voucher (S, 2026-12-26)."""

    status: Literal["waiting", "approved", "rejected", "paid", "closed"]
    reason: str = ""  # why it was rejected or closed
    paid_on: date | None = None
    requested_on: date
    with_leave: bool = False


class LeaveOut(Camel):
    id: int
    ref: str  # random code for page addresses (no counting numbers in the address)
    employee_id: int
    employee_ref: str
    emp_no: str
    employee_name: str
    company: CompanyRef
    department: str
    leave_type: str
    leave_type_name: str
    start_date: date
    end_date: date | None
    days: int
    taken_from: date | None = None  # HR's dates once rejoined, else the requested dates (S, 2026-12-12)
    taken_to: date | None = None
    rejoined: bool = False
    status: str
    reason: str
    decided_by: str | None
    decided_at: datetime | None
    decision_note: str
    approvals: list[LeaveStepOut]  # empty for leaves decided before the three-step approval
    my_steps: list[str] = []  # the steps the signed-in login can sign now
    my_parts: list[str] = []  # hr / finance: the parts of an approved leave this login can still update
    ticket_provided: bool | None
    ticket_note: str
    contact_home: str
    contact_alternate: str
    leave_salary_requested: bool | None
    leave_salary: LeaveSalaryBrief | None = None  # the request made from this form
    answers_leave_salary: bool = False  # the signed-in login must answer it when it approves as Finance
    travel_from: str
    travel_to: str
    supervisor_name: str
    supervisor_designation: str
    alternate_employee_id: int | None
    alternate_visit_visa_id: int | None = None
    alternate_employee: str  # "<code> <name>" of the employee or visit visa person
    last_working_date: date | None
    rejoining_date: date | None
    liabilities_outstanding: bool | None
    liabilities_note: str
    departure_date: date | None
    arrival_date: date | None
    passport_released_on: date | None
    passport_collected_on: date | None
    created_at: datetime


class TeamLeaveOut(Camel):
    """A team member's leave as their head of department sees it."""

    id: int
    employee: TeamPerson
    leave_type: str
    leave_type_name: str
    start_date: date
    end_date: date | None
    days: int
    taken_from: date | None = None
    taken_to: date | None = None
    rejoined: bool = False
    status: str
    reason: str
    decision_note: str | None = None
    approvals: list[LeaveStepOut] = []
    balance: BalanceOut | None = None
    can_decide: bool = False  # waiting for this head's approval
    created_at: datetime


class TeamMemberOut(Camel):
    person: TeamPerson
    away: TeamLeaveOut | None = None  # on leave today


class TeamOut(Camel):
    waiting: list[TeamLeaveOut]
    leaves: list[TeamLeaveOut]
    members: list[TeamMemberOut]
    own_leave: str = ""  # a head on a visit visa: how they ask for their own leave (S, 2026-12-25)


class TeamLeaveForm(Camel):
    person: TeamPerson
    joining_date: date
    last_leave: LeaveBrief | None  # S, 2026-12-25: shown while the leave is recorded
    balances: list[BalanceOut]
    leave_types: list[LeaveTypeOut]
    leave_salary_eligible: bool = True
    colleagues: list[Colleague]
    can_apply: bool


class LeaveSaved(Camel):
    leave: LeaveOut
    warnings: list[str]


class FollowUp(Camel):
    """An approved leave with details its department still has to fill."""

    leave: LeaveOut
    step: str
    missing: list[str]


class ApprovalRow(Camel):
    leave: LeaveOut
    balance: BalanceOut | None


class AdjustmentIn(CamelIn):
    leave_type: str = Field(min_length=1, max_length=30)
    days: float = Field(ge=-730, le=730)
    effective_date: date
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("days")
    @classmethod
    def _half_days(cls, v: float) -> float:
        if v == 0 or round(v * 2) != v * 2:
            raise ValueError("must be a non-zero number of whole or half days")
        return v


class AdjustmentOut(Camel):
    id: int
    employee_id: int
    leave_type: str
    days: float
    effective_date: date
    reason: str
    created_at: datetime


# ---------------------------------------------------------------- tickets
class TicketIn(CamelIn):
    issued_on: date
    destination: str = Field("", max_length=100)
    note: str = Field("", max_length=1000)


class TicketPatch(CamelIn):
    issued_on: date | None = None
    destination: str | None = Field(None, max_length=100)
    note: str | None = Field(None, max_length=1000)


class TicketOut(Camel):
    id: int
    employee_id: int
    issued_on: date
    destination: str
    note: str
    issued_by: str | None
    scheduled: date | None = None
    early: bool = False
    months_early: int = 0


class EmployeeTickets(Camel):
    info: TicketInfoOut
    history: list[TicketOut]


class TicketDueRow(Camel):
    employee_id: int
    emp_no: str
    employee_name: str
    company: CompanyRef
    department: str
    category: str
    next_due: date | None
    days_left: int | None
    overdue: bool
    last_issued: date | None


class TicketSummary(Camel):
    eligible: int
    due_soon: int
    overdue: int
    issued_this_year: int
    early_this_year: int


# ---------------------------------------------------------------- dashboard
class Slice(Camel):
    key: str
    label: str
    value: int


class DashboardOut(Camel):
    date: date
    company_id: int | None
    figures: dict[str, int]
    by_company: list[Slice]
    by_department: list[Slice]
    by_category: list[Slice]
    by_status: list[Slice]
    leave_by_type: list[Slice]
    leave_by_month: list[dict[str, Any]]
    documents_by_level: list[Slice]
    service_bands: list[Slice]
    upcoming_leaves: list[LeaveOut]


class DrillOut(Camel):
    chart: str
    key: str
    title: str
    employees: list[EmployeeOut]
    leaves: list[LeaveOut]
    documents: list[DocumentRow]


# ---------------------------------------------------------------- users, roles, permissions
class PermissionOut(Camel):
    id: int
    key: str
    label: str
    group_name: str


class PermissionItem(Camel):
    key: str
    title: str
    help: str
    needs: list[str] = []  # ticking this one needs these too


class PermissionSection(Camel):
    """One block of the Roles page, in plain words (rules/permission_guide.py)."""

    key: str
    title: str
    about: str
    items: list[PermissionItem]


class RolePerson(Camel):
    id: int
    name: str
    username: str
    is_active: bool
    leave_approval: str | None = None


class RoleStep(Camel):
    text: str
    link_label: str = ""
    link: str = ""


class RoleOut(Camel):
    id: int
    key: str
    name: str
    description: str
    is_system: bool
    permissions: list[str]
    user_count: int
    asset_category_ids: list[int] = []  # S, 2026-12-22: the asset types this role works with; empty = every type
    # S, 2026-12-23, for the Roles page
    special: bool = False  # an employee's own login: Employee, Head of department, IT asset handler
    people: list[RolePerson] = []
    asset_types: list[str] = []  # names of asset_category_ids
    approves_assets: list[str] = []  # asset types whose hand-overs this role approves (Asset categories page)
    how_it_works: list[RoleStep] = []


class RoleIn(CamelIn):
    key: str = Field(min_length=2, max_length=50, pattern=r"^[a-z][a-z0-9_]*$")
    name: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=1000)
    permissions: list[str] = []
    asset_category_ids: list[int] = []


class RolePatch(CamelIn):
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=1000)
    permissions: list[str] | None = None
    asset_category_ids: list[int] | None = None


class UserOut(Camel):
    id: int
    username: str
    full_name: str
    avatar_url: str | None = None
    email: str | None
    role: RoleRef
    is_active: bool
    last_login_at: datetime | None
    locked: bool
    companies: list[CompanyRef]
    all_companies: bool
    created_at: datetime
    employee: "PersonRef | None" = None  # the employee this login belongs to (Employee role)
    visit_visa: "PersonRef | None" = None  # or the visit visa person (S, 2026-12-22)
    leave_approval: str | None = None  # manager | hr | finance: the leave approval this person gives
    leave_emails: bool = True  # emailed when a leave waits for their approval (off for the owners, S, 2026-12-24)
    asset_categories: list[str] = []  # asset categories whose hand-overs this person approves
    divisions: list[str] = []  # S, 2026-12-23: the divisions this login sees; empty = every division
    login_sent_at: datetime | None = None  # when the login details were last emailed
    credentials_waiting: bool = False  # a password made by the app or the administrator is waiting to be emailed
    reset_link_sent_at: datetime | None = None  # the last password reset link emailed to this login
    reset_link_again_at: datetime | None = None  # a new link can be sent only from this time (10 minutes after)
    role_checked: bool = True  # False: made by the import command, the System Administrator must assign the role
    first_sign_in_due: bool = False  # still has the password made for it (has not chosen their own yet)


LeaveApproval = Literal["manager", "hr", "finance"]


class UserIn(CamelIn):
    # S, 2026-12-21: a login is either for an employee (username = their employee code, set by the server from the
    # employee) or by email (owners, visit visa people: username = the email). Left out: employee when an employee
    # is given, else email.
    login_type: Literal["employee", "email"] | None = None
    username: str = Field("", max_length=100)  # ignored: the server sets it from the employee code or the email
    full_name: str = Field(min_length=1, max_length=150)
    email: EmailStr | None = None
    # S, 2026-12-25: left out = the app makes a strong one, sent with "Send login details". Needed without an email.
    password: str | None = Field(None, min_length=8, max_length=200)
    role_id: int
    company_ids: list[int] = []
    employee_id: int | None = None  # needed for the Employee role
    # S, 2026-12-22: or a visit visa person (username = their SPV code); login_type "employee" covers both codes
    visit_visa_id: int | None = None
    leave_approval: LeaveApproval | None = None  # which leave approval this person gives
    leave_emails: bool = True  # emailed when a leave waits for their approval
    divisions: list[str] = []  # S, 2026-12-23: the divisions this login sees; empty = every division


class UserPatch(CamelIn):
    full_name: str | None = Field(None, min_length=1, max_length=150)
    email: EmailStr | None = None
    role_id: int | None = None
    is_active: bool | None = None
    unlock: bool | None = None
    employee_id: int | None = None  # None with the field sent: no employee
    leave_approval: LeaveApproval | None = None  # None with the field sent: gives no leave approval
    leave_emails: bool | None = None
    divisions: list[str] | None = None  # sent empty: every division


class DivisionOption(Camel):
    """A division to choose on the Users page, with how many active employees it has."""

    key: str
    name: str
    people: int


class UserRemoved(Camel):
    removed: bool  # deleted
    switched_off: bool  # has activity in the log, so switched off instead


class LoginDetailsIn(CamelIn):
    user_ids: list[int] = Field(min_length=1, max_length=500)


class LoginDetailsLine(Camel):
    user_id: int
    username: str
    full_name: str
    status: Literal["sent", "skipped", "failed"]
    message: str


class ResetLinkIn(CamelIn):
    token: str = Field(min_length=10, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class ResetLinkCheckOut(Camel):
    username: str
    minutes_left: int


class EmailSentOut(Camel):
    to: str


class ResetPasswordIn(CamelIn):
    new_password: str = Field(min_length=8, max_length=200)


class CompanyIdsIn(CamelIn):
    company_ids: list[int]


# ---------------------------------------------------------------- rules and audit
class RulesOut(Camel):
    company_id: int | None
    version: int
    inherited: bool
    config: RulesConfig
    created_at: datetime | None


class RulesIn(CamelIn):
    company_id: int | None = None
    config: RulesConfig


class ActivityOut(Camel):
    id: int
    at: datetime
    user_id: int | None
    actor: str
    action: str
    area: str
    entity: str
    entity_id: int | None
    label: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    ip: str


class ActivityPage(Page[ActivityOut]):
    names: dict[str, dict[str, str]]


class ActivityCount(Camel):
    key: str
    count: int


class ActivitySummary(Camel):
    total: int
    by_area: list[ActivityCount]
    by_action: list[ActivityCount]
    by_user: list[ActivityCount]
    users: list[str]


class ExportLogIn(CamelIn):
    file: str = Field(min_length=1, max_length=200)
    rows: int = Field(0, ge=0)


# ---------------------------------------------------------------- reports
class LeaveHistoryRow(Camel):
    employee: EmployeeOut
    leaves: list[LeaveBrief]
    balances: list[BalanceOut]
    ticket: TicketInfoOut
    next_leave_plan: date | None


class FullReport(Camel):
    generated_at: datetime
    employees: list[EmployeeOut]
    leaves: list[LeaveOut]
    documents: list[DocumentRow]
    tickets: list[TicketOut]
    renewals: list[RenewalOut]


ReminderOut.model_rebuild()


# ---------------------------------------------------------------- visit visas and cancelled visas
VisitVisaStatus = Literal["visit_visa", "old_company_visa"]


class VisitVisaIn(CamelIn):
    code: str = Field("", max_length=20, pattern=r"^[A-Za-z0-9\-/]*$")  # empty = next SPV number
    full_name: str = Field(min_length=1, max_length=200)
    nationality: str = Field("", max_length=60)
    home_state: str = Field("", max_length=60)
    passport_number: str = Field("", max_length=50)
    mobile: str = Field("", max_length=30)
    visa_in_date: date | None = None
    visa_expiry_date: date | None = None
    visa_status: VisitVisaStatus = "visit_visa"
    company: str = Field("", max_length=100)
    division: str = Field("", max_length=40)  # must be given for a new person (S, 2026-12-23)
    department: str = Field("", max_length=100)
    designation: str = Field("", max_length=100)
    joining_date: date | None = None
    family: str = Field("", max_length=20)
    comments: str = Field("", max_length=2000)
    accommodation_id: int | None = None
    accommodation_room_id: int | None = None


class JoiningForm(CamelIn):
    """The paper "Employee Detail Form": what a visit visa person gives when they join, on top of the visit
    visa record (name, nationality, mobile, passport number, joining date, department)."""

    date_of_birth: date | None = None
    gender: str = Field("", max_length=10)
    marital_status: str = Field("", max_length=20)
    passport_expiry: date | None = None
    visa_number: str = Field("", max_length=50)
    visa_expiry: date | None = None
    visa_type: str = Field("", max_length=60)
    visa_issued_at: str = Field("", max_length=60)
    visa_sponsor: str = Field("", max_length=150)
    emirates_id_number: str = Field("", max_length=50)
    emirates_id_expiry: date | None = None
    emergency_contact_1: str = Field("", max_length=60)
    emergency_contact_2: str = Field("", max_length=60)
    medical_alerts: str = Field("", max_length=300)
    home_address: str = Field("", max_length=300)
    home_city_country: str = Field("", max_length=150)
    bank_mode: str = Field("", max_length=20)
    bank_name: str = Field("", max_length=100)
    bank_iban: str = Field("", max_length=40)
    bank_address: str = Field("", max_length=200)
    # S, 2026-12-22: home country bank details on the detail form too (copied to the employee on Make employee)
    home_bank_account_no: str = Field("", max_length=40)
    home_bank_holder: str = Field("", max_length=120)
    home_bank_name: str = Field("", max_length=120)
    home_bank_branch: str = Field("", max_length=200)
    home_bank_code: str = Field("", max_length=40)
    home_bank_currency: str = Field("", max_length=10)
    documents_submitted: str = Field("", max_length=500)
    passport_collected: bool | None = None  # S, 2026-12-25: None = not answered yet
    dependants: list[Dependant] = Field(default_factory=list, max_length=10)

    @field_validator("bank_iban")
    @classmethod
    def _bank_iban(cls, v: str) -> str:
        return check_bank_account(v)


class JoiningFormFields(Camel):
    """The mandatory fields of the Employee Detail Form, marked with a * on the page."""

    required: list[str]  # names as in JoiningForm
    workers_only: list[str]  # mandatory only for SPW and SPP, while the category is not chosen yet


class EVisaIn(CamelIn):
    """Move a visit visa person to E-Visa, or correct what was chosen then."""

    category: Category
    country: Country = "UAE"
    emp_no: str = Field("", max_length=20, pattern=r"^[A-Za-z0-9\-/]*$")  # empty = next number (UAE only)


class VisitNeed(Camel):
    """Something the person needs before the next stage. key: details, form, or the document type's code."""

    key: str
    label: str
    done: bool
    detail: str = ""
    doc_type: str | None = None  # the Passports & IDs record this document fills
    number: str = ""
    expiry_date: date | None = None


class VisitCountry(Camel):
    code: str
    label: str
    auto_number: bool  # the next employee ID is worked out from the category
    last_numbers: list[str] = []  # the last one given for each beginning, to help type the next one


class VisitOptions(Camel):
    divisions: list["DivisionOption"]
    countries: list[VisitCountry]


class VisitVisaOut(Camel):
    id: int
    ref: str  # random code for page addresses (no counting numbers in the address)
    code: str
    full_name: str
    nationality: str
    home_state: str
    passport_number: str
    mobile: str
    visa_in_date: date | None
    visa_expiry_date: date | None
    visa_status: str
    company: str
    division: str
    department: str
    designation: str
    joining_date: date | None
    family: str
    comments: str
    stage: str
    emp_no: str  # the real employee ID, from the E-Visa stage on
    category: str
    country: str
    evisa_on: date | None
    needs: list[VisitNeed] = []  # what the next stage asks for
    ready: bool = False  # everything in needs is there
    also_missing: list[str] = []  # E-Visa: other documents of the folder still missing; they do not hold it up
    employee_id: int | None
    employee_ref: str | None = None
    joining_form: JoiningForm | None = None
    remaining_days: int | None = None
    ending_soon: bool = False  # on the weekly HR email: ended, or ending within the visit visa days of the rules
    accommodation_id: int | None = None
    accommodation_room_id: int | None = None
    place: "AccommodationBrief | None" = None  # where the person stays (open visas)
    assets_held: int = 0  # company assets the person has now (S, 2026-12-16)
    cancel_waiting: "CancelWaitingOut | None" = None  # visa cancel waiting for the assets to be handed back


class CancelWaitingOut(Camel):
    last_working_day: date | None = None
    comments: str = ""
    asked_on: date | None = None


class CancelVisitVisaIn(CamelIn):
    last_working_day: date | None = None
    comments: str = Field("", max_length=2000)


class CancelVisitOut(Camel):
    """cancelled is set when the visa moved to cancelled visas; waiting when it waits for asset hand-backs."""

    cancelled: "CancellationOut | None" = None
    waiting: bool = False


class CancelEmployeeIn(CamelIn):
    """The fields of the Cancellation sheet that the employee record does not hold, plus the two dates."""

    last_working_day: date
    residence_cancel_date: date | None = None
    gender: str = Field("", max_length=10)
    marital_status: str = Field("", max_length=20)
    branch: str = Field("", max_length=60)
    visa_issuance_emirates: str = Field("", max_length=60)
    work_emirates: str = Field("", max_length=60)
    visa_number: str = Field("", max_length=50)
    comments: str = Field("", max_length=2000)


class CancellationBase(CamelIn):
    emp_code: str = Field("", max_length=20)
    full_name: str = Field(min_length=1, max_length=200)
    date_of_birth: date | None = None
    gender: str = Field("", max_length=10)
    marital_status: str = Field("", max_length=20)
    nationality: str = Field("", max_length=60)
    home_state: str = Field("", max_length=60)
    joining_date: date | None = None
    company: str = Field("", max_length=100)
    department: str = Field("", max_length=100)
    designation: str = Field("", max_length=100)
    category: Literal["", "A", "B", "C"] = ""
    branch: str = Field("", max_length=60)
    visa_issuance_emirates: str = Field("", max_length=60)
    work_emirates: str = Field("", max_length=60)
    passport_number: str = Field("", max_length=50)
    passport_expiry: date | None = None
    emirates_id_number: str = Field("", max_length=50)
    emirates_id_expiry: date | None = None
    visa_number: str = Field("", max_length=50)
    visa_file_number: str = Field("", max_length=50)
    visa_sponsor: str = Field("", max_length=150)
    visa_expiry: date | None = None
    work_permit_expiry: date | None = None
    person_code: str = Field("", max_length=30)
    card_number: str = Field("", max_length=30)
    mobile: str = Field("", max_length=30)
    visa_in_date: date | None = None
    visa_status: str = Field("", max_length=20)
    family: str = Field("", max_length=20)
    last_working_day: date | None = None
    residence_cancel_date: date | None = None
    comments: str = Field("", max_length=2000)


class CancellationPatch(CancellationBase):
    pass


class CancellationOut(CancellationBase):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)
    id: int
    source: str
    employee_id: int | None
    visit_visa_id: int | None
    created_at: datetime


class NextCode(Camel):
    code: str


class NumberCheck(Camel):
    """An employee number while it is typed."""

    taken: str  # who has it already, or "" when it is free
    next: str  # the next free number, or "" when there is no rule for it


class LeaverRow(Camel):
    """A former employee, for the attrition chart: when they joined and when they left."""

    emp_code: str
    full_name: str
    company: str
    visa_sponsor: str
    department: str
    category: str
    joining_date: date | None
    last_working_day: date | None


# ---------------------------------------------------------------- leave salary
class LeaveSalaryIn(CamelIn):
    # both empty when the months are not known
    period_from: date | None = None
    period_to: date | None = None
    paid_on: date
    voucher: str = Field("", max_length=100)
    note: str = Field("", max_length=1000)


class LeaveSalaryPatch(CamelIn):
    period_from: date | None = None
    period_to: date | None = None
    paid_on: date | None = None
    voucher: str | None = Field(None, max_length=100)
    note: str | None = Field(None, max_length=1000)


class LeaveSalaryOut(Camel):
    id: int
    employee_id: int | None
    cancellation_id: int | None
    emp_no: str
    person_name: str
    # active / left (an employee) or cancelled (only on the cancelled visa list)
    person_status: str
    period_from: date | None
    period_to: date | None
    paid_on: date | None  # None: the paid date is not known
    voucher: str
    note: str
    recorded_by: str | None


LeaveSalaryRequestStatus = Literal["waiting", "approved", "rejected", "paid", "closed"]


class LeaveSalaryRequestIn(CamelIn):
    note: str = Field("", max_length=1000)


class LeaveSalaryDecisionIn(CamelIn):
    note: str = Field("", max_length=1000)


class LeaveSalaryPayIn(CamelIn):
    """The payment of an approved request: here the months and the voucher must be filled in."""

    period_from: date
    period_to: date
    paid_on: date
    voucher: str = Field(min_length=1, max_length=100)
    note: str = Field("", max_length=1000)


class LeaveSalaryRequestOut(Camel):
    id: int
    employee_id: int
    emp_no: str
    person_name: str
    source: Literal["leave", "hr"]
    status: LeaveSalaryRequestStatus
    note: str
    requested_by: str | None
    requested_at: datetime
    leave_ref: str | None
    leave_type: str | None
    leave_from: date | None
    leave_to: date | None
    leave_status: str | None
    with_leave: bool  # still to be answered in the same window as the leave
    decided_by: str | None
    decided_at: datetime | None
    decision_note: str
    closed_note: str
    payment_id: int | None
    paid_on: date | None
    # only for logins that see leave salary
    period_from: date | None
    period_to: date | None
    voucher: str
    # what the signed-in login can do now
    can_decide: bool
    can_pay: bool
    can_withdraw: bool
    can_delete: bool  # the System Administrator only


# ---------------------------------------------------------------- assets
AssetFieldType = Literal["text", "number", "date"]


class AssetField(CamelIn):
    key: str = Field("", max_length=60)
    label: str = Field(min_length=1, max_length=60)
    type: AssetFieldType = "text"
    required: bool = False
    alert: bool = False  # warn before this date passes (dates only)


class AssetSlot(CamelIn):
    """A photo taken at each hand-over, or a document kept on the asset (S, 2026-12-12)."""

    key: str = Field("", max_length=60)
    label: str = Field(min_length=1, max_length=60)
    # documents only: the asset's fields a renewal updates (keys of the category's fields)
    expiry_field: str = Field("", max_length=60)
    number_field: str = Field("", max_length=60)
    start_field: str = Field("", max_length=60)


class AssetCategoryIn(CamelIn):
    name: str = Field(min_length=1, max_length=60)
    code: str = Field(min_length=1, max_length=10, pattern=r"^[A-Za-z0-9]+$")
    kind: Literal["item", "stock"] = "item"
    fields: list[AssetField] = Field(default_factory=list, max_length=30)
    is_active: bool = True
    approver_role_ids: list[int] = []  # roles whose people approve this category's hand-overs (admin only)
    photo_slots: list[AssetSlot] | None = Field(None, max_length=12)  # None = one "Photo" for items, none for stock
    doc_slots: list[AssetSlot] = Field(default_factory=list, max_length=12)
    extra_photos: int = Field(0, ge=0, le=10)  # how many more photos may be added at a hand-over
    group_field: str = Field("", max_length=60)  # one of the fields' keys: the list is grouped by it


class AssetCategoryPatch(CamelIn):
    name: str | None = Field(None, min_length=1, max_length=60)
    code: str | None = Field(None, min_length=1, max_length=10, pattern=r"^[A-Za-z0-9]+$")
    fields: list[AssetField] | None = Field(None, max_length=30)
    is_active: bool | None = None
    approver_role_ids: list[int] | None = None  # [] = anyone with assets.approve (System Administrator only)
    photo_slots: list[AssetSlot] | None = Field(None, max_length=12)
    doc_slots: list[AssetSlot] | None = Field(None, max_length=12)
    extra_photos: int | None = Field(None, ge=0, le=10)
    group_field: str | None = Field(None, max_length=60)


class AssetCategoryOut(Camel):
    id: int
    name: str
    code: str
    kind: str
    fields: list[dict[str, Any]]
    stock_count: int
    sort_order: int
    is_active: bool
    total: int = 0
    free: int = 0
    assigned: int = 0
    approver_role_ids: list[int] = []
    approver_role_names: list[str] = []  # the roles' names
    photo_slots: list[dict[str, Any]] = []
    doc_slots: list[dict[str, Any]] = []
    extra_photos: int = 0
    group_field: str = ""


class StockChangeIn(CamelIn):
    change: int = Field(ge=-100000, le=100000)
    note: str = Field("", max_length=500)


class AssetIn(CamelIn):
    category_id: int
    code: str = Field(min_length=1, max_length=40)
    name: str = Field("", max_length=150)
    details: dict[str, Any] = Field(default_factory=dict)
    notes: str = Field("", max_length=2000)
    employee_id: int | None = None  # give it to someone right away
    on_date: date | None = None


class AssetPatch(CamelIn):
    code: str | None = Field(None, min_length=1, max_length=40)
    name: str | None = Field(None, max_length=150)
    details: dict[str, Any] | None = None
    notes: str | None = Field(None, max_length=2000)
    # with someone who is not an employee; only for an asset no employee has. "" makes it free again.
    holder_name: str | None = Field(None, max_length=120)


class AssetGiveIn(CamelIn):
    employee_id: int | None = None
    visit_visa_id: int | None = None  # or a visit visa person (S, 2026-12-16)
    on_date: date | None = None
    note: str = Field("", max_length=500)
    condition: str | None = Field(None, max_length=60)  # needed when the category takes photos
    photo_ids: list[int] = Field(default_factory=list, max_length=40)  # photos taken when it is given


class AssetRequestIn(CamelIn):
    kind: Literal["returned", "transferred"]
    to_employee_id: int | None = None
    on_date: date | None = None
    note: str = Field("", max_length=500)
    condition: str | None = Field(None, max_length=60)
    photo_ids: list[int] = Field(default_factory=list, max_length=40)


class AssetNoteIn(CamelIn):
    note: str = Field("", max_length=500)


class SelfHandBackIn(CamelIn):
    """An employee asking to hand an asset back (S, 2026-12-11: say when, and why)."""

    on_date: date  # the day they want to hand it over
    reason: str = Field(min_length=1, max_length=60)
    condition: str = Field(min_length=1, max_length=60)
    note: str = Field("", max_length=400)
    photo_ids: list[int] = Field(default_factory=list, max_length=40)


class HandBackOptions(Camel):
    reasons: list[str]
    conditions: list[str]
    latest_days: int  # how far ahead the date may be
    damage_conditions: list[str] = []  # these need at least one damage photo
    damage_max: int = 0  # most damage photos at one hand-over


class PersonRef(Camel):
    id: int
    ref: str  # random code for page addresses (no counting numbers in the address)
    emp_no: str  # employee number, or the SPV code of a visit visa person
    name: str
    kind: Literal["employee", "visit_visa"] = "employee"  # S, 2026-12-16: visit visa people can hold assets


class AssetFileOut(Camel):
    id: int
    kind: str  # photo | document
    slot: str
    slot_label: str
    original_name: str
    content_type: str
    size_bytes: int
    url: str  # opens it (5 minutes)
    preview_url: str | None
    is_current: bool
    uploaded_by: str | None
    uploaded_at: datetime
    doc_number: str = ""
    start_date: date | None = None
    expiry_date: date | None = None
    note: str = ""


class AssetFileStartIn(CamelIn):
    kind: Literal["photo", "document"] = "photo"
    slot: str = Field(min_length=1, max_length=60)
    file_name: str = Field("", max_length=255)
    content_type: str = Field(min_length=1, max_length=100)
    size: int = Field(gt=0)
    preview_size: int | None = Field(None, gt=0)
    # a document tied to the asset's fields: the new number and dates (a renewal needs the new expiry date)
    doc_number: str = Field("", max_length=60)
    start_date: date | None = None
    expiry_date: date | None = None
    note: str = Field("", max_length=2000)
    # a document that already has a copy (S, 2026-12-14): "renew" = new copy with a later expiry date;
    # "replace" = update: a corrected copy, the dates may stay or be corrected
    mode: Literal["renew", "replace"] = "renew"


class AssetFileDetailsIn(CamelIn):
    """Corrects the details of the current copy of a document without a new file (S, 2026-12-14)."""

    doc_number: str | None = Field(None, max_length=60)
    start_date: date | None = None
    expiry_date: date | None = None
    note: str | None = Field(None, max_length=2000)


class AssetFileStartOut(Camel):
    file: AssetFileOut
    upload: "UploadTargetOut"
    preview_upload: "UploadTargetOut | None"


class AssetDocSlotOut(Camel):
    key: str
    label: str
    current: AssetFileOut | None
    older: list[AssetFileOut]
    # what a renewal asks for, with the values on the asset now ("" / None when the category has no such field)
    number_label: str = ""
    number: str = ""
    start_label: str = ""
    start: date | None = None
    expiry_label: str = ""
    expiry: date | None = None
    can_renew: bool = False


class AssetMoveOut(Camel):
    id: int
    asset_id: int | None
    asset_ref: str | None = None
    asset_code: str
    asset_name: str
    category_id: int
    category_name: str
    kind: str
    status: str
    from_employee: PersonRef | None
    to_employee: PersonRef | None
    division: str = ""  # of the person, for the Approvals page; "PLASTIC to SIGN" when a transfer changes it
    on_date: date
    quantity: int
    note: str
    requested_by: str | None
    requested_at: datetime
    decided_by: str | None
    decided_at: datetime | None
    decision_note: str
    outcome: str = ""  # pending | approved | rejected | withdrawn (withdrawn is stored as rejected + note)
    can_decide: bool = False  # the signed-in person approves this request
    photos: list["AssetFileOut"] = []  # taken at this hand-over (S, 2026-12-12)
    condition: str | None = None


class ApproverOption(Camel):
    id: int
    name: str
    # S, 2026-12-23: a role limited to some asset types ("Asset types this role works with") can approve only those
    # categories; None = every type
    asset_category_ids: list[int] | None = None


class AssetFieldValue(Camel):
    key: str
    label: str
    type: str  # text | number | date
    value: Any


class SelfAssetOut(Camel):
    """One asset the employee has, with its fields labelled and the movements that involve this employee."""

    asset: "AssetOut"
    fields: list[AssetFieldValue]
    history: list[AssetMoveOut]
    photo_slots: list[dict[str, Any]] = []  # photos to take when handing it back
    extra_photos: int = 0


class AssetOut(Camel):
    id: int
    ref: str  # random code for page addresses (no counting numbers in the address)
    category_id: int
    category_name: str
    category_code: str = ""  # for the page address ?category=LAP
    code: str
    name: str
    details: dict[str, Any]
    status: str
    employee: PersonRef | None
    holder_name: str
    assigned_on: date | None
    notes: str
    pending: AssetMoveOut | None = None
    updated_at: datetime


# ---------------------------------------------------------------- accommodation (S, 2026-12-11)
AccommodationKind = Literal["company", "outside"]


class AccommodationIn(CamelIn):
    kind: AccommodationKind
    name: str = Field(min_length=1, max_length=120)
    building: str = Field("", max_length=120)
    flat_no: str = Field("", max_length=40)
    street: str = Field("", max_length=120)
    area: str = Field("", max_length=120)
    city: str = Field("", max_length=60)
    map_link: str = Field("", max_length=500)
    contact_no: str = Field("", max_length=60)
    contract_no: str = Field("", max_length=60)
    tenancy_start: date | None = None
    tenancy_end: date | None = None
    notes: str = Field("", max_length=2000)
    beds: int | None = Field(None, ge=1, le=200)  # a place kept without rooms (outside flat)
    landlord: str = Field("", max_length=200)
    in_charge: str = Field("", max_length=120)
    in_charge_phone: str = Field("", max_length=40)


class AccommodationPatch(CamelIn):
    name: str | None = Field(None, min_length=1, max_length=120)
    building: str | None = Field(None, max_length=120)
    flat_no: str | None = Field(None, max_length=40)
    street: str | None = Field(None, max_length=120)
    area: str | None = Field(None, max_length=120)
    city: str | None = Field(None, max_length=60)
    map_link: str | None = Field(None, max_length=500)
    contact_no: str | None = Field(None, max_length=60)
    contract_no: str | None = Field(None, max_length=60)
    tenancy_start: date | None = None
    tenancy_end: date | None = None
    notes: str | None = Field(None, max_length=2000)
    beds: int | None = Field(None, ge=1, le=200)
    landlord: str | None = Field(None, max_length=200)
    in_charge: str | None = Field(None, max_length=120)
    in_charge_phone: str | None = Field(None, max_length=40)


class RoomIn(CamelIn):
    room_no: str = Field(min_length=1, max_length=30)
    beds: int | None = Field(None, ge=1, le=50)
    in_charge: str = Field("", max_length=120)
    in_charge_phone: str = Field("", max_length=40)
    label: str = Field("", max_length=40)
    notes: str = Field("", max_length=300)
    count_beds: bool = True


class RoomPatch(CamelIn):
    room_no: str | None = Field(None, min_length=1, max_length=30)
    beds: int | None = Field(None, ge=1, le=50)
    in_charge: str | None = Field(None, max_length=120)
    in_charge_phone: str | None = Field(None, max_length=40)
    label: str | None = Field(None, max_length=40)
    notes: str | None = Field(None, max_length=300)
    count_beds: bool | None = None


class RoomOut(Camel):
    id: int
    room_no: str
    beds: int | None
    occupants: int
    in_charge: str = ""
    in_charge_phone: str = ""
    label: str = ""  # Kitchen, Guest room (S, 2026-12-16)
    notes: str = ""
    count_beds: bool = True  # False: a GAMA room, its beds are not counted


class OccupantOut(Camel):
    """Someone living in an accommodation: an employee, a visit visa person (SPV code) or someone not in the
    app, kept by name (kind "other": no page to open, emp_no empty)."""

    kind: Literal["employee", "visit_visa", "other"] = "employee"
    id: int
    ref: str  # random code for page addresses (no counting numbers in the address); empty for "other"
    emp_no: str
    name: str
    room_id: int | None
    room_no: str
    note: str = ""


class RemoveOccupantIn(CamelIn):
    """Take someone out of a place (S, 2026-12-16). A name not in the app is deleted."""

    kind: Literal["employee", "visit_visa", "other"]
    id: int


class PlaceOccupantIn(CamelIn):
    """Put someone in a place and room (S, 2026-12-15: "+" on a room, and dragging a name to another room)."""

    kind: Literal["employee", "visit_visa", "other"]
    id: int
    room_id: int | None = None


class OtherOccupantIn(CamelIn):
    name: str = Field(min_length=1, max_length=120)
    room_id: int | None = None
    note: str = Field("", max_length=200)


class TenancyFileOut(Camel):
    id: int
    is_current: bool
    contract_no: str
    tenancy_start: date | None
    tenancy_end: date
    original_name: str
    content_type: str
    size_bytes: int
    url: str  # opens it (5 minutes)
    preview_url: str | None
    uploaded_by: str | None
    uploaded_at: datetime


class TenancyStartIn(CamelIn):
    file_name: str = Field("", max_length=255)
    content_type: str = Field(min_length=1, max_length=100)
    size: int = Field(gt=0)
    preview_size: int | None = Field(None, gt=0)
    contract_no: str = Field("", max_length=60)
    tenancy_start: date | None = None
    tenancy_end: date


class TenancyStartOut(Camel):
    file: TenancyFileOut
    upload: "UploadTargetOut"
    preview_upload: "UploadTargetOut | None"


class AccommodationOut(Camel):
    id: int
    kind: AccommodationKind
    name: str
    building: str
    flat_no: str
    street: str
    area: str
    city: str
    address: str  # the address fields joined, for showing
    map_link: str
    contact_no: str
    contract_no: str
    tenancy_start: date | None
    tenancy_end: date | None
    tenancy_days_left: int | None  # worked out on the server
    tenancy_level: Literal["none", "expired", "soon", "ok"]
    notes: str
    landlord: str
    in_charge: str
    in_charge_phone: str
    rooms: list[RoomOut]
    beds: int | None  # all rooms' beds (None while any room's beds are not given), or the place's own beds
    place_beds: int | None  # beds kept on the place itself (a place without rooms)
    occupants: list[OccupantOut]  # employees, visit visa people and others, all counted
    hidden_occupants: int = 0  # S, 2026-12-23: people of divisions this login does not see (counted, not named)
    contract: TenancyFileOut | None = None  # the current tenancy contract (outside accommodation)
    older_contracts: list[TenancyFileOut] = []
    closed_on: date | None = None  # S, 2026-12-15: closed places are history; nobody lives there
    closed_note: str = ""
    moved_to_id: int | None = None
    moved_to_name: str = ""


class AccommodationCloseIn(CamelIn):
    """Close a place: everyone living there moves to another open place (and room, if given)."""

    move_to_id: int | None = None
    move_to_room_id: int | None = None
    closed_on: date | None = None  # default today
    note: str = Field("", max_length=500)


class AccommodationOptions(Camel):
    cities: list[str]  # the emirates, in the order the page shows them


class AccommodationBrief(Camel):
    """Where one employee lives, for the employee page and the employee's own page."""

    id: int
    kind: AccommodationKind
    name: str
    room_id: int | None
    room_no: str
    address: str
    map_link: str
    contact_no: str
    tenancy_start: date | None = None
    tenancy_end: date | None
    tenancy_days_left: int | None
    tenancy_level: Literal["none", "expired", "soon", "ok"]
    contract: TenancyFileOut | None = None


EmployeeOut.model_rebuild()
UserOut.model_rebuild()
SelfOverview.model_rebuild()
SelfAssetOut.model_rebuild()
VisitVisaOut.model_rebuild()
CancelVisitOut.model_rebuild()


# ---------------------------------------------------------------- uploaded documents (S, 2026-12-12)
FileOwnerKind = Literal["employee", "visit_visa"]


class FileTypeIn(CamelIn):
    code: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9-]+$")
    name: str = Field(min_length=1, max_length=80)
    for_employee: bool = True
    for_visit_visa: bool = False
    required: bool = False
    multiple: bool = False
    has_number: bool = False
    has_expiry: bool = False
    is_private: bool = False
    linked_doc: DocTypeIn | None = None
    sort_order: int = 0
    is_active: bool = True


class FileTypePatch(CamelIn):
    code: str | None = Field(None, min_length=1, max_length=20, pattern=r"^[A-Za-z0-9-]+$")
    name: str | None = Field(None, min_length=1, max_length=80)
    for_employee: bool | None = None
    for_visit_visa: bool | None = None
    required: bool | None = None
    multiple: bool | None = None
    has_number: bool | None = None
    has_expiry: bool | None = None
    is_private: bool | None = None
    linked_doc: DocTypeIn | Literal[""] | None = None  # "" = not linked
    sort_order: int | None = None
    is_active: bool | None = None


class FileTypeOut(Camel):
    id: int
    code: str
    name: str
    for_employee: bool
    for_visit_visa: bool
    required: bool
    multiple: bool
    has_number: bool
    has_expiry: bool
    is_private: bool
    linked_doc: str | None
    sort_order: int
    is_active: bool


class NamingPair(Camel):
    with_expiry: str
    without_expiry: str


class FileNamingOut(Camel):
    patterns: NamingPair
    defaults: NamingPair
    tokens: dict[str, str]
    examples: NamingPair


class FileNamingIn(CamelIn):
    with_expiry: str = Field(min_length=1, max_length=200)
    without_expiry: str = Field(min_length=1, max_length=200)


class FileStartIn(CamelIn):
    file_type_id: int
    file_name: str = Field("", max_length=255)
    content_type: str = Field(min_length=1, max_length=100)
    size: int = Field(gt=0)
    preview_size: int | None = Field(None, gt=0)  # a photo's small preview, made in the browser
    doc_number: str = Field("", max_length=50)
    issue_date: date | None = None
    expiry_date: date | None = None
    note: str = Field("", max_length=1000)
    replaces_id: int | None = None  # a type with several files: the file this one replaces
    # new = the first copy; renewal = new dates (and maybe a new number); correction = the file there was wrong
    reason: Literal["new", "renewal", "correction"] = "new"
    renewed_on: date | None = None  # renewal only; today when not given


class UploadTargetOut(Camel):
    url: str
    method: str
    headers: dict[str, str]


class StoredFileOut(Camel):
    id: int
    file_type_id: int
    type_code: str
    type_name: str
    display_name: str
    original_name: str
    content_type: str
    size_bytes: int
    version: int
    is_current: bool
    doc_number: str
    issue_date: date | None
    expiry_date: date | None
    expiry_level: str | None  # expired | soon | ok, None without an expiry
    note: str
    reason: str
    renewed_on: date | None
    replaced_on: date | None  # an older file: the day the newer one came
    replaced_how: str | None  # renewal | correction
    has_preview: bool
    preview_url: str | None  # a 5-minute link to the small preview, so a folder shows pictures without more calls
    status: str
    uploaded_on: date
    uploaded_by_name: str
    can_remove: bool


class FileStartOut(Camel):
    file: StoredFileOut
    upload: UploadTargetOut
    preview_upload: UploadTargetOut | None


class FileRemoveIn(CamelIn):
    note: str = Field("", max_length=500)


class FileLinkOut(Camel):
    url: str
    file_name: str


class FolderTypeOut(Camel):
    type: FileTypeOut
    files: list[StoredFileOut]  # current files
    older: list[StoredFileOut]  # older versions, newest first
    missing: bool
    hidden: bool  # a private type this login may not open (count only)


class FolderOut(Camel):
    kind: FileOwnerKind
    id: int
    ref: str  # random code for page addresses (no counting numbers in the address)
    code: str
    name: str
    subtitle: str
    number_needed: bool = False  # E-Visa: a document with a number is uploaded with it
    can_upload: bool
    uploaded: int
    required: int
    missing: list[str]
    types: list[FolderTypeOut]


class FolderSummaryOut(Camel):
    kind: FileOwnerKind
    id: int
    ref: str  # random code for page addresses (no counting numbers in the address)
    code: str
    name: str
    subtitle: str
    status: str
    files: int
    uploaded: int
    required: int
    missing: list[str]
    expiring: int


# ---------------------------------------------------------------- salary increments (S, 2026-12-14)
class IncrementFileOut(Camel):
    id: int
    position: int
    original_name: str
    content_type: str
    size_bytes: int
    url: str  # opens it (5 minutes)
    preview_url: str | None


class IncrementOut(Camel):
    id: int
    increment_date: date
    note: str
    files: list[IncrementFileOut]
    recorded_by: str | None
    recorded_at: datetime


class IncrementFileIn(CamelIn):
    file_name: str = Field("", max_length=255)
    content_type: str = Field(min_length=1, max_length=100)
    size: int = Field(gt=0)
    preview_size: int | None = Field(None, gt=0)


class IncrementIn(CamelIn):
    increment_date: date
    note: str = Field("", max_length=1000)
    files: list[IncrementFileIn] = Field(min_length=1, max_length=3)


class IncrementUploadOut(Camel):
    position: int
    upload: "UploadTargetOut"
    preview_upload: "UploadTargetOut | None"


class IncrementStartOut(Camel):
    increment_id: int
    uploads: list[IncrementUploadOut]


class IncrementList(Camel):
    increments: list[IncrementOut]
    can_manage: bool
    max_files: int


# ---------------------------------------------------------------- trade licenses (S, 2026-12-14)
LicenseKind = Literal["license", "card"]


class LicenseExtraOut(Camel):
    id: int
    original_name: str
    content_type: str
    size_bytes: int
    url: str  # opens it (5 minutes)
    preview_url: str | None
    uploaded_by: str | None
    uploaded_at: datetime


class LicenseFileOut(Camel):
    id: int
    is_current: bool
    expiry_date: date | None
    note: str  # entered with the upload or renewal
    original_name: str
    content_type: str
    size_bytes: int
    url: str  # opens it (5 minutes)
    preview_url: str | None
    uploaded_by: str | None
    uploaded_at: datetime
    extras: list[LicenseExtraOut]  # up to 3 more documents kept with this copy
    extras_left: int  # how many more can be added (0 for an older copy)


class LicenseDocumentOut(Camel):
    id: int
    name: str
    expiry_date: date | None
    days_left: int | None
    level: str  # none | expired | soon | ok
    note: str
    position: int
    missing: bool  # no copy uploaded yet: every document needs one (S, 2026-12-14)
    current: LicenseFileOut | None
    older: list[LicenseFileOut]


class LicenseOut(Camel):
    id: int
    ref: str
    name: str
    kind: LicenseKind
    holder: str
    note: str
    position: int
    documents: list[LicenseDocumentOut]
    attention: int  # documents expired or expiring within the warning days


class LicenseList(Camel):
    licenses: list[LicenseOut]
    can_manage: bool
    warn_days: int
    attention: int
    missing: int  # documents with no copy uploaded yet
    max_extras: int


class LicenseIn(CamelIn):
    name: str = Field(min_length=1, max_length=150)
    kind: LicenseKind = "license"
    holder: str = Field("", max_length=150)
    note: str = Field("", max_length=2000)


class LicensePatch(CamelIn):
    name: str | None = Field(None, min_length=1, max_length=150)
    holder: str | None = Field(None, max_length=150)
    note: str | None = Field(None, max_length=2000)
    position: int | None = None


class LicenseDocumentIn(CamelIn):
    name: str = Field(min_length=1, max_length=150)
    expiry_date: date | None = None
    note: str = Field("", max_length=2000)


class LicenseDocumentPatch(CamelIn):
    name: str | None = Field(None, min_length=1, max_length=150)
    expiry_date: date | None = None
    note: str | None = Field(None, max_length=2000)
    position: int | None = None


class LicenseFileStartIn(CamelIn):
    file_name: str = Field("", max_length=255)
    content_type: str = Field(min_length=1, max_length=100)
    size: int = Field(gt=0)
    preview_size: int | None = Field(None, gt=0)
    expiry_date: date | None = None
    note: str = Field("", max_length=2000)


class LicenseExtraStartIn(CamelIn):
    file_name: str = Field("", max_length=255)
    content_type: str = Field(min_length=1, max_length=100)
    size: int = Field(gt=0)
    preview_size: int | None = Field(None, gt=0)


class LicenseExtraStartOut(Camel):
    id: int
    upload: "UploadTargetOut"
    preview_upload: "UploadTargetOut | None"


class LicenseFileStartOut(Camel):
    file: LicenseFileOut
    upload: "UploadTargetOut"
    preview_upload: "UploadTargetOut | None"


# ---------------------------------------------------------------- fill-in sheets (S, 2026-12-16)
class SheetColumn(Camel):
    key: str
    label: str
    kind: Literal["text", "date", "number", "choice"] = "text"
    choices: list[str] = []
    read_only: bool = False  # shown for reference, never read back
    required: bool = False  # needed on a new row
    hint: str = ""


class SheetRow(Camel):
    key: str
    values: dict[str, str]
    missing: list[str] = []  # columns that should be filled
    locked: list[str] = []  # filled cells the sheet can't change (a renewal needs the new copy in the app)


class SheetOut(Camel):
    title: str
    file_name: str
    key_column: str
    allow_new: bool
    columns: list[SheetColumn]
    rows: list[SheetRow]
    rules: list[str]


class SheetLineIn(CamelIn):
    line: int = Field(ge=1)
    values: dict[str, str | None]


class SheetIn(CamelIn):
    rows: list[SheetLineIn] = Field(max_length=5000)


class SheetChange(Camel):
    column: str
    label: str
    old: str
    new: str


class SheetResultRow(Camel):
    line: int
    key: str
    name: str
    action: Literal["update", "new", "error"]
    changes: list[SheetChange] = []
    errors: list[str] = []


class SheetCheckOut(Camel):
    applied: bool
    updated: int
    added: int
    unchanged: int
    errors: int
    rows: list[SheetResultRow]


class CountryOption(Camel):
    code: str
    label: str
    id_card: str  # the national ID card's name there (kept in the Emirates ID slot)
    uae_papers: bool  # residence visa, labour card, visa file number and person code apply


class EmployeeOptions(Camel):
    countries: list[CountryOption]
