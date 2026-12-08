"""Leave salary payments can belong to a person on the cancelled visa list (someone who left).

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("leave_salary_payments", "employee_id", nullable=True)
    op.add_column(
        "leave_salary_payments",
        sa.Column("cancellation_id", sa.BigInteger(), sa.ForeignKey("cancellations.id", ondelete="CASCADE")),
    )
    op.create_index("ix_leave_salary_payments_cancellation", "leave_salary_payments", ["cancellation_id"])
    op.create_check_constraint(
        "ck_leave_salary_payments_person",
        "leave_salary_payments",
        "employee_id IS NOT NULL OR cancellation_id IS NOT NULL",
    )


def downgrade() -> None:
    op.execute("DELETE FROM leave_salary_payments WHERE employee_id IS NULL")
    op.drop_constraint("ck_leave_salary_payments_person", "leave_salary_payments", type_="check")
    op.drop_index("ix_leave_salary_payments_cancellation", table_name="leave_salary_payments")
    op.drop_column("leave_salary_payments", "cancellation_id")
    op.alter_column("leave_salary_payments", "employee_id", nullable=False)
