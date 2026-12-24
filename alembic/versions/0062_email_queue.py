"""Emails waiting to be sent: leave approvals and the weekly HR email (S, 2026-12-23).

An email is written here together with the change it is about and sent a few seconds later, so a slow or failing
email service never stops a leave from being saved, and a failed email is tried again.

Revision ID: 0062
Revises: 0061
"""

import sqlalchemy as sa

from alembic import op

revision = "0062"
down_revision = "0061"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "email_queue",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("to_address", sa.String(200), nullable=False),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("html", sa.Text(), nullable=False, server_default=""),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("once_key", sa.String(80), unique=True),
        sa.Column("leave_id", sa.BigInteger(), sa.ForeignKey("leave_requests.id", ondelete="CASCADE")),
        sa.Column("step", sa.String(20), nullable=False, server_default=""),
        sa.Column("status", sa.String(10), nullable=False, server_default="waiting"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("next_try_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('waiting', 'sent', 'failed', 'no_address')", name="ck_email_queue_status"),
    )
    op.create_index("ix_email_queue_leave", "email_queue", ["leave_id"])
    op.create_index(
        "ix_email_queue_waiting", "email_queue", ["next_try_at"], postgresql_where=sa.text("status = 'waiting'")
    )


def downgrade() -> None:
    op.drop_table("email_queue")
