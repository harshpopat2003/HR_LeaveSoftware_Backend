"""Asset photos and documents (S, 2026-12-12): photos at each hand-over (given, handed back, transferred), with
photo slots per category (a car has 6: interior front and back seat, exterior front, back, left and right), and
documents kept on the asset (a car's Mulkiya and insurance; a renewal needs the new date and the new scan).
Permission assets.documents (administrator, HR, manager) renews them.

Revision ID: 0036
Revises: 0035
"""

import json

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op
from app.rules.file_rules import CAR_DOC_SLOTS, CAR_PHOTO_SLOTS, DEFAULT_PHOTO_SLOTS

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "asset_categories",
        sa.Column("photo_slots", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column(
        "asset_categories",
        sa.Column("doc_slots", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.execute(
        sa.text("UPDATE asset_categories SET photo_slots = CAST(:s AS jsonb) WHERE kind = 'item'").bindparams(
            s=json.dumps(DEFAULT_PHOTO_SLOTS)
        )
    )
    op.execute(
        sa.text(
            "UPDATE asset_categories SET photo_slots = CAST(:p AS jsonb), doc_slots = CAST(:d AS jsonb) "
            "WHERE code = 'CAR'"
        ).bindparams(p=json.dumps(CAR_PHOTO_SLOTS), d=json.dumps(CAR_DOC_SLOTS))
    )
    op.create_table(
        "asset_files",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("asset_id", sa.BigInteger, sa.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("movement_id", sa.BigInteger, sa.ForeignKey("asset_movements.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("slot", sa.String(60), nullable=False),
        sa.Column("slot_label", sa.String(60), nullable=False, server_default=""),
        sa.Column("is_current", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("storage_key", sa.String(200), nullable=False, unique=True),
        sa.Column("preview_key", sa.String(200)),
        sa.Column("original_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="uploading"),
        sa.Column("doc_number", sa.String(60), nullable=False, server_default=""),
        sa.Column("start_date", sa.Date),
        sa.Column("expiry_date", sa.Date),
        sa.Column("uploaded_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('photo', 'document')", name="ck_asset_files_kind"),
        sa.CheckConstraint("status IN ('uploading', 'ready', 'removed')", name="ck_asset_files_status"),
    )
    op.create_index("ix_asset_files_asset", "asset_files", ["asset_id", "kind"])
    op.create_index("ix_asset_files_movement", "asset_files", ["movement_id"])
    op.execute(
        "INSERT INTO permissions (key, label, group_name) VALUES "
        "('assets.documents', 'Renew asset documents (Mulkiya, insurance) with the new date and scan', 'Assets') "
        "ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
        "WHERE r.key IN ('administrator', 'hr', 'manager') AND p.key = 'assets.documents' ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM role_permissions WHERE permission_id IN (SELECT id FROM permissions WHERE key = 'assets.documents')"
    )
    op.execute("DELETE FROM permissions WHERE key = 'assets.documents'")
    op.drop_table("asset_files")
    op.drop_column("asset_categories", "doc_slots")
    op.drop_column("asset_categories", "photo_slots")
