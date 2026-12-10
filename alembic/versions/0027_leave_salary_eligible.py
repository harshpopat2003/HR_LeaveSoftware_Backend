"""employees.leave_salary_eligible: false for staff who are paid regularly and get no leave salary
(S, 2026-12-10: SPE001, SPE003 and all Emirati staff). Kept on the server; HR can change it per employee.

Revision ID: 0027
Revises: 0026
"""

import sqlalchemy as sa

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "employees", sa.Column("leave_salary_eligible", sa.Boolean(), nullable=False, server_default=sa.true())
    )
    op.execute(
        "UPDATE employees SET leave_salary_eligible = false WHERE upper(emp_no) IN ('SPE001', 'SPE003') "
        "OR upper(btrim(nationality)) LIKE 'EMIRATI%' OR upper(btrim(nationality)) LIKE 'UAE%' "
        "OR upper(btrim(division)) = 'EMIRATI'"
    )


def downgrade() -> None:
    op.drop_column("employees", "leave_salary_eligible")
