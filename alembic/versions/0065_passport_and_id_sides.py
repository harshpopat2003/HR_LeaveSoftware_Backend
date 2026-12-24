"""Passport front, cover and back; Emirates ID front and back (S, 2026-12-24).

The passport and Emirates ID types already there are renamed to the front. They keep their id and code, so every file
uploaded, its number and expiry, and the reminders stay as they are. The other sides are new types in the same folders
as the front: one file each, without a number or expiry (the front has them), and "if available", so nobody is counted
as missing them. The System Administrator can change all of this on the Document types page.

Revision ID: 0065
Revises: 0064
"""

import sqlalchemy as sa

from alembic import op

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None

# code of the type already there, its name so far, its new name
FRONTS = (
    ("PASSPORT", "Passport copy", "Passport Front"),
    ("EID", "Emirates ID", "Emirates ID Front"),
)
# code, name, code of its front, places after it
SIDES = (
    ("PASSPORT-COVER", "Passport Cover", "PASSPORT", 1),
    ("PASSPORT-BACK", "Passport Back", "PASSPORT", 2),
    ("EID-BACK", "Emirates ID Back", "EID", 1),
)


def _files(bind: sa.Connection) -> list[tuple[object, ...]]:
    """Every uploaded file with its document type, owner, place in the storage, number, dates and version."""
    return [tuple(r) for r in bind.execute(sa.text("SELECT * FROM stored_files ORDER BY id"))]


def upgrade() -> None:
    bind = op.get_bind()
    # nobody can upload during these few milliseconds, so the check at the end compares like with like
    bind.execute(sa.text("LOCK TABLE stored_files IN SHARE MODE"))
    before = _files(bind)
    for code, old, new in FRONTS:
        # a name the System Administrator already changed by hand is left alone
        done = bind.execute(
            sa.text("UPDATE file_types SET name = :new WHERE code = :code AND lower(trim(name)) = lower(:old)"),
            {"new": new, "code": code, "old": old},
        ).rowcount
        print(f"0065: {old} is now {new}" if done else f"0065: {old} not renamed (no type {code} with that name)")
    for code, name, front, after in SIDES:
        done = bind.execute(
            sa.text(
                "INSERT INTO file_types (code, name, for_employee, for_visit_visa, required, multiple, has_number, "
                "has_expiry, is_private, linked_doc, sort_order, is_active) "
                "SELECT CAST(:code AS varchar), CAST(:name AS varchar), f.for_employee, f.for_visit_visa, "
                "false, false, false, false, f.is_private, NULL, f.sort_order + :after, f.is_active "
                "FROM file_types f WHERE f.code = :front "
                "AND NOT EXISTS (SELECT 1 FROM file_types x WHERE x.code = CAST(:code AS varchar) "
                "OR lower(trim(x.name)) = lower(CAST(:name AS varchar)))"
            ),
            {"code": code, "name": name, "front": front, "after": after},
        ).rowcount
        print(
            f"0065: {name} added" if done else f"0065: {name} not added (it is there already, or there is no {front})"
        )
    # S, 2026-12-24: the documents already uploaded must all still be there. If one differs, nothing is changed.
    if _files(bind) != before:
        raise RuntimeError("0065 stopped: the uploaded files are not the same as before. Nothing was changed.")
    for code, _, new in FRONTS:
        n = bind.execute(
            sa.text(
                "SELECT count(*) FROM stored_files f JOIN file_types t ON t.id = f.file_type_id "
                "WHERE t.code = :code AND f.status = 'ready'"
            ),
            {"code": code},
        ).scalar_one()
        print(f"0065: {n} uploaded files kept under {new}")
    print(f"0065: checked, all {len(before)} file records are the same as before")


def downgrade() -> None:
    bind = op.get_bind()
    for code, old, new in FRONTS:
        bind.execute(
            sa.text("UPDATE file_types SET name = :old WHERE code = :code AND name = :new"),
            {"new": new, "code": code, "old": old},
        )
    # a side that already holds files stays: the files are never thrown away
    for code, *_ in SIDES:
        bind.execute(
            sa.text(
                "DELETE FROM file_types t WHERE t.code = :code "
                "AND NOT EXISTS (SELECT 1 FROM stored_files f WHERE f.file_type_id = t.id)"
            ),
            {"code": code},
        )
