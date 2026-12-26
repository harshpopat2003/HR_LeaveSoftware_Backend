"""Turns database rows into response bodies."""

from datetime import date
from typing import TYPE_CHECKING

from app import schemas as S
from app.clock import local_date, today
from app.models import (
    AirTicket,
    Company,
    DocumentRenewal,
    Employee,
    EmployeeDocument,
    LeaveApproval,
    LeaveRequest,
    User,
    VisitVisa,
)
from app.rules import leave_rules as R
from app.services import accommodation, passports, salary_requests
from app.services.rules import RulesCache

if TYPE_CHECKING:
    from app.deps import Principal


def company_ref(c: Company) -> S.CompanyRef:
    return S.CompanyRef(id=c.id, code=c.code, name=c.name)


def document_out(d: EmployeeDocument, today: date, rules: R.RulesConfig) -> S.DocumentOut:
    left, level = R.document_status(d.doc_type, d.expiry_date, today, rules)
    return S.DocumentOut(
        doc_type=d.doc_type,
        label=R.DOC_LABEL[d.doc_type],
        doc_number=d.doc_number,
        expiry_date=d.expiry_date,
        days_left=left,
        level=level,
        level_label=R.DOC_LEVEL_LABEL[level],
    )


def document_row(d: EmployeeDocument, today: date, rules: RulesCache) -> S.DocumentRow:
    e = d.employee
    base = document_out(d, today, rules.get(e.company_id))
    return S.DocumentRow(
        employee_id=e.id,
        emp_no=e.emp_no,
        employee_name=e.full_name,
        company=company_ref(e.company),
        department=e.department.name,
        **base.model_dump(),
    )


def sees_private(p: "Principal | None") -> bool:
    """Religion, bank details and the employee detail form (address, emergency numbers, medical alerts,
    dependants) are personal data: only users who may edit employees (Admin and HR) see them."""
    return p is None or p.can("employees.edit")


def sees_increments(p: "Principal | None") -> bool:
    """S, 2026-12-23: the last increment date belongs to the increments, so it follows the same permission."""
    return p is None or p.can("increments.manage")


def employee_out(
    e: Employee, today: date, rules: RulesCache, private: bool = True, increments: bool = True
) -> S.EmployeeOut:
    r = rules.get(e.company_id)
    order: dict[str, int] = {t: i for i, t in enumerate(R.DOC_TYPES)}
    docs = sorted(e.documents, key=lambda d: order.get(d.doc_type, 9))
    return S.EmployeeOut(
        id=e.id,
        ref=e.ref,
        emp_no=e.emp_no,
        first_name=e.first_name,
        last_name=e.last_name,
        full_name=e.full_name,
        gender=e.gender,
        nationality=e.nationality,
        designation=e.designation,
        category=e.category,
        joining_date=e.joining_date,
        ticket_eligible=e.ticket_eligible,
        mobile=e.mobile,
        email=e.email,
        status=e.status,
        leaving_date=e.leaving_date,
        last_increment_date=e.last_increment_date if increments else None,
        legal_name=e.legal_name,
        date_of_birth=e.date_of_birth,
        visa_sponsor=e.visa_sponsor,
        division=e.division,
        visa_file_number=e.visa_file_number,
        person_code=e.person_code,
        insurance_category=e.insurance_category,
        insurance_number=e.insurance_number,
        insurance_issuer=e.insurance_issuer,
        leave_salary_eligible=e.leave_salary_eligible,
        accommodation=accommodation.brief(e, today),
        home_state=e.home_state,
        religion=e.religion if private else "",
        family=e.family,
        food_preference=e.food_preference,
        marital_status=e.marital_status,
        branch=e.branch,
        country=e.country,
        bank_mode=e.bank_mode if private else "",
        bank_name=e.bank_name if private else "",
        bank_iban=e.bank_iban if private else "",
        bank_address=e.bank_address if private else "",
        home_bank_account_no=e.home_bank_account_no if private else "",
        home_bank_holder=e.home_bank_holder if private else "",
        home_bank_name=e.home_bank_name if private else "",
        home_bank_branch=e.home_bank_branch if private else "",
        home_bank_code=e.home_bank_code if private else "",
        home_bank_currency=e.home_bank_currency if private else "",
        emergency_contact_1=e.emergency_contact_1 if private else "",
        emergency_contact_2=e.emergency_contact_2 if private else "",
        medical_alerts=e.medical_alerts if private else "",
        visa_type=e.visa_type if private else "",
        visa_issued_at=e.visa_issued_at if private else "",
        home_address=e.home_address if private else "",
        home_city_country=e.home_city_country if private else "",
        documents_submitted=e.documents_submitted if private else "",
        passport_collected=passports.with_company(e, today),
        dependants=[S.Dependant(**d) for d in e.dependants] if private else [],
        company=company_ref(e.company),
        department=S.DepartmentRef(id=e.department.id, name=e.department.name),
        service=R.service_text(e.joining_date, e.leaving_date or today),
        documents=[document_out(d, today, r) for d in docs],
    )


