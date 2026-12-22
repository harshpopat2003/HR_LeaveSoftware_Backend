"""Where uploaded files are kept. Two backends with the same calls:
- "r2": a private Cloudflare R2 bucket (S3-compatible). The browser uploads and downloads straight to and from
  the bucket with links that work for 5 minutes, so files never pass through the backend.
- "local": a folder on this computer, for development. The links point at /api/v1/files/blob/<token>, a signed
  token that works the same way.
Nothing here checks permissions: the API does that before asking for a link."""

import contextlib
import re
import shutil
from dataclasses import dataclass
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import jwt

from app.clock import now_utc
from app.config import get_settings
from app.rules.file_rules import LINK_SECONDS

_KEY = re.compile(r"^[a-z0-9_]+(/(?!\.)[A-Za-z0-9_.-]+)+$")  # a part may hold a dot (file.pdf), never start with one
_AUD = "file-link"


@dataclass
class UploadTarget:
    url: str  # absolute (bucket) or starting with /api/v1 (local)
    method: str
    headers: dict[str, str]


def disposition(filename: str, download: bool) -> str:
    kind = "attachment" if download else "inline"
    return f"{kind}; filename=\"{filename}\"; filename*=UTF-8''{quote(filename)}"


class Storage(Protocol):
    def upload_target(self, key: str, content_type: str, max_bytes: int) -> UploadTarget: ...
    def open_url(
        self, key: str, content_type: str, filename: str, download: bool, seconds: int = LINK_SECONDS
    ) -> str: ...
    def size(self, key: str) -> int | None: ...
    def head_bytes(self, key: str, n: int = 16) -> bytes: ...
    def delete(self, key: str) -> None: ...
    def copy(self, src: str, dst: str) -> None: ...


class LocalStorage:
    def __init__(self, root: str) -> None:
        self.root = Path(root).resolve()

    def path(self, key: str) -> Path:
        if not _KEY.match(key):
            raise ValueError("bad storage key")
        return self.root / key

    def _token(self, claims: dict[str, Any], seconds: int = LINK_SECONDS) -> str:
        s = get_settings()
        body = {**claims, "aud": _AUD, "exp": now_utc() + timedelta(seconds=seconds)}
        return jwt.encode(body, s.jwt_secret, algorithm=s.jwt_algorithm)

    def upload_target(self, key: str, content_type: str, max_bytes: int) -> UploadTarget:
        t = self._token({"op": "put", "k": key, "ct": content_type, "max": max_bytes})
        return UploadTarget(f"/api/v1/files/blob/{t}", "PUT", {"Content-Type": content_type})

    def open_url(self, key: str, content_type: str, filename: str, download: bool, seconds: int = LINK_SECONDS) -> str:
        t = self._token({"op": "get", "k": key, "ct": content_type, "fn": filename, "dl": download}, seconds)
        return f"/api/v1/files/blob/{t}"

    @staticmethod
    def read_token(token: str) -> dict[str, Any] | None:
        s = get_settings()
        try:
            claims: dict[str, Any] = jwt.decode(token, s.jwt_secret, algorithms=[s.jwt_algorithm], audience=_AUD)
        except jwt.PyJWTError:
            return None
        return claims if _KEY.match(str(claims.get("k", ""))) else None

    def size(self, key: str) -> int | None:
        p = self.path(key)
        return p.stat().st_size if p.is_file() else None

    def head_bytes(self, key: str, n: int = 16) -> bytes:
        with self.path(key).open("rb") as f:
            return f.read(n)

    def delete(self, key: str) -> None:
        self.path(key).unlink(missing_ok=True)
        with contextlib.suppress(OSError):  # tidy the person's folder once it is empty
            self.path(key).parent.rmdir()

    def copy(self, src: str, dst: str) -> None:
        to = self.path(dst)
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.path(src), to)


class BucketStorage:
    def __init__(self) -> None:
        import boto3
        from botocore.config import Config

        s = get_settings()
        self.bucket = s.storage_bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=s.storage_endpoint,
            aws_access_key_id=s.storage_access_key_id,
            aws_secret_access_key=s.storage_secret_access_key,
            region_name=s.storage_region,
            config=Config(signature_version="s3v4", retries={"max_attempts": 3}),
        )

    def upload_target(self, key: str, content_type: str, max_bytes: int) -> UploadTarget:
        url = self.client.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket, "Key": key, "ContentType": content_type},
            ExpiresIn=LINK_SECONDS,
        )
        return UploadTarget(url, "PUT", {"Content-Type": content_type})

    def open_url(self, key: str, content_type: str, filename: str, download: bool, seconds: int = LINK_SECONDS) -> str:
        url: str = self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentType": content_type,
                "ResponseContentDisposition": disposition(filename, download),
            },
            ExpiresIn=seconds,
        )
        return url

    def size(self, key: str) -> int | None:
        from botocore.exceptions import ClientError

        try:
            return int(self.client.head_object(Bucket=self.bucket, Key=key)["ContentLength"])
        except ClientError:
            return None

    def head_bytes(self, key: str, n: int = 16) -> bytes:
        got = self.client.get_object(Bucket=self.bucket, Key=key, Range=f"bytes=0-{n - 1}")
        data: bytes = got["Body"].read()
        return data

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def copy(self, src: str, dst: str) -> None:
        self.client.copy_object(Bucket=self.bucket, Key=dst, CopySource={"Bucket": self.bucket, "Key": src})


@lru_cache
def get_storage() -> Storage:
    s = get_settings()
    if s.storage_backend == "r2":
        return BucketStorage()
    return LocalStorage(s.storage_local_dir)


def thumb_url(st: "Storage", preview_key: str | None, storage_key: str, content_type: str) -> str | None:
    """The small picture shown in lists: the old separate preview if a file has one, else the photo itself
    (S, 2026-12-22: one copy per file). PDFs have none."""
    if preview_key:
        return st.open_url(preview_key, "image/jpeg", "preview.jpg", False)
    if content_type.startswith("image/"):
        return st.open_url(storage_key, content_type, "photo", False)
    return None
