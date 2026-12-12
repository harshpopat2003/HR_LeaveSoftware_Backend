"""More asset photos (S, 2026-12-12): a laptop takes 3 photos (front, back, opened); more photos may be added
(cars and laptops up to 6); damage photos are optional, but at least one when the condition is a damage. The
condition picked at a hand-over is kept on the movement.

Revision ID: 0038
Revises: 0037
"""

import json

import sqlalchemy as sa

from alembic import op
from app.rules.file_rules import DEFAULT_PHOTO_SLOTS, EXTRA_PHOTOS_DEFAULT, LAPTOP_PHOTO_SLOTS

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("asset_categories", sa.Column("extra_photos", sa.Integer, nullable=False, server_default="0"))
    op.add_column("asset_movements", sa.Column("condition", sa.String(60)))
    # the laptop gets its 3 photos only if nobody changed its photos yet
    op.execute(
        sa.text(
            "UPDATE asset_categories SET photo_slots = CAST(:p AS jsonb) "
            "WHERE code = 'LAP' AND photo_slots = CAST(:d AS jsonb)"
        ).bindparams(p=json.dumps(LAPTOP_PHOTO_SLOTS), d=json.dumps(DEFAULT_PHOTO_SLOTS))
    )
    op.execute(
        sa.text("UPDATE asset_categories SET extra_photos = :n WHERE code IN ('LAP', 'CAR')").bindparams(
            n=EXTRA_PHOTOS_DEFAULT
        )
    )


def downgrade() -> None:
    op.drop_column("asset_movements", "condition")
    op.drop_column("asset_categories", "extra_photos")
