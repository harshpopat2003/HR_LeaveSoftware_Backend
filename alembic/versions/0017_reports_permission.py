"""Reports section: a "reports.view" permission, given to the System Administrator and HR roles.

Revision ID: 0017
Revises: 0016
"""

import sqlalchemy as sa

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

PERMISSION = ("reports.view", "View and download reports", "Reports")


def upgrade() -> None:
    key, label, group = PERMISSION
    op.execute(
        sa.text(
            "INSERT INTO permissions (key, label, group_name) VALUES (:k, :l, :g) ON CONFLICT DO NOTHING"
        ).bindparams(k=key, l=label, g=group)
    )
    op.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r, permissions p WHERE r.key IN ('administrator', 'hr') AND p.key = :k "
            "ON CONFLICT DO NOTHING"
        ).bindparams(k=key)
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM role_permissions WHERE permission_id IN (SELECT id FROM permissions WHERE key = :k)"
        ).bindparams(k=PERMISSION[0])
    )
    op.execute(sa.text("DELETE FROM permissions WHERE key = :k").bindparams(k=PERMISSION[0]))
