"""Accommodation rooms (S, 2026-12-16): a room can have a name (Kitchen, Guest room), a note (who has a single
bed) and can be left out of the bed count (GAMA rooms where only our few people are tracked).

Revision ID: 0049
Revises: 0048
"""

import sqlalchemy as sa

from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accommodation_rooms", sa.Column("label", sa.String(40), nullable=False, server_default=""))
    op.add_column("accommodation_rooms", sa.Column("notes", sa.String(300), nullable=False, server_default=""))
    op.add_column(
        "accommodation_rooms", sa.Column("count_beds", sa.Boolean(), nullable=False, server_default=sa.text("true"))
    )


def downgrade() -> None:
    op.drop_column("accommodation_rooms", "count_beds")
    op.drop_column("accommodation_rooms", "notes")
    op.drop_column("accommodation_rooms", "label")
