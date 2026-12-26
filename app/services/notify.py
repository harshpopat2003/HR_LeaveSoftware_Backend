"""Who gets which automatic email (S, 2026-12-23).

Leave: each time an approval opens, the people who can give it are emailed: every head of department first (when the
employee has any, except one on leave that day), then HR and Finance together once all heads approved, then the Manager
of the employee's division. When the last one approves, the employee is told.

Leave salary: Finance is told when HR asks for one, and the person who asked is told what Finance answered.

Weekly: HR and the HR manager get one email on Monday morning with the passports and ID cards that need attention
and the visit visas from a month before they end, until the person is made an employee or cancelled.

Passport: the morning before an approved leave starts (Saturday for a Monday), HR and the HR manager are reminded to
release the passport (S, 2026-12-25)."""

from collections.abc import Collection
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import exists, false, func, select
from sqlalchemy.orm import Session

from app import email_templates as T
from app.clock import now_utc, today
from app.config import get_settings
from app.deps import HR_ROLES, Principal, Scope, principal_for, scope, visit_check
from app.models import (
    VISIT_ACTIVE,
    EmailQueue,
    Employee,
    LeaveApproval,
    LeaveRequest,
    LeaveSalaryRequest,
    Role,
    User,
    VisitVisa,
)
from app.rules import leave_rules as R
from app.services import documents, heads, leaves, outbox, passports, salary_requests, visas
from app.services.rules import RulesCache

WEEKLY_WEEKDAY = 0  # Monday
WEEKLY_HOUR = 8  # in the app's time zone (Dubai)
PASSPORT_HOUR = 8  # the day before an approved leave starts
CLOSED_WEEKDAY = 6  # Sunday: the office is closed, so for a leave that starts on Monday it is Saturday
WEEKLY_UNTIL = 1  # if the app was down on Monday morning, it still goes out up to the end of Tuesday


def _url(path: str) -> str:
    return get_settings().app_url.rstrip("/") + path


def _day(d: date) -> str:
    return f"{d.day} {d:%b %Y}"


def address(u: User) -> str:
    """The login's email, or the one on the employee's own record."""
    return (u.email or (u.employee.email if u.employee else "") or "").strip()


# ---------------------------------------------------------------- leave
def _facts(lv: LeaveRequest) -> T.LeaveFacts:
    end = lv.end_date
    return T.LeaveFacts(
        kind=lv.leave_type.name,
        first=_day(lv.start_date),
        first_day=f"{lv.start_date:%A}",
        last=_day(end) if end else "",
        last_day=f"{end:%A}" if end else "",
        days=lv.days,
    )


def _works_as(e: Employee) -> str:
    return ", ".join(x for x in (e.designation, e.department.name, e.division) if x and x.strip())


def _steps(db: Session, lv: LeaveRequest, asked: str, me: heads.Head | None = None) -> list[T.StepLine]:
    """Every approval this leave needs, in order, as the person asked for `asked` reads it. `me`: the head of
    department who is asked."""
    waiting = leaves.open_steps(db, lv)
    given: list[tuple[str, str, LeaveApproval | None, heads.Head | None]] = []
    to_come = heads.waiting(db, lv)
    past = [a for a in lv.approvals if a.step == "hod"]
    several = len(past) + len(to_come) > 1
    people: list[tuple[heads.Head | None, LeaveApproval | None]] = [(a.head or a.visit_head, a) for a in past]
    people += [(h, None) for h in to_come]
    for h, a in sorted(people, key=lambda x: x[0].full_name if x[0] else ""):
        name = f"Head of department, {T.tidy_name(h.full_name)}" if several and h else "Head of department"
        given.append(("hod", name, a, h))
    by_step = {a.step: a for a in lv.approvals}
    given += [(k, label, by_step.get(k), None) for k, label in R.APPROVAL_STEPS if k != "hod"]
    out = []
    for step, label, a, head in given:
        if a is not None and a.status == "approved":
            local = a.decided_at.astimezone(ZoneInfo(get_settings().timezone))
            out.append(
                T.StepLine(label, f"Approved {local.day} {local:%b}, {local.hour % 12 or 12}:{local:%M %p}", "done")
            )
        elif a is not None:
            out.append(T.StepLine(label, "On leave, passed over", "later"))
        elif step == asked and head is me:
            out.append(T.StepLine(label, "Waiting for you", "you"))
        else:
            out.append(T.StepLine(label, "Waiting" if step in waiting else "After that", "later"))
    return out


