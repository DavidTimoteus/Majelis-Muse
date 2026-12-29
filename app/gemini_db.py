"""SQLite persistence & exact usage analytics for Gemini API key connectors (v10.2.0)."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from app import db
from app.proxy_utils import mask_proxy_url

DEFAULT_TIER_LIMITS: dict[str, tuple[int, int, int]] = {
    "free": (15, 250_000, 500),
    "tier1": (1_000, 1_000_000, 10_000),
    "tier2": (2_000, 4_000_000, 50_000),
}
VALID_AGENT_DUTIES = ("advisor_reviewer", "advisor", "reviewer", "off")


def normalize_agent_duty(duty: str | None, as_agent: bool = True) -> tuple[str, bool]:
    raw = str(duty or "").strip().lower()
    if raw in VALID_AGENT_DUTIES:
        return raw, raw != "off"
    return ("advisor_reviewer" if as_agent else "off"), bool(as_agent)


def _decode_models(raw: str) -> list[str]:
    try:
        arr = json.loads(raw or "[]")
        return [str(x) for x in arr if x] if isinstance(arr, list) else []
    except Exception:
        return []


def _public_connector(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    d.pop("encrypted_key", None)
    d.pop("encrypted_proxy", None)
    d["available_models"] = _decode_models(d.pop("available_models_json", "[]"))
    d["proxy_url"] = mask_proxy_url(d.get("proxy_url"))
    d["as_agent"] = bool(d.get("as_agent"))
    d["agent_duty"], _ = normalize_agent_duty(d.get("agent_duty"), d["as_agent"])
    d["enabled"] = bool(d.get("enabled"))
    return d


def list_connectors(conn: sqlite3.Connection, *, include_secret: bool = False) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM gemini_connectors ORDER BY created_at ASC").fetchall()
    if include_secret:
        return [{**dict(r), "available_models": _decode_models(r["available_models_json"])} for r in rows]
    return [_public_connector(r) for r in rows]


def get_connector(conn: sqlite3.Connection, connector_id: str, *, include_secret: bool = False) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM gemini_connectors WHERE id = ?", (connector_id,)).fetchone()
    if not row:
        return None
    if include_secret:
        return {**dict(row), "available_models": _decode_models(row["available_models_json"])}
    return _public_connector(row)


def get_connector_by_account_id(conn: sqlite3.Connection, account_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM gemini_connectors WHERE account_id = ? LIMIT 1", (account_id,)).fetchone()
    if not row:
        return None
    return {**dict(row), "available_models": _decode_models(row["available_models_json"])}


def upsert_connector(
    conn: sqlite3.Connection,
    *,
    connector_id: str | None = None,
    account_id: str = "",
    label: str,
    project_label: str = "default",
    tier: str = "free",
    default_model: str = "gemini-2.5-flash",
    available_models: list[str] | None = None,
    encrypted_key: bytes,
    key_hint: str,
    proxy_url: str = "",
    encrypted_proxy: bytes | None = None,
    rpm_limit: int | None = None,
    tpm_limit: int | None = None,
    rpd_limit: int | None = None,
    agent_duty: str | None = None,
    as_agent: bool = True,
    enabled: bool = True,
) -> str:
    cid = (connector_id or f"gem-{uuid.uuid4().hex[:10]}").strip()
    now = db.now_iso()
    safe_tier = tier if tier in DEFAULT_TIER_LIMITS else "free"
    def_rpm, def_tpm, def_rpd = DEFAULT_TIER_LIMITS[safe_tier]
    rpm = max(1, int(rpm_limit if rpm_limit is not None else def_rpm))
    tpm = max(1_000, int(tpm_limit if tpm_limit is not None else def_tpm))
    rpd = max(1, int(rpd_limit if rpd_limit is not None else def_rpd))
    clean_duty, clean_as_agent = normalize_agent_duty(agent_duty, as_agent)
    models_json = json.dumps(list(available_models or []), ensure_ascii=False)
    stored_proxy = mask_proxy_url(proxy_url) if encrypted_proxy is not None else ""
    conn.execute(
        """
        INSERT INTO gemini_connectors
            (id, account_id, label, project_label, tier, default_model, available_models_json,
             encrypted_key, key_hint, proxy_url, encrypted_proxy, rpm_limit, tpm_limit, rpd_limit,
             as_agent, agent_duty, enabled, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            account_id = excluded.account_id,
            label = excluded.label,
            project_label = excluded.project_label,
            tier = excluded.tier,
            default_model = excluded.default_model,
            available_models_json = CASE WHEN excluded.available_models_json != '[]' THEN excluded.available_models_json ELSE gemini_connectors.available_models_json END,
            encrypted_key = excluded.encrypted_key,
            key_hint = excluded.key_hint,
            proxy_url = excluded.proxy_url,
            encrypted_proxy = excluded.encrypted_proxy,
            rpm_limit = excluded.rpm_limit,
            tpm_limit = excluded.tpm_limit,
            rpd_limit = excluded.rpd_limit,
            as_agent = excluded.as_agent,
            agent_duty = excluded.agent_duty,
            enabled = excluded.enabled,
            updated_at = excluded.updated_at
        """,
        (
            cid, account_id.strip()[:64], label.strip()[:48],
            (project_label or "default").strip()[:64] or "default",
            safe_tier, (default_model or "gemini-2.5-flash").strip()[:80],
            models_json, encrypted_key, key_hint[:32],
            stored_proxy[:300], encrypted_proxy, rpm, tpm, rpd,
            int(clean_as_agent), clean_duty, int(bool(enabled)), now, now,
        ),
    )
    return cid


def update_connector_health(
    conn: sqlite3.Connection,
    connector_id: str,
    *,
    status: str,
    latency_ms: int = 0,
    error: str = "",
    error_code: int = 0,
    error_kind: str = "",
    cooldown_until: str = "",
    available_models: list[str] | None = None,
) -> None:
    now = db.now_iso()
    if available_models is not None:
        conn.execute(
            "UPDATE gemini_connectors SET status=?, latency_ms=?, last_error=?, last_error_code=?, "
            "last_error_kind=?, cooldown_until=?, available_models_json=?, last_checked_at=?, updated_at=? WHERE id=?",
            (status[:24], max(0, int(latency_ms)), error[:260], int(error_code), error_kind[:24],
             cooldown_until[:40], json.dumps(available_models, ensure_ascii=False), now, now, connector_id),
        )
    else:
        conn.execute(
            "UPDATE gemini_connectors SET status=?, latency_ms=?, last_error=?, last_error_code=?, "
            "last_error_kind=?, cooldown_until=?, last_checked_at=?, updated_at=? WHERE id=?",
            (status[:24], max(0, int(latency_ms)), error[:260], int(error_code), error_kind[:24],
             cooldown_until[:40], now, now, connector_id),
        )


def set_connector_baseline(conn: sqlite3.Connection, connector_id: str, rpd_baseline: int, date_pt: str) -> bool:
    cur = conn.execute(
        "UPDATE gemini_connectors SET rpd_baseline=?, rpd_baseline_date_pt=?, updated_at=? WHERE id=?",
        (max(0, int(rpd_baseline)), date_pt[:12], db.now_iso(), connector_id),
    )
    return cur.rowcount > 0


def delete_connector(conn: sqlite3.Connection, connector_id: str) -> dict[str, Any] | None:
    row = get_connector(conn, connector_id)
    if not row:
        return None
    conn.execute("DELETE FROM gemini_usage_events WHERE connector_id = ?", (connector_id,))
    conn.execute("DELETE FROM gemini_connectors WHERE id = ?", (connector_id,))
    return row


def record_gemini_usage(
    conn: sqlite3.Connection,
    *,
    connector_id: str,
    project_label: str,
    model: str,
    source: str,
    room_id: str,
    prompt_tokens: int,
    output_tokens: int,
    thought_tokens: int,
    cached_tokens: int,
    total_tokens: int,
    cost_usd: float,
    status_code: int,
    ok: bool,
    error_kind: str = "",
    duration_ms: int = 0,
    date_pt: str,
    created_at_ts: float | None = None,
) -> None:
    ts = float(created_at_ts if created_at_ts is not None else time.time())
    iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    conn.execute(
        """
        INSERT INTO gemini_usage_events
            (connector_id, project_label, model, source, room_id,
             prompt_tokens, output_tokens, thought_tokens, cached_tokens, total_tokens,
             cost_usd, status_code, ok, error_kind, duration_ms, created_at_ts, date_pt, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            connector_id, (project_label or "default")[:64], model[:80], source[:24], room_id[:64],
            max(0, int(prompt_tokens)), max(0, int(output_tokens)),
            max(0, int(thought_tokens)), max(0, int(cached_tokens)),
            max(0, int(total_tokens)), float(max(0.0, cost_usd)),
            int(status_code), 1 if ok else 0, error_kind[:24], max(0, int(duration_ms)),
            ts, date_pt[:12], iso,
        ),
    )


