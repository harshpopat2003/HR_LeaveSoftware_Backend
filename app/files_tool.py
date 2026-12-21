"""Check the file storage and clear uploaded files, for local testing.

    python -m app.files_tool check     # can this computer upload, open and delete a file in the storage?
    python -m app.files_tool clean     # remove every uploaded document and profile picture (asks first)
    python -m app.files_tool move      # put files uploaded before 2026-12-12 into folders named by emp no

Both use the settings in backend/.env, so they work on the storage the app is set to: files on disk
(STORAGE_BACKEND=local) or the R2 bucket (STORAGE_BACKEND=r2).

clean only empties the uploads (documents, asset photos, profile pictures): employees, assets, leaves,
document types and naming patterns stay. Passports & IDs records renewed through an upload keep their new dates.
It refuses a database that is not on this computer, and a bucket whose name does not end in "-dev",
unless --force is given.
"""

import argparse
import shutil
import sys
import urllib.request
import uuid
from collections.abc import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AssetFile, StoredFile, TenancyFile, User
from app.services.storage import BucketStorage, LocalStorage, Storage, get_storage

PREFIXES = ("employees/", "visit_visas/", "users/", "assets/", "accommodation/", "deleted/")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
TEST_BYTES = b"%PDF-1.4\n% hrms storage check\n"


