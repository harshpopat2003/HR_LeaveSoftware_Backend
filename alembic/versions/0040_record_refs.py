"""Random codes for page addresses (S, 2026-12-12: no counting numbers in the address). Employees, leaves,
visit visas and assets get a 'ref' (10 random letters and digits) that stands for them in links instead of the id.

Revision ID: 0040
Revises: 0039
"""

import secrets

import sqlalchemy as sa

from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None

TABLES = ("employees", "leave_requests", "visit_visas", "assets")
ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # same as models.REF_ALPHABET


def _ref() -> str:
    while True:
        ref = "".join(secrets.choice(ALPHABET) for _ in range(10))
        if not ref.isdigit():  # all digits would read as an id
            return ref


def upgrade() -> None:
    conn = op.get_bind()
    for t in TABLES:
        op.add_column(t, sa.Column("ref", sa.String(16), nullable=True))
        ids = [r[0] for r in conn.execute(sa.text(f"SELECT id FROM {t}"))]  # noqa: S608 - fixed table names
        used: set[str] = set()
        for i in ids:
            ref = _ref()
            while ref in used:
                ref = _ref()
            used.add(ref)
            conn.execute(sa.text(f"UPDATE {t} SET ref = :ref WHERE id = :id"), {"ref": ref, "id": i})  # noqa: S608
        op.alter_column(t, "ref", nullable=False)
        op.create_unique_constraint(f"{t}_ref_key", t, ["ref"])


def downgrade() -> None:
    for t in TABLES:
        op.drop_constraint(f"{t}_ref_key", t)
        op.drop_column(t, "ref")
