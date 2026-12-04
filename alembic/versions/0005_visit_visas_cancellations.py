"""Visit visa list (people not yet employees) and the cancelled visa list, plus the permission to manage them.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

PERMISSION = ("visas.manage", "Manage visit visas, make employees and cancel visas", "Visas")


def _text(name: str, size: int | None = None) -> sa.Column:
    return sa.Column(name, sa.String(size) if size else sa.Text(), nullable=False, server_default="")


def _tracked() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    ]


def upgrade() -> None:
    op.create_table(
        "visit_visas",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("code", sa.String(20), nullable=False, unique=True),
        sa.Column("full_name", sa.String(200), nullable=False),
        _text("nationality", 60),
        _text("home_state", 60),
        _text("passport_number", 50),
        _text("mobile", 30),
        sa.Column("visa_in_date", sa.Date()),
        sa.Column("visa_expiry_date", sa.Date()),
        sa.Column("visa_status", sa.String(20), nullable=False, server_default="visit_visa"),
        _text("company", 100),
        _text("department", 100),
        _text("designation", 100),
        sa.Column("joining_date", sa.Date()),
        _text("family", 20),
        _text("comments"),
        sa.Column("stage", sa.String(10), nullable=False, server_default="open"),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("employees.id", ondelete="SET NULL")),
        *_tracked(),
        sa.CheckConstraint(
            "visa_status IN ('visit_visa', 'old_company_visa')", name="ck_visit_visas_visa_status"
        ),
        sa.CheckConstraint("stage IN ('open', 'converted', 'cancelled')", name="ck_visit_visas_stage"),
    )
    op.create_index("ix_visit_visas_stage", "visit_visas", ["stage"])
    op.create_table(
        "cancellations",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("source", sa.String(12), nullable=False),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("employees.id", ondelete="SET NULL")),
        sa.Column("visit_visa_id", sa.BigInteger(), sa.ForeignKey("visit_visas.id", ondelete="SET NULL")),
        _text("emp_code", 20),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("date_of_birth", sa.Date()),
        _text("gender", 10),
        _text("marital_status", 20),
        _text("nationality", 60),
        _text("home_state", 60),
        sa.Column("joining_date", sa.Date()),
        _text("company", 100),
        _text("department", 100),
        _text("designation", 100),
        _text("category", 1),
        _text("branch", 60),
        _text("visa_issuance_emirates", 60),
        _text("work_emirates", 60),
        _text("salary_bracket", 30),
        _text("passport_number", 50),
        sa.Column("passport_expiry", sa.Date()),
        _text("emirates_id_number", 50),
        sa.Column("emirates_id_expiry", sa.Date()),
        _text("visa_number", 50),
        _text("visa_file_number", 50),
        _text("visa_sponsor", 150),
        sa.Column("visa_expiry", sa.Date()),
        sa.Column("work_permit_expiry", sa.Date()),
        _text("person_code", 30),
        _text("card_number", 30),
        _text("mobile", 30),
        sa.Column("visa_in_date", sa.Date()),
        _text("visa_status", 20),
        _text("family", 20),
        sa.Column("last_working_day", sa.Date()),
        sa.Column("residence_cancel_date", sa.Date()),
        _text("comments"),
        *_tracked(),
        sa.CheckConstraint("source IN ('visit_visa', 'employee')", name="ck_cancellations_source"),
    )
    op.create_index("ix_cancellations_emp_code", "cancellations", ["emp_code"])
    # The new permission, given to the administrator and HR roles where they already exist.
    key, label, group = PERMISSION
    op.execute(
        sa.text(
            "INSERT INTO permissions (key, label, group_name) VALUES (:k, :l, :g) ON CONFLICT DO NOTHING"
        ).bindparams(k=key, l=label, g=group)
    )
    op.execute(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r, permissions p WHERE r.key IN ('administrator', 'hr') AND p.key = :k "
            "ON CONFLICT DO NOTHING"
        ).bindparams(k=key)
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM role_permissions WHERE permission_id IN (SELECT id FROM permissions WHERE key = :k)"
        ).bindparams(k=PERMISSION[0])
    )
    op.execute(sa.text("DELETE FROM permissions WHERE key = :k").bindparams(k=PERMISSION[0]))
    op.drop_table("cancellations")
    op.drop_table("visit_visas")
