"""Trade licenses, S 2026-12-14: a note with each upload or renewal, up to 3 more documents with each copy, and
only Manager and Finance (with the System Administrator) see and manage licenses; HR no longer does.

Revision ID: 0043
Revises: 0042
"""

import sqlalchemy as sa

from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("license_files", sa.Column("note", sa.Text(), nullable=False, server_default=""))
    op.create_table(
        "license_extra_files",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("file_id", sa.BigInteger(), sa.ForeignKey("license_files.id", ondelete="CASCADE"), nullable=False),
        sa.Column("storage_key", sa.String(200), nullable=False, unique=True),
        sa.Column("preview_key", sa.String(200)),
        sa.Column("original_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="uploading"),
        sa.Column("uploaded_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('uploading', 'ready')", name="ck_license_extra_files_status"),
    )
    op.create_index("ix_license_extra_files_file", "license_extra_files", ["file_id"])
    op.execute(
        "DELETE FROM role_permissions WHERE role_id IN (SELECT id FROM roles WHERE key = 'hr') "
        "AND permission_id IN (SELECT id FROM permissions WHERE key IN ('licenses.view', 'licenses.manage'))"
    )
    op.execute(
        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
        "WHERE r.key IN ('manager', 'finance') AND p.key IN ('licenses.view', 'licenses.manage') "
        "ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM role_permissions WHERE role_id IN (SELECT id FROM roles WHERE key IN ('manager', 'finance')) "
        "AND permission_id IN (SELECT id FROM permissions WHERE key = 'licenses.manage')"
    )
    op.execute(
        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
        "WHERE r.key = 'hr' AND p.key IN ('licenses.view', 'licenses.manage') ON CONFLICT DO NOTHING"
    )
    op.drop_index("ix_license_extra_files_file", "license_extra_files")
    op.drop_table("license_extra_files")
    op.drop_column("license_files", "note")
