"""Accommodation sheet (S, 2026-12-14): beds of a place kept without rooms (outside flats), visit visa people
placed in an accommodation, and people not in the app kept by name.

Revision ID: 0045
Revises: 0044
"""

import sqlalchemy as sa

from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accommodations", sa.Column("beds", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_accommodations_beds", "accommodations", "beds IS NULL OR beds > 0")
    op.add_column("visit_visas", sa.Column("accommodation_id", sa.BigInteger(), nullable=True))
    op.add_column("visit_visas", sa.Column("accommodation_room_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_visit_visas_accommodation", "visit_visas", "accommodations", ["accommodation_id"], ["id"],
        ondelete="SET NULL",
    )  # fmt: skip
    op.create_foreign_key(
        "fk_visit_visas_accommodation_room", "visit_visas", "accommodation_rooms", ["accommodation_room_id"], ["id"],
        ondelete="SET NULL",
    )  # fmt: skip
    op.create_table(
        "accommodation_others",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "accommodation_id", sa.BigInteger(), sa.ForeignKey("accommodations.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("room_id", sa.BigInteger(), sa.ForeignKey("accommodation_rooms.id", ondelete="SET NULL")),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("note", sa.String(200), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    op.create_index("ix_accommodation_others_accommodation_id", "accommodation_others", ["accommodation_id"])


def downgrade() -> None:
    op.drop_table("accommodation_others")
    op.drop_constraint("fk_visit_visas_accommodation_room", "visit_visas", type_="foreignkey")
    op.drop_constraint("fk_visit_visas_accommodation", "visit_visas", type_="foreignkey")
    op.drop_column("visit_visas", "accommodation_room_id")
    op.drop_column("visit_visas", "accommodation_id")
    op.drop_constraint("ck_accommodations_beds", "accommodations", type_="check")
    op.drop_column("accommodations", "beds")
