"""Accommodation (S, 2026-12-11): every employee lives in a company accommodation (a place with rooms of usually
4 to 6 beds; beds per room come later) or an outside one (address, contact number, tenancy contract end date to
renew). employees.accommodation_id / accommodation_room_id say where.

Revision ID: 0029
Revises: 0028
"""

import sqlalchemy as sa

from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "accommodations",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("building", sa.String(length=120), server_default="", nullable=False),
        sa.Column("flat_no", sa.String(length=40), server_default="", nullable=False),
        sa.Column("street", sa.String(length=120), server_default="", nullable=False),
        sa.Column("area", sa.String(length=120), server_default="", nullable=False),
        sa.Column("city", sa.String(length=60), server_default="", nullable=False),
        sa.Column("map_link", sa.String(length=500), server_default="", nullable=False),
        sa.Column("contact_no", sa.String(length=60), server_default="", nullable=False),
        sa.Column("contract_no", sa.String(length=60), server_default="", nullable=False),
        sa.Column("tenancy_start", sa.Date(), nullable=True),
        sa.Column("tenancy_end", sa.Date(), nullable=True),
        sa.Column("notes", sa.Text(), server_default="", nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('company', 'outside')", name="ck_accommodations_kind"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "accommodation_rooms",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("accommodation_id", sa.BigInteger(), nullable=False),
        sa.Column("room_no", sa.String(length=30), nullable=False),
        sa.Column("beds", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("updated_by", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("beds IS NULL OR beds > 0", name="ck_accommodation_rooms_beds"),
        sa.ForeignKeyConstraint(["accommodation_id"], ["accommodations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("accommodation_id", "room_no", name="uq_accommodation_rooms_no"),
    )
    op.add_column("employees", sa.Column("accommodation_id", sa.BigInteger(), nullable=True))
    op.add_column("employees", sa.Column("accommodation_room_id", sa.BigInteger(), nullable=True))
    op.create_index(op.f("ix_employees_accommodation_id"), "employees", ["accommodation_id"], unique=False)
    op.create_index(op.f("ix_employees_accommodation_room_id"), "employees", ["accommodation_room_id"], unique=False)
    op.create_foreign_key(
        "fk_employees_accommodation", "employees", "accommodations", ["accommodation_id"], ["id"], ondelete="SET NULL"
    )
    op.create_foreign_key(
        "fk_employees_accommodation_room",
        "employees",
        "accommodation_rooms",
        ["accommodation_room_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_employees_accommodation_room", "employees", type_="foreignkey")
    op.drop_constraint("fk_employees_accommodation", "employees", type_="foreignkey")
    op.drop_index("ix_employees_accommodation_room_id", table_name="employees")
    op.drop_index("ix_employees_accommodation_id", table_name="employees")
    op.drop_column("employees", "accommodation_room_id")
    op.drop_column("employees", "accommodation_id")
    op.drop_table("accommodation_rooms")
    op.drop_table("accommodations")
