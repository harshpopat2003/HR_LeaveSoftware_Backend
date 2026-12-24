"""No leave approval emails to the owners (S, 2026-12-24).

Sachin, Rashi and Satish Gadoya still see and approve leave in the app, but are not emailed when one waits. It is a
choice per login on the Users page ("Email when a leave waits for them"); everyone else keeps getting the emails.

Revision ID: 0064
Revises: 0063
"""

import sqlalchemy as sa

from alembic import op

revision = "0064"
down_revision = "0063"
branch_labels = None
depends_on = None

# Satish's login changed from sabinplastic.com to gama.ae
OWNERS = (
    "sachin.gadoya@sabinplastic.com",
    "rashi.gadoya@sabinplastic.com",
    "satish.gadoya@gama.ae",
    "satish.gadoya@sabinplastic.com",
)


def upgrade() -> None:
    op.add_column("users", sa.Column("leave_emails", sa.Boolean(), nullable=False, server_default=sa.text("true")))
    owners = sa.bindparam("owners", list(OWNERS), expanding=True)
    names = (
        op.get_bind()
        .execute(
            sa.text(
                "UPDATE users SET leave_emails = false WHERE lower(CAST(username AS text)) IN :owners "
                "OR lower(CAST(email AS text)) IN :owners RETURNING full_name"
            ).bindparams(owners)
        )
        .scalars()
        .all()
    )
    print("0064: no leave approval emails to: " + (", ".join(sorted(names)) or "nobody (no owner login found)"))


def downgrade() -> None:
    op.drop_column("users", "leave_emails")
