"""Leave approval by three departments (S, 2026-12-11): Manager, HR and Finance each approve a leave, in any order.
The leave is approved once all three have approved; one rejection rejects it. Adds the Finance role and the HR and
Finance approval permissions; leaves.approve stays the Manager's. Leaves decided before this keep their decision.

Revision ID: 0030
Revises: 0029
"""

import sqlalchemy as sa

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def _grant(role: str, perm: str) -> None:
    op.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
            "WHERE r.key = :role AND p.key = :perm ON CONFLICT DO NOTHING"
        ).bindparams(role=role, perm=perm)
    )


def upgrade() -> None:
    op.create_table(
        "leave_approvals",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("leave_id", sa.BigInteger(), sa.ForeignKey("leave_requests.id", ondelete="CASCADE"), nullable=False),
        sa.Column("step", sa.String(20), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("decided_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("leave_id", "step", name="ux_leave_approvals_step"),
        sa.CheckConstraint("status IN ('approved', 'rejected')", name="ck_leave_approvals_status"),
    )
    op.create_index("ix_leave_approvals_leave_id", "leave_approvals", ["leave_id"])
    op.execute("UPDATE permissions SET label = 'Approve or reject leave as Manager' WHERE key = 'leaves.approve'")
    op.execute(
        "INSERT INTO permissions (key, label, group_name) VALUES "
        "('leaves.approve_hr', 'Approve or reject leave as HR', 'Leave'), "
        "('leaves.approve_finance', 'Approve or reject leave as Finance', 'Leave') ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO roles (key, name, description, is_system) VALUES ('finance', 'Finance', "
        "'Views employees and leaves, and gives the Finance approval on leave.', true) ON CONFLICT DO NOTHING"
    )
    for perm in ("leaves.approve_hr", "leaves.approve_finance"):
        _grant("administrator", perm)
    _grant("hr", "leaves.approve_hr")
    for perm in (
        "dashboard.view",
        "employees.view",
        "leaves.view",
        "leaves.approve_finance",
        "data.export",
        "reports.view",
    ):
        _grant("finance", perm)


def downgrade() -> None:
    # The Finance role and the permissions are left in place (logins may point to them).
    op.drop_index("ix_leave_approvals_leave_id", "leave_approvals")
    op.drop_table("leave_approvals")
    op.execute("UPDATE permissions SET label = 'Approve or reject leave' WHERE key = 'leaves.approve'")
