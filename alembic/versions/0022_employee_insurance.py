"""Medical insurance on employees: category, insurance number and issuer (insurance company).

Revision ID: 0022
Revises: 0021
"""

import sqlalchemy as sa

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

COLUMNS = [("insurance_category", 60), ("insurance_number", 60), ("insurance_issuer", 120)]


def upgrade() -> None:
    for name, size in COLUMNS:
        op.add_column("employees", sa.Column(name, sa.String(size), nullable=False, server_default=""))


def downgrade() -> None:
    for name, _ in reversed(COLUMNS):
        op.drop_column("employees", name)
