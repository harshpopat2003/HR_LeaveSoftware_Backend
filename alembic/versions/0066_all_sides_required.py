"""Passport Cover, Passport Back and Emirates ID Back are mandatory (S, 2026-12-24).

They count as missing until uploaded, like the front. Only the "Required" tick of these three types changes; no
uploaded file is touched.

Revision ID: 0066
Revises: 0065
"""

import sqlalchemy as sa

from alembic import op

revision = "0066"
down_revision = "0065"
branch_labels = None
depends_on = None

SIDES = ("PASSPORT-COVER", "PASSPORT-BACK", "EID-BACK")


def _set(required: bool) -> list[str]:
    sides = sa.bindparam("sides", list(SIDES), expanding=True)
    rows = op.get_bind().execute(
        sa.text(
            "UPDATE file_types SET required = :required WHERE code IN :sides RETURNING name, sort_order"
        ).bindparams(sides),
        {"required": required},
    )
    return [r.name for r in sorted(rows, key=lambda r: r.sort_order)]


def upgrade() -> None:
    print("0066: now required: " + (", ".join(_set(True)) or "none (the three types were not found)"))


def downgrade() -> None:
    _set(False)
