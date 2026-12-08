"""Employees get a marital status (MARITAL STATUS column of the master sheet, added Dec 2026).

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("employees", sa.Column("marital_status", sa.String(20), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("employees", "marital_status")
