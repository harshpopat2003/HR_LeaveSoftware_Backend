"""Profile picture (S, 2026-12-12): each login may upload its own picture (optional). The file is in the same
storage as the documents; users.avatar_key is where.

Revision ID: 0035
Revises: 0034
"""

import sqlalchemy as sa

from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("avatar_key", sa.String(200), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "avatar_key")
