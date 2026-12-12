"""Head of department (S, 2026-12-12): an employee with their own login who approves first the leave of the
employees assigned to them, and can record leave for them (approved by them at once). Then HR and Finance, and the
Manager at the end. Days taken now come from HR's last working and rejoining dates. employees.head_id says who heads an employee; leave_approvals may be 'skipped' when the head of
department is on leave. Permission team.assign (administrator, manager, HR, finance) assigns the employees.

Revision ID: 0039
Revises: 0038
"""

import sqlalchemy as sa

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "employees",
        sa.Column(
            "head_id",
            sa.BigInteger(),
            sa.ForeignKey("employees.id", ondelete="SET NULL", name="fk_employees_head"),
            nullable=True,
        ),
    )
    op.create_index("ix_employees_head_id", "employees", ["head_id"])
    op.drop_constraint("ck_leave_approvals_status", "leave_approvals")
    op.create_check_constraint(
        "ck_leave_approvals_status", "leave_approvals", "status IN ('approved', 'rejected', 'skipped')"
    )
    # days taken come from HR's dates once the employee rejoined (weekends counted, as the rules do by default)
    op.execute(
        "UPDATE leave_requests SET days = GREATEST(0, rejoining_date - COALESCE(last_working_date + 1, start_date)) "
        "WHERE rejoining_date IS NOT NULL"
    )
    op.execute(
        "INSERT INTO permissions (key, label, group_name) VALUES "
        "('team.leaves', 'Approve first and record leave for the employees they head', 'My account'), "
        "('team.assign', 'Assign employees to a head of department', 'Leave') ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO roles (key, name, description, is_system) VALUES ('head_of_department', 'Head of department', "
        "'An employee''s own login that also approves first, and records, leave for the employees they head.', true) "
        "ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
        "WHERE r.key = 'head_of_department' AND p.key IN ('self.view', 'team.leaves') ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
        "WHERE r.key IN ('administrator', 'manager', 'hr', 'finance') AND p.key = 'team.assign' "
        "ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DELETE FROM leave_approvals WHERE status = 'skipped' OR step = 'hod'")
    op.drop_constraint("ck_leave_approvals_status", "leave_approvals")
    op.create_check_constraint("ck_leave_approvals_status", "leave_approvals", "status IN ('approved', 'rejected')")
    op.drop_index("ix_employees_head_id", "employees")
    op.drop_column("employees", "head_id")
