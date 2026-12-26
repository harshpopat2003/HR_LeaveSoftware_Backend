"""LEAVE, TICKET AND DOCUMENT RULES: the single place to change business rules.

This mirrors frontend/src/rules/leaveRules.ts. The functions are pure: they take plain values
and return plain values, so they are easy to test and never touch the database.
Values that HR can change live in RulesConfig and are saved in the rule_sets table.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DocType = Literal["passport", "emirates_id", "visit_visa", "residence_visa", "work_permit"]
DocLevel = Literal["expired", "urgent", "soon", "ok", "none"]
DOC_TYPES: tuple[DocType, ...] = ("passport", "emirates_id", "residence_visa", "work_permit", "visit_visa")
DOC_LABEL: dict[str, str] = {
    "passport": "Passport",
    "emirates_id": "Emirates ID",
    "residence_visa": "Residence visa",
    "work_permit": "Work permit",
    "visit_visa": "Visit visa",
}


# A = executives (SPE), B = workers (SPW), C = home staff (SPP). C has the same leave rules as B.
CATEGORY_LABEL = {"A": "Executives", "B": "Workers", "C": "Home Staff"}


class TicketCycle(BaseModel):
    A: int = Field(1, ge=1, le=5)
    B: int = Field(2, ge=1, le=5)
    C: int = Field(2, ge=1, le=5)

    def for_category(self, category: str) -> int:
        return int(getattr(self, category))


class TicketDefault(BaseModel):
    """Whether a new employee of each category starts as ticket-eligible (the form's default tick)."""

    A: bool = True
    B: bool = True
    C: bool = True


class RulesConfig(BaseModel):
    """Values on the Leave rules screen. Field names match the frontend (camelCase)."""

    model_config = ConfigDict(extra="forbid")

    categoryA_annualDaysPerYear: int = Field(30, ge=0, le=365)
    categoryA_prorateFirstYear: bool = True
    categoryB_daysPerCycle: int = Field(60, ge=0, le=730)
    categoryB_cycleYears: int = Field(2, ge=1, le=5)
    categoryB_grantMode: Literal["full", "accrue"] = "full"
    maxCarryForwardDays: int = Field(0, ge=0, le=365)
    emergencyDaysPerYear: int = Field(5, ge=0, le=365)
    otherDaysPerYear: int = Field(10, ge=0, le=365)
    ticketCycleYears: TicketCycle = TicketCycle()
    ticketByCategoryDefault: TicketDefault = TicketDefault()
    ticketDueWarningDays: int = Field(60, ge=0, le=365)
    # S, 2026-12-22: an employee applying from their own portal must ask for annual leave this many days ahead
    annualNoticeDays: int = Field(45, ge=0, le=365)
    passportWarnDays: int = Field(90, ge=0, le=730)
    emiratesIdWarnDays: int = Field(60, ge=0, le=730)
    visitVisaWarnDays: int = Field(30, ge=0, le=730)
    residenceVisaWarnDays: int = Field(60, ge=0, le=730)
    workPermitWarnDays: int = Field(60, ge=0, le=730)
    documentUrgentDays: int = Field(15, ge=0, le=365)
    countWeekends: bool = True


DEFAULT_RULES = RulesConfig()


# ---------------------------------------------------------------- plain inputs
@dataclass(frozen=True)
class EmpFacts:
    category: str  # 'A' or 'B'
    joining_date: date
    ticket_eligible: bool = False


@dataclass(frozen=True)
class LeaveFacts:
    type_code: str
    start: date
    end: date
    status: str  # pending / approved / rejected / cancelled
    id: int | None = None
    open: bool = False  # no return date yet; end is then today (or the start if later)


@dataclass(frozen=True)
class AdjustmentFacts:
    type_code: str
    days: float
    effective_date: date


# ---------------------------------------------------------------- dates
def add_years(d: date, n: int) -> date:
    """Same day n years later; 29 Feb becomes 28 Feb in a non-leap year."""
    try:
        return d.replace(year=d.year + n)
    except ValueError:
        return d.replace(year=d.year + n, day=28)


def open_end(start: date, today: date) -> date:
    """End used for a leave with no return date yet: counted up to today."""
    return max(start, today)


def leave_days(start: date, end: date, rules: RulesConfig = DEFAULT_RULES) -> int:
    """Inclusive day count: 1 Jan to 1 Jan is 1 day. The old Excel sheet left out the last day."""
    if end < start:
        return 0
    if rules.countWeekends:
        return (end - start).days + 1
    n, d = 0, start
    while d <= end:
        if d.weekday() not in (5, 6):  # UAE weekend: Saturday and Sunday
            n += 1
        d += timedelta(days=1)
    return n


def overlap_days(start: date, end: date, p_start: date, p_end: date, rules: RulesConfig) -> int:
    a, b = max(start, p_start), min(end, p_end)
    return 0 if b < a else leave_days(a, b, rules)


def months_between(a: date, b: date) -> int:
    m = (b.year - a.year) * 12 + b.month - a.month
    if b.day < a.day:
        m -= 1
    return max(0, m)


def service_text(joining: date, today: date) -> str:
    """'7 years 8 months' from the joining date."""
    m = months_between(joining, today)
    y, r = divmod(m, 12)
    parts = []
    if y:
        parts.append(f"{y} year{'s' if y > 1 else ''}")
    if r:
        parts.append(f"{r} month{'s' if r > 1 else ''}")
    return " ".join(parts) or "Less than a month"


# ---------------------------------------------------------------- entitlement periods
@dataclass(frozen=True)
class Period:
    start: date
    end: date
    label: str


def annual_period(emp: EmpFacts, today: date, rules: RulesConfig = DEFAULT_RULES) -> Period:
    if emp.category == "A":
        return Period(date(today.year, 1, 1), date(today.year, 12, 31), str(today.year))
    start = emp.joining_date
    while add_years(start, rules.categoryB_cycleYears) <= today:
        start = add_years(start, rules.categoryB_cycleYears)
    end = add_years(start, rules.categoryB_cycleYears) - timedelta(days=1)
    return Period(start, end, f"{start.isoformat()} to {end.isoformat()}")


def calendar_year(today: date) -> Period:
    return Period(date(today.year, 1, 1), date(today.year, 12, 31), str(today.year))


def annual_entitlement(emp: EmpFacts, period: Period, today: date, rules: RulesConfig = DEFAULT_RULES) -> int:
    if emp.category == "A":
        full = rules.categoryA_annualDaysPerYear
        if rules.categoryA_prorateFirstYear and emp.joining_date > period.start:
            months_left = 12 - (emp.joining_date.month - 1)  # joined in Nov -> 2 months
            return round(full * months_left / 12)
        return full
    full = rules.categoryB_daysPerCycle
    if rules.categoryB_grantMode == "full":
        return full
    total_months = rules.categoryB_cycleYears * 12
    months = min(total_months, (today.year - period.start.year) * 12 + today.month - period.start.month)
    return full * months // total_months


@dataclass(frozen=True)
class Balance:
    type_code: str
    entitled: float
    used: int
    pending: int
    adjusted: float
    remaining: float
    period: str
    period_start: date
    period_end: date


def balances(
    emp: EmpFacts,
    leaves: list[LeaveFacts],
    today: date,
    rules: RulesConfig = DEFAULT_RULES,
    adjustments: list[AdjustmentFacts] | None = None,
) -> list[Balance]:
    """Balance per leave type. remaining = entitled + adjustments - approved days (pending is shown apart)."""
    adjustments = adjustments or []
    ap = annual_period(emp, today, rules)
    yp = calendar_year(today)

    def make(code: str, entitled: float, p: Period) -> Balance:
        used = sum(
            overlap_days(lv.start, lv.end, p.start, p.end, rules)
            for lv in leaves
            if lv.type_code == code and lv.status == "approved"
        )
        pending = sum(
            overlap_days(lv.start, lv.end, p.start, p.end, rules)
            for lv in leaves
            if lv.type_code == code and lv.status == "pending"
        )
        adjusted = sum(a.days for a in adjustments if a.type_code == code and p.start <= a.effective_date <= p.end)
        return Balance(code, entitled, used, pending, adjusted, entitled + adjusted - used, p.label, p.start, p.end)

    return [
        make("annual", annual_entitlement(emp, ap, today, rules), ap),
        make("emergency", rules.emergencyDaysPerYear, yp),
        make("sick", 0, yp),
        make("maternity", 0, yp),
        make("other", rules.otherDaysPerYear, yp),
    ]


def entitlement_for(code: str, rules: RulesConfig) -> int | None:
    """Non-annual types have no limit any more (S, 2026-12-08): emergency and other leave only count days taken."""
    return None


# ---------------------------------------------------------------- leave validation
@dataclass
class Validation:
    ok: bool
    errors: list[str]
    warnings: list[str]
    days: int


# S, 2026-12-25: while a leave waits for approval, no other leave can be asked for or recorded, except these two:
# nobody can plan them
WHILE_WAITING = ("sick", "emergency")


def _span(start: date, end: date) -> str:
    return f"{start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')}"


def waiting_error(leaves: list[LeaveFacts]) -> str | None:
    """Says which leave still waits for approval, if there is one."""
    lv = min((x for x in leaves if x.status == "pending"), key=lambda x: x.start, default=None)
    if lv is None:
        return None
    dates = f"from {lv.start.strftime('%d %b %Y')}" if lv.open else _span(lv.start, lv.end)
    return (
        f"Another leave is still waiting for approval: {lv.type_code.replace('_', ' ')} leave, {dates}. A new leave "
        "can be added after it is approved, rejected or cancelled. Only sick and emergency leave can be added now."
    )


def annual_shortage(
    emp: EmpFacts,
    start: date,
    end: date,
    live: list[LeaveFacts],
    rules: RulesConfig = DEFAULT_RULES,
    adjustments: list[AdjustmentFacts] | None = None,
) -> tuple[int, float, str] | None:
    """The first period in which the annual leave needs more days than are left: (days needed, days left, period).
    A leave over the end of a period takes its days from both, as the balance does."""
    day = start
    while day <= end:
        b = next(x for x in balances(emp, live, day, rules, adjustments) if x.type_code == "annual")
        need, left = overlap_days(start, end, b.period_start, b.period_end, rules), b.remaining - b.pending
        if need > left:
            whole_year = (b.period_start.month, b.period_start.day, b.period_end.month) == (1, 1, 12)
            one_year = whole_year and b.period_start.year == b.period_end.year
            return need, left, b.period if one_year else _span(b.period_start, b.period_end)
        day = b.period_end + timedelta(days=1)
    return None


def validate_leave(
    emp: EmpFacts,
    type_code: str,
    start: date,
    end: date,
    others: list[LeaveFacts],
    rules: RulesConfig = DEFAULT_RULES,
    adjustments: list[AdjustmentFacts] | None = None,
    exclude_id: int | None = None,
    *,
    one_at_a_time: bool = False,
    within_balance: bool = False,
) -> Validation:
    """Checks run before a leave is saved. Errors block saving; warnings are shown but allowed.
    one_at_a_time: refused while another leave waits for approval. within_balance: annual leave without enough days
    left is refused (employees and heads of department); otherwise it is only a warning (HR)."""
    errors: list[str] = []
    warnings: list[str] = []
    if end < start:
        errors.append("The end date is before the start date.")
    if start < emp.joining_date:
        errors.append("The leave starts before the joining date.")
    days = leave_days(start, end, rules)
    if errors:
        return Validation(False, errors, warnings, days)
    live = [lv for lv in others if lv.id != exclude_id and lv.status in ("pending", "approved")]
    # a leave with no return date blocks every later day until the return date is added
    clash = next((lv for lv in live if not (end < lv.start or (start > lv.end and not lv.open))), None)
    waiting = waiting_error(live) if one_at_a_time and type_code not in WHILE_WAITING else None
    if waiting:
        errors.append(waiting)
    if clash and not (waiting and clash.status == "pending"):
        dates = f"{clash.start.strftime('%d %b %Y')}, not back yet" if clash.open else _span(clash.start, clash.end)
        errors.append(f"Overlaps another leave ({dates}).")
    # Only annual leave has a limit; emergency and other leave just count the days taken (S, 2026-12-08).
    short = annual_shortage(emp, start, end, live, rules, adjustments) if type_code == "annual" else None
    if short:
        need, left, period = short
        text = f"This leave needs {need} annual days, but only {max(left, 0):g} are left for {period}."
        if within_balance:
            errors.append(f"{text} Choose fewer days, or ask HR.")
        else:
            warnings.append(f"{text} It can be saved, but the balance will go negative.")
    return Validation(not errors, errors, warnings, days)


# ---------------------------------------------------------------- air tickets
@dataclass(frozen=True)
class TicketInfo:
    eligible: bool
    cycle_years: int
    next_due: date | None
    due_soon: bool
    overdue: bool
    last_issued: date | None
    issued_count: int


def ticket_cycles(emp: EmpFacts, issued: list[date], cycle: int) -> list[int]:
    """Which cycle each ticket (sorted by date) belongs to (S, 2026-12-14): cycles always count from the joining
    date (cycle k is due on joining + k x cycle years). A ticket belongs to the cycle whose due date is nearest,
    so an early or late ticket covers its own cycle and the next one stays on the joining-date schedule.
    Two tickets never share a cycle: when they would, the one that moves the shorter distance moves."""

    def due(k: int) -> date:
        return add_years(emp.joining_date, k * cycle)

    def gap(d: date, k: int) -> int:
        return abs((d - due(k)).days)

    dates = sorted(issued)
    out: list[int] = []
    for i, d in enumerate(dates):
        k = max(1, math.floor((d - emp.joining_date).days / (365.25 * cycle) + 0.5))
        if out and k <= out[-1]:
            prev = out[-1]
            floor_prev = out[-2] if len(out) > 1 else 0
            up = gap(d, prev + 1) - gap(d, k)  # this ticket takes the next cycle
            down = gap(dates[i - 1], prev - 1) - gap(dates[i - 1], prev) if prev - 1 > floor_prev else None
            if down is not None and down < up:
                out[-1], k = prev - 1, prev  # the earlier ticket covered the cycle before
            else:
                k = prev + 1
        out.append(k)
    return out


def ticket_info(emp: EmpFacts, issued: list[date], today: date, rules: RulesConfig = DEFAULT_RULES) -> TicketInfo:
    """Next ticket (S, 2026-12-14): always on the joining-date schedule (joining + k x cycle years). The next due
    is the cycle after the last ticket's cycle; with no ticket on record, the next anniversary of the cycle."""
    cycle = rules.ticketCycleYears.for_category(emp.category)
    last = max(issued) if issued else None
    if not emp.ticket_eligible:
        return TicketInfo(False, cycle, None, False, False, last, len(issued))
    if issued:
        due = add_years(emp.joining_date, (ticket_cycles(emp, issued, cycle)[-1] + 1) * cycle)
    else:
        k = 1
        due = add_years(emp.joining_date, cycle)
        while due < today:
            k += 1
            due = add_years(emp.joining_date, k * cycle)
    overdue = due < today
    due_soon = overdue or (due - today).days <= rules.ticketDueWarningDays
    return TicketInfo(True, cycle, due, due_soon, overdue, last, len(issued))


@dataclass(frozen=True)
class TicketHistoryRow:
    issued_on: date
    scheduled: date | None
    early: bool
    months_early: int


def ticket_history(emp: EmpFacts, issued: list[date], rules: RulesConfig = DEFAULT_RULES) -> list[TicketHistoryRow]:
    """Each issued ticket (newest first) with the due date of its cycle (from the joining date) and whether it
    was given early (a month or more before)."""
    cycle = rules.ticketCycleYears.for_category(emp.category)
    out: list[TicketHistoryRow] = []
    for d, k in zip(sorted(issued), ticket_cycles(emp, issued, cycle), strict=True):
        scheduled = add_years(emp.joining_date, k * cycle)
        months_early = round((scheduled - d).days / 30.44) if d < scheduled else 0
        out.append(TicketHistoryRow(d, scheduled, months_early >= 1, months_early))
    return list(reversed(out))


# ---------------------------------------------------------------- documents
DOC_LEVEL_LABEL = {
    "expired": "Expired",
    "urgent": "Expires very soon",
    "soon": "Renewal due",
    "ok": "Valid",
    "none": "Not recorded",
}


def warn_days(doc_type: str, rules: RulesConfig) -> int:
    return {
        "passport": rules.passportWarnDays,
        "emirates_id": rules.emiratesIdWarnDays,
        "residence_visa": rules.residenceVisaWarnDays,
        "work_permit": rules.workPermitWarnDays,
    }.get(doc_type, rules.visitVisaWarnDays)


def document_status(
    doc_type: str, expiry: date | None, today: date, rules: RulesConfig = DEFAULT_RULES
) -> tuple[int | None, DocLevel]:
    """(days left, level). Negative days = already expired."""
    if expiry is None:
        return None, "none"
    left = (expiry - today).days
    if left < 0:
        return left, "expired"
    if left <= rules.documentUrgentDays:
        return left, "urgent"
    if left <= warn_days(doc_type, rules):
        return left, "soon"
    return left, "ok"


def notice_error(code: str, start: date, today: date, rules: RulesConfig = DEFAULT_RULES) -> str | None:
    """S, 2026-12-22: annual leave applied for from the employee's own portal must start at least annualNoticeDays
    after today. HR's form and a head of department recording a team leave are not held to it (urgent cases)."""
    n = rules.annualNoticeDays
    if code != "annual" or n <= 0 or start >= today + timedelta(days=n):
        return None
    return (
        f"Annual leave must be applied for at least {n} days ahead. The earliest start date you can choose today is "
        f"{(today + timedelta(days=n)).strftime('%d %b %Y')}. For an urgent leave, ask HR."
    )


def next_leave_plan(category: str, end: date, rules: RulesConfig = DEFAULT_RULES) -> date:
    """End of an annual leave + the leave cycle, like the PLAN column of the HR sheet."""
    return add_years(end, 1 if category == "A" else rules.categoryB_cycleYears)


# ---------------------------------------------------------------- leave salary
# Staff who are paid regularly and get no leave salary (S, 2026-12-10): SPE001, SPE003 and all Emirati staff.
# Used only to fill employees.leave_salary_eligible for a new employee when nothing is given; after that the
# stored field decides, and HR can change it on the employee form.
NO_LEAVE_SALARY = ("SPE001", "SPE003")


def is_emirati(nationality: str, division: str) -> bool:
    """A local of the country they work in: Emirati in the UAE; Saudi nationals (division SAUDIS) in KSA too
    (S, 2026-12-17: the Saudi locals are kept like the Emirati staff)."""
    n = nationality.strip().upper()
    d = division.strip().upper()
    return n.startswith(("EMIRATI", "UAE", "SAUDI")) or d in ("EMIRATI", "SAUDIS")


def leave_salary_by_default(emp_no: str, nationality: str, division: str) -> bool:
    return emp_no.strip().upper() not in NO_LEAVE_SALARY and not is_emirati(nationality, division)


# ---------------------------------------------------------------- countries (S, 2026-12-17)
# The country an employee works in. UAE is the main company; KSA and Qatar staff come from their own master list.
COUNTRIES = {"UAE": "UAE", "KSA": "Saudi Arabia", "QATAR": "Qatar"}
HOME_COUNTRY = "UAE"
# the national ID card each country issues; kept in the 'emirates_id' document slot
ID_CARD = {"UAE": "Emirates ID", "KSA": "Iqama (KSA ID)", "QATAR": "Qatar ID"}


def uae_papers(country: str) -> bool:
    """UAE residence visa, work permit (labour card), visa file number and person code only apply in the UAE."""
    return (country or HOME_COUNTRY).upper() == HOME_COUNTRY


# ---------------------------------------------------------------- accommodation tenancy (S, 2026-12-11)
TENANCY_WARN_DAYS = 60  # an outside accommodation's tenancy contract shows "renew soon" this many days before it ends
# Where accommodation is (S, 2026-12-14: the page is divided by emirate)
EMIRATES = ("Abu Dhabi", "Dubai", "Sharjah", "Ajman", "Umm Al Quwain", "Ras Al Khaimah", "Fujairah")


def tenancy_status(end: date | None, today: date) -> tuple[int | None, str]:
    """Days left on a tenancy contract and its level: none (no end date), expired, soon or ok."""
    if end is None:
        return None, "none"
    left = (end - today).days
    return left, "expired" if left < 0 else "soon" if left <= TENANCY_WARN_DAYS else "ok"


LICENSE_WARN_DAYS = 60  # a trade license document shows "renew soon" this many days before it expires
LICENSE_KINDS = ("license", "card")  # card: a person's card kept with the licenses (customs card, PRO card)


def license_status(expiry: date | None, today: date) -> tuple[int | None, str]:
    """Days left on a trade license document and its level: none (no expiry date), expired, soon or ok."""
    if expiry is None:
        return None, "none"
    left = (expiry - today).days
    return left, "expired" if left < 0 else "soon" if left <= LICENSE_WARN_DAYS else "ok"


# Leave approval (S, 2026-12-11): each department approves a leave. Who approves is set per login on the Users
# page (users.leave_approval), apart from the role, which only says what a person can see and change. The System
# Administrator can give any of them.
# Order (S, 2026-12-12): the employee's head of department first (when they have one), then HR and Finance (either
# first), then the Manager at the end. An employee can have several heads of department, and every one of them has to
# approve (S, 2026-12-24). A head who is on leave on the day the leave is requested is not asked (marked "skipped");
# this is looked at on that day only.
APPROVAL_STEPS: tuple[tuple[str, str], ...] = (
    ("hod", "Head of department"),
    ("hr", "HR"),
    ("finance", "Finance"),
    ("manager", "Manager"),
)
STEP_KEYS = tuple(k for k, _ in APPROVAL_STEPS)
DEPARTMENT_STEPS = ("hr", "finance")
HOD_AWAY_NOTE = "Head of department on leave"


def sign_box(step: str, division: str) -> str:
    """The box of the printed leave form in which a step is signed (S, 2026-12-26). The Manager signs as the Deputy
    General Manager for PLASTIC and as the General Manager for every other division."""
    if step == "manager":
        return "dgm" if division.strip().upper() == "PLASTIC" else "gm"
    return {"hod": "department_head", "hr": "hr_manager", "finance": "finance"}[step]


def open_steps(decisions: dict[str, str], heads_waiting: bool) -> list[str]:
    """The steps that can be signed now, in order: the heads of department (while one still has to approve), then HR
    and Finance, then the Manager."""
    if "rejected" in decisions.values():
        return []
    if heads_waiting:
        return ["hod"]
    dept = [k for k in DEPARTMENT_STEPS if k not in decisions]
    if dept:
        return dept
    return [] if "manager" in decisions else ["manager"]


def approval_result(decisions: dict[str, str], heads_waiting: bool = False) -> str:
    """The leave's status from the steps decided so far: one rejection rejects; it is approved once every head of
    department who is asked, HR, Finance and the Manager have approved."""
    if "rejected" in decisions.values():
        return "rejected"
    if not heads_waiting and all(decisions.get(k) == "approved" for k in STEP_KEYS if k != "hod"):
        return "approved"
    return "pending"


def taken_dates(
    start: date, end: date | None, last_working: date | None, rejoining: date | None
) -> tuple[date, date | None]:
    """The days the employee was really away (S, 2026-12-12: HR's dates are the source of truth). Once HR enters
    the date of rejoining: from the day after the last working date (or the first requested day) to the day before
    rejoining. Until then the requested dates ("From" and "To")."""
    if rejoining is None:
        return start, end
    first = last_working + timedelta(days=1) if last_working else start
    return first, rejoining - timedelta(days=1)  # before `first` (0 days) if they rejoined on that day


# What each department fills in when it approves (S, 2026-12-11). HR: the dates around the leave, the company ticket
# and the passport (S, 2026-12-25: the passport is HR's, not Finance's); Finance: liabilities only.
STEP_FIELDS: dict[str, tuple[str, ...]] = {
    "hod": (),
    "manager": (),
    "hr": (
        "last_working_date",
        "rejoining_date",
        "departure_date",
        "arrival_date",
        "ticket_provided",
        "ticket_note",
        "passport_released_on",
        "passport_collected_on",
    ),
    "finance": ("liabilities_outstanding", "liabilities_note"),
}
# Must be answered when the step approves. The rest may stay empty and be filled later (a reminder shows).
STEP_REQUIRED: dict[str, tuple[str, ...]] = {"hr": ("ticket_provided",), "finance": ("liabilities_outstanding",)}
# Must be filled on every leave form, by HR, a head of department or the employee (S, 2026-12-25).
FORM_REQUIRED_LABEL = {
    "leave_salary_requested": "Choose Yes or No for the leave salary request.",
    "supervisor_name": "Fill in the name of the manager or supervisor.",
}
STEP_REQUIRED_LABEL = {
    "ticket_provided": "Fill in the ticket for this leave first: company ticket or personal.",
    "liabilities_outstanding": "Answer first whether any liabilities are outstanding: yes or no.",
}


def form_missing(form: Mapping[str, Any]) -> dict[str, str]:
    """What is still empty of the fields every leave form needs: field -> what to do. Only fields in `form` count."""

    def empty(v: Any) -> bool:
        return v is None or (isinstance(v, str) and not v.strip())

    return {k: text for k, text in FORM_REQUIRED_LABEL.items() if k in form and empty(form[k])}


def back_from_leave(end: date | None, today: date) -> bool:
    """The employee should be back: the day after the leave's last day has come."""
    return end is not None and today > end


PASSPORT_COLLECTED = "Passport collected"


def follow_ups(
    step: str,
    end: date | None,
    rejoining: date | None,
    last_working: date | None,
    released: date | None,
    collected: date | None,
    start: date,
    today: date,
    passport_out: bool = False,
) -> list[str]:
    """What the department still has to fill on an approved leave. HR: date of rejoining and passport collected once
    the person should be back (and the last working date once the leave started). Finance: nothing. The passport is
    asked for when it was released on this leave, or when the employee is marked as having it (passport_out)."""
    out: list[str] = []
    if step == "hr":
        if last_working is None and today >= start:
            out.append("Last working date")
        if rejoining is None and back_from_leave(end, today):
            out.append("Date of rejoining")
        if (released is not None or passport_out) and collected is None and back_from_leave(end, today):
            out.append(PASSPORT_COLLECTED)
    return out
