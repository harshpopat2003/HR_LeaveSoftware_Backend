"""Leave requests: preview, create, edit, cancel, approve, reject; adjustments."""

from datetime import date
from decimal import Decimal
from typing import Any

from pydantic.alias_generators import to_camel
from sqlalchemy import Select, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import schemas as S
from app.clock import now_utc, today
from app.deps import Principal, Scope, ensure_person
from app.errors import conflict, forbidden, invalid, not_found
from app.models import (
    VISIT_ACTIVE,
    AirTicket,
    Employee,
    LeaveAdjustment,
    LeaveApproval,
    LeaveRequest,
    LeaveType,
    VisitVisa,
)
from app.rules import leave_rules as R
from app.services import audit, facts, heads, passports, salary_requests
from app.services.present import FORM_FIELDS
from app.services.rules import for_company


def leave_type(db: Session, code: str, *, active_only: bool = True) -> LeaveType:
    lt = db.scalar(select(LeaveType).where(LeaveType.code == code))
    if lt is None or (active_only and not lt.is_active):
        raise invalid(f"Unknown leave type '{code}'.", {"field": "leaveType"})
    return lt


def get(db: Session, p: Principal, leave_id: int) -> LeaveRequest:
    lv = db.get(LeaveRequest, leave_id)
    if lv is None:
        raise not_found("Leave")
    ensure_person(p, lv.employee, "Leave")
    return lv


def validate(
    db: Session,
    e: Employee,
    code: str,
    start: date,
    end: date | None,
    exclude_id: int | None = None,
    *,
    within_balance: bool = False,
) -> R.Validation:
    """An empty end means the employee is not back yet: checked as if the leave ran until today. exclude_id is the
    leave being changed. within_balance: see R.validate_leave (the employee's and the head of department's form)."""
    rules = for_company(db, e.company_id)
    b = facts.load(db, [e.id], tickets=False)[e.id]
    eff = end or R.open_end(start, today())
    # one leave waits at a time (S, 2026-12-25). Changing the dates of the waiting one is fine; turning a sick or
    # emergency leave into another type counts as a new one
    old = next((lv for lv in b.leaves if lv.id == exclude_id), None) if exclude_id is not None else None
    is_new = old is None or old.type_code in R.WHILE_WAITING
    v = R.validate_leave(
        facts.emp_facts(e), code, start, eff, b.leaves, rules, b.adjustments, exclude_id,
        one_at_a_time=is_new, within_balance=within_balance,
    )  # fmt: skip
    if end is None:
        later = next(
            (
                lv
                for lv in b.leaves
                if lv.id != exclude_id and lv.status in ("pending", "approved") and lv.start > start
            ),
            None,
        )
        if later is not None:
            v.errors.append(f"There is a later leave from {later.start.isoformat()}. Give a return date before it.")
            v.ok = False
    if e.leaving_date and eff > e.leaving_date and end is not None:
        v.errors.append("The leave ends after the employee's leaving date.")
        v.ok = False
    if e.status != "active":
        v.warnings.append(f"This employee is marked {e.status}.")
    return v


