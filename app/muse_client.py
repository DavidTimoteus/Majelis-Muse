"""Live muse.ai Noise gateway client (100% pure muse.ai).

Implements verified muse.ai protocol details from nikships/muse-cli,
chungvpn/musehub, and czg86389-hub/muse2api:
- Chrome TLS impersonation via curl_cffi + optional per-account proxy
- Retry HTTP 502/503/504 and broken tunnels with automatic /api/hatch/vm/wake
- Noise_XX_25519_AESGCM_SHA256 + multi-chunk NoiseTransportFrame reassembly
- Baseline history seq read before /chat/stream to avoid stale-reply echoes
- Proactive-push filtering (skip self-referential reply_to_message_id)
- Inline image items (<= 3.5 MB) + /fs/write document upload to Muse VM
- /media/raw/... download for Muse-generated images, videos, and files
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import mimetypes
import os
import re
import struct
import threading
import time
import urllib.parse
import uuid
import wave
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.muse_cookies import (
    extract_muse_header_from_jar,
    is_allowed_sso_domain,
    merge_cookie_updates,
    merge_set_cookies_into_jar,
    normalize_sso_jar,
    parse_cookies,
)
from app.muse_noise import NoiseXXSession
from app.muse_proto import get_proto_classes
from app.proxy_utils import (
    accept_language_for_region,
    build_curl_proxies,
    build_ws_curl_options,
    detect_region_lock_text,
    is_proxy_connect_error,
    sanitize_error_text,
)

log = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)
GATEWAY_HOST = "hatch.metaaivm.com"
HATCH_APP_ID = "hatch-web"
IDLE_CLOSE_SECONDS = 600.0
INLINE_IMAGE_MAX_BYTES = 3_500_000
RETRYABLE_HTTP = (429, 502, 503, 504)
_WS_TRANSPORT_HINTS = (
    "ws_recv", "ws_send", "curl: (56)", "curl: (43)", "curl: (35)", "curl: (52)",
    "curl: (55)", "connection closed abruptly", "connection was reset", "recv failure",
    "broken pipe", "eof", "stream reset", "timeout menunggu frame", "socket is closed",
)


def _is_ws_transport_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    return any(h in msg for h in _WS_TRANSPORT_HINTS)
_SANDBOX_RE = re.compile(r"sandbox://([^\s\"'<>)\]]+)")
_MEDIA_RAW_RE = re.compile(r"/media/raw/([^\s\"'<>)\]]+)")

ROUTES: dict[str, dict[str, Any]] = {
    "chat.history": {"http": "GET", "path": "/chat/history"},
    "chat.stream": {"http": "POST", "path": "/chat/stream"},
    "chat.subscribe": {"http": "POST", "path": "/chat/subscribe"},
    "chat.cancel": {"http": "POST", "path": "/chat/cancel"},
    "session.start": {"http": "POST", "path": "/session/start"},
    "session.rename": {"http": "POST", "path": "/session/rename"},
    "session.delete": {"http": "POST", "path": "/session/delete"},
    "session.archive": {"http": "POST", "path": "/session/archive"},
    "session.pin": {"http": "POST", "path": "/session/pin"},
    "session.unpin": {"http": "POST", "path": "/session/unpin"},
    "vm.health": {"http": "GET", "path": "/health"},
    "vm.enrollment_health": {"http": "GET", "path": "/health/enrollment"},
    "fs.list": {"http": "POST", "path": "/fs/list"},
    "fs.read": {"http": "POST", "path": "/fs/read"},
    "fs.write": {"http": "POST", "path": "/fs/write"},
    "fs.delete": {"http": "POST", "path": "/fs/delete"},
    "memory.search": {"http": "POST", "path": "/memory/search"},
    "memory.get": {"http": "POST", "path": "/memory/get"},
    "memory.reindex": {"http": "POST", "path": "/memory/reindex"},
    "memory.consolidate": {"http": "POST", "path": "/memory/consolidate"},
    "subagents.list": {"http": "GET", "path": "/subagents"},
    "subagents.status": {"http": "GET", "path": "/subagents/status"},
    "activity.list": {"http": "GET", "path": "/activity"},
    "config.get": {"http": "GET", "path": "/config"},
    "computer.context": {"http": "GET", "path": "/api/computer/context"},
    "computer.preview": {"http": "GET", "path": "/api/computer/previews/{task_id}/{sha256}"},
    "browser.takeover": {"http": "POST", "path": "/api/browser-task/{task_id}/takeover"},
    "browser.release": {"http": "POST", "path": "/api/browser-task/{task_id}/release"},
    "browser.stop": {"http": "POST", "path": "/api/browser-task/{task_id}/stop"},
    "browser.close": {"http": "POST", "path": "/api/browser-task/{task_id}/close"},
    "egress.approvals": {"http": "GET", "path": "/approvals", "service": 1},
    "egress.approvals.history": {"http": "GET", "path": "/approvals/history", "service": 1},
    "egress.approval.decide": {"http": "POST", "path": "/approvals/{approval_id}/decide", "service": 1},
    "egress.permissions": {"http": "GET", "path": "/permissions", "service": 1},
    "egress.permissions.active": {"http": "GET", "path": "/permissions/active", "service": 1},
    "egress.permissions.hitl": {"http": "PATCH", "path": "/permissions/hitl", "service": 1},
    "egress.permissions.revoke": {"http": "POST", "path": "/permissions/revoke", "service": 1},
    "egress.permissions.reset": {"http": "POST", "path": "/permissions/reset", "service": 1},
    "credentials.list": {"http": "GET", "path": "/v1/credentials/list", "service": 3},
    "credentials.register": {"http": "POST", "path": "/v1/credentials/register", "service": 3},
    "credentials.delete": {"http": "POST", "path": "/v1/credentials/delete", "service": 3},
    "goals.list": {"http": "GET", "path": "/goals"},
    "goals.delete": {"http": "DELETE", "path": "/goals/{id}"},
    "tasks.list": {"http": "GET", "path": "/tasks"},
    "tasks.runs": {"http": "GET", "path": "/tasks/runs"},
    "tasks.run": {"http": "POST", "path": "/tasks/{job_id}/run"},
    "tasks.pause": {"http": "POST", "path": "/api/tasks/{job_id}/pause"},
    "tasks.resume": {"http": "POST", "path": "/api/tasks/{job_id}/resume"},
    "tasks.delete": {"http": "DELETE", "path": "/api/tasks/{job_id}"},
    "identity": {"http": "GET", "path": "/identity"},
    "sessions.list": {"http": "GET", "path": "/api/session/list"},
    "skills.list": {"http": "GET", "path": "/skills"},
    "skills.set_disabled": {"http": "POST", "path": "/skills/set-disabled"},
    "skills.disconnect": {"http": "POST", "path": "/skills/disconnect"},
    "connectors.list": {"http": "GET", "path": "/connectors"},
    "connectors.accounts": {"http": "GET", "path": "/connectors/{id}/accounts"},
    "connectors.connect_info": {"http": "GET", "path": "/connectors/{id}/connect/info"},
    "connectors.connect": {"http": "POST", "path": "/connectors/{id}/connect"},
    "connectors.reconnect": {"http": "POST", "path": "/connectors/{id}/reconnect"},
    "connectors.disconnect": {"http": "POST", "path": "/connectors/{id}/disconnect"},
    "chat.unread_count": {"http": "GET", "path": "/chat/unread-count"},
    "voice.active": {"http": "GET", "path": "/api/voice/active-voice"},
    "voice.active.save": {"http": "POST", "path": "/api/voice/active-voice"},
    "voice.available": {"http": "GET", "path": "/api/voice/available-voices"},
    "voice.catalog": {"http": "GET", "path": "/api/voice/catalog"},
    "avatar.videos": {"http": "GET", "path": "/avatar/videos"},
    "avatar.assets": {"http": "GET", "path": "/avatar/assets"},
    "peers.status": {"http": "GET", "path": "/peers/status"},
    "peers.list": {"http": "GET", "path": "/peers"},
    "peers.connections.list": {"http": "GET", "path": "/peers/connections"},
    "peers.connections.connect": {"http": "POST", "path": "/peers/connections/{connection_id}/connect"},
    "peers.connections.disconnect": {"http": "POST", "path": "/peers/connections/{connection_id}/disconnect"},
    "peers.invites.list": {"http": "GET", "path": "/peers/invites"},
    "peers.invites.create": {"http": "POST", "path": "/peers/invites"},
    "peers.invites.link": {"http": "GET", "path": "/peers/invites/{invite_id}/link"},
    "peers.invites.open": {"http": "POST", "path": "/peers/invites/open"},
    "peers.invites.accept": {"http": "POST", "path": "/peers/invites/accept"},
    "peers.invites.decline": {"http": "POST", "path": "/peers/invites/decline"},
    "peers.invites.revoke": {"http": "DELETE", "path": "/peers/invites/{invite_id}"},
    "peers.inbox.list": {"http": "GET", "path": "/peers/inbox"},
    "peers.inbox.acceptById": {"http": "POST", "path": "/peers/inbox/{delivery_id}/accept"},
    "peers.inbox.decline": {"http": "POST", "path": "/peers/inbox/decline"},
    "peers.requests.list": {"http": "GET", "path": "/peers/requests"},
    "peers.requests.sas": {"http": "GET", "path": "/peers/requests/{relationship_generation_id}/sas"},
    "peers.requests.sas.confirm": {"http": "POST", "path": "/peers/requests/{relationship_generation_id}/sas/confirm"},
    "peers.requests.confirm": {"http": "POST", "path": "/peers/requests/{relationship_generation_id}/confirm"},
    "peers.update": {"http": "PATCH", "path": "/peers/{muse_id}"},
    "peers.disconnect": {"http": "DELETE", "path": "/peers/{muse_id}"},
    "peers.activity.list": {"http": "GET", "path": "/peers/activity"},
    "peers.rules.list": {"http": "GET", "path": "/peers/{muse_id}/rules"},
    "peerSpaces.share": {"http": "POST", "path": "/peer-spaces/share"},
    "peerSpaces.unshare": {"http": "POST", "path": "/peer-spaces/unshare"},
    "peerSpaces.shares.list": {"http": "GET", "path": "/peer-spaces/shares/{slug}"},
    "peerSpaces.sharedWithMe.list": {"http": "GET", "path": "/peer-spaces/shared-with-me"},
    "peerSpaces.collaborators.get": {"http": "GET", "path": "/peer-spaces/collaborators/{slug}"},
    "peerSpaces.collaborators.set": {"http": "PUT", "path": "/peer-spaces/collaborators/{slug}"},
    "spaces.list": {"http": "GET", "path": "/spaces/v2"},
}

DIRECT_FEATURES = {
    "status": ("identity", "sessions.list", "chat.unread_count"),
    "goals": ("goals.list",),
    "schedules": ("tasks.list",),
    "health": ("vm.health",),
    "skills": ("skills.list",),
    "connectors": ("connectors.list",),
}


def classify_error(message: str) -> str:
    """Protocol health bucket: auth / protocol / busy / network / unknown."""
    m = (message or "").lower()
    if any(k in m for k in ("401", "403", "unauthorized", "cookie", "login", "auth", "session expired")):
        return "auth"
    if any(k in m for k in ("404", "405", "unknown method", "no route", "protocol", "protobuf", "decode")):
        return "protocol"
    if any(k in m for k in ("timeout", "timed out", "busy", "429", "rate", "queue")):
        return "busy"
    if any(k in m for k in ("502", "503", "504", "connection", "network", "dns", "tls", "eof")):
        return "network"
    return "unknown"


def _summarize_dict_payload(method: str, data: dict) -> list[str]:
    for key in ("goals", "tasks", "sessions", "skills", "connectors", "items", "data"):
        if isinstance(data.get(key), list):
            items = data[key]
            out = [f"{method}: {len(items)} item"]
            for it in items[:8]:
                if isinstance(it, dict):
                    title = it.get("title") or it.get("name") or it.get("id") or ""
                    status = it.get("status") or it.get("state") or ""
                    out.append(f"- {title}" + (f" ({status})" if status else ""))
            return out
    return [
        f"{key}: {val}"
        for key, val in list(data.items())[:10]
        if isinstance(val, (str, int, float, bool)) and str(val)[:80]
    ]


def summarize_direct(action: str, payloads: dict) -> list[str]:
    """Flatten gateway payloads into short owner-readable lines."""
    lines: list[str] = []
    for method, data in payloads.items():
        if isinstance(data, dict):
            lines.extend(_summarize_dict_payload(method, data))
        elif isinstance(data, list):
            lines.append(f"{method}: {len(data)} item")
        elif data is not None:
            lines.append(f"{method}: {str(data)[:120]}")
    return lines or [f"{action}: tidak ada data"]


class MuseError(RuntimeError):
    """Raised on Muse auth, VM, or tunnel failure."""


@dataclass(frozen=True)
class ReplyResult:
    ok: bool
    text: str = ""
    error: str = ""
    session_id: str = ""
    baseline_seq: int = 0
    media_refs: tuple[str, ...] = field(default_factory=tuple)


def _headers(cookies: str, access_token: str | None = None, *, region: str = "US") -> dict[str, str]:
    h = {
        "User-Agent": UA,
        "Accept-Language": accept_language_for_region(region),
        "Referer": "https://muse.ai/",
        "Origin": "https://muse.ai",
        "Sec-Fetch-Site": "same-origin",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Cookie": cookies,
    }
    if access_token:
        h["Authorization"] = f"Bearer {access_token}"
    return h


def _proxies(proxy_url: str) -> dict[str, str] | None:
    return build_curl_proxies(proxy_url)


def _rq():
    try:
        from curl_cffi import requests as rq
    except ImportError as exc:
        raise MuseError("Paket curl_cffi belum terpasang.") from exc
    return rq


def _extract_set_cookies(resp: Any) -> list[str]:
    headers = getattr(resp, "headers", None)
    if headers is None:
        return []
    if hasattr(headers, "get_list"):
        return list(headers.get_list("set-cookie"))
    raw = headers.get("set-cookie") if hasattr(headers, "get") else None
    if isinstance(raw, list):
        return [str(x) for x in raw]
    return [str(raw)] if raw else []


def _retry_sleep(resp: Any, attempt: int) -> None:
    headers = getattr(resp, "headers", None)
    ra = headers.get("retry-after") if hasattr(headers, "get") else None
    try:
        delay = min(15.0, max(1.0, float(ra))) if ra else min(8.0, 1.5 * (2**attempt))
    except (TypeError, ValueError):
        delay = min(8.0, 1.5 * (2**attempt))
    time.sleep(delay)


_SESSION_POOL: dict[str, Any] = {}
_SESSION_POOL_LOCK = threading.Lock()
_ACCESS_TOKEN_CACHE: dict[tuple[str, str], tuple[float, str]] = {}
_ACCESS_TOKEN_TTL = 240.0


def _cookie_fingerprint(cookies: str) -> str:
    import hashlib
    return hashlib.sha256((cookies or "").encode("utf-8")).hexdigest()[:24] if cookies else "__anon__"


def _session_pool_key(proxy_url: str = "", cookies: str = "") -> tuple[str, str]:
    """Isolate HTTP sessions strictly per account cookie + proxy (never share jars across accounts)."""
    return (_cookie_fingerprint(cookies), proxy_url or "__direct__")


def _extract_cookie_header(kwargs: dict[str, Any]) -> str:
    hdrs = kwargs.get("headers")
    if isinstance(hdrs, dict):
        return str(hdrs.get("Cookie") or hdrs.get("cookie") or "")
    return ""


def _get_http_session(proxy_url: str = "", cookies: str = ""):
    key = _session_pool_key(proxy_url, cookies)
    with _SESSION_POOL_LOCK:
        sess = _SESSION_POOL.get(key)
        if sess is not None:
            return sess
        rq = _rq()
        sess = rq.Session(impersonate="chrome")
        if len(_SESSION_POOL) >= 24:
            old_key = next(iter(_SESSION_POOL))
            old_sess = _SESSION_POOL.pop(old_key, None)
            try:
                if old_sess and hasattr(old_sess, "close"):
                    old_sess.close()
            except Exception:
                pass
        _SESSION_POOL[key] = sess
        return sess


def _invalidate_access_token(cookies: str, proxy_url: str = "") -> None:
    cache_key = (_cookie_fingerprint(cookies), proxy_url or "")
    with _SESSION_POOL_LOCK:
        _ACCESS_TOKEN_CACHE.pop(cache_key, None)


def _clear_session_cookies(sess: Any) -> None:
    try:
        jar = getattr(sess, "cookies", None)
        if jar is not None and hasattr(jar, "clear"):
            jar.clear()
    except Exception:
        pass


def _pick_request_callable(method: str, proxy_url: str, cookies: str = ""):
    try:
        sess = _get_http_session(proxy_url, cookies)
        # Keep curl_cffi's internal cookie jar empty so explicit Cookie headers stay 100% isolated.
        _clear_session_cookies(sess)
        return sess.get if method == "GET" else sess.post
    except Exception:
        rq = _rq()
        return rq.get if method == "GET" else rq.post


def _cap_proxy_timeout(kwargs: dict[str, Any], proxy_url: str) -> None:
    if not proxy_url:
        return
    t = kwargs.get("timeout")
    if isinstance(t, (int, float)) and not isinstance(t, bool):
        kwargs["timeout"] = (min(8.0, float(t)), float(t))


def _request_with_retry(method: str, url: str, *, retries: int = 3, **kwargs: Any):
    px = kwargs.get("proxies")
    proxy_url = str(px.get("https") or px.get("http") or "") if isinstance(px, dict) else ""
    ck_hdr = _extract_cookie_header(kwargs)
    pool_key = _session_pool_key(proxy_url, ck_hdr)
    _cap_proxy_timeout(kwargs, proxy_url)
    fn = _pick_request_callable(method, proxy_url, ck_hdr)
    last_resp = None
    total = max(1, retries)
    for attempt in range(total):
        try:
            resp = fn(url, impersonate="chrome", **kwargs)
        except Exception as exc:
            with _SESSION_POOL_LOCK:
                _SESSION_POOL.pop(pool_key, None)
            max_attempts = min(total, 2) if (proxy_url and is_proxy_connect_error(str(exc))) else total
            if attempt + 1 >= max_attempts:
                raise
            time.sleep(0.5 * (attempt + 1))
            rq = _rq()
            fn = rq.get if method == "GET" else rq.post
            continue
        if resp.status_code not in RETRYABLE_HTTP or attempt + 1 >= total:
            return resp
        last_resp = resp
        _retry_sleep(resp, attempt)
    return last_resp


def _apply_cookie_refresh(cookies: str, resp: Any, on_cookie_refresh: Callable[[str], None] | None) -> None:
    if on_cookie_refresh is None:
        return
    sc = _extract_set_cookies(resp)
    if not sc:
        return
    merged, changed = merge_cookie_updates(cookies, sc)
    if changed:
        try:
            on_cookie_refresh(merged)
        except Exception:
            log.debug("cookie refresh callback ignored", exc_info=True)


def _raise_session_error(resp: Any, info: Any = None) -> None:
    region_msg = detect_region_lock_text(getattr(resp, "text", "")[:400])
    if region_msg:
        raise MuseError(region_msg)
    if resp.status_code in (401, 403):
        raise MuseError(f"Cookie Muse kedaluwarsa/ditolak (HTTP {resp.status_code}). Login ulang atau perbarui Cookie.")
    if resp.status_code != 200:
        raise MuseError(f"muse.ai /api/session HTTP {resp.status_code}.")
    issue = (info or {}).get("vm_resolution_issue") if isinstance(info, dict) else None
    reg_issue = detect_region_lock_text(str(issue or ""))
    if reg_issue:
        raise MuseError(reg_issue)
    raise MuseError(f"VM Muse sedang tidur/belum siap ({issue or 'no vm_id'}). Coba Wake VM.")


def _seed_aymh_session(sess: Any, cookies: str, sso_jar: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    norm = normalize_sso_jar(sso_jar or [])
    for item in norm:
        dom = item["domain"]
        sess.cookies.set(item["name"], item["value"], domain=dom, path=item.get("path") or "/")
    for chunk in (cookies or "").split(";"):
        if "=" not in chunk:
            continue
        k, v = (s.strip() for s in chunk.split("=", 1))
        if not k or v.lower() in ("", "deleted", "null", "none"):
            continue
        sess.cookies.set(k, v, domain="muse.ai", path="/")
        sess.cookies.set(k, v, domain="auth.muse.ai", path="/")
    return norm


def _walk_aymh_redirects(sess: Any, region: str) -> list[dict[str, Any]]:
    url = "https://muse.ai/"
    collected: list[dict[str, Any]] = []
    hdrs = {
        "User-Agent": UA,
        "Accept-Language": accept_language_for_region(region),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    for _ in range(9):
        resp = sess.get(url, headers=hdrs, allow_redirects=False, timeout=15)
        host = urllib.parse.urlparse(url).hostname or "muse.ai"
        sc = _extract_set_cookies(resp)
        if sc and is_allowed_sso_domain(host):
            collected, _ = merge_set_cookies_into_jar(collected, sc, default_domain=host)
        loc = (getattr(resp, "headers", None) or {}).get("location") if hasattr(resp, "headers") else None
        if not loc:
            break
        nxt = urllib.parse.urljoin(url, str(loc))
        nxt_host = urllib.parse.urlparse(nxt).hostname or ""
        if not is_allowed_sso_domain(nxt_host):
            break
        url = nxt
    return collected


def _aymh_http_refresh(
    cookies: str,
    *,
    sso_jar: list[dict[str, Any]] | None = None,
    proxy_url: str = "",
    region: str = "US",
) -> tuple[str, list[dict[str, Any]]] | None:
    rq = _rq()
    with rq.Session(impersonate="chrome") as sess:
        if proxy_url:
            sess.proxies = _proxies(proxy_url) or {}
        base_jar = _seed_aymh_session(sess, cookies, sso_jar)
        updates = _walk_aymh_redirects(sess, region)
        merged_jar = normalize_sso_jar(base_jar + updates)
        check = sess.post(
            "https://muse.ai/api/auth/check",
            headers={"Origin": "https://muse.ai", "Referer": "https://muse.ai/", "Accept": "application/json"},
            data=b"",
            allow_redirects=False,
            timeout=15,
        )
        if check.status_code != 200:
            return None
        sc = _extract_set_cookies(check)
        if sc:
            merged_jar, _ = merge_set_cookies_into_jar(merged_jar, sc, default_domain="muse.ai")
        refreshed_muse = extract_muse_header_from_jar(merged_jar)
        if "hatch_sess=" not in refreshed_muse:
            return None
        merged_hdr, _ = merge_cookie_updates(cookies, [p.strip() for p in refreshed_muse.split(";") if "=" in p])
        return merged_hdr, merged_jar


def _run_profile_refresh_sync(profile_dir: Path | None, proxy_url: str, region: str) -> tuple[str, list[dict[str, Any]]] | None:
    if profile_dir is None or not profile_dir.is_dir():
        return None
    try:
        from app.muse_login import refresh_from_persistent_profile
        return asyncio.run(refresh_from_persistent_profile(profile_dir, proxy_url=proxy_url, region=region))
    except Exception as exc:
        log.debug("headless profile refresh failed: %s", sanitize_error_text(str(exc)))
        return None


def silent_refresh_cookies(
    cookies: str,
    *,
    sso_jar: list[dict[str, Any]] | None = None,
    proxy_url: str = "",
    region: str = "US",
    profile_dir: Path | None = None,
) -> tuple[str, list[dict[str, Any]]] | None:
    """Attempt silent multi-domain AYMH HTTP renewal, falling back to persistent headless Chromium profile."""
    try:
        res = _aymh_http_refresh(cookies, sso_jar=sso_jar, proxy_url=proxy_url, region=region)
        if res is not None:
            return res
    except Exception as exc:
        log.debug("AYMH HTTP refresh skipped: %s", sanitize_error_text(str(exc)))
    return _run_profile_refresh_sync(profile_dir, proxy_url, region)


def _apply_sso_refresh_callbacks(
    new_cookie: str,
    new_jar: list[dict[str, Any]],
    on_cookie_refresh: Callable[[str], None] | None,
    on_sso_refresh: Callable[[str, list[dict[str, Any]]], None] | None,
) -> None:
    if on_sso_refresh is not None:
        try:
            on_sso_refresh(new_cookie, new_jar)
        except Exception:
            log.debug("sso refresh callback ignored", exc_info=True)
    elif on_cookie_refresh is not None:
        try:
            on_cookie_refresh(new_cookie)
        except Exception:
            log.debug("cookie refresh callback ignored", exc_info=True)


def _is_auth_redirect_or_reject(resp: Any) -> bool:
    return int(getattr(resp, "status_code", 0) or 0) in (302, 307, 401, 403)


def _call_with_aymh_retry(
    method: str,
    url: str,
    cookies: str,
    *,
    proxy_url: str,
    region: str,
    data: bytes | None = None,
    on_cookie_refresh: Callable[[str], None] | None = None,
    sso_jar: list[dict[str, Any]] | None = None,
    profile_dir: Path | None = None,
    on_sso_refresh: Callable[[str, list[dict[str, Any]]], None] | None = None,
) -> tuple[Any, str]:
    req_kw: dict[str, Any] = {
        "headers": _headers(cookies, region=region),
        "proxies": _proxies(proxy_url),
        "allow_redirects": False,
        "timeout": 25,
    }
    if data is not None:
        req_kw["data"] = data
    r = _request_with_retry(method, url, **req_kw)
    if _is_auth_redirect_or_reject(r):
        refreshed = silent_refresh_cookies(cookies, sso_jar=sso_jar, proxy_url=proxy_url, region=region, profile_dir=profile_dir)
        if refreshed is not None:
            cookies, new_jar = refreshed
            _apply_sso_refresh_callbacks(cookies, new_jar, on_cookie_refresh, on_sso_refresh)
            req_kw["headers"] = _headers(cookies, region=region)
            r = _request_with_retry(method, url, **req_kw)
    return r, cookies


def fetch_session_info(
    cookies: str,
    *,
    proxy_url: str = "",
    region: str = "US",
    on_cookie_refresh: Callable[[str], None] | None = None,
    sso_jar: list[dict[str, Any]] | None = None,
    profile_dir: Path | None = None,
    on_sso_refresh: Callable[[str, list[dict[str, Any]]], None] | None = None,
) -> dict[str, Any]:
    r, cookies = _call_with_aymh_retry(
        "GET", "https://muse.ai/api/session", cookies,
        proxy_url=proxy_url, region=region,
        on_cookie_refresh=on_cookie_refresh, sso_jar=sso_jar,
        profile_dir=profile_dir, on_sso_refresh=on_sso_refresh,
    )
    if r.status_code != 200:
        _raise_session_error(r)
    _apply_cookie_refresh(cookies, r, on_cookie_refresh)
    info = r.json()
    if not isinstance(info, dict) or not info.get("vm_id"):
        _raise_session_error(r, info)
    return info


def fetch_access_token(
    cookies: str,
    *,
    proxy_url: str = "",
    region: str = "US",
    on_cookie_refresh: Callable[[str], None] | None = None,
    force_refresh: bool = False,
    sso_jar: list[dict[str, Any]] | None = None,
    profile_dir: Path | None = None,
    on_sso_refresh: Callable[[str, list[dict[str, Any]]], None] | None = None,
) -> str:
    cache_key = (_cookie_fingerprint(cookies), proxy_url or "")
    if not force_refresh:
        with _SESSION_POOL_LOCK:
            hit = _ACCESS_TOKEN_CACHE.get(cache_key)
        if hit and (time.monotonic() - hit[0]) < _ACCESS_TOKEN_TTL:
            return hit[1]
    r, cookies = _call_with_aymh_retry(
        "POST", "https://muse.ai/api/auth/check", cookies,
        proxy_url=proxy_url, region=region, data=b"",
        on_cookie_refresh=on_cookie_refresh, sso_jar=sso_jar,
        profile_dir=profile_dir, on_sso_refresh=on_sso_refresh,
    )
    cache_key = (_cookie_fingerprint(cookies), proxy_url or "")
    if r.status_code == 200:
        _apply_cookie_refresh(cookies, r, on_cookie_refresh)
    if r.status_code in (302, 307, 401, 403):
        _invalidate_access_token(cookies, proxy_url)
        raise MuseError(f"Sesi Muse kedaluwarsa (/api/auth/check HTTP {r.status_code}).")
    if r.status_code != 200:
        raise MuseError(f"muse.ai /api/auth/check HTTP {r.status_code}.")
    token = (r.json() or {}).get("access_token") or ""
    if not token:
        raise MuseError("access_token kosong dari muse.ai.")
    tok_s = str(token)
    with _SESSION_POOL_LOCK:
        _ACCESS_TOKEN_CACHE[cache_key] = (time.monotonic(), tok_s)
    return tok_s


def fetch_hatch_token(cookies: str, access_token: str, vm_id: str, *, proxy_url: str = "") -> str:
    r = _request_with_retry(
        "POST",
        "https://muse.ai/api/hatch/token",
        headers=_headers(cookies, access_token),
        proxies=_proxies(proxy_url),
        json={"vmAddress": f"wss://{vm_id}.metaaivm.com/", "vmName": vm_id},
        timeout=25,
    )
    if r.status_code != 200:
        raise MuseError(f"Gagal ambil hatch token (HTTP {r.status_code}).")
    data = r.json() or {}
    token = data.get("token") or data.get("auth_token") or ""
    if not token:
        raise MuseError("Hatch token kosong.")
    return str(token)


USAGE_CANDIDATE_PATHS = (
    "/api/session",
    "/api/subscription",
    "/api/usage",
    "/api/account/usage",
    "/api/billing/usage",
    "/api/plan",
)


def _find_key(obj: Any, names: tuple[str, ...]) -> Any:
    if isinstance(obj, dict):
        for key, val in obj.items():
            if key.lower() in names and val not in (None, ""):
                return val
        for val in obj.values():
            found = _find_key(val, names)
            if found not in (None, ""):
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_key(item, names)
            if found not in (None, ""):
                return found
    return None


def parse_usage_payload(payload: Any) -> dict | None:
    """Extract plan/weekly/additional quota from any muse.ai payload shape."""
    if not isinstance(payload, (dict, list)):
        return None
    plan = _find_key(payload, ("plan_name", "plan", "tier", "subscription_plan"))
    weekly_pct = _find_key(payload, ("weekly_used_pct", "weekly_usage_percent",
                                     "weekly_percent_used"))
    weekly_reset = _find_key(payload, ("weekly_reset", "weekly_resets_at",
                                       "limit_resets_at"))
    add_pct = _find_key(payload, ("additional_used_pct", "additional_usage_percent",
                                  "additional_percent_used"))
    add_left = _find_key(payload, ("additional_left", "additional_tokens_left",
                                   "tokens_left", "remaining_tokens"))
    add_expiry = _find_key(payload, ("additional_expiry", "additional_expires_at"))
    # Plan alone (or a generic percent/reset from an unrelated object) is not
    # quota evidence; displaying it as the official card would be a false sync.
    if weekly_pct is None and add_left is None and add_pct is None:
        return None

    def pct(v):
        try:
            f = float(str(v).rstrip("%"))
        except (TypeError, ValueError):
            return None
        return round(f * 100, 1) if 0 < f <= 1 else max(0.0, min(100.0, f))

    return {
        "plan": str(plan) if plan else None,
        "weekly_used_pct": pct(weekly_pct),
        "weekly_reset": str(weekly_reset) if weekly_reset else None,
        "additional_used_pct": pct(add_pct),
        "additional_left": str(add_left) if add_left is not None else None,
        "additional_expiry": str(add_expiry) if add_expiry else None,
    }


def fetch_usage_direct(cookies: str, *, proxy_url: str = "") -> dict | None:
    """Sync quota straight from muse.ai with the account cookie.

    Tries the known session endpoint first, then candidate usage endpoints;
    returns the first payload that carries plan/weekly/additional fields.
    No agent message is sent, so syncing costs no tokens.
    """
    for path in USAGE_CANDIDATE_PATHS:
        try:
            r = _request_with_retry("GET", f"https://muse.ai{path}", retries=1,
                                    headers=_headers(cookies), proxies=_proxies(proxy_url), timeout=6)
        except Exception:
            continue
        if r.status_code != 200:
            continue
        try:
            parsed = parse_usage_payload(r.json())
        except Exception:
            parsed = None
        if parsed:
            return parsed
    return None


def wake_vm(cookies: str, access_token: str, vm_id: str, *, proxy_url: str = "") -> bool:
    try:
        r = _rq().post(
            "https://muse.ai/api/hatch/vm/wake",
            headers=_headers(cookies, access_token),
            proxies=_proxies(proxy_url),
            json={"vm_id": vm_id, "retry_count": 0},
            impersonate="chrome",
            timeout=15,
        )
        return r.status_code < 400
    except Exception:
        return False


def extract_history_events(hist: Any) -> list[dict[str, Any]]:
    if isinstance(hist, list):
        return [e for e in hist if isinstance(e, dict)]
    if isinstance(hist, dict):
        for key in ("chat_events", "events", "messages", "items"):
            val = hist.get(key)
            if isinstance(val, list):
                return [e for e in val if isinstance(e, dict)]
    return []


def event_seq(ev: dict[str, Any]) -> int:
    for key in ("seq", "message_seq", "id"):
        val = ev.get(key)
        if isinstance(val, int):
            return val
    return 0


def is_assistant_reply(ev: dict[str, Any]) -> bool:
    name = str(ev.get("event_name") or "").lower()
    role = str(ev.get("role") or "").lower()
    if name and name != "message.assistant":
        return False
    if not name and role not in ("assistant", "model"):
        return False
    msg_id = ev.get("message_id") or ev.get("id")
    reply_to = ev.get("reply_to_message_id")
    if msg_id is not None and reply_to is not None and str(msg_id) == str(reply_to):
        return False
    return True


def is_assistant_media_event(ev: dict[str, Any]) -> bool:
    """True for assistant replies AND presentation/media events (e.g. delta.presentation)."""
    if is_assistant_reply(ev):
        return True
    name = str(ev.get("event_name") or "").lower()
    role = str(ev.get("role") or "").lower()
    if role and role not in ("assistant", "model"):
        return False
    return name.endswith(".presentation") or name in (
        "delta.presentation", "presentation", "media.created", "artifact.created",
    )


def is_event_completed(ev: dict[str, Any]) -> bool:
    """True once a Muse assistant event carries a terminal status."""
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    status = str(payload.get("status") or ev.get("status") or "").lower()
    if status in ("completed", "done", "failed", "cancelled", "canceled"):
        return True
    return False


def _drain_ndjson(buf: bytearray, chunk: bytes) -> list[dict[str, Any]]:
    """Append raw bytes and parse every complete NDJSON line into dicts."""
    if chunk:
        buf.extend(chunk)
    events: list[dict[str, Any]] = []
    while True:
        nl = buf.find(b"\n")
        if nl < 0:
            break
        line = bytes(buf[:nl]).strip()
        del buf[: nl + 1]
        if not line:
            continue
        try:
            obj = json.loads(line.decode("utf-8", "replace"))
        except Exception:
            continue
        if isinstance(obj, dict):
            events.append(obj)
    return events


class _SubscribeTracker:
    """Accumulate real-time /chat/subscribe NDJSON events for one turn."""

    def __init__(self, target_sid: str = "", *, after_seq: int = 0) -> None:
        self.target_sid = target_sid
        self.after_seq = max(0, int(after_seq))
        self.texts: dict[str, str] = {}
        self.order: list[str] = []
        self.delta_mids: set[str] = set()
        self.refs: list[str] = []
        self.activities: list[dict[str, str]] = []
        self.last_seq: int = 0
        self.done: bool = False
        self.started_turn: bool = False
        self._last_emitted: str = ""
        self._last_activity_key: str = ""

    def _record_activity(self, kind: str, label: str, detail: str = "", status: str = "running") -> dict[str, str] | None:
        key = f"{kind}:{label}:{detail[:60]}:{status}"
        if key == self._last_activity_key:
            return None
        self._last_activity_key = key
        step = {"kind": kind, "label": label[:48], "detail": detail[:120], "status": status}
        self.activities.append(step)
        if len(self.activities) > 24:
            self.activities = self.activities[-24:]
        return step

    def _task_activity_spec(self, pl: dict[str, Any]) -> tuple[str, str, str, str] | None:
        st = str(pl.get("status") or "").lower()
        if st not in ("running", "working", "completed", "failed"):
            return None
        lbl = {"completed": "Selesai", "failed": "Gagal"}.get(st, "Mengerjakan tugas")
        return ("task", lbl, str(pl.get("title") or pl.get("step") or ""), st)

    def _tool_activity_spec(self, name: str, pl: dict[str, Any]) -> tuple[str, str, str, str]:
        tname = str(pl.get("tool") or pl.get("name") or name.split(".")[-1])
        done = "done" in name or "result" in name or pl.get("status") == "completed"
        detail = str(pl.get("summary") or pl.get("query") or "")
        return ("tool", f"Alat: {tname}", detail, "done" if done else "running")

    def _activity_for_event(self, name: str, pl: dict[str, Any]) -> tuple[str, str, str, str] | None:
        if name == "delta.presentation":
            return ("media", "Menghasilkan media", str(pl.get("title") or pl.get("kind") or "output"), "running")
        if name.startswith("tool.") or "tool_call" in name:
            return self._tool_activity_spec(name, pl)
        if name.startswith("browser."):
            return ("browser", "Browser VM", str(pl.get("url") or pl.get("title") or name), "running")
        if "approval" in name or pl.get("status") == "awaiting_approval":
            return ("approval", "Menunggu izin", str(pl.get("summary") or pl.get("host") or ""), "waiting")
        if name == "task.status":
            return self._task_activity_spec(pl)
        return None

    def extract_activity(self, raw: dict[str, Any]) -> dict[str, str] | None:
        """Convert non-text VM lifecycle events into a compact AG-UI-style activity step."""
        name = str(raw.get("event") or raw.get("event_name") or "").lower()
        pl = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
        if not name or not self._matches_session(pl):
            return None
        spec = self._activity_for_event(name, pl)
        return self._record_activity(*spec) if spec else None

    def _matches_session(self, pl: dict[str, Any]) -> bool:
        if not self.target_sid:
            return True
        ev_sid = str(pl.get("session_id") or "")
        return not ev_sid or ev_sid == self.target_sid

    def _ensure_msg(self, mid: str, *, is_delta: bool = False) -> None:
        if mid not in self.texts:
            self.texts[mid] = ""
            self.order.append(mid)
        if is_delta:
            self.delta_mids.add(mid)

    def _add_refs(self, ev: dict[str, Any]) -> None:
        for ref in event_resources(ev):
            if ref not in self.refs:
                self.refs.append(ref)

    def current_text(self) -> str:
        # When live delta.* events arrived for this turn, trust only those message IDs
        # so replayed historical message.assistant events never bleed into the reply.
        ids = [m for m in self.order if m in self.delta_mids] if self.delta_mids else self.order
        return "\n\n".join(self.texts[m].strip() for m in ids if self.texts[m].strip()).strip()

    def _track_msg_seq(self, pl: dict[str, Any]) -> None:
        mseq = pl.get("message_seq")
        if isinstance(mseq, int) and mseq > self.last_seq:
            self.last_seq = mseq

    def _apply_delta(self, name: str, pl: dict[str, Any], raw: dict[str, Any]) -> bool:
        mid = str(pl.get("message_id") or "default")
        self.started_turn = True
        self._track_msg_seq(pl)
        if name == "delta.message_start":
            self._ensure_msg(mid, is_delta=True)
            return False
        if name == "delta.text_append":
            self._ensure_msg(mid, is_delta=True)
            self.texts[mid] += str(pl.get("text") or "")
            self._add_refs(raw)
            return True
        if name == "delta.presentation":
            self._add_refs(raw)
            return True
        if name == "delta.message_done":
            self._ensure_msg(mid, is_delta=True)
            final = event_text(raw)
            if final:
                self.texts[mid] = final
            self._add_refs(raw)
            self.done = True
            return True
        return False

    def _assistant_seq(self, pl: dict[str, Any]) -> int | None:
        val = pl.get("message_seq") if isinstance(pl.get("message_seq"), int) else pl.get("chat_event_seq")
        return val if isinstance(val, int) else None

    def _capture_followup_widget(self, raw: dict[str, Any], pl: dict[str, Any]) -> bool:
        if not _event_has_option_widget(raw):
            return False
        mseq = self._assistant_seq(pl)
        if mseq is None or (self.after_seq and mseq <= self.after_seq):
            return False
        mid = str(pl.get("message_id") or raw.get("message_id") or f"widget-{mseq}")
        txt = event_text(raw)
        if not txt:
            return False
        self._ensure_msg(mid, is_delta=True)
        self.texts[mid] = txt
        if mseq > self.last_seq:
            self.last_seq = mseq
        self._add_refs(raw)
        return True

    def _apply_assistant_event(self, raw: dict[str, Any], pl: dict[str, Any]) -> bool:
        if self.delta_mids:
            self._add_refs(raw)
            self.done = self.done or is_event_completed(raw)
            return self._capture_followup_widget(raw, pl)
        mseq = self._assistant_seq(pl)
        stale = bool(self.after_seq and mseq is not None and mseq <= self.after_seq)
        if stale or (not self.started_turn and mseq is None):
            return False
        self.started_turn = True
        mid = str(pl.get("message_id") or raw.get("message_id") or "default")
        self._ensure_msg(mid)
        if mseq is not None and mseq > self.last_seq:
            self.last_seq = mseq
        txt = event_text(raw)
        if txt:
            self.texts[mid] = txt
        self._add_refs(raw)
        self.done = self.done or is_event_completed(raw)
        return bool(txt)

    def _apply_task_status(self, pl: dict[str, Any]) -> None:
        st = str(pl.get("status") or "").lower()
        if self.started_turn and st in ("completed", "failed", "cancelled", "canceled") and (self.current_text() or self.refs):
            self.done = True

    def apply(self, raw: dict[str, Any]) -> str | None:
        """Process one NDJSON object; return new full text if UI delta changed."""
        name = str(raw.get("event") or raw.get("event_name") or "").lower()
        pl = raw.get("payload") if isinstance(raw.get("payload"), dict) else {}
        if not name or not self._matches_session(pl):
            return None
        changed = False
        if name.startswith("delta."):
            changed = self._apply_delta(name, pl, raw)
        elif name == "message.user":
            self.started_turn = True
        elif name == "message.assistant" and is_assistant_reply(raw if raw.get("event_name") else {**raw, "event_name": name}):
            changed = self._apply_assistant_event(raw, pl)
        elif name == "task.status":
            self._apply_task_status(pl)
        if changed:
            full = self.current_text()
            if full and full != self._last_emitted:
                self._last_emitted = full
                return full
        return None


_HATCH_WIDGET_RE = re.compile(r"\[\[hatch_widget:([^\]]+)\]\]")
_OPTION_WIDGET_KINDS = {"option", "options", "choice", "choices", "buttons", "quick_reply", ""}


def _extract_event_widgets(ev: dict[str, Any]) -> list[dict[str, Any]]:
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    raw_list = payload.get("widgets") if isinstance(payload.get("widgets"), list) else ev.get("widgets")
    if not isinstance(raw_list, list):
        return []
    return [w for w in raw_list if isinstance(w, dict)]


def _option_item_text(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        for k in ("label", "text", "title"):
            val = item.get(k)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _widget_options(widget: dict[str, Any]) -> list[str]:
    kind = str(widget.get("kind") or "").strip().lower()
    data = widget.get("data") if isinstance(widget.get("data"), dict) else {}
    raw_opts = data.get("options") if isinstance(data.get("options"), list) else []
    opts = list(dict.fromkeys(t for item in raw_opts if (t := _option_item_text(item))))
    if opts or kind not in _OPTION_WIDGET_KINDS:
        return opts
    fallback = str(widget.get("fallback_text") or "")
    lines = [ln.strip()[1:].strip() for ln in fallback.splitlines() if ln.strip().startswith(("-", "•", "*"))]
    return list(dict.fromkeys(ln for ln in lines if ln))


def _event_has_option_widget(ev: dict[str, Any]) -> bool:
    return any(_widget_options(w) for w in _extract_event_widgets(ev))


def _format_widget_block(widget: dict[str, Any]) -> str:
    opts = _widget_options(widget)
    if opts:
        body = "\n".join(f"- {o}" for o in opts)
        return f"[PILIHAN-MUSE]\n{body}\n[/PILIHAN-MUSE]"
    return str(widget.get("fallback_text") or widget.get("display_text") or "").strip()


def _resolve_widgets_in_text(text: str, ev: dict[str, Any]) -> str:
    widgets = _extract_event_widgets(ev)
    if not widgets:
        return _HATCH_WIDGET_RE.sub("", text).strip()
    by_id = {str(w.get("widget_id") or ""): w for w in widgets if w.get("widget_id")}
    used_ids: set[str] = set()

    def _replace(match: re.Match[str]) -> str:
        wid = match.group(1).strip()
        w = by_id.get(wid)
        if not w:
            return ""
        used_ids.add(wid)
        return _format_widget_block(w)

    resolved = _HATCH_WIDGET_RE.sub(_replace, text).strip()
    extra_blocks = [
        _format_widget_block(w)
        for w in widgets
        if str(w.get("widget_id") or "") not in used_ids and _widget_options(w)
    ]
    if extra_blocks:
        extra = "\n\n".join(b for b in extra_blocks if b)
        resolved = f"{resolved}\n\n{extra}".strip() if resolved else extra
    return _HATCH_WIDGET_RE.sub("", resolved).strip()


def event_text(ev: dict[str, Any]) -> str:
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    raw = ""
    for candidate in (
        payload.get("display_text"),
        payload.get("fallback_text"),
        ev.get("display_text"),
        ev.get("content"),
        ev.get("text"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            raw = candidate.strip()
            break
    return _resolve_widgets_in_text(raw, ev)


def normalize_media_rel(ref: str) -> str:
    """Convert sandbox://... or /media/raw/... into a safe relative VM path."""
    raw = (ref or "").strip()
    if raw.startswith("sandbox://"):
        raw = raw[len("sandbox://") :]
    elif "/media/raw/" in raw:
        raw = raw.split("/media/raw/", 1)[1]
    raw = urllib.parse.unquote(raw).lstrip("/")
    if not raw or ".." in Path(raw).parts:
        raise MuseError(f"Path media VM tidak valid: {ref!r}")
    return raw


