"""Rules for uploaded documents: what may be uploaded, how big, and how files are named.
All in one place so the frontend only shows what the backend decides (S, 2026-12-10)."""

import re
from dataclasses import dataclass
from datetime import date

MAX_BYTES = 10 * 1024 * 1024  # one document or photo (S, 2026-12-16: 10 MB at most)
PREVIEW_MAX_BYTES = 1024 * 1024  # the small preview the browser makes for a photo
# S, 2026-12-22: keep ONE copy of each file in the bucket, no separate preview; a photo is its own thumbnail
KEEP_PREVIEWS = False
LINK_SECONDS = 300  # upload and open links work for 5 minutes
REMOVE_HOURS = 24  # HR may remove a wrong upload within a day; the System Administrator at any time
EXPIRY_WARN_DAYS = 60  # a document expiring within this many days shows as "expiring"
AVATAR_MAX_BYTES = 512 * 1024  # the browser makes a 256 px square JPEG first, about 20-40 KB
AVATAR_LINK_SECONDS = 12 * 3600  # a profile picture link lasts a working day; signing in again makes a new one

# content type -> file extension. Photos are made smaller (JPEG) in the browser before upload.
CONTENT_TYPES = {
    "application/pdf": "pdf",
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/heic": "heic",
    "image/heif": "heic",
}
ACCEPT_LABEL = "PDF, JPG, PNG, WEBP or HEIC"


def sniff(head: bytes) -> str | None:
    """The real kind of a file from its first bytes (the name or the browser's word is not trusted)."""
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1"):
        return "heic"
    return None


# Naming patterns (S chooses; the System Administrator can change them). Parts are joined by "_"; a part whose
# value is empty is left out, so "EXP-{expiry}" disappears when there is no expiry.
TOKENS = {
    "code": "Emp no (or visit visa code)",
    "name": "Full name",
    "type": "Document code",
    "number": "Document number",
    "expiry": "Expiry date",
    "issued": "Issue date",
    "uploaded": "Upload date",
}
DEFAULT_PATTERNS = {
    "with_expiry": "{code}_{type}_{number}_EXP-{expiry}",
    "without_expiry": "{code}_{type}_{uploaded}",
}
PATTERN_KEYS = tuple(DEFAULT_PATTERNS)
_TOKEN = re.compile(r"\{([a-z]+)\}")


def check_pattern(pattern: str) -> str | None:
    """None when fine, else what is wrong."""
    names = _TOKEN.findall(pattern)
    unknown = [n for n in names if n not in TOKENS]
    if unknown:
        return f"Unknown part {{{unknown[0]}}}. Use: " + ", ".join(f"{{{k}}}" for k in TOKENS)
    if "code" not in names:
        return "The pattern must contain {code} so every file name says whose it is."
    if "type" not in names:
        return "The pattern must contain {type} so every file name says what it is."
    if re.search(r"[^A-Za-z0-9_\-{}]", pattern):
        return "Use only letters, digits, - and _ besides the {parts}."
    return None


def clean(v: str) -> str:
    """Capital letters, digits and '-' only."""
    return re.sub(r"-{2,}", "-", re.sub(r"[^A-Z0-9-]", "-", v.upper())).strip("-")


@dataclass
class NameParts:
    code: str
    name: str
    type: str
    number: str = ""
    expiry: date | None = None
    issued: date | None = None
    uploaded: date | None = None


def file_name(
    pattern: str,
    parts: NameParts,
    ext: str,
    version: int | None = None,
    index: int | None = None,
    replaced_on: date | None = None,
    replaced_label: str = "RENEWED",
) -> str:
    """The name a file is opened and downloaded under. index = the 2nd, 3rd ... current file of a type that holds
    several (adds _2). An older file says when it was replaced and when it expired (S, 2026-12-12):
    ..._EXP-2026-05-01_RENEWED-2026-12-12, or ..._WRONG-FILE-2026-12-12 when it was replaced as a wrong upload;
    version adds _v2 (only to tell two such names apart)."""
    values = {
        "code": parts.code,
        "name": parts.name,
        "type": parts.type,
        "number": parts.number,
        "expiry": parts.expiry.isoformat() if parts.expiry else "",
        "issued": parts.issued.isoformat() if parts.issued else "",
        "uploaded": parts.uploaded.isoformat() if parts.uploaded else "",
    }
    out = []
    for part in pattern.split("_"):
        names = _TOKEN.findall(part)
        if names and not all(values.get(n) for n in names):
            continue
        text = clean(_TOKEN.sub(lambda m: values.get(m.group(1), ""), part))
        if text:
            out.append(text)
    if index:
        out.append(str(index))
    if replaced_on is not None:
        if parts.expiry and "{expiry}" not in pattern:
            out.append(f"EXP-{parts.expiry.isoformat()}")
        out.append(f"{replaced_label}-{replaced_on.isoformat()}")
    if version:
        out.append(f"v{version}")
    return "_".join(out) + "." + ext


def pattern_for(patterns: dict[str, str], has_expiry: bool) -> str:
    return patterns["with_expiry"] if has_expiry else patterns["without_expiry"]