def _flush_or_overlap(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        name = getattr(getattr(exc.orig, "diag", None), "constraint_name", "")
        if name == "ex_leave_requests_no_overlap":
            raise conflict("This leave overlaps another pending or approved leave of the same employee.") from exc
        raise


def _check_form(db: Session, e: Employee, f: dict[str, Any]) -> None:
    """The paper-form fields: the alternate staff must be another employee; dates in a sensible order."""
    alt = f.get("alternate_employee_id")
    if alt is not None:
        if alt == e.id:
            raise invalid("The alternate staff must be someone else.", {"field": "alternateEmployeeId"})
        if db.get(Employee, alt) is None:
            raise invalid("The alternate staff was not found.", {"field": "alternateEmployeeId"})
    alt_visa = f.get("alternate_visit_visa_id")  # S, 2026-12-22: a visit visa person can cover too
    if alt_visa is not None:
        if alt is not None:
            raise invalid("Choose one alternate staff.", {"field": "alternateEmployeeId"})
        v = db.get(VisitVisa, alt_visa)
        if v is None or v.stage not in VISIT_ACTIVE:
            raise invalid("The alternate staff must be on the visit visa list.", {"field": "alternateEmployeeId"})
    dep, arr = f.get("departure_date"), f.get("arrival_date")
    if dep and arr and arr < dep:
        raise invalid("The date of arrival is before the date of departure.", {"field": "arrivalDate"})
    rel, col = f.get("passport_released_on"), f.get("passport_collected_on")
    if rel and col and col < rel:
        raise invalid("The passport is collected before it was released.", {"field": "passportCollectedOn"})


def check_required(form: dict[str, Any], e: Employee) -> None:
    """The fields that must be filled on every leave form (R.FORM_REQUIRED_LABEL). Someone who gets no leave salary is
    not asked about it."""
    missing = R.form_missing(
        {k: v for k, v in form.items() if k != "leave_salary_requested" or e.leave_salary_eligible}
    )
    if missing:
        raise invalid(" ".join(missing.values()), {"field": to_camel(next(iter(missing)))})


def create(
    db: Session, p: Principal, e: Employee, body: S.LeaveIn, *, within_balance: bool = False
) -> tuple[LeaveRequest, list[str]]:
    # one at a time per employee, so that two requests sent in the same second do not both pass the checks
    db.execute(select(Employee.id).where(Employee.id == e.id).with_for_update())
    _check_form(db, e, body.model_dump())
    lt = leave_type(db, body.leave_type)
    v = validate(db, e, lt.code, body.start_date, body.end_date, within_balance=within_balance)
    if not v.ok:
        raise invalid(" ".join(v.errors), {"errors": v.errors})
    lv = LeaveRequest(
        employee_id=e.id,
        leave_type_id=lt.id,
        start_date=body.start_date,
        end_date=body.end_date,
        days=v.days,
        status="pending",
        reason=body.reason,
        ticket_provided=body.ticket_provided,
        ticket_note=body.ticket_note,
        **{k: getattr(body, k) for k in FORM_FIELDS},
        requested_by=p.id,
        created_by=p.id,
        updated_by=p.id,
    )
    if not e.leave_salary_eligible:
        lv.leave_salary_requested = False
    db.add(lv)
    _flush_or_overlap(db)
    heads.pass_over_away(db, lv)
    sync_ticket(db, p, lv)
    passports.follow_leave(db, p, lv, (None, None))
    db.refresh(lv, ["salary_requests"])
    salary_requests.follow_leave(db, p, lv)
    audit.record(db, p.id, "create", "leave_request", lv.id, e.company_id, after=audit.snap(lv))
    return lv, v.warnings


STAND_IN = "leaves.stand_in"  # approve in the place of someone else (S, 2026-12-25)
TICKET_FIELDS = {"ticket_provided", "ticket_note"}
# Parts of the form filled while the leave runs or after it (contacts, finance, travel, passport): HR can
# change these and the ticket at any time, also on an approved leave. Dates and type stay locked.
LATER_FIELDS = TICKET_FIELDS | set(FORM_FIELDS)


def _apply_form(lv: LeaveRequest, changes: dict[str, Any]) -> None:
    for k in FORM_FIELDS:
        if k in changes:
            v = changes[k]
            setattr(lv, k, "" if v is None and isinstance(getattr(lv, k), str) else v)


def _passport_dates(lv: LeaveRequest) -> tuple[date | None, date | None]:
    return lv.passport_released_on, lv.passport_collected_on


def refresh_days(db: Session, lv: LeaveRequest) -> None:
    """Days taken (S, 2026-12-12): once HR enters the date of rejoining, the days between the last working date and
    the rejoining date; until then the requested days."""
    start, end = R.taken_dates(lv.start_date, lv.end_date, lv.last_working_date, lv.rejoining_date)
    if end is not None:
        lv.days = R.leave_days(start, end, for_company(db, lv.employee.company_id))


def sync_ticket(db: Session, p: Principal, lv: LeaveRequest) -> None:
    """Keeps the air ticket record in step with the leave: a ticket marked as given on a live leave of an
    eligible employee is recorded on the leave's first day (so the ticket cycle moves on); otherwise the
    ticket made for this leave is removed."""
    t = db.scalar(select(AirTicket).where(AirTicket.leave_id == lv.id))
    e = lv.employee
    want = lv.ticket_provided is True and lv.status in ("pending", "approved") and e.ticket_eligible
    if not want:
        if t is not None:
            audit.record(db, p.id, "delete", "air_ticket", t.id, e.company_id, before=audit.snap(t))
            db.delete(t)
            db.flush()
        return
    note = lv.ticket_note
    if t is None:  # a ticket already on record for that day belongs to this leave
        t = db.scalar(
            select(AirTicket).where(
                AirTicket.employee_id == e.id, AirTicket.issued_on == lv.start_date, AirTicket.leave_id.is_(None)
            )
        )
    if t is None:
        t = AirTicket(employee_id=e.id, issued_on=lv.start_date, note=note, issued_by=p.id, created_by=p.id)
        db.add(t)
    before = audit.snap(t) if t.id else None
    t.leave_id, t.issued_on, t.note, t.updated_by = lv.id, lv.start_date, note or t.note, p.id
    db.flush()
    audit.record(
        db, p.id, "update" if before else "create", "air_ticket", t.id, e.company_id, before=before, after=audit.snap(t)
    )


def update(db: Session, p: Principal, lv: LeaveRequest, body: S.LeavePatch) -> tuple[LeaveRequest, list[str]]:
    changes = body.model_dump(exclude_unset=True, exclude={"decision"})
    _check_form(db, lv.employee, {k: changes.get(k, getattr(lv, k)) for k in FORM_FIELDS})
    if lv.status == "approved" and changes and set(changes) <= LATER_FIELDS:
        # HR records the company ticket and the later parts of the form at any time, also after approval.
        before, passport, salary = audit.snap(lv), _passport_dates(lv), lv.leave_salary_requested
        _apply_form(lv, changes)
        refresh_days(db, lv)
        if "ticket_provided" in changes:
            lv.ticket_provided = changes["ticket_provided"]
        if "ticket_note" in changes:
            lv.ticket_note = changes["ticket_note"] or ""
        lv.updated_by = p.id
        db.flush()
        sync_ticket(db, p, lv)
        passports.follow_leave(db, p, lv, passport)
        salary_requests.follow_leave(db, p, lv, salary)
        audit.record(
            db, p.id, "update", "leave_request", lv.id, lv.employee.company_id, before=before, after=audit.snap(lv)
        )
        return lv, []
    adding_return = (
        lv.status == "approved" and lv.end_date is None and set(changes) <= {"end_date", "reason"} | LATER_FIELDS
    )
    if lv.status != "pending" and not adding_return:
        raise conflict(f"Only pending leaves can be edited. This leave is {lv.status}.")
    if adding_return and changes.get("end_date") is None and "end_date" in changes:
        raise invalid("Give the return date.", {"field": "end_date"})
    for k in ("leave_type", "start_date"):
        if k in changes and changes[k] is None:
            raise invalid(f"{k} cannot be empty.", {"field": k})
    if lv.status == "pending":
        check_required(
            changes, lv.employee
        )  # what the form sends must be filled; an approved leave from before stays as it is
    before, passport, salary = audit.snap(lv), _passport_dates(lv), lv.leave_salary_requested
    lt = leave_type(db, changes["leave_type"]) if "leave_type" in changes else lv.leave_type
    start = changes.get("start_date", lv.start_date)
    end = changes.get("end_date", lv.end_date)
    v = validate(db, lv.employee, lt.code, start, end, exclude_id=lv.id)
    if not v.ok:
        raise invalid(" ".join(v.errors), {"errors": v.errors})
    asked_again = lv.status == "pending" and (lt.id, start, end) != (lv.leave_type_id, lv.start_date, lv.end_date)
    if asked_again:
        lv.approvals.clear()  # new type or dates: everyone approves again
    lv.leave_type_id, lv.start_date, lv.end_date, lv.days = lt.id, start, end, v.days
    if "reason" in changes:
        lv.reason = changes["reason"] or ""
    if "ticket_provided" in changes:
        lv.ticket_provided = changes["ticket_provided"]
    if "ticket_note" in changes:
        lv.ticket_note = changes["ticket_note"] or ""
    _apply_form(lv, changes)
    refresh_days(db, lv)
    lv.updated_by = p.id
    _flush_or_overlap(db)
    db.refresh(lv)
    if asked_again:
        heads.pass_over_away(db, lv)
    sync_ticket(db, p, lv)
    passports.follow_leave(db, p, lv, passport)
    salary_requests.follow_leave(db, p, lv, salary)
    audit.record(
        db, p.id, "update", "leave_request", lv.id, lv.employee.company_id, before=before, after=audit.snap(lv)
    )
    return lv, v.warnings


def _decide(
    db: Session, p: Principal, lv: LeaveRequest, status: str, note: str, allowed_from: tuple[str, ...]
) -> LeaveRequest:
    if lv.status not in allowed_from:
        raise conflict(f"This leave is already {lv.status}.")
    before = audit.snap(lv)
    lv.status = status
    lv.decision_note = note
    lv.updated_by = p.id
    if status in ("approved", "rejected"):
        lv.decided_by = p.id
        lv.decided_at = now_utc()
    db.flush()
    db.refresh(lv)
    sync_ticket(db, p, lv)  # a rejected or cancelled leave gives back its ticket
    if status in ("rejected", "cancelled"):
        passports.leave_dropped(db, p, lv)
        salary_requests.follow_leave(db, p, lv)
    audit.record(
        db,
        p.id,
        {"approved": "approve", "rejected": "reject", "cancelled": "cancel"}[status],
        "leave_request",
        lv.id,
        lv.employee.company_id,
        before=before,
        after=audit.snap(lv),
    )
    return lv


def _decisions(lv: LeaveRequest) -> dict[str, str]:
    """One status per step; with several heads of department, a rejection by one of them counts."""
    out: dict[str, str] = {}
    for a in lv.approvals:
        if out.get(a.step) != "rejected":
            out[a.step] = a.status
    return out


def open_steps(db: Session, lv: LeaveRequest) -> list[str]:
    """Steps that can be signed now, in order (S, 2026-12-12): every head of department, then HR and Finance, then
    the Manager."""
    if lv.status != "pending":
        return []
    return R.open_steps(_decisions(lv), bool(heads.waiting(db, lv)))


def signable_steps(db: Session, p: Principal, lv: LeaveRequest) -> list[str]:
    """The approval steps this person can sign now (S, 2026-12-11): only the one set for them on the Users page,
    and only one step per leave; the head of department step only by a head of the employee who has not answered yet.
    The System Administrator can sign any open step."""
    can_open = open_steps(db, lv)
    if not can_open:
        return []
    if p.is_admin:
        return can_open
    if any(a.decided_by == p.id for a in lv.approvals) and not p.can(STAND_IN):
        return []  # the same person cannot approve for two departments, unless they may do it in someone's place
    me = heads.login_key(p.user)
    if me == heads.key(lv.employee):
        return []  # S, 2026-12-22: approvers sign in with their own employee code; nobody approves their own leave
    if "hod" in can_open:
        mine = p.can(heads.HEAD_PERMISSION) and me in {heads.key(h) for h in heads.waiting(db, lv)}
        return ["hod"] if mine else []
    st = p.leave_step
    return [st] if st and st in can_open else []


def in_place(db: Session, p: Principal, lv: LeaveRequest, step: str | None, head: heads.HeadKey | None = None) -> bool:
    """S, 2026-12-25: the HR manager may give an approval that waits for someone else, for example a head of department
    who went on leave after the request was made. In the usual order, one at a time, and never on their own leave."""
    if p.is_admin or not p.can(STAND_IN) or step not in open_steps(db, lv):
        return False
    me = heads.login_key(p.user)
    if me == heads.key(lv.employee):
        return False
    own = step in signable_steps(db, p, lv)
    return not own or (step == "hod" and head is not None and head != me)


def updatable_parts(p: Principal, lv: LeaveRequest) -> list[str]:
    """HR / Finance parts of an approved leave this person can still fill in (dates, ticket, passport). Like the
    approval: only their own department's part; the System Administrator fills any."""
    if lv.status != "approved":
        return []
    if p.is_admin:
        return ["hr", "finance"]
    return [p.leave_step] if p.leave_step in ("hr", "finance") else []


def _lock_pending(db: Session, lv: LeaveRequest) -> None:
    # one approval at a time: HR and Finance signing in the same second must each see the other's, so that the
    # leave moves on to the Manager
    db.execute(select(LeaveRequest.id).where(LeaveRequest.id == lv.id).with_for_update())
    db.refresh(lv, ["status", "approvals"])
    if lv.status != "pending":
        raise conflict(f"This leave is already {lv.status}.")


def _steps(db: Session, p: Principal, lv: LeaveRequest, step: str | None) -> list[str]:
    """The approval steps this login signs now: the one asked for, or every step it can sign."""
    labels = dict(R.APPROVAL_STEPS)
    if step is not None and step not in labels:
        raise invalid(f"Unknown approval step '{step}'.", {"field": "step"})
    can_sign = signable_steps(db, p, lv)
    if step is not None:
        now = open_steps(db, lv)
        me = heads.login_key(p.user)
        mine = step == "hod" and me is not None and me in {heads.approval_key(a) for a in lv.approvals}
        if (mine and not p.is_admin) or (step not in now and step in {a.step for a in lv.approvals}):
            raise conflict(f"The {labels[step]} approval is already given.")
        if step not in can_sign:
            if step not in now:
                raise conflict(f"The {labels[step]} approval comes later: {_waiting_for(db, lv)}.")
            raise forbidden(f"Only the person set to approve as {labels[step]} can give this approval.")
        return [step]
    if not can_sign:
        raise conflict("There is no approval for you to give on this leave.")
    return can_sign


def _fill_parts(
    db: Session, p: Principal, lv: LeaveRequest, steps: list[str], body: S.StepPartIn, *, require: bool
) -> None:
    """Saves the HR / Finance fields of the given steps. When approving, the required answers must be given."""
    given = body.model_dump(exclude_unset=True)
    changes: dict[str, Any] = {}
    for st in steps:
        for k in R.STEP_FIELDS.get(st, ()):
            if k in given:
                changes[k] = given[k]
        if require:
            for k in R.STEP_REQUIRED.get(st, ()):
                if changes.get(k, getattr(lv, k)) is None:
                    raise invalid(R.STEP_REQUIRED_LABEL[k], {"field": k})
    if not changes:
        return
    _check_form(db, lv.employee, {k: changes.get(k, getattr(lv, k)) for k in FORM_FIELDS})
    lw, rj = changes.get("last_working_date", lv.last_working_date), changes.get("rejoining_date", lv.rejoining_date)
    if lw and rj and rj <= lw:
        raise invalid("The date of rejoining is on or before the last working date.", {"field": "rejoiningDate"})
    before, passport = audit.snap(lv), _passport_dates(lv)
    _apply_form(lv, changes)
    refresh_days(db, lv)
    if "ticket_provided" in changes:
        lv.ticket_provided = changes["ticket_provided"]
    if "ticket_note" in changes:
        lv.ticket_note = changes["ticket_note"] or ""
    lv.updated_by = p.id
    db.flush()
    sync_ticket(db, p, lv)
    passports.follow_leave(db, p, lv, passport)
    audit.record(
        db, p.id, "update", "leave_request", lv.id, lv.employee.company_id, before=before, after=audit.snap(lv)
    )


def _waiting_for(db: Session, lv: LeaveRequest) -> str:
    labels = dict(R.APPROVAL_STEPS)
    return "waiting for " + " and ".join(labels[k] for k in open_steps(db, lv))


def _absent_head(db: Session, lv: LeaveRequest, head: heads.HeadKey | None) -> heads.Head:
    """The head of department someone approves for. With several still waiting, it must be said which one."""
    waiting = heads.waiting(db, lv)
    if head is None and len(waiting) == 1:
        return waiting[0]
    found = next((h for h in waiting if heads.key(h) == head), None)
    if found is None:
        raise invalid("Choose the head of department you approve for.", {"field": "headId"})
    return found


def _sign(
    db: Session,
    p: Principal,
    lv: LeaveRequest,
    steps: list[str],
    status: str,
    note: str,
    absent: heads.Head | None = None,
) -> LeaveRequest:
    at = now_utc()
    for st in steps:
        # a head of department gives their own approval; the System Administrator gives it for every head still waiting
        if st == "hod":
            me = heads.key(absent) if absent else heads.login_key(p.user)
            whose = [h for h in heads.waiting(db, lv) if p.is_admin or heads.key(h) == me]
            rows = [heads.approval_of(h, status=status, note=note) for h in whose]
        else:
            rows = [LeaveApproval(step=st, status=status, note=note)]
        for a in rows:
            a.decided_by, a.decided_at = p.id, at
            lv.approvals.append(a)
    db.flush()
    for st in steps:
        audit.record(
            db,
            p.id,
            "approve" if status == "approved" else "reject",
            "leave_approval",
            lv.id,
            lv.employee.company_id,
            after={"step": st, "status": status, "note": note},
        )
    result = R.approval_result(_decisions(lv), bool(heads.waiting(db, lv)))
    if result != "pending":
        return _decide(db, p, lv, result, note, ("pending",))
    db.refresh(lv)
    return lv


def answers_salary(p: Principal, lv: LeaveRequest) -> salary_requests.LeaveSalaryRequest | None:
    """The leave salary that this login answers when it approves the leave as Finance (S, 2026-12-26). Someone who
    approves in the place of Finance without the right to handle leave salary does not: Finance answers it later."""
    r = salary_requests.of_leave(lv)
    return r if r is not None and r.status == "waiting" and salary_requests.handles(p, r) else None


def approve(
    db: Session,
    p: Principal,
    lv: LeaveRequest,
    note: str,
    step: str | None = None,
    body: S.StepPartIn | None = None,
    head: heads.HeadKey | None = None,
    *,
    on_form: bool = False,
) -> LeaveRequest:
    """Signs this login's approval step(s) with what HR / Finance fill in. The leave turns approved once every
    step approved: every head of department (if any), HR, Finance and Manager. on_form: the approval is given while
    saving the leave form, where the leave salary is not asked; it then waits for Finance on its own."""
    _lock_pending(db, lv)
    absent = None
    if step is not None and in_place(db, p, lv, step, head):
        steps = [step]
        absent = _absent_head(db, lv, head) if step == "hod" else None
        note = f"In place of {absent.full_name if absent else dict(R.APPROVAL_STEPS)[step]}. {note}".strip()
    else:
        steps = _steps(db, p, lv, step)
    _fill_parts(db, p, lv, steps, body or S.StepPartIn(), require=True)
    if "finance" in steps and not on_form and (r := answers_salary(p, lv)) is not None:
        answer = body.leave_salary if isinstance(body, S.DecisionIn) else None
        if answer is None:
            raise invalid(salary_requests.ANSWER_FIRST, {"field": "leaveSalary"})
        assert isinstance(body, S.DecisionIn)  # noqa: S101 - it gave the answer
        salary_requests.decide(db, p, r, answer, body.leave_salary_note)
    lv = _sign(db, p, lv, steps, "approved", note, absent)
    while step is None and p.is_admin and lv.status == "pending" and (more := open_steps(db, lv)):
        lv = _sign(db, p, lv, more, "approved", note)  # the administrator's one click signs every step in order
    return lv


def reject(db: Session, p: Principal, lv: LeaveRequest, note: str, step: str | None = None) -> LeaveRequest:
    if not note.strip():
        raise invalid("Give a reason for rejecting.", {"field": "note"})
    _lock_pending(db, lv)
    return _sign(db, p, lv, _steps(db, p, lv, step), "rejected", note)


def decide_with_save(db: Session, p: Principal, lv: LeaveRequest, decision: str) -> LeaveRequest:
    """Approve or reject on the leave form itself, in the same save (S, 2026-12-25): when the approval cannot be given
    yet, for example without the ticket answer, the leave is not saved either."""
    if not p.approves_leave:
        raise forbidden("Only the people who approve leave can do this.")
    if not signable_steps(db, p, lv) and "hod" in open_steps(db, lv):
        raise conflict(
            "The head of department approves this leave first. Set Approval to Pending approval and save; it comes to "
            "you after that."
        )
    if decision == "rejected":
        return reject(db, p, lv, lv.reason or "Rejected when recorded")
    return approve(db, p, lv, "", on_form=True)


def update_part(db: Session, p: Principal, lv: LeaveRequest, step: str, body: S.StepPartIn) -> LeaveRequest:
    """HR or Finance fills in its part later: date of rejoining when the person is back, passport collected..."""
    if step not in ("hr", "finance"):
        raise invalid(f"Unknown part '{step}'.", {"field": "step"})
    if step not in updatable_parts(p, lv):
        if lv.status != "approved":
            raise conflict("This part can be filled after the leave is approved.")
        raise forbidden()
    # a leave from before the three steps was never asked these questions, so they do not hold up the passport date
    _fill_parts(db, p, lv, [step], body, require=bool(lv.approvals))
    db.refresh(lv)
    return lv


def follow_ups(db: Session, p: Principal, people: Scope | None) -> list[tuple[LeaveRequest, str, list[str]]]:
    """Approved leaves (three-step ones) with details this login's department still has to fill. A leave from before
    the three steps is only asked for the passport, when its employee still has it (S, 2026-12-25)."""
    t = today()
    rows = list(
        db.scalars(
            list_stmt(people, status="approved")
            .where(or_(LeaveRequest.approvals.any(), passports.is_out(t)))
            .order_by(LeaveRequest.start_date, LeaveRequest.id)
        ).unique()
    )
    out = []
    began = {lv.employee_id: lv.id for lv in rows if lv.start_date <= t}  # each person's last leave that began
    for lv in rows:
        # still with the person after their last leave, also when nobody wrote on the leave that it was released
        out_now = began.get(lv.employee_id) == lv.id and passports.with_company(lv.employee, t) is False
        for st in updatable_parts(p, lv):
            missing = R.follow_ups(
                st,
                lv.end_date,
                lv.rejoining_date,
                lv.last_working_date,
                lv.passport_released_on,
                lv.passport_collected_on,
                lv.start_date,
                t,
                passport_out=out_now,
            )
            if not lv.approvals:
                missing = [m for m in missing if m == R.PASSPORT_COLLECTED]
            if missing:
                out.append((lv, st, missing))
    return out


def cancel(db: Session, p: Principal, lv: LeaveRequest, note: str) -> LeaveRequest:
    return _decide(db, p, lv, "cancelled", note, ("pending", "approved"))


def list_stmt(
    people: Scope | None,
    employee_id: int | None = None,
    status: str | None = None,
    type_code: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> Select[LeaveRequest]:
    stmt = select(LeaveRequest).join(Employee, Employee.id == LeaveRequest.employee_id)
    if people is not None:
        stmt = people.on(stmt)
    if employee_id is not None:
        stmt = stmt.where(LeaveRequest.employee_id == employee_id)
    if status:
        stmt = stmt.where(LeaveRequest.status == status)
    if type_code:
        stmt = stmt.join(LeaveType, LeaveType.id == LeaveRequest.leave_type_id).where(LeaveType.code == type_code)
    if date_from:
        stmt = stmt.where(or_(LeaveRequest.end_date >= date_from, LeaveRequest.end_date.is_(None)))
    if date_to:
        stmt = stmt.where(LeaveRequest.start_date <= date_to)
    return stmt


def add_adjustment(db: Session, p: Principal, e: Employee, body: S.AdjustmentIn) -> LeaveAdjustment:
    lt = leave_type(db, body.leave_type)
    if body.effective_date < e.joining_date:
        raise invalid("The effective date is before the joining date.", {"field": "effectiveDate"})
    a = LeaveAdjustment(
        employee_id=e.id,
        leave_type_id=lt.id,
        days=Decimal(str(body.days)),
        effective_date=body.effective_date,
        reason=body.reason,
        created_by=p.id,
        updated_by=p.id,
    )
    db.add(a)
    db.flush()
    audit.record(db, p.id, "create", "leave_adjustment", a.id, e.company_id, after=audit.snap(a))
    return a


def adjustment_out(a: LeaveAdjustment) -> S.AdjustmentOut:
    return S.AdjustmentOut(
        id=a.id,
        employee_id=a.employee_id,
        leave_type=a.leave_type.code,
        days=float(a.days),
        effective_date=a.effective_date,
        reason=a.reason,
        created_at=a.created_at,
    )


def cover_visas(db: Session, e: Employee) -> list[VisitVisa]:
    """Visit visa people who can be the alternate staff on an employee's own (or team) leave form (S, 2026-12-22):
    on the open visit visa list, of the employee's company or with no company typed yet, not being cancelled."""
    rows = db.scalars(
        select(VisitVisa)
        .where(VisitVisa.stage.in_(VISIT_ACTIVE), VisitVisa.cancel_waiting.is_(None))
        .order_by(VisitVisa.code)
    )
    name = e.company.name.strip().lower()
    return [v for v in rows if not v.company.strip() or v.company.strip().lower() == name]


def check_cover(db: Session, e: Employee, employee_id: int | None, visit_visa_id: int | None) -> None:
    """The alternate staff chosen on an employee's own or a head's form: a colleague of the same company, or a visit
    visa person from cover_visas."""
    if employee_id is not None:
        alt = db.get(Employee, employee_id)
        if alt is None or alt.company_id != e.company_id or alt.status != "active" or alt.id == e.id:
            raise invalid("Choose the alternate staff from the list.", {"field": "alternateEmployeeId"})
    if visit_visa_id is not None and visit_visa_id not in {v.id for v in cover_visas(db, e)}:
        raise invalid("Choose the alternate staff from the list.", {"field": "alternateEmployeeId"})
