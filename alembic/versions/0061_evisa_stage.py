"""Visit visas (S, 2026-12-23): a division, and the E-Visa stage between visit visa and employee, where the person
gets their real employee ID. People already on the list keep their stage; their division starts empty.

Revision ID: 0061
Revises: 0060
"""

import sqlalchemy as sa

from alembic import op

revision = "0061"
down_revision = "0060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("visit_visas", sa.Column("division", sa.String(40), nullable=False, server_default=""))
    op.add_column("visit_visas", sa.Column("emp_no", sa.String(20), nullable=False, server_default=""))
    op.add_column("visit_visas", sa.Column("category", sa.String(1), nullable=False, server_default=""))
    op.add_column("visit_visas", sa.Column("country", sa.String(10), nullable=False, server_default="UAE"))
    op.add_column("visit_visas", sa.Column("evisa_on", sa.Date()))
    # people already made employees show their employee ID in the list too
    op.execute(
        "UPDATE visit_visas v SET emp_no = e.emp_no, category = e.category, country = e.country, division = e.division "
        "FROM employees e WHERE e.id = v.employee_id AND v.stage = 'converted'"
    )
    op.drop_constraint("ck_visit_visas_stage", "visit_visas", type_="check")
    op.create_check_constraint(
        "ck_visit_visas_stage", "visit_visas", "stage IN ('open', 'e_visa', 'converted', 'cancelled')"
    )
    op.create_index(
        "uq_visit_visas_evisa_emp_no",
        "visit_visas",
        [sa.text("lower(emp_no)")],
        unique=True,
        postgresql_where=sa.text("stage = 'e_visa'"),
    )


def downgrade() -> None:
    op.drop_index("uq_visit_visas_evisa_emp_no", table_name="visit_visas")
    op.execute("UPDATE visit_visas SET stage = 'open' WHERE stage = 'e_visa'")
    op.drop_constraint("ck_visit_visas_stage", "visit_visas", type_="check")
    op.create_check_constraint("ck_visit_visas_stage", "visit_visas", "stage IN ('open', 'converted', 'cancelled')")
    for name in ("evisa_on", "country", "category", "emp_no", "division"):
        op.drop_column("visit_visas", name)
