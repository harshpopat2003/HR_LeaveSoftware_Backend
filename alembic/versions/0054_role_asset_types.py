"""A role can be limited to some asset types; people search for giving assets (S, 2026-12-22).

- role_asset_categories: when a role has rows here, its logins see and handle only those asset categories
  (for example the IT person: laptops, mobiles, tablets, keyboard and mouse). No rows = every category.
- Permission assets.people: find a person by name or number when giving or transferring an asset, without
  seeing anything else about them (no employee pages).

Revision ID: 0054
Revises: 0053
"""

import sqlalchemy as sa

from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "role_asset_categories",
        sa.Column("role_id", sa.BigInteger(), sa.ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True),
        sa.Column(
            "category_id", sa.BigInteger(), sa.ForeignKey("asset_categories.id", ondelete="CASCADE"), primary_key=True
        ),
    )
    op.execute(
        "INSERT INTO permissions (key, label, group_name) VALUES ('assets.people', "
        "'Find people by name or number to give them an asset (sees nothing else about them)', 'Assets') "
        "ON CONFLICT (key) DO NOTHING"
    )
    op.execute(
        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
        "WHERE r.key = 'administrator' AND p.key = 'assets.people' ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DELETE FROM permissions WHERE key = 'assets.people'")
    op.drop_table("role_asset_categories")
