"""Persistent 3-state circuit breaker, proxy auto-failover scoring, and Best-Quota handoff ranking (v8.8)."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from app import db

AUTH_HINTS = ("auth", "cookie", "401", "unauthorized", "hatch_sess", "sesi muse tidak valid", "login ulang")
QUOTA_HINTS = ("quota", "kuota", "habis", "402", "exhausted", "weekly limit", "batas mingguan")
RATE_HINTS = ("429", "rate limit", "too many requests", "retry-after")
PROXY_HINTS = (
    "curl:", "proxy", "tls", "ssl", "certificate", "connection was reset",
    "recv failure", "timed out", "timeout", "unreachable", "socks", "502", "504",
)
INTERNAL_MARKERS = ("[MAJELIS-QUOTA]", "[MAJELIS-REFERRAL]", "[MAJELIS-AVATAR]")
_TOKEN_NUM_RE = re.compile(r"([\d]+(?:[.,]\d+)?)\s*([bm])", re.I)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create persistent circuit breaker table idempotently."""
    conn.execute(
        """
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
        )
        """
    )


def classify_failure_domain(error_text: str) -> str:
    low = (error_text or "").lower()
    if any(k in low for k in AUTH_HINTS):
        return "auth_expired"
    if any(k in low for k in QUOTA_HINTS):
        return "quota_empty"
    if any(k in low for k in RATE_HINTS):
        return "rate_limit"
    if any(k in low for k in PROXY_HINTS):
        return "proxy_net"
    return "transient"


def strike_threshold(domain: str) -> int:
    """Auth, quota, and 429 trip immediately; transient/proxy errors require 2 strikes to stop flapping."""
    return 1 if domain in ("auth_expired", "quota_empty", "rate_limit") else 2


def compute_cooldown_seconds(domain: str, fail_streak: int, retry_after: float = 0.0) -> int:
    if domain in ("auth_expired", "quota_empty"):
        return 1800
    if domain == "rate_limit":
        base = min(900, 120 * (2 ** max(0, fail_streak - 1)))
        return int(max(retry_after or 0, base))
    return int(min(900, 60 * (2 ** max(0, fail_streak - 2))))


def _effective_row(row: sqlite3.Row | None, now: datetime) -> dict[str, Any]:
    if not row:
        return {
            "state": "closed",
            "fail_streak": 0,
            "last_domain": "",
            "open_until": "",
            "last_error": "",
            "updated_at": "",
            "remaining_seconds": 0,
        }
    d = dict(row)
    state = d.get("state") or "closed"
    remaining = 0
    if state == "open":
        until = _parse_iso(d.get("open_until") or "")
        if until is None or now >= until:
            state = "half_open"
        else:
            remaining = max(0, int((until - now).total_seconds()))
    d["state"] = state
    d["remaining_seconds"] = remaining
    return d


def get_breaker(conn: sqlite3.Connection, scope: str, target_id: str) -> dict[str, Any]:
    ensure_schema(conn)
    row = conn.execute(
        "SELECT * FROM circuit_breakers WHERE scope = ? AND target_id = ?",
        (scope, target_id),
    ).fetchone()
    eff = _effective_row(row, _now_utc())
    eff["scope"] = scope
    eff["target_id"] = target_id
    return eff


