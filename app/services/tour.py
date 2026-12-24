"""The welcome tour after the first sign-in (S, 2026-12-21; spotlight version 2026-12-22).

One chapter for each page the person can open, in menu order, so every role gets its own tour. A chapter opens its
page, dims everything else and points at the real parts of it one at a time (the menu link, the buttons, the
numbers, the list). Approvals, applying for leave and hand-overs also get a sample screen that shows what such a
request looks like and what this kind of user fills in. The frontend only knows where the named targets are
("nav", "actions", "filters", "figures", "search", "list"); every text comes from here."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app import schemas as S
from app.clock import now_utc
from app.deps import ADMIN_ROLE, Principal
from app.models import User

Show = Callable[[Principal], bool]
Spot = tuple[str, str, str]  # target, title, text


def _everyone(p: Principal) -> bool:
    return True


@dataclass
class _Chapter:
    path: str
    title: str
    where: str
    spots: list[Spot]
    shows: Show = _everyone
    demos: list[Callable[[Principal], S.TourDemo | None]] = field(default_factory=list)
    intro: str = ""  # what the menu spot says about the page
    extra: list[tuple[Show, Spot]] = field(default_factory=list)  # spots only some people see


def _perm(key: str) -> Show:
    if key == "self.view":  # the "My" pages need a login linked to an employee (owners sign in by email: none)
        return lambda p: p.can(key) and p.user.employee_id is not None
    return lambda p: p.can(key)


def _admin(p: Principal) -> bool:
    return p.is_admin


def _asset_approver(p: Principal) -> bool:
    from app.services.auth import _asset_approver as by_category

    return p.is_admin or p.can("assets.approve") or by_category(p.user)


def _approver(p: Principal) -> bool:
    return p.approves_leave or _asset_approver(p)


def _f(label: str, value: str, required: bool = False, hint: str = "") -> S.TourField:
    return S.TourField(label=label, value=value, required=required, hint=hint)


def _fact(label: str, value: str) -> S.TourFact:
    return S.TourFact(label=label, value=value)


def _link(label: str, state: str, you: bool = False) -> S.TourLink:
    return S.TourLink(label=label, state=state, you=you)


# ---------------------------------------------------------------- sample screens
_SAMPLE_LEAVE = [
    _fact("Employee", "Sample Person, SPE000, Sales"),
    _fact("Leave", "Annual, 21 days"),
    _fact("Dates", "5 Jan 2027 to 25 Jan 2027"),
    _fact("Balance after", "9 days"),
    _fact("Reason", "Family visit"),
]
_STEP_NAMES = {"hod": "Head of department", "hr": "HR", "finance": "Finance", "manager": "Manager"}
_STEP_FORMS: dict[str, tuple[str, list[S.TourField]]] = {
    "hod": (
        "What you decide, as the head of department",
        [_f("Decision", "Approve or Not approve", True), _f("Note", "Optional, e.g. who covers the work")],
    ),
    "hr": (
        "What HR fills in",
        [
            _f("Company ticket given", "Yes or No", True, "Must be answered to approve"),
            _f("Ticket details", "Dubai to Kochi, 5 Jan"),
            _f("Last working date", "4 Jan 2027"),
            _f("Departure and arrival dates", "5 Jan 2027, 26 Jan 2027"),
            _f("Date of rejoining", "Can wait", hint="A reminder shows once the person should be back"),
        ],
    ),
    "finance": (
        "What Finance fills in",
        [
            _f("Liabilities outstanding", "Yes or No", True, "Must be answered to approve"),
            _f("Liability details", "Loan balance AED 1,200"),
            _f("Passport released on", "4 Jan 2027"),
            _f("Passport collected on", "Can wait", hint="A reminder shows when the person is back"),
        ],
    ),
    "manager": (
        "What you decide, as the Manager",
        [
            _f("You see", "The answers of the head of department, HR and Finance"),
            _f("Decision", "Approve or Not approve", True),
            _f("Note", "Optional"),
        ],
    ),
}


def _chain(you: str) -> list[S.TourLink]:
    order = ["hod", "hr", "finance", "manager"]
    out = []
    for k in order:
        if k == you:
            state = "Your turn"
        elif order.index(k) < order.index(you) and not (you == "hr" and k == "finance"):
            state = "Approved"
        else:
            state = "Waiting"
        out.append(_link(_STEP_NAMES[k], state, k == you))
    return out


def _leave_demo(p: Principal) -> S.TourDemo | None:
    if not p.approves_leave:
        return None
    step = "manager" if p.is_admin else p.leave_step or "manager"
    title, fields = _STEP_FORMS[step]
    if p.is_admin:  # the System Administrator can sign every step: show what each one fills in
        title = "What each step fills in"
        fields = [
            _f(f"{_STEP_NAMES[k]}: {x.label}", x.value, x.required, x.hint)
            for k in ("hod", "hr", "finance", "manager")
            for x in _STEP_FORMS[k][1]
            if x.label != "You see"
        ]
    intro = (
        "This is how a leave request reaches you. As System Administrator you can sign any step; usually each "
        "person signs their own."
        if p.is_admin
        else "This is how a leave request reaches you. The steps sign in turn: the head of department, then HR and "
        "Finance, then the Manager at the end."
    )
    return S.TourDemo(
        title="When a leave request comes in",
        intro=intro,
        heading="Leave request",
        facts=_SAMPLE_LEAVE,
        chain=_chain(step),
        form_title=title,
        fields=fields,
        actions=["Not approve", "Approve"],
        footnote="Example only, not a real request. One rejection stops the leave; it is approved when every step "
        "has approved.",
    )


def _asset_demo(p: Principal) -> S.TourDemo | None:
    if not _asset_approver(p):
        return None
    return S.TourDemo(
        title="When an asset is handed back",
        intro="A return or a transfer of a laptop, phone, SIM card or car waits for your approval before the asset "
        "moves.",
        heading="Hand-back request",
        facts=[
            _fact("Asset", "LAP-000, Laptop HP ProBook 450"),
            _fact("From", "Sample Person, SPE000"),
            _fact("Hand back on", "12 Jan 2027"),
            _fact("Reason", "Leaving the company"),
            _fact("Condition", "Small damage, needs service, 2 photos"),
        ],
        form_title="What you decide",
        fields=[_f("Decision", "Approve or Not approve", True), _f("Note", "Optional, shown to the person")],
        actions=["Not approve", "Approve"],
        footnote="Example only. Once approved, the asset shows as free again.",
    )


def _apply_demo(p: Principal) -> S.TourDemo:
    return S.TourDemo(
        title="Applying for leave",
        intro="Press Apply for leave and fill in the form. Your request then goes through these approvals.",
        heading="Leave application",
        facts=[_fact("Your balance", "Shown on the form"), _fact("Days", "Counted for you from the dates")],
        chain=[
            _link("Head of department", "First"),
            _link("HR", "Then"),
            _link("Finance", "Then"),
            _link("Manager", "Last"),
        ],
        form_title="What you fill in",
        fields=[
            _f("Type of leave", "Annual, emergency, sick or other", True),
            _f("From and to", "5 Jan 2027 to 25 Jan 2027", True),
            _f("Phone number at home", "+91 98xx xxx xxx", True),
            _f("Alternate number", "Optional"),
            _f("Leave salary", "Ask for it with this leave, or not"),
            _f("Travel from and to", "Dubai to Kochi"),
            _f("Manager or supervisor", "Name and designation"),
            _f("Alternate staff", "A colleague who covers your work"),
            _f("Reason", "Family visit"),
        ],
        actions=["Send request"],
        footnote="Example only. You can cancel a request while it is still waiting. My leave shows where it is.",
    )


def _hand_back_demo(p: Principal) -> S.TourDemo:
    return S.TourDemo(
        title="Handing an asset back",
        intro="Open the asset and press Ask to hand back. The request goes to the people who approve that kind of "
        "asset.",
        heading="Ask to hand back",
        facts=[_fact("Asset", "LAP-000, Laptop HP ProBook 450")],
        form_title="What you fill in",
        fields=[
            _f("Hand back on", "A date in the next 90 days", True),
            _f("Reason", "Pick from the list (Other needs a note)", True),
            _f("Condition", "Good, small damage or not working", True),
            _f("Photos and note", "Optional"),
        ],
        actions=["Send request"],
        footnote="Example only. The answer shows in the asset's history.",
    )


def _team_demo(p: Principal) -> S.TourDemo:
    title, fields = _STEP_FORMS["hod"]
    return S.TourDemo(
        title="When someone in your team asks for leave",
        intro="Their request comes to you first. After you approve, it goes on to HR, Finance and the Manager. If "
        "they have more than one head of department, all of them approve first.",
        heading="Leave request",
        facts=_SAMPLE_LEAVE,
        chain=_chain("hod"),
        form_title=title,
        fields=fields,
        actions=["Not approve", "Approve"],
        footnote="Example only. You can also record a leave for someone in your team with Record leave.",
    )


# ---------------------------------------------------------------- chapters, in menu order
_CHAPTERS: list[_Chapter] = [
    # an employee's own login
    _Chapter(
        "/me", "Your dashboard", "Menu, Dashboard",
        [("figures", "Your numbers at a glance", "Annual leave left, requests waiting for approval and your next "
          "ticket. Click one to open the details.")],
        _perm("self.view"), intro="Your own start page.",
    ),
    _Chapter(
        "/me/leave", "My leave", "Menu, My leave",
        [
            ("actions", "Apply for leave", "Start a new leave request here."),
            ("list", "Your balance and requests", "How many days you have, and every request with where it is in "
             "the approval."),
        ],
        _perm("self.view"), demos=[_apply_demo],
    ),
    _Chapter(
        "/me/team", "My team", "Menu, My team",
        [
            ("actions", "Record leave", "Record a leave for someone in your team, for example from a paper form."),
            ("list", "Waiting for you", "Your team's leave requests that need your decision."),
        ],
        _perm("team.leaves"), demos=[_team_demo],
    ),
    _Chapter(
        "/me/assets", "My assets", "Menu, My assets",
        [("list", "What you have", "Every company item given to you. Open one to see its details or hand it "
          "back.")],
        _perm("self.view"), demos=[_hand_back_demo],
    ),
    _Chapter(
        "/me/documents", "Passports and IDs", "Menu, Passports & IDs",
        [("list", "Your documents", "Passport, ID and visa with their expiry dates, so you know when to renew.")],
        _perm("self.view"),
    ),
    _Chapter(
        "/me/details", "My details", "Menu, My details",
        [("list", "What HR has on file", "Job, visa, personal and bank details. Tell HR if something is wrong.")],
        _perm("self.view"),
    ),
    # office roles
    _Chapter(
        "/dashboard", "Dashboard", "Menu, Dashboard",
        [
            ("filters", "Filters for the whole app", "Choose the country, division and company. Every page follows "
             "this choice until you change it."),
            ("figures", "Today's numbers", "Headcount, who is on leave today, what waits for approval and documents "
             "to renew. Click a number to see the people behind it."),
            ("actions", "Full report", "Download everything on this page as one Excel file."),
        ],
        _perm("dashboard.view"), intro="Your start page: the whole company at a glance.",
    ),
    _Chapter(
        "/approvals", "Approvals", "Menu, Approvals",
        [("list", "Waiting for you", "Requests that need your decision come first. Below them: things to fill in "
          "later, and requests waiting for someone else.")],
        _approver, demos=[_leave_demo, _asset_demo], intro="Everything that waits for your decision, in one place.",
    ),
    _Chapter(
        "/employees", "Employees", "Menu, People, then Employees",
        [
            ("search", "Find a person", "Type a name, employee code, company or department."),
            ("list", "Everyone in one list", "Click a person for their leave balance, documents, assets, salary "
             "increments and history."),
        ],
        _perm("employees.view"),
        extra=[(_perm("employees.edit"), ("actions", "Add and export", "Add a new employee, or export the list "
                                          "to Excel."))],
    ),
    _Chapter(
        "/celebrations", "Celebrations", "Menu, People, then Celebrations",
        [("list", "Coming up", "Birthdays and work anniversaries in the days ahead.")],
        _perm("employees.view"),
    ),
    _Chapter(
        "/missing-data", "Missing data", "Menu, People, then Missing data",
        [
            ("actions", "Fill in Excel", "Download a sheet with only the missing details, fill it in and upload it "
             "back."),
            ("list", "What is missing", "For each person, the details still empty."),
        ],
        _perm("employees.edit"),
    ),
    _Chapter(
        "/heads", "Heads of department", "Menu, People, then Heads of department",
        [("list", "Who heads whom", "Each head of department and their team. They approve their team's leave "
          "first. An employee can have several heads: all of them approve.")],
        _perm("team.assign"),
    ),
    _Chapter(
        "/leaves", "Leaves", "Menu, Leave & pay, then Leaves",
        [("list", "Every leave", "Planned, running and past leave with its approvals. Open one to print the "
          "leave form.")],
        _perm("leaves.view"),
        extra=[(_perm("leaves.edit"), ("actions", "Record leave", "Enter a leave from the paper form."))],
    ),
    _Chapter(
        "/leave-salary", "Leave salary", "Menu, Leave & pay, then Leave salary",
        [("list", "Paid and due", "When each person was last paid leave salary and when the next one is due.")],
        _perm("leave_salary.view"),
    ),
    _Chapter(
        "/visit-visas", "Visit visas", "Menu, Visas, then Visit visas",
        [("list", "People on a visit visa", "Days left on each visa. Each person moves on to E-Visa, where "
          "they get their employee ID, and then becomes an employee.")],
        _perm("visas.manage"),
    ),
    _Chapter(
        "/cancelled", "Cancelled visas", "Menu, Visas, then Cancelled visas",
        [("list", "People who have left", "Their visa cancellation and final settlement details.")],
        _perm("visas.manage"),
    ),
    _Chapter(
        "/documents", "Passports and IDs", "Menu, Documents, then Passports & IDs",
        [
            ("figures", "What needs renewing", "Expired, due soon and fine, counted for you."),
            ("list", "By expiry date", "The ones to renew come first. Mark a document renewed with its new date."),
        ],
        _perm("documents.view"),
    ),
    _Chapter(
        "/folders", "Document folders", "Menu, Documents, then Document folders",
        [("list", "Scanned documents", "Each employee's and visit visa person's folder of uploaded documents.")],
        _perm("files.view"),
    ),
    _Chapter(
        "/assets", "Assets", "Menu, Company, then Assets",
        [
            ("figures", "Each kind of asset", "Click a kind to see only those. The numbers show how many are free "
             "and how many are given out."),
            ("list", "Expiring", "Car documents, plates and SIM cards about to expire, or already expired."),
        ],
        _perm("assets.view"), demos=[_asset_demo],
        extra=[(_perm("assets.manage"), ("actions", "Add asset", "Add a laptop, phone, car or other item, or "
                                         "fill many in from Excel."))],
    ),
    _Chapter(
        "/accommodation", "Accommodation", "Menu, Company, then Accommodation",
        [("list", "Rooms and beds", "Who stays where, free beds, and tenancy contracts to renew. Drag a person to "
          "move them.")],
        _perm("employees.view"),
    ),
    _Chapter(
        "/licenses", "Trade licenses", "Menu, Company, then Trade licenses",
        [("list", "Each company's license", "The license and its documents, with renewal dates.")],
        _perm("licenses.view"),
    ),
    _Chapter(
        "/reports", "Reports", "Menu, Company, then Reports",
        [("list", "Excel reports", "Monthly and yearly reports, including air tickets for accounts.")],
        _perm("reports.view"),
    ),
    _Chapter(
        "/settings/users", "Users", "Settings at the bottom of the menu, then Users",
        [
            ("actions", "Add user and send login details", "Add a login by employee code or email. Send login "
             "details emails the username and password to the people you tick."),
            ("list", "Every login", "Edit a login to set its role and the leave approval it gives. Assign a role "
             "before you email someone their login details."),
        ],
        _admin,
    ),
    _Chapter(
        "/settings/roles", "Roles and permissions", "Settings at the bottom of the menu, then Roles & permissions",
        [("list", "What each role can do", "Tick what each role can see and change. You can add your own "
          "roles.")],
        _admin,
    ),
    _Chapter(
        "/settings/details", "Settings", "Settings, at the bottom of the menu",
        [("list", "Your account", "Your details, your profile picture and your password. Take this tour again "
          "from here.")],
        intro="Your own account and the look of the app.",
    ),
]  # fmt: skip


def steps_for(p: Principal) -> S.TourOut:
    out: list[S.TourStep] = []
    for c in _CHAPTERS:
        if not c.shows(p):
            continue
        where = c.where.removeprefix("Menu, ")
        spots = [S.TourSpot(target="nav", title=c.title, text=c.intro or f"Find it in the menu: {where}.")]
        spots += [S.TourSpot(target=t, title=a, text=b) for t, a, b in c.spots]
        spots += [S.TourSpot(target=t, title=a, text=b) for show, (t, a, b) in c.extra if show(p)]
        demos = [d for d in (make(p) for make in c.demos) if d is not None]
        out.append(S.TourStep(path=c.path, title=c.title, where=c.where, spots=spots, demos=demos))
    intro = (
        "A short tour of what you can do in HRMS Sabin."
        if p.user.role.key == ADMIN_ROLE
        else f"A short tour of what you can do in HRMS Sabin as {p.user.role.name}."
    )
    return S.TourOut(intro=intro, steps=out)


def mark_seen(db: Session, user: User) -> None:
    if user.tour_seen_at is None:
        user.tour_seen_at = now_utc()
    db.commit()
