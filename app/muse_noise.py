"""Pure-cryptography Noise_XX_25519_AESGCM_SHA256 implementation.

Uses only `cryptography` (X25519 + AESGCM) and stdlib hashlib/hmac so direct
muse.ai Noise tunnels work out-of-the-box without external C-extension packages.
"""

from __future__ import annotations

import hashlib
import hmac
import struct
from dataclasses import dataclass

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

PROTOCOL_NAME = b"Noise_XX_25519_AESGCM_SHA256"
HASHLEN = 32
DHLEN = 32


def _sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def _hmac_sha256(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def _hkdf2(chaining_key: bytes, input_key_material: bytes) -> tuple[bytes, bytes]:
    temp_key = _hmac_sha256(chaining_key, input_key_material)
    output1 = _hmac_sha256(temp_key, b"\x01")
    output2 = _hmac_sha256(temp_key, output1 + b"\x02")
    return output1, output2


def _nonce12(n: int) -> bytes:
    # Noise AESGCM nonce: 4 zero bytes + 8-byte big-endian uint64
    return b"\x00\x00\x00\x00" + struct.pack(">Q", n)


def _pub_bytes(priv: X25519PrivateKey) -> bytes:
    return priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def _priv_bytes(priv: X25519PrivateKey) -> bytes:
    return priv.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())


@dataclass
class CipherState:
    key: bytes | None = None
    nonce: int = 0

    def has_key(self) -> bool:
        return self.key is not None

    def encrypt_with_ad(self, ad: bytes, plaintext: bytes) -> bytes:
        if self.key is None:
            return plaintext
        ct = AESGCM(self.key).encrypt(_nonce12(self.nonce), plaintext, ad)
        self.nonce += 1
        return ct

    def decrypt_with_ad(self, ad: bytes, ciphertext: bytes) -> bytes:
        if self.key is None:
            return ciphertext
        pt = AESGCM(self.key).decrypt(_nonce12(self.nonce), ciphertext, ad)
        self.nonce += 1
        return pt


class SymmetricState:
    def __init__(self, protocol_name: bytes = PROTOCOL_NAME) -> None:
        if len(protocol_name) <= HASHLEN:
            self.h = protocol_name + b"\x00" * (HASHLEN - len(protocol_name))
        else:
            self.h = _sha256(protocol_name)
        self.ck = self.h
        self.cs = CipherState()

    def mix_key(self, ikm: bytes) -> None:
        self.ck, temp_k = _hkdf2(self.ck, ikm)
        self.cs = CipherState(key=temp_k, nonce=0)

    def mix_hash(self, data: bytes) -> None:
        self.h = _sha256(self.h + data)

    def encrypt_and_hash(self, plaintext: bytes) -> bytes:
        ct = self.cs.encrypt_with_ad(self.h, plaintext)
        self.mix_hash(ct)
        return ct

    def decrypt_and_hash(self, ciphertext: bytes) -> bytes:
        pt = self.cs.decrypt_with_ad(self.h, ciphertext)
        self.mix_hash(ciphertext)
        return pt

    def split(self) -> tuple[CipherState, CipherState]:
        temp_k1, temp_k2 = _hkdf2(self.ck, b"")
        return CipherState(key=temp_k1, nonce=0), CipherState(key=temp_k2, nonce=0)


