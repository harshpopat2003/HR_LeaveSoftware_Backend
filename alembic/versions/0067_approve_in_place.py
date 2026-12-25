"""Approve a leave in the place of someone else (S, 2026-12-25).

A head of department who goes on leave after a request was made still had to approve it, and only the System
Administrator could do that for them. The new permission lets a role give any approval that is waiting (a head of
department, HR, Finance or the Manager). S gives it to the HR manager.

Revision ID: 0067
Revises: 0066
"""

import sqlalchemy as sa

from alembic import op

revision = "0067"
down_revision = "0066"
branch_labels = None
depends_on = None

KEY = "leaves.stand_in"
ROLES = ("administrator", "hr_manager")


def upgrade() -> None:
    db = op.get_bind()
    db.execute(
        sa.text(
            "INSERT INTO permissions (key, label, group_name) "
            "VALUES (:k, 'Approve leave in the place of someone else', 'Leave') ON CONFLICT (key) DO NOTHING"
        ),
        {"k": KEY},
    )
    given = db.scalars(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
            "WHERE r.key = ANY(:roles) AND p.key = :k ON CONFLICT DO NOTHING "
            "RETURNING (SELECT name FROM roles WHERE id = role_id)"
        ),
        {"k": KEY, "roles": list(ROLES)},
    )
    names = ", ".join(sorted(given))
    print(f"  0067: 'Approve in someone's place' given to {names or 'no role'}")  # noqa: T201 - S runs this by hand


def downgrade() -> None:
    op.get_bind().execute(sa.text("DELETE FROM permissions WHERE key = :k"), {"k": KEY})
