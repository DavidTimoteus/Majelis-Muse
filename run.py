"""Loopback-only launcher and local maintenance commands for Majelis AI."""

from __future__ import annotations

import argparse
import getpass
import os
import shutil
import socket
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import uvicorn

from app import auth, database as db
from app.crypto import SecretStore
from app.main import ALLOWED_BINDS, app, assert_loopback_host

HOST = "127.0.0.1"
PORT = 8765
ROOT = Path(__file__).parent
DATA = ROOT / "data"
KEY_PATH = DATA / "secret.key"


def ensure_port_free() -> None:
    """Fail hard if something already squats the remembered loopback port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        try:
            probe.bind((HOST, PORT))
        except OSError as exc:
            raise RuntimeError(f"Port {PORT} sudah digunakan proses lain.") from exc


def start() -> None:
    assert_loopback_host(HOST)
    ensure_port_free()
    if PORT <= 0 or PORT > 65535:
        raise ValueError("Invalid port.")
    uvicorn.run(app, host=HOST, port=PORT, log_level="info", access_log=False)


def reset_password() -> None:
    """Local recovery: requires filesystem access to data/."""
    db.init_db()
    new_password = getpass.getpass("Kata sandi baru (minimal 12 karakter): ")
    hashed = auth.hash_password(new_password)
    with db.get_db() as conn:
        row = conn.execute("SELECT id, username FROM users ORDER BY id LIMIT 1").fetchone()
        if not row:
            raise RuntimeError("Belum ada akun pemilik.")
        db.update_password_hash(conn, int(row["id"]), hashed)
        db.terminate_all_sessions(conn)
    print(f"Kata sandi diperbarui untuk {row['username']}. Semua session diakhiri.")


def backup() -> None:
    """Consistent WAL snapshot plus the matching encryption key."""
    import sqlite3

    DATA.mkdir(parents=True, exist_ok=True)
    folder = DATA / "backup"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = folder / f"majelis-{stamp}.db"
    connection = sqlite3.connect(str(DATA / "majelis.db"))
    try:
        connection.execute("VACUUM INTO ?", (str(target),))
    finally:
        connection.close()
    if KEY_PATH.exists():
        shutil.copy2(KEY_PATH, folder / f"secret-{stamp}.key")
    print(f"Backup dibuat: {target}")


def rotate_key() -> None:
    """Re-encrypt every provider credential under a fresh master key."""
    db.init_db()
    store = SecretStore(KEY_PATH)
    old_key = store._get_key()
    new_key = AESGCM.generate_key(bit_length=256)
    new_key_tmp = KEY_PATH.with_suffix(".key.new")
    new_key_tmp.write_bytes(new_key)
    if KEY_PATH.exists():
        shutil.copy2(KEY_PATH, KEY_PATH.with_suffix(".key.bak"))
    with db.get_db() as conn:
        rows = conn.execute("SELECT provider_type, encrypted_credential FROM provider_settings").fetchall()
        updated: list[tuple[bytes, str]] = []
        for row in rows:
            blob = bytes(row["encrypted_credential"])
            aad = row["provider_type"].encode("utf-8")
            plaintext = AESGCM(old_key).decrypt(blob[:12], blob[12:], aad)
            nonce = os.urandom(12)
            updated.append((nonce + AESGCM(new_key).encrypt(nonce, plaintext, aad), row["provider_type"]))
        conn.execute("BEGIN IMMEDIATE")
        try:
            for blob, provider_type in updated:
                conn.execute(
                    "UPDATE provider_settings SET encrypted_credential = ? WHERE provider_type = ?",
                    (blob, provider_type),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            new_key_tmp.unlink(missing_ok=True)
            raise
    os.replace(new_key_tmp, KEY_PATH)
    print("Kunci diputar. Simpan secret.key.bak hanya sampai Anda memverifikasi akses penyedia.")


def set_auth_mode(enabled: bool) -> None:
    """Toggle local tester no-login mode via data/.no_auth."""
    DATA.mkdir(parents=True, exist_ok=True)
    flag = auth.NO_AUTH_FLAG
    if enabled:
        flag.unlink(missing_ok=True)
        print("Mode login username & password DIAKTIFKAN kembali.")
    else:
        flag.write_text("no-auth tester mode\n", encoding="utf-8")
        print("Mode tester TANPA LOGIN diaktifkan. Buka http://127.0.0.1:8765 langsung masuk workspace.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Majelis AI (loopback only)")
    parser.add_argument("--reset-password", action="store_true", help="Set a new owner password")
    parser.add_argument("--backup", action="store_true", help="Create a consistent SQLite snapshot")
    parser.add_argument("--rotate-key", action="store_true", help="Rotate the local AES-GCM master key")
    parser.add_argument("--disable-auth", action="store_true", help="Matikan login (mode tester)")
    parser.add_argument("--enable-auth", action="store_true", help="Aktifkan kembali login username & password")
    args = parser.parse_args()
    if args.reset_password:
        reset_password()
    elif args.backup:
        backup()
    elif args.rotate_key:
        rotate_key()
    elif args.disable_auth:
        set_auth_mode(False)
    elif args.enable_auth:
        set_auth_mode(True)
    else:
        start()


if __name__ == "__main__":
    main()
