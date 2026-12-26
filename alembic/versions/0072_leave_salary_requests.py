"""Leave salary requests: HR asks, or a leave form says Yes; Finance approves; then the payment is filled in
(S, 2026-12-26).

- a new table, leave_salary_requests. Payments already recorded are not touched.
- a new permission, "Request leave salary", for HR and the HR manager. The System Administrator gets it too.
- a leave that waits for approval now and says Yes gets its request, so nothing asked for is lost. Leaves already
  approved, rejected or cancelled are left as they are.

Only adds, so the version running before the update keeps working.

Revision ID: 0072
Revises: 0071
"""

import sqlalchemy as sa

from alembic import op

revision = "0072"
down_revision = "0071"
branch_labels = None
depends_on = None

KEY = "leave_salary.request"
ROLES = ("administrator", "hr_manager", "hr")
HR_OLD = "Enters and edits employees and leaves, and tracks document renewals. Does not see leave salary or increments."
HR_NEW = (
    "Enters and edits employees and leaves, and tracks document renewals. Asks for leave salary, but does not see "
    "payments or increments."
)


def _describe_hr(old: str, new: str) -> None:
    """Only when nobody changed the text on the Roles page."""
    op.get_bind().execute(
        sa.text("UPDATE roles SET description = :new WHERE key = 'hr' AND description = :old"), {"new": new, "old": old}
    )


def upgrade() -> None:
    op.create_table(
        "leave_salary_requests",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("employees.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("source", sa.String(10), nullable=False),
        sa.Column("leave_id", sa.BigInteger(), sa.ForeignKey("leave_requests.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(10), nullable=False, server_default="waiting"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("decided_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decision_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("closed_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("payment_id", sa.BigInteger(), sa.ForeignKey("leave_salary_payments.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_by", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.CheckConstraint("source IN ('leave', 'hr')", name="ck_leave_salary_requests_source"),
        sa.CheckConstraint(
            "status IN ('waiting', 'approved', 'rejected', 'paid', 'closed')", name="ck_leave_salary_requests_status"
        ),
    )
    op.create_index("ix_leave_salary_requests_employee", "leave_salary_requests", ["employee_id"])
    op.create_index("ix_leave_salary_requests_leave", "leave_salary_requests", ["leave_id"])
    op.create_index("ix_leave_salary_requests_payment", "leave_salary_requests", ["payment_id"])
    op.create_index(
        "ux_leave_salary_requests_open", "leave_salary_requests", ["employee_id"], unique=True,
        postgresql_where=sa.text("status IN ('waiting', 'approved')"),
    )  # fmt: skip
    db = op.get_bind()
    db.execute(
        sa.text(
            "INSERT INTO permissions (key, label, group_name) VALUES (:k, :l, 'Leave salary') ON CONFLICT DO NOTHING"
        ),
        {"k": KEY, "l": "Request leave salary for an employee"},
    )
    given = db.scalars(
        sa.text(
            "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
            "WHERE p.key = :k AND r.key IN :roles ON CONFLICT DO NOTHING "
            "RETURNING (SELECT name FROM roles WHERE id = role_id)"
        ).bindparams(sa.bindparam("roles", expanding=True)),
        {"k": KEY, "roles": list(ROLES)},
    ).all()
    _describe_hr(HR_OLD, HR_NEW)
    # one open request per person: with several waiting leaves that say Yes, the first one that starts
    made = db.execute(
        sa.text(
            "INSERT INTO leave_salary_requests (employee_id, source, leave_id, created_by, updated_by, created_at) "
            "SELECT DISTINCT ON (l.employee_id) l.employee_id, 'leave', l.id, l.requested_by, l.requested_by, "
            "l.created_at FROM leave_requests l JOIN employees e ON e.id = l.employee_id "
            "WHERE l.status = 'pending' AND l.leave_salary_requested AND e.leave_salary_eligible "
            "ORDER BY l.employee_id, l.start_date, l.id"
        )
    ).rowcount
    print(f"0072: 'Request leave salary' given to {', '.join(sorted(given)) or 'no role'}")
    print(f"0072: leave salary requests made from leaves that wait for approval: {made}")


def downgrade() -> None:
    _describe_hr(HR_NEW, HR_OLD)
    op.drop_table("leave_salary_requests")
    op.get_bind().execute(sa.text("DELETE FROM permissions WHERE key = :k"), {"k": KEY})