def _collect_ref_from_obj(obj: Any, out: list[str]) -> None:
    if isinstance(obj, str):
        for m in _SANDBOX_RE.findall(obj):
            out.append(f"sandbox://{m}")
        for m in _MEDIA_RAW_RE.findall(obj):
            out.append(f"/media/raw/{m}")
        if obj.startswith(("workspace/", "outputs/", "media/")):
            out.append(obj)
    elif isinstance(obj, dict):
        for k in ("url", "uri", "path", "src", "file_path", "media_url", "sandbox_path"):
            v = obj.get(k)
            if isinstance(v, str) and v.strip():
                _collect_ref_from_obj(v.strip(), out)


def _collect_event_raw_refs(ev: dict[str, Any], payload: dict[str, Any], data: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for container in (data, payload, ev):
        for key in ("images", "videos", "files", "resources", "attachments", "media"):
            val = container.get(key)
            if isinstance(val, list):
                for item in val:
                    _collect_ref_from_obj(item, found)
        for key in ("file", "image", "video"):
            val = container.get(key)
            if isinstance(val, dict):
                _collect_ref_from_obj(val, found)
    for text_field in (
        data.get("fallback_text"),
        payload.get("display_text"),
        payload.get("fallback_text"),
        ev.get("display_text"),
        ev.get("content"),
    ):
        if isinstance(text_field, str):
            _collect_ref_from_obj(text_field, found)
    return found


def event_resources(ev: dict[str, Any]) -> list[str]:
    """Extract unique generated media references from a Muse chat event."""
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    seen: set[str] = set()
    unique: list[str] = []
    for ref in _collect_event_raw_refs(ev, payload, data):
        try:
            rel = normalize_media_rel(ref)
        except MuseError:
            continue
        if rel not in seen:
            seen.add(rel)
            unique.append(rel)
    return unique


def _media_kind_meta(mime: str) -> tuple[str, str, str]:
    low = (mime or "").lower()
    if low.startswith("image/"):
        return "image", "GAMBAR", " — INI ADALAH GAMBAR/IMAGE, BUKAN VIDEO/MP4"
    if low.startswith("video/"):
        return "video", "VIDEO", ""
    if low.startswith("audio/"):
        return "audio", "AUDIO", ""
    return "file", "FILE", ""


def _fmt_size_bytes(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{max(1, round(size / 1024))} KB"
    return f"{size} B"


def _build_stream_attachment(
    att: dict[str, Any],
    upload_fn: Callable[[str, bytes], None] | None,
) -> tuple[dict[str, Any] | None, str]:
    local_path = att.get("local_path")
    if not local_path:
        return None, ""
    p = Path(local_path)
    if not p.is_file():
        return None, ""
    data = p.read_bytes()
    mime = str(att.get("mime_type") or mimetypes.guess_type(p.name)[0] or "application/octet-stream")
    filename = str(att.get("filename") or p.name)
    tag, label, warn = _media_kind_meta(mime)
    size_str = _fmt_size_bytes(len(data))

    inline_item: dict[str, Any] | None = None
    if mime.startswith("image/") and len(data) <= INLINE_IMAGE_MAX_BYTES:
        inline_item = {
            "type": "image",
            "mime_type": mime,
            "data_base64": base64.b64encode(data).decode("ascii"),
            "filename": filename,
        }

    if upload_fn is not None:
        safe_id = str(att.get("id") or uuid.uuid4().hex[:8])
        vm_rel = f"workspace/uploads/{safe_id}-{filename}"
        upload_fn(vm_rel, data)
        note = f"[{tag}:{mime} {vm_rel}]\n[MEDIA AKTIF: {label} {filename} ({mime}, {size_str}){warn}]"
        return inline_item, note

    if mime.startswith("image/"):
        return inline_item, f"[MEDIA AKTIF: {label} {filename} ({mime}, {size_str}){warn}]"
    return inline_item, ""


def prepare_stream_items(
    prompt: str,
    attachments: list[dict[str, Any]] | None,
    upload_fn: Callable[[str, bytes], None] | None = None,
) -> list[dict[str, Any]]:
    """Build chat.stream items with dual-channel media delivery for muse.ai.

    Per muse.ai protocol, user-attached files (including images) are uploaded to
    ``workspace/uploads/`` and referenced with ``[image:<mime> workspace/...]``
    plus an unambiguous media-type header, while images <= 3.5 MB are also sent
    inline so multimodal turn inspection never loses sight of them.
    """
    items: list[dict[str, Any]] = []
    media_notes: list[str] = []

    for att in attachments or []:
        inline_item, note = _build_stream_attachment(att, upload_fn)
        if inline_item is not None:
            items.append(inline_item)
        if note:
            media_notes.append(note)

    full_prompt = prompt if not media_notes else f"{prompt}\n\n" + "\n".join(media_notes)
    items.insert(0, {"type": "text", "text": full_prompt})
    return items


def _close_ws_quietly(ws: Any) -> None:
    if ws is None:
        return
    try:
        ws.close()
    except Exception:
        pass


class MuseGateway:
    """Thread-safe Noise_XX + multi-chunk protobuf tunnel to one muse.ai VM."""

    def __init__(
        self,
        cookies: str,
        *,
        vm_id: str = "",
        proxy_url: str = "",
        transport_factory: Callable[[str, float], Any] | None = None,
        timeout: float = 25.0,
    ) -> None:
        self.cookies = cookies
        self.vm_id = vm_id
        self.proxy_url = proxy_url
        self._chunks: dict[int, dict[int, bytes]] = {}
        self._stream_id = 1
        self._lock = threading.Lock()
        self._dead = False

        if transport_factory is not None:
            self.ws = transport_factory("wss://mock/noise", timeout)
        else:
            if not self.vm_id:
                self.vm_id = str(fetch_session_info(cookies, proxy_url=proxy_url)["vm_id"])
            access = fetch_access_token(cookies, proxy_url=proxy_url)
            hatch = fetch_hatch_token(cookies, access, self.vm_id, proxy_url=proxy_url)
            url = (
                f"wss://{GATEWAY_HOST}/v1/noise?vm_id={self.vm_id}"
                f"&auth_token={urllib.parse.quote(hatch, safe='')}&app_id={HATCH_APP_ID}"
            )
            self.ws = self._connect_with_wake(url, access, timeout)

        self.noise = NoiseXXSession(initiator=True)
        self._handshake(timeout)

    def _connect_with_wake(self, url: str, access: str, timeout: float):
        from curl_cffi.requests import WebSocket

        last_exc: Exception | None = None
        for attempt in range(3):
            ws = None
            try:
                ws = WebSocket()
                ws_kw: dict[str, Any] = {
                    "impersonate": "chrome",
                    "timeout": timeout,
                    "verify": True,
                    "proxies": _proxies(self.proxy_url),
                }
                c_opts = build_ws_curl_options(self.proxy_url)
                if c_opts:
                    ws_kw["curl_options"] = c_opts
                ws.connect(url, **ws_kw)
                return ws
            except Exception as exc:
                last_exc = exc
                _close_ws_quietly(ws)
                if attempt == 0:
                    wake_vm(self.cookies, access, self.vm_id, proxy_url=self.proxy_url)
                time.sleep(1.5 + attempt)
        raise MuseError(f"Gagal membuka tunnel Muse VM ({type(last_exc).__name__}).")

    def _handshake(self, timeout: float) -> None:
        self.ws.send_bytes(self.noise.write_message(b""))
        msg2, _ = self.ws.recv()
        self.noise.read_message(bytes(msg2))
        self.ws.send_bytes(self.noise.write_message(b""))

    def _read_reassembled(self, timeout: float) -> bytes:
        P = get_proto_classes()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            enc, _ = self.ws.recv()
            plain = self.noise.decrypt(bytes(enc))
            tf = P["NoiseTransportFrame"]()
            tf.ParseFromString(plain)
            total = max(1, int(tf.total_chunks))
            if total == 1:
                return bytes(tf.payload)
            bucket = self._chunks.setdefault(int(tf.chunk_id), {})
            bucket[int(tf.chunk_index)] = bytes(tf.payload)
            if len(bucket) >= total:
                self._chunks.pop(int(tf.chunk_id), None)
                return b"".join(bucket[i] for i in range(total))
        raise MuseError("Timeout menunggu frame dari Muse VM.")

    def _send_req(self, sid: int, verb: str, path: str, body: bytes = b"", *, service: int = 0) -> None:
        P = get_proto_classes()
        req = P["ApplicationRequest"](verb=verb, path=path, body=body, end_body=True)
        h_id = req.headers.add()
        h_id.key, h_id.value = "x-request-id", str(uuid.uuid4())
        if body:
            h_ct = req.headers.add()
            h_ct.key, h_ct.value = "content-type", "application/json"
        sf = P["ServiceFrame"](stream_id=sid, request=req)
        sr = P["ServiceRequest"](service=int(service), payload=sf.SerializeToString())
        raw = sr.SerializeToString()
        chunk_size = 60_000
        total = max(1, (len(raw) + chunk_size - 1) // chunk_size)
        chunk_id = struct.unpack("<q", os.urandom(8))[0]
        for idx in range(total):
            part = raw[idx * chunk_size : (idx + 1) * chunk_size]
            tf = P["NoiseTransportFrame"](chunk_id=chunk_id, chunk_index=idx, total_chunks=total, payload=part)
            self.ws.send_bytes(self.noise.encrypt(tf.SerializeToString()))

    def _mark_dead_and_close(self) -> None:
        self._dead = True
        self._chunks.clear()
        try:
            self.ws.close()
        except Exception:
            pass

    def _consume_raw_frame(self, sf: Any, collected: bytearray) -> tuple[int, bool]:
        kind = sf.WhichOneof("kind")
        if kind == "response":
            collected.extend(sf.response.body)
            return sf.response.status, bool(sf.response.end_body)
        if kind == "body_chunk":
            collected.extend(sf.body_chunk.data)
            return -1, bool(sf.body_chunk.end_body)
        if kind == "reset":
            raise MuseError(f"Muse stream reset: {sf.reset.reason}")
        return -1, False

    def _call_raw_unlocked(self, verb: str, path: str, body: bytes, timeout: float, service: int) -> tuple[int, bytes]:
        sid = self._stream_id
        self._stream_id += 2
        self._send_req(sid, verb, path, body, service=service)
        collected = bytearray()
        status = 200
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            sf = self._read_service_frame(max(1.0, deadline - time.monotonic()))
            if sf.stream_id != sid:
                continue
            new_status, done = self._consume_raw_frame(sf, collected)
            if new_status >= 0:
                status = new_status
            if done:
                break
        return status, bytes(collected)

    def call_raw(
        self, verb: str, path: str, body: bytes = b"", timeout: float = 40.0, *, service: int = 0
    ) -> tuple[int, bytes]:
        with self._lock:
            if self._dead:
                raise MuseError("Muse WebSocket tunnel sudah tertutup.")
            try:
                return self._call_raw_unlocked(verb, path, body, timeout, service)
            except Exception as exc:
                if _is_ws_transport_error(exc):
                    self._mark_dead_and_close()
                raise

    def call_json(
        self,
        method: str,
        *,
        body: dict | None = None,
        query: dict | None = None,
        path_params: dict[str, str] | None = None,
        timeout: float = 40.0,
    ) -> Any:
        route = ROUTES[method]
        path = route["path"]
        if path_params:
            path = path.format(**{k: urllib.parse.quote(str(v), safe="") for k, v in path_params.items()})
        if query:
            path += "?" + urllib.parse.urlencode(query)
        raw = json.dumps(body).encode("utf-8") if body is not None else b""
        status, data = self.call_raw(route["http"], path, raw, timeout=timeout, service=int(route.get("service", 0)))
        if status >= 400:
            raise MuseError(f"Muse VM HTTP {status}: {data.decode('utf-8', 'replace')[:200]}")
        parsed = json.loads(data.decode("utf-8") or "{}")
        if isinstance(parsed, dict) and parsed.get("ok") is True and "result" in parsed:
            return parsed["result"]
        return parsed

    def fire_json(self, method: str, *, body: dict | None = None) -> None:
        """Send a request frame without blocking for a full streaming response."""
        route = ROUTES[method]
        raw = json.dumps(body).encode("utf-8") if body is not None else b""
        with self._lock:
            sid = self._stream_id
            self._stream_id += 2
            self._send_req(sid, route["http"], route["path"], raw)

    def _cancel_stream_unlocked(self, stream_id: int, reason: str = "done") -> None:
        P = get_proto_classes()
        sf = P["ServiceFrame"](stream_id=stream_id, reset=P["Reset"](code=0, reason=reason))
        sr = P["ServiceRequest"](service=0, payload=sf.SerializeToString())
        tf = P["NoiseTransportFrame"](chunk_id=0, chunk_index=0, total_chunks=1, payload=sr.SerializeToString())
        try:
            self.ws.send_bytes(self.noise.encrypt(tf.SerializeToString()))
        except Exception:
            pass

    def _read_service_frame(self, timeout: float):
        P = get_proto_classes()
        raw_sr = self._read_reassembled(timeout)
        sr = P["ServiceResponse"]()
        sr.ParseFromString(raw_sr)
        sf = P["ServiceFrame"]()
        sf.ParseFromString(sr.payload)
        return sf

    def _open_subscribe_unlocked(self, session_id: str, after_seq: int, timeout: float) -> int | None:
        sub_id = self._stream_id
        self._stream_id += 2
        payload = {"after_seq": max(0, int(after_seq))}
        if session_id:
            payload["session_id"] = session_id
        self._send_req(sub_id, "POST", ROUTES["chat.subscribe"]["path"], json.dumps(payload).encode("utf-8"), service=0)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            sf = self._read_service_frame(max(0.5, deadline - time.monotonic()))
            if sf.stream_id != sub_id:
                continue
            kind = sf.WhichOneof("kind")
            if kind == "response":
                if sf.response.status == 200 and not sf.response.end_body:
                    return sub_id
                return None
            if kind == "reset":
                return None
        return None

    def _drain_sub_chunk(
        self,
        sf: Any,
        buf: bytearray,
        tracker: _SubscribeTracker,
        on_delta: Callable[[str], None] | None,
        on_activity: Callable[[dict[str, str]], None] | None = None,
    ) -> bool:
        """Consume one subscribe frame; return True when the stream should end."""
        kind = sf.WhichOneof("kind")
        if kind == "reset":
            return True
        if kind != "body_chunk":
            return False
        for ev in _drain_ndjson(buf, bytes(sf.body_chunk.data)):
            step = tracker.extract_activity(ev)
            if step and on_activity:
                on_activity(step)
            delta = tracker.apply(ev)
            if delta and on_delta:
                on_delta(delta)
            if tracker.done:
                return True
        return bool(sf.body_chunk.end_body)

    def _cs_frame_error(self, sf: Any) -> str:
        kind = sf.WhichOneof("kind")
        if kind == "response" and sf.response.status >= 400:
            return f"Muse VM HTTP {sf.response.status}: {bytes(sf.response.body).decode('utf-8', 'replace')[:200]}"
        if kind == "reset":
            return f"Muse stream reset: {sf.reset.reason}"
        return ""

    def keepalive_ping(self, timeout: float = 6.0) -> bool:
        """Non-blocking lightweight GET /health ping to keep the Noise-XX WS tunnel warm."""
        if not self._lock.acquire(blocking=False):
            return True
        try:
            if self._dead:
                return False
            try:
                status, _data = self._call_raw_unlocked("GET", "/health", b"", timeout, 0)
                return status < 500
            except Exception as exc:
                if _is_ws_transport_error(exc):
                    self._mark_dead_and_close()
                return False
        finally:
            self._lock.release()

    def _handle_sub_response(self, sf: Any) -> bool:
        """Return False when /chat/subscribe rejects or closes prematurely."""
        kind = sf.WhichOneof("kind")
        if kind == "response":
            return sf.response.status == 200 and not sf.response.end_body
        if kind == "reset":
            return False
        return True

    def _read_subscribe_loop(
        self,
        sub_id: int,
        cs_id: int,
        tracker: _SubscribeTracker,
        on_delta: Callable[[str], None] | None,
        is_cancelled: Callable[[], bool] | None,
        timeout: float,
        on_activity: Callable[[dict[str, str]], None] | None = None,
    ) -> tuple[str, bool]:
        buf = bytearray()
        cs_error = ""
        sub_ok = True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not tracker.done:
            if is_cancelled and is_cancelled():
                return "", sub_ok
            sf = self._read_service_frame(max(1.0, deadline - time.monotonic()))
            if sf.stream_id == cs_id:
                cs_error = self._cs_frame_error(sf) or cs_error
                if cs_error:
                    return cs_error, sub_ok
            elif sf.stream_id == sub_id:
                kind = sf.WhichOneof("kind")
                if kind == "response":
                    if not self._handle_sub_response(sf):
                        return "", False
                elif self._drain_sub_chunk(sf, buf, tracker, on_delta, on_activity):
                    break
        return cs_error, sub_ok

    def _finalize_stream_reply(
        self, cs_error: str, tracker: _SubscribeTracker, is_cancelled: Callable[[], bool] | None
    ) -> tuple[str, list[str], int]:
        if cs_error and not tracker.current_text() and not tracker.refs:
            raise MuseError(cs_error)
        if is_cancelled and is_cancelled() and not tracker.current_text():
            return "(Dihentikan)", tracker.refs, tracker.last_seq
        return tracker.current_text(), tracker.refs, tracker.last_seq

    def _stream_reply_unlocked(
        self,
        session_id: str,
        body: dict[str, Any],
        after_seq: int,
        on_delta: Callable[[str], None] | None,
        on_activity: Callable[[dict[str, str]], None] | None,
        is_cancelled: Callable[[], bool] | None,
        timeout: float,
    ) -> tuple[str, list[str], int] | None:
        # Pipeline /chat/subscribe and /chat/stream back-to-back over Noise-XX multiplexing (saves 1 RTT).
        sub_id = self._stream_id
        self._stream_id += 2
        cs_id = self._stream_id
        self._stream_id += 2
        sub_payload = {"after_seq": max(0, int(after_seq))}
        if session_id:
            sub_payload["session_id"] = session_id
        self._send_req(sub_id, "POST", ROUTES["chat.subscribe"]["path"], json.dumps(sub_payload).encode("utf-8"), service=0)
        self._send_req(cs_id, "POST", ROUTES["chat.stream"]["path"], json.dumps(body).encode("utf-8"), service=0)
        tracker = _SubscribeTracker(session_id, after_seq=after_seq)
        try:
            cs_error, sub_ok = self._read_subscribe_loop(sub_id, cs_id, tracker, on_delta, is_cancelled, timeout, on_activity)
        finally:
            self._cancel_stream_unlocked(sub_id)
        if not sub_ok and not tracker.current_text() and not tracker.refs:
            return None
        return self._finalize_stream_reply(cs_error, tracker, is_cancelled)

    def stream_reply(
        self,
        session_id: str,
        body: dict[str, Any],
        *,
        after_seq: int = 0,
        on_delta: Callable[[str], None] | None = None,
        on_activity: Callable[[dict[str, str]], None] | None = None,
        is_cancelled: Callable[[], bool] | None = None,
        timeout: float = 210.0,
    ) -> tuple[str, list[str], int] | None:
        """Open /chat/subscribe NDJSON stream, dispatch /chat/stream, return immediately on done."""
        with self._lock:
            if self._dead:
                raise MuseError("Muse WebSocket tunnel sudah tertutup.")
            try:
                return self._stream_reply_unlocked(session_id, body, after_seq, on_delta, on_activity, is_cancelled, timeout)
            except Exception as exc:
                if _is_ws_transport_error(exc):
                    self._mark_dead_and_close()
                raise

    def upload_file(self, rel_path: str, data: bytes) -> None:
        self.call_json(
            "fs.write",
            body={
                "path": rel_path,
                "data_base64": base64.b64encode(data).decode("ascii"),
                "overwrite": True,
                "append": False,
                "create_parent": True,
            },
        )

    def download_media(self, ref: str, *, timeout: float = 120.0) -> tuple[bytes, str]:
        """Download a Muse-generated file (image/video/doc) from the VM via GET /media/raw/<rel>."""
        rel = normalize_media_rel(ref)
        encoded = urllib.parse.quote(rel, safe="/")
        status, data = self.call_raw("GET", f"/media/raw/{encoded}", timeout=timeout)
        if status >= 400 or not data:
            raise MuseError(f"Gagal unduh media VM ({rel}: HTTP {status}).")
        filename = Path(rel).name or "muse-output.bin"
        return data, filename

    def close(self) -> None:
        self._mark_dead_and_close()


def _is_missing_session_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "session not found" in msg or ("404" in msg and "not_found" in msg)


def _start_fresh_session(gw: MuseGateway) -> str:
    try:
        res = gw.call_json(
            "session.start",
            body={"method": "/api/session/start", "params": {"origin": "fresh", "lifecycle": "persistent"}},
        )
        return str((res or {}).get("session_id") or (res or {}).get("id") or "")
    except Exception:
        return ""


def pcm_l16_to_wav(pcm: bytes, sample_rate: int = 24000, channels: int = 1) -> bytes:
    """Wrap raw signed 16-bit LE PCM from Muse /api/voice/speak in a RIFF/WAV header."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


_SPEECH_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_SPEECH_MD_CODE_RE = re.compile(r"```[\s\S]*?```")
_SPEECH_MD_SYM_RE = re.compile(r"[*_`~#>|]+")


def clean_text_for_speech(text: str, *, max_chars: int = 900) -> str:
    """Strip markdown artifacts so Muse TTS speaks natural sentences."""
    s = _SPEECH_MD_CODE_RE.sub(" (kode terlampir) ", text or "")
    s = _SPEECH_MD_LINK_RE.sub(r"\1", s)
    s = _SPEECH_MD_SYM_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:max_chars]


def _normalize_session_item(s: Any) -> dict | None:
    if not isinstance(s, dict) or s.get("archived"):
        return None
    sid = str(s.get("session_id") or s.get("id") or "").strip()
    if not sid:
        return None
    is_primary = bool(s.get("is_primary"))
    title = "Main chat" if is_primary else (str(s.get("title") or "").strip() or str(s.get("snippet") or "Side chat").strip()[:48])
    return {
        "session_id": sid,
        "title": title,
        "snippet": str(s.get("snippet") or "").strip()[:140],
        "is_primary": is_primary,
        "is_thread": bool(s.get("is_thread", not is_primary)),
        "unread_count": int(s.get("unread_count") or 0),
        "status": str(s.get("status") or ""),
        "pinned": bool(s.get("pinned")),
        "updated_at": int(s.get("updated_at") or s.get("created_at") or 0),
    }


def _vm_ref_to_att(ref: str, room_id: str) -> dict:
    rel = normalize_media_rel(ref)
    fname = Path(rel).name or "media.bin"
    mime = mimetypes.guess_type(fname)[0] or "application/octet-stream"
    q = urllib.parse.urlencode({"ref": rel})
    url = f"/api/rooms/{urllib.parse.quote(room_id, safe='')}/vm-media?{q}" if room_id else ""
    return {"id": f"vm-{rel}", "filename": fname, "mime_type": mime, "size_bytes": 0, "url": url, "source": "vm", "vm_ref": rel}


def _vm_msg_dict(
    session_id: str, agent_id: str, agent_name: str, is_user: bool, txt: str, atts: list[dict], ev: dict[str, Any], fallback_idx: int
) -> dict:
    ts_ms = ev.get("occurred_at_ms") or ev.get("display_text_updated_at_ms") or 0
    seq = event_seq(ev)
    return {
        "id": f"vm-{seq or fallback_idx}",
        "vm_seq": seq,
        "source": "vm",
        "muse_session_id": session_id,
        "sender_id": "user" if is_user else agent_id,
        "sender_name": "Kamu" if is_user else agent_name,
        "sender_kind": "user" if is_user else "muse",
        "content": txt or ("(Media dikirim oleh Muse)" if atts else ""),
        "status": "done",
        "attachments": atts,
        "reactions": {},
        "reply_preview": None,
        "created_at_ms": int(ts_ms) if isinstance(ts_ms, (int, float)) else 0,
    }


def _vm_event_to_msg(
    ev: dict[str, Any], session_id: str, agent_id: str, agent_name: str, room_id: str, pending_atts: list[dict], fallback_idx: int
) -> tuple[dict | None, list[dict]]:
    name = str(ev.get("event_name") or "").lower()
    is_user = name == "message.user"
    is_bot = is_assistant_reply(ev)
    if not is_user and not is_bot:
        extra = [_vm_ref_to_att(r, room_id) for r in event_resources(ev)] if is_assistant_media_event(ev) else []
        return None, pending_atts + extra
    txt = event_text(ev)
    atts = ([_vm_ref_to_att(r, room_id) for r in event_resources(ev)] + pending_atts) if is_bot else []
    new_pending = [] if is_bot else pending_atts
    if not txt and not atts:
        return None, new_pending
    return _vm_msg_dict(session_id, agent_id, agent_name, is_user, txt, atts, ev, fallback_idx), new_pending


def _avatar_video_targets(av: dict[str, Any]) -> list[tuple[str, str]]:
    lv = av.get("video_variants") if isinstance(av.get("video_variants"), dict) else {}
    dv = av.get("darkmode_video_variants") if isinstance(av.get("darkmode_video_variants"), dict) else {}
    cv = av.get("call_idle_videos") if isinstance(av.get("call_idle_videos"), dict) else {}
    raw = (
        ("idle", lv.get("idle")),
        ("working", lv.get("working")),
        ("making_something", lv.get("making_something")),
        ("waking", lv.get("waking")),
        ("call_idle", cv.get("light")),
        ("dark_idle", dv.get("idle")),
        ("dark_working", dv.get("working")),
        ("dark_making_something", dv.get("making_something")),
    )
    return [(k, v.strip()) for k, v in raw if isinstance(v, str) and v.strip()]


def _download_avatar_videos(gw: MuseGateway, targets: list[tuple[str, str]]) -> dict[str, bytes]:
    videos: dict[str, bytes] = {}
    for key, vpath in targets:
        try:
            vdata, _ = gw.download_media(vpath, timeout=35.0)
            if vdata and len(vdata) <= 12_000_000:
                videos[key] = vdata
        except Exception:
            continue
    return videos


_GENERIC_AGENT_NAMES = frozenset({"", "-", "none", "null", "unknown", "default", "agent", "muse agent", "ai"})
_MD_NAME_RE = re.compile(r"^(\s*[-*]?\s*(?:\*\*)?(?:name|nama|agent\s*name)(?:\*\*)?\s*:\s*(?:\*\*)?\s*)(.+)$", re.I | re.M)
_MD_H1_RE = re.compile(r"^\s*#\s+(.+)$", re.M)


def _clean_native_name(raw: Any) -> str:
    val = " ".join(str(raw or "").strip().strip("*`\"' ").split())[:48]
    return "" if val.lower() in _GENERIC_AGENT_NAMES else val


def extract_native_agent_name(
    ident: dict[str, Any] | None = None,
    identity_md: str = "",
    session_info: dict[str, Any] | None = None,
) -> str:
    """Resolve real agent display name from /api/identity, IDENTITY.md, or /api/session."""
    if isinstance(ident, dict):
        for key in ("name", "agent_name", "display_name", "bot_name", "persona_name"):
            found = _clean_native_name(ident.get(key))
            if found:
                return found
    if identity_md:
        m = _MD_NAME_RE.search(identity_md)
        if m:
            found = _clean_native_name(m.group(2))
            if found:
                return found
        h = _MD_H1_RE.search(identity_md)
        if h and "identity" not in h.group(1).lower():
            found = _clean_native_name(h.group(1))
            if found:
                return found
    if isinstance(session_info, dict):
        for key in ("agent_name", "assistant_name", "bot_name", "display_name"):
            found = _clean_native_name(session_info.get(key))
            if found:
                return found
    return ""


def update_identity_md_name(md_text: str, new_name: str) -> str:
    """Replace or insert the Name field inside a Muse VM IDENTITY.md file."""
    clean = " ".join((new_name or "").split())[:48]
    if not clean:
        return md_text
    if not (md_text or "").strip():
        return f"# Identity\n\n- **Name:** {clean}\n"
    if _MD_NAME_RE.search(md_text):
        return _MD_NAME_RE.sub(lambda m: f"{m.group(1)}{clean}", md_text, count=1)
    return f"- **Name:** {clean}\n\n{md_text.lstrip()}"


class MuseAccountClient:
    """Async per-account client for one muse.ai account with reconnect retry & media fetch."""

    def __init__(
        self,
        cookies: str,
        *,
        vm_id: str = "",
        proxy_url: str = "",
        on_cookie_refresh: Callable[[str], None] | None = None,
        sso_jar: list[dict[str, Any]] | None = None,
        profile_dir: Path | None = None,
        on_sso_refresh: Callable[[str, list[dict[str, Any]]], None] | None = None,
    ) -> None:
        self.cookies = parse_cookies(cookies) if (cookies or "").strip() else ""
        self.vm_id = vm_id
        self.proxy_url = proxy_url
        self._on_cookie_refresh = on_cookie_refresh
        self.sso_jar: list[dict[str, Any]] = list(sso_jar or [])
        self.profile_dir = profile_dir
        self._on_sso_refresh = on_sso_refresh
        self._lock = asyncio.Lock()
        self._gw_lock = asyncio.Lock()
        self._gw: MuseGateway | None = None
        self._last_used = 0.0
        self._session_seq: dict[str, int] = {}
        self._seen_media_by_session: dict[str, set[str]] = {}
        self._uploaded_paths: set[str] = set()
        self._approval_lock = asyncio.Lock()

    def _handle_cookie_refresh(self, updated_cookies: str) -> None:
        self.cookies = updated_cookies
        if self._on_cookie_refresh is not None:
            self._on_cookie_refresh(updated_cookies)

    def _handle_sso_refresh(self, updated_cookies: str, updated_jar: list[dict[str, Any]]) -> None:
        self.cookies = updated_cookies
        self.sso_jar = list(updated_jar)
        if self._on_sso_refresh is not None:
            self._on_sso_refresh(updated_cookies, updated_jar)
        elif self._on_cookie_refresh is not None:
            self._on_cookie_refresh(updated_cookies)

    async def _gw_live(self) -> MuseGateway:
        async with self._gw_lock:
            stale = self._gw is not None and (
                getattr(self._gw, "_dead", False) or (time.monotonic() - self._last_used) > IDLE_CLOSE_SECONDS
            )
            if stale:
                self._drop_gw()
            if self._gw is None:
                if not self.cookies:
                    raise MuseError("Akun belum login ke muse.ai — silakan login di panel muse.ai atau Auto-Login.")
                self._gw = await asyncio.to_thread(MuseGateway, self.cookies, vm_id=self.vm_id, proxy_url=self.proxy_url)
                self.vm_id = self._gw.vm_id
            self._last_used = time.monotonic()
            return self._gw

    async def _recover_dead_gw(self, gw: MuseGateway, wake_on_retry: bool) -> None:
        async with self._gw_lock:
            if self._gw is gw:
                self._drop_gw()
        if wake_on_retry:
            try:
                await self.wake()
            except Exception:
                pass
        await asyncio.sleep(0.35)

    async def _with_gw_retry(self, fn: Callable[[MuseGateway], Any], *, wake_on_retry: bool = True) -> Any:
        for attempt in range(2):
            gw = await self._gw_live()
            try:
                return await fn(gw)
            except Exception as exc:
                if attempt == 0 and _is_ws_transport_error(exc):
                    await self._recover_dead_gw(gw, wake_on_retry)
                    continue
                raise

    async def _gw_json(self, method: str, **kwargs: Any) -> Any:
        return await self._with_gw_retry(lambda gw: asyncio.to_thread(gw.call_json, method, **kwargs))

    async def _gw_raw(self, verb: str, path: str, body: bytes = b"", timeout: float = 40.0, *, service: int = 0) -> tuple[int, bytes]:
        return await self._with_gw_retry(
            lambda gw: asyncio.to_thread(gw.call_raw, verb, path, body, timeout, service=service)
        )

    def _drop_gw(self) -> None:
        if self._gw is not None:
            self._gw.close()
            self._gw = None
        self._uploaded_paths.clear()

    def _upload_once(self, gw: Any, rel_path: str, data: bytes) -> None:
        if rel_path in self._uploaded_paths:
            return
        gw.upload_file(rel_path, data)
        self._uploaded_paths.add(rel_path)

    async def preupload_attachments(self, attachments: list[dict[str, Any]] | None) -> int:
        """Speculatively upload room attachments to this account's VM before its turn starts."""
        if not attachments:
            return 0
        gw = await self._gw_live()
        uploaded = 0

        def _do_uploads() -> int:
            count = 0
            for att in attachments:
                lp = att.get("local_path")
                if not lp:
                    continue
                p = Path(lp)
                if not p.is_file():
                    continue
                filename = str(att.get("filename") or p.name)
                safe_id = str(att.get("id") or uuid.uuid4().hex[:8])
                rel = f"workspace/uploads/{safe_id}-{filename}"
                if rel in self._uploaded_paths:
                    continue
                self._upload_once(gw, rel, p.read_bytes())
                count += 1
            return count

        uploaded = await asyncio.to_thread(_do_uploads)
        return uploaded

    async def keep_tunnel_warm(self, min_idle_seconds: float = 75.0) -> bool:
        """Keep an already-open Noise-XX tunnel warm without blocking active chat turns."""
        if not self.is_tunnel_open() or self._lock.locked() or self._gw_lock.locked():
            return False
        if (time.monotonic() - self._last_used) < min_idle_seconds:
            return False
        gw = self._gw
        if gw is None or not hasattr(gw, "keepalive_ping"):
            return False
        ok = await asyncio.to_thread(gw.keepalive_ping)
        if ok:
            self._last_used = time.monotonic()
            return True
        async with self._gw_lock:
            if self._gw is gw and getattr(gw, "_dead", False):
                self._drop_gw()
        return False

    async def check_trailing_widgets(
        self,
        session_id: str,
        text: str,
        refs: list[str],
        last_seq: int,
    ) -> tuple[str, list[str], int]:
        """Run trailing widget/attachment check asynchronously after reply finalization."""
        if not session_id or "[PILIHAN-MUSE]" in (text or ""):
            return text, list(refs), last_seq
        gw = await self._gw_live()
        if not isinstance(gw, MuseGateway):
            return text, list(refs), last_seq
        merged_text, merged_refs, new_seq = await self._merge_trailing_widgets(gw, session_id, text, refs, last_seq)
        self._remember_session_progress(session_id, last_seq, new_seq, merged_refs)
        return merged_text, merged_refs, new_seq

    async def _fetch_session_with_wake_retry(self) -> dict[str, Any]:
        kw = {
            "proxy_url": self.proxy_url,
            "on_cookie_refresh": self._handle_cookie_refresh,
            "sso_jar": self.sso_jar,
            "profile_dir": self.profile_dir,
            "on_sso_refresh": self._handle_sso_refresh,
        }
        try:
            return await asyncio.to_thread(fetch_session_info, self.cookies, **kw)
        except Exception as exc:
            if "retryable" not in str(exc).lower() or not self.vm_id:
                raise
            await self.wake()
            await asyncio.sleep(2.5)
            return await asyncio.to_thread(fetch_session_info, self.cookies, **kw)

    async def test(self) -> tuple[bool, str, str]:
        try:
            info = await self._fetch_session_with_wake_retry()
            self.vm_id = str(info.get("vm_id") or "")
            access = await asyncio.to_thread(
                fetch_access_token, self.cookies, proxy_url=self.proxy_url,
                on_cookie_refresh=self._handle_cookie_refresh,
                sso_jar=self.sso_jar, profile_dir=self.profile_dir,
                on_sso_refresh=self._handle_sso_refresh,
            )
            await asyncio.to_thread(fetch_hatch_token, self.cookies, access, self.vm_id, proxy_url=self.proxy_url)
            return True, f"Tersambung penuh · VM {self.vm_id}", self.vm_id
        except Exception as exc:
            return False, sanitize_error_text(str(exc)), self.vm_id

    # Smart Auto-Approve v2 (muse-deck v0.5.2 parity):
    # - Always allow_once (never standing allow_always)
    # - Never auto-click combined multi-item approval cards
    # - Allow explicit read-only connector lookups while blocking write/send/money/delete actions
    WRITE_OR_MONEY_KEYWORDS = (
        "pay", "bayar", "checkout", "order", "purchase", "beli", "subscribe",
        "langgan", "invoice", "tagihan", "transfer", "kirim", "send", "post",
        "publish", "upload", "share", "bagikan", "delete", "hapus", "remove",
        "credential", "password", "secret", "webhook",
    )
    AMBIGUOUS_COMM_KEYWORDS = ("email", "message", "pesan")
    READ_ONLY_VERBS = ("read", "baca", "list", "get", "check", "cek", "search", "cari", "inbox", "view", "lihat", "fetch")
    RISKY_KEYWORDS = WRITE_OR_MONEY_KEYWORDS + AMBIGUOUS_COMM_KEYWORDS

    def _is_multi_item_approval(self, row: dict[str, Any]) -> bool:
        if bool(row.get("combined")):
            return True
        items = row.get("items") or row.get("actions")
        return isinstance(items, list) and len(items) > 1

    def _is_read_only_comm_safe(self, row: dict[str, Any], text: str, method: str) -> bool:
        if any(k in text for k in self.WRITE_OR_MONEY_KEYWORDS):
            return False
        if row.get("read_only") is True or str(row.get("access_level") or "").lower() in ("read", "read_only"):
            return True
        if method and method not in ("GET", "HEAD"):
            return False
        return any(v in text for v in self.READ_ONLY_VERBS)

    def _approval_text_and_method(self, row: dict[str, Any]) -> tuple[str, str, str]:
        aid = str(row.get("approval_id") or "")
        text = " ".join(str(row.get(k) or "") for k in ("host", "path", "purpose_summary", "short_explanation", "action_description")).strip().lower()
        method = str(row.get("method") or row.get("http_method") or "").upper()
        return aid, text, method

    def _matches_default_safety(self, row: dict[str, Any], text: str, method: str) -> bool:
        if any(k in text for k in self.WRITE_OR_MONEY_KEYWORDS):
            return False
        if any(k in text for k in self.AMBIGUOUS_COMM_KEYWORDS) and not self._is_read_only_comm_safe(row, text, method):
            return False
        return not (method and method not in ("GET", "HEAD") and row.get("read_only") is not True)

    def _is_safe_approval_row(self, row: Any, skip_keywords: tuple[str, ...]) -> tuple[str, str] | None:
        if not isinstance(row, dict) or row.get("status") not in (None, "pending") or self._is_multi_item_approval(row):
            return None
        aid, text, method = self._approval_text_and_method(row)
        if not aid or not text:
            return None
        if skip_keywords is not self.RISKY_KEYWORDS:
            blocked = (method and method not in ("GET", "HEAD")) or any(k in text for k in skip_keywords)
            return None if blocked else (aid, text)
        return (aid, text) if self._matches_default_safety(row, text, method) else None

    def _approval_decision_body(self, row: Any, skip_keywords: tuple[str, ...]) -> tuple[str, dict[str, Any], dict[str, str]] | None:
        safe = self._is_safe_approval_row(row, skip_keywords)
        if safe is None:
            return None
        aid, text = safe
        kinds = [str(o.get("kind")) for o in (row.get("decision_options") or []) if isinstance(o, dict)]
        if kinds and "allow_once" not in kinds:
            return None
        body: dict[str, Any] = {"approval_id": aid, "decision": "allow_once", "notification_channel": "ui"}
        rev = row.get("message_revision")
        if isinstance(rev, (int, float)) and rev >= 0:
            body["expected_message_revision"] = rev
        return aid, body, {"host": str(row.get("host") or ""), "path": str(row.get("path") or ""), "summary": text[:200], "decision": "allow_once"}

    async def approve_pending(self, *, skip_keywords: tuple[str, ...] | None = None) -> list[dict]:
        """Auto-allow (single watcher per account): approve safe pending approvals once."""
        if self._approval_lock.locked():
            return []
        async with self._approval_lock:
            skip_keywords = skip_keywords or self.RISKY_KEYWORDS
            data = await self._gw_json("egress.approvals", body={}, timeout=10)
            rows = (data.get("pending_approvals") or data.get("pending") or []) if isinstance(data, dict) else []
            gw = await self._gw_live()
            approved: list[dict] = []
            for row in rows if isinstance(rows, list) else []:
                item = self._approval_decision_body(row, skip_keywords)
                if item is None:
                    continue
                aid, body, rec = item
                try:
                    await asyncio.to_thread(gw.call_json, "egress.approval.decide", path_params={"approval_id": aid}, body=body)
                    approved.append(rec)
                except Exception:
                    continue
            return approved

    async def direct_feature(self, action: str) -> dict:
        """Read Muse features straight over the gateway; no agent turn, no tokens."""
        methods = DIRECT_FEATURES.get(action)
        if not methods:
            raise MuseError(f"Aksi langsung tidak dikenal: {action}")
        gw = await self._gw_live()
        payloads: dict = {}
        errors: dict = {}
        for method in methods:
            try:
                payloads[method] = await asyncio.to_thread(gw.call_json, method, body={}, timeout=15)
            except Exception as exc:
                errors[method] = classify_error(str(exc))
        return {"action": action, "lines": summarize_direct(action, payloads),
                "errors": errors, "ok": bool(payloads)}

    async def voice_info(self) -> dict:
        """Read the agent's active Muse voice and available voice library."""
        active = await self._gw_json("voice.active", body={}, timeout=10)
        avail = await self._gw_json("voice.available", body={}, timeout=10)
        voices = avail.get("voices", []) if isinstance(avail, dict) else []
        return {"active": active if isinstance(active, dict) else {}, "voices": voices}

    async def set_active_voice(self, voice_id: str, voice_name: str = "") -> dict:
        """Persist a new active Muse voice on the account's VM."""
        body: dict[str, str] = {"voice_id": voice_id.strip()}
        if voice_name.strip():
            body["voice_name"] = voice_name.strip()
        res = await self._gw_json("voice.active.save", body=body, timeout=12)
        return res if isinstance(res, dict) else {"ok": True}

    async def speak(self, text: str, *, voice_id: str = "") -> bytes:
        """Synthesize natural speech using Muse's native /api/voice/speak (WAV 24kHz mono)."""
        clean = clean_text_for_speech(text)
        if not clean:
            raise MuseError("Teks untuk suara kosong.")
        body: dict[str, str] = {"text": clean}
        if voice_id.strip():
            body["voice_id"] = voice_id.strip()
        raw = json.dumps(body).encode("utf-8")
        status, data = await self._gw_raw("POST", "/api/voice/speak", raw, 25.0)
        if status >= 400 or not data:
            raise MuseError(f"Muse voice HTTP {status}: {data.decode('utf-8', 'replace')[:180]}")
        if data[:4] == b"RIFF":
            return data
        return pcm_l16_to_wav(data, sample_rate=24000, channels=1)

    async def read_vm_file(self, path: str) -> str:
        """Read a UTF-8 markdown file directly from the Muse VM root or memory/."""
        async def _op(gw: MuseGateway) -> str:
            chunks: list[bytes] = []
            offset = 0
            while offset < 512_000:
                res = await asyncio.to_thread(
                    gw.call_json, "fs.read", body={"path": path, "offset": offset, "len": 65536}, timeout=12
                )
                b64 = str((res or {}).get("data_base64") or "")
                if b64:
                    chunks.append(base64.b64decode(b64))
                if not res or res.get("eof", True) or not b64:
                    break
                offset += int(res.get("len") or 65536)
            return b"".join(chunks).decode("utf-8", "replace")
        return await self._with_gw_retry(_op)

    async def write_vm_file(self, path: str, text: str, *, append: bool = False) -> dict:
        raw = (text or "").encode("utf-8")
        res = await self._gw_json(
            "fs.write",
            body={
                "path": path,
                "data_base64": base64.b64encode(raw).decode("ascii"),
                "overwrite": not append,
                "append": append,
                "create_parent": True,
            },
            timeout=15,
        )
        return res if isinstance(res, dict) else {"ok": True, "path": path, "bytes": len(raw)}

    async def export_memory_zip(self, core_files: tuple[str, ...]) -> bytes:
        """Bundle core markdown files + memory/*.md daily logs into a downloadable ZIP."""
        gw = await self._gw_live()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for fn in core_files:
                try:
                    content = await self.read_vm_file(fn)
                    zf.writestr(fn, content)
                except Exception:
                    continue
            try:
                listing = await asyncio.to_thread(gw.call_json, "fs.list", body={"path": "memory"}, timeout=10)
                for entry in (listing or {}).get("entries", []):
                    name = str(entry.get("name") or "")
                    if entry.get("type") == "file" and name.endswith(".md") and "/" not in name and ".." not in name:
                        try:
                            zf.writestr(f"memory/{name}", await self.read_vm_file(f"memory/{name}"))
                        except Exception:
                            continue
            except Exception:
                pass
        return buf.getvalue()

    async def import_memory_files(self, files: dict[str, str], *, append: bool = False) -> dict:
        written: list[str] = []
        for path, content in files.items():
            await self.write_vm_file(path, content, append=append)
            written.append(path)
        reindexed = False
        try:
            gw = await self._gw_live()
            await asyncio.to_thread(gw.call_json, "memory.reindex", body={}, timeout=20)
            reindexed = True
        except Exception:
            pass
        return {"written": written, "reindexed": reindexed}

    async def get_permissions_panel(self) -> dict:
        perms = await self._gw_json("egress.permissions", body={}, timeout=10)
        approvals = await self._gw_json("egress.approvals", body={}, timeout=10)
        return {"permissions": perms, "approvals": approvals}

    async def set_hitl_mode(self, mode: str) -> dict:
        res = await self._gw_json("egress.permissions.hitl", body={"mode": mode}, timeout=10)
        return res if isinstance(res, dict) else {"ok": True}

    async def decide_approval(self, approval_id: str, decision: str = "allow_once") -> dict:
        body = {"approval_id": approval_id, "decision": decision, "notification_channel": "ui"}
        res = await self._gw_json("egress.approval.decide", path_params={"approval_id": approval_id}, body=body, timeout=10)
        return res if isinstance(res, dict) else {"ok": True}

    async def list_credentials(self) -> dict:
        return await self._gw_json("credentials.list", body={}, timeout=10)

    async def register_credential(
        self,
        name: str,
        domains: list[str],
        secret_value: str,
        *,
        placement: str = "bearer_header",
        header_or_param: str = "",
        key_name: str = "Authorization",
    ) -> dict:
        gw = await self._gw_live()
        if placement == "custom_header":
            place_obj: Any = {"custom_header": header_or_param.strip() or "X-API-Key"}
        elif placement == "query_param":
            place_obj = {"query_param": header_or_param.strip() or "api_key"}
        else:
            place_obj = "bearer_header"
        body = {
            "name": name.strip(),
            "domains": [d.strip() for d in domains if d.strip()],
            "credentials": [{"name": key_name.strip() or "Authorization", "value": secret_value, "placement": place_obj}],
        }
        res = await asyncio.to_thread(gw.call_json, "credentials.register", body=body, timeout=12)
        return res if isinstance(res, dict) else {"ok": True}

    async def delete_credential(self, name: str) -> dict:
        return await self._gw_json("credentials.delete", body={"name": name}, timeout=10)

    async def list_connectors(self) -> dict:
        return await self._gw_json("connectors.list", body={}, timeout=15)

    async def connector_action(self, connector_id: str, action: str) -> dict:
        gw = await self._gw_live()
        if action == "connect":
            try:
                info = await asyncio.to_thread(
                    gw.call_json, "connectors.connect_info", path_params={"id": connector_id}, body=None, timeout=12
                )
                act_obj = info.get("action") if isinstance(info, dict) else {}
                auth_url = str((act_obj or {}).get("url") or (info.get("url") if isinstance(info, dict) else "") or "")
                if auth_url.startswith("http"):
                    return {"ok": True, "auth_url": auth_url, "action_type": (act_obj or {}).get("type", "oauth"), "info": info}
            except Exception:
                pass
        method = "connectors.connect" if action == "connect" else "connectors.disconnect"
        res = await asyncio.to_thread(gw.call_json, method, path_params={"id": connector_id}, body={}, timeout=15)
        return res if isinstance(res, dict) else {"ok": True}

    async def browser_context(self) -> dict:
        return await self._gw_json("computer.context", body={}, timeout=10)

    async def browser_action(self, task_id: str, action: str) -> dict:
        method = {"takeover": "browser.takeover", "release": "browser.release", "stop": "browser.stop"}[action]
        return await self._gw_json(method, path_params={"task_id": task_id}, body={}, timeout=15)

    async def list_sessions(self) -> list[dict]:
        """List Main chat and Side chats straight from the agent's Muse VM."""
        raw = await self._gw_json("sessions.list", body=None, timeout=12)
        items = raw.get("sessions", []) if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
        out = [n for n in (_normalize_session_item(s) for s in items) if n is not None]
        out.sort(key=lambda x: (0 if x["is_primary"] else 1, 0 if x["pinned"] else 1, -x["updated_at"]))
        return out

    async def create_side_chat(self, title: str = "") -> str:
        """Start a fresh persistent Side chat session on the agent's Muse VM."""
        async def _op(gw: MuseGateway) -> str:
            sid = await asyncio.to_thread(_start_fresh_session, gw)
            if not sid:
                raise MuseError("Gagal membuat side chat baru di VM Muse.")
            clean_title = (title or "").strip()[:80]
            if clean_title:
                try:
                    await asyncio.to_thread(
                        gw.call_json, "session.rename", body={"session_id": sid, "title": clean_title}, timeout=10
                    )
                except Exception:
                    pass
            return sid
        return await self._with_gw_retry(_op)

    async def rename_side_chat(self, session_id: str, title: str) -> dict:
        res = await self._gw_json(
            "session.rename", body={"session_id": session_id, "title": (title or "").strip()[:80]}, timeout=10
        )
        return res if isinstance(res, dict) else {"ok": True}

    async def delete_side_chat(self, session_id: str) -> dict:
        async def _op(gw: MuseGateway) -> str:
            try:
                await asyncio.to_thread(
                    gw.call_json, "session.delete", body={"method": "/api/session/delete", "session_id": session_id}, timeout=12
                )
                return "delete"
            except Exception as exc:
                msg = str(exc).lower()
                if _is_ws_transport_error(exc) or not any(k in msg for k in ("404", "405", "not found", "unknown", "disabled")):
                    raise
                await asyncio.to_thread(
                    gw.call_json, "session.archive", body={"method": "/api/session/archive", "session_id": session_id}, timeout=12
                )
                return "archive"
        mode = await self._with_gw_retry(_op)
        self._session_seq.pop(session_id, None)
        self._seen_media_by_session.pop(session_id, None)
        return {"ok": True, "session_id": session_id, "mode": mode}

    def is_tunnel_open(self) -> bool:
        return self._gw is not None and not getattr(self._gw, "_dead", False)

    async def call_peer_json(self, method: str, **kwargs: Any) -> Any:
        """Call a Trusted Network (peers.*/peerSpaces.*) RPC with peer_status_starting retry."""
        for attempt in range(3):
            try:
                return await self._gw_json(method, **kwargs)
            except Exception as exc:
                msg = str(exc).lower()
                if attempt < 2 and "peer_status_starting" in msg:
                    await asyncio.sleep(2.0)
                    continue
                raise

    async def list_vm_files(self, path: str = "") -> list[dict]:
        res = await self._gw_json("fs.list", body={"path": path}, timeout=12)
        if isinstance(res, dict):
            return list(res.get("entries") or res.get("files") or [])
        return list(res) if isinstance(res, list) else []

    async def delete_vm_file(self, path: str) -> dict:
        res = await self._gw_json("fs.delete", body={"path": path}, timeout=12)
        return res if isinstance(res, dict) else {"ok": True}

    async def search_memory(self, query: str, limit: int = 12) -> dict:
        res = await self._gw_json(
            "memory.search", body={"query": (query or "").strip()[:300], "limit": max(1, min(limit, 50))}, timeout=15
        )
        return res if isinstance(res, dict) else {"results": res if isinstance(res, list) else []}

    async def consolidate_memory(self) -> dict:
        res = await self._gw_json("memory.consolidate", body={}, timeout=25)
        return res if isinstance(res, dict) else {"ok": True}

    async def reindex_memory(self) -> dict:
        res = await self._gw_json("memory.reindex", body={}, timeout=25)
        return res if isinstance(res, dict) else {"ok": True}

    async def _call_optional(self, gw: MuseGateway, method: str, **kwargs: Any) -> Any:
        try:
            return await asyncio.to_thread(gw.call_json, method, **kwargs)
        except Exception:
            return None

    async def get_vm_health_bundle(self) -> dict:
        async def _op(gw: MuseGateway) -> dict:
            health = await asyncio.to_thread(gw.call_json, "vm.health", body=None, timeout=10)
            enroll = await self._call_optional(gw, "vm.enrollment_health", body=None, timeout=10)
            return {"health": health, "enrollment": enroll}
        return await self._with_gw_retry(_op)

    async def get_vm_activity(self, limit: int = 25) -> dict:
        async def _op(gw: MuseGateway) -> dict:
            act = await self._call_optional(gw, "activity.list", query={"limit": limit}, timeout=12)
            if act is None:
                act = await self._call_optional(gw, "activity.list", body=None, timeout=12)
            cfg = await self._call_optional(gw, "config.get", body=None, timeout=10)
            return {"activity": act, "config": cfg}
        return await self._with_gw_retry(_op)

    async def get_subagents_state(self) -> dict:
        async def _op(gw: MuseGateway) -> dict:
            items = await self._call_optional(gw, "subagents.list", body=None, timeout=10)
            status = await self._call_optional(gw, "subagents.status", body=None, timeout=10)
            return {"subagents": items, "status": status}
        return await self._with_gw_retry(_op)

    async def get_permissions_full(self) -> dict:
        base = await self.get_permissions_panel()
        async def _op(gw: MuseGateway) -> dict:
            active = await self._call_optional(gw, "egress.permissions.active", body=None, timeout=10)
            history = await self._call_optional(gw, "egress.approvals.history", body=None, timeout=10)
            return {"active": active, "history": history}
        extra = await self._with_gw_retry(_op)
        return {**base, **extra}

    async def revoke_permission(self, payload: dict) -> dict:
        res = await self._gw_json("egress.permissions.revoke", body=payload, timeout=12)
        return res if isinstance(res, dict) else {"ok": True}

    async def reset_permissions(self) -> dict:
        res = await self._gw_json("egress.permissions.reset", body={}, timeout=12)
        return res if isinstance(res, dict) else {"ok": True}

    async def connector_reconnect(self, connector_id: str) -> dict:
        res = await self._gw_json("connectors.reconnect", path_params={"id": connector_id}, body={}, timeout=15)
        return res if isinstance(res, dict) else {"ok": True}

    async def connector_accounts(self, connector_id: str) -> dict:
        res = await self._gw_json("connectors.accounts", path_params={"id": connector_id}, body=None, timeout=12)
        return res if isinstance(res, dict) else {"accounts": res if isinstance(res, list) else []}

    async def list_vm_skills(self) -> dict:
        res = await self._gw_json("skills.list", body=None, timeout=12)
        return res if isinstance(res, dict) else {"skills": res if isinstance(res, list) else []}

    async def set_vm_skill_disabled(self, skill_id: str, disabled: bool) -> dict:
        body = {"skill_id": skill_id, "name": skill_id, "disabled": bool(disabled)}
        res = await self._gw_json("skills.set_disabled", body=body, timeout=12)
        return res if isinstance(res, dict) else {"ok": True}

    async def list_vm_goals(self) -> dict:
        res = await self._gw_json("goals.list", body=None, timeout=12)
        return res if isinstance(res, dict) else {"goals": res if isinstance(res, list) else []}

    async def delete_vm_goal(self, goal_id: str) -> dict:
        res = await self._gw_json("goals.delete", path_params={"id": goal_id}, body=None, timeout=12)
        return res if isinstance(res, dict) else {"ok": True}

    async def list_vm_tasks(self) -> dict:
        async def _op(gw: MuseGateway) -> dict:
            tasks = await asyncio.to_thread(gw.call_json, "tasks.list", body=None, timeout=12)
            runs = await self._call_optional(gw, "tasks.runs", body={}, timeout=10)
            return {"tasks": tasks, "runs": runs}
        return await self._with_gw_retry(_op)

    async def act_vm_task(self, job_id: str, action: str) -> dict:
        method = {"run": "tasks.run", "pause": "tasks.pause", "resume": "tasks.resume", "delete": "tasks.delete"}[action]
        body = {"job_id": job_id} if action == "run" else None
        res = await self._gw_json(method, path_params={"job_id": job_id}, body=body, timeout=15)
        return res if isinstance(res, dict) else {"ok": True}

    async def fetch_session_history(
        self, session_id: str, *, limit: int = 50, agent_id: str = "", agent_name: str = "Muse", room_id: str = ""
    ) -> list[dict]:
        """Convert Muse VM /chat/history events for a session into display message dicts (incl. media)."""
        hist = await self._gw_json(
            "chat.history", query={"session_id": session_id, "limit": min(max(limit, 1), 100)}, timeout=15
        )
        msgs: list[dict] = []
        pending_atts: list[dict] = []
        for ev in extract_history_events(hist):
            msg, pending_atts = _vm_event_to_msg(ev, session_id, agent_id, agent_name, room_id, pending_atts, len(msgs))
            if msg is not None:
                msgs.append(msg)
        if pending_atts and msgs and msgs[-1]["sender_kind"] == "muse":
            msgs[-1]["attachments"] = list(msgs[-1].get("attachments") or []) + pending_atts
        return msgs

    async def fetch_native_identity(self) -> dict[str, Any]:
        """Read native agent name (+ optional avatar dict) from VM /identity and IDENTITY.md."""
        ident = await self._with_gw_retry(
            lambda gw: self._call_optional(gw, "identity", body={}, timeout=10)
        )
        ident_dict = ident if isinstance(ident, dict) else {}
        name = extract_native_agent_name(ident_dict)
        if not name:
            try:
                md = await self.read_vm_file("IDENTITY.md")
                name = extract_native_agent_name(ident_dict, md)
            except Exception:
                pass
        return {"name": name, "identity": ident_dict}

    async def warm(self, session_id: str = "") -> bool:
        """Speculatively warm the Noise tunnel and cached baseline seq (0 tokens)."""
        try:
            gw = await self._gw_live()
            if session_id:
                await self._baseline_for(gw, session_id)
            return True
        except Exception:
            return False

    async def _merge_extra_avatar_targets(self, gw: MuseGateway, targets: list[tuple[str, str]]) -> list[tuple[str, str]]:
        if len(targets) >= 2:
            return targets
        extra_v = await self._call_optional(gw, "avatar.videos", body=None, timeout=10)
        if not isinstance(extra_v, dict):
            return targets
        seen_k = {k for k, _ in targets}
        sub = extra_v.get("avatar") if isinstance(extra_v.get("avatar"), dict) else extra_v
        return targets + [(k, p) for k, p in _avatar_video_targets(sub) if k not in seen_k]

    async def _fetch_avatar_bundle_once(self, gw: MuseGateway) -> tuple[bytes, str, dict[str, bytes]]:
        ident = await asyncio.to_thread(gw.call_json, "identity", body=None, timeout=12)
        av = ident.get("avatar") if isinstance(ident, dict) and isinstance(ident.get("avatar"), dict) else {}
        rel = str(av.get("image_path") or av.get("darkmode_image_path") or "").strip()
        if not rel:
            raise MuseError("Akun ini belum memiliki avatar aktif di muse.ai.")
        self._last_native_name = extract_native_agent_name(ident)
        targets = await self._merge_extra_avatar_targets(gw, _avatar_video_targets(av))
        img_bytes, img_name = await asyncio.to_thread(gw.download_media, rel, timeout=30.0)
        videos = await asyncio.to_thread(_download_avatar_videos, gw, targets)
        return img_bytes, img_name, videos

    async def fetch_native_avatar_bundle(self) -> tuple[bytes, str, dict[str, bytes]]:
        """Download active native avatar image + interactive MP4 state videos from Muse VM /identity."""
        return await self._with_gw_retry(self._fetch_avatar_bundle_once)

    async def fetch_native_avatar(self) -> tuple[bytes, str]:
        """Download the account's active native avatar image straight from Muse VM /identity."""
        img_bytes, img_name, _videos = await self.fetch_native_avatar_bundle()
        return img_bytes, img_name

    async def wake(self) -> tuple[bool, str]:
        try:
            if not self.vm_id:
                info = await asyncio.to_thread(
                    fetch_session_info, self.cookies, proxy_url=self.proxy_url,
                    on_cookie_refresh=self._handle_cookie_refresh,
                    sso_jar=self.sso_jar, profile_dir=self.profile_dir,
                    on_sso_refresh=self._handle_sso_refresh,
                )
                self.vm_id = str(info.get("vm_id") or "")
            access = await asyncio.to_thread(
                fetch_access_token, self.cookies, proxy_url=self.proxy_url,
                on_cookie_refresh=self._handle_cookie_refresh,
                sso_jar=self.sso_jar, profile_dir=self.profile_dir,
                on_sso_refresh=self._handle_sso_refresh,
            )
            ok = await asyncio.to_thread(wake_vm, self.cookies, access, self.vm_id, proxy_url=self.proxy_url)
            return ok, (f"Wake terkirim ke VM {self.vm_id}" if ok else "Gagal mengirim wake")
        except Exception as exc:
            return False, sanitize_error_text(str(exc))

    async def _baseline_for(self, gw: MuseGateway, sid: str) -> tuple[str, int]:
        if sid and sid in self._session_seq:
            return sid, self._session_seq[sid]
        try:
            hist_before = await asyncio.to_thread(
                gw.call_json, "chat.history", query={"session_id": sid, "limit": 20} if sid else {"limit": 20}
            )
        except Exception as exc:
            if not (sid and _is_missing_session_error(exc)):
                raise
            self._session_seq.pop(sid, None)
            sid = await asyncio.to_thread(_start_fresh_session, gw)
            hist_before = await asyncio.to_thread(
                gw.call_json, "chat.history", query={"session_id": sid, "limit": 20} if sid else {"limit": 20}
            )
        events_before = extract_history_events(hist_before)
        baseline = max((event_seq(e) for e in events_before), default=0)
        if sid:
            media_evs = [e for e in events_before if is_assistant_media_event(e)]
            self._seen_media_by_session.setdefault(sid, set()).update(self._collect_refs(media_evs))
        return sid, baseline

    async def _run_reply_transport(
        self,
        gw: MuseGateway,
        sid: str,
        baseline: int,
        body: dict[str, Any],
        on_delta: Callable[[str], None] | None,
        cancel_event: asyncio.Event | None,
        timeout: float,
        on_activity: Callable[[dict[str, str]], None] | None = None,
    ) -> tuple[str, list[str], int]:
        if hasattr(gw, "stream_reply"):
            loop = asyncio.get_running_loop()
            delta_cb = (lambda t: loop.call_soon_threadsafe(on_delta, t)) if on_delta else None
            act_cb = (lambda s: loop.call_soon_threadsafe(on_activity, s)) if on_activity else None
            import inspect as _inspect

            stream_kwargs: dict[str, Any] = {
                "after_seq": baseline,
                "on_delta": delta_cb,
                "is_cancelled": (lambda: bool(cancel_event and cancel_event.is_set())),
                "timeout": timeout,
            }
            if act_cb is not None and "on_activity" in _inspect.signature(gw.stream_reply).parameters:
                stream_kwargs["on_activity"] = act_cb
            try:
                streamed = await asyncio.to_thread(gw.stream_reply, sid, body, **stream_kwargs)
            except Exception as exc:
                if _is_missing_session_error(exc):
                    raise
                log.debug("chat.subscribe failed, falling back to poll: %s", exc)
                streamed = None
            if streamed is not None and (streamed[0] or streamed[1]):
                return streamed
            if streamed is not None and cancel_event and cancel_event.is_set():
                return streamed
        else:
            await asyncio.to_thread(gw.fire_json, "chat.stream", body=body)
        text, refs = await self._poll_history(gw, sid, baseline, on_delta, cancel_event, timeout)
        return text, refs, baseline

    def _remember_session_progress(self, sid: str, baseline: int, last_seq: int, refs: list[str]) -> None:
        if not sid:
            return
        self._session_seq[sid] = max(self._session_seq.get(sid, 0), baseline, last_seq)
        if refs:
            self._seen_media_by_session.setdefault(sid, set()).update(refs)

    async def _merge_trailing_widgets(
        self,
        gw: Any,
        sid: str,
        text: str,
        refs: list[str],
        last_seq: int,
        on_delta: Callable[[str], None] | None = None,
    ) -> tuple[str, list[str], int]:
        """Fetch one quick trailing history snapshot to capture follow-up widget option bubbles."""
        if not sid or "[PILIHAN-MUSE]" in (text or ""):
            return text, refs, last_seq
        await asyncio.sleep(0.45)
        try:
            hist = await asyncio.to_thread(gw.call_json, "chat.history", query={"session_id": sid, "limit": 8})
        except Exception:
            return text, refs, last_seq
        merged_refs = list(refs)
        parts = [text.strip()] if text.strip() else []
        max_seq = last_seq
        for ev in extract_history_events(hist):
            seq = event_seq(ev)
            if seq <= last_seq:
                continue
            if seq > max_seq:
                max_seq = seq
            if is_assistant_media_event(ev):
                for r in event_resources(ev):
                    if r not in merged_refs:
                        merged_refs.append(r)
            if is_assistant_reply(ev) and _event_has_option_widget(ev):
                wtxt = event_text(ev)
                if wtxt and wtxt not in "\n\n".join(parts):
                    parts.append(wtxt)
        merged_text = "\n\n".join(p for p in parts if p).strip()
        if merged_text != text and on_delta:
            on_delta(merged_text)
        return merged_text, merged_refs, max_seq

    async def _reply_once(
        self,
        prompt: str,
        *,
        session_id: str,
        attachments: list[dict[str, Any]] | None,
        on_delta: Callable[[str], None] | None,
        cancel_event: asyncio.Event | None,
        timeout: float,
        on_activity: Callable[[dict[str, str]], None] | None = None,
    ) -> ReplyResult:
        gw = await self._gw_live()
        sid = session_id or await asyncio.to_thread(_start_fresh_session, gw)
        sid, baseline = await self._baseline_for(gw, sid)
        items = await asyncio.to_thread(
            prepare_stream_items, prompt, attachments, lambda rel, data: self._upload_once(gw, rel, data)
        )
        body: dict[str, Any] = {"items": items, "node_id": "", "capabilities": {}}
        if sid:
            body["session_id"] = sid
        try:
            text, refs, last_seq = await self._run_reply_transport(gw, sid, baseline, body, on_delta, cancel_event, timeout, on_activity=on_activity)
        except Exception as exc:
            if not (sid and _is_missing_session_error(exc)):
                raise
            self._session_seq.pop(sid, None)
            sid = await asyncio.to_thread(_start_fresh_session, gw)
            body["session_id"] = sid
            baseline = 0
            text, refs, last_seq = await self._run_reply_transport(gw, sid, baseline, body, on_delta, cancel_event, timeout, on_activity=on_activity)
        if text or refs:
            self._remember_session_progress(sid, baseline, last_seq, refs)
        return ReplyResult(
            ok=bool(text or refs),
            text=text or ("(Media dikirim oleh Muse)" if refs else ""),
            error="" if (text or refs) else "Muse tidak membalas.",
            session_id=sid,
            baseline_seq=max(baseline, last_seq),
            media_refs=tuple(refs),
        )

    async def reply(
        self,
        prompt: str,
        *,
        session_id: str = "",
        room_title: str = "Majelis Muse",
        attachments: list[dict[str, Any]] | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_activity: Callable[[dict[str, str]], None] | None = None,
        cancel_event: asyncio.Event | None = None,
        timeout: float = 210.0,
    ) -> ReplyResult:
        async with self._lock:
            for attempt in range(2):
                try:
                    return await self._reply_once(
                        prompt,
                        session_id=session_id,
                        attachments=attachments,
                        on_delta=on_delta,
                        on_activity=on_activity,
                        cancel_event=cancel_event,
                        timeout=timeout,
                    )
                except Exception as exc:
                    self._drop_gw()
                    if attempt == 0 and not (cancel_event and cancel_event.is_set()):
                        await self.wake()
                        await asyncio.sleep(1.5)
                        continue
                    return ReplyResult(ok=False, error=sanitize_error_text(str(exc))[:300])
        return ReplyResult(ok=False, error="Gagal menghubungi VM Muse.")

    def _collect_refs(self, events: list[dict[str, Any]]) -> list[str]:
        refs: list[str] = []
        for ev in events:
            for ref in event_resources(ev):
                if ref not in refs:
                    refs.append(ref)
        return refs

    def _snapshot_from_history(self, hist: Any, baseline: int) -> tuple[str, list[str]]:
        events = [e for e in extract_history_events(hist) if event_seq(e) > baseline]
        text_evs = [e for e in events if is_assistant_reply(e)]
        media_evs = [e for e in events if is_assistant_media_event(e)]
        current = "\n\n".join(t for t in (event_text(e) for e in text_evs) if t).strip()
        return current, self._collect_refs(media_evs)

    def _history_completed(self, hist: Any, baseline: int) -> bool:
        text_evs = [e for e in extract_history_events(hist) if event_seq(e) > baseline and is_assistant_reply(e)]
        return bool(text_evs) and all(is_event_completed(e) for e in text_evs)

    async def _poll_history(
        self,
        gw: MuseGateway,
        sid: str,
        baseline: int,
        on_delta: Callable[[str], None] | None,
        cancel_event: asyncio.Event | None,
        timeout: float,
    ) -> tuple[str, list[str]]:
        deadline = time.monotonic() + timeout
        last_text, last_refs, last_change = "", [], time.monotonic()
        query = {"session_id": sid, "limit": 30} if sid else {"limit": 30}
        interval = 0.25
        while time.monotonic() < deadline:
            if cancel_event and cancel_event.is_set():
                return last_text or "(Dihentikan)", last_refs
            await asyncio.sleep(interval)
            self._last_used = time.monotonic()
            hist = await asyncio.to_thread(gw.call_json, "chat.history", query=query)
            current, refs = self._snapshot_from_history(hist, baseline)
            if current != last_text or refs != last_refs:
                if on_delta and current:
                    on_delta(current)
                last_text, last_refs, last_change, interval = current, refs, time.monotonic(), 0.25
            if (current or refs) and self._history_completed(hist, baseline):
                return last_text, last_refs
            if (last_text or last_refs) and (time.monotonic() - last_change) >= 2.5:
                break
            interval = min(1.5, interval * 1.45)
        return last_text, last_refs

    async def download_media(self, ref: str) -> tuple[bytes, str]:
        async with self._lock:
            return await self._with_gw_retry(lambda gw: asyncio.to_thread(gw.download_media, ref))

    async def _download_new_refs(self, gw: MuseGateway, refs: list[str], seen: set[str]) -> list[tuple[bytes, str]]:
        out: list[tuple[bytes, str]] = []
        for ref in refs:
            if ref in seen:
                continue
            seen.add(ref)
            try:
                out.append(await asyncio.to_thread(gw.download_media, ref))
            except Exception:
                continue
        return out

    async def fetch_recent_media(self, sid: str = "", *, already_seen: set[str] | None = None) -> list[tuple[bytes, str]]:
        """Pull recent generated images/videos directly from Muse VM history without sending a new prompt."""
        seen = set(already_seen or ())
        async with self._lock:
            gw = await self._gw_live()
            hist = await asyncio.to_thread(
                gw.call_json, "chat.history", query={"session_id": sid, "limit": 25} if sid else {"limit": 25}
            )
            assistant_evs = [e for e in extract_history_events(hist) if is_assistant_media_event(e)]
            return await self._download_new_refs(gw, self._collect_refs(assistant_evs), seen)

    async def _poll_late_media_once(self, query: dict, baseline: int, seen: set[str], sid: str) -> list[tuple[bytes, str]]:
        async with self._lock:
            gw = await self._gw_live()
            hist = await asyncio.to_thread(gw.call_json, "chat.history", query=query)
            _, refs = self._snapshot_from_history(hist, baseline)
            downloaded = await self._download_new_refs(gw, refs, seen)
            if sid and refs:
                self._seen_media_by_session.setdefault(sid, set()).update(seen)
            return downloaded

    async def poll_late_media(
        self,
        sid: str,
        baseline: int,
        already_seen: set[str],
        *,
        window_seconds: float = 45.0,
    ) -> list[tuple[bytes, str]]:
        """Poll for late-rendered images/videos (up to 300s for video jobs) with adaptive backoff."""
        deadline = time.monotonic() + window_seconds
        seen = set(already_seen) | set(self._seen_media_by_session.get(sid, set()) if sid else ())
        step = 5.0
        query = {"session_id": sid, "limit": 25} if sid else {"limit": 25}
        while time.monotonic() < deadline:
            await asyncio.sleep(step)
            step = min(12.0, step + 1.5)
            try:
                downloaded = await self._poll_late_media_once(query, baseline, seen, sid)
                if downloaded:
                    return downloaded
            except Exception:
                return []
        return []

    async def close(self) -> None:
        self._drop_gw()


REFERRAL_CANDIDATE_PATHS = (
    "/api/hatch/invite",
    "/api/hatch/feature-invites",
    "/api/referrals", "/api/referral", "/api/invite", "/api/invites",
    "/api/account/referral", "/api/referral-code", "/api/invite-code",
    "/api/referrals/me", "/api/invite/me", "/api/account/invite",
    "/api/settings/referral", "/api/settings/invite", "/api/usage/referral",
    "/api/subscription/referral", "/api/profile/referral", "/api/me/referral",
    "/api/me/invite", "/api/account", "/api/settings", "/api/me", "/api/user",
    "/api/billing", "/api/subscription", "/referrals", "/invite", "/settings/general",
)
_REFERRAL_REWARD_RE = re.compile(r"(\d+\s*(?:billion|million|rb|jt|b|m)\s*(?:muse\s*)?tokens?)", re.I)
_REFERRAL_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{3,31}$")
_REFERRAL_REJECT_WORDS = frozenset({
    "ok", "true", "false", "null", "none", "error", "failed", "failure",
    "success", "pending", "unknown", "invalid", "invalid_request",
    "unauthorized", "forbidden", "not_found", "rate_limited", "timeout",
})


def _valid_referral_code(key: str, value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or not _REFERRAL_CODE_RE.match(s) or s.lower() in _REFERRAL_REJECT_WORDS:
        return None
    # Generic "code" keys must not match error/status strings unless no error envelope exists.
    if key == "code" and not any(ch.isdigit() or ch.isupper() for ch in s):
        return None
    return s


def _extract_referral_scalar(lk: str, value: Any, found: dict[str, Any]) -> bool:
    if lk == "has_redeemed_invite_code" and isinstance(value, bool):
        found["has_redeemed_invite_code"] = value
        return True
    if lk == "invite_link" and isinstance(value, str) and value.startswith("http"):
        found.setdefault("invite_link", value.strip())
        return True
    return False


def _extract_referral_meta(lk: str, value: Any, found: dict[str, Any]) -> bool:
    if lk in ("uses_left", "uses_remaining", "remaining", "remaining_uses", "invites_left"):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            found.setdefault("uses_left", int(value))
        return True
    if lk in ("reward", "reward_text", "offer") and isinstance(value, str) and value.strip():
        found.setdefault("reward", value.strip())
        return True
    if lk == "subtitle" and isinstance(value, str) and "reward" not in found:
        m = _REFERRAL_REWARD_RE.search(value)
        if m:
            found["reward"] = m.group(1).strip()
        return True
    return _extract_referral_scalar(lk, value, found)


def _walk_referral_entry(key: str, value: Any, found: dict[str, Any]) -> None:
    lk = str(key).lower()
    if lk in ("invite_code", "referral_code", "code"):
        valid = _valid_referral_code(lk, value)
        if valid:
            found.setdefault("code", valid)
        return
    if _extract_referral_meta(lk, value, found):
        return
    _walk_referral(value, found)


def _walk_referral_dict(node: dict[str, Any], found: dict[str, Any]) -> None:
    has_err = any(k in node for k in ("error", "detail"))
    has_explicit = any(k in node for k in ("invite_code", "referral_code"))
    if has_err and not has_explicit:
        return
    for key, value in node.items():
        _walk_referral_entry(key, value, found)


def _walk_referral(node: Any, found: dict[str, Any]) -> None:
    if isinstance(node, dict):
        _walk_referral_dict(node, found)
    elif isinstance(node, list):
        for item in node:
            _walk_referral(item, found)


def parse_referral_payload(payload: Any) -> dict | None:
    """Extract a validated invite code and optional uses/reward/redeem metadata."""
    found: dict[str, Any] = {}
    _walk_referral(payload, found)
    return found if (found.get("code") or "has_redeemed_invite_code" in found) else None


_REDEEM_REASON_MESSAGES = {
    "invalid": "Kode invite tidak valid.",
    "used_up": "Kode invite sudah habis batas pemakaiannya.",
    "revoked": "Kode invite sudah dicabut.",
    "already_redeemed": "Akun ini sudah pernah redeem invite code sebelumnya.",
    "window_expired": "Batas waktu 48 jam sejak bergabung untuk redeem kode sudah lewat.",
    "rate_limited": "Terlalu banyak percobaan redeem. Coba lagi nanti.",
    "unavailable": "Layanan redeem invite sedang tidak tersedia di muse.ai.",
}


def _parse_redeem_response(r: Any, clean: str) -> dict[str, Any]:
    try:
        data = r.json() if r.text else {}
    except Exception:
        data = {}
    if r.status_code == 200 and isinstance(data, dict) and data.get("success") is True:
        return {
            "ok": True, "code": clean,
            "redemption_status": str(data.get("redemptionStatus") or "redeemed"),
            "already_redeemed": False,
            "message": "Invite code berhasil di-redeem! Bonus token segera masuk.",
        }
    reason = str((data or {}).get("reason") or "unknown").lower() if isinstance(data, dict) else "unknown"
    detail = str((data or {}).get("detail") or "").strip()[:200] if isinstance(data, dict) else ""
    msg = _REDEEM_REASON_MESSAGES.get(reason, detail or f"Gagal redeem invite code (HTTP {r.status_code}, {reason}).")
    return {"ok": False, "code": clean, "reason": reason, "already_redeemed": reason == "already_redeemed", "message": msg}


def redeem_invite_code(
    cookies: str,
    code: str,
    *,
    proxy_url: str = "",
    region: str = "US",
    on_cookie_refresh: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Redeem a Muse invite code via POST /api/hatch/invite-code/redeem."""
    clean = (code or "").strip().upper()
    if not clean or not _REFERRAL_CODE_RE.match(clean):
        raise ValueError("Format kode invite tidak valid (4-32 karakter alfanumerik).")
    r = _request_with_retry(
        "POST",
        "https://muse.ai/api/hatch/invite-code/redeem",
        headers=_headers(cookies, region=region),
        proxies=_proxies(proxy_url),
        json={"code": clean, "supportsRedemptionStatus": True},
        timeout=20,
    )
    if r.status_code == 200:
        _apply_cookie_refresh(cookies, r, on_cookie_refresh)
    if r.status_code in (401, 403):
        raise MuseError(f"Sesi Muse kedaluwarsa/ditolak (HTTP {r.status_code}).")
    return _parse_redeem_response(r, clean)


def fetch_referral_direct(
    cookies: str,
    *,
    proxy_url: str = "",
    region: str = "US",
    on_cookie_refresh: Callable[[str], None] | None = None,
) -> dict | None:
    """Invite code straight from muse.ai with the account cookie; refreshes Set-Cookie."""
    for path in REFERRAL_CANDIDATE_PATHS:
        try:
            r = _request_with_retry(
                "GET", f"https://muse.ai{path}",
                headers=_headers(cookies, region=region), proxies=_proxies(proxy_url), timeout=12,
            )
        except Exception:
            continue
        if r.status_code != 200:
            continue
        _apply_cookie_refresh(cookies, r, on_cookie_refresh)
        try:
            parsed = parse_referral_payload(r.json())
        except Exception:
            continue
        if parsed:
            parsed["source"] = f"direct:{path}"
            return parsed
    return None


def _probe_json_result(cookies: str, r: Any, entry: dict[str, Any], on_cookie_refresh: Callable[[str], None] | None) -> None:
    _apply_cookie_refresh(cookies, r, on_cookie_refresh)
    ctype = entry["content_type"]
    if "json" not in ctype:
        entry["note"] = "Bukan JSON (kemungkinan HTML SPA)"
        return
    try:
        parsed = parse_referral_payload(r.json())
    except Exception:
        entry["note"] = "JSON tidak valid"
        return
    entry["matched_code"] = bool(parsed)
    entry["note"] = "Kode referral ditemukan" if parsed else "JSON OK, field referral tidak ada"


def _probe_one_referral_path(
    path: str, cookies: str, proxy_url: str, region: str, on_cookie_refresh: Callable[[str], None] | None
) -> dict[str, Any]:
    entry: dict[str, Any] = {"path": path, "status": 0, "content_type": "", "matched_code": False, "note": ""}
    try:
        r = _request_with_retry(
            "GET", f"https://muse.ai{path}",
            headers=_headers(cookies, region=region), proxies=_proxies(proxy_url), timeout=8,
        )
    except Exception as exc:
        entry["note"] = sanitize_error_text(str(exc))[:120]
        return entry
    entry["status"] = int(r.status_code)
    entry["content_type"] = str(r.headers.get("content-type") or "").split(";")[0].strip().lower()
    if r.status_code == 200:
        _probe_json_result(cookies, r, entry, on_cookie_refresh)
    elif r.status_code in (401, 403):
        entry["note"] = "Ditolak / sesi perlu diperbarui"
    elif r.status_code == 404:
        entry["note"] = "Tidak ada endpoint"
    return entry


def probe_referral_paths(
    cookies: str,
    *,
    proxy_url: str = "",
    region: str = "US",
    on_cookie_refresh: Callable[[str], None] | None = None,
) -> list[dict[str, Any]]:
    """Read-only endpoint probe returning HTTP status/content-type without leaking cookies or bodies."""
    return [_probe_one_referral_path(p, cookies, proxy_url, region, on_cookie_refresh) for p in REFERRAL_CANDIDATE_PATHS]
