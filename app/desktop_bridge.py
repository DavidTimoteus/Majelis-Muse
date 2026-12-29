"""Local-only session exporter for the Electron desktop shell (muse-deck hybrid).

Decrypts one account's muse.ai cookies and proxy strictly on stdout for the
parent Electron main process. Never exposed over HTTP.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import urllib.parse
import time
from pathlib import Path
from typing import Any

from app.crypto import SecretStore
from app.muse_cookies import (
    is_allowed_sso_domain,
    merge_cookie_updates,
    normalize_sso_jar,
    parse_cookies,
)
from app.proxy_utils import REGION_PROFILES, accept_language_for_region, mask_proxy_url, normalize_proxy_url

HTTP_ONLY_COOKIES = frozenset({"hatch_sess", "hatch_gw", "hatch_vml", "datr", "sb", "xs"})
DEFAULT_COOKIE_TTL_SECONDS = 365 * 86_400


def _build_electron_cookie(
    name: str,
    value: str,
    domain: str,
    path: str,
    *,
    http_only: bool,
    secure: bool,
    host_only: bool,
    expires: int,
) -> dict[str, Any]:
    clean_dom = (domain or "muse.ai").strip().lower()
    is_host = bool(host_only) or name.startswith("__Host-")
    url_host = clean_dom.lstrip(".") or "muse.ai"
    clean_path = "/" if name.startswith("__Host-") else (path or "/")
    item: dict[str, Any] = {
        "url": f"https://{url_host}{clean_path}",
        "name": name,
        "value": value,
        "path": clean_path,
        "secure": True if name.startswith("__Host-") else bool(secure),
        "httpOnly": bool(http_only),
        "sameSite": "lax",
        "expirationDate": int(expires) if expires > 0 else int(time.time()) + DEFAULT_COOKIE_TTL_SECONDS,
    }
    if not is_host:
        item["domain"] = clean_dom if clean_dom.startswith(".") else f".{clean_dom}"
    return item


def _append_raw_cookie_items(
    raw_cookie: str,
    items: list[dict[str, Any]],
    seen: set[tuple[str, str]],
    default_exp: int,
) -> None:
    text = (raw_cookie or "").strip()
    if not text:
        return
    try:
        normalized = parse_cookies(text)
    except Exception:
        normalized = text
    for part in normalized.split(";"):
        if "=" not in part:
            continue
        clean_name, clean_val = (s.strip() for s in part.split("=", 1))
        if not clean_name or clean_val.lower() in ("", "deleted", "null", "none") or (clean_name, "muse.ai") in seen:
            continue
        seen.add((clean_name, "muse.ai"))
        is_host = clean_name.startswith("__Host-")
        items.append(_build_electron_cookie(
            clean_name, clean_val, "muse.ai" if is_host else ".muse.ai", "/",
            http_only=clean_name in HTTP_ONLY_COOKIES, secure=True, host_only=is_host, expires=default_exp,
        ))


def parse_cookie_items(
    raw_cookie: str,
    sso_jar: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Convert cookie header + optional multi-domain SSO jar into persistent Electron cookie items."""
    default_exp = int(time.time()) + DEFAULT_COOKIE_TTL_SECONDS
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for entry in normalize_sso_jar(sso_jar or []):
        key = (entry["name"], entry["domain"].lstrip("."))
        if key in seen:
            continue
        seen.add(key)
        items.append(_build_electron_cookie(
            entry["name"], entry["value"], entry["domain"], entry["path"],
            http_only=bool(entry.get("httpOnly") or entry["name"] in HTTP_ONLY_COOKIES),
            secure=bool(entry.get("secure", True)),
            host_only=bool(entry.get("hostOnly")),
            expires=int(entry.get("expires") or default_exp),
        ))
    _append_raw_cookie_items(raw_cookie, items, seen, default_exp)
    return items


