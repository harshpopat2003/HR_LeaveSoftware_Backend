"""Passport with the company, Yes or No, for every employee (S, 2026-12-25).

Everyone who is on leave today has their passport themselves: No. The company has the passport of all others: Yes.
Also No: a leave on which HR wrote that the passport was released and not that it was collected again.
Answers HR already gave (passport_collected, since 0070) stay as they are, and nobody who left is changed.

passport_out_on is for a release date that lies ahead: the passport counts as handed out from that day.

Revision ID: 0071
Revises: 0070
"""

import sqlalchemy as sa

from alembic import op

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None

# On leave: the same days the app uses. HR's dates once the date of rejoining is known, else the requested dates;
# a leave without a return date counts until the person is back.
AWAY = """
    l.status = 'approved'
    AND CASE WHEN l.rejoining_date IS NULL THEN l.start_date
             ELSE coalesce(l.last_working_date + 1, l.start_date) END <= :today
    AND (CASE WHEN l.rejoining_date IS NULL THEN l.end_date ELSE l.rejoining_date - 1 END IS NULL
         OR CASE WHEN l.rejoining_date IS NULL THEN l.end_date ELSE l.rejoining_date - 1 END >= :today)
"""
HANDED_OUT = """
    l.status IN ('approved', 'pending') AND l.passport_released_on IS NOT NULL
    AND l.passport_collected_on IS NULL
"""


def upgrade() -> None:
    op.add_column("employees", sa.Column("passport_out_on", sa.Date(), nullable=True))
    db = op.get_bind()
    today = db.scalar(sa.text("SELECT (now() AT TIME ZONE 'Asia/Dubai')::date"))
    day = {"today": today}
    kept = db.scalar(
        sa.text("SELECT count(*) FROM employees WHERE status = 'active' AND passport_collected IS NOT NULL")
    )
    out = db.execute(
        sa.text(f"""
            UPDATE employees e SET passport_collected = false
            WHERE e.status = 'active' AND e.passport_collected IS NULL AND EXISTS (
                SELECT 1 FROM leave_requests l WHERE l.employee_id = e.id
                AND (({AWAY}) OR ({HANDED_OUT} AND l.passport_released_on <= :today)))
        """),  # noqa: S608 (fixed text)
        day,
    ).rowcount
    here = db.execute(
        sa.text("UPDATE employees SET passport_collected = true WHERE status = 'active' AND passport_collected IS NULL")
    ).rowcount
    db.execute(
        sa.text(f"""
            UPDATE employees e SET passport_out_on = (
                SELECT min(l.passport_released_on) FROM leave_requests l
                WHERE l.employee_id = e.id AND {HANDED_OUT} AND l.passport_released_on > :today)
            WHERE e.status = 'active' AND e.passport_collected
        """),  # noqa: S608 (fixed text)
        day,
    )
    print(f"0071: passport with the company on {today}: {here} Yes, {out} No (on leave), {kept} already answered")


def downgrade() -> None:
    # the answers stay: what HR changed since cannot be told apart from what this migration filled in
    op.drop_column("employees", "passport_out_on")
