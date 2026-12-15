"""SQLite schema, migrations, persistence, and restart recovery.

All access goes through short transactions. Provider secrets are never read
by this module in plaintext; only ciphertext is stored here.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Final, Iterator

from app import db_v2
from app.domain import DEFAULT_ROOMS, SEATS

DB_FILE: Final[Path] = Path(__file__).parent.parent / "data" / "majelis.db"
SQLITE_TIMEOUT: Final[float] = 10.0


def _now() -> str:
    """Timezone-aware UTC timestamp in ISO format."""
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    """Yield an autocommit connection.

    Statements are individually atomic. No write lock is held across a
    provider call, so different rooms can run concurrently. Multi-statement
    operations are bounded by short-lived connections, never by a long
    transaction spanning network I/O.
    """
    conn = sqlite3.connect(str(DB_FILE), timeout=SQLITE_TIMEOUT, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=10000")
        yield conn
    finally:
        conn.close()


SCHEMA_VERSION: Final[int] = 4


def _columns(conn, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def _ensure_column(conn, table: str, name: str, declaration: str) -> None:
    if name not in _columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")


def _migrate(conn) -> None:
    """Additive migration; never drops or rewrites existing owner data."""
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    current = int(row[0] or 0)
    if current >= SCHEMA_VERSION:
        return

    _ensure_column(conn, "sessions", "expires_at", "TEXT")
    _ensure_column(conn, "sessions", "last_seen_at", "TEXT")
    conn.execute(
        "UPDATE sessions SET last_seen_at = created_at WHERE last_seen_at IS NULL OR last_seen_at = ''"
    )
    conn.execute(
        "UPDATE sessions SET expires_at = datetime(created_at, '+24 hours') "
        "WHERE expires_at IS NULL OR expires_at = ''"
    )
    _ensure_column(conn, "login_attempts", "attempted_at", "TEXT")
    _ensure_column(conn, "login_attempts", "success", "INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "UPDATE login_attempts SET attempted_at = created_at WHERE attempted_at IS NULL OR attempted_at = ''"
    )
    _ensure_column(conn, "tasks", "deadline_at", "TEXT")
    _ensure_column(conn, "tasks", "classification", "TEXT")
    _ensure_column(conn, "tasks", "classification_failed", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "tasks", "is_visual", "INTEGER NOT NULL DEFAULT 0")
    _ensure_column(conn, "seats", "display_name", "TEXT")
    _ensure_column(conn, "seats", "provider_type", "TEXT")
    _ensure_column(conn, "seats", "is_optional", "INTEGER NOT NULL DEFAULT 0")
    conn.execute("UPDATE seats SET display_name = name WHERE display_name IS NULL OR display_name = ''")
    conn.execute("UPDATE seats SET provider_type = provider WHERE provider_type IS NULL OR provider_type = ''")

    conn.execute("CREATE INDEX IF NOT EXISTS idx_attempts ON login_attempts(username, attempted_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_room ON tasks(room_id, status, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id)")
    conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))


def init_db() -> None:
    """Create schema in dependency order, then seed immutable defaults."""
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                display_name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                session_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                csrf_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS login_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS seats (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                persona TEXT NOT NULL,
                provider TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS rooms (
                name TEXT PRIMARY KEY,
                seat_ids TEXT NOT NULL,
                task_summary TEXT,
                task_status TEXT,
                created_at TEXT NOT NULL,
                is_system INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS room_members (
                room_id TEXT NOT NULL,
                seat_id TEXT NOT NULL,
                PRIMARY KEY (room_id, seat_id),
                FOREIGN KEY (room_id) REFERENCES rooms(name) ON DELETE CASCADE,
                FOREIGN KEY (seat_id) REFERENCES seats(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                original_prompt TEXT NOT NULL,
                mode TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                error_message TEXT,
                FOREIGN KEY (room_id) REFERENCES rooms(name) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS task_steps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                step_order INTEGER NOT NULL,
                seat_id TEXT NOT NULL,
                seat_name TEXT NOT NULL,
                artifact TEXT,
                status TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                error_message TEXT,
                UNIQUE(task_id, step_order),
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                speaker_id TEXT NOT NULL,
                speaker_name TEXT NOT NULL,
                content TEXT NOT NULL,
                kind TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                task_id INTEGER,
                step_id INTEGER,
                FOREIGN KEY (room_id) REFERENCES rooms(name) ON DELETE CASCADE,
                FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL,
                FOREIGN KEY (step_id) REFERENCES task_steps(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS room_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (room_id) REFERENCES rooms(name) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS core_memory (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                content TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS provider_settings (
                provider_type TEXT PRIMARY KEY,
                endpoint TEXT NOT NULL,
                model_id TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 0,
                encrypted_credential BLOB NOT NULL,
                hint TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tool_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                task_id INTEGER,
                seat_name TEXT NOT NULL,
                operation TEXT NOT NULL,
                root_name TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                result TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL,
                resolved_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_messages_room_time
                ON messages(room_id, timestamp);
            CREATE INDEX IF NOT EXISTS idx_tasks_room_status
                ON tasks(room_id, status);
            """
        )

        stamp = _now()
        for seat in SEATS:
            conn.execute(
                "INSERT OR IGNORE INTO seats (id, name, role, persona, provider) VALUES (?, ?, ?, ?, ?)",
                (seat.id, seat.name, seat.role, seat.persona, seat.provider),
            )
        for room_name, seat_ids in DEFAULT_ROOMS:
            conn.execute(
                "INSERT OR IGNORE INTO rooms (name, seat_ids, created_at, is_system) VALUES (?, ?, ?, 1)",
                (room_name, ",".join(seat_ids), stamp),
            )
            for seat_id in seat_ids:
                conn.execute(
                    "INSERT OR IGNORE INTO room_members (room_id, seat_id) VALUES (?, ?)",
                    (room_name, seat_id),
                )
        conn.execute(
            "INSERT OR IGNORE INTO core_memory (id, content, updated_at) VALUES (1, '', ?)",
            (stamp,),
        )
        db_v2.init_v2_schema(conn)
        _migrate(conn)


