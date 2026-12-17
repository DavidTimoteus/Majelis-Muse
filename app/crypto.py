"""Authenticated encryption for provider credentials stored on local disk."""

from __future__ import annotations

import base64
import os
import time
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class SecretStore:
    def __init__(self, key_path: Path):
        self.key_path = key_path
        self._key: bytes | None = None

    def _get_key(self) -> bytes:
        if self._key is not None:
            return self._key
        env_key = os.environ.get("MAJELIS_SECRET_KEY", "").strip()
        if env_key:
            try:
                key = base64.b64decode(env_key, validate=True)
            except Exception as exc:
                raise RuntimeError("MAJELIS_SECRET_KEY harus base64 32 byte.") from exc
            if len(key) != 32:
                raise RuntimeError("MAJELIS_SECRET_KEY harus base64 32 byte.")
            self._key = key
            return key
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            key = self.key_path.read_bytes()
            for _ in range(20):  # another process may be mid-write
                if len(key) == 32:
                    break
                time.sleep(0.05)
                key = self.key_path.read_bytes()
        else:
            key = AESGCM.generate_key(bit_length=256)
            with os.fdopen(fd, "wb") as handle:
                handle.write(key)
                handle.flush()
                os.fsync(handle.fileno())
        if len(key) != 32:
            raise RuntimeError("The local encryption key is invalid; do not overwrite it automatically.")
        try:
            os.chmod(self.key_path, 0o600)
        except OSError:
            # Windows ACLs are authoritative; chmod is only a best-effort Unix permission.
            pass
        self._key = key
        return key

    def encrypt(self, value: str, associated_data: bytes) -> bytes:
        nonce = os.urandom(12)
        ciphertext = AESGCM(self._get_key()).encrypt(nonce, value.encode("utf-8"), associated_data)
        return nonce + ciphertext

    def rotate_items(self, items: list[tuple[str, bytes, bytes]]) -> list[tuple[str, bytes]]:
        """Re-encrypt arbitrary (item_id, ciphertext, aad) rows under a fresh key file.

        Caller persists all returned rows in one transaction before commit_rotation()."""
        old = self._get_key()
        new_key = AESGCM.generate_key(bit_length=256)
        out: list[tuple[str, bytes]] = []
        for item_id, ciphertext, aad in items:
            plain = AESGCM(old).decrypt(bytes(ciphertext)[:12], bytes(ciphertext)[12:], aad)
            nonce = os.urandom(12)
            out.append((item_id, nonce + AESGCM(new_key).encrypt(nonce, plain, aad)))
        tmp = self.key_path.with_suffix(".key.new")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(new_key)
            handle.flush()
            os.fsync(handle.fileno())
        self._pending_key = new_key
        return out

    def rotate(self, rows) -> list[tuple[str, bytes]]:
        """Re-encrypt (account_id, ciphertext) rows under a fresh key file."""
        return self.rotate_items([(aid, ct, f"acct:{aid}".encode()) for aid, ct in rows])

    def commit_rotation(self) -> None:
        tmp = self.key_path.with_suffix(".key.new")
        os.replace(tmp, self.key_path)
        try:
            os.chmod(self.key_path, 0o600)
        except OSError:
            pass
        self._key = getattr(self, "_pending_key", None)

    def _try_recover_rotated_key(self, value: bytes, associated_data: bytes) -> str | None:
        """Self-heal if a previous rotation committed DB rows but crashed before os.replace."""
        staged = self.key_path.with_suffix(".key.new")
        if os.environ.get("MAJELIS_SECRET_KEY") or not staged.is_file():
            return None
        new_key = staged.read_bytes()
        if len(new_key) != 32:
            return None
        plain = AESGCM(new_key).decrypt(value[:12], value[12:], associated_data).decode("utf-8")
        os.replace(staged, self.key_path)
        try:
            os.chmod(self.key_path, 0o600)
        except OSError:
            pass
        self._key = new_key
        return plain

    def decrypt(self, value: bytes, associated_data: bytes) -> str:
        if len(value) < 29:
            raise ValueError("Encrypted provider credential is invalid.")
        try:
            return AESGCM(self._get_key()).decrypt(value[:12], value[12:], associated_data).decode("utf-8")
        except InvalidTag:
            recovered = self._try_recover_rotated_key(value, associated_data)
            if recovered is not None:
                return recovered
            raise
