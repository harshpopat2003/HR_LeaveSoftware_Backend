"""Category C (house help, SPP numbers): same leave and ticket rules as category B.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_employees_category", "employees", type_="check")
    op.create_check_constraint("ck_employees_category", "employees", "category IN ('A', 'B', 'C')")


def downgrade() -> None:
    op.execute("UPDATE employees SET category = 'B' WHERE category = 'C'")
    op.drop_constraint("ck_employees_category", "employees", type_="check")
    op.create_check_constraint("ck_employees_category", "employees", "category IN ('A', 'B')")
