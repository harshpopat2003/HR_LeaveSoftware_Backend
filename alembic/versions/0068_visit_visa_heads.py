"""A visit visa person can be a head of department (S, 2026-12-25).

They have no employee record, so their team and the approvals they give point to the visit visa. When they are made an
employee, the app moves both to the employee. Only adds a table and an empty column: nothing existing changes, and the
version running before the update keeps working.

Revision ID: 0068
Revises: 0067
"""

import sqlalchemy as sa

from alembic import op

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "employee_visit_heads",
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True),
        sa.Column(
            "visit_visa_id", sa.BigInteger(), sa.ForeignKey("visit_visas.id", ondelete="CASCADE"), primary_key=True
        ),
    )
    op.create_index("ix_employee_visit_heads_visit_visa_id", "employee_visit_heads", ["visit_visa_id"])
    op.add_column(
        "leave_approvals",
        sa.Column(
            "head_visit_visa_id",
            sa.BigInteger(),
            sa.ForeignKey("visit_visas.id", ondelete="SET NULL", name="fk_leave_approvals_visit_head"),
            nullable=True,
        ),
    )
    op.create_index(
        "ux_leave_approvals_visit_head", "leave_approvals", ["leave_id", "head_visit_visa_id"], unique=True,
        postgresql_where=sa.text("step = 'hod'"),
    )  # fmt: skip
    op.create_check_constraint(
        "ck_leave_approvals_one_head", "leave_approvals", "num_nonnulls(head_id, head_visit_visa_id) <= 1"
    )
    print("0068: a visit visa person can now be a head of department.")


def downgrade() -> None:
    op.drop_constraint("ck_leave_approvals_one_head", "leave_approvals", type_="check")
    op.drop_index("ux_leave_approvals_visit_head", "leave_approvals")
    op.drop_column("leave_approvals", "head_visit_visa_id")
    op.drop_table("employee_visit_heads")
