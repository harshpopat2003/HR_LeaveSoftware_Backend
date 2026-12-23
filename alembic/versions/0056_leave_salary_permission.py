"""Leave salary gets its own permissions (S, 2026-12-23).

Until now anyone who could view employees saw leave salary, and anyone who could edit employees recorded it. S wants
to choose the roles that see it (Finance, the HR manager). The roles that could do it before keep it, so nobody loses
access on the day this goes live; the System Administrator then unticks it on the Roles page.

Revision ID: 0056
Revises: 0055
"""

from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None

NEW = (
    ("leave_salary.view", "See leave salary: who is paid, until when, and what is due", "Pay", "employees.view"),
    ("leave_salary.manage", "Record and correct leave salary payments", "Pay", "employees.edit"),
)


def upgrade() -> None:
    for key, label, group, before in NEW:
        op.execute(
            f"INSERT INTO permissions (key, label, group_name) VALUES ('{key}', '{label}', '{group}') "  # noqa: S608
            "ON CONFLICT (key) DO NOTHING"
        )
        op.execute(
            "INSERT INTO role_permissions (role_id, permission_id) "  # noqa: S608
            "SELECT rp.role_id, n.id FROM role_permissions rp JOIN permissions o ON o.id = rp.permission_id "
            f"CROSS JOIN permissions n WHERE o.key = '{before}' AND n.key = '{key}' ON CONFLICT DO NOTHING"
        )
    op.execute(
        "UPDATE permissions SET label = 'See and record salary increments with their documents', group_name = 'Pay' "
        "WHERE key = 'increments.manage'"
    )


def downgrade() -> None:
    op.execute("DELETE FROM permissions WHERE key IN ('leave_salary.view', 'leave_salary.manage')")
    op.execute(
        "UPDATE permissions SET label = 'Record salary increments with their documents', group_name = 'Employees' "
        "WHERE key = 'increments.manage'"
    )