def list_breakers(conn: sqlite3.Connection, scope: str | None = None) -> list[dict[str, Any]]:
    ensure_schema(conn)
    now = _now_utc()
    if scope:
        rows = conn.execute(
            "SELECT * FROM circuit_breakers WHERE scope = ? ORDER BY target_id", (scope,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM circuit_breakers ORDER BY scope, target_id").fetchall()
    return [_effective_row(r, now) for r in rows]


def record_success(conn: sqlite3.Connection, scope: str, target_id: str) -> dict[str, Any]:
    ensure_schema(conn)
    now = db.now_iso()
    conn.execute(
        """
        INSERT INTO circuit_breakers (scope, target_id, state, fail_streak, last_domain, open_until, last_error, updated_at)
        VALUES (?, ?, 'closed', 0, '', '', '', ?)
        ON CONFLICT(scope, target_id) DO UPDATE SET
            state = 'closed', fail_streak = 0, last_domain = '', open_until = '', last_error = '', updated_at = excluded.updated_at
        """,
        (scope, target_id, now),
    )
    return get_breaker(conn, scope, target_id)


def record_failure(
    conn: sqlite3.Connection,
    scope: str,
    target_id: str,
    error_text: str,
    *,
    domain: str | None = None,
    retry_after: float = 0.0,
) -> dict[str, Any]:
    ensure_schema(conn)
    cur = get_breaker(conn, scope, target_id)
    dom = domain or classify_failure_domain(error_text)
    streak = int(cur.get("fail_streak") or 0) + 1
    threshold = strike_threshold(dom)
    now_dt = _now_utc()
    if streak >= threshold or cur.get("state") == "half_open":
        cd = compute_cooldown_seconds(dom, streak, retry_after=retry_after)
        new_state = "open"
        open_until = (now_dt + timedelta(seconds=cd)).isoformat()
    else:
        new_state = "closed"
        open_until = ""
    conn.execute(
        """
        INSERT INTO circuit_breakers (scope, target_id, state, fail_streak, last_domain, open_until, last_error, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(scope, target_id) DO UPDATE SET
            state = excluded.state, fail_streak = excluded.fail_streak,
            last_domain = excluded.last_domain, open_until = excluded.open_until,
            last_error = excluded.last_error, updated_at = excluded.updated_at
        """,
        (scope, target_id, new_state, streak, dom, open_until, (error_text or "")[:240], now_dt.isoformat()),
    )
    return get_breaker(conn, scope, target_id)


def find_account_pool_proxy(conn: sqlite3.Connection, account_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, label, region, assigned_account_id, last_ip, last_country, last_latency_ms, last_status "
        "FROM proxy_pool WHERE assigned_account_id = ? LIMIT 1",
        (account_id,),
    ).fetchone()
    return dict(row) if row else None


def score_proxy(
    proxy_row: dict[str, Any],
    breaker: dict[str, Any],
    assigned_count: int,
    preferred_region: str = "",
) -> float:
    if proxy_row.get("last_status") != "ok":
        return -999.0
    if breaker.get("state") == "open":
        return -500.0
    if assigned_count >= 2:
        return -300.0
    score = 100.0
    if preferred_region and (proxy_row.get("region") or "").upper() == preferred_region.upper():
        score += 25.0
    score += 20.0 if assigned_count == 0 else -10.0
    latency = float(proxy_row.get("last_latency_ms") or 0)
    score -= min(40.0, latency / 250.0) if latency > 0 else 5.0
    score -= 20.0 * int(breaker.get("fail_streak") or 0)
    return round(score, 2)


def rank_standby_proxies(
    conn: sqlite3.Connection,
    *,
    exclude_proxy_id: str = "",
    preferred_region: str = "",
) -> list[dict[str, Any]]:
    """Return all eligible standby proxies (score >= 0) sorted best-first."""
    ensure_schema(conn)
    proxies = db.list_proxies(conn)
    if not proxies:
        return []
    breakers = {b["target_id"]: b for b in list_breakers(conn, scope="proxy")}
    ip_counts: dict[str, int] = {}
    for p in proxies:
        if p.get("assigned_account_id") and p.get("last_ip"):
            ip_counts[p["last_ip"]] = ip_counts.get(p["last_ip"], 0) + 1
    ranked: list[dict[str, Any]] = []
    for p in proxies:
        if p["id"] == exclude_proxy_id or p.get("assigned_account_id"):
            continue
        used_on_ip = ip_counts.get(p.get("last_ip") or "", 0)
        sc = score_proxy(p, breakers.get(p["id"], {"state": "closed", "fail_streak": 0}), used_on_ip, preferred_region)
        if sc >= 0:
            ranked.append({**p, "score": sc})
    ranked.sort(key=lambda item: item["score"], reverse=True)
    return ranked


def pick_best_standby_proxy(
    conn: sqlite3.Connection,
    *,
    exclude_proxy_id: str = "",
    preferred_region: str = "",
) -> dict[str, Any] | None:
    ranked = rank_standby_proxies(conn, exclude_proxy_id=exclude_proxy_id, preferred_region=preferred_region)
    return ranked[0] if ranked else None


def _extra_token_bonus(add_left: str | None) -> tuple[float, str]:
    if not add_left:
        return 0.0, ""
    m = _TOKEN_NUM_RE.search(add_left)
    if not m:
        return 5.0, f"Ekstra {add_left}"
    unit = m.group(2).upper()
    bonus = 30.0 if unit == "B" else 10.0
    return bonus, f"Token +{add_left}"


def _score_candidate(
    acct: dict[str, Any],
    usage: dict[str, Any],
    breaker: dict[str, Any],
) -> dict[str, Any]:
    quota = usage.get("quota") or {}
    weekly_used = quota.get("weekly_used_pct")
    weekly_left = (100.0 - float(weekly_used)) if weekly_used is not None else 60.0
    extra_bonus, extra_tag = _extra_token_bonus(quota.get("additional_left"))
    latency = int(acct.get("latency_ms") or 0)
    b_state = breaker.get("state") or "closed"
    last_domain = breaker.get("last_domain") or ""

    score = weekly_left + extra_bonus
    tags: list[str] = []
    if weekly_used is not None:
        tags.append(f"Sisa {max(0, int(round(weekly_left)))}%/mgg")
    else:
        tags.append("Kuota belum dicek")
    if extra_tag:
        tags.append(extra_tag)

    blocked = False
    if b_state == "open" or last_domain in ("auth_expired", "quota_empty"):
        score -= 500.0
        blocked = True
        tags.append(f"Cooldown ({last_domain or 'open'})")
    elif weekly_used is not None and weekly_used >= 100:
        score -= 500.0
        blocked = True
        tags.append("Kuota habis")
    elif b_state == "half_open":
        score += 40.0
        tags.append("Siap uji ulang")
    else:
        score += 120.0

    if latency > 0:
        score -= min(40.0, latency / 250.0)
        tags.append(f"{latency} ms")

    if acct.get("status") == "online":
        score += 20.0

    return {
        "id": acct["id"],
        "name": acct["name"],
        "desk_role": acct.get("desk_role") or "Agen Muse",
        "org_role": acct.get("org_role") or "karyawan",
        "status": acct.get("status") or "idle",
        "breaker_state": b_state,
        "weekly_used_pct": weekly_used,
        "additional_left": quota.get("additional_left") or "",
        "latency_ms": latency,
        "score": round(score, 1),
        "eligible": not blocked,
        "reason_tags": tags,
    }


def rank_handoff_candidates(conn: sqlite3.Connection, source_account_id: str) -> list[dict[str, Any]]:
    ensure_schema(conn)
    accounts = [a for a in db.list_accounts(conn) if a.get("enabled", 1) and a["id"] != source_account_id]
    usage_map = {u["account_id"]: u for u in db.usage_summary(conn)}
    breakers = {b["target_id"]: b for b in list_breakers(conn, scope="account")}
    ranked = [
        _score_candidate(a, usage_map.get(a["id"], {}), breakers.get(a["id"], {"state": "closed"}))
        for a in accounts
    ]
    ranked.sort(key=lambda x: (not x["eligible"], -x["score"], x["name"]))
    return ranked


def _pooled_sort_key(item: dict[str, Any], strategy: str, in_flight: dict[str, int]) -> tuple:
    lat = item["latency_ms"] if item["latency_ms"] > 0 else 999_999
    busy = int(in_flight.get(item["id"], 0))
    if strategy == "lowest-latency":
        return (not item["eligible"], lat, busy, -item["score"])
    if strategy == "least-busy":
        return (not item["eligible"], busy, -item["score"], lat)
    return (not item["eligible"], -item["score"], busy, lat)


def pick_pooled_account(
    conn: sqlite3.Connection,
    strategy: str = "best-quota",
    *,
    in_flight: dict[str, int] | None = None,
    exclude_ids: set[str] | None = None,
) -> dict[str, Any] | None:
    """Select an awake eligible account for /v1/chat/completions pooled routing."""
    ensure_schema(conn)
    excl = exclude_ids or set()
    accounts = [a for a in db.list_accounts(conn) if a.get("enabled", 1) and a["id"] not in excl]
    if not accounts:
        return None
    usage_map = {u["account_id"]: u for u in db.usage_summary(conn)}
    breakers = {b["target_id"]: b for b in list_breakers(conn, scope="account")}
    ranked = [
        _score_candidate(a, usage_map.get(a["id"], {}), breakers.get(a["id"], {"state": "closed"}))
        for a in accounts
    ]
    ranked.sort(key=lambda x: _pooled_sort_key(x, strategy, in_flight or {}))
    best = ranked[0] if ranked else None
    return best if best and best.get("eligible") else None


def build_handoff_summary(messages: list[dict[str, Any]], *, max_messages: int = 12, max_chars: int = 2400) -> str:
    """Build a compact plain-text recap of the latest room turns for cross-account handoff."""
    lines: list[str] = []
    used = 0
    filtered = []
    for m in messages:
        txt = (m.get("content") or "").strip()
        if not txt or any(txt.startswith(mk) for mk in INTERNAL_MARKERS):
            continue
        filtered.append((m.get("sender_name") or "User", txt))
    for sender, txt in filtered[-max_messages:]:
        clean = " ".join(txt.split())
        if len(clean) > 360:
            clean = clean[:357] + "…"
        entry = f"- {sender}: {clean}"
        if used + len(entry) > max_chars and lines:
            break
        lines.append(entry)
        used += len(entry) + 1
    return "\n".join(lines) if lines else "- (Belum ada riwayat pesan relevan.)"


def build_handoff_prompt(source_name: str, summary: str, instruction: str = "") -> str:
    extra = (instruction or "").strip()
    parts = [
        f"[HANDOFF DARI {source_name}]",
        "Lanjutkan percakapan berikut secara ringkas dan konsisten tanpa mengulang salam panjang:",
        summary.strip() or "- (Konteks kosong.)",
    ]
    if extra:
        parts.extend(["", f"Arahan lanjutan pemilik: {extra}"])
    else:
        parts.extend(["", "Konfirmasi singkat bahwa konteks sudah diterima dan siap melanjutkan."])
    return "\n".join(parts)