def approvers(db: Session, lv: LeaveRequest, step: str) -> list[User]:
    """The logins to email for this approval: those who can give it now, by the same rules as the Approvals page,
    except the ones whose leave emails are off on the Users page (the owners, S, 2026-12-24).

    Manager: the manager of the employee's division gets it. The managers who see every division are asked only when
    that division has no manager of its own, or theirs is on leave, has no email or is the one asking for leave."""
    stmt = select(User).where(User.is_active.is_(True), User.leave_emails.is_(True))
    if step == "hod":
        asked = {heads.key(h) for h in heads.waiting(db, lv)}
        users = [u for u in heads.head_logins(db) if u.leave_emails and heads.login_key(u) in asked]
    else:
        users = list(db.scalars(stmt.where(User.leave_approval == step).order_by(User.full_name)).unique())
    can: list[User] = []
    for u in users:
        p = principal_for(u)
        if p.sees_person(lv.employee) and step in leaves.signable_steps(db, p, lv):
            can.append(u)
    if step != "manager":
        return can
    own = [
        u
        for u in can
        if principal_for(u).divisions is not None
        and address(u)
        and not (u.employee_id and heads.on_leave(db, u.employee_id, today()))
    ]
    return own or [u for u in can if principal_for(u).divisions is None] or can


def _intro(db: Session, lv: LeaveRequest, step: str) -> str:
    asked = [a for a in lv.approvals if a.step == "hod"]
    if step == "hod":
        if len(asked) + len(heads.waiting(db, lv)) > 1:
            return "You are one of their heads of department. Each of them approves before it goes to HR and Finance."
        return "You are their head of department, so your approval comes first."
    if step == "manager":
        return "HR and Finance have approved. Yours is the last approval."
    label = dict(R.APPROVAL_STEPS)[step]
    yes = [a for a in asked if a.status == "approved"]
    if yes:
        who = "The head of department has" if len(yes) == 1 else "The heads of department have"
        return f"{who} approved. It now waits for {label}."
    if asked:
        who = "The head of department is" if len(asked) == 1 else "The heads of department are"
        return f"{who} on leave, so it comes straight to {label}."
    return f"It waits for the approval of {label}."


def _ask_head(db: Session, lv: LeaveRequest, h: heads.Head, users: list[User], changed: bool) -> None:
    """The email to one head of department, with their own line marked as waiting for them."""
    e = lv.employee
    s = get_settings()
    mail = T.leave_waiting(
        e.full_name, e.emp_no, _works_as(e), _facts(lv), _steps(db, lv, "hod", h), _intro(db, lv, "hod"),
        _url("/me/team"), s.app_url, changed, s.email_reply_to,
    )  # fmt: skip
    to = {address(u).lower() for u in users if heads.login_key(u) == heads.key(h)} - {""}
    for a in sorted(to) or [""]:  # "": kept as a record that this head could not be emailed
        outbox.queue(db, a, mail, "leave_step", leave_id=lv.id, step="hod")


def head_added(db: Session, h: heads.Head, team: Collection[Employee]) -> None:
    """New people under a head of department: their leaves that HR, Finance and the Manager have not decided on yet
    now need this head too, so the head is told."""
    ids = [e.id for e in team]
    stmt = select(LeaveRequest).where(LeaveRequest.employee_id.in_(ids), LeaveRequest.status == "pending")
    for lv in db.scalars(stmt.order_by(LeaveRequest.id)).unique():
        if any(x is h for x in heads.waiting(db, lv)):
            _ask_head(db, lv, h, approvers(db, lv, "hod"), False)


