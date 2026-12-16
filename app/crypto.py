"""Authenticated encryption for provider credentials stored on local disk."""

from __future__ import annotations

import os
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class SecretStore:
    def __init__(self, key_path: Path):
        self.key_path = key_path
        self._key: bytes | None = None

    def _get_key(self) -> bytes:
        if self._key is not None:
            return self._key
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

    def decrypt(self, value: bytes, associated_data: bytes) -> str:
        if len(value) < 29:
            raise ValueError("Encrypted provider credential is invalid.")
        return AESGCM(self._get_key()).decrypt(value[:12], value[12:], associated_data).decode("utf-8")
