"""Additive v2.0 SQLite schema and persistence helpers (schema_version = 4).

Keeps app/database.py compact while adding:
- Multi-account / multi-provider registry (provider_accounts)
- Editable seat profiles, skills, and per-seat account binding
- Room auto-reply modes (auto_pipeline, discuss, all_once, mentions_only, default_seat)
- File/media attachments metadata
- Scheduled discussions (scheduled_tasks) with atomic SQLite dedup
- Local Briefing API scoped tokens (briefing_tokens)
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from typing import Final

ROOM_AUTO_MODES: Final[frozenset[str]] = frozenset(
    {"auto_pipeline", "discuss", "all_once", "mentions_only", "default_seat"}
)
ACCOUNT_KINDS: Final[frozenset[str]] = frozenset(
    {"muse_direct", "openai_compat", "gemini", "muselink"}
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _ensure_column(conn: sqlite3.Connection, table: str, name: str, decl: str) -> None:
    if name not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def init_v2_schema(conn: sqlite3.Connection) -> None:
    """Apply idempotent additive v2 tables and columns."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS provider_accounts (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            kind TEXT NOT NULL,
            endpoint TEXT NOT NULL DEFAULT '',
            model_id TEXT NOT NULL DEFAULT '',
            vm_id TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            encrypted_secret BLOB NOT NULL,
            hint TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'unknown',
            last_checked_at TEXT,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS attachments (
            id TEXT PRIMARY KEY,
            room_id TEXT NOT NULL,
            message_id INTEGER,
            filename TEXT NOT NULL,
            mime_type TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            storage_rel TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (room_id) REFERENCES rooms(name) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS scheduled_tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room_id TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            prompt TEXT NOT NULL,
            schedule_type TEXT NOT NULL,
            time_hm TEXT NOT NULL DEFAULT '09:00',
            interval_minutes INTEGER NOT NULL DEFAULT 60,
            weekdays TEXT NOT NULL DEFAULT '1,2,3,4,5',
            window_start TEXT NOT NULL DEFAULT '',
            window_end TEXT NOT NULL DEFAULT '',
            date_start TEXT NOT NULL DEFAULT '',
            date_end TEXT NOT NULL DEFAULT '',
            timezone TEXT NOT NULL DEFAULT 'Asia/Jakarta',
            enabled INTEGER NOT NULL DEFAULT 1,
            next_run_at TEXT,
            last_run_at TEXT,
            last_status TEXT NOT NULL DEFAULT '',
            last_error TEXT NOT NULL DEFAULT '',
            run_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (room_id) REFERENCES rooms(name) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS briefing_tokens (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            token_hash TEXT UNIQUE NOT NULL,
            scope TEXT NOT NULL DEFAULT 'brief',
            created_at TEXT NOT NULL,
            last_used_at TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_attachments_room ON attachments(room_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_schedules_due ON scheduled_tasks(enabled, next_run_at);
        """
    )
    _ensure_column(conn, "seats", "account_id", "TEXT")
    _ensure_column(conn, "seats", "skills", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "seats", "soul", "TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "rooms", "auto_mode", "TEXT NOT NULL DEFAULT 'auto_pipeline'")
    _ensure_column(conn, "rooms", "default_seat_id", "TEXT")


# ---------------------------------------------------------------------------
# Provider accounts (multi-account Muse + multi-provider OpenAI/Gemini)
# ---------------------------------------------------------------------------


def list_accounts(conn: sqlite3.Connection, *, include_secret: bool = False) -> list[dict]:
    cols = (
        "id, name, kind, endpoint, model_id, vm_id, enabled, encrypted_secret, hint, status, last_checked_at, updated_at"
        if include_secret
        else "id, name, kind, endpoint, model_id, vm_id, enabled, hint, status, last_checked_at, updated_at"
    )
    rows = conn.execute(f"SELECT {cols} FROM provider_accounts ORDER BY kind, name").fetchall()
    return [dict(row) for row in rows]


def get_account(conn: sqlite3.Connection, account_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM provider_accounts WHERE id = ?", (account_id,)).fetchone()
    return dict(row) if row else None


def upsert_account(
    conn: sqlite3.Connection,
    account_id: str,
    name: str,
    kind: str,
    endpoint: str,
    model_id: str,
    ciphertext: bytes,
    *,
    vm_id: str = "",
    hint: str = "",
    enabled: bool = True,
    status: str = "unknown",
) -> None:
    conn.execute(
        """
        INSERT INTO provider_accounts
            (id, name, kind, endpoint, model_id, vm_id, enabled, encrypted_secret, hint, status, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name = excluded.name,
            kind = excluded.kind,
            endpoint = excluded.endpoint,
            model_id = excluded.model_id,
            vm_id = CASE WHEN excluded.vm_id != '' THEN excluded.vm_id ELSE provider_accounts.vm_id END,
            enabled = excluded.enabled,
            encrypted_secret = excluded.encrypted_secret,
            hint = excluded.hint,
            status = excluded.status,
            updated_at = excluded.updated_at
        """,
        (
            account_id, name[:80], kind, endpoint[:300], model_id[:200],
            vm_id[:120], int(bool(enabled)), ciphertext, hint[:120], status[:40], _now(),
        ),
    )


def update_account_status(
    conn: sqlite3.Connection, account_id: str, status: str, *, vm_id: str | None = None
) -> None:
    if vm_id is not None:
        conn.execute(
            "UPDATE provider_accounts SET status = ?, vm_id = ?, last_checked_at = ? WHERE id = ?",
            (status[:80], vm_id[:120], _now(), account_id),
        )
    else:
        conn.execute(
            "UPDATE provider_accounts SET status = ?, last_checked_at = ? WHERE id = ?",
            (status[:80], _now(), account_id),
        )


def delete_account(conn: sqlite3.Connection, account_id: str) -> bool:
    conn.execute("UPDATE seats SET account_id = NULL WHERE account_id = ?", (account_id,))
    cur = conn.execute("DELETE FROM provider_accounts WHERE id = ?", (account_id,))
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Seat profiles, skills & custom seats
# ---------------------------------------------------------------------------


def list_seats_full(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, role, persona, provider, account_id, skills, soul FROM seats ORDER BY rowid"
    ).fetchall()
    return [dict(row) for row in rows]


def update_seat_profile(
    conn: sqlite3.Connection,
    seat_id: str,
    *,
    display_name: str | None = None,
    role: str | None = None,
    persona: str | None = None,
    provider: str | None = None,
    account_id: str | None = None,
    clear_account: bool = False,
    skills: str | None = None,
    soul: str | None = None,
) -> bool:
    row = conn.execute("SELECT * FROM seats WHERE id = ?", (seat_id,)).fetchone()
    if not row:
        return False
    current = dict(row)
    new_name = display_name if display_name is not None else current["name"]
    new_role = role if role is not None else current["role"]
    new_persona = persona if persona is not None else current["persona"]
    new_provider = provider if provider is not None else current["provider"]
    new_account = None if clear_account else (account_id if account_id is not None else current.get("account_id"))
    new_skills = skills if skills is not None else (current.get("skills") or "")
    new_soul = soul if soul is not None else (current.get("soul") or "")
    conn.execute(
        """
        UPDATE seats
        SET name = ?, display_name = ?, role = ?, persona = ?, provider = ?, provider_type = ?,
            account_id = ?, skills = ?, soul = ?
        WHERE id = ?
        """,
        (
            new_name[:32], new_name[:32], new_role[:80], new_persona[:4000],
            new_provider[:32], new_provider[:32], new_account, new_skills[:8000], new_soul[:4000], seat_id,
        ),
    )
    return True


def create_seat(
    conn: sqlite3.Connection,
    seat_id: str,
    name: str,
    role: str,
    persona: str,
    provider: str = "muse",
    account_id: str | None = None,
    skills: str = "",
    soul: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO seats (id, name, display_name, role, persona, provider, provider_type, account_id, skills, soul)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            seat_id[:32], name[:32], name[:32], role[:80], persona[:4000],
            provider[:32], provider[:32], account_id, skills[:8000], soul[:4000],
        ),
    )


def update_room_mode(
    conn: sqlite3.Connection, room_id: str, auto_mode: str, default_seat_id: str | None = None
) -> bool:
    if auto_mode not in ROOM_AUTO_MODES:
        raise ValueError(f"Mode ruang tidak valid: {auto_mode}")
    cur = conn.execute(
        "UPDATE rooms SET auto_mode = ?, default_seat_id = ? WHERE name = ?",
        (auto_mode, default_seat_id, room_id),
    )
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Attachments metadata
# ---------------------------------------------------------------------------


def add_attachment(
    conn: sqlite3.Connection,
    att_id: str,
    room_id: str,
    filename: str,
    mime_type: str,
    size_bytes: int,
    storage_rel: str,
    message_id: int | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO attachments (id, room_id, message_id, filename, mime_type, size_bytes, storage_rel, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (att_id, room_id, message_id, filename[:255], mime_type[:120], int(size_bytes), storage_rel, _now()),
    )


def get_attachment(conn: sqlite3.Connection, att_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM attachments WHERE id = ?", (att_id,)).fetchone()
    return dict(row) if row else None


def list_room_attachments(conn: sqlite3.Connection, room_id: str, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM attachments WHERE room_id = ? ORDER BY created_at DESC LIMIT ?",
        (room_id, min(max(limit, 1), 200)),
    ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Scheduled discussions
# ---------------------------------------------------------------------------


def list_schedules(conn: sqlite3.Connection, room_id: str | None = None) -> list[dict]:
    if room_id:
        rows = conn.execute(
            "SELECT * FROM scheduled_tasks WHERE room_id = ? ORDER BY id DESC", (room_id,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM scheduled_tasks ORDER BY id DESC").fetchall()
    return [dict(row) for row in rows]


def get_schedule(conn: sqlite3.Connection, schedule_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM scheduled_tasks WHERE id = ?", (schedule_id,)).fetchone()
    return dict(row) if row else None


def create_schedule(conn: sqlite3.Connection, fields: dict) -> int:
    cur = conn.execute(
        """
        INSERT INTO scheduled_tasks
            (room_id, name, prompt, schedule_type, time_hm, interval_minutes, weekdays,
             window_start, window_end, date_start, date_end, timezone, enabled, next_run_at, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            fields["room_id"], fields.get("name", "")[:80], fields["prompt"][:4000],
            fields["schedule_type"], fields.get("time_hm", "09:00"),
            int(fields.get("interval_minutes", 60)), fields.get("weekdays", "1,2,3,4,5"),
            fields.get("window_start", ""), fields.get("window_end", ""),
            fields.get("date_start", ""), fields.get("date_end", ""),
            fields.get("timezone", "Asia/Jakarta"), int(bool(fields.get("enabled", True))),
            fields.get("next_run_at"), _now(),
        ),
    )
    return int(cur.lastrowid or 0)


def update_schedule(conn: sqlite3.Connection, schedule_id: int, fields: dict) -> bool:
    cur = conn.execute(
        """
        UPDATE scheduled_tasks
        SET name = ?, prompt = ?, schedule_type = ?, time_hm = ?, interval_minutes = ?,
            weekdays = ?, window_start = ?, window_end = ?, date_start = ?, date_end = ?,
            timezone = ?, enabled = ?, next_run_at = ?
        WHERE id = ?
        """,
        (
            fields.get("name", "")[:80], fields["prompt"][:4000], fields["schedule_type"],
            fields.get("time_hm", "09:00"), int(fields.get("interval_minutes", 60)),
            fields.get("weekdays", "1,2,3,4,5"), fields.get("window_start", ""),
            fields.get("window_end", ""), fields.get("date_start", ""), fields.get("date_end", ""),
            fields.get("timezone", "Asia/Jakarta"), int(bool(fields.get("enabled", True))),
            fields.get("next_run_at"), schedule_id,
        ),
    )
    return cur.rowcount > 0


def delete_schedule(conn: sqlite3.Connection, schedule_id: int) -> bool:
    cur = conn.execute("DELETE FROM scheduled_tasks WHERE id = ?", (schedule_id,))
    return cur.rowcount > 0


def claim_due_schedule(
    conn: sqlite3.Connection, schedule_id: int, expected_next_run: str, new_next_run: str | None
) -> bool:
    """Atomic compare-and-swap claim so no schedule fires twice."""
    cur = conn.execute(
        """
        UPDATE scheduled_tasks
        SET next_run_at = ?, last_run_at = ?, run_count = run_count + 1,
            enabled = CASE WHEN ? IS NULL THEN 0 ELSE enabled END
        WHERE id = ? AND enabled = 1 AND next_run_at = ?
        """,
        (new_next_run, _now(), new_next_run, schedule_id, expected_next_run),
    )
    return cur.rowcount == 1


def record_schedule_result(
    conn: sqlite3.Connection, schedule_id: int, status: str, error: str = ""
) -> None:
    conn.execute(
        "UPDATE scheduled_tasks SET last_status = ?, last_error = ? WHERE id = ?",
        (status[:32], error[:120], schedule_id),
    )


# ---------------------------------------------------------------------------
# Briefing API tokens (for Hermes / CLI / MCP local integration)
# ---------------------------------------------------------------------------


def hash_api_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_briefing_token(conn: sqlite3.Connection, token_id: str, name: str, raw_token: str, scope: str = "brief") -> None:
    conn.execute(
        "INSERT INTO briefing_tokens (id, name, token_hash, scope, created_at) VALUES (?, ?, ?, ?, ?)",
        (token_id, name[:80], hash_api_token(raw_token), scope[:32], _now()),
    )


def verify_briefing_token(conn: sqlite3.Connection, raw_token: str) -> dict | None:
    row = conn.execute(
        "SELECT id, name, scope, created_at, last_used_at FROM briefing_tokens WHERE token_hash = ?",
        (hash_api_token(raw_token),),
    ).fetchone()
    if not row:
        return None
    conn.execute("UPDATE briefing_tokens SET last_used_at = ? WHERE id = ?", (_now(), row["id"]))
    return dict(row)


def list_briefing_tokens(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, scope, created_at, last_used_at FROM briefing_tokens ORDER BY created_at DESC"
    ).fetchall()
    return [dict(row) for row in rows]


def delete_briefing_token(conn: sqlite3.Connection, token_id: str) -> bool:
    cur = conn.execute("DELETE FROM briefing_tokens WHERE id = ?", (token_id,))
    return cur.rowcount > 0