def leave_waits(db: Session, lv: LeaveRequest, steps: Collection[str], changed: bool = False) -> None:
    """Emails the people who can give these approvals now."""
    e = lv.employee
    s = get_settings()
    told: set[str] = set()
    for step in steps:
        if step == "hod":
            users = approvers(db, lv, step)
            for h in heads.waiting(db, lv):
                _ask_head(db, lv, h, users, changed)
            continue
        link = _url("/approvals")
        mail = T.leave_waiting(
            e.full_name, e.emp_no, _works_as(e), _facts(lv), _steps(db, lv, step), _intro(db, lv, step), link,
            s.app_url, changed, s.email_reply_to,
        )  # fmt: skip
        to = {address(u).lower() for u in approvers(db, lv, step)} - {""}
        for a in sorted(to - told):
            outbox.queue(db, a, mail, "leave_step", leave_id=lv.id, step=step)
        if not to:  # kept as a record: nobody could be emailed for this approval
            outbox.queue(db, "", mail, "leave_step", leave_id=lv.id, step=step)
        told |= to


def leave_moved(db: Session, lv: LeaveRequest, before: Collection[str]) -> None:
    """After an approval was given: the approvals that opened with it, or the employee when it was the last one."""
    if lv.status == "approved":
        _tell_employee(db, lv)
    else:
        leave_waits(db, lv, [st for st in leaves.open_steps(db, lv) if st not in before])


def _tell_employee(db: Session, lv: LeaveRequest) -> None:
    e = lv.employee
    s = get_settings()
    u = db.scalar(select(User).where(User.employee_id == e.id, User.is_active.is_(True)))
    to = (address(u) if u else "") or e.email.strip()
    mail = T.leave_approved(e.full_name, _facts(lv), _url("/me/leave"), s.app_url, s.email_reply_to)
    outbox.queue(db, to, mail, "leave_approved", leave_id=lv.id)


def heads_no_longer_asked(db: Session) -> None:
    """The heads of department were asked, and the ones still to approve were then taken off the employee or their
    login was switched off: HR and Finance can now go ahead, so they are told."""
    asked = exists().where(EmailQueue.leave_id == LeaveRequest.id, EmailQueue.step == "hod")
    passed_on = exists().where(EmailQueue.leave_id == LeaveRequest.id, EmailQueue.step.in_(R.DEPARTMENT_STEPS))
    for lv in db.scalars(select(LeaveRequest).where(LeaveRequest.status == "pending", asked, ~passed_on)).unique():
        steps = leaves.open_steps(db, lv)
        if "hod" not in steps:
            leave_waits(db, lv, steps)


# ---------------------------------------------------------------- leave salary
def leave_salary_asked(db: Session, r: LeaveSalaryRequest) -> None:
    """HR asked without a leave: the Finance logins that can approve it. The System Administrator sees it in the app."""
    e, s = r.employee, get_settings()
    mail = T.leave_salary_asked(
        e.full_name, e.emp_no, _works_as(e), r.asker.full_name if r.asker else "HR", r.note, _url("/approvals"),
        s.app_url, s.email_reply_to,
    )  # fmt: skip
    to = set()
    for u in db.scalars(select(User).where(User.is_active.is_(True), User.leave_emails.is_(True))).unique():
        p = principal_for(u)
        if not p.is_admin and p.sees_person(e) and salary_requests.handles(p, r):
            to.add(address(u).lower())
    for a in sorted(to - {""}) or [""]:  # "": kept as a record that nobody in Finance could be emailed
        outbox.queue(db, a, mail, "leave_salary", step="asked")


