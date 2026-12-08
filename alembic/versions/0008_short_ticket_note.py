"""Shorter note on the assumed tickets from the old leave sheet.

Revision ID: 0008
Revises: 0007
"""

import sqlalchemy as sa

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

OLD = "Company ticket for the yearly break (assumed: not marked in the leave sheet)"
NEW = "Assumed (not in leave sheet)"


def _swap(old: str, new: str) -> None:
    bind = op.get_bind()
    bind.execute(sa.text("UPDATE air_tickets SET note = :new WHERE note = :old"), {"old": old, "new": new})
    bind.execute(
        sa.text("UPDATE leave_requests SET ticket_note = :new WHERE ticket_note = :old"), {"old": old, "new": new}
    )


def upgrade() -> None:
    _swap(OLD, NEW)


def downgrade() -> None:
    _swap(NEW, OLD)
