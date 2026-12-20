"""Validated on-disk avatar storage & URL helpers for Majelis Muse Studio (v6.8)."""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

MAX_AVATAR_BYTES = 5_000_000
MAX_AVATAR_VIDEO_BYTES = 12_000_000
AVATAR_VIDEO_VARIANTS: tuple[str, ...] = (
    "idle",
    "working",
    "making_something",
    "waking",
    "call_idle",
    "dark_idle",
    "dark_working",
    "dark_making_something",
)
_AVATAR_VIDEO_SET = frozenset(AVATAR_VIDEO_VARIANTS)
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_DATA_URL_RE = re.compile(r"^data:(image/(?:png|jpeg|webp|gif));base64,([A-Za-z0-9+/=\s]+)$")
_EXT_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def detect_image_format(data: bytes) -> tuple[str, str] | None:
    """Detect (extension, mime_type) strictly from binary magic bytes."""
    if len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png", "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg", "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif", "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None


def decode_avatar_data_url(data_url: str) -> tuple[bytes, str, str]:
    """Decode and strictly verify a base64 PNG/JPEG/WebP/GIF data URL."""
    m = _DATA_URL_RE.match((data_url or "").strip())
    if not m:
        raise ValueError("Avatar harus berupa data URL gambar PNG/JPG/WebP/GIF yang valid.")
    claimed_mime, b64_body = m.group(1), m.group(2)
    try:
        raw = base64.b64decode("".join(b64_body.split()), validate=True)
    except Exception as exc:
        raise ValueError("Data base64 avatar tidak valid.") from exc
    if not raw or len(raw) > MAX_AVATAR_BYTES:
        raise ValueError("Ukuran gambar avatar harus antara 1 byte dan 5 MB.")
    detected = detect_image_format(raw)
    if not detected:
        raise ValueError("Isi file bukan gambar PNG/JPG/WebP/GIF yang sah.")
    ext, mime = detected
    if mime != claimed_mime:
        raise ValueError("Format isi gambar tidak cocok dengan tipe MIME yang dikirim.")
    return raw, ext, mime


def _safe_root(avatar_dir: Path) -> Path:
    return avatar_dir.resolve()


def _check_id(account_id: str) -> str:
    aid = (account_id or "").strip()
    if not _SAFE_ID_RE.match(aid):
        raise ValueError("ID akun avatar tidak valid.")
    return aid


def delete_avatar_files(avatar_dir: Path, account_id: str) -> None:
    if not _SAFE_ID_RE.match((account_id or "").strip()):
        return
    root = _safe_root(avatar_dir)
    for ext in _EXT_MIME:
        target = (root / f"{account_id}{ext}").resolve()
        if target.is_relative_to(root) and target.is_file():
            target.unlink(missing_ok=True)


def save_avatar_bytes(avatar_dir: Path, account_id: str, data: bytes) -> str:
    """Persist validated avatar image bytes and return its short versioned API URL."""
    aid = _check_id(account_id)
    if not data or len(data) > MAX_AVATAR_BYTES:
        raise ValueError("Ukuran gambar avatar melebihi batas 5 MB.")
    detected = detect_image_format(data)
    if not detected:
        raise ValueError("Isi file bukan gambar PNG/JPG/WebP/GIF yang sah.")
    ext, _mime = detected
    root = _safe_root(avatar_dir)
    root.mkdir(parents=True, exist_ok=True)
    delete_avatar_files(root, aid)
    dest = (root / f"{aid}{ext}").resolve()
    if not dest.is_relative_to(root):
        raise ValueError("Path avatar tidak valid.")
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(dest)
    digest = hashlib.sha256(data).hexdigest()[:10]
    return f"/api/accounts/{aid}/avatar-image?v={digest}"


def find_avatar_file(avatar_dir: Path, account_id: str) -> tuple[Path, str] | None:
    if not _SAFE_ID_RE.match((account_id or "").strip()):
        return None
    root = _safe_root(avatar_dir)
    for ext, mime in _EXT_MIME.items():
        target = (root / f"{account_id}{ext}").resolve()
        if target.is_relative_to(root) and target.is_file():
            return target, mime
    return None


def public_avatar_url(account_id: str, stored_value: str | None) -> str:
    """Ensure API JSON responses never embed raw base64 blobs."""
    val = (stored_value or "").strip()
    if not val:
        return ""
    if val.startswith("data:"):
        return f"/api/accounts/{account_id}/avatar-image"
    return val


def save_avatar_video_bytes(avatar_dir: Path, account_id: str, variant: str, data: bytes) -> str:
    """Persist validated MP4 avatar clip and return its versioned API URL."""
    aid = _check_id(account_id)
    vname = (variant or "").strip().lower()
    if vname not in _AVATAR_VIDEO_SET:
        raise ValueError(f"Varian video avatar tidak dikenal: {variant!r}")
    if not data or len(data) > MAX_AVATAR_VIDEO_BYTES or b"ftyp" not in data[:32]:
        raise ValueError("File video avatar bukan MP4 yang valid atau melebihi 12 MB.")
    root = _safe_root(avatar_dir)
    sub = (root / aid).resolve()
    if not sub.is_relative_to(root):
        raise ValueError("Path video avatar tidak valid.")
    sub.mkdir(parents=True, exist_ok=True)
    dest = (sub / f"{vname}.mp4").resolve()
    if not dest.is_relative_to(sub):
        raise ValueError("Path video avatar tidak valid.")
    tmp = dest.with_suffix(".mp4.tmp")
    tmp.write_bytes(data)
    tmp.replace(dest)
    digest = hashlib.sha256(data).hexdigest()[:10]
    return f"/api/accounts/{aid}/avatar-video/{vname}?v={digest}"


def find_avatar_video_file(avatar_dir: Path, account_id: str, variant: str) -> Path | None:
    if not _SAFE_ID_RE.match((account_id or "").strip()):
        return None
    vname = (variant or "").strip().lower()
    if vname not in _AVATAR_VIDEO_SET:
        return None
    root = _safe_root(avatar_dir)
    target = (root / account_id / f"{vname}.mp4").resolve()
    if target.is_relative_to(root) and target.is_file():
        return target
    return None


def delete_avatar_videos(avatar_dir: Path, account_id: str) -> None:
    if not _SAFE_ID_RE.match((account_id or "").strip()):
        return
    root = _safe_root(avatar_dir)
    sub = (root / account_id).resolve()
    if not sub.is_relative_to(root) or not sub.is_dir():
        return
    for p in sub.glob("*.mp4"):
        p.unlink(missing_ok=True)
