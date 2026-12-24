"""Who gets which automatic email (S, 2026-12-23).

Leave: each time an approval opens, the people who can give it are emailed: the head of department first (when the
employee has one who is not on leave), then HR and Finance together, then the Manager of the employee's division.
When the last one approves, the employee is told.

Weekly: HR and the HR manager get one email on Monday morning with the passports and ID cards that need attention
and the visit visas from a month before they end, until the person is made an employee or cancelled."""

from collections.abc import Collection
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app import email_templates as T
from app.clock import now_utc, today
from app.config import get_settings
from app.deps import Principal, Scope, principal_for, scope, visit_check
from app.models import VISIT_ACTIVE, EmailQueue, Employee, LeaveRequest, Role, User, VisitVisa
from app.rules import leave_rules as R
from app.services import documents, heads, leaves, outbox, visas
from app.services.rules import RulesCache

HR_ROLES = ("hr", "hr_manager")
WEEKLY_WEEKDAY = 0  # Monday
WEEKLY_HOUR = 8  # in the app's time zone (Dubai)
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


def _steps(db: Session, lv: LeaveRequest, asked: str) -> list[T.StepLine]:
    """Every approval this leave needs, in order, as the person asked for `asked` reads it."""
    given = {a.step: a for a in lv.approvals}
    waiting = leaves.open_steps(db, lv)
    head = heads.head_state(db, lv.employee)
    out = []
    for step, label in R.APPROVAL_STEPS:
        a = given.get(step)
        if a is not None and a.status == "approved":
            local = a.decided_at.astimezone(ZoneInfo(get_settings().timezone))
            out.append(T.StepLine(label, f"Approved {local.day} {local:%b}", "done"))
        elif step == "hod" and (head == "away" or a is not None):
            out.append(T.StepLine(label, "On leave, passed over", "later"))
        elif step not in R.needed_steps(head):
            continue
        elif step == asked:
            out.append(T.StepLine(label, "Waiting for you", "you"))
        else:
            out.append(T.StepLine(label, "Waiting" if step in waiting else "After that", "later"))
    return out


def approvers(db: Session, lv: LeaveRequest, step: str) -> list[User]:
    """The logins that can give this approval now, by the same rules as the Approvals page.

    Manager: the manager of the employee's division gets it. The managers who see every division are asked only when
    that division has no manager of its own, or theirs is on leave, has no email or is the one asking for leave."""
    stmt = select(User).where(User.is_active.is_(True))
    if step == "hod":
        stmt = stmt.where(User.employee_id == lv.employee.head_id)
    else:
        stmt = stmt.where(User.leave_approval == step)
    can: list[User] = []
    for u in db.scalars(stmt.order_by(User.full_name)).unique():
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
    done = {a.step: a.status for a in lv.approvals}
    if step == "hod":
        return "You are their head of department, so your approval comes first."
    if step == "manager":
        return "HR and Finance have approved. Yours is the last approval."
    label = dict(R.APPROVAL_STEPS)[step]
    if done.get("hod") == "approved":
        return f"The head of department has approved. It now waits for {label}."
    if heads.head_state(db, lv.employee) == "away":
        return f"The head of department is on leave, so it comes straight to {label}."
    return f"It waits for the approval of {label}."


def leave_waits(db: Session, lv: LeaveRequest, steps: Collection[str], changed: bool = False) -> None:
    """Emails the people who can give these approvals now."""
    e = lv.employee
    s = get_settings()
    told: set[str] = set()
    for step in steps:
        link = _url("/me/team" if step == "hod" else "/approvals")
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


def head_went_away(db: Session) -> None:
    """A head of department was asked and then went on leave: HR and Finance can now go ahead, so they are told."""
    asked = exists().where(EmailQueue.leave_id == LeaveRequest.id, EmailQueue.step == "hod")
    passed_on = exists().where(EmailQueue.leave_id == LeaveRequest.id, EmailQueue.step.in_(R.DEPARTMENT_STEPS))
    for lv in db.scalars(select(LeaveRequest).where(LeaveRequest.status == "pending", asked, ~passed_on)).unique():
        steps = leaves.open_steps(db, lv)
        if "hod" not in steps:
            leave_waits(db, lv, steps)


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


def weekly_due(now: datetime | None = None, first: bool = False) -> date | None:
    """The Monday whose email should go out now, or None. Monday from 8 AM, up to the end of Tuesday. The very first
    one does not wait: it goes out for the week that has started (S, 2026-12-24)."""
    local = (now or now_utc()).astimezone(ZoneInfo(get_settings().timezone))
    since = (local.weekday() - WEEKLY_WEEKDAY) % 7
    if since == 0 and local.hour < WEEKLY_HOUR:
        return None
    if since > WEEKLY_UNTIL and not first:
        return None
    return local.date() - timedelta(days=since)


def queue_weekly(db: Session, now: datetime | None = None) -> int:
    """Saves this week's email for everyone in HR who has not got it yet."""
    first = not db.scalar(select(exists().where(EmailQueue.kind == "weekly")))
    monday = weekly_due(now, first)
    if monday is None:
        return 0
    got = select(EmailQueue.once_key).where(EmailQueue.once_key.like(f"weekly:{monday}:%"))
    done = {k.rsplit(":", 1)[-1] for k in db.scalars(got) if k}
    stmt = select(User).join(Role, Role.id == User.role_id).where(User.is_active.is_(True), Role.key.in_(HR_ROLES))
    n = 0
    for u in db.scalars(stmt.order_by(User.id)).unique():
        if str(u.id) in done or not address(u):
            continue
        mail = weekly_email(db, u)
        if mail is not None and outbox.queue(db, address(u), mail, "weekly", once=f"weekly:{monday}:{u.id}"):
            n += 1
    return n