def leave_salary_rejected(db: Session, r: LeaveSalaryRequest) -> None:
    """The person who asked, HR or the employee, unless they answered it themselves. No email when it is approved
    (S, 2026-12-26): the app shows it."""
    u, e, s = r.asker, r.employee, get_settings()
    if u is None or not u.is_active or u.id == r.decided_by:
        return
    own = heads.login_key(u) == heads.key(e)
    office = principal_for(u).can(salary_requests.VIEW) or principal_for(u).can(salary_requests.ASK)
    link = _url("/leave-salary?view=requests") if office and not own else _url("/me/leave" if own else "/me/team")
    mail = T.leave_salary_rejected(e.full_name, e.emp_no, own, r.decision_note, link, s.app_url, s.email_reply_to)
    outbox.queue(db, address(u), mail, "leave_salary", leave_id=r.leave_id, step="answered")


# ---------------------------------------------------------------- weekly
def _left(on: date) -> str:
    """12 days left, Expired 5 days ago, Expired 7 months ago, Expired 6 years ago."""
    days = (on - today()).days
    if days == 0:
        return "Expires today"
    n, unit = abs(days), "day"
    if days < 0 and n >= 730:
        n, unit = n // 365, "year"
    elif days < 0 and n >= 60:
        n, unit = n // 30, "month"
    text = f"{n} {unit}{'' if n == 1 else 's'}"
    return f"Expired {text} ago" if days < 0 else f"{text} left"


def _line(name: str, detail: list[str], on: date) -> T.ExpiryLine:
    about = ", ".join(x for x in detail if x and x.strip())
    return T.ExpiryLine(T.tidy_name(name), about, _day(on), _left(on), on < today())


def _papers(db: Session, people: Scope | None, doc_type: str, title: str) -> T.ExpirySection:
    """Expired, or within the warning days set on the Rules page: the same people as on Passports & IDs."""
    rules = RulesCache(db)
    lines, days = [], set()
    for r in documents.rows(db, people, doc_type, documents.ALERT_LEVELS):
        assert r.expiry_date is not None
        lines.append(_line(r.employee_name, [r.emp_no, r.company.name], r.expiry_date))
        days.add(R.warn_days(doc_type, rules.get(r.company.id)))
    within = f"in the next {days.pop()} days" if len(days) == 1 else "soon"  # a company can have its own rules
    return T.ExpirySection(title, f"Expired, or ending {within}.", _url(f"/documents?type={doc_type}"), lines)


def _visit_visas(db: Session, p: Principal) -> T.ExpirySection:
    rows = db.scalars(
        select(VisitVisa)
        .where(VisitVisa.stage.in_(VISIT_ACTIVE), VisitVisa.visa_expiry_date.is_not(None))
        .order_by(VisitVisa.visa_expiry_date, VisitVisa.code)
    )
    sees = visit_check(db, p)
    notice = visas.notice_days(db)
    lines = []
    for v in rows:
        if v.visa_expiry_date is None or not visas.ending_soon(v, today(), notice) or not sees(v):
            continue
        stage = "E-Visa in process" if v.stage == "e_visa" else "Visit visa"
        lines.append(_line(v.full_name, [v.code, stage, v.company], v.visa_expiry_date))
    note = f"Ended, or ending in the next {notice} days, and not made an employee yet."
    return T.ExpirySection("Visit visas", note, _url("/visit-visas?ending=soon"), lines)


def weekly_email(db: Session, u: User) -> T.Email | None:
    """This person's weekly email, with only what their login may see; None when nothing needs attention."""
    p = principal_for(u)
    s = get_settings()
    sections = []
    if p.can("documents.view"):
        people = scope(p, None)
        sections += [_papers(db, people, "passport", "Passports"), _papers(db, people, "emirates_id", "ID cards")]
    if p.can("visas.manage"):
        sections.append(_visit_visas(db, p))
    sections = [x for x in sections if x.lines]
    if not sections:
        return None
    return T.weekly_expiry(_day(today()), sections, s.app_url, s.email_reply_to)


