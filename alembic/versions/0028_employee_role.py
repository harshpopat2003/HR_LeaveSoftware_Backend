"""Employee role (S, 2026-12-11): a login for one employee that sees only their own details and assets, and can
ask to hand back an asset. users.employee_id links the login to the employee. Not rolled out yet.

Revision ID: 0028
Revises: 0027
"""

import sqlalchemy as sa

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "employee_id",
            sa.BigInteger(),
            sa.ForeignKey("employees.id", ondelete="SET NULL", name="fk_users_employee"),
            nullable=True,
        ),
    )
    op.create_index("ux_users_employee", "users", ["employee_id"], unique=True)
    op.execute(
        "INSERT INTO permissions (key, label, group_name) VALUES "
        "('self.view', 'See own details and assets, ask to hand back own assets', 'My account') "
        "ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO roles (key, name, description, is_system) VALUES ('employee', 'Employee', "
        "'An employee''s own login: sees only their own details and assets, and can ask to hand back an asset.', true) "
        "ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO role_permissions (role_id, permission_id) SELECT r.id, p.id FROM roles r, permissions p "
        "WHERE r.key = 'employee' AND p.key = 'self.view' ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    # The role and permission rows are left: removing them would mean deleting the employees' logins, which the
    # activity log still points to. Upgrading again finds them in place.
    op.drop_index("ux_users_employee", "users")
    op.drop_column("users", "employee_id")