# ---------------------------------------------------------------------------
# Users, sessions and login throttling
# ---------------------------------------------------------------------------


def create_user(db: sqlite3.Connection, username: str, password_hash: str, display_name: str) -> int:
    cur = db.execute(
        "INSERT INTO users (username, password_hash, display_name, created_at) VALUES (?, ?, ?, ?)",
        (username, password_hash, display_name, _now()),
    )
    return int(cur.lastrowid or 0)


def update_password_hash(db: sqlite3.Connection, user_id: int, password_hash: str) -> None:
    db.execute("UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id))


def terminate_all_sessions(db: sqlite3.Connection) -> int:
    cur = db.execute("DELETE FROM sessions")
    return cur.rowcount


def get_user_by_username(db: sqlite3.Connection, username: str) -> dict | None:
    row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return dict(row) if row else None


def user_count(db: sqlite3.Connection) -> int:
    return int(db.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def insert_session(
    db: sqlite3.Connection,
    session_id: str,
    user_id: int,
    csrf_hash: str,
    expires_at: str | None = None,
    last_seen_at: str | None = None,
) -> None:
    now_dt = datetime.now(timezone.utc)
    now = now_dt.isoformat()
    default_expiry = (now_dt + timedelta(hours=24)).isoformat()
    db.execute(
        "INSERT INTO sessions (session_id, user_id, csrf_hash, created_at, expires_at, last_seen_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, user_id, csrf_hash, now, expires_at or default_expiry, last_seen_at or now),
    )


def touch_session(db: sqlite3.Connection, session_id: str, timestamp: str) -> None:
    db.execute("UPDATE sessions SET last_seen_at = ? WHERE session_id = ?", (timestamp, session_id))


def get_session(db: sqlite3.Connection, session_id: str) -> dict | None:
    row = db.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    return dict(row) if row else None


def delete_session(db: sqlite3.Connection, session_id: str) -> None:
    db.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))


def record_login_attempt(db: sqlite3.Connection, username: str) -> None:
    db.execute(
        "INSERT INTO login_attempts (username, created_at) VALUES (?, ?)",
        (username, _now()),
    )


def count_login_attempts(db: sqlite3.Connection, username: str, since: str) -> int:
    row = db.execute(
        "SELECT COUNT(*) FROM login_attempts WHERE username = ? AND created_at > ?",
        (username, since),
    ).fetchone()
    return int(row[0])


def clear_login_attempts(db: sqlite3.Connection, username: str) -> None:
    db.execute("DELETE FROM login_attempts WHERE username = ?", (username,))


# ---------------------------------------------------------------------------
# Rooms, members and messages
# ---------------------------------------------------------------------------


def get_all_rooms(db: sqlite3.Connection) -> list[dict]:
    rows = db.execute(
        "SELECT name, seat_ids, task_summary, task_status, created_at, is_system, auto_mode, default_seat_id "
        "FROM rooms ORDER BY is_system DESC, name"
    ).fetchall()
    return [dict(row) for row in rows]