def normalize_electron_proxy(proxy_url: str) -> dict[str, Any]:
    """Convert account proxy URL into Chromium proxyRules + separate auth credentials."""
    raw = (proxy_url or "").strip()
    if not raw:
        return {"has_proxy": False, "proxy_rules": "", "username": "", "password": "", "masked": ""}
    norm = normalize_proxy_url(raw)
    parsed = urllib.parse.urlparse(norm)
    scheme = (parsed.scheme or "http").lower()
    if scheme == "socks5h":
        scheme = "socks5"
    host = parsed.hostname or ""
    if not host or not parsed.port:
        return {"has_proxy": False, "proxy_rules": "", "username": "", "password": "", "masked": ""}
    host_fmt = f"[{host}]" if ":" in host else host
    return {
        "has_proxy": True,
        "proxy_rules": f"{scheme}://{host_fmt}:{parsed.port}",
        "username": urllib.parse.unquote(parsed.username or ""),
        "password": urllib.parse.unquote(parsed.password or ""),
        "masked": mask_proxy_url(norm),
    }


def _resolve_db_paths(data_dir: Path | None) -> tuple[Path, Path]:
    base = data_dir or (Path(__file__).resolve().parent.parent / "data")
    db_path = base / "musehub.db"
    key_path = Path(os.environ.get("MAJELIS_KEY_PATH") or (base / "secret.key"))
    if not db_path.is_file():
        raise FileNotFoundError(f"Database tidak ditemukan: {db_path}")
    return db_path, key_path


def _lookup_region_profile(conn: sqlite3.Connection, account_id: str) -> dict[str, str]:
    try:
        row = conn.execute(
            "SELECT region, last_country FROM proxy_pool WHERE assigned_account_id = ? LIMIT 1",
            (account_id,),
        ).fetchone()
    except sqlite3.OperationalError:
        return {"region": "", "timezone": "", "accept_language": ""}
    if not row:
        return {"region": "", "timezone": "", "accept_language": ""}
    region = str(row["last_country"] or row["region"] or "").strip().upper()
    if not region:
        return {"region": "", "timezone": "", "accept_language": ""}
    tz, _loc = REGION_PROFILES.get(region, ("", ""))
    return {
        "region": region,
        "timezone": tz,
        "accept_language": accept_language_for_region(region) if tz else "",
    }


def _load_sso_jar(secrets: SecretStore, account_id: str, raw_blob: Any) -> list[dict[str, Any]]:
    if not raw_blob:
        return []
    try:
        text = secrets.decrypt(bytes(raw_blob), f"acct-jar:{account_id}".encode("utf-8"))
        data = json.loads(text)
        return normalize_sso_jar(data) if isinstance(data, list) else []
    except Exception:
        return []


def _has_col(conn: sqlite3.Connection, table: str, col: str) -> bool:
    return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})").fetchall())


def export_account_session(account_id: str, *, data_dir: Path | None = None) -> dict[str, Any]:
    """Load and decrypt one account's cookie jar, SSO jar, proxy settings, and region profile from SQLite."""
    db_path, key_path = _resolve_db_paths(data_dir)
    secrets = SecretStore(key_path)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        has_jar = _has_col(conn, "accounts", "encrypted_sso_jar")
        has_email = _has_col(conn, "accounts", "linked_email")
        sel = "id, name, encrypted_secret, encrypted_proxy, proxy_url"
        if has_jar:
            sel += ", encrypted_sso_jar"
        if has_email:
            sel += ", linked_email"
        row = conn.execute(f"SELECT {sel} FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not row:
            raise KeyError(f"Akun tidak ditemukan: {account_id}")
        profile = _lookup_region_profile(conn, account_id)
    raw_secret = secrets.decrypt(bytes(row["encrypted_secret"]), f"acct:{account_id}".encode("utf-8"))
    sso_jar = _load_sso_jar(secrets, account_id, row["encrypted_sso_jar"] if has_jar else None)
    raw_proxy = ""
    if row["encrypted_proxy"]:
        raw_proxy = secrets.decrypt(bytes(row["encrypted_proxy"]), f"acct-proxy:{account_id}".encode("utf-8"))
    elif row["proxy_url"]:
        raw_proxy = str(row["proxy_url"])
    return {
        "ok": True,
        "id": str(row["id"]),
        "name": str(row["name"]),
        "linked_email": str(row["linked_email"] or "") if has_email else "",
        "url": "https://muse.ai/",
        "cookies": parse_cookie_items(raw_secret, sso_jar=sso_jar) if (raw_secret.strip() or sso_jar) else [],
        "proxy": normalize_electron_proxy(raw_proxy),
        **profile,
    }


def _extract_muse_cookie_headers(cookie_items: list[dict[str, Any]]) -> list[str]:
    headers: list[str] = []
    for item in cookie_items or ():
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain") or ".muse.ai").lower().lstrip(".")
        if domain != "muse.ai" and not domain.endswith(".muse.ai"):
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "").strip()
        if name and value.lower() not in ("", "deleted", "null", "none"):
            headers.append(f"{name}={value}")
    return headers


