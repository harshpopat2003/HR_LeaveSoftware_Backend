"""Employees get a branch (BRANCH column of the master sheet).

Revision ID: 0013
Revises: 0012
"""

import sqlalchemy as sa

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("employees", sa.Column("branch", sa.String(60), nullable=False, server_default=""))


def downgrade() -> None:
    op.drop_column("employees", "branch")
