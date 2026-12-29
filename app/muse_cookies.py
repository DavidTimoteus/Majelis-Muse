"""Multi-format cookie normalizer for muse.ai accounts.

Supports DevTools raw string, `Cookie:` header, JSON object, Cookie-Editor
JSON array, and Netscape `cookies.txt`.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Iterable

_PAIR_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]{1,64})\s*=\s*(\S*)\s*$")
_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_VALUE_BAD_RE = re.compile(r"[\s;\x00-\x1f\x7f]")
_MAX_AGE_DEL_RE = re.compile(r"max-age\s*=\s*(?:0|-\d+)\b", re.IGNORECASE)
_DELETED_COOKIE_VALUES = frozenset({"", "deleted", "null", "none"})
SSO_ALLOWED_SUFFIXES = ("muse.ai", "meta.com", "facebook.com", "instagram.com")
_DEFAULT_COOKIE_TTL_SECONDS = 365 * 86_400


def _valid_pair(name: str, value: str) -> bool:
    return bool(_NAME_RE.match(name)) and not _VALUE_BAD_RE.search(value)


class CookieParseError(ValueError):
    """Raised when pasted Muse cookies are invalid or missing hatch_sess."""


def _join(pairs: Iterable[tuple[str, str]]) -> str:
    seen: dict[str, str] = {}
    for k, v in pairs:
        k = k.strip()
        if k and _valid_pair(k, v) and k not in seen:
            seen[k] = v
    return "; ".join(f"{k}={v}" for k, v in seen.items())


def _from_json(raw: str) -> str | None:
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    pairs: list[tuple[str, str]] = []
    if isinstance(data, dict):
        if isinstance(data.get("cookies"), dict):
            data = data["cookies"]
        for k, v in data.items():
            if isinstance(k, str) and isinstance(v, (str, int, float)):
                pairs.append((k, str(v)))
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and "name" in item and "value" in item:
                pairs.append((str(item["name"]), str(item["value"])))
    return _join(pairs) if pairs else None


def _from_netscape(lines: Iterable[str]) -> str | None:
    pairs: list[tuple[str, str]] = []
    for line in lines:
        line = line.removeprefix("#HttpOnly_")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) >= 7 and cols[0].lower() in ("muse.ai", ".muse.ai"):
            pairs.append((cols[5], cols[6]))
    return _join(pairs) if pairs else None


def parse_cookies(raw: str) -> str:
    if not raw or not raw.strip():
        raise CookieParseError("Cookie Muse kosong. Tempel cookie dari muse.ai (wajib ada hatch_sess).")
    text = raw.strip()
    if len(text) > 60_000:
        raise CookieParseError("Cookie terlalu panjang; tempel cookie muse.ai saja.")

    joined: str | None = None
    if text.startswith("{") or text.startswith("["):
        joined = _from_json(text)
    if joined is None:
        joined = _from_netscape(text.replace("\r\n", "\n").split("\n"))
    if joined is None:
        body = re.sub(r"^\s*cookie\s*:\s*", "", text, flags=re.IGNORECASE)
        body = body.replace("\r\n", "\n").replace("\r", "\n").strip().strip('"').strip("'")
        if "\n" in body:
            body = "; ".join(line.strip().rstrip(";") for line in body.split("\n") if line.strip())
        pairs: list[tuple[str, str]] = []
        for chunk in body.split(";"):
            chunk = chunk.strip()
            if not chunk:
                continue
            m = _PAIR_RE.match(chunk)
            if not m:
                # Never echo the pasted secret back in an error message.
                raise CookieParseError("Format cookie tidak dikenali. Tempel cookie muse.ai apa adanya.")
            pairs.append((m.group(1), m.group(2)))
        joined = _join(pairs)

    names = {p.split("=", 1)[0].strip() for p in joined.split(";") if "=" in p}
    if "hatch_sess" not in names:
        raise CookieParseError("Cookie wajib menyertakan hatch_sess.")
    return joined


def mask_cookies(cookies: str) -> str:
    names = [p.split("=", 1)[0].strip() for p in cookies.split(";") if "=" in p]
    return "cookie:" + ",".join(names[:4]) if names else "cookie"


def _parse_cookie_jar(raw: str) -> dict[str, str]:
    jar: dict[str, str] = {}
    for chunk in (raw or "").split(";"):
        if "=" in chunk:
            k, v = chunk.split("=", 1)
            k = k.strip()
            if k:
                jar[k] = v.strip()
    return jar


def is_allowed_sso_domain(domain: str) -> bool:
    d = str(domain or "").strip().lower().lstrip(".").rstrip(".")
    if not d:
        return False
    return any(d == suf or d.endswith("." + suf) for suf in SSO_ALLOWED_SUFFIXES)


def _is_muse_domain(domain: str) -> bool:
    d = str(domain or "").strip().lower().lstrip(".").rstrip(".")
    return d == "muse.ai" or d.endswith(".muse.ai")


def _extract_valid_set_cookie(raw_hdr: str) -> tuple[str, str] | None:
    text = str(raw_hdr or "")
    first = text.split(";", 1)[0].strip()
    low = text.lower()
    if "=" not in first:
        return None
    if _MAX_AGE_DEL_RE.search(low) or ("expires=" in low and "1970" in low):
        return None
    k, v = (s.strip() for s in first.split("=", 1))
    if not k or v.lower() in _DELETED_COOKIE_VALUES or not _valid_pair(k, v):
        return None
    return k, v


def _parse_jar_expiry(item: dict[str, Any], default_exp: int) -> int | None:
    exp_raw = item.get("expirationDate") if item.get("expirationDate") is not None else item.get("expires")
    try:
        exp = int(float(exp_raw)) if exp_raw not in (None, "", 0) else default_exp
    except (TypeError, ValueError):
        return default_exp
    if 0 < exp < int(time.time()):
        return None
    return exp if exp > 0 else default_exp


def _normalize_one_jar_item(item: Any, default_exp: int) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    name = str(item.get("name") or "").strip()
    val = str(item.get("value") or "").strip()
    if not name or val.lower() in _DELETED_COOKIE_VALUES or not _valid_pair(name, val):
        return None
    raw_dom = str(item.get("domain") or "muse.ai").strip().lower()
    if not is_allowed_sso_domain(raw_dom):
        return None
    exp = _parse_jar_expiry(item, default_exp)
    if exp is None:
        return None
    is_host = bool(item.get("hostOnly")) or name.startswith("__Host-")
    return {
        "name": name,
        "value": val,
        "domain": raw_dom.lstrip(".") if is_host else raw_dom,
        "path": "/" if name.startswith("__Host-") else (str(item.get("path") or "/").strip() or "/"),
        "secure": True if name.startswith("__Host-") else bool(item.get("secure", True)),
        "httpOnly": bool(item.get("httpOnly", False)),
        "hostOnly": is_host,
        "expires": exp,
    }


def normalize_sso_jar(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sanitize multi-domain Meta/Muse SSO cookie jar and drop deleted/expired entries."""
    default_exp = int(time.time()) + _DEFAULT_COOKIE_TTL_SECONDS
    dedup: dict[tuple[str, str, str], dict[str, Any]] = {}
    for raw in items or ():
        norm = _normalize_one_jar_item(raw, default_exp)
        if norm is not None:
            dedup[(norm["name"], norm["domain"].lstrip("."), norm["path"])] = norm
    return list(dedup.values())


