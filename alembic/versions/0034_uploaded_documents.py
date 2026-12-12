"""Uploaded documents (S, 2026-12-12): document types, files in each employee's or visit visa person's folder,
naming patterns, and the permissions files.view / files.upload / files.private. The starting document types are
S's HR folder list.

Revision ID: 0034
Revises: 0033
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op
from app.rules.file_rules import STARTER_TYPES

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

DOC_TYPES = "('passport', 'emirates_id', 'visit_visa', 'residence_visa', 'work_permit')"


def _tracked() -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
    ]


def upgrade() -> None:
    op.create_table(
        "file_types",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("code", sa.String(20), nullable=False, unique=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("for_employee", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("for_visit_visa", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("required", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("multiple", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("has_number", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("has_expiry", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("is_private", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("linked_doc", sa.String(20)),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        *_tracked(),
        sa.CheckConstraint(f"linked_doc IS NULL OR linked_doc IN {DOC_TYPES}", name="ck_file_types_linked_doc"),
    )
    op.create_table(
        "stored_files",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("file_type_id", sa.BigInteger, sa.ForeignKey("file_types.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("employee_id", sa.BigInteger, sa.ForeignKey("employees.id", ondelete="CASCADE")),
        sa.Column("visit_visa_id", sa.BigInteger, sa.ForeignKey("visit_visas.id", ondelete="SET NULL")),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("is_current", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("replaces_id", sa.BigInteger, sa.ForeignKey("stored_files.id", ondelete="SET NULL")),
        sa.Column("doc_number", sa.String(50), nullable=False, server_default=""),
        sa.Column("issue_date", sa.Date),
        sa.Column("expiry_date", sa.Date),
        sa.Column("note", sa.Text, nullable=False, server_default=""),
        sa.Column("reason", sa.String(12), nullable=False, server_default="new"),
        sa.Column("renewed_on", sa.Date),
        sa.Column("storage_key", sa.String(200), nullable=False, unique=True),
        sa.Column("preview_key", sa.String(200)),
        sa.Column("original_name", sa.String(255), nullable=False, server_default=""),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger, nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="uploading"),
        sa.Column("uploaded_on", sa.Date, nullable=False),
        sa.Column("uploaded_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("removed_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("removed_at", sa.DateTime(timezone=True)),
        sa.Column("remove_note", sa.Text, nullable=False, server_default=""),
        sa.CheckConstraint("status IN ('uploading', 'ready', 'removed')", name="ck_stored_files_status"),
        sa.CheckConstraint("employee_id IS NOT NULL OR visit_visa_id IS NOT NULL", name="ck_stored_files_owner"),
        sa.CheckConstraint("reason IN ('new', 'renewal', 'correction')", name="ck_stored_files_reason"),
    )
    op.create_index("ix_stored_files_employee", "stored_files", ["employee_id", "file_type_id"])
    op.create_index("ix_stored_files_visit_visa", "stored_files", ["visit_visa_id", "file_type_id"])
    op.create_index("ix_stored_files_expiry", "stored_files", ["expiry_date"])
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(60), primary_key=True),
        sa.Column("value", JSONB, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    insert = sa.text(
        "INSERT INTO file_types (code, name, for_employee, for_visit_visa, required, multiple, has_number, "
        "has_expiry, is_private, linked_doc, sort_order) VALUES (:code, :name, :emp, :visit, :req, :multi, :num, "
        ":exp, :priv, :link, :sort)"
    )
    for i, (code, name, emp, visit, req, multi, num, exp, priv, link) in enumerate(STARTER_TYPES):
        op.execute(
            insert.bindparams(
                code=code,
                name=name,
                emp=emp,
                visit=visit,
                req=req,
                multi=multi,
                num=num,
                exp=exp,
                priv=priv,
                link=link,
                sort=(i + 1) * 10,
            )
        )
    op.execute(
        "INSERT INTO permissions (key, label, group_name) VALUES "
        "('files.view', 'Open employee and visit visa document folders', 'Documents'), "
        "('files.upload', 'Upload, replace and remove documents', 'Documents'), "
        "('files.private', 'Open private documents', 'Documents') ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
        "WHERE (r.key IN ('administrator', 'hr') AND p.key IN ('files.view', 'files.upload', 'files.private')) "
        "OR (r.key = 'manager' AND p.key = 'files.view') ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM role_permissions WHERE permission_id IN "
        "(SELECT id FROM permissions WHERE key IN ('files.view', 'files.upload', 'files.private'))"
    )
    op.execute("DELETE FROM permissions WHERE key IN ('files.view', 'files.upload', 'files.private')")
    op.drop_table("app_settings")
    op.drop_table("stored_files")
    op.drop_table("file_types")