class NoiseXXSession:
    """Noise_XX_25519_AESGCM_SHA256 handshake + transport cipher pair."""

    def __init__(self, *, initiator: bool = True, static_private: bytes | None = None) -> None:
        self.initiator = initiator
        self.s = (
            X25519PrivateKey.from_private_bytes(static_private)
            if static_private is not None
            else X25519PrivateKey.generate()
        )
        self.e: X25519PrivateKey | None = None
        self.rs: X25519PublicKey | None = None
        self.re: X25519PublicKey | None = None
        self.sym = SymmetricState(PROTOCOL_NAME)
        self.sym.mix_hash(b"")  # empty prologue
        self._step = 0
        self.send_cipher: CipherState | None = None
        self.recv_cipher: CipherState | None = None

    @property
    def handshake_complete(self) -> bool:
        return self.send_cipher is not None and self.recv_cipher is not None

    def write_message(self, payload: bytes = b"") -> bytes:
        out = bytearray()
        if self.initiator and self._step == 0:
            # -> e
            self.e = X25519PrivateKey.generate()
            epk = _pub_bytes(self.e)
            self.sym.mix_hash(epk)
            out.extend(epk)
            out.extend(self.sym.encrypt_and_hash(payload))
            self._step = 1
        elif not self.initiator and self._step == 1:
            # <- e, ee, s, es
            assert self.re is not None
            self.e = X25519PrivateKey.generate()
            epk = _pub_bytes(self.e)
            self.sym.mix_hash(epk)
            out.extend(epk)
            self.sym.mix_key(self.e.exchange(self.re))
            out.extend(self.sym.encrypt_and_hash(_pub_bytes(self.s)))
            self.sym.mix_key(self.s.exchange(self.re))
            out.extend(self.sym.encrypt_and_hash(payload))
            self._step = 2
        elif self.initiator and self._step == 2:
            # -> s, se
            assert self.re is not None
            out.extend(self.sym.encrypt_and_hash(_pub_bytes(self.s)))
            self.sym.mix_key(self.s.exchange(self.re))
            out.extend(self.sym.encrypt_and_hash(payload))
            c1, c2 = self.sym.split()
            self.send_cipher, self.recv_cipher = c1, c2
            self._step = 3
        else:
            raise RuntimeError(f"Unexpected write_message at step {self._step} (initiator={self.initiator})")
        return bytes(out)

    def read_message(self, message: bytes) -> bytes:
        pos = 0
        if not self.initiator and self._step == 0:
            # -> e
            epk = message[pos : pos + DHLEN]
            pos += DHLEN
            self.re = X25519PublicKey.from_public_bytes(epk)
            self.sym.mix_hash(epk)
            payload = self.sym.decrypt_and_hash(message[pos:])
            self._step = 1
            return payload
        if self.initiator and self._step == 1:
            # <- e, ee, s, es
            assert self.e is not None
            epk = message[pos : pos + DHLEN]
            pos += DHLEN
            self.re = X25519PublicKey.from_public_bytes(epk)
            self.sym.mix_hash(epk)
            self.sym.mix_key(self.e.exchange(self.re))
            enc_s_len = DHLEN + (16 if self.sym.cs.has_key() else 0)
            rs_bytes = self.sym.decrypt_and_hash(message[pos : pos + enc_s_len])
            pos += enc_s_len
            self.rs = X25519PublicKey.from_public_bytes(rs_bytes)
            self.sym.mix_key(self.e.exchange(self.rs))
            payload = self.sym.decrypt_and_hash(message[pos:])
            self._step = 2
            return payload
        if not self.initiator and self._step == 2:
            # -> s, se
            assert self.e is not None
            enc_s_len = DHLEN + (16 if self.sym.cs.has_key() else 0)
            rs_bytes = self.sym.decrypt_and_hash(message[pos : pos + enc_s_len])
            pos += enc_s_len
            self.rs = X25519PublicKey.from_public_bytes(rs_bytes)
            self.sym.mix_key(self.e.exchange(self.rs))
            payload = self.sym.decrypt_and_hash(message[pos:])
            c1, c2 = self.sym.split()
            self.recv_cipher, self.send_cipher = c1, c2
            self._step = 3
            return payload
        raise RuntimeError(f"Unexpected read_message at step {self._step} (initiator={self.initiator})")

    def encrypt(self, plaintext: bytes) -> bytes:
        if not self.send_cipher:
            raise RuntimeError("Noise handshake is not complete.")
        return self.send_cipher.encrypt_with_ad(b"", plaintext)

    def decrypt(self, ciphertext: bytes) -> bytes:
        if not self.recv_cipher:
            raise RuntimeError("Noise handshake is not complete.")
        return self.recv_cipher.decrypt_with_ad(b"", ciphertext)
