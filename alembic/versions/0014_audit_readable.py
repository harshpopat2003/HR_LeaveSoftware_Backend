"""Readable activity log: who did it (kept even if the login is later deleted) and what it was about.

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

# the same grouping as app.services.audit.area_of, for rows written before this migration
_AREA_SQL = " ".join(
    [
        "WHEN entity = 'user' AND action IN ('login','logout','login_failed','lock','token_reuse','change_password')"
        " THEN 'Sign-in'",
        "WHEN entity IN ('user','role') THEN 'Users and roles'",
        "WHEN entity IN ('employee','department') THEN 'Employees'",
        "WHEN entity = 'employee_document' THEN 'Passports and IDs'",
        "WHEN entity IN ('leave_request','leave_adjustment','leave_type') THEN 'Leaves'",
        "WHEN entity = 'air_ticket' THEN 'Air tickets'",
        "WHEN entity = 'leave_salary_payment' THEN 'Leave salary'",
        "WHEN entity IN ('visit_visa','cancellation') THEN 'Visas'",
        "WHEN entity = 'rule_set' THEN 'Rules'",
    ]
)


def upgrade() -> None:
    op.add_column("audit_log", sa.Column("actor", sa.String(100), nullable=False, server_default=""))
    op.add_column("audit_log", sa.Column("label", sa.String(300), nullable=False, server_default=""))
    op.add_column("audit_log", sa.Column("area", sa.String(40), nullable=False, server_default=""))
    op.create_index("ix_audit_log_action", "audit_log", ["action"])
    op.create_index("ix_audit_log_area", "audit_log", ["area"])
    # the log is append-only (trigger from 0001); switched off just for this one-time fill of the new columns
    op.execute("ALTER TABLE audit_log DISABLE TRIGGER trg_audit_log_append_only")
    op.execute("UPDATE audit_log a SET actor = u.username FROM users u WHERE u.id = a.user_id")
    op.execute(f"UPDATE audit_log SET area = CASE {_AREA_SQL} ELSE 'Other' END")  # noqa: S608 - fixed text, no input
    op.execute("ALTER TABLE audit_log ENABLE TRIGGER trg_audit_log_append_only")


def downgrade() -> None:
    op.drop_index("ix_audit_log_area", table_name="audit_log")
    op.drop_index("ix_audit_log_action", table_name="audit_log")
    op.drop_column("audit_log", "area")
    op.drop_column("audit_log", "label")
    op.drop_column("audit_log", "actor")
