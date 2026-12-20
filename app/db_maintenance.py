"""Hardened SQLite backup, integrity check, orphan repair, and WAL maintenance helpers (v9.0)."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _file_size_or_zero(path: Path) -> int:
    try:
        return path.stat().st_size if path.exists() else 0
    except OSError:
        return 0


def ensure_perf_indexes(conn: sqlite3.Connection) -> None:
    """Create missing secondary indexes idempotently for fast multi-account queries & FK cascades."""
    stmts = (
        "CREATE INDEX IF NOT EXISTS idx_rooms_updated ON rooms(updated_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_room_members_account ON room_members(account_id)",
        "CREATE INDEX IF NOT EXISTS idx_messages_reply ON messages(reply_to_id) WHERE reply_to_id IS NOT NULL",
        "CREATE INDEX IF NOT EXISTS idx_messages_room_session ON messages(room_id, muse_session_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_attachments_room_time ON attachments(room_id, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_status_assignee ON workspace_tasks(status, assignee_id)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_code ON workspace_tasks(code) WHERE code != ''",
        "CREATE INDEX IF NOT EXISTS idx_decisions_status_time ON room_decisions(status, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_approvals_time ON approval_records(created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_proxy_assigned ON proxy_pool(assigned_account_id)",
    )
    for sql in stmts:
        conn.execute(sql)


def recover_stale_streaming(conn: sqlite3.Connection) -> int:
    """Convert orphaned 'streaming' placeholders left behind by a crash/restart into retryable error rows."""
    cur = conn.execute(
        "UPDATE messages SET status = 'error', error_text = 'Terputus saat server restart — klik Ulangi.' "
        "WHERE status = 'streaming'"
    )
    return int(cur.rowcount or 0)


def repair_orphans(conn: sqlite3.Connection) -> dict[str, int]:
    """Repair dangling logical references without touching valid user data."""
    released_proxies = conn.execute(
        "UPDATE proxy_pool SET assigned_account_id = '' "
        "WHERE assigned_account_id != '' AND assigned_account_id NOT IN (SELECT id FROM accounts)"
    ).rowcount
    removed_profiles = conn.execute(
        "DELETE FROM employee_profiles WHERE account_id NOT IN (SELECT id FROM accounts)"
    ).rowcount
    removed_breakers = 0
    has_cb = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='circuit_breakers'"
    ).fetchone()
    if has_cb:
        removed_breakers = conn.execute(
            "DELETE FROM circuit_breakers WHERE "
            "(scope = 'account' AND target_id NOT IN (SELECT id FROM accounts)) OR "
            "(scope = 'proxy' AND target_id NOT IN (SELECT id FROM proxy_pool))"
        ).rowcount
    return {
        "released_proxies": int(released_proxies or 0),
        "removed_profiles": int(removed_profiles or 0),
        "removed_breakers": int(removed_breakers or 0),
    }


def _prune_old_quota_snapshots(conn: sqlite3.Connection, keep_per_account: int) -> int:
    if keep_per_account <= 0:
        return 0
    acct_ids = [r[0] for r in conn.execute("SELECT DISTINCT account_id FROM quota_snapshots").fetchall()]
    deleted = 0
    for aid in acct_ids:
        cur = conn.execute(
            "DELETE FROM quota_snapshots WHERE account_id = ? AND id NOT IN ("
            "  SELECT id FROM quota_snapshots WHERE account_id = ? ORDER BY id DESC LIMIT ?"
            ")",
            (aid, aid, keep_per_account),
        )
        deleted += int(cur.rowcount or 0)
    return deleted


def run_maintenance(
    conn: sqlite3.Connection,
    *,
    prune_usage_days: int = 90,
    prune_approvals_days: int = 90,
    keep_quota_per_account: int = 50,
    checkpoint: bool = True,
) -> dict[str, Any]:
    """Run safe online maintenance: orphan repair, telemetry retention, optimize, and passive WAL checkpoint."""
    orphans = repair_orphans(conn)
    cutoff_usage = (datetime.now(timezone.utc) - timedelta(days=max(7, prune_usage_days))).isoformat()
    cutoff_app = (datetime.now(timezone.utc) - timedelta(days=max(7, prune_approvals_days))).isoformat()
    pruned_usage = int(conn.execute("DELETE FROM usage_events WHERE created_at < ?", (cutoff_usage,)).rowcount or 0)
    pruned_approvals = int(conn.execute("DELETE FROM approval_records WHERE created_at < ?", (cutoff_app,)).rowcount or 0)
    pruned_quota = _prune_old_quota_snapshots(conn, keep_quota_per_account)
    conn.execute("PRAGMA optimize")
    wal_info: dict[str, int] = {}
    if checkpoint:
        conn.commit()  # SQLite forbids wal_checkpoint while a write txn is open
        row = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        if row:
            wal_info = {"busy": int(row[0]), "log_frames": int(row[1]), "checkpointed_frames": int(row[2])}
    return {
        "orphans": orphans,
        "pruned_usage": pruned_usage,
        "pruned_approvals": pruned_approvals,
        "pruned_quota": pruned_quota,
        "wal_checkpoint": wal_info,
    }


def _rotate_backups(backup_dir: Path, keep: int) -> int:
    files = sorted(backup_dir.glob("musehub-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    removed = 0
    for stale in files[max(1, keep):]:
        try:
            stale.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
    return removed


def create_online_backup(
    db_file: Path,
    backup_dir: Path | None = None,
    *,
    label: str = "manual",
    keep: int = 10,
) -> dict[str, Any]:
    """Create a crash-safe, integrity-verified SQLite online backup via Connection.backup()."""
    if not db_file.exists():
        raise FileNotFoundError(f"Database file not found: {db_file}")
    target_dir = backup_dir or (db_file.parent / "backup")
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_label = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in (label or "manual")).strip("-") or "manual"
    final_path = target_dir / f"musehub-{_utc_stamp()}-{safe_label}.db"
    tmp_path = final_path.with_suffix(".db.tmp")

    src = sqlite3.connect(str(db_file), timeout=15.0)
    dst = sqlite3.connect(str(tmp_path), timeout=15.0)
    try:
        src.backup(dst)
        dst.commit()
        check = dst.execute("PRAGMA integrity_check").fetchone()
        if not check or str(check[0]).lower() != "ok":
            raise RuntimeError(f"Backup integrity check failed: {check}")
    except BaseException:
        dst.close()
        src.close()
        tmp_path.unlink(missing_ok=True)
        raise
    else:
        dst.close()
        src.close()

    os.replace(tmp_path, final_path)
    removed = _rotate_backups(target_dir, keep)
    return {
        "ok": True,
        "file": final_path.name,
        "path": str(final_path),
        "bytes": _file_size_or_zero(final_path),
        "integrity": "ok",
        "rotated_removed": removed,
    }


def maybe_auto_backup(db_file: Path, *, max_age_hours: float = 24.0, keep: int = 10) -> dict[str, Any] | None:
    """Take at most one automatic online backup per max_age_hours window."""
    if not db_file.exists():
        return None
    target_dir = db_file.parent / "backup"
    if target_dir.exists():
        autos = sorted(target_dir.glob("musehub-*-auto.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        if autos:
            age_s = datetime.now(timezone.utc).timestamp() - autos[0].stat().st_mtime
            if age_s < max_age_hours * 3600.0:
                return None
    return create_online_backup(db_file, target_dir, label="auto", keep=keep)


def _resolve_backup_path(db_file: Path, filename: str, backup_dir: Path | None) -> tuple[Path, Path]:
    target_dir = (backup_dir or (db_file.parent / "backup")).resolve()
    clean_name = Path(filename or "").name
    if not clean_name or not clean_name.startswith("musehub-") or not clean_name.endswith(".db"):
        raise ValueError("Nama file backup tidak valid.")
    src_path = (target_dir / clean_name).resolve()
    if not src_path.is_relative_to(target_dir) or not src_path.is_file():
        raise FileNotFoundError("File backup tidak ditemukan.")
    return target_dir, src_path


def _assert_integrity_ok(conn: sqlite3.Connection, label: str) -> None:
    check = conn.execute("PRAGMA integrity_check").fetchone()
    if not check or str(check[0]).lower() != "ok":
        raise RuntimeError(f"{label} gagal integrity_check: {check}")


_BUNDLE_MAGIC = b"MJLBK1"


def _derive_bundle_key(passphrase: str, salt: bytes) -> bytes:
    import hashlib

    pw = (passphrase or "").encode("utf-8")
    if len(pw) < 8:
        raise ValueError("Passphrase backup minimal 8 karakter.")
    return hashlib.scrypt(pw, salt=salt, n=2**16, r=8, p=1, dklen=32, maxmem=128 * 1024 * 1024)


def export_encrypted_bundle(db_file: Path, key_path: Path, passphrase: str) -> bytes:
    """Create a passphrase-encrypted portable bundle (musehub.db + secret.key) using scrypt + AES-256-GCM."""
    import io
    import zipfile
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not db_file.exists():
        raise FileNotFoundError(f"Database file not found: {db_file}")
    tmp_db = db_file.with_suffix(".bundle.tmp")
    src = sqlite3.connect(str(db_file), timeout=15.0)
    dst = sqlite3.connect(str(tmp_db), timeout=15.0)
    try:
        src.backup(dst)
        dst.commit()
        _assert_integrity_ok(dst, "Backup bundle")
    finally:
        dst.close()
        src.close()
    try:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("musehub.db", tmp_db.read_bytes())
            if key_path.is_file():
                zf.writestr("secret.key", key_path.read_bytes())
    finally:
        tmp_db.unlink(missing_ok=True)
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = _derive_bundle_key(passphrase, salt)
    ct = AESGCM(key).encrypt(nonce, buf.getvalue(), _BUNDLE_MAGIC)
    return _BUNDLE_MAGIC + salt + nonce + ct


def _extract_bundle_zip(bundle: bytes, passphrase: str) -> tuple[bytes, bytes | None]:
    import io
    import zipfile
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not bundle.startswith(_BUNDLE_MAGIC) or len(bundle) < 6 + 16 + 12 + 16:
        raise ValueError("Format file backup terenkripsi (.mjbak) tidak valid.")
    salt, nonce, ct = bundle[6:22], bundle[22:34], bundle[34:]
    key = _derive_bundle_key(passphrase, salt)
    try:
        plain = AESGCM(key).decrypt(nonce, ct, _BUNDLE_MAGIC)
    except InvalidTag as exc:
        raise ValueError("Passphrase salah atau file backup rusak.") from exc
    with zipfile.ZipFile(io.BytesIO(plain), "r") as zf:
        if "musehub.db" not in zf.namelist():
            raise ValueError("Arsip backup tidak memuat musehub.db.")
        db_bytes = zf.read("musehub.db")
        key_bytes = zf.read("secret.key") if "secret.key" in zf.namelist() else None
    return db_bytes, key_bytes


def import_encrypted_bundle(bundle: bytes, passphrase: str, db_file: Path, key_path: Path) -> dict[str, Any]:
    """Verify & atomically restore a passphrase-encrypted .mjbak bundle with pre-restore safety backup."""
    db_bytes, key_bytes = _extract_bundle_zip(bundle, passphrase)
    tmp_in = db_file.with_suffix(".restore.tmp")
    tmp_in.write_bytes(db_bytes)
    try:
        chk = sqlite3.connect(str(tmp_in), timeout=15.0)
        try:
            _assert_integrity_ok(chk, "Bundle DB")
        finally:
            chk.close()
        safety = create_online_backup(db_file, label="pre-import", keep=10) if db_file.exists() else None
        if key_bytes is not None and len(key_bytes) == 32:
            key_path.parent.mkdir(parents=True, exist_ok=True)
            k_tmp = key_path.with_suffix(".key.tmp")
            fd = os.open(k_tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(key_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(k_tmp, key_path)
        src = sqlite3.connect(str(tmp_in), timeout=15.0)
        dst = sqlite3.connect(str(db_file), timeout=15.0)
        try:
            src.backup(dst)
            dst.commit()
            _assert_integrity_ok(dst, "Pasca-impor DB")
        finally:
            dst.close()
            src.close()
    finally:
        tmp_in.unlink(missing_ok=True)
    return {
        "ok": True,
        "integrity": "ok",
        "key_restored": bool(key_bytes is not None and len(key_bytes) == 32),
        "safety_backup": safety["file"] if safety else "",
    }


def restore_online_backup(db_file: Path, filename: str, backup_dir: Path | None = None) -> dict[str, Any]:
    """Restore a verified backup safely: validate path, verify integrity, take pre-restore safety backup, then swap."""
    target_dir, src_path = _resolve_backup_path(db_file, filename, backup_dir)
    src = sqlite3.connect(str(src_path), timeout=15.0)
    try:
        _assert_integrity_ok(src, "Backup korup /")
        safety = create_online_backup(db_file, target_dir, label="pre-restore", keep=10) if db_file.exists() else None
        dst = sqlite3.connect(str(db_file), timeout=15.0)
        try:
            src.backup(dst)
            dst.commit()
            _assert_integrity_ok(dst, "Verifikasi pasca-restore")
        finally:
            dst.close()
    finally:
        src.close()
    return {
        "ok": True,
        "restored_from": src_path.name,
        "safety_backup": safety["file"] if safety else "",
        "integrity": "ok",
    }


def list_backups(db_file: Path, backup_dir: Path | None = None) -> list[dict[str, Any]]:
    target_dir = backup_dir or (db_file.parent / "backup")
    if not target_dir.exists():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(target_dir.glob("musehub-*.db"), key=lambda x: x.stat().st_mtime, reverse=True):
        st = p.stat()
        out.append({
            "file": p.name,
            "bytes": st.st_size,
            "created_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
        })
    return out


def verify_database(conn: sqlite3.Connection, db_file: Path) -> dict[str, Any]:
    """Read-only DB health audit: integrity, FK checks, sizes, PRAGMAs, and row counts."""
    quick = [str(r[0]) for r in conn.execute("PRAGMA quick_check").fetchall()]
    fk_issues = [list(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]
    tables = [
        r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    counts: dict[str, int] = {}
    for t in tables:
        counts[t] = int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])  # noqa: S608 - table names from sqlite_master
    page_count = int(conn.execute("PRAGMA page_count").fetchone()[0] or 0)
    freelist = int(conn.execute("PRAGMA freelist_count").fetchone()[0] or 0)
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0] or 0)
    return {
        "ok": quick == ["ok"] and not fk_issues,
        "quick_check": quick,
        "foreign_key_issues": fk_issues,
        "journal_mode": str(conn.execute("PRAGMA journal_mode").fetchone()[0]),
        "synchronous": int(conn.execute("PRAGMA synchronous").fetchone()[0]),
        "foreign_keys": int(conn.execute("PRAGMA foreign_keys").fetchone()[0]),
        "user_version": int(conn.execute("PRAGMA user_version").fetchone()[0]),
        "db_bytes": _file_size_or_zero(db_file),
        "wal_bytes": _file_size_or_zero(db_file.with_name(db_file.name + "-wal")),
        "shm_bytes": _file_size_or_zero(db_file.with_name(db_file.name + "-shm")),
        "page_count": page_count,
        "freelist_count": freelist,
        "page_size": page_size,
        "row_counts": counts,
        "backups": list_backups(db_file),
    }