def get_room_members(db: sqlite3.Connection, room_id: str) -> list[dict]:
    rows = db.execute(
        """
        SELECT s.id, s.name, s.role, s.persona, s.provider, s.account_id, s.skills, s.soul
        FROM room_members rm JOIN seats s ON s.id = rm.seat_id
        WHERE rm.room_id = ? ORDER BY s.rowid
        """,
        (room_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def get_room(db: sqlite3.Connection, room_id: str) -> dict | None:
    row = db.execute("SELECT * FROM rooms WHERE name = ?", (room_id,)).fetchone()
    return dict(row) if row else None


def create_room(db: sqlite3.Connection, name: str, seat_ids: list[str]) -> None:
    db.execute(
        "INSERT INTO rooms (name, seat_ids, created_at) VALUES (?, ?, ?)",
        (name, ",".join(seat_ids), _now()),
    )
    for seat_id in seat_ids:
        db.execute(
            "INSERT OR IGNORE INTO room_members (room_id, seat_id) VALUES (?, ?)",
            (name, seat_id),
        )


def update_room(db: sqlite3.Connection, room_id: str, name: str, seat_ids: list[str]) -> bool:
    """Rename a room and replace its membership, keeping child rows attached."""
    if not get_room(db, room_id):
        return False
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.execute(
            "UPDATE rooms SET name = ?, seat_ids = ? WHERE name = ?",
            (name, ",".join(seat_ids), room_id),
        )
        if name != room_id:
            for table in ("room_members", "messages", "tasks", "room_memory", "tool_requests", "attachments", "scheduled_tasks"):
                db.execute(f"UPDATE {table} SET room_id = ? WHERE room_id = ?", (name, room_id))
        db.execute("DELETE FROM room_members WHERE room_id = ?", (name,))
        for seat_id in seat_ids:
            db.execute(
                "INSERT OR IGNORE INTO room_members (room_id, seat_id) VALUES (?, ?)",
                (name, seat_id),
            )
    finally:
        db.execute("PRAGMA foreign_keys=ON")
    return True


def update_seat_display_name(db: sqlite3.Connection, seat_id: str, display_name: str) -> bool:
    cur = db.execute("UPDATE seats SET display_name = ?, name = ? WHERE id = ?", (display_name, display_name, seat_id))
    return cur.rowcount > 0


def delete_room(db: sqlite3.Connection, room_id: str) -> bool:
    room = get_room(db, room_id)
    if not room or room["is_system"]:
        return False
    # Close durable work explicitly before the ON DELETE CASCADE removes rows.
    db.execute(
        """
        UPDATE tasks SET status = 'cancelled', completed_at = ?,
               error_message = 'cancelled_by_room_deletion'
        WHERE room_id = ? AND status IN ('queued', 'running')
        """,
        (_now(), room_id),
    )
    db.execute(
        """
        UPDATE task_steps SET status = 'failed', completed_at = ?,
               error_message = 'cancelled_by_room_deletion'
        WHERE status = 'running' AND task_id IN (SELECT id FROM tasks WHERE room_id = ?)
        """,
        (_now(), room_id),
    )
    db.execute("DELETE FROM tool_requests WHERE room_id = ?", (room_id,))
    db.execute("DELETE FROM rooms WHERE name = ?", (room_id,))
    return True


def get_room_messages(db: sqlite3.Connection, room_id: str, limit: int = 100) -> list[dict]:
    rows = db.execute(
        """
        SELECT id, room_id, speaker_id, speaker_name, content, kind, timestamp, task_id, step_id
        FROM (SELECT * FROM messages WHERE room_id = ? ORDER BY id DESC LIMIT ?)
        ORDER BY id ASC
        """,
        (room_id, min(max(limit, 1), 500)),
    ).fetchall()
    return [dict(row) for row in rows]


def add_message(
    db: sqlite3.Connection,
    room_id: str,
    speaker_id: str,
    speaker_name: str,
    content: str,
    kind: str,
    task_id: int | None = None,
    step_id: int | None = None,
) -> None:
    db.execute(
        """
        INSERT INTO messages (room_id, speaker_id, speaker_name, content, kind, timestamp, task_id, step_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (room_id, speaker_id, speaker_name, content, kind, _now(), task_id, step_id),
    )


# ---------------------------------------------------------------------------
# Explicit owner memory
# ---------------------------------------------------------------------------


def get_core_memory(db: sqlite3.Connection) -> str:
    row = db.execute("SELECT content FROM core_memory WHERE id = 1").fetchone()
    return str(row[0]) if row else ""


def update_core_memory(db: sqlite3.Connection, content: str) -> None:
    db.execute(
        "UPDATE core_memory SET content = ?, updated_at = ? WHERE id = 1",
        (content[:12_000], _now()),
    )


def get_room_memory(db: sqlite3.Connection, room_id: str) -> list[dict]:
    rows = db.execute(
        "SELECT id, content, created_at FROM room_memory WHERE room_id = ? ORDER BY id DESC LIMIT 100",
        (room_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def add_room_memory(db: sqlite3.Connection, room_id: str, content: str) -> None:
    db.execute(
        "INSERT INTO room_memory (room_id, content, created_at) VALUES (?, ?, ?)",
        (room_id, content[:2_000], _now()),
    )


def delete_room_memory(db: sqlite3.Connection, room_id: str, note_id: int) -> bool:
    cur = db.execute(
        "DELETE FROM room_memory WHERE id = ? AND room_id = ?",
        (note_id, room_id),
    )
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Provider settings (ciphertext only)
# ---------------------------------------------------------------------------


def get_provider_setting(db: sqlite3.Connection, provider_type: str) -> dict | None:
    row = db.execute(
        "SELECT provider_type, endpoint, model_id, enabled, encrypted_credential, hint, updated_at "
        "FROM provider_settings WHERE provider_type = ?",
        (provider_type,),
    ).fetchone()
    return dict(row) if row else None


def get_provider_settings(db: sqlite3.Connection) -> list[dict]:
    rows = db.execute(
        "SELECT provider_type, endpoint, model_id, enabled, hint, updated_at FROM provider_settings"
    ).fetchall()
    return [dict(row) for row in rows]


def set_provider_setting(
    db: sqlite3.Connection,
    provider_type: str,
    endpoint: str,
    model_id: str,
    ciphertext: bytes,
    hint: str,
    enabled: bool,
) -> None:
    db.execute(
        """
        INSERT INTO provider_settings
            (provider_type, endpoint, model_id, enabled, encrypted_credential, hint, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(provider_type) DO UPDATE SET
            endpoint = excluded.endpoint,
            model_id = excluded.model_id,
            enabled = excluded.enabled,
            encrypted_credential = excluded.encrypted_credential,
            hint = excluded.hint,
            updated_at = excluded.updated_at
        """,
        (provider_type, endpoint, model_id, int(bool(enabled)), ciphertext, hint, _now()),
    )


def delete_provider_setting(db: sqlite3.Connection, provider_type: str) -> None:
    db.execute("DELETE FROM provider_settings WHERE provider_type = ?", (provider_type,))


# ---------------------------------------------------------------------------
# Durable tasks and steps
# ---------------------------------------------------------------------------


def mark_running_tasks_failed(db: sqlite3.Connection) -> int:
    """On startup, mark orphaned work interrupted. Never replay paid calls."""
    cur = db.execute(
        """
        UPDATE tasks SET status = 'failed', completed_at = ?,
               error_message = 'interrupted_by_restart'
        WHERE status IN ('queued', 'running')
        """,
        (_now(),),
    )
    db.execute(
        """
        UPDATE task_steps SET status = 'failed', completed_at = ?,
               error_message = 'interrupted_by_restart'
        WHERE status = 'running'
        """,
        (_now(),),
    )
    return cur.rowcount


def create_task(
    db: sqlite3.Connection,
    room_id: str,
    original_prompt: str,
    mode: str,
    deadline_at: str | None = None,
    is_visual: bool = False,
) -> int:
    cur = db.execute(
        """
        INSERT INTO tasks (room_id, original_prompt, mode, status, created_at, deadline_at, is_visual)
        VALUES (?, ?, ?, 'queued', ?, ?, ?)
        """,
        (room_id, original_prompt[:12_000], mode, _now(), deadline_at, int(bool(is_visual))),
    )
    return int(cur.lastrowid or 0)


def set_classification(
    db: sqlite3.Connection, task_id: int, mode: str, failed: bool, is_visual: bool
) -> None:
    db.execute(
        """
        UPDATE tasks SET classification = ?, classification_failed = ?, is_visual = ?
        WHERE id = ?
        """,
        (mode, int(bool(failed)), int(bool(is_visual)), task_id),
    )


def create_tool_request(
    db: sqlite3.Connection,
    room_id: str,
    task_id: int | None,
    seat_name: str,
    operation: str,
    root_name: str,
    rel_path: str,
) -> int:
    cur = db.execute(
        """
        INSERT INTO tool_requests (room_id, task_id, seat_name, operation, root_name, rel_path, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (room_id, task_id, seat_name[:64], operation, root_name[:64], rel_path[:500], _now()),
    )
    return int(cur.lastrowid or 0)


def get_tool_requests(db: sqlite3.Connection, limit: int = 50) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM tool_requests ORDER BY id DESC LIMIT ?", (min(max(limit, 1), 200),)
    ).fetchall()
    return [dict(row) for row in rows]


def get_tool_request(db: sqlite3.Connection, request_id: int) -> dict | None:
    row = db.execute("SELECT * FROM tool_requests WHERE id = ?", (request_id,)).fetchone()
    return dict(row) if row else None


def resolve_tool_request(
    db: sqlite3.Connection, request_id: int, status: str, result: str | None, error: str | None
) -> None:
    db.execute(
        """
        UPDATE tool_requests SET status = ?, result = ?, error_message = ?, resolved_at = ?
        WHERE id = ?
        """,
        (status, result, error, _now(), request_id),
    )


def cancel_task(db: sqlite3.Connection, task_id: int) -> bool:
    task = get_task(db, task_id)
    if not task or task["status"] not in {"queued", "running"}:
        return False
    db.execute(
        """
        UPDATE tasks SET status = 'cancelled', completed_at = ?,
               error_message = 'cancelled_by_owner'
        WHERE id = ?
        """,
        (_now(), task_id),
    )
    db.execute(
        """
        UPDATE task_steps SET status = 'failed', completed_at = ?,
               error_message = 'cancelled_by_owner'
        WHERE task_id = ? AND status = 'running'
        """,
        (_now(), task_id),
    )
    return True


def update_task_status(
    db: sqlite3.Connection, task_id: int, status: str, error_message: str | None = None
) -> None:
    if status == "running":
        db.execute(
            "UPDATE tasks SET status = 'running', started_at = ? WHERE id = ?",
            (_now(), task_id),
        )
    else:
        db.execute(
            "UPDATE tasks SET status = ?, completed_at = ?, error_message = ? WHERE id = ?",
            (status, _now(), error_message, task_id),
        )
    if status in {"completed", "failed"}:
        db.execute(
            "UPDATE rooms SET task_status = ?, task_summary = ? WHERE name = (SELECT room_id FROM tasks WHERE id = ?)",
            (status, (error_message or "")[:200], task_id),
        )


def get_task(db: sqlite3.Connection, task_id: int) -> dict | None:
    row = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return dict(row) if row else None


def get_active_tasks(db: sqlite3.Connection) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM tasks WHERE status IN ('queued', 'running') ORDER BY id"
    ).fetchall()
    return [dict(row) for row in rows]


def count_running_tasks(db: sqlite3.Connection) -> int:
    return int(db.execute("SELECT COUNT(*) FROM tasks WHERE status = 'running'").fetchone()[0])


def count_queued_tasks(db: sqlite3.Connection, room_id: str) -> int:
    return int(db.execute(
        "SELECT COUNT(*) FROM tasks WHERE room_id = ? AND status = 'queued'", (room_id,)
    ).fetchone()[0])


def create_task_step(
    db: sqlite3.Connection, task_id: int, seat_id: str, seat_name: str
) -> int:
    row = db.execute(
        "SELECT COALESCE(MAX(step_order), 0) + 1 AS n FROM task_steps WHERE task_id = ?",
        (task_id,),
    ).fetchone()
    order = int(row["n"])
    cur = db.execute(
        """
        INSERT INTO task_steps (task_id, step_order, seat_id, seat_name, status, started_at)
        VALUES (?, ?, ?, ?, 'running', ?)
        """,
        (task_id, order, seat_id, seat_name, _now()),
    )
    return int(cur.lastrowid or 0)


def update_task_step(
    db: sqlite3.Connection,
    step_id: int,
    *,
    status: str,
    artifact: str | None = None,
    error_message: str | None = None,
) -> None:
    db.execute(
        """
        UPDATE task_steps SET status = ?, artifact = ?, error_message = ?, completed_at = ?
        WHERE id = ?
        """,
        (status, artifact, error_message, _now(), step_id),
    )


def get_task_steps(db: sqlite3.Connection, task_id: int) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM task_steps WHERE task_id = ? ORDER BY step_order", (task_id,)
    ).fetchall()
    return [dict(row) for row in rows]