def _window_stats(conn: sqlite3.Connection, where_sql: str, params: tuple[Any, ...]) -> dict[str, Any]:
    r = conn.execute(
        f"""
        SELECT
            COUNT(*) AS reqs,
            COALESCE(SUM(CASE WHEN ok = 1 THEN 1 ELSE 0 END), 0) AS reqs_ok,
            COALESCE(SUM(CASE WHEN status_code = 429 THEN 1 ELSE 0 END), 0) AS reqs_429,
            COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
            COALESCE(SUM(output_tokens), 0) AS output_tokens,
            COALESCE(SUM(thought_tokens), 0) AS thought_tokens,
            COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
            COALESCE(SUM(total_tokens), 0) AS total_tokens,
            COALESCE(SUM(cost_usd), 0.0) AS cost_usd
        FROM gemini_usage_events WHERE {where_sql}
        """,
        params,
    ).fetchone()
    return {
        "requests": int(r["reqs"] or 0),
        "requests_ok": int(r["reqs_ok"] or 0),
        "requests_429": int(r["reqs_429"] or 0),
        "prompt_tokens": int(r["prompt_tokens"] or 0),
        "output_tokens": int(r["output_tokens"] or 0),
        "thought_tokens": int(r["thought_tokens"] or 0),
        "cached_tokens": int(r["cached_tokens"] or 0),
        "total_tokens": int(r["total_tokens"] or 0),
        "cost_usd": round(float(r["cost_usd"] or 0.0), 6),
    }


