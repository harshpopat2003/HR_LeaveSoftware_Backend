"""Leave can be saved without a return date (the employee is not back yet).

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # An empty end_date is an open range in the no-overlap rule, so no later leave can be added
    # until the return date is filled in.
    op.alter_column("leave_requests", "end_date", existing_type=sa.Date(), nullable=True)


def downgrade() -> None:
    op.execute("UPDATE leave_requests SET end_date = GREATEST(start_date, CURRENT_DATE) WHERE end_date IS NULL")
    op.alter_column("leave_requests", "end_date", existing_type=sa.Date(), nullable=False)