# Fields of the paper leave application form, stored on the leave as they are.
FORM_FIELDS = (
    "contact_home",
    "contact_alternate",
    "leave_salary_requested",
    "travel_from",
    "travel_to",
    "supervisor_name",
    "supervisor_designation",
    "alternate_employee_id",
    "alternate_visit_visa_id",
    "last_working_date",
    "rejoining_date",
    "liabilities_outstanding",
    "liabilities_note",
    "departure_date",
    "arrival_date",
    "passport_released_on",
    "passport_collected_on",
)


def leave_out(lv: LeaveRequest, my_steps: list[str] | None = None, my_parts: list[str] | None = None) -> S.LeaveOut:
    e = lv.employee
    return S.LeaveOut(
        id=lv.id,
        ref=lv.ref,
        employee_id=e.id,
        employee_ref=e.ref,
        emp_no=e.emp_no,
        employee_name=e.full_name,
        company=company_ref(e.company),
        department=e.department.name,
        leave_type=lv.leave_type.code,
        leave_type_name=lv.leave_type.name,
        start_date=lv.start_date,
        end_date=lv.end_date,
        days=_days(lv),
        **_taken(lv),
        status=lv.status,
        reason=lv.reason,
        decided_by=lv.decider.full_name if lv.decider else None,
        decided_at=lv.decided_at,
        decision_note=lv.decision_note,
        approvals=approval_steps(lv),
        my_steps=my_steps or [],
        my_parts=my_parts or [],
        ticket_provided=lv.ticket_provided,
        ticket_note=lv.ticket_note,
        **{k: getattr(lv, k) for k in FORM_FIELDS},
        leave_salary=salary_requests.brief(r) if (r := salary_requests.of_leave(lv)) else None,
        alternate_employee=f"{lv.alternate.emp_no} {lv.alternate.full_name}"
        if lv.alternate
        else f"{lv.alternate_visa.code} {lv.alternate_visa.full_name}"
        if lv.alternate_visa
        else "",
        created_at=lv.created_at,
    )


def own_leave_out(lv: LeaveRequest) -> S.LeaveOut:
    """An employee's own leave, without the notes that the approvers write for each other (S, 2026-12-26). The reason
    for a rejection stays in decision_note."""
    out = leave_out(lv)
    for step in out.approvals:
        step.note = ""
    if out.status == "approved":
        out.decision_note = ""
    return out


def approval_steps(lv: LeaveRequest) -> list[S.LeaveStepOut]:
    """Every head of department (when the employee has any), HR, Finance and Manager, in that order, with what each
    decided. A leave approved or rejected before the steps came in has none."""
    from sqlalchemy.orm import object_session

    from app.services import heads

    if not lv.approvals and lv.status != "pending":
        return []
    db = object_session(lv)

    def for_head(a: LeaveApproval | None, person: Employee | VisitVisa | None) -> str:
        """The head's name when another login approved in their place."""
        if a is None or a.decider is None or person is None:
            return ""
        own = a.decider.visit_visa_id if isinstance(person, VisitVisa) else a.decider.employee_id
        return "" if own == person.id else person.full_name

    def out(key: str, a: LeaveApproval | None, person: Employee | VisitVisa | None = None) -> S.LeaveStepOut:
        return S.LeaveStepOut(
            step=key,
            label=dict(R.APPROVAL_STEPS)[key],
            person=person.full_name if person else "",
            head_id=person.id if person else None,
            head_kind="visit_visa" if isinstance(person, VisitVisa) else "employee",
            status=a.status if a else "waiting",
            decided_by=a.decider.full_name if a and a.decider else None,
            decided_at=a.decided_at if a else None,
            note=a.note if a else "",
            sign_box=R.sign_box(key, lv.employee.division),
            signed_on=local_date(a.decided_at) if a and a.decider and a.decided_at else None,
            signed_for=for_head(a, person),
        )

    steps = [out("hod", a, a.head or a.visit_head) for a in lv.approvals if a.step == "hod"]
    steps += [out("hod", None, h) for h in (heads.waiting(db, lv) if db is not None else [])]
    steps.sort(key=lambda x: x.person)
    done = {a.step: a for a in lv.approvals}
    return steps + [out(k, done.get(k)) for k in R.STEP_KEYS if k != "hod"]


def leave_brief(lv: R.LeaveFacts | LeaveRequest, days: int | None = None) -> S.LeaveBrief:
    if isinstance(lv, LeaveRequest):
        return S.LeaveBrief(
            id=lv.id,
            leave_type=lv.leave_type.code,
            start_date=lv.start_date,
            end_date=lv.end_date,
            days=_days(lv),
            status=lv.status,
        )
    return S.LeaveBrief(
        id=lv.id or 0,
        leave_type=lv.type_code,
        start_date=lv.start,
        end_date=None if lv.open else lv.end,
        days=days or 0,
        status=lv.status,
    )


