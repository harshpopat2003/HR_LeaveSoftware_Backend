"""Divisions a login sees (S, 2026-12-23), and leave salary and increments under their own headings.

An empty list means every division, so no login changes, except the two managers S named: Sanket (SPE003) sees
Plastic and Sajith (SPE001) sees Trading. If one of these logins is not there yet, set it later on the Users page.

Revision ID: 0057
Revises: 0056
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None

MANAGERS = (("SPE003", "PLASTIC"), ("SPE001", "TRADING"))
GROUPS = (
    ("leave_salary.view", "Leave salary"),
    ("leave_salary.manage", "Leave salary"),
    ("increments.manage", "Increments"),
)


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "divisions", postgresql.ARRAY(sa.String(40)), nullable=False, server_default=sa.text("'{}'::varchar[]")
        ),
    )
    for username, division in MANAGERS:
        op.execute(
            sa.text(
                "UPDATE users SET divisions = ARRAY[CAST(:d AS varchar)] WHERE username = CAST(:u AS citext) "
                "AND role_id IN (SELECT id FROM roles WHERE key = 'manager')"
            ).bindparams(d=division, u=username)
        )
    for key, group in GROUPS:
        op.execute(sa.text("UPDATE permissions SET group_name = :g WHERE key = :k").bindparams(g=group, k=key))


def downgrade() -> None:
    op.execute(
        "UPDATE permissions SET group_name = 'Pay' "
        "WHERE key IN ('leave_salary.view', 'leave_salary.manage', 'increments.manage')"
    )
    op.drop_column("users", "divisions")
