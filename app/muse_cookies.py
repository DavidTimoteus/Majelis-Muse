"""Multi-format cookie normalizer for muse.ai accounts.

Supports DevTools raw string, `Cookie:` header, JSON object, Cookie-Editor
JSON array, and Netscape `cookies.txt`.
"""

from __future__ import annotations

import json
import re
from typing import Iterable

_PAIR_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]{1,64})\s*=\s*(\S*)\s*$")
_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_VALUE_BAD_RE = re.compile(r"[\s;\x00-\x1f\x7f]")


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


def _extract_valid_set_cookie(raw_hdr: str) -> tuple[str, str] | None:
    text = str(raw_hdr or "")
    first = text.split(";", 1)[0].strip()
    if "=" not in first or "max-age=0" in text.lower():
        return None
    k, v = (s.strip() for s in first.split("=", 1))
    return (k, v) if (k and v and _valid_pair(k, v)) else None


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
