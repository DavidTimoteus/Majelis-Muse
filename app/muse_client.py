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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.muse_cookies import merge_cookie_updates, parse_cookies
from app.muse_noise import NoiseXXSession
from app.muse_proto import get_proto_classes
from app.proxy_utils import (
    accept_language_for_region,
    build_curl_proxies,
    build_ws_curl_options,
    detect_region_lock_text,
    sanitize_error_text,
)

log = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)
GATEWAY_HOST = "hatch.metaaivm.com"
HATCH_APP_ID = "hatch-web"
IDLE_CLOSE_SECONDS = 200.0
INLINE_IMAGE_MAX_BYTES = 3_500_000
RETRYABLE_HTTP = (429, 502, 503, 504)
_SANDBOX_RE = re.compile(r"sandbox://([^\s\"'<>)\]]+)")
_MEDIA_RAW_RE = re.compile(r"/media/raw/([^\s\"'<>)\]]+)")

ROUTES: dict[str, dict[str, str]] = {
    "chat.history": {"http": "GET", "path": "/chat/history"},
    "chat.stream": {"http": "POST", "path": "/chat/stream"},
    "chat.cancel": {"http": "POST", "path": "/chat/cancel"},
    "session.start": {"http": "POST", "path": "/session/start"},
    "vm.health": {"http": "GET", "path": "/health"},
    "fs.write": {"http": "POST", "path": "/fs/write"},
    "egress.approvals": {"http": "GET", "path": "/approvals"},
    "egress.approval.decide": {"http": "POST", "path": "/approvals/{approval_id}/decide"},
    "goals.list": {"http": "GET", "path": "/api/goals"},
    "tasks.list": {"http": "GET", "path": "/api/tasks"},
    "identity": {"http": "GET", "path": "/api/identity"},
    "sessions.list": {"http": "GET", "path": "/api/session/list"},
    "skills.list": {"http": "GET", "path": "/api/skills"},
    "connectors.list": {"http": "GET", "path": "/connectors"},
    "chat.unread_count": {"http": "GET", "path": "/chat/unread-count"},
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


def summarize_direct(action: str, payloads: dict) -> list[str]:
    """Flatten gateway payloads into short owner-readable lines."""
    lines: list[str] = []
    for method, data in payloads.items():
        if isinstance(data, dict):
            items = None
            for key in ("goals", "tasks", "sessions", "skills", "connectors", "items", "data"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
            if items is not None:
                lines.append(f"{method}: {len(items)} item")
                for it in items[:8]:
                    if isinstance(it, dict):
                        title = it.get("title") or it.get("name") or it.get("id") or ""
                        status = it.get("status") or it.get("state") or ""
                        lines.append(f"- {title}" + (f" ({status})" if status else ""))
                continue
            for key, val in list(data.items())[:10]:
                if isinstance(val, (str, int, float, bool)) and str(val)[:80]:
                    lines.append(f"{key}: {val}")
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


def _request_with_retry(method: str, url: str, **kwargs: Any):
    rq = _rq()
    fn = rq.get if method == "GET" else rq.post
    last_resp = None
    for attempt in range(3):
        resp = fn(url, impersonate="chrome", **kwargs)
        if resp.status_code not in RETRYABLE_HTTP or attempt == 2:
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


def fetch_session_info(
    cookies: str,
    *,
    proxy_url: str = "",
    region: str = "US",
    on_cookie_refresh: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    r = _request_with_retry(
        "GET", "https://muse.ai/api/session",
        headers=_headers(cookies, region=region), proxies=_proxies(proxy_url), timeout=25,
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
) -> str:
    r = _request_with_retry(
        "POST", "https://muse.ai/api/auth/check",
        headers=_headers(cookies, region=region), proxies=_proxies(proxy_url), data=b"", timeout=25,
    )
    if r.status_code == 200:
        _apply_cookie_refresh(cookies, r, on_cookie_refresh)
    if r.status_code in (401, 403):
        raise MuseError(f"Sesi Muse kedaluwarsa (/api/auth/check HTTP {r.status_code}).")
    if r.status_code != 200:
        raise MuseError(f"muse.ai /api/auth/check HTTP {r.status_code}.")
    token = (r.json() or {}).get("access_token") or ""
    if not token:
        raise MuseError("access_token kosong dari muse.ai.")
    return str(token)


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
            r = _request_with_retry("GET", f"https://muse.ai{path}",
                                    headers=_headers(cookies), proxies=_proxies(proxy_url), timeout=20)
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


def event_text(ev: dict[str, Any]) -> str:
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    for candidate in (
        payload.get("display_text"),
        payload.get("fallback_text"),
        ev.get("display_text"),
        ev.get("content"),
        ev.get("text"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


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


def event_resources(ev: dict[str, Any]) -> list[str]:
    """Extract unique generated media references from a Muse chat event."""
    found: list[str] = []
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}

    for container in (data, payload, ev):
        for key in ("images", "videos", "files", "resources", "attachments", "media"):
            val = container.get(key)
            if isinstance(val, list):
                for item in val:
                    _collect_ref_from_obj(item, found)
    for text_field in (payload.get("display_text"), payload.get("fallback_text"), ev.get("content")):
        if isinstance(text_field, str):
            _collect_ref_from_obj(text_field, found)

    seen: set[str] = set()
    unique: list[str] = []
    for ref in found:
        try:
            rel = normalize_media_rel(ref)
        except MuseError:
            continue
        if rel not in seen:
            seen.add(rel)
            unique.append(rel)
    return unique


def prepare_stream_items(
    prompt: str,
    attachments: list[dict[str, Any]] | None,
    upload_fn: Callable[[str, bytes], None] | None = None,
) -> list[dict[str, Any]]:
    """Build chat.stream items: inline images <= 3.5 MB, upload larger/doc files via /fs/write."""
    items: list[dict[str, Any]] = []
    uploaded_notes: list[str] = []

    for att in attachments or []:
        local_path = att.get("local_path")
        if not local_path:
            continue
        p = Path(local_path)
        if not p.is_file():
            continue
        data = p.read_bytes()
        mime = str(att.get("mime_type") or mimetypes.guess_type(p.name)[0] or "application/octet-stream")
        filename = str(att.get("filename") or p.name)
        if mime.startswith("image/") and len(data) <= INLINE_IMAGE_MAX_BYTES:
            items.append({
                "type": "image",
                "mime_type": mime,
                "data_base64": base64.b64encode(data).decode("ascii"),
                "filename": filename,
            })
        elif upload_fn is not None:
            safe_id = str(att.get("id") or uuid.uuid4().hex[:8])
            vm_rel = f"workspace/uploads/{safe_id}-{filename}"
            upload_fn(vm_rel, data)
            uploaded_notes.append(f"[file:{mime} {vm_rel}]")

    full_prompt = prompt if not uploaded_notes else f"{prompt}\n\n" + "\n".join(uploaded_notes)
    items.insert(0, {"type": "text", "text": full_prompt})
    return items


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
                if attempt == 0:
                    wake_vm(self.cookies, access, self.vm_id, proxy_url=self.proxy_url)
                time.sleep(2.0 + attempt)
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

    def _send_req(self, sid: int, verb: str, path: str, body: bytes = b"") -> None:
        P = get_proto_classes()
        req = P["ApplicationRequest"](verb=verb, path=path, body=body, end_body=True)
        h_id = req.headers.add()
        h_id.key, h_id.value = "x-request-id", str(uuid.uuid4())
        if body:
            h_ct = req.headers.add()
            h_ct.key, h_ct.value = "content-type", "application/json"
        sf = P["ServiceFrame"](stream_id=sid, request=req)
        sr = P["ServiceRequest"](service=0, payload=sf.SerializeToString())
        raw = sr.SerializeToString()
        chunk_size = 60_000
        total = max(1, (len(raw) + chunk_size - 1) // chunk_size)
        chunk_id = struct.unpack("<q", os.urandom(8))[0]
        for idx in range(total):
            part = raw[idx * chunk_size : (idx + 1) * chunk_size]
            tf = P["NoiseTransportFrame"](chunk_id=chunk_id, chunk_index=idx, total_chunks=total, payload=part)
            self.ws.send_bytes(self.noise.encrypt(tf.SerializeToString()))

    def call_raw(self, verb: str, path: str, body: bytes = b"", timeout: float = 40.0) -> tuple[int, bytes]:
        P = get_proto_classes()
        with self._lock:
            sid = self._stream_id
            self._stream_id += 2
            self._send_req(sid, verb, path, body)
            collected = bytearray()
            status = 200
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                raw_sr = self._read_reassembled(max(1.0, deadline - time.monotonic()))
                sr = P["ServiceResponse"]()
                sr.ParseFromString(raw_sr)
                sf = P["ServiceFrame"]()
                sf.ParseFromString(sr.payload)
                if sf.stream_id != sid:
                    continue
                kind = sf.WhichOneof("kind")
                if kind == "response":
                    status = sf.response.status
                    collected.extend(sf.response.body)
                    if sf.response.end_body:
                        break
                elif kind == "body_chunk":
                    collected.extend(sf.body_chunk.data)
                    if sf.body_chunk.end_body:
                        break
                elif kind == "reset":
                    raise MuseError(f"Muse stream reset: {sf.reset.reason}")
            return status, bytes(collected)

    def call_json(self, method: str, *, body: dict | None = None, query: dict | None = None, timeout: float = 40.0) -> Any:
        route = ROUTES[method]
        path = route["path"] + (("?" + urllib.parse.urlencode(query)) if query else "")
        raw = json.dumps(body).encode("utf-8") if body is not None else b""
        status, data = self.call_raw(route["http"], path, raw, timeout=timeout)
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
        try:
            self.ws.close()
        except Exception:
            pass


class MuseAccountClient:
    """Async per-account client for one muse.ai account with reconnect retry & media fetch."""

    def __init__(
        self,
        cookies: str,
        *,
        vm_id: str = "",
        proxy_url: str = "",
        on_cookie_refresh: Callable[[str], None] | None = None,
    ) -> None:
        self.cookies = parse_cookies(cookies)
        self.vm_id = vm_id
        self.proxy_url = proxy_url
        self._on_cookie_refresh = on_cookie_refresh
        self._lock = asyncio.Lock()
        self._gw: MuseGateway | None = None
        self._last_used = 0.0

    def _handle_cookie_refresh(self, updated_cookies: str) -> None:
        self.cookies = updated_cookies
        if self._on_cookie_refresh is not None:
            self._on_cookie_refresh(updated_cookies)

    async def _gw_live(self) -> MuseGateway:
        if self._gw is not None and (time.monotonic() - self._last_used) > IDLE_CLOSE_SECONDS:
            self._gw.close()
            self._gw = None
        if self._gw is None:
            self._gw = await asyncio.to_thread(MuseGateway, self.cookies, vm_id=self.vm_id, proxy_url=self.proxy_url)
            self.vm_id = self._gw.vm_id
        self._last_used = time.monotonic()
        return self._gw

    def _drop_gw(self) -> None:
        if self._gw is not None:
            self._gw.close()
            self._gw = None

    async def test(self) -> tuple[bool, str, str]:
        try:
            info = await asyncio.to_thread(
                fetch_session_info, self.cookies, proxy_url=self.proxy_url,
                on_cookie_refresh=self._handle_cookie_refresh,
            )
            self.vm_id = str(info.get("vm_id") or "")
            access = await asyncio.to_thread(
                fetch_access_token, self.cookies, proxy_url=self.proxy_url,
                on_cookie_refresh=self._handle_cookie_refresh,
            )
            await asyncio.to_thread(fetch_hatch_token, self.cookies, access, self.vm_id, proxy_url=self.proxy_url)
            return True, f"Tersambung penuh · VM {self.vm_id}", self.vm_id
        except Exception as exc:
            return False, sanitize_error_text(str(exc)), self.vm_id

    # Bilingual on purpose: Majelis prompts and approval summaries mix EN/ID,
    # so an English-only denylist lets "bayar/kirim/hapus" straight through.
    RISKY_KEYWORDS = (
        "pay", "bayar", "checkout", "order", "purchase", "beli", "subscribe",
        "langgan", "invoice", "tagihan", "transfer", "kirim", "send", "email",
        "message", "pesan", "publish", "upload", "share", "bagikan", "delete",
        "hapus", "remove", "credential", "password", "secret", "webhook",
    )

    async def approve_pending(self, *, skip_keywords: tuple[str, ...] | None = None) -> list[dict]:
        """Auto-allow: approve pending egress approvals once, skipping risky ones.

        Fail closed: an approval we cannot describe, or a non-GET request,
        is left for the owner. The pending queue is VM-wide, so it can hold
        approvals from work outside this Majelis room.
        """
        skip_keywords = skip_keywords or self.RISKY_KEYWORDS
        gw = await self._gw_live()
        data = await asyncio.to_thread(gw.call_json, "egress.approvals", body={}, timeout=10)
        rows = []
        if isinstance(data, dict):
            rows = data.get("pending_approvals") or data.get("pending") or []
        approved: list[dict] = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or row.get("status") not in (None, "pending"):
                continue
            aid = str(row.get("approval_id") or "")
            if not aid:
                continue
            text = " ".join(str(row.get(k) or "") for k in
                            ("host", "path", "purpose_summary", "short_explanation", "action_description")).strip().lower()
            method = str(row.get("method") or row.get("http_method") or "").upper()
            if not text or (method and method not in ("GET", "HEAD")):
                continue
            if any(k in text for k in skip_keywords):
                continue
            opts = row.get("decision_options") or []
            kinds = [str(o.get("kind")) for o in opts if isinstance(o, dict)]
            decision = "allow_once" if (not kinds or "allow_once" in kinds) else None
            if not decision:
                continue
            body = {"approval_id": aid, "decision": decision, "notification_channel": "ui"}
            rev = row.get("message_revision")
            if isinstance(rev, (int, float)) and rev >= 0:
                body["expected_message_revision"] = rev
            try:
                await asyncio.to_thread(gw.call_json, "egress.approval.decide",
                                        path_params={"approval_id": aid}, body=body)
                approved.append({"host": str(row.get("host") or ""), "path": str(row.get("path") or ""),
                                 "summary": text[:200], "decision": decision})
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

    async def wake(self) -> tuple[bool, str]:
        try:
            if not self.vm_id:
                info = await asyncio.to_thread(fetch_session_info, self.cookies, proxy_url=self.proxy_url)
                self.vm_id = str(info.get("vm_id") or "")
            access = await asyncio.to_thread(fetch_access_token, self.cookies, proxy_url=self.proxy_url)
            ok = await asyncio.to_thread(wake_vm, self.cookies, access, self.vm_id, proxy_url=self.proxy_url)
            return ok, (f"Wake terkirim ke VM {self.vm_id}" if ok else "Gagal mengirim wake")
        except Exception as exc:
            return False, sanitize_error_text(str(exc))

    async def _reply_once(
        self,
        prompt: str,
        *,
        session_id: str,
        attachments: list[dict[str, Any]] | None,
        on_delta: Callable[[str], None] | None,
        cancel_event: asyncio.Event | None,
        timeout: float,
    ) -> ReplyResult:
        gw = await self._gw_live()
        sid = session_id
        if not sid:
            try:
                res = await asyncio.to_thread(
                    gw.call_json,
                    "session.start",
                    body={"method": "/api/session/start", "params": {"origin": "fresh", "lifecycle": "persistent"}},
                )
                sid = str((res or {}).get("session_id") or (res or {}).get("id") or "")
            except Exception:
                sid = ""

        hist_before = await asyncio.to_thread(
            gw.call_json, "chat.history", query={"session_id": sid, "limit": 20} if sid else {"limit": 20}
        )
        baseline = max((event_seq(e) for e in extract_history_events(hist_before)), default=0)
        items = await asyncio.to_thread(prepare_stream_items, prompt, attachments, gw.upload_file)
        body: dict[str, Any] = {"items": items, "node_id": "", "capabilities": {}}
        if sid:
            body["session_id"] = sid
        await asyncio.to_thread(gw.fire_json, "chat.stream", body=body)
        text, refs = await self._poll_history(gw, sid, baseline, on_delta, cancel_event, timeout)
        return ReplyResult(
            ok=bool(text or refs),
            text=text or ("(Media dikirim oleh Muse)" if refs else ""),
            error="" if (text or refs) else "Muse tidak membalas.",
            session_id=sid,
            baseline_seq=baseline,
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
        newer = [e for e in extract_history_events(hist) if event_seq(e) > baseline and is_assistant_reply(e)]
        current = "\n\n".join(t for t in (event_text(e) for e in newer) if t).strip()
        return current, self._collect_refs(newer)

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
        interval = 1.5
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
                last_text, last_refs, last_change, interval = current, refs, time.monotonic(), 1.5
            elif (last_text or last_refs) and (time.monotonic() - last_change) >= 6.0:
                break
            else:
                interval = min(4.0, interval + 0.5)
        return last_text, last_refs

    async def download_media(self, ref: str) -> tuple[bytes, str]:
        async with self._lock:
            gw = await self._gw_live()
            return await asyncio.to_thread(gw.download_media, ref)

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
            assistant_evs = [e for e in extract_history_events(hist) if is_assistant_reply(e)]
            return await self._download_new_refs(gw, self._collect_refs(assistant_evs), seen)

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
        seen = set(already_seen)
        step = 5.0
        query = {"session_id": sid, "limit": 25} if sid else {"limit": 25}
        while time.monotonic() < deadline:
            await asyncio.sleep(step)
            step = min(12.0, step + 1.5)
            try:
                async with self._lock:
                    gw = await self._gw_live()
                    hist = await asyncio.to_thread(gw.call_json, "chat.history", query=query)
                    _, refs = self._snapshot_from_history(hist, baseline)
                    downloaded = await self._download_new_refs(gw, refs, seen)
                if downloaded:
                    return downloaded
            except Exception:
                return []
        return []

    async def close(self) -> None:
        self._drop_gw()


REFERRAL_CANDIDATE_PATHS = (
    "/api/referrals", "/api/referral", "/api/invite", "/api/invites",
    "/api/account/referral", "/api/referral-code", "/api/invite-code",
    "/api/referrals/me", "/api/invite/me", "/api/account/invite",
    "/api/settings/referral", "/api/settings/invite", "/api/usage/referral",
    "/api/subscription/referral", "/api/profile/referral", "/api/me/referral",
    "/api/me/invite", "/api/account", "/api/settings", "/api/me", "/api/user",
    "/api/billing", "/api/subscription", "/referrals", "/invite", "/settings/general",
)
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


def _walk_referral_entry(key: str, value: Any, found: dict[str, Any]) -> None:
    lk = str(key).lower()
    if lk in ("invite_code", "referral_code", "code"):
        valid = _valid_referral_code(lk, value)
        if valid:
            found.setdefault("code", valid)
        return
    if lk in ("uses_left", "remaining", "remaining_uses", "invites_left"):
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            found.setdefault("uses_left", int(value))
        return
    if lk in ("reward", "reward_text", "offer") and isinstance(value, str) and value.strip():
        found.setdefault("reward", value.strip())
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
    """Extract a validated invite code and optional uses/reward metadata."""
    found: dict[str, Any] = {}
    _walk_referral(payload, found)
    return found if found.get("code") else None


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
