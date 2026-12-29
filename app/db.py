"""SQLite persistence for Majelis Muse Studio — 100% Pure muse.ai Agent Workspace.

Single-file WAL database (data/musehub.db). Secrets (Muse cookies) are stored
strictly as AES-GCM ciphertext. All migrations are idempotent & additive.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Final, Iterator

from app.avatar_utils import public_avatar_url
from app.proxy_utils import mask_proxy_url

log = logging.getLogger("majelis.db")

DB_FILE: Final[Path] = Path(__file__).parent.parent / "data" / "musehub.db"
AUTO_MODES: Final[frozenset[str]] = frozenset({"none", "all", "discuss", "relay", "majelis"})
DECISION_STATUSES: Final[frozenset[str]] = frozenset({"proposed", "approved", "rejected"})
TASK_STATUSES: Final[frozenset[str]] = frozenset({"todo", "running", "done", "review", "stuck", "rejected"})
AVATAR_STYLES: Final[tuple[str, ...]] = ("cat", "fox", "owl", "bot", "bear", "bunny", "panda", "dog", "frog", "dragon")
AVATAR_COLORS: Final[tuple[str, ...]] = (
    "#e06d53", "#3b9b7a", "#4f6ef7", "#d98a2b", "#a855c7", "#2b9eb3", "#d65d7a", "#5f8d4e",
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _configure_connection(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA busy_timeout=15000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA cache_size=-16384")
    conn.execute("PRAGMA mmap_size=67108864")


def _commit_with_retry(conn: sqlite3.Connection, attempts: int = 3) -> None:
    for i in range(attempts):
        try:
            conn.commit()
            return
        except sqlite3.OperationalError as exc:
            msg = str(exc).lower()
            if i == attempts - 1 or ("locked" not in msg and "busy" not in msg):
                raise
            time.sleep(0.08 * (2 ** i))


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_FILE), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        _configure_connection(conn)
        yield conn
        _commit_with_retry(conn)
    except BaseException:
        try:
            conn.rollback()
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, decl: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def _ensure_columns(conn) -> None:
    """Additive column migration for existing databases (v6.1)."""
    wanted = {
        "rooms": {"synthesizer_id": "TEXT NOT NULL DEFAULT ''",
                  "majelis_budget": "INTEGER NOT NULL DEFAULT 0",
                  "auto_allow": "INTEGER NOT NULL DEFAULT 0",
                  "auto_revise": "INTEGER NOT NULL DEFAULT 1",
                  "auto_mesh": "INTEGER NOT NULL DEFAULT 1"},
        "room_decisions": {"dissent": "TEXT NOT NULL DEFAULT ''"},
        "accounts": {"org_role": "TEXT NOT NULL DEFAULT 'karyawan'",
                     "fail_count": "INTEGER NOT NULL DEFAULT 0",
                     "cooldown_until": "TEXT NOT NULL DEFAULT ''",
                     "latency_ms": "INTEGER NOT NULL DEFAULT 0",
                     "auto_allow": "INTEGER NOT NULL DEFAULT 0",
                     "avatar_image": "TEXT NOT NULL DEFAULT ''",
                     "referral_code": "TEXT NOT NULL DEFAULT ''",
                     "referral_uses_left": "INTEGER",
                     "referral_reward": "TEXT NOT NULL DEFAULT ''",
                     "referral_updated_at": "TEXT NOT NULL DEFAULT ''",
                     "has_redeemed_invite": "INTEGER",
                     "avatar_videos_json": "TEXT NOT NULL DEFAULT '{}'",
                     "linked_email": "TEXT NOT NULL DEFAULT ''",
                     "system_session_id": "TEXT NOT NULL DEFAULT ''"},
        "scheduled_tasks": {"isolated": "INTEGER NOT NULL DEFAULT 0"},
        "workspace_tasks": {"code": "TEXT NOT NULL DEFAULT ''",
                            "expected_output": "TEXT NOT NULL DEFAULT ''",
                            "result_full": "TEXT NOT NULL DEFAULT ''",
                            "rework_count": "INTEGER NOT NULL DEFAULT 0",
                            "delegated_by": "TEXT NOT NULL DEFAULT ''"},
        "usage_events": {"duration_ms": "INTEGER NOT NULL DEFAULT 0",
                         "mode": "TEXT NOT NULL DEFAULT ''"},
        "messages": {"reply_to_id": "INTEGER",
                     "reactions_json": "TEXT NOT NULL DEFAULT '{}'",
                     "muse_session_id": "TEXT NOT NULL DEFAULT ''"},
        "room_members": {"room_role": "TEXT NOT NULL DEFAULT ''",
                         "room_role_prompt": "TEXT NOT NULL DEFAULT ''"},
    }
    for table, cols in wanted.items():
        exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            continue
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for col, decl in cols.items():
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def init_db() -> None:
    from app import db_maintenance

    with get_db() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY,
                name TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL DEFAULT 'muse',
                desk_role TEXT NOT NULL DEFAULT 'Agen Muse',
                role_prompt TEXT NOT NULL DEFAULT '',
                avatar_style TEXT NOT NULL DEFAULT 'cat',
                vm_id TEXT NOT NULL DEFAULT '',
                proxy_url TEXT NOT NULL DEFAULT '',
                org_role TEXT NOT NULL DEFAULT 'karyawan',
                fail_count INTEGER NOT NULL DEFAULT 0,
                cooldown_until TEXT NOT NULL DEFAULT '',
                latency_ms INTEGER NOT NULL DEFAULT 0,
                auto_allow INTEGER NOT NULL DEFAULT 0,
                avatar_image TEXT NOT NULL DEFAULT '',
                referral_code TEXT NOT NULL DEFAULT '',
                referral_uses_left INTEGER,
                referral_reward TEXT NOT NULL DEFAULT '',
                referral_updated_at TEXT NOT NULL DEFAULT '',
                has_redeemed_invite INTEGER,
                avatar_videos_json TEXT NOT NULL DEFAULT '{}',
                linked_email TEXT NOT NULL DEFAULT '',
                system_session_id TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                encrypted_secret BLOB NOT NULL,
                hint TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'idle',
                last_error TEXT NOT NULL DEFAULT '',
                last_checked_at TEXT,
                color TEXT NOT NULL DEFAULT '#e06d53',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS rooms (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'group',
                auto_mode TEXT NOT NULL DEFAULT 'discuss',
                brief TEXT NOT NULL DEFAULT '',
                synthesizer_id TEXT NOT NULL DEFAULT '',
                majelis_budget INTEGER NOT NULL DEFAULT 0,
                auto_allow INTEGER NOT NULL DEFAULT 0,
                auto_revise INTEGER NOT NULL DEFAULT 1,
                auto_mesh INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS room_members (
                room_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                muse_session_id TEXT NOT NULL DEFAULT '',
                room_role TEXT NOT NULL DEFAULT '',
                room_role_prompt TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (room_id, account_id),
                FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE,
                FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                sender_id TEXT NOT NULL,
                sender_name TEXT NOT NULL,
                sender_kind TEXT NOT NULL,
                content TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'done',
                error_text TEXT NOT NULL DEFAULT '',
                attachments_json TEXT NOT NULL DEFAULT '[]',
                reply_to_id INTEGER,
                reactions_json TEXT NOT NULL DEFAULT '{}',
                muse_session_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                storage_rel TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS scheduled_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                prompt TEXT NOT NULL,
                schedule_type TEXT NOT NULL DEFAULT 'daily',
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
                isolated INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS workspace_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                title TEXT NOT NULL,
                assignee_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'todo',
                result_snippet TEXT NOT NULL DEFAULT '',
                code TEXT NOT NULL DEFAULT '',
                expected_output TEXT NOT NULL DEFAULT '',
                result_full TEXT NOT NULL DEFAULT '',
                rework_count INTEGER NOT NULL DEFAULT 0,
                delegated_by TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS room_artifacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                source_sender TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS room_decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                open_questions TEXT NOT NULL DEFAULT '',
                next_steps TEXT NOT NULL DEFAULT '',
                dissent TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'proposed',
                source_sender TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                decided_at TEXT,
                FOREIGN KEY (room_id) REFERENCES rooms(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                room_id TEXT NOT NULL DEFAULT '',
                prompt_chars INTEGER NOT NULL DEFAULT 0,
                reply_chars INTEGER NOT NULL DEFAULT 0,
                est_tokens INTEGER NOT NULL DEFAULT 0,
                ok INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_usage_account_time ON usage_events(account_id, created_at);

            CREATE TABLE IF NOT EXISTS quota_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                report TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_quota_account ON quota_snapshots(account_id, id);

            CREATE TABLE IF NOT EXISTS skill_templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                category TEXT NOT NULL DEFAULT 'umum',
                desk_role TEXT NOT NULL DEFAULT 'Agen Muse',
                role_prompt TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS employee_profiles (
                account_id TEXT PRIMARY KEY,
                handle TEXT UNIQUE NOT NULL,
                identity TEXT NOT NULL DEFAULT '',
                soul TEXT NOT NULL DEFAULT '',
                memory TEXT NOT NULL DEFAULT '',
                skills TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS api_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                key_hash TEXT UNIQUE NOT NULL,
                tier TEXT NOT NULL DEFAULT 'read',
                created_at TEXT NOT NULL,
                last_used_at TEXT
            );
            CREATE TABLE IF NOT EXISTS proxy_pool (
                id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                region TEXT NOT NULL DEFAULT 'US',
                encrypted_url BLOB NOT NULL,
                assigned_account_id TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS wg_tunnels (
                id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                region TEXT NOT NULL DEFAULT 'US',
                local_port INTEGER NOT NULL UNIQUE,
                proxy_id TEXT NOT NULL DEFAULT '',
                endpoint TEXT NOT NULL DEFAULT '',
                encrypted_conf BLOB NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS approval_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL DEFAULT '',
                host TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                decision TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS circuit_breakers (
                scope TEXT NOT NULL,
                target_id TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'closed',
                fail_streak INTEGER NOT NULL DEFAULT 0,
                last_domain TEXT NOT NULL DEFAULT '',
                open_until TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (scope, target_id)
            );
            CREATE TABLE IF NOT EXISTS kv (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_messages_room ON messages(room_id, id);
            CREATE INDEX IF NOT EXISTS idx_schedules_due ON scheduled_tasks(enabled, next_run_at);
            CREATE INDEX IF NOT EXISTS idx_tasks_room ON workspace_tasks(room_id, id);
            CREATE INDEX IF NOT EXISTS idx_artifacts_room ON room_artifacts(room_id, id);
            CREATE INDEX IF NOT EXISTS idx_decisions_room ON room_decisions(room_id, id);
            """
        )
        _ensure_columns(conn)
        _ensure_column(conn, "accounts", "desk_role", "TEXT NOT NULL DEFAULT 'Agen Muse'")
        _ensure_column(conn, "accounts", "avatar_style", "TEXT NOT NULL DEFAULT 'cat'")
        _ensure_column(conn, "accounts", "encrypted_proxy", "BLOB")
        _ensure_column(conn, "accounts", "encrypted_sso_jar", "BLOB")
        _ensure_column(conn, "accounts", "last_exit_ip", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "accounts", "last_exit_country", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "rooms", "brief", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "proxy_pool", "last_ip", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "proxy_pool", "last_country", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "proxy_pool", "last_latency_ms", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "proxy_pool", "last_status", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "proxy_pool", "last_checked_at", "TEXT NOT NULL DEFAULT ''")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS gemini_connectors (
                id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL DEFAULT '',
                label TEXT NOT NULL,
                project_label TEXT NOT NULL DEFAULT 'default',
                tier TEXT NOT NULL DEFAULT 'free',
                default_model TEXT NOT NULL DEFAULT 'gemini-2.5-flash',
                available_models_json TEXT NOT NULL DEFAULT '[]',
                encrypted_key BLOB NOT NULL,
                key_hint TEXT NOT NULL DEFAULT '',
                proxy_url TEXT NOT NULL DEFAULT '',
                encrypted_proxy BLOB,
                rpm_limit INTEGER NOT NULL DEFAULT 15,
                tpm_limit INTEGER NOT NULL DEFAULT 250000,
                rpd_limit INTEGER NOT NULL DEFAULT 500,
                rpd_baseline INTEGER NOT NULL DEFAULT 0,
                rpd_baseline_date_pt TEXT NOT NULL DEFAULT '',
                as_agent INTEGER NOT NULL DEFAULT 1,
                agent_duty TEXT NOT NULL DEFAULT 'advisor_reviewer',
                enabled INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'idle',
                latency_ms INTEGER NOT NULL DEFAULT 0,
                last_error TEXT NOT NULL DEFAULT '',
                last_error_code INTEGER NOT NULL DEFAULT 0,
                last_error_kind TEXT NOT NULL DEFAULT '',
                cooldown_until TEXT NOT NULL DEFAULT '',
                last_checked_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS gemini_usage_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                connector_id TEXT NOT NULL,
                project_label TEXT NOT NULL DEFAULT 'default',
                model TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT 'chat',
                room_id TEXT NOT NULL DEFAULT '',
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                output_tokens INTEGER NOT NULL DEFAULT 0,
                thought_tokens INTEGER NOT NULL DEFAULT 0,
                cached_tokens INTEGER NOT NULL DEFAULT 0,
                total_tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0.0,
                status_code INTEGER NOT NULL DEFAULT 200,
                ok INTEGER NOT NULL DEFAULT 1,
                error_kind TEXT NOT NULL DEFAULT '',
                duration_ms INTEGER NOT NULL DEFAULT 0,
                created_at_ts REAL NOT NULL,
                date_pt TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (connector_id) REFERENCES gemini_connectors(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_gemini_usage_conn_ts ON gemini_usage_events(connector_id, created_at_ts);
            CREATE INDEX IF NOT EXISTS idx_gemini_usage_proj_ts ON gemini_usage_events(project_label, created_at_ts);
            """
        )
        _ensure_column(conn, "gemini_connectors", "agent_duty", "TEXT NOT NULL DEFAULT 'advisor_reviewer'")
        _ensure_column(conn, "accounts", "agent_duty", "TEXT NOT NULL DEFAULT ''")
        db_maintenance.ensure_perf_indexes(conn)
        db_maintenance.repair_orphans(conn)
        recovered = db_maintenance.recover_stale_streaming(conn)
        if recovered:
            log.info("recovered %d stale streaming message(s)", recovered)
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version < 2:
            # One-time v5 migration: drop pre-pure-muse accounts exactly once,
            # with a file backup first, never on every startup.
            legacy = int(conn.execute("SELECT COUNT(*) FROM accounts WHERE kind NOT IN ('muse', 'gemini')").fetchone()[0])
            if legacy and DB_FILE.exists():
                shutil.copy2(DB_FILE, DB_FILE.with_suffix(".pre-v2.bak"))
            conn.execute("DELETE FROM accounts WHERE kind NOT IN ('muse', 'gemini')")
            version = 2
            conn.execute("PRAGMA user_version = 2")
        if version < 3:
            conn.execute("PRAGMA user_version = 3")
    try:
        db_maintenance.maybe_auto_backup(DB_FILE)
    except Exception as exc:
        log.warning("auto online backup skipped: %s", exc)


# ---------------------------------------------------------------------------
# Key-Value Settings
# ---------------------------------------------------------------------------


def kv_get(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    if not value:
        conn.execute("DELETE FROM kv WHERE key = ?", (key,))
    else:
        conn.execute("INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


# ---------------------------------------------------------------------------
# Muse Accounts (Agents)
# ---------------------------------------------------------------------------


def _decode_avatar_videos(raw_vids: str | None) -> dict:
    try:
        vids = json.loads(raw_vids or "{}")
        return vids if isinstance(vids, dict) else {}
    except Exception:
        return {}


def list_accounts(conn: sqlite3.Connection, *, include_secret: bool = False) -> list[dict]:
    cols = (
        "*"
        if include_secret
        else "id, name, kind, desk_role, role_prompt, avatar_style, vm_id, proxy_url, "
             "last_exit_ip, last_exit_country, "
             "enabled, hint, status, org_role, auto_allow, avatar_image, "
             "referral_code, referral_uses_left, referral_reward, referral_updated_at, "
             "has_redeemed_invite, avatar_videos_json, linked_email, system_session_id, "
             "agent_duty, latency_ms, last_error, last_checked_at, color, created_at, updated_at"
    )
    rows = conn.execute(f"SELECT {cols} FROM accounts WHERE kind IN ('muse', 'gemini') ORDER BY created_at ASC").fetchall()  # noqa: S608 - cols is a fixed literal, never user input
    out = [dict(r) for r in rows]
    if not include_secret:
        for item in out:
            item["proxy_url"] = mask_proxy_url(item.get("proxy_url"))
            item["avatar_image"] = public_avatar_url(item["id"], item.get("avatar_image"))
            item["avatar_videos"] = _decode_avatar_videos(item.pop("avatar_videos_json", "{}"))
    return out


def get_account(conn: sqlite3.Connection, account_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM accounts WHERE id = ? AND kind IN ('muse', 'gemini')", (account_id,)).fetchone()
    return dict(row) if row else None


def upsert_account(
    conn: sqlite3.Connection,
    *,
    account_id: str | None,
    name: str,
    ciphertext: bytes,
    kind: str = "muse",
    desk_role: str = "Agen Muse",
    role_prompt: str = "",
    avatar_style: str = "cat",
    vm_id: str = "",
    proxy_url: str = "",
    encrypted_proxy: bytes | None = None,
    hint: str = "",
    enabled: bool = True,
    status: str = "idle",
    color: str | None = None,
    linked_email: str | None = None,
    agent_duty: str = "",
) -> str:
    aid = (account_id or f"muse-{uuid.uuid4().hex[:8]}").strip()
    now = now_iso()
    safe_kind = kind if kind in ("muse", "gemini") else "muse"
    count = int(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0])
    chosen_color = color or AVATAR_COLORS[count % len(AVATAR_COLORS)]
    chosen_avatar = avatar_style if avatar_style in AVATAR_STYLES else AVATAR_STYLES[count % len(AVATAR_STYLES)]
    stored_proxy = mask_proxy_url(proxy_url) if encrypted_proxy is not None else proxy_url.strip()[:300]
    clean_email = (linked_email or "").strip()[:160]
    keep_email = linked_email is None
    conn.execute(
        """
        INSERT INTO accounts
            (id, name, kind, desk_role, role_prompt, avatar_style, vm_id, proxy_url, encrypted_proxy,
             enabled, encrypted_secret, hint, status, color, linked_email, agent_duty, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name = excluded.name,
            kind = excluded.kind,
            desk_role = excluded.desk_role,
            role_prompt = excluded.role_prompt,
            avatar_style = excluded.avatar_style,
            vm_id = CASE WHEN excluded.vm_id != '' THEN excluded.vm_id ELSE accounts.vm_id END,
            proxy_url = excluded.proxy_url,
            encrypted_proxy = excluded.encrypted_proxy,
            enabled = excluded.enabled,
            encrypted_secret = excluded.encrypted_secret,
            hint = excluded.hint,
            status = CASE WHEN excluded.status != 'idle' THEN excluded.status ELSE accounts.status END,
            linked_email = CASE WHEN ? THEN accounts.linked_email ELSE excluded.linked_email END,
            agent_duty = CASE WHEN excluded.agent_duty != '' THEN excluded.agent_duty ELSE accounts.agent_duty END,
            updated_at = excluded.updated_at
        """,
        (
            aid, name.strip()[:48], safe_kind, (desk_role or "Agen Muse").strip()[:48],
            role_prompt.strip()[:3000], chosen_avatar, vm_id.strip()[:120],
            stored_proxy[:300], encrypted_proxy, int(bool(enabled)), ciphertext, hint[:120],
            status[:40], chosen_color, clean_email, (agent_duty or "").strip()[:24], now, now, int(keep_email),
        ),
    )
    return aid


def set_account_email(conn: sqlite3.Connection, account_id: str, email: str) -> str | None:
    """Persist linked login email/contact for a muse.ai account (empty string clears)."""
    clean = (email or "").strip()[:160]
    cur = conn.execute(
        "UPDATE accounts SET linked_email = ?, updated_at = ? WHERE id = ? AND kind = 'muse'",
        (clean, now_iso(), account_id),
    )
    return clean if cur.rowcount > 0 else None


def update_account_secret(conn: sqlite3.Connection, account_id: str, ciphertext: bytes, hint: str) -> None:
    conn.execute(
        "UPDATE accounts SET encrypted_secret = ?, hint = ?, updated_at = ? WHERE id = ?",
        (ciphertext, hint[:120], now_iso(), account_id),
    )


def update_account_sso_jar(conn: sqlite3.Connection, account_id: str, ciphertext: bytes | None) -> None:
    conn.execute(
        "UPDATE accounts SET encrypted_sso_jar = ?, updated_at = ? WHERE id = ?",
        (ciphertext, now_iso(), account_id),
    )


def set_account_status(
    conn: sqlite3.Connection, account_id: str, status: str, *, error: str = "", vm_id: str | None = None
) -> None:
    if vm_id is not None:
        conn.execute(
            "UPDATE accounts SET status = ?, last_error = ?, vm_id = ?, last_checked_at = ? WHERE id = ?",
            (status[:40], error[:300], vm_id[:120], now_iso(), account_id),
        )
    else:
        conn.execute(
            "UPDATE accounts SET status = ?, last_error = ?, last_checked_at = ? WHERE id = ?",
            (status[:40], error[:300], now_iso(), account_id),
        )


def set_account_enabled(conn: sqlite3.Connection, account_id: str, enabled: bool) -> bool:
    """Toggle awake (1) vs sleeping RAM-saver (0) without clearing cookies or roles."""
    cur = conn.execute(
        "UPDATE accounts SET enabled = ?, updated_at = ? WHERE id = ? AND kind IN ('muse', 'gemini')",
        (1 if enabled else 0, now_iso(), account_id),
    )
    return cur.rowcount > 0


def delete_account(conn: sqlite3.Connection, account_id: str) -> bool:
    conn.execute("UPDATE proxy_pool SET assigned_account_id = '' WHERE assigned_account_id = ?", (account_id,))
    conn.execute("DELETE FROM employee_profiles WHERE account_id = ?", (account_id,))
    conn.execute("DELETE FROM circuit_breakers WHERE scope = 'account' AND target_id = ?", (account_id,))
    return conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,)).rowcount > 0


# ---------------------------------------------------------------------------
# Workspace Rooms & Members
# ---------------------------------------------------------------------------


def _hydrate_room_member(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["proxy_url"] = mask_proxy_url(d.get("proxy_url"))
    d["avatar_image"] = public_avatar_url(d["id"], d.get("avatar_image"))
    default_role = d.get("desk_role") or "Agen Muse"
    default_prompt = d.get("role_prompt") or ""
    room_role = (d.get("room_role") or "").strip()
    room_prompt = (d.get("room_role_prompt") or "").strip()
    d["default_desk_role"] = default_role
    d["default_role_prompt"] = default_prompt
    d["room_role"] = room_role
    d["room_role_prompt"] = room_prompt
    d["desk_role"] = room_role or default_role
    d["role_prompt"] = room_prompt or default_prompt
    return d


def list_rooms(conn: sqlite3.Connection) -> list[dict]:
    rooms = [dict(r) for r in conn.execute("SELECT * FROM rooms ORDER BY updated_at DESC, created_at DESC").fetchall()]
    if not rooms:
        return rooms
    members: dict[str, list[dict]] = {r["id"]: [] for r in rooms}
    for row in conn.execute(
        """
        SELECT rm.room_id, a.id, a.name, a.kind, a.desk_role, a.role_prompt, a.avatar_style,
               a.vm_id, a.proxy_url, a.enabled, a.status, a.org_role, a.auto_allow, a.avatar_image, a.color,
               a.agent_duty, rm.sort_order, rm.muse_session_id, rm.room_role, rm.room_role_prompt
        FROM room_members rm JOIN accounts a ON a.id = rm.account_id
        WHERE a.kind IN ('muse', 'gemini') ORDER BY rm.sort_order ASC, a.name ASC
        """
    ):
        d = _hydrate_room_member(row)
        members.setdefault(d.pop("room_id"), []).append(d)
    last_by_room: dict[str, dict] = {}
    for row in conn.execute(
        """
        SELECT room_id, sender_name, content, created_at FROM messages
        WHERE id IN (SELECT MAX(id) FROM messages GROUP BY room_id)
        """
    ):
        d = dict(row)
        last_by_room[d.pop("room_id")] = d
    for room in rooms:
        room["members"] = members.get(room["id"], [])
        room["last_message"] = last_by_room.get(room["id"])
    return rooms


def get_room(conn: sqlite3.Connection, room_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["members"] = get_room_members(conn, room_id)
    return data


def get_room_members(conn: sqlite3.Connection, room_id: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT a.id, a.name, a.kind, a.desk_role, a.role_prompt, a.avatar_style,
               a.vm_id, a.proxy_url, a.enabled, a.status, a.org_role, a.auto_allow, a.avatar_image,
               a.color, a.agent_duty, rm.sort_order, rm.muse_session_id, rm.room_role, rm.room_role_prompt
        FROM room_members rm JOIN accounts a ON a.id = rm.account_id
        WHERE rm.room_id = ? AND a.kind IN ('muse', 'gemini') ORDER BY rm.sort_order ASC, a.name ASC
        """,
        (room_id,),
    ).fetchall()
    return [_hydrate_room_member(r) for r in rows]


def find_direct_room(conn: sqlite3.Connection, account_id: str) -> dict | None:
    row = conn.execute(
        "SELECT r.id FROM rooms r JOIN room_members rm ON rm.room_id = r.id WHERE r.kind = 'direct' AND rm.account_id = ? LIMIT 1",
        (account_id,),
    ).fetchone()
    return get_room(conn, row["id"]) if row else None


def create_room(
    conn: sqlite3.Connection, name: str, kind: str, member_ids: list[str], auto_mode: str = "discuss", brief: str = "",
    auto_mesh: bool = True,
) -> str:
    rid = f"room-{uuid.uuid4().hex[:10]}"
    now = now_iso()
    mode = auto_mode if auto_mode in AUTO_MODES else "discuss"
    conn.execute(
        "INSERT INTO rooms (id, name, kind, auto_mode, brief, auto_mesh, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (rid, name.strip()[:64], kind, mode, brief.strip()[:4000], 1 if auto_mesh else 0, now, now),
    )
    for idx, aid in enumerate(member_ids):
        conn.execute("INSERT OR IGNORE INTO room_members (room_id, account_id, sort_order) VALUES (?, ?, ?)", (rid, aid, idx))
    return rid


def _apply_member_roles(conn: sqlite3.Connection, room_id: str, member_roles: dict[str, dict]) -> None:
    for aid, spec in (member_roles or {}).items():
        if not isinstance(spec, dict):
            continue
        r_role = str(spec.get("room_role") or "").strip()[:48]
        r_prompt = str(spec.get("room_role_prompt") or "").strip()[:3000]
        conn.execute(
            "UPDATE room_members SET room_role = ?, room_role_prompt = ? WHERE room_id = ? AND account_id = ?",
            (r_role, r_prompt, room_id, aid),
        )


def set_room_member_role(
    conn: sqlite3.Connection,
    room_id: str,
    account_id: str,
    *,
    room_role: str = "",
    room_role_prompt: str = "",
) -> bool:
    cur = conn.execute(
        "UPDATE room_members SET room_role = ?, room_role_prompt = ? WHERE room_id = ? AND account_id = ?",
        (str(room_role or "").strip()[:48], str(room_role_prompt or "").strip()[:3000], room_id, account_id),
    )
    return cur.rowcount > 0


def update_room(
    conn: sqlite3.Connection,
    room_id: str,
    *,
    name: str | None = None,
    auto_mode: str | None = None,
    brief: str | None = None,
    member_ids: list[str] | None = None,
    synthesizer_id: str | None = None,
    majelis_budget: int | None = None,
    auto_allow: bool | None = None,
    auto_revise: bool | None = None,
    auto_mesh: bool | None = None,
    member_roles: dict[str, dict] | None = None,
) -> bool:
    room = get_room(conn, room_id)
    if not room:
        return False
    new_name = name.strip()[:64] if name else room["name"]
    new_mode = auto_mode if auto_mode in AUTO_MODES else room["auto_mode"]
    new_brief = room["brief"] if brief is None else brief.strip()[:4000]
    new_synth = room.get("synthesizer_id", "") if synthesizer_id is None else synthesizer_id.strip()[:64]
    new_budget = room.get("majelis_budget", 0) if majelis_budget is None else max(0, min(int(majelis_budget), 100))
    new_auto = room.get("auto_allow", 0) if auto_allow is None else (1 if auto_allow else 0)
    new_revise = room.get("auto_revise", 1) if auto_revise is None else (1 if auto_revise else 0)
    new_mesh = room.get("auto_mesh", 1) if auto_mesh is None else (1 if auto_mesh else 0)
    conn.execute(
        "UPDATE rooms SET name = ?, auto_mode = ?, brief = ?, synthesizer_id = ?, majelis_budget = ?, auto_allow = ?, auto_revise = ?, auto_mesh = ?, updated_at = ? WHERE id = ?",
        (new_name, new_mode, new_brief, new_synth, new_budget, new_auto, new_revise, new_mesh, now_iso(), room_id),
    )
    if member_ids is not None:
        old_meta = {
            m["id"]: (m.get("muse_session_id", ""), m.get("room_role", ""), m.get("room_role_prompt", ""))
            for m in room["members"]
        }
        conn.execute("DELETE FROM room_members WHERE room_id = ?", (room_id,))
        for idx, aid in enumerate(member_ids):
            sid, rr, rrp = old_meta.get(aid, ("", "", ""))
            conn.execute(
                "INSERT OR IGNORE INTO room_members (room_id, account_id, sort_order, muse_session_id, room_role, room_role_prompt) VALUES (?, ?, ?, ?, ?, ?)",
                (room_id, aid, idx, sid, rr, rrp),
            )
    if member_roles is not None:
        _apply_member_roles(conn, room_id, member_roles)
    return True


def set_account_system_session(conn: sqlite3.Connection, account_id: str, session_id: str) -> None:
    conn.execute(
        "UPDATE accounts SET system_session_id = ?, updated_at = ? WHERE id = ?",
        ((session_id or "")[:120], now_iso(), account_id),
    )


def delete_messages_by_session(conn: sqlite3.Connection, room_id: str, session_id: str) -> int:
    return conn.execute(
        "DELETE FROM messages WHERE room_id = ? AND muse_session_id = ?",
        (room_id, session_id),
    ).rowcount


def set_member_muse_session(conn: sqlite3.Connection, room_id: str, account_id: str, session_id: str) -> None:
    conn.execute(
        "UPDATE room_members SET muse_session_id = ? WHERE room_id = ? AND account_id = ?",
        (session_id[:120], room_id, account_id),
    )


def reset_room_sessions(conn: sqlite3.Connection, room_id: str) -> int:
    return conn.execute("UPDATE room_members SET muse_session_id = '' WHERE room_id = ?", (room_id,)).rowcount


def delete_room(conn: sqlite3.Connection, room_id: str) -> bool:
    return conn.execute("DELETE FROM rooms WHERE id = ?", (room_id,)).rowcount > 0


# ---------------------------------------------------------------------------
# Messages & Attachments
# ---------------------------------------------------------------------------


def _loads_attachments(raw: str | None) -> list:
    try:
        val = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return []
    return val if isinstance(val, list) else []


def _loads_reactions(raw: str | None) -> dict[str, list[str]]:
    if not raw:
        return {}
    try:
        val = json.loads(raw)
    except Exception:
        return {}
    if not isinstance(val, dict):
        return {}
    clean: dict[str, list[str]] = {}
    for k, v in val.items():
        if isinstance(k, str) and k.strip() and isinstance(v, list):
            actors = [str(a) for a in v if str(a).strip()]
            if actors:
                clean[k.strip()[:16]] = actors
    return clean


def _build_reply_preview(row: sqlite3.Row | dict) -> dict:
    content = str(row["content"] or "").strip()
    snippet = (content[:137] + "…") if len(content) > 140 else content
    atts = _loads_attachments(row["attachments_json"])
    return {
        "id": int(row["id"]),
        "sender_name": str(row["sender_name"] or ""),
        "sender_kind": str(row["sender_kind"] or ""),
        "sender_id": str(row["sender_id"] or ""),
        "content": snippet,
        "has_attachments": bool(atts),
    }


def _attach_reply_previews(conn: sqlite3.Connection, out: list[dict], reply_ids: set[int]) -> None:
    if not reply_ids:
        return
    placeholders = ",".join("?" for _ in reply_ids)
    qrows = conn.execute(
        f"SELECT id, room_id, sender_id, sender_name, sender_kind, content, attachments_json FROM messages WHERE id IN ({placeholders})",  # noqa: S608
        tuple(reply_ids),
    ).fetchall()
    by_id = {int(q["id"]): q for q in qrows}
    for d in out:
        q = by_id.get(d.get("reply_to_id"))
        if q and q["room_id"] == d["room_id"]:
            d["reply_preview"] = _build_reply_preview(q)


def _hydrate_messages(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[dict]:
    out = []
    reply_ids: set[int] = set()
    for r in rows:
        d = dict(r)
        d["attachments"] = _loads_attachments(d.get("attachments_json"))
        d["reactions"] = _loads_reactions(d.get("reactions_json"))
        d["reply_preview"] = None
        rid = d.get("reply_to_id")
        if isinstance(rid, int) and rid > 0:
            reply_ids.add(rid)
        out.append(d)
    _attach_reply_previews(conn, out, reply_ids)
    return out


def add_message(
    conn: sqlite3.Connection,
    room_id: str,
    sender_id: str,
    sender_name: str,
    sender_kind: str,
    content: str,
    *,
    status: str = "done",
    error_text: str = "",
    attachments: list[dict] | None = None,
    reply_to_id: int | None = None,
    muse_session_id: str = "",
) -> dict:
    now = now_iso()
    att_json = json.dumps(attachments or [], ensure_ascii=False)
    valid_reply: int | None = None
    if isinstance(reply_to_id, int) and reply_to_id > 0:
        found = conn.execute("SELECT id FROM messages WHERE id = ? AND room_id = ?", (reply_to_id, room_id)).fetchone()
        if found:
            valid_reply = int(found["id"])
    cur = conn.execute(
        """
        INSERT INTO messages
            (room_id, sender_id, sender_name, sender_kind, content, status, error_text, attachments_json, reply_to_id, muse_session_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (room_id, sender_id, sender_name[:64], sender_kind, content, status, error_text[:400], att_json, valid_reply, str(muse_session_id or ""), now),
    )
    conn.execute("UPDATE rooms SET updated_at = ? WHERE id = ?", (now, room_id))
    return get_message(conn, int(cur.lastrowid or 0)) or {}


def update_message(
    conn: sqlite3.Connection,
    msg_id: int,
    *,
    content: str | None = None,
    status: str | None = None,
    error_text: str | None = None,
    attachments: list[dict] | None = None,
    reply_to_id: int | None = None,
) -> dict | None:
    row = get_message(conn, msg_id)
    if not row:
        return None
    new_content = row["content"] if content is None else content
    new_status = row["status"] if status is None else status
    new_error = row["error_text"] if error_text is None else error_text[:400]
    new_att = row["attachments_json"] if attachments is None else json.dumps(attachments, ensure_ascii=False)
    new_reply = row.get("reply_to_id")
    if reply_to_id is not None and int(reply_to_id) < msg_id:
        found = conn.execute(
            "SELECT id FROM messages WHERE id = ? AND room_id = ?",
            (int(reply_to_id), row["room_id"]),
        ).fetchone()
        if found:
            new_reply = int(found["id"])
    conn.execute(
        "UPDATE messages SET content = ?, status = ?, error_text = ?, attachments_json = ?, reply_to_id = ? WHERE id = ?",
        (new_content, new_status, new_error, new_att, new_reply, msg_id),
    )
    return get_message(conn, msg_id)


def toggle_message_reaction(
    conn: sqlite3.Connection,
    room_id: str,
    msg_id: int,
    emoji: str,
    actor: str = "user",
) -> dict | None:
    clean = (emoji or "").strip()
    if not clean or len(clean) > 16:
        raise ValueError("Emoticon tidak valid.")
    row = conn.execute("SELECT * FROM messages WHERE id = ? AND room_id = ?", (msg_id, room_id)).fetchone()
    if not row:
        return None
    reactions = _loads_reactions(row["reactions_json"])
    actors = list(reactions.get(clean, []))
    if actor in actors:
        actors.remove(actor)
    else:
        actors.append(actor)
    if actors:
        reactions[clean] = actors
    else:
        reactions.pop(clean, None)
    conn.execute(
        "UPDATE messages SET reactions_json = ? WHERE id = ?",
        (json.dumps(reactions, ensure_ascii=False), msg_id),
    )
    return get_message(conn, msg_id)


def get_message(conn: sqlite3.Connection, msg_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
    if not row:
        return None
    return _hydrate_messages(conn, [row])[0]


def list_messages(conn: sqlite3.Connection, room_id: str, limit: int = 80, after_id: int | None = None) -> list[dict]:
    if after_id is not None:
        rows = conn.execute(
            "SELECT * FROM messages WHERE room_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
            (room_id, after_id, min(max(limit, 1), 300)),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM (SELECT * FROM messages WHERE room_id = ? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
            (room_id, min(max(limit, 1), 300)),
        ).fetchall()
    return _hydrate_messages(conn, rows)


def add_attachment(conn: sqlite3.Connection, room_id: str, meta: dict) -> dict:
    conn.execute(
        "INSERT INTO attachments (id, room_id, filename, mime_type, size_bytes, storage_rel, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (meta["id"], room_id, meta["filename"], meta["mime_type"], meta["size_bytes"], meta["storage_rel"], now_iso()),
    )
    return {**meta, "url": f"/api/media/{meta['id']}"}


def list_room_attachments(conn: sqlite3.Connection, room_id: str, limit: int = 40) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM attachments WHERE room_id = ? ORDER BY created_at DESC LIMIT ?", (room_id, min(max(limit, 1), 200))
    ).fetchall()
    return [{**dict(r), "url": f"/api/media/{r['id']}"} for r in rows]


def delete_attachment(conn: sqlite3.Connection, room_id: str, att_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM attachments WHERE id = ? AND room_id = ?", (att_id, room_id)
    ).fetchone()
    if not row:
        return None
    conn.execute("DELETE FROM attachments WHERE id = ?", (att_id,))
    refs = conn.execute(
        "SELECT COUNT(*) FROM attachments WHERE storage_rel = ?", (row["storage_rel"],)
    ).fetchone()[0]
    return {**dict(row), "shared_refs": refs}


def get_attachment(conn: sqlite3.Connection, att_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM attachments WHERE id = ?", (att_id,)).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# Workspace Tasks (Deliverables) & Pinned Artifacts
# ---------------------------------------------------------------------------


def list_tasks(conn: sqlite3.Connection, room_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM workspace_tasks WHERE room_id = ? ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'todo' THEN 1 ELSE 2 END, id DESC",
        (room_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_task(conn: sqlite3.Connection, task_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM workspace_tasks WHERE id = ?", (task_id,)).fetchone()
    return dict(row) if row else None


def create_task(conn: sqlite3.Connection, room_id: str, title: str, assignee_id: str = "") -> dict:
    now = now_iso()
    cur = conn.execute(
        "INSERT INTO workspace_tasks (room_id, title, assignee_id, status, created_at, updated_at) VALUES (?, ?, ?, 'todo', ?, ?)",
        (room_id, title.strip()[:240], assignee_id.strip()[:64], now, now),
    )
    return get_task(conn, int(cur.lastrowid or 0)) or {}


def update_task(
    conn: sqlite3.Connection,
    task_id: int,
    *,
    title: str | None = None,
    assignee_id: str | None = None,
    status: str | None = None,
    result_snippet: str | None = None,
) -> dict | None:
    row = get_task(conn, task_id)
    if not row:
        return None
    new_title = row["title"] if title is None else title.strip()[:240]
    new_assignee = row["assignee_id"] if assignee_id is None else assignee_id.strip()[:64]
    new_status = status if status in TASK_STATUSES else row["status"]
    new_snippet = row["result_snippet"] if result_snippet is None else result_snippet[:500]
    conn.execute(
        "UPDATE workspace_tasks SET title = ?, assignee_id = ?, status = ?, result_snippet = ?, updated_at = ? WHERE id = ?",
        (new_title, new_assignee, new_status, new_snippet, now_iso(), task_id),
    )
    return get_task(conn, task_id)


def delete_task(conn: sqlite3.Connection, task_id: int) -> bool:
    return conn.execute("DELETE FROM workspace_tasks WHERE id = ?", (task_id,)).rowcount > 0


def list_artifacts(conn: sqlite3.Connection, room_id: str, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM room_artifacts WHERE room_id = ? ORDER BY id DESC LIMIT ?", (room_id, min(max(limit, 1), 200))
    ).fetchall()
    return [dict(r) for r in rows]


def create_artifact(conn: sqlite3.Connection, room_id: str, title: str, content: str, source_sender: str = "") -> dict:
    now = now_iso()
    cur = conn.execute(
        "INSERT INTO room_artifacts (room_id, title, content, source_sender, created_at) VALUES (?, ?, ?, ?, ?)",
        (room_id, title.strip()[:120], content.strip()[:12_000], source_sender.strip()[:64], now),
    )
    row = conn.execute("SELECT * FROM room_artifacts WHERE id = ?", (int(cur.lastrowid or 0),)).fetchone()
    return dict(row) if row else {}


def delete_artifact(conn: sqlite3.Connection, artifact_id: int) -> bool:
    return conn.execute("DELETE FROM room_artifacts WHERE id = ?", (artifact_id,)).rowcount > 0


# ---------------------------------------------------------------------------
# Schedules
# ---------------------------------------------------------------------------


def list_schedules(conn: sqlite3.Connection, room_id: str | None = None) -> list[dict]:
    if room_id:
        rows = conn.execute("SELECT * FROM scheduled_tasks WHERE room_id = ? ORDER BY id DESC", (room_id,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM scheduled_tasks ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


def get_schedule(conn: sqlite3.Connection, sid: int) -> dict | None:
    row = conn.execute("SELECT * FROM scheduled_tasks WHERE id = ?", (sid,)).fetchone()
    return dict(row) if row else None


def list_schedules_for_account(conn: sqlite3.Connection, account_id: str) -> list[dict]:
    rows = conn.execute(
        """
        SELECT s.*, r.name AS room_name, r.kind AS room_kind
        FROM scheduled_tasks s
        JOIN rooms r ON r.id = s.room_id
        JOIN room_members rm ON rm.room_id = s.room_id
        WHERE rm.account_id = ?
        ORDER BY s.id DESC
        """,
        (account_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def toggle_schedule(conn: sqlite3.Connection, sid: int, enabled: bool, next_run_at: str | None = None) -> bool:
    if enabled and next_run_at is not None:
        return conn.execute(
            "UPDATE scheduled_tasks SET enabled = 1, next_run_at = ? WHERE id = ?",
            (next_run_at, sid),
        ).rowcount > 0
    return conn.execute(
        "UPDATE scheduled_tasks SET enabled = ? WHERE id = ?",
        (1 if enabled else 0, sid),
    ).rowcount > 0


def create_schedule(conn: sqlite3.Connection, fields: dict) -> int:
    cur = conn.execute(
        """
        INSERT INTO scheduled_tasks
            (room_id, name, prompt, schedule_type, time_hm, interval_minutes, weekdays,
             window_start, window_end, date_start, date_end, timezone, enabled, isolated, next_run_at, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            fields["room_id"], fields.get("name", "")[:80], fields["prompt"][:4000],
            fields["schedule_type"], fields.get("time_hm", "09:00"),
            int(fields.get("interval_minutes", 60)), fields.get("weekdays", "1,2,3,4,5"),
            fields.get("window_start", ""), fields.get("window_end", ""),
            fields.get("date_start", ""), fields.get("date_end", ""),
            fields.get("timezone", "Asia/Jakarta"), int(bool(fields.get("enabled", True))),
            int(bool(fields.get("isolated", False))),
            fields.get("next_run_at"), now_iso(),
        ),
    )
    return int(cur.lastrowid or 0)


def delete_schedule(conn: sqlite3.Connection, sid: int) -> bool:
    return conn.execute("DELETE FROM scheduled_tasks WHERE id = ?", (sid,)).rowcount > 0


def claim_due_schedule(conn: sqlite3.Connection, sid: int, expected_next: str, new_next: str | None) -> bool:
    cur = conn.execute(
        """
        UPDATE scheduled_tasks
        SET next_run_at = ?, last_run_at = ?, run_count = run_count + 1,
            enabled = CASE WHEN ? IS NULL THEN 0 ELSE enabled END
        WHERE id = ? AND enabled = 1 AND next_run_at = ?
        """,
        (new_next, now_iso(), new_next, sid, expected_next),
    )
    return cur.rowcount == 1


def record_schedule_result(conn: sqlite3.Connection, sid: int, status: str, error: str = "") -> None:
    conn.execute(
        "UPDATE scheduled_tasks SET last_status = ?, last_error = ? WHERE id = ?",
        (status[:32], error[:120], sid),
    )


# ---------------------------------------------------------------------------
# Majelis decisions (deliberation outcome + owner approval gate)
# ---------------------------------------------------------------------------


def create_decision(conn, room_id, *, title, content, open_questions="", next_steps="", source_sender="", dissent=""):
    cur = conn.execute(
        "INSERT INTO room_decisions (room_id, title, content, open_questions, next_steps, dissent, status, source_sender, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 'proposed', ?, ?)",
        (room_id, title.strip()[:160], content.strip()[:8000], open_questions.strip()[:4000],
         next_steps.strip()[:4000], dissent.strip()[:4000], source_sender.strip()[:64], now_iso()),
    )
    return get_decision(conn, int(cur.lastrowid or 0)) or {}


def get_decision(conn, decision_id):
    row = conn.execute("SELECT * FROM room_decisions WHERE id = ?", (decision_id,)).fetchone()
    return dict(row) if row else None


def list_decisions(conn, room_id, limit=50):
    rows = conn.execute(
        "SELECT * FROM room_decisions WHERE room_id = ? ORDER BY id DESC LIMIT ?",
        (room_id, min(max(limit, 1), 200)),
    ).fetchall()
    return [dict(r) for r in rows]


def decide(conn, room_id, decision_id, status):
    """Owner approval gate: only a proposed decision can be approved/rejected."""
    if status not in ("approved", "rejected"):
        return None
    cur = conn.execute(
        "UPDATE room_decisions SET status = ?, decided_at = ? WHERE id = ? AND room_id = ? AND status = 'proposed'",
        (status, now_iso(), decision_id, room_id),
    )
    if cur.rowcount != 1:
        return None
    return get_decision(conn, decision_id)


def decision_next_step_titles(next_steps: str, limit: int = 20) -> list[str]:
    """One task title per next-step line, bullet/numbering stripped."""
    titles = []
    for raw in (next_steps or "").splitlines():
        line = raw.strip().lstrip("-*•").strip()
        head, sep, rest = line.partition(". ")
        if sep and head.isdigit():
            line = rest.strip()
        if line and line.lower() not in ("tidak ada", "tidak ada."):
            titles.append(line[:240])
        if len(titles) >= limit:
            break
    return titles


def approve_decision_to_tasks(conn, room_id, decision_id):
    """Approve once and materialize next steps as board tasks, atomically.

    Returns (decision, tasks) or (None, []) when already decided/missing.
    Assignee: the synthesizer (source_sender) when still a room member,
    else the first member, else unassigned.
    """
    decision = decide(conn, room_id, decision_id, "approved")
    if not decision:
        return None, []
    room = get_room(conn, room_id) or {}
    members = room.get("members") or []
    assignee = next((m["id"] for m in members if m["name"] == decision.get("source_sender")), "")
    if not assignee and members:
        assignee = members[0]["id"]
    titles = decision_next_step_titles(decision.get("next_steps") or "")
    if not titles:
        titles = [decision["title"]]
    tasks = [create_task(conn, room_id, title, assignee) for title in titles]
    return decision, tasks


# ---------------------------------------------------------------------------
# Token usage ledger (local estimate) + official quota snapshots
# Muse reports usage against the subscription allowance, not an exact token
# balance, so est_tokens is a chars/4 estimate of traffic Majelis sent and
# received. Official allowance text comes from the agent itself
# (subscription-status) and is stored as a quota snapshot.
# ---------------------------------------------------------------------------


def estimate_tokens(prompt_chars: int, reply_chars: int) -> int:
    return max(0, (prompt_chars + reply_chars + 3) // 4)


def record_usage(conn, account_id, room_id, prompt_chars, reply_chars, ok=True):
    conn.execute(
        "INSERT INTO usage_events (account_id, room_id, prompt_chars, reply_chars, est_tokens, ok, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (account_id, room_id, int(prompt_chars), int(reply_chars),
         estimate_tokens(int(prompt_chars), int(reply_chars)), 1 if ok else 0, now_iso()),
    )


def _select_best_quota_snap(conn, account_id: str) -> tuple[dict | None, dict | None, bool, dict | None]:
    snaps = conn.execute(
        "SELECT report, created_at FROM quota_snapshots WHERE account_id = ? ORDER BY id DESC LIMIT 10",
        (account_id,),
    ).fetchall()
    raw_latest = dict(snaps[0]) if snaps else None
    for s in snaps:
        parsed = parse_quota_report(s["report"])
        if is_valid_quota_report(parsed, s["report"]):
            return dict(s), parsed, True, None
    return raw_latest, None, False, raw_latest


def usage_summary(conn) -> list[dict]:
    """Per-account estimated tokens: today / 7d / 30d / total + replies."""
    accounts = conn.execute(
        "SELECT id, name, kind, status, linked_email, referral_code, referral_uses_left, referral_reward, referral_updated_at "
        "FROM accounts WHERE kind IN ('muse', 'gemini') ORDER BY name"
    ).fetchall()
    out = []
    for acct in accounts:
        row = {
            "id": acct["id"],
            "account_id": acct["id"],
            "name": acct["name"],
            "kind": acct["kind"] or "muse",
            "status": acct["status"],
            "linked_email": acct["linked_email"] or "",
            "referral_code": acct["referral_code"] or "",
            "referral_uses_left": acct["referral_uses_left"],
            "referral_reward": acct["referral_reward"] or "",
            "referral_updated_at": acct["referral_updated_at"] or "",
        }
        agg = conn.execute(
            """
            SELECT
              COALESCE(SUM(CASE WHEN date(created_at) = date('now') THEN est_tokens END),0) today_t,
              SUM(CASE WHEN date(created_at) = date('now') THEN 1 ELSE 0 END) today_n,
              COALESCE(SUM(CASE WHEN created_at >= datetime('now','-7 days') THEN est_tokens END),0) week_t,
              SUM(CASE WHEN created_at >= datetime('now','-7 days') THEN 1 ELSE 0 END) week_n,
              COALESCE(SUM(CASE WHEN created_at >= datetime('now','-30 days') THEN est_tokens END),0) month_t,
              SUM(CASE WHEN created_at >= datetime('now','-30 days') THEN 1 ELSE 0 END) month_n,
              COALESCE(SUM(est_tokens),0) total_t, COUNT(*) total_n
            FROM usage_events WHERE account_id = ?
            """,
            (acct["id"],),
        ).fetchone()
        for label in ("today", "week", "month", "total"):
            row[label] = {"est_tokens": int(agg[f"{label}_t"] or 0),
                          "replies": int(agg[f"{label}_n"] or 0)}
        daily = conn.execute(
            "SELECT date(created_at) d, SUM(est_tokens) t FROM usage_events "
            "WHERE account_id = ? AND created_at >= datetime('now', '-14 days') "
            "GROUP BY d ORDER BY d",
            (acct["id"],),
        ).fetchall()
        row["daily_14d"] = [{"date": r["d"], "est_tokens": int(r["t"] or 0)} for r in daily]
        chosen_snap, chosen_quota, is_valid, unparsed_latest = _select_best_quota_snap(conn, acct["id"])
        row["quota_snapshot"] = chosen_snap
        row["quota"] = chosen_quota
        row["quota_valid"] = is_valid
        row["quota_raw_latest"] = unparsed_latest
        out.append(row)
    return out


def save_quota_snapshot(conn, account_id, report, *, force: bool = False) -> bool:
    clean = (report or "").strip()[:4000]
    if not clean:
        return False
    if not force and not is_valid_quota_report(parse_quota_report(clean), clean):
        return False
    conn.execute(
        "INSERT INTO quota_snapshots (account_id, report, created_at) VALUES (?, ?, ?)",
        (account_id, clean, now_iso()),
    )
    return True


_PREAMBLE_HINTS = (
    "akan cek", "saya akan", "aku akan", "memeriksa", "checking your", "checking now",
    "pakai skill", "lapor format", "tunggu sebentar", "let me check", "i'll check",
)
_PROSE_PLAN_RE = re.compile(r"\b(Free|Pro|Plus|Team|Enterprise|Max)\b", re.I)
_PROSE_PCT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
_PROSE_RESET_RE = re.compile(r"resets?\s*(?:on|at|:)?\s*([^\n.;]{4,40})", re.I)
_PROSE_EXTRA_RE = re.compile(r"(?:sisa|remaining|left|bonus|tambahan|additional)[^\n\d]{0,28}?(\d+(?:[.,]\d+)?)\s*(b|bn|billion|miliar|mlr|m|jt|juta|million)\b", re.I)
_TOKEN_VAL_RE = re.compile(r"([\d]+(?:[.,]\d+)?)\s*([bm])", re.I)


def _prose_plan_pct(text: str, low: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    m_plan = _PROSE_PLAN_RE.search(text)
    if m_plan and any(k in low for k in ("plan", "paket", "subscription", "langganan")):
        out["plan"] = m_plan.group(1).title()
    m_pct = _PROSE_PCT_RE.search(text)
    if m_pct and any(k in low for k in ("weekly", "mingguan", "terpakai", "used", "limit", "kuota")):
        try:
            out["weekly_used_pct"] = max(0.0, min(100.0, float(m_pct.group(1).replace(",", "."))))
        except ValueError:
            pass
    return out


def _extract_prose_quota_fields(text: str) -> dict[str, Any]:
    src = text or ""
    out = _prose_plan_pct(src, src.lower())
    m_rst = _PROSE_RESET_RE.search(src)
    if m_rst:
        out["weekly_reset"] = m_rst.group(1).strip()
    m_ext = _PROSE_EXTRA_RE.search(src)
    if m_ext:
        short, lbl = _normalize_additional_left(f"{m_ext.group(1)} {m_ext.group(2)}")
        out.update({"additional_left": short, "additional_left_short": short, "additional_left_label": lbl})
    return out


def is_valid_quota_report(parsed: dict | None, raw_report: str = "") -> bool:
    """Reject conversational preamble replies that lack real quota numbers."""
    if not isinstance(parsed, dict):
        return False
    low = (raw_report or "").lower()
    has_numeric = (
        parsed.get("weekly_used_pct") is not None
        or parsed.get("additional_used_pct") is not None
        or bool(parsed.get("additional_left"))
    )
    if has_numeric:
        return True
    if any(h in low for h in _PREAMBLE_HINTS):
        return False
    return bool(parsed.get("plan")) and "plan:" in low


def parse_additional_token_value(raw: str | None) -> float:
    if not raw:
        return 0.0
    m = _TOKEN_VAL_RE.search(str(raw))
    if not m:
        return 0.0
    num = float(m.group(1).replace(",", "."))
    return num * (1e9 if m.group(2).upper() == "B" else 1e6)


def _format_extra_total(total_val: float) -> str:
    if total_val <= 0:
        return "—"
    if total_val >= 1e9:
        v = total_val / 1e9
        s = f"{v:.1f}".rstrip("0").rstrip(".")
        return f"{s}B ({s} Miliar)"
    v = total_val / 1e6
    s = f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{s}M ({s} Juta)"


def _sum_usage_metric(accounts: list[dict], bucket: str, field: str) -> int:
    return sum(int((a.get(bucket) or {}).get(field) or 0) for a in accounts)


def usage_totals(accounts: list[dict]) -> dict:
    extra_sum = sum(parse_additional_token_value((a.get("quota") or {}).get("additional_left")) for a in accounts)
    return {
        "total_est_tokens": _sum_usage_metric(accounts, "total", "est_tokens"),
        "today_est_tokens": _sum_usage_metric(accounts, "today", "est_tokens"),
        "week_est_tokens": _sum_usage_metric(accounts, "week", "est_tokens"),
        "total_replies": _sum_usage_metric(accounts, "total", "replies"),
        "total_extra_tokens": extra_sum,
        "total_extra_label": _format_extra_total(extra_sum),
    }


_QUOTA_EMPTY_TOKENS = frozenset({
    "", "-", "—", "n/a", "na", "none", "null", "not provided", "unknown",
    "tidak ada", "tidak tersedia", "belum ada",
})
_QUOTA_B_RE = re.compile(r"^([\d]+(?:[.,]\d+)?)\s*(?:b|bn|billion|miliar|mlr)(?:\s+tokens?)?$", re.I)
_QUOTA_ID_M_RE = re.compile(r"^([\d]+(?:[.,]\d+)?)\s+m(?:\s+tokens?)?$", re.I)
_QUOTA_MILLION_RE = re.compile(r"^([\d]+(?:[.,]\d+)?)\s*(?:jt|juta|million)(?:\s+tokens?)?$", re.I)


def _clean_quota_val(raw: str) -> str | None:
    val = (raw or "").strip().strip("*` ")
    return None if val.lower() in _QUOTA_EMPTY_TOKENS else val


def _normalize_plan(raw: str) -> str | None:
    val = _clean_quota_val(raw)
    if not val:
        return None
    low = val.lower()
    if "no subscription" in low or "does not have a subscription" in low:
        return "Free"
    return val


def _fmt_num_token(raw_num: str) -> str:
    return raw_num.replace(",", ".")


def _normalize_additional_left(raw: str) -> tuple[str | None, str | None]:
    """Normalize Muse additional token strings, fixing Indonesian 'M' (Miliar) vs English 'M' (Million).

    Muse's Indonesian subscription-status output reports e.g. 'sisa 7 M token' meaning 7 Miliar (7B),
    NOT 7 Million. Returns (display_label, short_label).
    """
    val = _clean_quota_val(raw)
    if not val:
        return None, None
    # Strip trailing parenthetical duplicate like "1B (1 Miliar)" if re-parsed.
    base = re.sub(r"\s*\([^)]*\)\s*$", "", val).strip()
    m_b = _QUOTA_B_RE.match(base) or _QUOTA_ID_M_RE.match(base)
    if m_b:
        n = _fmt_num_token(m_b.group(1))
        return f"{n}B", f"{n}B ({n} Miliar)"
    m_mil = _QUOTA_MILLION_RE.match(base)
    if m_mil:
        n = _fmt_num_token(m_mil.group(1))
        return f"{n}M", f"{n}M ({n} Juta)"
    return val, val


def parse_quota_report(report: str) -> dict:
    """Parse structured KEY: VALUE quota report with prose fallback (v9.4.0)."""
    fields: dict[str, str] = {}
    for line in (report or "").splitlines():
        cleaned = re.sub(r"^\s*[-*•]\s*", "", line)
        if ":" in cleaned:
            key, _, val = cleaned.partition(":")
            fields[key.strip().strip("*` ").upper()] = val.strip()

    def pct(key: str) -> float | None:
        raw = fields.get(key, "").replace("%", "").strip().strip("*` ")
        try:
            return max(0.0, min(100.0, float(raw.replace(",", "."))))
        except ValueError:
            return None

    add_short, add_label = _normalize_additional_left(fields.get("ADDITIONAL_LEFT", ""))
    parsed: dict[str, Any] = {
        "plan": _normalize_plan(fields.get("PLAN", "")),
        "weekly_used_pct": pct("WEEKLY_USED_PCT"),
        "weekly_reset": _clean_quota_val(fields.get("WEEKLY_RESET", "")),
        "additional_used_pct": pct("ADDITIONAL_USED_PCT"),
        "additional_left": add_short,
        "additional_left_label": add_label,
        "additional_left_short": add_short,
        "additional_expiry": _clean_quota_val(fields.get("ADDITIONAL_EXPIRY", "")),
    }
    if parsed["weekly_used_pct"] is None and not parsed["additional_left"]:
        for k, v in _extract_prose_quota_fields(report).items():
            if not parsed.get(k) and v is not None:
                parsed[k] = v
    return parsed


BUILTIN_SKILLS = [
    ("Coding", "coding", "Software Engineer",
     "Fokus coding: baca kode dulu, solusi terkecil lengkap, tes sebelum lapor, bukti file dan hasil tes."),
    ("Video Editing", "video", "Video Editor",
     "Fokus editing video pendek: hook 0-2 detik, retensi, payoff, caption dan cover yang terbaca di HP."),
    ("Desain Grafis", "desain", "Graphic Designer",
     "Fokus desain: satu pesan, hierarki jelas, wireframe dulu, uji tampilan kecil sebelum kirim."),
    ("Marketing", "marketing", "Marketer",
     "Fokus marketing berbasis data: audiens, penawaran, kanal, metrik yang membuktikan hasil."),
    ("Research", "research", "Researcher",
     "Fokus riset: sumber primer dulu, pisahkan fakta/inferensi/belum diketahui, cantumkan bukti."),
    ("Mandor", "manajemen", "AI Mandor",
     "Kamu mandor: pecah pekerjaan, bagi ke karyawan sesuai keahlian, pantau progres, laporkan hasil dan blocker apa adanya."),
]


def seed_skill_templates(conn: sqlite3.Connection) -> None:
    for name, cat, role, prompt in BUILTIN_SKILLS:
        conn.execute(
            "INSERT OR IGNORE INTO skill_templates (name, category, desk_role, role_prompt, created_at)"
            " VALUES (?, ?, ?, ?, ?)", (name, cat, role, prompt, now_iso()))


def list_skill_templates(conn: sqlite3.Connection) -> list[dict]:
    seed_skill_templates(conn)
    return [dict(r) for r in conn.execute(
        "SELECT * FROM skill_templates ORDER BY category, name").fetchall()]


def create_skill_template(conn: sqlite3.Connection, name: str, category: str,
                          desk_role: str, role_prompt: str) -> dict:
    cur = conn.execute(
        "INSERT INTO skill_templates (name, category, desk_role, role_prompt, created_at)"
        " VALUES (?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET category=excluded.category,"
        " desk_role=excluded.desk_role, role_prompt=excluded.role_prompt",
        (name.strip()[:64], category.strip()[:32] or "umum",
         desk_role.strip()[:48] or "Agen Muse", role_prompt.strip()[:3000], now_iso()))
    row = conn.execute("SELECT * FROM skill_templates WHERE name = ?",
                       (name.strip()[:64],)).fetchone()
    return dict(row) if row else {"id": int(cur.lastrowid or 0)}


def get_skill_template(conn: sqlite3.Connection, template_id: int) -> dict | None:
    seed_skill_templates(conn)
    row = conn.execute("SELECT * FROM skill_templates WHERE id = ?", (template_id,)).fetchone()
    return dict(row) if row else None


def update_skill_template(
    conn: sqlite3.Connection,
    template_id: int,
    *,
    name: str,
    category: str,
    desk_role: str,
    role_prompt: str,
) -> dict | None:
    cur = conn.execute(
        "UPDATE skill_templates SET name = ?, category = ?, desk_role = ?, role_prompt = ? WHERE id = ?",
        (name.strip()[:64], category.strip()[:32] or "umum", desk_role.strip()[:48] or "Agen Muse", role_prompt.strip()[:3000], template_id),
    )
    if cur.rowcount == 0:
        return None
    row = conn.execute("SELECT * FROM skill_templates WHERE id = ?", (template_id,)).fetchone()
    return dict(row) if row else None


def delete_skill_template(conn: sqlite3.Connection, template_id: int) -> bool:
    return conn.execute("DELETE FROM skill_templates WHERE id = ?", (template_id,)).rowcount > 0


def sync_account_name(conn: sqlite3.Connection, account_id: str, native_name: str) -> tuple[bool, str]:
    """Sync account name from muse.ai, resolving UNIQUE collisions and updating its direct room."""
    clean = " ".join((native_name or "").split())[:48]
    if not clean:
        return False, ""
    row = conn.execute("SELECT name FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not row:
        return False, ""
    old_name = str(row["name"])
    taken = {
        str(r["name"]).lower()
        for r in conn.execute("SELECT name FROM accounts WHERE id != ?", (account_id,)).fetchall()
    }
    candidate = clean
    idx = 2
    while candidate.lower() in taken:
        suffix = f" ({idx})"
        candidate = f"{clean[:48 - len(suffix)]}{suffix}"
        idx += 1
    if candidate == old_name:
        return False, old_name
    now = now_iso()
    conn.execute("UPDATE accounts SET name = ?, updated_at = ? WHERE id = ?", (candidate, now, account_id))
    direct = conn.execute(
        "SELECT r.id, r.name FROM rooms r JOIN room_members rm ON rm.room_id = r.id "
        "WHERE r.kind = 'direct' AND rm.account_id = ? LIMIT 1",
        (account_id,),
    ).fetchone()
    if direct and str(direct["name"]).strip() == old_name.strip():
        conn.execute("UPDATE rooms SET name = ?, updated_at = ? WHERE id = ?", (candidate, now, direct["id"]))
    return True, candidate


def set_avatar(conn: sqlite3.Connection, account_id: str, style: str) -> bool:
    if style not in AVATAR_STYLES:
        return False
    return conn.execute("UPDATE accounts SET avatar_style = ?, updated_at = ? WHERE id = ?",
                        (style, now_iso(), account_id)).rowcount > 0


def set_account_auto_allow(conn: sqlite3.Connection, account_id: str, on: bool) -> bool:
    return conn.execute("UPDATE accounts SET auto_allow = ?, updated_at = ? WHERE id = ?",
                        (1 if on else 0, now_iso(), account_id)).rowcount > 0


def set_avatar_image(conn: sqlite3.Connection, account_id: str, data_url: str) -> bool:
    return conn.execute("UPDATE accounts SET avatar_image = ?, updated_at = ? WHERE id = ?",
                        (data_url, now_iso(), account_id)).rowcount > 0


def set_avatar_videos(conn: sqlite3.Connection, account_id: str, videos: dict[str, str]) -> bool:
    return conn.execute(
        "UPDATE accounts SET avatar_videos_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(videos or {}, ensure_ascii=False), now_iso(), account_id),
    ).rowcount > 0


def set_invite_redeemed(conn: sqlite3.Connection, account_id: str, redeemed: bool) -> bool:
    return conn.execute(
        "UPDATE accounts SET has_redeemed_invite = ?, updated_at = ? WHERE id = ?",
        (1 if redeemed else 0, now_iso(), account_id),
    ).rowcount > 0


def set_account_referral(
    conn: sqlite3.Connection,
    account_id: str,
    *,
    code: str = "",
    uses_left: int | None = None,
    reward: str = "",
    has_redeemed: bool | None = None,
) -> dict | None:
    """Persist validated referral/invite metadata for an account (empty code clears)."""
    clean_code = (code or "").strip()[:32]
    payload = {
        "code": clean_code,
        "uses_left": int(uses_left) if (clean_code and uses_left is not None) else None,
        "reward": (reward or "").strip()[:200] if clean_code else "",
        "updated_at": now_iso() if clean_code else "",
    }
    if has_redeemed is not None:
        payload["has_redeemed_invite"] = 1 if has_redeemed else 0
        conn.execute("UPDATE accounts SET has_redeemed_invite = ? WHERE id = ?", (payload["has_redeemed_invite"], account_id))
    cur = conn.execute(
        "UPDATE accounts SET referral_code = ?, referral_uses_left = ?, referral_reward = ?, "
        "referral_updated_at = ?, updated_at = ? WHERE id = ?",
        (payload["code"], payload["uses_left"], payload["reward"], payload["updated_at"], now_iso(), account_id),
    )
    return payload if cur.rowcount > 0 else None


def _extract_kv_fields(report: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in (report or "").splitlines():
        if ":" in line:
            key, _, val = line.partition(":")
            fields[key.strip().strip("*` ").upper()] = val.strip().strip("*` ")
    return fields


def _parse_uses_left(raw: str) -> int | None:
    if not raw or raw == "-":
        return None
    try:
        return max(0, int(float(raw)))
    except ValueError:
        return None


def parse_referral_report(report: str) -> dict | None:
    """Parse structured CODE/REFERRAL/USES_LEFT/REWARD lines from an agent reply."""
    from app.muse_client import _valid_referral_code
    fields = _extract_kv_fields(report)
    raw_code = next((fields[k] for k in ("CODE", "REFERRAL", "INVITE_CODE", "REFERRAL_CODE") if fields.get(k)), "")
    if not raw_code or raw_code == "-":
        return None
    valid = _valid_referral_code("invite_code", raw_code)
    if not valid:
        return None
    raw_reward = fields.get("REWARD", "")
    return {
        "code": valid,
        "uses_left": _parse_uses_left(fields.get("USES_LEFT", "")),
        "reward": "" if raw_reward == "-" else raw_reward,
    }


def set_org_role(conn: sqlite3.Connection, account_id: str, org_role: str) -> bool:
    role = org_role if org_role in ("mandor", "karyawan") else "karyawan"
    return conn.execute("UPDATE accounts SET org_role = ?, updated_at = ? WHERE id = ?",
                        (role, now_iso(), account_id)).rowcount > 0


def apply_skill_template(conn: sqlite3.Connection, account_id: str, template: dict) -> bool:
    return conn.execute(
        "UPDATE accounts SET desk_role = ?, role_prompt = ?, updated_at = ? WHERE id = ?",
        (template["desk_role"][:48], template["role_prompt"][:3000], now_iso(), account_id),
    ).rowcount > 0


def update_account_role(
    conn: sqlite3.Connection,
    account_id: str,
    *,
    desk_role: str,
    role_prompt: str,
    org_role: str | None = None,
) -> bool:
    """Update role metadata without touching encrypted cookies or proxy secrets."""
    clean_desk = (desk_role or "Agen Muse").strip()[:48] or "Agen Muse"
    clean_prompt = (role_prompt or "").strip()[:3000]
    if org_role is not None:
        role = org_role if org_role in ("mandor", "karyawan") else "karyawan"
        return conn.execute(
            "UPDATE accounts SET desk_role = ?, role_prompt = ?, org_role = ?, updated_at = ? WHERE id = ?",
            (clean_desk, clean_prompt, role, now_iso(), account_id),
        ).rowcount > 0
    return conn.execute(
        "UPDATE accounts SET desk_role = ?, role_prompt = ?, updated_at = ? WHERE id = ?",
        (clean_desk, clean_prompt, now_iso(), account_id),
    ).rowcount > 0


def reset_account_role(
    conn: sqlite3.Connection,
    account_id: str,
    *,
    clear_room_overrides: bool = True,
    reset_org_role: bool = False,
) -> bool:
    """Restore an account's role to Default (or Gemini advisor/reviewer default) and clear room overrides."""
    row = conn.execute("SELECT kind, agent_duty FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if not row:
        return False
    desk_default, prompt_default = "Agen Muse", ""
    if (row["kind"] or "muse") == "gemini":
        from app.gemini_client import gemini_duty_meta
        meta = gemini_duty_meta(str(row["agent_duty"] or "advisor_reviewer"))
        desk_default, prompt_default = meta["desk_role"], meta["role_prompt"]
    if reset_org_role:
        cur = conn.execute(
            "UPDATE accounts SET desk_role = ?, role_prompt = ?, org_role = 'karyawan', updated_at = ? WHERE id = ?",
            (desk_default, prompt_default, now_iso(), account_id),
        )
    else:
        cur = conn.execute(
            "UPDATE accounts SET desk_role = ?, role_prompt = ?, updated_at = ? WHERE id = ?",
            (desk_default, prompt_default, now_iso(), account_id),
        )
    if cur.rowcount <= 0:
        return False
    if clear_room_overrides:
        conn.execute(
            "UPDATE room_members SET room_role = '', room_role_prompt = '' WHERE account_id = ?",
            (account_id,),
        )
    return True


def dashboard_summary(conn: sqlite3.Connection) -> dict:
    accounts = list_accounts(conn)
    tasks = [dict(r) for r in conn.execute(
        "SELECT status, COUNT(*) AS n FROM workspace_tasks GROUP BY status").fetchall()]
    decisions = [dict(r) for r in conn.execute(
        "SELECT status, COUNT(*) AS n FROM room_decisions GROUP BY status").fetchall()]
    rooms = int(conn.execute("SELECT COUNT(*) FROM rooms").fetchone()[0])
    return {
        "accounts": [{"id": a["id"], "name": a["name"], "org_role": a.get("org_role") or "karyawan",
                      "desk_role": a.get("desk_role"), "status": a.get("status"),
                      "error": a.get("last_error") or "", "proxy": bool(a.get("proxy_url"))}
                     for a in accounts],
        "mandor": sum(1 for a in accounts if (a.get("org_role") or "") == "mandor"),
        "karyawan": sum(1 for a in accounts if (a.get("org_role") or "karyawan") != "mandor"),
        "rooms": rooms,
        "tasks": {t["status"]: t["n"] for t in tasks},
        "decisions": {d["status"]: d["n"] for d in decisions},
        "usage": usage_summary(conn),
        "pool": pool_summary(conn),
    }


def pool_summary(conn):
    health = account_health(conn)
    awake = [h for h in health if h.get("enabled", 1)]
    ready = [h for h in awake if h["status"] != "error" and not h["cooldown"]
             and h["quota_alert"] != "habis"]
    abnormal = [h for h in awake if h["status"] == "error" or h["needs_login"]]
    best = max(awake, key=lambda h: -(h["weekly_used_pct"] or 0), default=None)
    return {"total": len(health), "awake": len(awake),
            "sleeping": len(health) - len(awake),
            "ready": len(ready), "abnormal": len(abnormal),
            "cooldown": sum(1 for h in awake if h["cooldown"]),
            "highest_quota": ({"name": best["name"], "weekly_used_pct": best["weekly_used_pct"]}
                              if best else None),
            "avg_latency_ms": (round(sum(h["latency_ms"] for h in awake if h["latency_ms"])
                                     / max(1, sum(1 for h in awake if h["latency_ms"])))
                               if any(h["latency_ms"] for h in awake) else 0)}


def set_latency(conn, account_id, latency_ms):
    conn.execute("UPDATE accounts SET latency_ms=? WHERE id=?",
                 (max(0, int(latency_ms)), account_id))


def morning_report(conn, since_iso=""):
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM workspace_tasks WHERE code!='' AND (?='' OR updated_at>=?)"
        " ORDER BY updated_at DESC LIMIT 50", (since_iso, since_iso)).fetchall()]
    return {"tasks": rows,
            "done": sum(1 for t in rows if t["status"] == "done"),
            "review": sum(1 for t in rows if t["status"] == "review"),
            "running": sum(1 for t in rows if t["status"] == "running"),
            "stuck": sum(1 for t in rows if t["status"] == "stuck")}


# --- Paket C/D/E -----------------------------------------------------------

def create_delegation(conn, room_id, title, assignee_id, expected_output="", delegated_by=""):
    task = create_task(conn, room_id, title, assignee_id)
    code = f"T-{task['id']:04d}"
    conn.execute(
        "UPDATE workspace_tasks SET code=?, expected_output=?, delegated_by=?, status='running',"
        " updated_at=? WHERE id=?",
        (code, expected_output[:1000], delegated_by[:64], now_iso(), task["id"]))
    return get_task(conn, task["id"]) or {}


def attach_delegation_result(conn, assignee_id, result_text):
    row = conn.execute(
        "SELECT * FROM workspace_tasks WHERE assignee_id=? AND status='running' AND code!=''"
        " ORDER BY id DESC LIMIT 1", (assignee_id,)).fetchone()
    if not row:
        return None
    conn.execute(
        "UPDATE workspace_tasks SET status='review', result_full=?, result_snippet=?, updated_at=?"
        " WHERE id=?", (result_text[:8000], result_text[:500], now_iso(), row["id"]))
    return get_task(conn, row["id"])


def evaluate_delegation(conn, task_id, verdict, note=""):
    task = get_task(conn, task_id)
    if not task or task.get("status") != "review":
        return None
    if verdict == "accept":
        conn.execute("UPDATE workspace_tasks SET status='done', updated_at=? WHERE id=?",
                     (now_iso(), task_id))
    elif verdict == "rework":
        if int(task.get("rework_count") or 0) >= 2:
            conn.execute("UPDATE workspace_tasks SET status='stuck', updated_at=? WHERE id=?",
                         (now_iso(), task_id))
        else:
            conn.execute(
                "UPDATE workspace_tasks SET status='running', rework_count=rework_count+1,"
                " updated_at=? WHERE id=?", (now_iso(), task_id))
    elif verdict == "reject":
        conn.execute("UPDATE workspace_tasks SET status='rejected', updated_at=? WHERE id=?",
                     (now_iso(), task_id))
    else:
        return None
    return get_task(conn, task_id)


def upsert_employee_profile(conn, account_id, handle, identity="", soul="", memory="", skills=""):
    conn.execute(
        "INSERT INTO employee_profiles (account_id, handle, identity, soul, memory, skills, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(account_id) DO UPDATE SET handle=excluded.handle,"
        " identity=excluded.identity, soul=excluded.soul, memory=excluded.memory,"
        " skills=excluded.skills, updated_at=excluded.updated_at",
        (account_id, handle.strip().lstrip("@")[:48], identity[:4000], soul[:4000],
         memory[:8000], skills[:4000], now_iso()))
    return get_employee_profile(conn, account_id)


def get_employee_profile(conn, account_id):
    row = conn.execute("SELECT * FROM employee_profiles WHERE account_id=?", (account_id,)).fetchone()
    return dict(row) if row else None


def list_employee_profiles(conn):
    return [dict(r) for r in conn.execute(
        "SELECT p.*, a.name AS account_name, a.org_role, a.desk_role, a.status"
        " FROM employee_profiles p JOIN accounts a ON a.id=p.account_id ORDER BY p.handle").fetchall()]


def switch_employee_account(conn, from_account_id, to_account_id):
    """Move the persistent employee profile to another account; tasks/history stay."""
    profile = get_employee_profile(conn, from_account_id)
    if not profile or not get_account(conn, to_account_id):
        return None
    conn.execute("DELETE FROM employee_profiles WHERE account_id=?", (to_account_id,))
    conn.execute("UPDATE employee_profiles SET account_id=?, updated_at=? WHERE account_id=?",
                 (to_account_id, now_iso(), from_account_id))
    return get_employee_profile(conn, to_account_id)


def create_api_key(conn, name, tier):
    import hashlib
    import secrets as _secrets
    raw = "msk_" + _secrets.token_urlsafe(24)
    tier = tier if tier in ("read", "generate", "staff") else "read"
    conn.execute("INSERT INTO api_keys (name, key_hash, tier, created_at) VALUES (?, ?, ?, ?)",
                 (name.strip()[:64], hashlib.sha256(raw.encode()).hexdigest(), tier, now_iso()))
    return {"name": name, "tier": tier, "key": raw}


def verify_api_key(conn, raw, min_tier="read"):
    import hashlib
    order = {"read": 1, "generate": 2, "staff": 3}
    row = conn.execute("SELECT * FROM api_keys WHERE key_hash=?",
                       (hashlib.sha256((raw or "").encode()).hexdigest(),)).fetchone()
    if not row or order.get(row["tier"], 0) < order.get(min_tier, 1):
        return None
    conn.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (now_iso(), row["id"]))
    return dict(row)


def record_approval(conn, account_id, host, path, summary, decision):
    conn.execute(
        "INSERT INTO approval_records (account_id, host, path, summary, decision, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (account_id[:64], host[:200], path[:300], summary[:500], decision[:32], now_iso()))


def list_approvals(conn, limit=50):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM approval_records ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]




def note_account_result(conn, account_id, ok, category=""):
    """Circuit breaker: 3 busy/network failures -> 10 minute cooldown."""
    import datetime as _dt
    acct = get_account(conn, account_id)
    if not acct:
        return
    if ok:
        conn.execute("UPDATE accounts SET fail_count=0, cooldown_until='' WHERE id=?", (account_id,))
        return
    if category not in ("busy", "network"):
        return
    fails = int(acct.get("fail_count") or 0) + 1
    cooldown = ""
    if fails >= 3:
        cooldown = (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(minutes=10)).isoformat()
        fails = 0
    conn.execute("UPDATE accounts SET fail_count=?, cooldown_until=? WHERE id=?",
                 (fails, cooldown, account_id))


def account_health(conn):
    import datetime as _dt
    now = _dt.datetime.now(_dt.timezone.utc).isoformat()
    proxies: dict[str, int] = {}
    accounts = list_accounts(conn)
    for a in accounts:
        if a.get("proxy_url"):
            proxies[a["proxy_url"]] = proxies.get(a["proxy_url"], 0) + 1
    out = []
    usage = {u["account_id"]: u for u in usage_summary(conn)}
    for a in accounts:
        quota = (usage.get(a["id"]) or {}).get("quota") or {}
        weekly = quota.get("weekly_used_pct")
        score = 100
        if a.get("status") == "error":
            score -= 40
        if weekly is not None and weekly >= 100:
            score -= 30
        elif weekly is not None and weekly >= 80:
            score -= 15
        shared_proxy = bool(a.get("proxy_url")) and proxies.get(a["proxy_url"], 0) > 1
        if shared_proxy:
            score -= 10
        out.append({**{k: a.get(k) for k in ("id", "name", "org_role", "desk_role", "status")},
                    "kind": a.get("kind") or "muse",
                    "enabled": int(a.get("enabled", 1)),
                    "health_score": max(0, score), "weekly_used_pct": weekly,
                    "quota_alert": ("habis" if weekly is not None and weekly >= 100
                                    else "peringatan" if weekly is not None and weekly >= 80 else ""),
                    "shared_proxy": shared_proxy,
                    "cooldown": bool(a.get("cooldown_until")) and a["cooldown_until"] > now,
                    "needs_login": "auth" in (a.get("last_error") or ""),
                    "latency_ms": a.get("latency_ms") or 0})
    return out


def best_karyawan(conn, exclude_id=""):
    """Smart Switch: karyawan VM muse.ai aktif (tidak tidur), sehat, tidak cooldown, sisa kuota terbesar."""
    candidates = [h for h in account_health(conn)
                  if h.get("enabled", 1) and (h.get("kind") or "muse") == "muse"
                  and h["org_role"] != "mandor" and h["id"] != exclude_id
                  and not h["cooldown"] and h["quota_alert"] != "habis"]
    if not candidates:
        return None
    return max(candidates, key=lambda h: (h["health_score"],
                                          -(h["weekly_used_pct"] or 0)))


def add_proxy(conn, proxy_id, label, region, encrypted_url):
    conn.execute(
        "INSERT INTO proxy_pool (id, label, region, encrypted_url, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (proxy_id, label, region or "US", encrypted_url, now_iso()))
    return proxy_id


def list_proxies(conn):
    return [dict(r) for r in conn.execute(
        "SELECT id, label, region, assigned_account_id, last_ip, last_country,"
        " last_latency_ms, last_status, last_checked_at, created_at"
        " FROM proxy_pool ORDER BY created_at").fetchall()]


def set_proxy_health(conn, proxy_id, *, ip="", country="", latency_ms=0, status=""):
    conn.execute(
        "UPDATE proxy_pool SET last_ip=?, last_country=?, last_latency_ms=?, last_status=?, last_checked_at=?"
        " WHERE id=?",
        (ip[:64], country[:16], max(0, int(latency_ms)), status[:24], now_iso(), proxy_id),
    )


def set_account_exit_ip(conn, account_id, *, ip="", country=""):
    conn.execute(
        "UPDATE accounts SET last_exit_ip=?, last_exit_country=?, updated_at=? WHERE id=?",
        (ip[:64], country[:16], now_iso(), account_id),
    )


def get_proxy(conn, proxy_id):
    row = conn.execute("SELECT * FROM proxy_pool WHERE id=?", (proxy_id,)).fetchone()
    return dict(row) if row else None


def delete_proxy(conn, proxy_id):
    conn.execute("DELETE FROM circuit_breakers WHERE scope = 'proxy' AND target_id = ?", (proxy_id,))
    cur = conn.execute("DELETE FROM proxy_pool WHERE id=?", (proxy_id,))
    return cur.rowcount > 0


def assign_proxy(conn, proxy_id, account_id, proxy_url, *, encrypted_proxy: bytes | None = None):
    """1 akun 1 IP: proxy hanya untuk satu akun, akun hanya satu proxy pool."""
    conn.execute("UPDATE proxy_pool SET assigned_account_id=''"
                 " WHERE assigned_account_id=?", (account_id,))
    conn.execute("UPDATE proxy_pool SET assigned_account_id=? WHERE id=?",
                 (account_id, proxy_id))
    display_url = mask_proxy_url(proxy_url) if encrypted_proxy is not None else proxy_url
    conn.execute(
        "UPDATE accounts SET proxy_url=?, encrypted_proxy=?, updated_at=? WHERE id=?",
        (display_url[:300], encrypted_proxy, now_iso(), account_id),
    )


def free_proxy(conn):
    row = conn.execute(
        "SELECT * FROM proxy_pool WHERE assigned_account_id=''"
        " ORDER BY created_at LIMIT 1").fetchone()
    return dict(row) if row else None


def list_wg_tunnels(conn, *, include_secret: bool = False):
    cols = "*" if include_secret else "id, label, region, local_port, proxy_id, endpoint, created_at"
    return [dict(r) for r in conn.execute(f"SELECT {cols} FROM wg_tunnels ORDER BY local_port").fetchall()]  # noqa: S608


def get_wg_tunnel(conn, tunnel_id):
    row = conn.execute("SELECT * FROM wg_tunnels WHERE id=?", (tunnel_id,)).fetchone()
    return dict(row) if row else None


def next_free_wg_port(conn, start: int = 10810, end: int = 10899) -> int:
    used = {int(r[0]) for r in conn.execute("SELECT local_port FROM wg_tunnels").fetchall()}
    for port in range(start, end + 1):
        if port not in used:
            return port
    raise RuntimeError("Slot port lokal WireGuard (10810-10899) penuh.")


def add_wg_tunnel(conn, tunnel_id, label, region, local_port, proxy_id, endpoint, encrypted_conf):
    conn.execute(
        "INSERT INTO wg_tunnels (id, label, region, local_port, proxy_id, endpoint, encrypted_conf, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (tunnel_id, label[:80], (region or "US")[:16], int(local_port), proxy_id, endpoint[:120], encrypted_conf, now_iso()),
    )
    return tunnel_id


def delete_wg_tunnel(conn, tunnel_id):
    row = get_wg_tunnel(conn, tunnel_id)
    if not row:
        return None
    conn.execute("DELETE FROM wg_tunnels WHERE id=?", (tunnel_id,))
    return row
