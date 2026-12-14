"""Accommodation (S, 2026-12-14): the landlord (cheque name) and the in-charge of a place or a room are fields, not
notes.

Revision ID: 0046
Revises: 0045
"""

import sqlalchemy as sa

from alembic import op

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accommodations", sa.Column("landlord", sa.String(200), nullable=False, server_default=""))
    for table in ("accommodations", "accommodation_rooms"):
        op.add_column(table, sa.Column("in_charge", sa.String(120), nullable=False, server_default=""))
        op.add_column(table, sa.Column("in_charge_phone", sa.String(40), nullable=False, server_default=""))


def downgrade() -> None:
    for table in ("accommodations", "accommodation_rooms"):
        op.drop_column(table, "in_charge_phone")
        op.drop_column(table, "in_charge")
    op.drop_column("accommodations", "landlord")
