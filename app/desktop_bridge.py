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
from app.muse_cookies import parse_cookies
from app.proxy_utils import mask_proxy_url, normalize_proxy_url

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


def export_account_session(account_id: str, *, data_dir: Path | None = None) -> dict[str, Any]:
    """Load and decrypt one account's cookie jar and proxy settings from local SQLite."""
    base = data_dir or (Path(__file__).resolve().parent.parent / "data")
    db_path = base / "musehub.db"
    key_path = Path(os.environ.get("MAJELIS_KEY_PATH") or (base / "secret.key"))
    if not db_path.is_file():
        raise FileNotFoundError(f"Database tidak ditemukan: {db_path}")
    secrets = SecretStore(key_path)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT id, name, encrypted_secret, encrypted_proxy, proxy_url FROM accounts WHERE id = ?",
            (account_id,),
        ).fetchone()
    if not row:
        raise KeyError(f"Akun tidak ditemukan: {account_id}")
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
    }


def _main(argv: list[str]) -> int:
    if len(argv) < 2 or not argv[1].strip():
        sys.stderr.write("Usage: python -m app.desktop_bridge <account_id>\n")
        return 2
    try:
        payload = export_account_session(argv[1].strip())
    except Exception as exc:
        sys.stdout.write(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
