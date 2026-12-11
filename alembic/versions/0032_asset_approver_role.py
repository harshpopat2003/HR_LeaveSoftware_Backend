"""Asset categories are approved by a role, not a person (S, 2026-12-11): asset_categories.approver_role_id replaces
approver_id (from 0031, never filled in).

Revision ID: 0032
Revises: 0031
"""

import sqlalchemy as sa

from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("asset_categories", "approver_id")
    op.add_column(
        "asset_categories",
        sa.Column(
            "approver_role_id",
            sa.BigInteger(),
            sa.ForeignKey("roles.id", ondelete="SET NULL", name="fk_asset_categories_approver_role"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("asset_categories", "approver_role_id")
    op.add_column(
        "asset_categories",
        sa.Column(
            "approver_id",
            sa.BigInteger(),
            sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_asset_categories_approver"),
            nullable=True,
        ),
    )
