"""Employee detail form: passport collected, Yes or No (S, 2026-12-25).

The form of a visit visa or E-Visa person is one JSON value (visit_visas.joining_form), so it needs no column there.
This column keeps the answer once the person is made an employee. Empty = not answered.

Revision ID: 0070
Revises: 0069
"""

import sqlalchemy as sa

from alembic import op

revision = "0070"
down_revision = "0069"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("employees", sa.Column("passport_collected", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("employees", "passport_collected")
