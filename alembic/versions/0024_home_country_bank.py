"""Home country bank details on employees (S, 2026-12-10): account number, account holder, bank, branch,
IFSC / SWIFT / routing code and currency. Private like the UAE bank details (Admin and HR only).

Revision ID: 0024
Revises: 0023
"""

import sqlalchemy as sa

from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

COLUMNS = [
    ("home_bank_account_no", 40),
    ("home_bank_holder", 120),
    ("home_bank_name", 120),
    ("home_bank_branch", 200),
    ("home_bank_code", 40),
    ("home_bank_currency", 10),
]


def upgrade() -> None:
    for name, size in COLUMNS:
        op.add_column("employees", sa.Column(name, sa.String(size), nullable=False, server_default=""))


def downgrade() -> None:
    for name, _ in reversed(COLUMNS):
        op.drop_column("employees", name)
