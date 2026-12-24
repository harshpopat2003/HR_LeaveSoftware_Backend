"""Several heads of department per employee (S, 2026-12-24).

Every head approves the leave before HR and Finance, then the Manager. A head who is on leave on the day the leave is
requested is passed over; that is looked at on that day only. Today's heads and approvals are kept: employees.head_id is
copied to employee_heads, and each head's approval now says which head it is from.

employees.head_id itself stays (unused), so the version running before the update keeps working meanwhile.

Revision ID: 0063
Revises: 0062
"""

import sqlalchemy as sa

from alembic import op

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None

# A leave that is waiting now has already gone to HR and Finance without a head who was on leave on the day it was
# requested, or is on leave today. It stays there.
PASSED_OVER = """
INSERT INTO leave_approvals (leave_id, step, head_id, status, note, decided_at)
SELECT lv.id, 'hod', e.head_id, 'skipped', 'Head of department on leave', now()
FROM leave_requests lv
JOIN employees e ON e.id = lv.employee_id AND e.head_id <> e.id
WHERE lv.status = 'pending'
  AND NOT EXISTS (SELECT 1 FROM leave_approvals a WHERE a.leave_id = lv.id AND a.step = 'hod')
  AND EXISTS (
    SELECT 1 FROM leave_requests h
    CROSS JOIN LATERAL (SELECT
      CASE WHEN h.rejoining_date IS NULL THEN h.start_date
           ELSE COALESCE(h.last_working_date + 1, h.start_date) END AS first_day,
      CASE WHEN h.rejoining_date IS NULL THEN COALESCE(h.end_date, 'infinity'::date)
           ELSE h.rejoining_date - 1 END AS last_day) away
    WHERE h.employee_id = e.head_id AND h.status = 'approved'
      AND ((lv.created_at AT TIME ZONE 'Asia/Dubai')::date BETWEEN away.first_day AND away.last_day
        OR (now() AT TIME ZONE 'Asia/Dubai')::date BETWEEN away.first_day AND away.last_day)
  )
"""


def upgrade() -> None:
    op.create_table(
        "employee_heads",
        sa.Column("employee_id", sa.BigInteger(), sa.ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("head_id", sa.BigInteger(), sa.ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True),
        sa.CheckConstraint("employee_id <> head_id", name="ck_employee_heads_other"),
    )
    op.create_index("ix_employee_heads_head_id", "employee_heads", ["head_id"])
    op.execute(
        "INSERT INTO employee_heads (employee_id, head_id) "
        "SELECT id, head_id FROM employees WHERE head_id IS NOT NULL AND head_id <> id"
    )
    op.add_column(
        "leave_approvals",
        sa.Column(
            "head_id",
            sa.BigInteger(),
            sa.ForeignKey("employees.id", ondelete="SET NULL", name="fk_leave_approvals_head"),
            nullable=True,
        ),
    )
    # a waiting leave: the head the employee has now, so that an approval already given still counts; a finished one:
    # the head who gave it
    op.execute(
        "UPDATE leave_approvals a SET head_id = CASE WHEN lv.status = 'pending' THEN COALESCE(e.head_id, u.employee_id) "
        "ELSE COALESCE(u.employee_id, e.head_id) END "
        "FROM leave_requests lv JOIN employees e ON e.id = lv.employee_id, "
        "leave_approvals x LEFT JOIN users u ON u.id = x.decided_by "
        "WHERE a.step = 'hod' AND lv.id = a.leave_id AND x.id = a.id"
    )
    op.drop_constraint("ux_leave_approvals_step", "leave_approvals")
    op.create_index(
        "ux_leave_approvals_step", "leave_approvals", ["leave_id", "step"], unique=True,
        postgresql_where=sa.text("step <> 'hod'"),
    )  # fmt: skip
    op.create_index(
        "ux_leave_approvals_head", "leave_approvals", ["leave_id", "head_id"], unique=True,
        postgresql_where=sa.text("step = 'hod'"),
    )  # fmt: skip
    op.execute(PASSED_OVER)
    copied = op.get_bind().execute(sa.text("SELECT count(*) FROM employee_heads")).scalar()
    print(f"0063: {copied} employees kept their head of department; more heads can now be added.")


def downgrade() -> None:
    # back to one head each: the first one, and one head approval per leave
    op.execute(
        "UPDATE employees e SET head_id = (SELECT min(h.head_id) FROM employee_heads h WHERE h.employee_id = e.id)"
    )
    op.execute(
        "DELETE FROM leave_approvals a USING leave_approvals b "
        "WHERE a.step = 'hod' AND b.step = 'hod' AND a.leave_id = b.leave_id AND a.id > b.id"
    )
    op.drop_index("ux_leave_approvals_head", "leave_approvals")
    op.drop_index("ux_leave_approvals_step", "leave_approvals")
    op.create_unique_constraint("ux_leave_approvals_step", "leave_approvals", ["leave_id", "step"])
    op.drop_column("leave_approvals", "head_id")
    op.drop_table("employee_heads")
