"""The rest of the paper "Employee Detail Form" on employees: emergency numbers, medical alerts, visa type and
place of issuance, home address, pin code / city / country, bank address, documents submitted, dependants.

Revision ID: 0020
Revises: 0019
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

TEXT = [
    ("bank_address", 200),
    ("emergency_contact_1", 60),
    ("emergency_contact_2", 60),
    ("medical_alerts", 300),
    ("visa_type", 60),
    ("visa_issued_at", 60),
    ("home_address", 300),
    ("home_city_country", 150),
    ("documents_submitted", 500),
]


def upgrade() -> None:
    for name, size in TEXT:
        op.add_column("employees", sa.Column(name, sa.String(size), nullable=False, server_default=""))
    op.add_column("employees", sa.Column("dependants", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")))


def downgrade() -> None:
    op.drop_column("employees", "dependants")
    for name, _ in reversed(TEXT):
        op.drop_column("employees", name)
