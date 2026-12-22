"""Visit visa people in logins and as alternate staff (S, 2026-12-22).

- users.visit_visa_id: a login made from a visit visa person's SPV code (username = the code). One login per person.
  When the person is made an employee, the System Administrator removes this login and adds a new one with the
  employee code (S's choice).
- leave_requests.alternate_visit_visa_id: a visit visa person can be the alternate staff on a leave form.

Revision ID: 0055
Revises: 0054
"""

import sqlalchemy as sa

from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("visit_visa_id", sa.BigInteger(), sa.ForeignKey("visit_visas.id", ondelete="SET NULL")),
    )
    op.create_index("ux_users_visit_visa", "users", ["visit_visa_id"], unique=True)
    op.add_column(
        "leave_requests",
        sa.Column("alternate_visit_visa_id", sa.BigInteger(), sa.ForeignKey("visit_visas.id", ondelete="SET NULL")),
    )


def downgrade() -> None:
    op.drop_column("leave_requests", "alternate_visit_visa_id")
    op.drop_index("ux_users_visit_visa", table_name="users")
    op.drop_column("users", "visit_visa_id")
