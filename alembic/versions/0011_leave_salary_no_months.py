"""A leave salary payment can be recorded without its months (the accounts sheet often gives only the
years): period_from and period_to may both be empty.

Revision ID: 0011
Revises: 0010
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("leave_salary_payments", "period_from", nullable=True)
    op.alter_column("leave_salary_payments", "period_to", nullable=True)
    op.create_check_constraint(
        "ck_leave_salary_payments_period_both",
        "leave_salary_payments",
        "(period_from IS NULL) = (period_to IS NULL)",
    )


def downgrade() -> None:
    op.execute("DELETE FROM leave_salary_payments WHERE period_from IS NULL")
    op.drop_constraint("ck_leave_salary_payments_period_both", "leave_salary_payments", type_="check")
    op.alter_column("leave_salary_payments", "period_to", nullable=False)
    op.alter_column("leave_salary_payments", "period_from", nullable=False)
