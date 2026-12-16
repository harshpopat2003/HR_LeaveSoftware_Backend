"""Visit visa people can hold assets (S, 2026-12-16). Cancelling a visit visa first shows where the person stays
and what they hold; the assets are handed back (approved by a manager) before the visa moves to cancelled visas.

- assets.visit_visa_id: the visit visa person who has it (one holder only: employee, visit visa or a name).
- asset_movements.from_visit_visa_id / to_visit_visa_id: hand-overs with a visit visa person.
- visit_visas.cancel_waiting: the cancel form, kept while the hand-backs wait for approval (null = not waiting).

Revision ID: 0050
Revises: 0049
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None

HOLDER = "(status = 'assigned') = (employee_id IS NOT NULL OR visit_visa_id IS NOT NULL OR holder_name <> '')"
ONE = "num_nonnulls(employee_id, visit_visa_id, NULLIF(holder_name, '')) <= 1"


def upgrade() -> None:
    op.add_column(
        "assets",
        sa.Column("visit_visa_id", sa.BigInteger(), sa.ForeignKey("visit_visas.id", ondelete="RESTRICT",
                                                                  name="fk_assets_visit_visa")),
    )  # fmt: skip
    op.create_index("ix_assets_visit_visa", "assets", ["visit_visa_id"])
    op.drop_constraint("ck_assets_holder", "assets", type_="check")
    op.create_check_constraint("ck_assets_holder", "assets", HOLDER)
    op.drop_constraint("ck_assets_one_holder", "assets", type_="check")
    op.create_check_constraint("ck_assets_one_holder", "assets", ONE)
    for col in ("from_visit_visa_id", "to_visit_visa_id"):
        op.add_column(
            "asset_movements",
            sa.Column(col, sa.BigInteger(), sa.ForeignKey("visit_visas.id", ondelete="SET NULL",
                                                          name=f"fk_asset_movements_{col}")),
        )  # fmt: skip
    op.add_column("visit_visas", sa.Column("cancel_waiting", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("visit_visas", "cancel_waiting")
    for col in ("from_visit_visa_id", "to_visit_visa_id"):
        op.drop_column("asset_movements", col)
    op.drop_constraint("ck_assets_one_holder", "assets", type_="check")
    op.create_check_constraint("ck_assets_one_holder", "assets", "employee_id IS NULL OR holder_name = ''")
    op.drop_constraint("ck_assets_holder", "assets", type_="check")
    op.create_check_constraint(
        "ck_assets_holder", "assets", "(status = 'assigned') = (employee_id IS NOT NULL OR holder_name <> '')"
    )
    op.drop_index("ix_assets_visit_visa", "assets")
    op.drop_column("assets", "visit_visa_id")
