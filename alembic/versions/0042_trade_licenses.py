"""Trade licenses (S, 2026-12-14): the group's trade licenses with the documents kept with each (establishment
card, Ejari, insurance, ISO ...), their expiry dates and uploaded copies (renewals keep the older copies).
Permissions licenses.view (administrator, manager, hr, finance) and licenses.manage (administrator, hr).

Revision ID: 0042
Revises: 0041
"""

import sqlalchemy as sa

from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def _tracked() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    ]


def upgrade() -> None:
    op.create_table(
        "licenses",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("ref", sa.String(16), nullable=False, unique=True),
        sa.Column("name", sa.String(150), nullable=False, unique=True),
        sa.Column("kind", sa.String(10), nullable=False, server_default="license"),
        sa.Column("holder", sa.String(150), nullable=False, server_default=""),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        *_tracked(),
        sa.CheckConstraint("kind IN ('license', 'card')", name="ck_licenses_kind"),
    )
    op.create_table(
        "license_documents",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("license_id", sa.BigInteger(), sa.ForeignKey("licenses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column("expiry_date", sa.Date()),
        sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        *_tracked(),
        sa.UniqueConstraint("license_id", "name", name="uq_license_documents_name"),
    )
    op.create_index("ix_license_documents_expiry", "license_documents", ["expiry_date"])
    op.create_table(
        "license_files",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "document_id", sa.BigInteger(), sa.ForeignKey("license_documents.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("expiry_date", sa.Date()),
        sa.Column("storage_key", sa.String(200), nullable=False, unique=True),
        sa.Column("preview_key", sa.String(200)),
        sa.Column("original_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="uploading"),
        sa.Column("uploaded_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('uploading', 'ready')", name="ck_license_files_status"),
    )
    op.create_index("ix_license_files_document", "license_files", ["document_id"])
    op.execute(
        "INSERT INTO permissions (key, label, group_name) VALUES "
        "('licenses.view', 'View trade licenses and their documents', 'Company'), "
        "('licenses.manage', 'Add trade licenses, upload and renew their documents', 'Company') "
        "ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
        "WHERE (r.key IN ('administrator', 'manager', 'hr', 'finance') AND p.key = 'licenses.view') "
        "OR (r.key IN ('administrator', 'hr') AND p.key = 'licenses.manage') ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DELETE FROM permissions WHERE key IN ('licenses.view', 'licenses.manage')")
    op.drop_index("ix_license_files_document", "license_files")
    op.drop_table("license_files")
    op.drop_index("ix_license_documents_expiry", "license_documents")
    op.drop_table("license_documents")
    op.drop_table("licenses")