def _extract_sso_items(cookie_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    raw = [
        it for it in (cookie_items or ())
        if isinstance(it, dict) and is_allowed_sso_domain(str(it.get("domain") or ""))
    ]
    return normalize_sso_jar(raw)


def _persist_sso_jar_if_changed(
    conn: sqlite3.Connection,
    secrets: SecretStore,
    account_id: str,
    old_blob: Any,
    sso_items: list[dict[str, Any]],
) -> bool:
    if not sso_items:
        return False
    if _load_sso_jar(secrets, account_id, old_blob) == sso_items:
        return False
    enc_jar = secrets.encrypt(json.dumps(sso_items, ensure_ascii=False), f"acct-jar:{account_id}".encode("utf-8"))
    conn.execute("UPDATE accounts SET encrypted_sso_jar = ?, updated_at = datetime('now') WHERE id = ?", (enc_jar, account_id))
    return True


def import_account_cookies(
    account_id: str,
    cookie_items: list[dict[str, Any]],
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Merge rotated muse.ai & Meta SSO cookies from Electron webview back into encrypted SQLite."""
    db_path, key_path = _resolve_db_paths(data_dir)
    updates = _extract_muse_cookie_headers(cookie_items)
    sso_items = _extract_sso_items(cookie_items)
    if not updates and not sso_items:
        return {"ok": True, "changed": False, "cookie_count": 0}
    secrets = SecretStore(key_path)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        has_jar = _has_col(conn, "accounts", "encrypted_sso_jar")
        sel = "encrypted_secret" + (", encrypted_sso_jar" if has_jar else "")
        row = conn.execute(f"SELECT {sel} FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not row:
            raise KeyError(f"Akun tidak ditemukan: {account_id}")
        existing = secrets.decrypt(bytes(row["encrypted_secret"]), f"acct:{account_id}".encode("utf-8"))
        if existing.strip():
            merged, changed = merge_cookie_updates(existing, updates)
        else:
            merged, changed = ("; ".join(updates), bool(updates))
        jar_changed = _persist_sso_jar_if_changed(conn, secrets, account_id, row["encrypted_sso_jar"], sso_items) if has_jar else False
        if changed:
            ct = secrets.encrypt(merged, f"acct:{account_id}".encode("utf-8"))
            conn.execute("UPDATE accounts SET encrypted_secret = ?, updated_at = datetime('now') WHERE id = ?", (ct, account_id))
        if changed or jar_changed:
            conn.commit()
    return {"ok": True, "changed": bool(changed or jar_changed), "cookie_count": len(sso_items) or len(updates)}


def _main(argv: list[str]) -> int:
    try:
        if len(argv) >= 3 and argv[1] == "--sync-cookies" and argv[2].strip():
            raw = sys.stdin.read() or "[]"
            items = json.loads(raw)
            payload = import_account_cookies(argv[2].strip(), items if isinstance(items, list) else [])
        elif len(argv) >= 2 and argv[1].strip():
            payload = export_account_session(argv[1].strip())
        else:
            sys.stderr.write("Usage: python -m app.desktop_bridge [--sync-cookies] <account_id>\n")
            return 2
    except Exception as exc:
        sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
