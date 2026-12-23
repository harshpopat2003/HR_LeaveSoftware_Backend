"""The office roles as S approved them on the permission map (S, 2026-12-23).

- Manager, HR and Finance get exactly the permissions below; the HR manager role is made (a role already made by hand
  with that name is used).
- Every role except the System Administrator sees its own details and applies for leave.
- HR no longer approves asset hand-overs: where HR was chosen on an asset category, the HR manager takes its place.
- Sherica (SPE062) becomes HR and Thushara Rajeev HR manager.

What changed is printed, so it can be checked while the migration runs. A new, empty database is left alone: the seed
makes the roles there.

Revision ID: 0059
Revises: 0058
"""

import sqlalchemy as sa

from alembic import op

revision = "0059"
down_revision = "0058"
branch_labels = None
depends_on = None

STAFF = {"dashboard.view", "employees.view", "leaves.view", "team.assign", "documents.view", "documents.edit"}
STAFF |= {"files.view", "files.upload", "assets.view", "assets.manage", "assets.history", "assets.documents"}
STAFF |= {"reports.view", "data.export", "self.view"}
HR = STAFF | {"employees.edit", "visas.manage", "leaves.edit", "files.private"}

ROLES = {
    "manager": STAFF | {"leave_salary.view", "increments.manage", "assets.approve", "licenses.view", "licenses.manage"},
    "hr_manager": HR | {"leave_salary.view", "increments.manage", "assets.approve"},
    "hr": HR,
    "finance": STAFF
    | {"leave_salary.view", "leave_salary.manage", "increments.manage", "assets.approve"}
    | {"licenses.view", "licenses.manage"},
}

# the standard ticks before this migration, for the downgrade
_BOTH = {"dashboard.view", "employees.view", "leaves.view", "data.export", "reports.view", "team.assign"}
_BOTH |= {"increments.manage", "leave_salary.view"}
BEFORE = {
    "manager": _BOTH
    | {"documents.view", "assets.view", "assets.approve", "assets.history", "assets.documents", "files.view"}
    | {"licenses.view", "licenses.manage"},
    "hr": (HR | _BOTH | {"leave_salary.manage"}) - {"self.view"},
    "finance": _BOTH | {"licenses.view", "licenses.manage"},
}

ABOUT = {
    "manager": "Views everyone in their divisions, renews documents, gives out assets and approves hand-overs.",
    "hr_manager": "Everything HR does, and also sees leave salary, handles increments and approves asset hand-overs.",
    "hr": "Enters and edits employees and leaves, and tracks document renewals. "
    "Does not see leave salary or increments.",
    "finance": "Views employees and leaves, records leave salary and increments, renews documents and handles assets.",
}

THUSHARA = "thushara rajeev"
THUSHARA_LOGIN = "thushara@sabinplastic.com"  # the live login (S, 2026-12-23)


def _say(text: str) -> None:
    print(f"  0059: {text}")  # noqa: T201 - S runs this by hand and reads it


def _role(db: sa.Connection, key: str) -> int | None:
    return db.scalar(sa.text("SELECT id FROM roles WHERE key = :k"), {"k": key})


def _set(db: sa.Connection, key: str, wanted: set[str]) -> None:
    """Gives the role exactly these permissions."""
    role = _role(db, key)
    if role is None:
        return
    ids = dict(db.execute(sa.text("SELECT key, id FROM permissions")).tuples().all())
    q = "SELECT p.key FROM role_permissions r JOIN permissions p ON p.id = r.permission_id WHERE r.role_id = :r"
    have = set(db.scalars(sa.text(q), {"r": role}))
    add, drop = sorted(wanted - have), sorted(have - wanted)
    for k in add:
        db.execute(sa.text("INSERT INTO role_permissions VALUES (:r, :p)"), {"r": role, "p": ids[k]})
    for k in drop:
        q = "DELETE FROM role_permissions WHERE role_id = :r AND permission_id = :p"
        db.execute(sa.text(q), {"r": role, "p": ids[k]})
    _say(f"{key}: added {', '.join(add) or 'nothing'}; removed {', '.join(drop) or 'nothing'}")


