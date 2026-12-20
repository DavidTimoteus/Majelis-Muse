"""Authenticated local attachment store (data/uploads/YYYY/MM/).

Path-traversal safe, size-bounded (default 25 MB), and auth-gated via API.
"""

from __future__ import annotations

import hashlib
import mimetypes
import re
import uuid
from pathlib import Path
from typing import Final

MAX_UPLOAD_BYTES: Final[int] = 25 * 1024 * 1024
MAX_GENERATED_MEDIA_BYTES: Final[int] = 150 * 1024 * 1024
ALLOWED_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif",
        ".mp4", ".webm", ".mov", ".m4v", ".mkv",
        ".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac",
        ".pdf", ".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".xml", ".sql", ".log", ".rtf",
        ".py", ".js", ".ts", ".css",
        ".zip", ".tar", ".gz", ".7z", ".rar", ".docx", ".xlsx", ".pptx",
    }
)
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._\- ]+")


class AttachmentError(ValueError):
    """Raised on invalid filename, disallowed type, or oversized upload."""


_MAGIC_PREFIXES: Final[tuple[tuple[bytes, str], ...]] = (
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
    (b"\x1a\x45\xdf\xa3", ".webm"),
    (b"%PDF-", ".pdf"),
    (b"PK\x03\x04", ".zip"),
    (b"ID3", ".mp3"),
    (b"OggS", ".ogg"),
)


_RIFF_EXT: Final[dict[bytes, str]] = {b"WEBP": ".webp", b"WAVE": ".wav"}
_FTYP_EXT: Final[dict[bytes, str]] = {b"qt  ": ".mov", b"M4A ": ".m4a", b"M4B ": ".m4a"}


def detect_extension_from_magic(data: bytes) -> str:
    """Detect real media/document extension from magic bytes so files never download as .bin."""
    head = data[:32] if data else b""
    for sig, ext in _MAGIC_PREFIXES:
        if head.startswith(sig):
            return ext
    if len(head) >= 12 and head[:4] == b"RIFF":
        return _RIFF_EXT.get(head[8:12], "")
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return _FTYP_EXT.get(head[8:12], ".mp4")
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return ".mp3"
    return ""


def safe_filename(raw_name: str, data: bytes = b"") -> str:
    base = Path(raw_name or "file").name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip(" .") or "file"
    ext = Path(cleaned).suffix.lower()
    if (not ext or ext in (".bin", ".octet-stream")) and data:
        detected = detect_extension_from_magic(data)
        if detected:
            stem = Path(cleaned).stem.strip(" .") or "media"
            cleaned = f"{stem}{detected}"
    return cleaned[:120]


def unique_target_path(directory: Path, filename: str) -> Path:
    """Return a non-overwriting path inside directory: file.mp4 -> file (2).mp4."""
    clean = safe_filename(filename)
    candidate = directory / clean
    if not candidate.exists():
        return candidate
    stem = Path(clean).stem
    suffix = Path(clean).suffix
    for idx in range(2, 1000):
        alt = directory / f"{stem} ({idx}){suffix}"
        if not alt.exists():
            return alt
    return directory / f"{stem}-{uuid.uuid4().hex[:6]}{suffix}"


class AttachmentStore:
    def __init__(self, root: Path, *, max_bytes: int = MAX_UPLOAD_BYTES) -> None:
        self.root = root.resolve()
        self.max_bytes = max_bytes

    def save(
        self,
        filename: str,
        data: bytes,
        mime_type: str | None = None,
        *,
        max_bytes: int | None = None,
    ) -> dict:
        if not data:
            raise AttachmentError("File kosong tidak dapat diunggah.")
        limit = max_bytes if max_bytes is not None else self.max_bytes
        if len(data) > limit:
            mb = limit // (1024 * 1024)
            raise AttachmentError(f"Ukuran file melebihi batas {mb} MB.")
        clean = safe_filename(filename, data)
        ext = Path(clean).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise AttachmentError(f"Format file {ext or '(tanpa ekstensi)'} tidak diizinkan.")
        # MIME comes from the allowlisted extension only; a caller-supplied
        # Content-Type (e.g. text/html on a .txt) must never be served back.
        guessed = mimetypes.guess_type(clean)[0] or "application/octet-stream"
        digest = hashlib.sha256(data).hexdigest()
        att_id = uuid.uuid4().hex[:16]  # row id unik; file didedup via hash
        rel = Path("by-hash") / digest[:2] / f"{digest}{ext}"
        dest = (self.root / rel).resolve()
        if not dest.is_relative_to(self.root):
            raise AttachmentError("Path tujuan tidak valid.")
        deduped = dest.is_file() and dest.stat().st_size == len(data)
        if not deduped:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(dest)
        return {
            "id": att_id,
            "filename": clean,
            "mime_type": guessed,
            "size_bytes": len(data),
            "storage_rel": rel.as_posix(),
            "sha256": digest,
            "deduped": deduped,
        }

    def resolve_path(self, storage_rel: str) -> Path:
        target = (self.root / storage_rel).resolve()
        if not target.is_relative_to(self.root) or not target.is_file():
            raise FileNotFoundError("Lampiran tidak ditemukan.")
        return target
