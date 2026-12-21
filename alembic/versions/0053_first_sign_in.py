"""First sign-in (S, 2026-12-21).

- users.must_change_password: the password was made by the app or the System Administrator, so the person must
  choose their own before they can use the app.
- users.role_checked: the System Administrator has assigned (or confirmed) the role. Logins made by the import
  command start unchecked, and their login details cannot be emailed until the role is set.
- users.tour_seen_at: when the person finished or skipped the welcome tour. Existing logins count as seen.

Revision ID: 0053
Revises: 0052
"""

import sqlalchemy as sa

from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default=sa.text("false"))
    )
    op.add_column("users", sa.Column("role_checked", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    op.add_column("users", sa.Column("tour_seen_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE users SET tour_seen_at = now()")


def downgrade() -> None:
    op.drop_column("users", "tour_seen_at")
    op.drop_column("users", "role_checked")
    op.drop_column("users", "must_change_password")