def extract_muse_header_from_jar(jar: Iterable[dict[str, Any]]) -> str:
    pairs = [
        (str(it.get("name") or ""), str(it.get("value") or ""))
        for it in jar or ()
        if isinstance(it, dict) and _is_muse_domain(str(it.get("domain") or ""))
        and str(it.get("value") or "").lower() not in _DELETED_COOKIE_VALUES
    ]
    return _join(pairs)


def parse_cookies_with_jar(raw: str) -> tuple[str, list[dict[str, Any]]]:
    """Parse cookie text and also preserve full Meta SSO jar when JSON array is supplied."""
    header = parse_cookies(raw)
    jar: list[dict[str, Any]] = []
    text = (raw or "").strip()
    if text.startswith("["):
        try:
            data = json.loads(text)
            if isinstance(data, list):
                jar = normalize_sso_jar(data)
        except ValueError:
            jar = []
    return header, jar


def _parse_set_cookie_domain(raw_hdr: str, default_domain: str) -> str:
    for part in str(raw_hdr or "").split(";")[1:]:
        p = part.strip()
        if p.lower().startswith("domain="):
            dom = p.split("=", 1)[1].strip().lower()
            if is_allowed_sso_domain(dom):
                return dom
    return default_domain


def merge_set_cookies_into_jar(
    jar: list[dict[str, Any]],
    set_cookie_headers: Iterable[str],
    default_domain: str = "muse.ai",
) -> tuple[list[dict[str, Any]], bool]:
    """Merge valid non-deleted Set-Cookie headers into a structured multi-domain SSO jar."""
    base = normalize_sso_jar(jar)
    by_key = {(c["name"], c["domain"].lstrip("."), c["path"]): dict(c) for c in base}
    default_exp = int(time.time()) + _DEFAULT_COOKIE_TTL_SECONDS
    changed = False
    for raw_hdr in set_cookie_headers or ():
        pair = _extract_valid_set_cookie(raw_hdr)
        if not pair:
            continue
        name, val = pair
        dom = name.startswith("__Host-") and default_domain.lstrip(".") or _parse_set_cookie_domain(raw_hdr, default_domain)
        norm = _normalize_one_jar_item(
            {"name": name, "value": val, "domain": dom, "path": "/", "secure": True, "hostOnly": name.startswith("__Host-")},
            default_exp,
        )
        if not norm:
            continue
        key = (norm["name"], norm["domain"].lstrip("."), norm["path"])
        if by_key.get(key, {}).get("value") != norm["value"]:
            by_key[key] = norm
            changed = True
    return list(by_key.values()), changed


def merge_cookie_updates(existing_cookies: str, set_cookie_headers: Iterable[str]) -> tuple[str, bool]:
    """Merge refreshed Set-Cookie values (e.g. hatch_vml / hatch_sess) into existing cookie string."""
    jar = _parse_cookie_jar(existing_cookies)
    changed = False
    for raw_hdr in set_cookie_headers or ():
        pair = _extract_valid_set_cookie(raw_hdr)
        if pair and jar.get(pair[0]) != pair[1]:
            jar[pair[0]] = pair[1]
            changed = True
    if not changed:
        return existing_cookies, False
    return "; ".join(f"{k}={v}" for k, v in jar.items()), True
