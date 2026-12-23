"""Sajith Kumar (SPE001) sees every division and company (S, 2026-12-23), no longer only Trading (0057).

Apart from 0057, so it also reaches a database that already has 0057.

Revision ID: 0060
Revises: 0059
"""

from alembic import op

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None

LOGIN = "username = CAST('SPE001' AS citext)"


def upgrade() -> None:
    op.execute(f"UPDATE users SET divisions = CAST('{{}}' AS varchar[]) WHERE {LOGIN}")  # noqa: S608 - fixed text
    op.execute(
        f"DELETE FROM user_company_access WHERE user_id IN (SELECT id FROM users WHERE {LOGIN})"  # noqa: S608
    )


def downgrade() -> None:
    op.execute(
        f"UPDATE users SET divisions = ARRAY[CAST('TRADING' AS varchar)] WHERE {LOGIN} "  # noqa: S608 - fixed text
        "AND role_id IN (SELECT id FROM roles WHERE key = 'manager')"
    )
