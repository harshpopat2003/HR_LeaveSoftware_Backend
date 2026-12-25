"""Every employee can find people by name on the leave form (S, 2026-12-25).

"Find people by name only" (assets.people) was for someone who gives out assets. It now also opens the name search on
the leave form (manager / supervisor), so every role for an employee's own login gets it: Employee, Head of department,
and any role made by hand with the My pages but without the employee list. The office roles search with "See
employees" already.

Revision ID: 0069
Revises: 0068
"""

import sqlalchemy as sa

from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None

KEY = "assets.people"
OLD = ("Find people by name or number to give them an asset (sees nothing else about them)", "Assets")
NEW = ("Find people by name or number only: on the leave form, or to give them an asset", "Employees")


def _describe(text: tuple[str, str]) -> None:
    op.get_bind().execute(
        sa.text("UPDATE permissions SET label = :l, group_name = :g WHERE key = :k"),
        {"l": text[0], "g": text[1], "k": KEY},
    )


def upgrade() -> None:
    _describe(NEW)
    given = op.get_bind().scalars(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
            "WHERE p.key = :k AND EXISTS (SELECT 1 FROM role_permissions x JOIN permissions y ON y.id = x.permission_id "
            "WHERE x.role_id = r.id AND y.key = 'self.view') AND NOT EXISTS (SELECT 1 FROM role_permissions x "
            "JOIN permissions y ON y.id = x.permission_id WHERE x.role_id = r.id AND y.key = 'employees.view') "
            "ON CONFLICT DO NOTHING RETURNING (SELECT name FROM roles WHERE id = role_id)"
        ),
        {"k": KEY},
    )
    names = ", ".join(sorted(given))
    print(f"  0069: 'Find people by name only' given to {names or 'no new role'}")  # noqa: T201 - S runs this by hand


def downgrade() -> None:
    # before this, only a role that gives out assets had a use for it
    op.get_bind().execute(
        sa.text(
            "DELETE FROM role_permissions rp USING permissions p WHERE p.id = rp.permission_id AND p.key = :k "
            "AND NOT EXISTS (SELECT 1 FROM role_permissions x JOIN permissions y ON y.id = x.permission_id "
            "WHERE x.role_id = rp.role_id AND y.key = 'assets.manage')"
        ),
        {"k": KEY},
    )
    _describe(OLD)
