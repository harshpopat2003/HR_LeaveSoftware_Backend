"""Accommodation (S, 2026-12-15): a place can be closed (a flat given back, e.g. SHJ Flat 310). Everyone living
there moves to another place; the closed place stays with its tenancy contracts as history.

Revision ID: 0047
Revises: 0046
"""

import sqlalchemy as sa

from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accommodations", sa.Column("closed_on", sa.Date()))
    op.add_column("accommodations", sa.Column("closed_note", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "accommodations",
        sa.Column(
            "moved_to_id",
            sa.BigInteger(),
            sa.ForeignKey("accommodations.id", ondelete="SET NULL", name="fk_accommodations_moved_to"),
        ),
    )


def downgrade() -> None:
    op.drop_column("accommodations", "moved_to_id")
    op.drop_column("accommodations", "closed_note")
    op.drop_column("accommodations", "closed_on")