def _hr_logins(db: Session) -> list[User]:
    """Every active login with the role HR or HR manager."""
    stmt = select(User).join(Role, Role.id == User.role_id).where(User.is_active.is_(True), Role.key.in_(HR_ROLES))
    return list(db.scalars(stmt.order_by(User.id)).unique())


def weekly_due(now: datetime | None = None) -> date | None:
    """The Monday whose email should go out now, or None. Monday from 8 AM, up to the end of Tuesday."""
    local = (now or now_utc()).astimezone(ZoneInfo(get_settings().timezone))
    since = (local.weekday() - WEEKLY_WEEKDAY) % 7
    if since > WEEKLY_UNTIL or (since == 0 and local.hour < WEEKLY_HOUR):
        return None
    return local.date() - timedelta(days=since)


def queue_weekly(db: Session, now: datetime | None = None) -> int:
    """Saves this week's email for everyone in HR who has not got it yet."""
    monday = weekly_due(now)
    if monday is None:
        return 0
    got = select(EmailQueue.once_key).where(EmailQueue.once_key.like(f"weekly:{monday}:%"))
    done = {k.rsplit(":", 1)[-1] for k in db.scalars(got) if k}
    n = 0
    for u in _hr_logins(db):
        if str(u.id) in done or not address(u):
            continue
        mail = weekly_email(db, u)
        if mail is not None and outbox.queue(db, address(u), mail, "weekly", once=f"weekly:{monday}:{u.id}"):
            n += 1
    return n


# ---------------------------------------------------------------- release the passport
def passport_day(start: date) -> date:
    """The last day the office is open before the leave starts."""
    day = start - timedelta(days=1)
    return day - timedelta(days=1) if day.weekday() == CLOSED_WEEKDAY else day


def queue_passport_release(db: Session, now: datetime | None = None) -> int:
    """From 8 AM on the last open day before an approved leave starts: one email to each HR login, with everyone
    they may see who is due (S, 2026-12-26). A leave approved later than that, up to its first day, is still told,
    right after the approval. Not when the release date is already filled in, nor when the company does not have the
    passport (No on the employee)."""
    local = (now or now_utc()).astimezone(ZoneInfo(get_settings().timezone))
    day = local.date()
    told_until = day if local.hour >= PASSPORT_HOUR else day - timedelta(days=1)
    starts = [x for x in (day + timedelta(days=n) for n in range(3)) if passport_day(x) <= told_until]
    stmt = (
        select(LeaveRequest)
        .join(Employee, Employee.id == LeaveRequest.employee_id)
        .where(
            LeaveRequest.status == "approved",
            LeaveRequest.start_date.in_(starts),
            LeaveRequest.passport_released_on.is_(None),
            Employee.status == "active",
            func.coalesce(passports.is_out(day), false()).is_(False),
        )
        .order_by(LeaveRequest.start_date, LeaveRequest.id)
    )
    going = list(db.scalars(stmt).unique())
    if not going:
        return 0
    s = get_settings()
    asked = select(EmailQueue.once_key).where(EmailQueue.leave_id.in_([lv.id for lv in going]))
    done = {k for k in db.scalars(asked) if k}
    n = 0
    for u in _hr_logins(db):
        to, p = address(u), principal_for(u)
        if not to:
            continue
        lines = []
        for lv in going:
            e = lv.employee
            once = f"passport:{lv.id}:{lv.start_date}:{u.id}"
            if once in done or not p.sees_person(e) or not outbox.claim(db, to, "passport_release", lv.id, once):
                continue
            lines.append(
                T.PassportLine(
                    e.full_name, e.emp_no, _works_as(e), _facts(lv), (lv.start_date - day).days,
                    _url(f"/leaves/{lv.ref}"),
                )
            )  # fmt: skip
        if lines:
            outbox.queue(db, to, T.passports_release(lines, s.app_url, s.email_reply_to), "passport_release")
            n += 1
    return n