def _taken(lv: LeaveRequest) -> dict[str, object]:
    """When the employee was really away (S, 2026-12-12): HR's dates once they rejoined, else the requested dates.
    Team cover uses these: until the person is back, the requested "To"."""
    start, end = R.taken_dates(lv.start_date, lv.end_date, lv.last_working_date, lv.rejoining_date)
    return {"taken_from": start, "taken_to": end, "rejoined": lv.rejoining_date is not None}


def _days(lv: LeaveRequest) -> int:
    """Stored days, or for a leave with no return date yet, the days up to today."""
    if lv.end_date is not None:
        return lv.days
    return R.leave_days(lv.start_date, R.open_end(lv.start_date, today()))


def balance_out(b: R.Balance) -> S.BalanceOut:
    return S.BalanceOut(
        leave_type=b.type_code,
        entitled=b.entitled,
        used=b.used,
        pending=b.pending,
        adjusted=b.adjusted,
        remaining=b.remaining,
        period=b.period,
        period_start=b.period_start,
        period_end=b.period_end,
    )


def ticket_info_out(t: R.TicketInfo) -> S.TicketInfoOut:
    return S.TicketInfoOut(
        eligible=t.eligible,
        cycle_years=t.cycle_years,
        next_due=t.next_due,
        due_soon=t.due_soon,
        overdue=t.overdue,
        last_issued=t.last_issued,
        issued_count=t.issued_count,
    )


def ticket_out(t: AirTicket, users: dict[int, str], row: R.TicketHistoryRow | None = None) -> S.TicketOut:
    return S.TicketOut(
        id=t.id,
        employee_id=t.employee_id,
        issued_on=t.issued_on,
        destination=t.destination,
        note=t.note,
        issued_by=users.get(t.issued_by) if t.issued_by else None,
        scheduled=row.scheduled if row else None,
        early=row.early if row else False,
        months_early=row.months_early if row else 0,
    )


def renewal_out(r: DocumentRenewal, users: dict[int, str]) -> S.RenewalOut:
    e = r.document.employee
    return S.RenewalOut(
        id=r.id,
        employee_id=e.id,
        emp_no=e.emp_no,
        employee_name=e.full_name,
        doc_type=r.document.doc_type,
        old_number=r.old_number,
        new_number=r.new_number,
        old_expiry=r.old_expiry,
        new_expiry=r.new_expiry,
        renewed_on=r.renewed_on,
        renewed_by=users.get(r.renewed_by) if r.renewed_by else None,
        note=r.note,
    )


def user_out(u: User) -> S.UserOut:
    from sqlalchemy import select
    from sqlalchemy.orm import object_session

    from app.clock import now_utc
    from app.models import AssetCategory, AssetCategoryApprover
    from app.services import accounts, avatars

    db = object_session(u)
    cats = (
        list(
            db.scalars(
                select(AssetCategory.name)
                .join(AssetCategoryApprover, AssetCategoryApprover.category_id == AssetCategory.id)
                .where(AssetCategoryApprover.role_id == u.role_id)
                .order_by(AssetCategory.name)
            )
        )
        if db is not None
        else []
    )

    return S.UserOut(
        id=u.id,
        username=u.username,
        full_name=u.full_name,
        email=u.email,
        role=S.RoleRef(id=u.role.id, key=u.role.key, name=u.role.name),
        is_active=u.is_active,
        last_login_at=u.last_login_at,
        locked=bool(u.locked_until and u.locked_until > now_utc()),
        companies=[company_ref(c) for c in u.companies],
        all_companies=not u.companies,
        created_at=u.created_at,
        employee=S.PersonRef(id=u.employee.id, ref=u.employee.ref, emp_no=u.employee.emp_no, name=u.employee.full_name)
        if u.employee
        else None,
        visit_visa=S.PersonRef(
            id=u.visit_visa.id,
            ref=u.visit_visa.ref,
            emp_no=u.visit_visa.code,
            name=u.visit_visa.full_name,
            kind="visit_visa",
        )
        if u.visit_visa
        else None,
        leave_approval=u.leave_approval,
        leave_emails=u.leave_emails,
        asset_categories=cats,
        divisions=u.divisions,
        avatar_url=avatars.url(u),
        login_sent_at=u.login_sent_at,
        credentials_waiting=bool(u.initial_password),
        reset_link_sent_at=accounts.last_reset_sent(db, u.id) if db is not None else None,
        reset_link_again_at=accounts.next_reset_at(db, u.id) if db is not None else None,
        role_checked=u.role_checked,
        first_sign_in_due=u.must_change_password,
    )