def _cooldown_seconds_left(iso_str: str, now_ts: float) -> int:
    if not iso_str:
        return 0
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int(dt.timestamp() - now_ts))
    except Exception:
        return 0


def _connector_usage_payload(
    conn: sqlite3.Connection,
    c: dict[str, Any],
    now_ts: float,
    date_pt: str,
) -> dict[str, Any]:
    cid = c["id"]
    proj = c.get("project_label") or "default"
    min_ago = now_ts - 60.0
    d7 = now_ts - 7 * 86_400
    d30 = now_ts - 30 * 86_400
    d14 = now_ts - 14 * 86_400

    live_60s = _window_stats(conn, "connector_id = ? AND created_at_ts >= ?", (cid, min_ago))
    proj_60s = _window_stats(conn, "project_label = ? AND created_at_ts >= ?", (proj, min_ago))
    today_pt = _window_stats(conn, "connector_id = ? AND date_pt = ?", (cid, date_pt))
    proj_pt = _window_stats(conn, "project_label = ? AND date_pt = ?", (proj, date_pt))
    week = _window_stats(conn, "connector_id = ? AND created_at_ts >= ?", (cid, d7))
    month = _window_stats(conn, "connector_id = ? AND created_at_ts >= ?", (cid, d30))
    total = _window_stats(conn, "connector_id = ?", (cid,))

    baseline = int(c.get("rpd_baseline") or 0) if c.get("rpd_baseline_date_pt") == date_pt else 0
    rpd_used = today_pt["requests"] + baseline
    proj_rpd_used = proj_pt["requests"] + baseline
    rpm_lim = max(1, int(c.get("rpm_limit") or 15))
    tpm_lim = max(1, int(c.get("tpm_limit") or 250_000))
    rpd_lim = max(1, int(c.get("rpd_limit") or 500))

    daily_rows = conn.execute(
        "SELECT date_pt AS d, COALESCE(SUM(total_tokens), 0) AS t, COUNT(*) AS n, COALESCE(SUM(cost_usd), 0.0) AS cost "
        "FROM gemini_usage_events WHERE connector_id = ? AND created_at_ts >= ? GROUP BY date_pt ORDER BY date_pt",
        (cid, d14),
    ).fetchall()
    model_rows = conn.execute(
        "SELECT model, COUNT(*) AS reqs, COALESCE(SUM(total_tokens), 0) AS toks, COALESCE(SUM(cost_usd), 0.0) AS cost "
        "FROM gemini_usage_events WHERE connector_id = ? AND date_pt = ? GROUP BY model ORDER BY toks DESC LIMIT 8",
        (cid, date_pt),
    ).fetchall()

    return {
        **c,
        "cooldown_seconds_left": _cooldown_seconds_left(str(c.get("cooldown_until") or ""), now_ts),
        "rates": {
            "rpm_used": live_60s["requests"],
            "rpm_project_used": proj_60s["requests"],
            "rpm_limit": rpm_lim,
            "rpm_pct": round(min(100.0, (proj_60s["requests"] / rpm_lim) * 100.0), 1),
            "tpm_used": live_60s["total_tokens"],
            "tpm_project_used": proj_60s["total_tokens"],
            "tpm_limit": tpm_lim,
            "tpm_pct": round(min(100.0, (proj_60s["total_tokens"] / tpm_lim) * 100.0), 1),
            "rpd_used": rpd_used,
            "rpd_project_used": proj_rpd_used,
            "rpd_baseline": baseline,
            "rpd_limit": rpd_lim,
            "rpd_pct": round(min(100.0, (proj_rpd_used / rpd_lim) * 100.0), 1),
        },
        "usage": {
            "today_pt": today_pt,
            "week_7d": week,
            "month_30d": month,
            "total": total,
            "daily_14d": [
                {"date": r["d"], "tokens": int(r["t"] or 0), "requests": int(r["n"] or 0), "cost_usd": round(float(r["cost"] or 0.0), 6)}
                for r in daily_rows
            ],
            "by_model_today": [
                {"model": r["model"], "requests": int(r["reqs"] or 0), "tokens": int(r["toks"] or 0), "cost_usd": round(float(r["cost"] or 0.0), 6)}
                for r in model_rows
            ],
        },
    }


