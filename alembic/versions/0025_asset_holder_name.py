"""Assets held by someone who is not an employee (S, 2026-12-10: the owners' personal cars are "self - personal
private - and allocated"). An allocated asset is now with an employee or with a named holder.

Revision ID: 0025
Revises: 0024
"""

import sqlalchemy as sa

from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("holder_name", sa.String(120), nullable=False, server_default=""))
    op.drop_constraint("ck_assets_holder", "assets", type_="check")
    op.create_check_constraint(
        "ck_assets_holder", "assets", "(status = 'assigned') = (employee_id IS NOT NULL OR holder_name <> '')"
    )
    op.create_check_constraint("ck_assets_one_holder", "assets", "employee_id IS NULL OR holder_name = ''")


def downgrade() -> None:
    op.drop_constraint("ck_assets_one_holder", "assets", type_="check")
    op.drop_constraint("ck_assets_holder", "assets", type_="check")
    op.execute("UPDATE assets SET status = 'free' WHERE employee_id IS NULL AND status = 'assigned'")
    op.create_check_constraint("ck_assets_holder", "assets", "(status = 'assigned') = (employee_id IS NOT NULL)")
    op.drop_column("assets", "holder_name")
