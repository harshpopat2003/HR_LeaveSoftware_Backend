"""Login details by email and password reset links (S, 2026-12-18).

- users.initial_password: the password made for a new login (or set by the administrator), kept encrypted until
  the person changes it, so "Send login details" can email it; users.login_sent_at: when that email went out.
- password_resets: one-time reset links (only a hash of the token is stored), valid for 10 minutes.

Revision ID: 0052
Revises: 0051
"""

import sqlalchemy as sa

from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("initial_password", sa.Text()))
    op.add_column("users", sa.Column("login_sent_at", sa.DateTime(timezone=True)))
    op.create_table(
        "password_resets",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("requested_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    op.create_index("ix_password_resets_user", "password_resets", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_password_resets_user", table_name="password_resets")
    op.drop_table("password_resets")
    op.drop_column("users", "login_sent_at")
    op.drop_column("users", "initial_password")
