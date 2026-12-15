"""Assets (S, 2026-12-15): a "Number plate" category for plates registered in a company's name but not on any
vehicle. Each plate has its expiry date (tracked like the other asset expiries) and an optional scan or photo of
its document.

Revision ID: 0048
Revises: 0047
"""

import json

import sqlalchemy as sa

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def _f(key: str, label: str, type_: str = "text", required: bool = False, alert: bool = False) -> dict:
    return {"key": key, "label": label, "type": type_, "required": required, "alert": alert}


FIELDS = [
    _f("emirate", "Emirate", required=True),
    _f("plateCode", "Plate code"),
    _f("plateNumber", "Plate number", required=True),
    _f("registeredTo", "Registered to (company)", required=True),
    _f("tcfNumber", "TCF number"),
    _f("expiryDate", "Expiry date", "date", required=True, alert=True),
]
# One optional document: the plate card / certificate, or a photo of it. Renewing it asks for the new expiry date.
DOC_SLOTS = [{"key": "plate_document", "label": "Plate document or photo", "expiry_field": "expiryDate"}]


def upgrade() -> None:
    # S, 2026-12-15: plates are listed grouped by the company they are registered to. Any category may name one
    # of its fields to group its list by.
    op.add_column("asset_categories", sa.Column("group_field", sa.String(60), nullable=False, server_default=""))
    op.execute(
        sa.text(
            "INSERT INTO asset_categories (name, code, kind, fields, sort_order, photo_slots, doc_slots, group_field) "
            "SELECT :n, :c, 'item', CAST(:f AS jsonb), COALESCE(MAX(sort_order), 0) + 1, '[]'::jsonb, "
            "CAST(:d AS jsonb), 'registeredTo' "
            "FROM asset_categories ON CONFLICT DO NOTHING"
        ).bindparams(n="Number plate", c="PLT", f=json.dumps(FIELDS), d=json.dumps(DOC_SLOTS))
    )
    op.execute("UPDATE asset_categories SET group_field = 'registeredTo' WHERE code = 'PLT' AND group_field = ''")


def downgrade() -> None:
    op.execute(
        "DELETE FROM asset_categories WHERE code = 'PLT' AND NOT EXISTS "
        "(SELECT 1 FROM assets WHERE assets.category_id = asset_categories.id)"
    )
    op.drop_column("asset_categories", "group_field")
