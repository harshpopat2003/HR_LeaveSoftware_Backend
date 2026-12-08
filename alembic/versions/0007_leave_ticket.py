"""Company ticket on a leave: did the company give a ticket for it, HR's notes, and the air ticket it made.

Revision ID: 0007
Revises: 0006
"""

import sqlalchemy as sa

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

# Tickets already on record are matched to the leave that starts on the ticket date.
LINK_SQL = """
UPDATE air_tickets t SET leave_id = l.id
FROM leave_requests l
WHERE t.leave_id IS NULL AND l.employee_id = t.employee_id AND l.start_date = t.issued_on
  AND l.status IN ('pending', 'approved');
UPDATE leave_requests l SET ticket_provided = true,
  ticket_note = CASE WHEN l.ticket_note = '' THEN t.note ELSE l.ticket_note END
FROM air_tickets t WHERE t.leave_id = l.id AND l.ticket_provided IS NULL;
"""


def upgrade() -> None:
    op.add_column("leave_requests", sa.Column("ticket_provided", sa.Boolean(), nullable=True))
    op.add_column("leave_requests", sa.Column("ticket_note", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "air_tickets",
        sa.Column("leave_id", sa.BigInteger(), sa.ForeignKey("leave_requests.id", ondelete="SET NULL"), nullable=True),
    )
    op.create_index("ux_air_tickets_leave", "air_tickets", ["leave_id"], unique=True)
    op.execute(LINK_SQL)


def downgrade() -> None:
    op.drop_index("ux_air_tickets_leave", table_name="air_tickets")
    op.drop_column("air_tickets", "leave_id")
    op.drop_column("leave_requests", "ticket_note")
    op.drop_column("leave_requests", "ticket_provided")