def _hr_manager(db: sa.Connection) -> int:
    """The HR manager role; one made by hand with this name is kept, with its logins."""
    q = "SELECT id FROM roles WHERE key = 'hr_manager' OR lower(btrim(name)) = 'hr manager' ORDER BY key = 'hr_manager'"
    found = db.scalar(sa.text(q + " DESC LIMIT 1"))
    if found is None:
        q = "INSERT INTO roles (key, name, is_system) VALUES ('hr_manager', 'HR manager', true) RETURNING id"
        _say("made the role HR manager")
        return int(db.scalar(sa.text(q)))
    db.execute(sa.text("UPDATE roles SET key = 'hr_manager', is_system = true WHERE id = :r"), {"r": found})
    _say("used the HR manager role that was already there")
    return int(found)


def _give(db: sa.Connection, who: str, where: str, args: dict[str, str], role: str) -> None:
    """Sets the role of a person's login. A System Administrator login is never changed."""
    q = (
        f"UPDATE users u SET role_id = r.id, role_checked = true FROM roles r WHERE r.key = :role AND ({where}) "  # noqa: S608
        "AND u.role_id NOT IN (SELECT id FROM roles WHERE key = 'administrator') RETURNING u.username"
    )
    done = list(db.scalars(sa.text(q), {**args, "role": role}))
    if done:
        _say(f"{who}: login {', '.join(done)} is now {role}")
    else:
        _say(f"{who}: NO LOGIN FOUND. Choose the role on the Users page.")


def upgrade() -> None:
    db = op.get_bind()
    if _role(db, "hr") is None:  # a new database: the seed makes every role
        return
    manager = _hr_manager(db)
    for key, wanted in ROLES.items():
        _set(db, key, wanted)
        db.execute(sa.text("UPDATE roles SET description = :d WHERE key = :k"), {"d": ABOUT[key], "k": key})
    db.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
            "WHERE r.key <> 'administrator' AND p.key = 'self.view' ON CONFLICT DO NOTHING"
        )
    )
    hr = {"hr": _role(db, "hr"), "m": manager}
    db.execute(
        sa.text(
            "INSERT INTO asset_category_approvers (category_id, role_id) "
            "SELECT category_id, :m FROM asset_category_approvers WHERE role_id = :hr ON CONFLICT DO NOTHING"
        ),
        hr,
    )
    n = db.execute(sa.text("DELETE FROM asset_category_approvers WHERE role_id = :hr"), {"hr": hr["hr"]}).rowcount
    if n:
        _say(f"asset hand-overs: the HR manager approves in place of HR for {n} asset types")
    _give(db, "Sherica (SPE062)", "u.username = CAST('SPE062' AS citext)", {}, "hr")
    where = (
        "u.username = CAST(:login AS citext) OR lower(btrim(u.full_name)) = :name OR u.employee_id IN "
        "(SELECT id FROM employees WHERE :name IN (lower(btrim(first_name || ' ' || last_name)), lower(btrim(legal_name)))) OR u.visit_visa_id IN "
        "(SELECT id FROM visit_visas WHERE lower(btrim(full_name)) = :name)"
    )
    _give(db, "Thushara Rajeev", where, {"name": THUSHARA, "login": THUSHARA_LOGIN}, "hr_manager")


def downgrade() -> None:
    db = op.get_bind()
    if _role(db, "hr") is None:
        return
    move = {"hr": _role(db, "hr"), "m": _role(db, "hr_manager")}
    if move["m"] is not None:
        db.execute(sa.text("UPDATE users SET role_id = :hr WHERE role_id = :m"), move)
        db.execute(sa.text("DELETE FROM roles WHERE id = :m"), {"m": move["m"]})
    for key, wanted in BEFORE.items():
        _set(db, key, wanted)
