"""Fields from the HR master sheet: full name, date of birth, visa sponsor, visa file number, person code,
home state, religion, family, food preference. Residence visa and work permit (labour card) documents.

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TEXT_COLUMNS = [
    ("legal_name", 200),
    ("visa_sponsor", 150),
    ("visa_file_number", 50),
    ("person_code", 30),
    ("home_state", 60),
    ("religion", 40),
    ("family", 20),
    ("food_preference", 20),
]


def upgrade() -> None:
    for name, size in TEXT_COLUMNS:
        op.add_column("employees", sa.Column(name, sa.String(size), nullable=False, server_default=""))
    op.add_column("employees", sa.Column("date_of_birth", sa.Date(), nullable=True))
    op.drop_constraint("ck_employee_documents_type", "employee_documents", type_="check")
    op.create_check_constraint(
        "ck_employee_documents_type",
        "employee_documents",
        "doc_type IN ('passport', 'emirates_id', 'visit_visa', 'residence_visa', 'work_permit')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM employee_documents WHERE doc_type IN ('residence_visa', 'work_permit')")
    op.drop_constraint("ck_employee_documents_type", "employee_documents", type_="check")
    op.create_check_constraint(
        "ck_employee_documents_type", "employee_documents", "doc_type IN ('passport', 'emirates_id', 'visit_visa')"
    )
    op.drop_column("employees", "date_of_birth")
    for name, _ in reversed(TEXT_COLUMNS):
        op.drop_column("employees", name)
