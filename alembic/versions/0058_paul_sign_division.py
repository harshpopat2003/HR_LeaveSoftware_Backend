"""Paul Clarke (SPE164) sees only the Sign division (S, 2026-12-23).

Apart from 0057, so it also reaches a database that already has 0057. A choice already made for his login on the
Users page is kept. If the login is not there yet or is not a Manager, set it later on the Users page.

Revision ID: 0058
Revises: 0057
"""

from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None

LOGIN = "username = CAST('SPE164' AS citext) AND role_id IN (SELECT id FROM roles WHERE key = 'manager')"


def upgrade() -> None:
    op.execute(
        f"UPDATE users SET divisions = ARRAY[CAST('SIGN' AS varchar)] WHERE {LOGIN} "  # noqa: S608 - fixed text
        "AND divisions = CAST('{}' AS varchar[])"
    )


def downgrade() -> None:
    op.execute(
        f"UPDATE users SET divisions = CAST('{{}}' AS varchar[]) WHERE {LOGIN} "  # noqa: S608 - fixed text
        "AND divisions = ARRAY[CAST('SIGN' AS varchar)]"
    )
