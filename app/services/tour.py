"""The welcome tour after the first sign-in (S, 2026-12-21).

One stop for each page the person can open, in menu order, so every role gets its own tour: an employee sees their
own pages, a head of department also sees My team, HR, Finance and Managers see the pages their role allows, and
the System Administrator also sees Settings. The texts live here so the frontend only shows them."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app import schemas as S
from app.clock import now_utc
from app.deps import ADMIN_ROLE, Principal
from app.models import User

_STEP_NAMES = {"manager": "Manager", "hr": "HR", "finance": "Finance"}


@dataclass
class _Stop:
    path: str
    title: str
    where: str
    text: str
    points: list[str] = field(default_factory=list)
    shows: Callable[[Principal], bool] = lambda p: True


def _perm(key: str) -> Callable[[Principal], bool]:
    return lambda p: p.can(key)


def _approver(p: Principal) -> bool:
    from app.services.auth import _asset_approver

    return p.approves_leave or p.can("assets.approve") or _asset_approver(p.user)


def _approvals_text(p: Principal) -> str:
    if p.is_admin:
        return "Leave requests and asset hand-overs that wait for a decision. You can approve any step."
    step = _STEP_NAMES.get(p.leave_step or "")
    if step:
        return f"Leave requests that wait for your approval as {step}, and asset hand-overs you approve."
    return "Asset hand-overs and transfers that wait for your approval."


_STOPS: list[_Stop] = [
    # an employee's own login
    _Stop(
        "/me",
        "Your dashboard",
        "Menu, Dashboard",
        "Your leave balance, your last leave and anything that needs your attention.",
        ["How many days of annual leave you have left", "Your next company ticket"],
        _perm("self.view"),
    ),
    _Stop(
        "/me/leave",
        "My leave",
        "Menu, My leave",
        "Every leave you have taken and every request you have sent, with where it is in the approval.",
        ["Press Apply for leave to send a new request", "Cancel a request while it is still waiting"],
        _perm("self.view"),
    ),
    _Stop(
        "/me/team",
        "My team",
        "Menu, My team",
        "The people you head. Their leave requests come to you first.",
        ["Approve or reject their requests", "Record a leave for one of them"],
        _perm("team.leaves"),
    ),
    _Stop(
        "/me/assets",
        "My assets",
        "Menu, My assets",
        "The laptop, phone, SIM card, car or other company things given to you.",
        ["Open one to see its details", "Ask to hand it back when you no longer need it"],
        _perm("self.view"),
    ),
    _Stop(
        "/me/documents",
        "Passports and IDs",
        "Menu, Passports & IDs",
        "Your passport, ID and visa with their expiry dates, so you know when to renew.",
        [],
        _perm("self.view"),
    ),
    _Stop(
        "/me/details",
        "My details",
        "Menu, My details",
        "Your job, visa, personal and bank details as HR has them. Tell HR if something is wrong.",
        [],
        _perm("self.view"),
    ),
    # office roles
    _Stop(
        "/dashboard",
        "Dashboard",
        "Menu, Dashboard",
        "The headcount, who is on leave today, what waits for approval and documents about to expire.",
        [
            "Click a number to open the list behind it",
            "The filters at the top choose the country, company and division",
        ],
        _perm("dashboard.view"),
    ),
    _Stop("/approvals", "Approvals", "Menu, Approvals", "", [], _approver),
    _Stop(
        "/employees",
        "Employees",
        "Menu, People, then Employees",
        "Everyone in the company. Type a name or code to find a person.",
        [
            "Open a person for their leave balance, documents, assets and history",
            "Group the list and export it to Excel",
        ],
        _perm("employees.view"),
    ),
    _Stop(
        "/celebrations",
        "Celebrations",
        "Menu, People, then Celebrations",
        "Birthdays and work anniversaries coming up.",
        [],
        _perm("employees.view"),
    ),
    _Stop(
        "/missing-data",
        "Missing data",
        "Menu, People, then Missing data",
        "Details still missing for each person, and an Excel sheet to fill them in all at once.",
        [],
        _perm("employees.edit"),
    ),
    _Stop(
        "/heads",
        "Heads of department",
        "Menu, People, then Heads of department",
        "Who heads whom. A head approves their team's leave first.",
        [],
        _perm("team.assign"),
    ),
    _Stop(
        "/leaves",
        "Leaves",
        "Menu, Leave & pay, then Leaves",
        "Every leave, planned, running and past, with its approvals.",
        ["Record a leave from the paper form", "Print a leave form"],
        _perm("leaves.view"),
    ),
    _Stop(
        "/leave-salary",
        "Leave salary",
        "Menu, Leave & pay, then Leave salary",
        "Leave salary paid and due for each person.",
        [],
        _perm("employees.view"),
    ),
    _Stop(
        "/visit-visas",
        "Visit visas",
        "Menu, Visas, then Visit visas",
        "People on a visit visa, how many days they have left, and making them an employee.",
        [],
        _perm("visas.manage"),
    ),
    _Stop(
        "/cancelled",
        "Cancelled visas",
        "Menu, Visas, then Cancelled visas",
        "People who have left, with their final settlement details.",
        [],
        _perm("visas.manage"),
    ),
    _Stop(
        "/documents",
        "Passports and IDs",
        "Menu, Documents, then Passports & IDs",
        "Passports, IDs and visas by expiry date. The ones to renew come first.",
        ["Mark a document as renewed with its new date"],
        _perm("documents.view"),
    ),
    _Stop(
        "/folders",
        "Document folders",
        "Menu, Documents, then Document folders",
        "The scanned documents of every employee and visit visa person.",
        [],
        _perm("files.view"),
    ),
    _Stop(
        "/assets",
        "Assets",
        "Menu, Company, then Assets",
        "Laptops, phones, SIM cards, cars and number plates, and who has them.",
        ["Give an asset to a person, or take it back", "Renew car documents with the new scan"],
        _perm("assets.view"),
    ),
    _Stop(
        "/accommodation",
        "Accommodation",
        "Menu, Company, then Accommodation",
        "Company rooms and beds, who stays where, and tenancy contracts to renew.",
        [],
        _perm("employees.view"),
    ),
    _Stop(
        "/licenses",
        "Trade licenses",
        "Menu, Company, then Trade licenses",
        "Each company's trade license and its documents, with renewal dates.",
        [],
        _perm("licenses.view"),
    ),
    _Stop(
        "/reports",
        "Reports",
        "Menu, Company, then Reports",
        "Monthly and yearly Excel reports, including air tickets for accounts.",
        [],
        _perm("reports.view"),
    ),
    _Stop(
        "/settings/users",
        "Users",
        "Settings at the bottom of the menu, then Users",
        "Every login. Add one, set its role and leave approval, and send login details or a reset link.",
        ["Assign a role before you email someone their login details"],
        lambda p: p.is_admin,
    ),
    _Stop(
        "/settings/roles",
        "Roles and permissions",
        "Settings at the bottom of the menu, then Roles & permissions",
        "What each role can see and change. You can add your own roles.",
        [],
        lambda p: p.is_admin,
    ),
]

_SETTINGS = _Stop(
    "/settings/details",
    "Settings",
    "Settings, at the bottom of the menu",
    "Your details, your password and the look of the app (light or dark).",
    ["Change your password here at any time"],
)
_SELF_SETTINGS = _Stop(
    "/settings/details",
    "Settings",
    "Settings, at the bottom of the menu",
    "Your login, your password and the look of the app (light or dark).",
    [],
)


def steps_for(p: Principal) -> S.TourOut:
    stops = [s for s in _STOPS if s.shows(p)]
    stops.append(_SELF_SETTINGS if p.user.employee_id and p.can("self.view") else _SETTINGS)
    role = p.user.role.name
    out = [
        S.TourStep(
            path=s.path,
            title=s.title,
            where=s.where,
            text=_approvals_text(p) if s.path == "/approvals" else s.text,
            points=s.points,
        )
        for s in stops
    ]
    intro = (
        "A short tour of what you can do in HRMS Sabin."
        if p.user.role.key == ADMIN_ROLE
        else f"A short tour of what you can do in HRMS Sabin as {role}."
    )
    return S.TourOut(intro=intro, steps=out)


def mark_seen(db: Session, user: User) -> None:
    if user.tour_seen_at is None:
        user.tour_seen_at = now_utc()
    db.commit()
