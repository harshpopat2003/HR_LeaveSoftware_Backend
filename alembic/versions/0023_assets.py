"""Assets: categories with their own fields, assets, and the history of hand-overs (returns and transfers are
approved by a manager). Adds the permissions assets.view / manage / approve / history and the starting categories.

Revision ID: 0023
Revises: 0022
"""

import json

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

PERMISSIONS = [
    ("assets.view", "View assets and who has them", "Assets", ("administrator", "hr", "manager")),
    (
        "assets.manage",
        "Add, edit and give out assets; ask for returns and transfers",
        "Assets",
        ("administrator", "hr"),
    ),
    ("assets.approve", "Approve asset returns and transfers", "Assets", ("administrator", "manager")),
    ("assets.history", "See the full history of an asset", "Assets", ("administrator", "hr", "manager")),
]


def _f(label: str, type_: str = "text", required: bool = False, alert: bool = False) -> dict:
    key = "".join(w.capitalize() if i else w for i, w in enumerate(label.lower().replace("/", " ").split()))
    return {"key": key, "label": label, "type": type_, "required": required, "alert": alert}


CATEGORIES = [
    ("Laptop", "LAP", "item", [_f("Specifications"), _f("Serial number")]),
    ("Mobile", "MOB", "item", [_f("Specifications"), _f("IMEI number")]),
    ("Tablet", "TAB", "item", [_f("Specifications"), _f("Serial number")]),
    ("Keyboard and mouse", "KBM", "stock", []),
    ("SIM card", "SIM", "item", [_f("Phone number", required=True), _f("Plan"), _f("Provider")]),
    (
        "Car",
        "CAR",
        "item",
        [
            _f("Plate number", required=True),
            _f("Car model"),
            _f("Year", "number"),
            _f("Chassis number"),
            _f("Mulkiya number"),
            _f("Mulkiya expiry", "date", alert=True),
            _f("Insurance"),
            _f("Insurance expiry", "date", alert=True),
        ],
    ),
]


def _tracked() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
    ]


def upgrade() -> None:
    op.create_table(
        "asset_categories",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("name", sa.String(60), nullable=False, unique=True),
        sa.Column("code", sa.String(10), nullable=False, unique=True),
        sa.Column("kind", sa.String(10), nullable=False, server_default="item"),
        sa.Column("fields", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("stock_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        *_tracked(),
        sa.CheckConstraint("kind IN ('item', 'stock')", name="ck_asset_categories_kind"),
    )
    op.create_table(
        "assets",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column(
            "category_id", sa.BigInteger, sa.ForeignKey("asset_categories.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("code", sa.String(40), nullable=False, unique=True),
        sa.Column("name", sa.String(150), nullable=False, server_default=""),
        sa.Column("details", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(10), nullable=False, server_default="free"),
        sa.Column("employee_id", sa.BigInteger, sa.ForeignKey("employees.id", ondelete="RESTRICT")),
        sa.Column("assigned_on", sa.Date),
        sa.Column("notes", sa.Text, nullable=False, server_default=""),
        *_tracked(),
        sa.CheckConstraint("status IN ('free', 'assigned', 'returned', 'retired')", name="ck_assets_status"),
        sa.CheckConstraint("(status = 'assigned') = (employee_id IS NOT NULL)", name="ck_assets_holder"),
    )
    op.create_index("ix_assets_category", "assets", ["category_id"])
    op.create_index("ix_assets_employee", "assets", ["employee_id"])
    op.create_table(
        "asset_movements",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("asset_id", sa.BigInteger, sa.ForeignKey("assets.id", ondelete="CASCADE")),
        sa.Column(
            "category_id", sa.BigInteger, sa.ForeignKey("asset_categories.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.String(15), nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="done"),
        sa.Column("from_employee_id", sa.BigInteger, sa.ForeignKey("employees.id", ondelete="SET NULL")),
        sa.Column("to_employee_id", sa.BigInteger, sa.ForeignKey("employees.id", ondelete="SET NULL")),
        sa.Column("on_date", sa.Date, nullable=False),
        sa.Column("quantity", sa.Integer, nullable=False, server_default="0"),
        sa.Column("note", sa.Text, nullable=False, server_default=""),
        sa.Column("decided_by", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decision_note", sa.Text, nullable=False, server_default=""),
        *_tracked(),
        sa.CheckConstraint(
            "kind IN ('added', 'assigned', 'returned', 'transferred', 'retired', 'stock')",
            name="ck_asset_movements_kind",
        ),
        sa.CheckConstraint("status IN ('done', 'pending', 'approved', 'rejected')", name="ck_asset_movements_status"),
    )
    op.create_index("ix_asset_movements_asset", "asset_movements", ["asset_id"])
    op.create_index("ix_asset_movements_status", "asset_movements", ["status"])
    for i, (name, code, kind, fields) in enumerate(CATEGORIES):
        op.execute(
            sa.text(
                "INSERT INTO asset_categories (name, code, kind, fields, sort_order) "
                "VALUES (:n, :c, :k, CAST(:f AS jsonb), :s) ON CONFLICT DO NOTHING"
            ).bindparams(n=name, c=code, k=kind, f=json.dumps(fields), s=i + 1)
        )
    for key, label, group, roles in PERMISSIONS:
        op.execute(
            sa.text(
                "INSERT INTO permissions (key, label, group_name) VALUES (:k, :l, :g) ON CONFLICT DO NOTHING"
            ).bindparams(k=key, l=label, g=group)
        )
        op.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
                "WHERE r.key = ANY(:roles) AND p.key = :k ON CONFLICT DO NOTHING"
            ).bindparams(roles=list(roles), k=key)
        )


def downgrade() -> None:
    for key, *_ in PERMISSIONS:
        op.execute(
            sa.text(
                "DELETE FROM role_permissions WHERE permission_id IN (SELECT id FROM permissions WHERE key = :k)"
            ).bindparams(k=key)
        )
        op.execute(sa.text("DELETE FROM permissions WHERE key = :k").bindparams(k=key))
    op.drop_table("asset_movements")
    op.drop_table("assets")
    op.drop_table("asset_categories")
