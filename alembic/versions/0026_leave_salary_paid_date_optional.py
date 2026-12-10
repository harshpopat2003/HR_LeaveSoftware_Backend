"""A leave salary payment may have no paid date (S, 2026-12-10: for some new entries the date is not known,
"don't know so don't mention leave it blank").

Revision ID: 0026
Revises: 0025
"""

from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("leave_salary_payments", "paid_on", nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM leave_salary_payments WHERE paid_on IS NULL")
    op.alter_column("leave_salary_payments", "paid_on", nullable=False)
