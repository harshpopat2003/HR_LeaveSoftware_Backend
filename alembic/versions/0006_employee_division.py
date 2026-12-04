"""Division (PLASTIC, TRADING, SIGN, COMMON, ...) on employees, from the master sheet's DIVISION column.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("employees", sa.Column("division", sa.String(40), nullable=False, server_default=""))
    op.create_index("ix_employees_division", "employees", ["division"])


def downgrade() -> None:
    op.drop_index("ix_employees_division", table_name="employees")
    op.drop_column("employees", "division")
