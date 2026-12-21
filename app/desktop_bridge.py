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
from pathlib import Path
from typing import Any

from app.crypto import SecretStore
from app.muse_cookies import merge_cookie_updates, parse_cookies
from app.proxy_utils import REGION_PROFILES, accept_language_for_region, mask_proxy_url, normalize_proxy_url

HTTP_ONLY_COOKIES = frozenset({"hatch_sess", "hatch_gw", "hatch_vml", "datr", "sb", "xs"})


def parse_cookie_items(raw_cookie: str) -> list[dict[str, Any]]:
    """Convert raw cookie header/JSON string into Electron session.cookies.set items."""
    text = (raw_cookie or "").strip()
    if not text:
        return []
    try:
        normalized = parse_cookies(text)
    except Exception:
        normalized = text
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for part in normalized.split(";"):
        chunk = part.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        clean_name = name.strip()
        if not clean_name or clean_name in seen:
            continue
        seen.add(clean_name)
        items.append({
            "url": "https://muse.ai",
            "name": clean_name,
            "value": value.strip(),
            "domain": ".muse.ai",
            "path": "/",
            "secure": True,
            "httpOnly": clean_name in HTTP_ONLY_COOKIES,
        })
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


def export_account_session(account_id: str, *, data_dir: Path | None = None) -> dict[str, Any]:
    """Load and decrypt one account's cookie jar, proxy settings, and region profile from SQLite."""
    db_path, key_path = _resolve_db_paths(data_dir)
    secrets = SecretStore(key_path)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT id, name, encrypted_secret, encrypted_proxy, proxy_url FROM accounts WHERE id = ?",
            (account_id,),
        ).fetchone()
        if not row:
            raise KeyError(f"Akun tidak ditemukan: {account_id}")
        profile = _lookup_region_profile(conn, account_id)
    raw_secret = secrets.decrypt(bytes(row["encrypted_secret"]), f"acct:{account_id}".encode("utf-8"))
    raw_proxy = ""
    if row["encrypted_proxy"]:
        raw_proxy = secrets.decrypt(bytes(row["encrypted_proxy"]), f"acct-proxy:{account_id}".encode("utf-8"))
    elif row["proxy_url"]:
        raw_proxy = str(row["proxy_url"])
    return {
        "ok": True,
        "id": str(row["id"]),
        "name": str(row["name"]),
        "url": "https://muse.ai/",
        "cookies": parse_cookie_items(raw_secret),
        "proxy": normalize_electron_proxy(raw_proxy),
        **profile,
    }


def _extract_muse_cookie_headers(cookie_items: list[dict[str, Any]]) -> list[str]:
    headers: list[str] = []
    for item in cookie_items or ():
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain") or ".muse.ai").lower()
        if "muse.ai" not in domain:
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "").strip()
        if name and value:
            headers.append(f"{name}={value}")
    return headers


def import_account_cookies(
    account_id: str,
    cookie_items: list[dict[str, Any]],
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Merge rotated muse.ai cookies from Electron webview back into encrypted SQLite."""
    db_path, key_path = _resolve_db_paths(data_dir)
    updates = _extract_muse_cookie_headers(cookie_items)
    if not updates:
        return {"ok": True, "changed": False, "cookie_count": 0}
    secrets = SecretStore(key_path)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT encrypted_secret FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not row:
            raise KeyError(f"Akun tidak ditemukan: {account_id}")
        existing = secrets.decrypt(bytes(row["encrypted_secret"]), f"acct:{account_id}".encode("utf-8"))
        merged, changed = merge_cookie_updates(existing, updates)
        if changed:
            ct = secrets.encrypt(merged, f"acct:{account_id}".encode("utf-8"))
            conn.execute(
                "UPDATE accounts SET encrypted_secret = ?, updated_at = datetime('now') WHERE id = ?",
                (ct, account_id),
            )
            conn.commit()
    return {"ok": True, "changed": changed, "cookie_count": len(updates)}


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
