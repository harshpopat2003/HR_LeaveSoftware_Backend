"""Several roles can approve an asset category (S, 2026-12-11), set only by the System Administrator:
asset_category_approvers (category, role) replaces asset_categories.approver_role_id (kept rows are copied).

Revision ID: 0033
Revises: 0032
"""

import sqlalchemy as sa

from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "asset_category_approvers",
        sa.Column(
            "category_id",
            sa.BigInteger(),
            sa.ForeignKey("asset_categories.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("role_id", sa.BigInteger(), sa.ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
    )
    op.execute(
        "INSERT INTO asset_category_approvers (category_id, role_id) "
        "SELECT id, approver_role_id FROM asset_categories WHERE approver_role_id IS NOT NULL"
    )
    op.drop_column("asset_categories", "approver_role_id")


def downgrade() -> None:
    op.add_column(
        "asset_categories",
        sa.Column(
            "approver_role_id",
            sa.BigInteger(),
            sa.ForeignKey("roles.id", ondelete="SET NULL", name="fk_asset_categories_approver_role"),
            nullable=True,
        ),
    )
    op.execute(
        "UPDATE asset_categories c SET approver_role_id = a.role_id FROM "
        "(SELECT category_id, min(role_id) AS role_id FROM asset_category_approvers GROUP BY category_id) a "
        "WHERE a.category_id = c.id"
    )
    op.drop_table("asset_category_approvers")