def _http(
    url: str, method: str, data: bytes | None = None, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], bytes]:
    if not url.startswith("https://"):
        raise ValueError("storage links must be https")
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=20) as r:  # noqa: S310 - URL made by our own storage
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def check(storage: Storage, origin: str, say: Callable[[str], None] = print) -> bool:
    """Upload a tiny test file, read it back, open it with a link and delete it. True when all steps work."""
    key = f"users/0/{uuid.uuid4().hex}"
    ok = True

    def step(name: str, good: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and good
        say(f"  {'OK  ' if good else 'FAIL'} {name}{f'  ({detail})' if detail else ''}")

    try:
        if isinstance(storage, LocalStorage):
            say(f"Storage: files on disk in {storage.root}")
            p = storage.path(key)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(TEST_BYTES)
            step("write a test file", True)
        else:
            assert isinstance(storage, BucketStorage)
            say(f"Storage: bucket '{storage.bucket}' at {get_settings().storage_endpoint}")
            target = storage.upload_target(key, "application/pdf", 1024)
            status, _, body = _http(target.url, "PUT", TEST_BYTES, target.headers)
            step(
                "upload with a 5-minute link",
                status in (200, 201),
                f"HTTP {status} {body[:200]!r}" if status >= 300 else "",
            )
            pre_status, pre_headers, _ = _http(
                target.url,
                "OPTIONS",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "PUT",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
            allowed = pre_headers.get("access-control-allow-origin", "")
            step(
                f"browser at {origin} may upload (CORS)",
                pre_status < 300 and allowed in (origin, "*"),
                "" if allowed else f"add {origin} to the bucket's CORS policy",
            )
        step("read the size back", storage.size(key) == len(TEST_BYTES))
        step("read the first bytes", storage.head_bytes(key, 8) == TEST_BYTES[:8])
        url = storage.open_url(key, "application/pdf", "check.pdf", download=False)
        if isinstance(storage, BucketStorage):
            status, _, body = _http(url, "GET")
            step(
                "open with a 5-minute link",
                status == 200 and body == TEST_BYTES,
                f"HTTP {status}" if status != 200 else "",
            )
        else:
            step("make an open link", url.startswith("/api/v1/files/blob/"))
    except (OSError, URLError, ValueError, AssertionError) as e:
        step("storage reachable", False, str(e))
    except Exception as e:  # botocore errors: wrong keys, no such bucket, no access
        step("storage reachable", False, f"{type(e).__name__}: {e}")
    finally:
        try:
            storage.delete(key)
            step("delete the test file", storage.size(key) is None)
        except Exception as e:
            step("delete the test file", False, f"{type(e).__name__}: {e}")
    say("All good." if ok else "Something failed, see above.")
    return ok


def counts(db: Session) -> tuple[int, int]:
    files = db.scalar(select(func.count()).select_from(StoredFile)) or 0
    pictures = db.scalar(select(func.count()).select_from(User).where(User.avatar_key.is_not(None))) or 0
    return files, pictures


def clean(db: Session, storage: Storage) -> tuple[int, int, int]:
    """Delete every uploaded file: the database rows, profile picture keys and the stored objects.
    Returns (files, pictures, objects removed)."""
    files, pictures = counts(db)
    db.execute(update(StoredFile).values(replaces_id=None))
    db.query(StoredFile).delete()
    files += db.query(AssetFile).delete()
    files += db.query(TenancyFile).delete()
    db.execute(update(User).values(avatar_key=None))
    db.commit()
    removed = 0
    if isinstance(storage, LocalStorage):
        for prefix in PREFIXES:
            folder = storage.root / prefix.rstrip("/")
            if folder.is_dir():
                removed += sum(1 for p in folder.rglob("*") if p.is_file())
                shutil.rmtree(folder)
    elif isinstance(storage, BucketStorage):
        pages = storage.client.get_paginator("list_objects_v2")
        for prefix in PREFIXES:
            for page in pages.paginate(Bucket=storage.bucket, Prefix=prefix):
                keys = [{"Key": o["Key"]} for o in page.get("Contents", [])]
                if keys:
                    storage.client.delete_objects(Bucket=storage.bucket, Delete={"Objects": keys, "Quiet": True})
                    removed += len(keys)
    return files, pictures, removed


def move(db: Session, storage: Storage) -> int:
    """Files stored under the old database-id folders (employees/42/...) move to the emp no folders
    (employees/SPE121/...). Safe to run more than once. Returns how many files moved."""
    from app.models import Employee, VisitVisa
    from app.services.files import storage_folder

    moved, old = 0, []
    for f in db.scalars(select(StoredFile).where(StoredFile.status == "ready")).all():
        e = db.get(Employee, f.employee_id) if f.employee_id else None
        v = db.get(VisitVisa, f.visit_visa_id) if f.visit_visa_id and not e else None
        if e is not None:
            folder = storage_folder("employee", e.emp_no, e.id)
        elif v is not None:
            folder = storage_folder("visit_visa", v.code, v.id)
        else:
            continue
        if f.storage_key.startswith(folder + "/"):
            continue
        new_key = f"{folder}/{f.storage_key.rsplit('/', 1)[-1]}"
        storage.copy(f.storage_key, new_key)
        if f.preview_key:
            storage.copy(f.preview_key, f"{new_key}-p")
        old += [f.storage_key] + ([f.preview_key] if f.preview_key else [])
        f.storage_key, f.preview_key = new_key, (f"{new_key}-p" if f.preview_key else None)
        moved += 1
    # profile pictures of employee logins go into the employee's folder too (S, 2026-12-12)
    from app.services.avatars import folder as avatar_folder

    for u in db.scalars(select(User).where(User.avatar_key.is_not(None), User.employee_id.is_not(None))).all():
        prefix = avatar_folder(db, u)
        if u.avatar_key and not u.avatar_key.startswith(prefix):
            new_key = f"{prefix}{u.avatar_key.rsplit('/', 1)[-1]}"
            storage.copy(u.avatar_key, new_key)
            old.append(u.avatar_key)
            u.avatar_key = new_key
            moved += 1
    db.commit()
    for k in old:
        storage.delete(k)
    return moved


def refuse_reason() -> str | None:
    """Why clean should not run on these settings without --force, or None."""
    s = get_settings()
    host = urlsplit(s.database_url.replace("+psycopg", "")).hostname or ""
    if host not in LOCAL_HOSTS:
        return f"the database is on '{host}', not on this computer"
    if s.storage_backend == "r2" and not s.storage_bucket.endswith("-dev"):
        return f"the bucket '{s.storage_bucket}' does not end in '-dev' (it may be the live one)"
    return None


def main() -> None:  # pragma: no cover - thin command line wrapper, check() and clean() are tested
    ap = argparse.ArgumentParser(description="Check the file storage, or remove all uploaded files (local testing).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="upload, open and delete a small test file")
    c.add_argument("--origin", default="http://localhost:5173", help="frontend address to test CORS for")
    k = sub.add_parser("clean", help="remove every uploaded document and profile picture")
    k.add_argument("--yes", action="store_true", help="do not ask before deleting")
    k.add_argument("--force", action="store_true", help="allow a database not on this computer or a non -dev bucket")
    sub.add_parser("move", help="move files from the old id folders into folders named by emp no")
    args = ap.parse_args()

    if args.cmd == "check":
        sys.exit(0 if check(get_storage(), args.origin) else 1)

    from app.db import SessionLocal

    if args.cmd == "move":
        with SessionLocal() as db:
            print(f"Moved {move(db, get_storage())} file(s) into folders named by emp no.")
        return
    why = refuse_reason()
    if why and not args.force:
        sys.exit(f"Not cleaning: {why}. Use --force if you are sure.")
    s = get_settings()
    where = f"bucket '{s.storage_bucket}'" if s.storage_backend == "r2" else f"folder {s.storage_local_dir}"
    with SessionLocal() as db:
        files, pictures = counts(db)
        print(f"This removes {files} uploaded file(s) and {pictures} profile picture(s) from the database")
        print(f"and every uploaded object in the {where}.")
        if not args.yes and input("Type YES to continue: ").strip() != "YES":
            sys.exit("Nothing removed.")
        files, pictures, removed = clean(db, get_storage())
    print(f"Removed {files} file record(s), {pictures} profile picture(s) and {removed} stored object(s).")


if __name__ == "__main__":  # pragma: no cover
    main()