# S's HR folder list (2026-12-12). code, name, employee folder, visit visa folder, required, several files,
# number, expiry, private, linked passport/ID record. "If available", Family and Others are optional.
# Loaded by migration 0034. Migration 0065 then makes the passport a front, cover and back, and the Emirates ID a
# front and back, all required (0066) (S, 2026-12-24); later changes belong on the Document types page.
STARTER_TYPES: list[tuple[str, str, bool, bool, bool, bool, bool, bool, bool, str | None]] = [
    ("NOC", "NOC for passport", True, True, True, False, False, False, False, None),
    ("PASSPORT", "Passport copy", True, True, True, False, True, True, False, "passport"),
    ("VISA", "Visa copy", True, False, True, False, True, True, False, "residence_visa"),
    ("VISITVISA", "Visit visa or cancelled visa copy", False, True, True, False, True, True, False, None),
    ("PHOTO", "Photo", True, True, True, False, False, False, False, None),
    ("LABOUR", "Labour card copy", True, False, True, False, True, True, False, "work_permit"),
    ("EID", "Emirates ID", True, False, True, False, True, True, False, "emirates_id"),
    ("CONTRACT", "Contract copy", True, False, True, False, False, False, False, None),
    ("DETAILS", "Employee details form", True, True, True, False, False, False, False, None),
    ("CERT", "Certificate", True, True, False, True, False, False, False, None),
    ("DRIVING", "Driving licence", True, True, False, False, True, True, False, None),
    ("INSURANCE", "Insurance copy", True, False, True, False, True, True, False, None),
    ("OFFER", "Offer letter", True, True, True, False, False, False, False, None),
    ("FAMILY", "Family", True, False, False, True, False, False, False, None),
    ("OTHER", "Others", True, False, False, True, False, False, False, None),
]


# ---------------------------------------------------------------- asset photos and documents (S, 2026-12-12)
# Photos are taken at each hand-over step; every photo slot of the asset's category must be filled.
ASSET_PHOTO_STEPS = {
    "assigned": "Given",
    "returned": "Handed back",
    "transferred": "Transferred",
}
ASSET_PHOTO_TYPES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}
DEFAULT_PHOTO_SLOTS = [{"key": "photo", "label": "Photo"}]
# S, 2026-12-12: 2 interior photos and 4 exterior photos (front, back, left side, right side)
CAR_PHOTO_SLOTS = [
    {"key": "interior_front", "label": "Interior: front"},
    {"key": "interior_back", "label": "Interior: back seat"},
    {"key": "exterior_front", "label": "Exterior: front"},
    {"key": "exterior_back", "label": "Exterior: back"},
    {"key": "exterior_left", "label": "Exterior: left side"},
    {"key": "exterior_right", "label": "Exterior: right side"},
]
# A document slot can be tied to the asset's own fields: a renewal then needs the new expiry date (and the new
# number or start date where the category has those fields) together with the new scan (S, 2026-12-12).
CAR_DOC_SLOTS = [
    {"key": "mulkiya", "label": "Mulkiya", "expiry_field": "mulkiyaExpiry", "number_field": "mulkiyaNumber"},
    {
        "key": "insurance",
        "label": "Insurance",
        "expiry_field": "insuranceExpiry",
        "number_field": "insurancePolicyNumber",
        "start_field": "insuranceStart",
    },
]
# S, 2026-12-12: a laptop needs at least 3 photos: front (closed), back and opened.
LAPTOP_PHOTO_SLOTS = [
    {"key": "front", "label": "Front (closed)"},
    {"key": "back", "label": "Back"},
    {"key": "opened", "label": "Opened"},
]
# S, 2026-12-12: more photos may be added (cars and laptops), and damage photos: optional, but at least one when
# the condition picked is a damage. Limits keep a hand-over quick to upload and to open.
EXTRA_SLOT = {"key": "extra", "label": "More"}
DAMAGE_SLOT = {"key": "damage", "label": "Damage"}
RESERVED_SLOTS = {EXTRA_SLOT["key"], DAMAGE_SLOT["key"]}
EXTRA_PHOTOS_DEFAULT = 6  # cars and laptops
EXTRA_PHOTOS_MAX = 10  # the most a category may allow
DAMAGE_PHOTOS_MAX = 6
# Condition at a hand-over; True = damaged, so at least one damage photo is needed.
ASSET_CONDITIONS: dict[str, bool] = {
    "Good, working": False,
    "Small damage / needs service": True,
    "Damaged / not working": True,
}
UNATTACHED_HOURS = 24  # a hand-over photo not used by a hand-over within this time is thrown away
INCREMENT_MAX_FILES = 3  # documents per salary increment (S, 2026-12-14)
LICENSE_MAX_EXTRAS = 3  # more documents kept with a license copy, besides the main copy (S, 2026-12-14)


def preview_key(key: str, preview_size: int | None) -> str | None:
    """Where a separate preview would go, or None: no separate previews are kept now (KEEP_PREVIEWS)."""
    return f"{key}-p" if preview_size and KEEP_PREVIEWS else None
