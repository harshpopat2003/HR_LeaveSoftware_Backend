"""The Employee Detail Form on visit visa records: filled when the person joins, copied to the employee.

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("visit_visas", sa.Column("joining_form", JSONB, nullable=True))


def downgrade() -> None:
    op.drop_column("visit_visas", "joining_form")
