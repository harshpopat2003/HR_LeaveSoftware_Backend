"""Salary increments (S, 2026-12-14): HR, Manager or Finance record an increment on the employee page with its
date and 1 to 3 documents. The newest increment date becomes employees.last_increment_date.
Permission increments.manage (administrator, manager, hr, finance).

Revision ID: 0041
Revises: 0040
"""

import sqlalchemy as sa

from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "employee_increments",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("employees.id", ondelete="CASCADE"), nullable=False),
        sa.Column("increment_date", sa.Date(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(10), nullable=False, server_default="uploading"),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('uploading', 'ready')", name="ck_employee_increments_status"),
    )
    op.create_index("ix_employee_increments_employee", "employee_increments", ["employee_id"])
    op.create_table(
        "increment_files",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "increment_id",
            sa.BigInteger(),
            sa.ForeignKey("employee_increments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(200), nullable=False, unique=True),
        sa.Column("preview_key", sa.String(200)),
        sa.Column("original_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("position BETWEEN 1 AND 3", name="ck_increment_files_position"),
        sa.UniqueConstraint("increment_id", "position", name="uq_increment_files_position"),
    )
    op.execute(
        "INSERT INTO permissions (key, label, group_name) VALUES "
        "('increments.manage', 'Record salary increments with their documents', 'Employees') ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
        "WHERE r.key IN ('administrator', 'manager', 'hr', 'finance') AND p.key = 'increments.manage' "
        "ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DELETE FROM permissions WHERE key = 'increments.manage'")
    op.drop_table("increment_files")
    op.drop_index("ix_employee_increments_employee", "employee_increments")
    op.drop_table("employee_increments")
