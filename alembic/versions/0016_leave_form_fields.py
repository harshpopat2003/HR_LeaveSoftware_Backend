"""Leave application form (paper form "02 NEW LEAVE FORM 2025"): the extra fields HR fills in, and the
Sick and Maternity leave types the form lists.

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

_TEXT = [
    ("contact_home", 40),
    ("contact_alternate", 40),
    ("travel_from", 80),
    ("travel_to", 80),
    ("supervisor_name", 150),
    ("supervisor_designation", 150),
    ("liabilities_note", 300),
]
_DATES = [
    "last_working_date",
    "rejoining_date",
    "departure_date",
    "arrival_date",
    "passport_released_on",
    "passport_collected_on",
]


def upgrade() -> None:
    for name, size in _TEXT:
        op.add_column("leave_requests", sa.Column(name, sa.String(size), nullable=False, server_default=""))
    for name in _DATES:
        op.add_column("leave_requests", sa.Column(name, sa.Date()))
    op.add_column("leave_requests", sa.Column("leave_salary_requested", sa.Boolean()))
    op.add_column("leave_requests", sa.Column("liabilities_outstanding", sa.Boolean()))
    op.add_column(
        "leave_requests",
        sa.Column("alternate_employee_id", sa.BigInteger(), sa.ForeignKey("employees.id", ondelete="SET NULL")),
    )
    op.execute(
        "INSERT INTO leave_types (code, name) VALUES ('sick', 'Sick leave'), ('maternity', 'Maternity leave') "
        "ON CONFLICT (code) DO NOTHING"
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM leave_types WHERE code IN ('sick', 'maternity') "
        "AND NOT EXISTS (SELECT 1 FROM leave_requests r WHERE r.leave_type_id = leave_types.id)"
    )
    op.drop_column("leave_requests", "alternate_employee_id")
    op.drop_column("leave_requests", "liabilities_outstanding")
    op.drop_column("leave_requests", "leave_salary_requested")
    for name in _DATES:
        op.drop_column("leave_requests", name)
    for name, _ in _TEXT:
        op.drop_column("leave_requests", name)