def compute_gemini_usage_dashboard(
    conn: sqlite3.Connection,
    pt_window: dict[str, Any],
    *,
    now_ts: float | None = None,
) -> dict[str, Any]:
    ts = float(now_ts if now_ts is not None else time.time())
    date_pt = str(pt_window["date_pt"])
    items = [_connector_usage_payload(conn, c, ts, date_pt) for c in list_connectors(conn)]
    totals = {
        "active_keys": sum(1 for c in items if c["enabled"]),
        "total_keys": len(items),
        "rpm_60s": sum(c["rates"]["rpm_used"] for c in items),
        "tpm_60s": sum(c["rates"]["tpm_used"] for c in items),
        "rpd_today": sum(c["rates"]["rpd_used"] for c in items),
        "requests_429_today": sum(c["usage"]["today_pt"]["requests_429"] for c in items),
        "prompt_tokens_today": sum(c["usage"]["today_pt"]["prompt_tokens"] for c in items),
        "output_tokens_today": sum(c["usage"]["today_pt"]["output_tokens"] for c in items),
        "thought_tokens_today": sum(c["usage"]["today_pt"]["thought_tokens"] for c in items),
        "cached_tokens_today": sum(c["usage"]["today_pt"]["cached_tokens"] for c in items),
        "total_tokens_today": sum(c["usage"]["today_pt"]["total_tokens"] for c in items),
        "total_tokens_all": sum(c["usage"]["total"]["total_tokens"] for c in items),
        "cost_usd_today": round(sum(c["usage"]["today_pt"]["cost_usd"] for c in items), 6),
        "cost_usd_all": round(sum(c["usage"]["total"]["cost_usd"] for c in items), 6),
    }
    return {"ok": True, "pt_window": pt_window, "totals": totals, "connectors": items}


def pick_healthy_connector(
    conn: sqlite3.Connection,
    *,
    model_hint: str = "",
    exclude_ids: set[str] | None = None,
) -> dict[str, Any] | None:
    now_ts = time.time()
    skip = exclude_ids or set()
    rows = [c for c in list_connectors(conn, include_secret=True) if c.get("enabled") and c["id"] not in skip]
    ready = [c for c in rows if _cooldown_seconds_left(str(c.get("cooldown_until") or ""), now_ts) == 0]
    pool = ready or rows
    if not pool:
        return None
    if model_hint:
        low = model_hint.lower()
        exact = [c for c in pool if (c.get("default_model") or "").lower() == low or any(low == m.lower() for m in c.get("available_models") or [])]
        if exact:
            pool = exact
    pool.sort(key=lambda c: (0 if c.get("status") == "online" else 1, int(c.get("latency_ms") or 9999)))
    return pool[0]
