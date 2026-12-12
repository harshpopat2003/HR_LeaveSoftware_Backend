"""Tenancy contracts (S, 2026-12-12): an outside accommodation's tenancy contract is uploaded with its expiry date.
A renewal needs the new end date and the new contract; older contracts are kept.

Revision ID: 0037
Revises: 0036
"""

import sqlalchemy as sa

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenancy_files",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column(
            "accommodation_id", sa.BigInteger, sa.ForeignKey("accommodations.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("is_current", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("contract_no", sa.String(60), nullable=False, server_default=""),
        sa.Column("tenancy_start", sa.Date),
        sa.Column("tenancy_end", sa.Date, nullable=False),
        sa.Column("storage_key", sa.String(200), nullable=False, unique=True),
        sa.Column("preview_key", sa.String(200)),
        sa.Column("original_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="uploading"),
        sa.Column("uploaded_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('uploading', 'ready', 'removed')", name="ck_tenancy_files_status"),
    )
    op.create_index("ix_tenancy_files_accommodation", "tenancy_files", ["accommodation_id"])


def downgrade() -> None:
    op.drop_table("tenancy_files")
