"""Who approves is set per person (S, 2026-12-11), apart from the role, which only says what a person can see and
change:
- users.leave_approval: the leave approval this person gives (manager | hr | finance). Filled from the role for the
  logins that have the Manager, HR or Finance role today; S changes it on the Users page. The leave approval
  permissions added in 0030 (and leaves.approve) are removed: approving leave no longer comes from the role.
- asset_categories.approver_id: the one person who approves that category's hand-backs and transfers.
- employees.last_increment_date.

Revision ID: 0031
Revises: 0030
"""

import sqlalchemy as sa

from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

LEAVE_PERMS = ("leaves.approve", "leaves.approve_hr", "leaves.approve_finance")


def upgrade() -> None:
    op.add_column("users", sa.Column("leave_approval", sa.String(20), nullable=True))
    op.create_check_constraint(
        "ck_users_leave_approval", "users", "leave_approval IS NULL OR leave_approval IN ('manager', 'hr', 'finance')"
    )
    op.execute(
        "UPDATE users SET leave_approval = r.key FROM roles r "
        "WHERE r.id = users.role_id AND r.key IN ('manager', 'hr', 'finance')"
    )
    for perm in LEAVE_PERMS:
        op.execute(
            sa.text(
                "DELETE FROM role_permissions WHERE permission_id IN (SELECT id FROM permissions WHERE key = :k)"
            ).bindparams(k=perm)
        )
        op.execute(sa.text("DELETE FROM permissions WHERE key = :k").bindparams(k=perm))
    op.execute(
        "UPDATE roles SET description = 'Views data and dashboards, approves asset hand-overs, sees document expiry.' "
        "WHERE key = 'manager'"
    )
    op.execute("UPDATE roles SET description = 'Views employees, leaves and reports.' WHERE key = 'finance'")
    op.add_column(
        "asset_categories",
        sa.Column(
            "approver_id",
            sa.BigInteger(),
            sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_asset_categories_approver"),
            nullable=True,
        ),
    )
    op.add_column("employees", sa.Column("last_increment_date", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("employees", "last_increment_date")
    op.drop_column("asset_categories", "approver_id")
    op.drop_constraint("ck_users_leave_approval", "users")
    op.drop_column("users", "leave_approval")
    op.execute(
        "INSERT INTO permissions (key, label, group_name) VALUES ('leaves.approve', 'Approve or reject leave', 'Leave') "
        "ON CONFLICT DO NOTHING"
    )
