"""Loopback launcher for Majelis Muse — Multi-Account muse.ai Hub."""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

HOST = "127.0.0.1"
PORT = 8765
ROOT = Path(__file__).parent
DATA = ROOT / "data"


def ensure_port_free(host: str, port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        try:
            probe.bind((host, port))
        except OSError as exc:
            raise RuntimeError(f"Port {port} sudah digunakan proses lain.") from exc


def backup(passphrase: str = "") -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    folder = DATA / "backup"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    src = DATA / "musehub.db"
    if not src.exists():
        print("Belum ada musehub.db untuk dibackup.")
        return
    key = DATA / "secret.key"
    if passphrase:
        from app.db_maintenance import export_encrypted_bundle

        blob = export_encrypted_bundle(src, key, passphrase)
        target = folder / f"musehub-{stamp}.mjbak"
        target.write_bytes(blob)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        print(f"Backup terenkripsi (AES-256-GCM + scrypt) dibuat: {target}")
        return
    target = folder / f"musehub-{stamp}.db"
    conn = sqlite3.connect(str(src))
    try:
        conn.execute("VACUUM INTO ?", (str(target),))
    finally:
        conn.close()
    if key.exists():
        key_copy = folder / f"secret-{stamp}.key"
        shutil.copy2(key, key_copy)
        try:
            os.chmod(key_copy, 0o600)
            os.chmod(target, 0o600)
        except OSError:
            pass
        print("PERINGATAN: backup berisi secret.key plaintext di sebelah database.")
        print("Gunakan --passphrase <min 8 char> untuk membuat bundle .mjbak terenkripsi.")
    print(f"Backup dibuat: {target}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Majelis Muse — Multi-Account muse.ai Hub")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--backup", action="store_true")
    parser.add_argument("--passphrase", default="", help="Passphrase (min 8 char) untuk backup terenkripsi .mjbak")
    args = parser.parse_args()
    if args.backup:
        backup(args.passphrase)
        return
    ensure_port_free(HOST, args.port)
    import uvicorn

    from app.main import app

    uvicorn.run(app, host=HOST, port=args.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
