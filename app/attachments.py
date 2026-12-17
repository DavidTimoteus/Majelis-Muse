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
        ".png", ".jpg", ".jpeg", ".gif", ".webp",
        ".mp4", ".webm", ".mov", ".m4v",
        ".mp3", ".wav", ".m4a", ".ogg", ".aac",
        ".pdf", ".txt", ".md", ".csv", ".json", ".zip", ".docx", ".xlsx", ".pptx",
    }
)
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._\- ]+")


class AttachmentError(ValueError):
    """Raised on invalid filename, disallowed type, or oversized upload."""


def safe_filename(raw_name: str) -> str:
    base = Path(raw_name or "file.bin").name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip(" .")
    return (cleaned or "file.bin")[:120]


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
        clean = safe_filename(filename)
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
