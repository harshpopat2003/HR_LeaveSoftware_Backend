"""Bank details on employees: payment mode (WPS / Cash / ...), bank name, IBAN or salary card number.

Revision ID: 0019
Revises: 0018
"""

import sqlalchemy as sa

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

COLUMNS = [("bank_mode", 20), ("bank_name", 100), ("bank_iban", 40)]


def upgrade() -> None:
    for name, size in COLUMNS:
        op.add_column("employees", sa.Column(name, sa.String(size), nullable=False, server_default=""))


def downgrade() -> None:
    for name, _ in reversed(COLUMNS):
        op.drop_column("employees", name)
