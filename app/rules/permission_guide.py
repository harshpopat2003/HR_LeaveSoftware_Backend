"""How the Roles page explains each permission in plain words (S, 2026-12-23): the sections, in reading order, and
for every permission a short title, what it means, and the permissions it cannot work without.

The page shows what this module says, so a new permission is explained here and nowhere else."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Item:
    key: str
    title: str
    help: str
    needs: tuple[str, ...] = ()


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    about: str
    items: tuple[Item, ...]


SECTIONS: tuple[Section, ...] = (
    Section(
        "people",
        "Employees",
        "The employee list and each person's page.",
        (
            Item("dashboard.view", "See the dashboard", "Headcount, who is on leave and what needs attention."),
            Item("employees.view", "See employees", "The employee list, search and each person's page."),
            Item(
                "assets.people",
                "Find people by name only",
                "Search a name on the leave form, or to give out an asset. Shows name, number and designation only.",
            ),
            Item(
                "employees.edit",
                "Add and edit employees",
                "Also shows religion, bank details and the employee detail form.",
                ("employees.view",),
            ),
            Item(
                "visas.manage",
                "Handle visit visas and cancellations",
                "The visit visa list, E-Visa, making someone an employee, and cancelled visas.",
            ),
        ),
    ),
    Section(
        "leave",
        "Leave",
        "Who approves leave is not set here. It is set for each person on the Users page.",
        (
            Item("leaves.view", "See leave", "Every leave and its approvals."),
            Item(
                "leaves.edit",
                "Add and edit leave",
                "Record a leave from the paper form and correct it.",
                ("leaves.view", "employees.view"),
            ),
            Item(
                "leaves.stand_in",
                "Approve in someone's place",
                "Give the approval of a head of department, HR, Finance or the Manager, when they are away.",
                ("leaves.view", "employees.view"),
            ),
            Item(
                "team.assign",
                "Choose heads of department",
                "Pick which employees each head looks after.",
                ("employees.view",),
            ),
        ),
    ),
    Section(
        "leave_salary",
        "Leave salary",
        "Who is paid leave salary and what is due.",
        (
            Item(
                "leave_salary.view",
                "See leave salary",
                "Who is paid, until when, and what is due next.",
                ("employees.view",),
            ),
            Item(
                "leave_salary.manage",
                "Approve and record leave salary",
                "Approve or reject a request, fill in the payment, and record or correct a payment.",
                ("leave_salary.view",),
            ),
            Item(
                "leave_salary.request",
                "Request leave salary",
                "Ask Finance for an employee's leave salary and see where the request stands. No payments are shown.",
                ("employees.view",),
            ),
        ),
    ),
    Section(
        "increments",
        "Increments",
        "Salary increments of each employee.",
        (
            Item(
                "increments.manage",
                "See and record increments",
                "Salary increments, their documents and the last increment date.",
                ("employees.view",),
            ),
        ),
    ),
    Section(
        "documents",
        "Documents",
        "Passports, Emirates IDs, visas and the scanned files.",
        (
            Item("documents.view", "See expiry dates", "When each passport, Emirates ID and visa runs out."),
            Item("documents.edit", "Renew documents", "Enter the new number and expiry date.", ("documents.view",)),
            Item("files.view", "Open document folders", "The scanned files of employees and visit visa people."),
            Item("files.upload", "Upload and remove files", "Add, replace and remove scans.", ("files.view",)),
            Item(
                "files.private",
                "Open private files",
                "Document types ticked Private under Administration, Document types.",
                ("files.view",),
            ),
        ),
    ),
    Section(
        "assets",
        "Assets",
        "Laptops, phones, SIM cards, cars and number plates. A role can be limited to some asset types.",
        (
            Item("assets.view", "See assets", "Every asset, which are free, and who has the rest."),
            Item(
                "assets.manage",
                "Give out and take back assets",
                "Add and edit assets, give a free one to someone, ask for a return or transfer.",
                ("assets.view",),
            ),
            Item(
                "assets.approve",
                "Approve returns and transfers",
                "Only for asset types that have no approver chosen on the Asset categories page.",
                ("assets.view",),
            ),
            Item("assets.history", "See an asset's history", "Everyone who had it before.", ("assets.view",)),
            Item(
                "assets.documents",
                "Renew asset documents",
                "Mulkiya and insurance, with the new date and scan.",
                ("assets.view",),
            ),
        ),
    ),
    Section(
        "company",
        "Company and reports",
        "Trade licenses, reports and Excel downloads.",
        (
            Item("licenses.view", "See trade licenses", "The licenses and their documents."),
            Item("licenses.manage", "Manage trade licenses", "Add, upload and renew.", ("licenses.view",)),
            Item("reports.view", "See reports", "Monthly and yearly reports.", ("employees.view",)),
            Item("data.export", "Download Excel", "Export the lists on screen."),
        ),
    ),
    Section(
        "own",
        "Their own account",
        "For a login made from an employee code: the My pages. A visit visa person with it sees only My team.",
        (
            Item(
                "self.view",
                "See own details and apply for leave",
                "Their own details, leave, assets and documents. Nobody else's.",
            ),
            Item(
                "team.leaves",
                "Approve their team's leave",
                "For a head of department: approve first, and record leave for the team.",
                ("self.view",),
            ),
        ),
    ),
    Section(
        "admin",
        "Administration",
        "Changes how the app works for everyone.",
        (
            Item("users.manage", "Manage logins", "Add, switch off and reset logins."),
            Item("roles.manage", "Manage roles", "This page."),
            Item("rules.edit", "Change leave rules", "Days per year, ticket years and reminder days."),
        ),
    ),
)

ITEMS: dict[str, Item] = {i.key: i for s in SECTIONS for i in s.items}


def is_special(permissions: set[str]) -> bool:
    """An employee's own login with something extra or nothing extra (Employee, Head of department, IT asset handler):
    it has the My pages but no office dashboard."""
    return "self.view" in permissions and "dashboard.view" not in permissions


def how_it_works(permissions: set[str], limited: bool) -> list[tuple[str, str, str]]:
    """For a special role: what to do so that it works, as (text, link label, link)."""
    if not is_special(permissions):
        return []
    out = [
        (
            "Give this role to the person's own login, made from their employee code. They keep the one login."
            + (" A visit visa person can have it too: they see only My team." if "team.leaves" in permissions else ""),
            "Users",
            "/settings/users",
        )
    ]
    if "team.leaves" in permissions:
        out += [
            ("Choose the employees they look after.", "Heads of department", "/heads"),
            ("Leave from those employees comes to them first, then HR and Finance, then the Manager.", "", ""),
        ]
    if "assets.manage" in permissions:
        out.append(
            (
                "Tick the asset types they handle on this role."
                if limited
                else "They handle every asset type. Edit this role to limit it to some types.",
                "",
                "",
            )
        )
        out.append(
            (
                "To let them approve hand-overs, tick this role on each asset type.",
                "Asset categories",
                "/assets/categories",
            )
        )
    if "self.view" in permissions and permissions <= {"self.view", "assets.people"}:
        out.append(("They see only their own details, leave, assets and documents.", "", ""))
    return out
