"""The country an employee works in (S, 2026-12-17): UAE, KSA or QATAR. Everyone so far works in the UAE.

Revision ID: 0051
Revises: 0050
"""

import sqlalchemy as sa

from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("employees", sa.Column("country", sa.String(10), nullable=False, server_default="UAE"))
    op.create_index("ix_employees_country", "employees", ["country"])


def downgrade() -> None:
    op.drop_index("ix_employees_country", table_name="employees")
    op.drop_column("employees", "country")
