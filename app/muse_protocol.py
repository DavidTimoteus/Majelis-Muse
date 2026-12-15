"""Direct muse.ai protocol adapter: cookie normalization, protobuf framing, Noise tunnel.

Adapted from chungvpn/musehub & nikships/muse-cli (MIT). Uses pure-cryptography
Noise_XX_25519_AESGCM_SHA256 (app/muse_noise.py) + optional curl_cffi/protobuf.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import urllib.parse
import uuid
from typing import Any, Callable, Iterable

from app.muse_noise import NoiseXXSession
from app.providers import ProviderResult

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)
GATEWAY_HOST = "hatch.metaaivm.com"
HATCH_APP_ID = "hatch-web"
IDLE_CLOSE_SECONDS = 200.0
_PAIR_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]{1,64})\s*=\s*(\S*)\s*$")

ROUTES: dict[str, dict[str, str]] = {
    "chat.history": {"http": "GET", "path": "/chat/history"},
    "chat.stream": {"http": "POST", "path": "/chat/stream"},
    "chat.cancel": {"http": "POST", "path": "/chat/cancel"},
    "session.start": {"http": "POST", "path": "/session/start"},
    "session.list": {"http": "GET", "path": "/api/session/list"},
    "vm.health": {"http": "GET", "path": "/health"},
    "fs.write": {"http": "POST", "path": "/fs/write"},
}


class CookieParseError(ValueError):
    """Raised when pasted Muse cookies are malformed or missing hatch_sess."""


class MuseProtocolError(RuntimeError):
    """Raised on Muse session/gateway/tunnel failure."""


def _join_pairs(pairs: Iterable[tuple[str, str]]) -> str:
    seen: dict[str, str] = {}
    for key, val in pairs:
        k = key.strip()
        if k and k not in seen:
            seen[k] = val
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
    return _join_pairs(pairs) if pairs else None


def _from_netscape(lines: Iterable[str]) -> str | None:
    pairs: list[tuple[str, str]] = []
    for line in lines:
        line = line.removeprefix("#HttpOnly_")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) >= 7 and cols[0].lower() in ("muse.ai", ".muse.ai"):
            pairs.append((cols[5], cols[6]))
    return _join_pairs(pairs) if pairs else None


def parse_cookies(raw: str) -> str:
    """Normalize DevTools, header, JSON, cookie-editor, or Netscape cookie formats."""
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
            match = _PAIR_RE.match(chunk)
            if not match:
                raise CookieParseError(f"Format cookie tidak dikenali: {chunk[:40]!r}")
            pairs.append((match.group(1), match.group(2)))
        joined = _join_pairs(pairs)

    names = {part.split("=", 1)[0].strip() for part in joined.split(";") if "=" in part}
    if "hatch_sess" not in names:
        raise CookieParseError("Cookie wajib menyertakan hatch_sess.")
    return joined


def mask_cookies(cookies: str) -> str:
    """Return a non-sensitive hint listing cookie keys only."""
    names = [p.split("=", 1)[0].strip() for p in cookies.split(";") if "=" in p]
    return "cookie:" + ",".join(names[:4]) if names else "cookie"


# ---------------------------------------------------------------------------
# Protobuf descriptor builder (built in code, zero opaque blobs)
# ---------------------------------------------------------------------------

_PROTO_CACHE: dict[str, Any] | None = None


def _get_proto_classes() -> dict[str, Any]:
    global _PROTO_CACHE
    if _PROTO_CACHE is not None:
        return _PROTO_CACHE
    try:
        from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
    except ImportError as exc:
        raise MuseProtocolError("Paket protobuf belum terpasang.") from exc

    F = descriptor_pb2.FieldDescriptorProto
    pool = descriptor_pool.DescriptorPool()

    def _add_field(msg, name, number, ftype, type_name=None, label=F.LABEL_OPTIONAL, oneof=None):
        f = msg.field.add()
        f.name, f.number, f.type, f.label = name, number, ftype, label
        if type_name:
            f.type_name = type_name
        if oneof is not None:
            f.oneof_index = oneof

    tf = descriptor_pb2.FileDescriptorProto(name="noise_transport.proto", package="ingress_rev_proxy", syntax="proto3")
    frame = tf.message_type.add(name="NoiseTransportFrame")
    _add_field(frame, "chunk_id", 1, F.TYPE_INT64)
    _add_field(frame, "chunk_index", 2, F.TYPE_UINT32)
    _add_field(frame, "total_chunks", 3, F.TYPE_UINT32)
    _add_field(frame, "payload", 4, F.TYPE_BYTES)
    pool.Add(tf)

    env = descriptor_pb2.FileDescriptorProto(name="noise_envelope.proto", package="hatch.noise", syntax="proto3")
    svc = env.enum_type.add(name="ServiceType")
    for idx, n in enumerate(("SERVICE_DAEMON", "SERVICE_SENTINEL", "SERVICE_VAULT", "SERVICE_AUTHD", "SERVICE_SSH_ACCESS", "SERVICE_YOLK")):
        svc.value.add(name=n, number=idx)

    hdr = env.message_type.add(name="Header")
    _add_field(hdr, "key", 1, F.TYPE_STRING)
    _add_field(hdr, "value", 2, F.TYPE_STRING)

    req = env.message_type.add(name="ApplicationRequest")
    _add_field(req, "verb", 1, F.TYPE_STRING)
    _add_field(req, "path", 2, F.TYPE_STRING)
    _add_field(req, "headers", 3, F.TYPE_MESSAGE, ".hatch.noise.Header", F.LABEL_REPEATED)
    _add_field(req, "body", 4, F.TYPE_BYTES)
    _add_field(req, "end_body", 5, F.TYPE_BOOL)

    resp = env.message_type.add(name="ApplicationResponse")
    _add_field(resp, "status", 1, F.TYPE_INT32)
    _add_field(resp, "headers", 2, F.TYPE_MESSAGE, ".hatch.noise.Header", F.LABEL_REPEATED)
    _add_field(resp, "body", 3, F.TYPE_BYTES)
    _add_field(resp, "end_body", 4, F.TYPE_BOOL)

    chunk = env.message_type.add(name="BodyChunk")
    _add_field(chunk, "data", 1, F.TYPE_BYTES)
    _add_field(chunk, "end_body", 2, F.TYPE_BOOL)

    reset = env.message_type.add(name="Reset")
    _add_field(reset, "code", 1, F.TYPE_INT32)
    _add_field(reset, "reason", 2, F.TYPE_STRING)

    sframe = env.message_type.add(name="ServiceFrame")
    _add_field(sframe, "stream_id", 1, F.TYPE_INT64)
    sframe.oneof_decl.add(name="kind")
    _add_field(sframe, "request", 2, F.TYPE_MESSAGE, ".hatch.noise.ApplicationRequest", oneof=0)
    _add_field(sframe, "response", 3, F.TYPE_MESSAGE, ".hatch.noise.ApplicationResponse", oneof=0)
    _add_field(sframe, "body_chunk", 4, F.TYPE_MESSAGE, ".hatch.noise.BodyChunk", oneof=0)
    _add_field(sframe, "reset", 5, F.TYPE_MESSAGE, ".hatch.noise.Reset", oneof=0)

    sreq = env.message_type.add(name="ServiceRequest")
    _add_field(sreq, "service", 1, F.TYPE_ENUM, ".hatch.noise.ServiceType")
    _add_field(sreq, "payload", 2, F.TYPE_BYTES)

    sresp = env.message_type.add(name="ServiceResponse")
    _add_field(sresp, "service", 1, F.TYPE_ENUM, ".hatch.noise.ServiceType")
    _add_field(sresp, "payload", 2, F.TYPE_BYTES)
    pool.Add(env)

    _PROTO_CACHE = {
        name: message_factory.GetMessageClass(pool.FindMessageTypeByName(full))
        for name, full in (
            ("NoiseTransportFrame", "ingress_rev_proxy.NoiseTransportFrame"),
            ("ApplicationRequest", "hatch.noise.ApplicationRequest"),
            ("ServiceFrame", "hatch.noise.ServiceFrame"),
            ("ServiceRequest", "hatch.noise.ServiceRequest"),
            ("ServiceResponse", "hatch.noise.ServiceResponse"),
        )
    }
    return _PROTO_CACHE


# ---------------------------------------------------------------------------
# HTTP bootstrap (muse.ai session / auth / hatch token / VM wake)
# ---------------------------------------------------------------------------


def _muse_headers(cookies: str, access_token: str | None = None) -> dict[str, str]:
    headers = {
        "User-Agent": UA,
        "Referer": "https://muse.ai/",
        "Origin": "https://muse.ai",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Cookie": cookies,
    }
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    return headers


def _curl_requests():
    try:
        from curl_cffi import requests as rq
    except ImportError as exc:
        raise MuseProtocolError("Paket curl_cffi belum terpasang.") from exc
    return rq


def fetch_session_info(cookies: str) -> dict[str, Any]:
    rq = _curl_requests()
    resp = rq.get("https://muse.ai/api/session", headers=_muse_headers(cookies), impersonate="chrome", timeout=25)
    if resp.status_code in (401, 403):
        raise MuseProtocolError(f"Cookie Muse kedaluwarsa atau ditolak (HTTP {resp.status_code}).")
    if resp.status_code != 200:
        raise MuseProtocolError(f"muse.ai /api/session HTTP {resp.status_code}.")
    info = resp.json()
    if not isinstance(info, dict) or not info.get("vm_id"):
        raise MuseProtocolError("VM Muse belum siap atau tidak ditemukan pada akun ini.")
    return info


def fetch_access_token(cookies: str) -> str:
    rq = _curl_requests()
    resp = rq.post("https://muse.ai/api/auth/check", headers=_muse_headers(cookies), json={}, impersonate="chrome", timeout=25)
    if resp.status_code in (401, 403):
        raise MuseProtocolError("Sesi Muse tidak valid saat /api/auth/check.")
    if resp.status_code != 200:
        raise MuseProtocolError(f"muse.ai /api/auth/check HTTP {resp.status_code}.")
    token = (resp.json() or {}).get("access_token") or ""
    if not token:
        raise MuseProtocolError("access_token kosong dari /api/auth/check.")
    return str(token)


def fetch_hatch_token(cookies: str, access_token: str, vm_id: str) -> str:
    rq = _curl_requests()
    resp = rq.post(
        "https://muse.ai/api/hatch/token",
        headers=_muse_headers(cookies, access_token),
        json={"vm_id": vm_id},
        impersonate="chrome",
        timeout=25,
    )
    if resp.status_code != 200:
        raise MuseProtocolError(f"muse.ai /api/hatch/token HTTP {resp.status_code}.")
    data = resp.json() or {}
    token = data.get("token") or data.get("auth_token") or ""
    if not token:
        raise MuseProtocolError("Hatch token kosong.")
    return str(token)


def wake_vm(cookies: str, access_token: str, vm_id: str) -> None:
    rq = _curl_requests()
    try:
        rq.post(
            "https://muse.ai/api/hatch/vm/wake",
            headers=_muse_headers(cookies, access_token),
            json={"vm_id": vm_id},
            impersonate="chrome",
            timeout=15,
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Noise Gateway & DirectMuseClient adapter
# ---------------------------------------------------------------------------


class MuseNoiseGateway:
    """Blocking Noise_XX_25519_AESGCM_SHA256 + protobuf tunnel to a Muse VM."""

    def __init__(
        self,
        cookies: str,
        *,
        vm_id: str | None = None,
        transport_factory: Callable[[str, float], Any] | None = None,
        timeout: float = 25.0,
    ) -> None:
        self.cookies = cookies
        self.vm_id = vm_id or ""
        if transport_factory is None:
            if not self.vm_id:
                self.vm_id = str(fetch_session_info(cookies)["vm_id"])
            access = fetch_access_token(cookies)
            hatch = fetch_hatch_token(cookies, access, self.vm_id)
            wake_vm(cookies, access, self.vm_id)
            url = (
                f"wss://{GATEWAY_HOST}/v1/noise?vm_id={self.vm_id}"
                f"&auth_token={urllib.parse.quote(hatch, safe='')}&app_id={HATCH_APP_ID}"
            )
            self.ws = self._open_curl_ws(url, timeout)
        else:
            self.ws = transport_factory("wss://mock/noise", timeout)

        self.noise = NoiseXXSession(initiator=True)
        self._handshake(timeout)
        self._stream_id = 1
        self._lock = threading.Lock()

    @staticmethod
    def _open_curl_ws(url: str, timeout: float):
        from curl_cffi.requests.websockets import WebSocket

        ws = WebSocket()
        ws.connect(url, impersonate="chrome", timeout=timeout, verify=True)
        return ws

    def _handshake(self, timeout: float) -> None:
        self.ws.send_bytes(self.noise.write_message(b""), timeout=timeout)
        msg2, _ = self.ws.recv(timeout=timeout)
        self.noise.read_message(bytes(msg2))
        self.ws.send_bytes(self.noise.write_message(b""), timeout=timeout)

    def _send_envelope(self, stream_id: int, verb: str, path: str, body: bytes = b"") -> None:
        P = _get_proto_classes()
        app_req = P["ApplicationRequest"](verb=verb, path=path, body=body, end_body=True)
        hdr = app_req.headers.add()
        hdr.key, hdr.value = "content-type", "application/json"
        sframe = P["ServiceFrame"](stream_id=stream_id, request=app_req)
        sreq = P["ServiceRequest"](service=0, payload=sframe.SerializeToString())
        tframe = P["NoiseTransportFrame"](chunk_id=stream_id, chunk_index=0, total_chunks=1, payload=sreq.SerializeToString())
        self.ws.send_bytes(self.noise.encrypt(tframe.SerializeToString()), timeout=20.0)

    def _recv_response(self, sid: int, timeout: float) -> tuple[int, bytearray]:
        P = _get_proto_classes()
        collected = bytearray()
        status = 200
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            enc, _ = self.ws.recv(timeout=max(1.0, deadline - time.monotonic()))
            plain = self.noise.decrypt(bytes(enc))
            tf = P["NoiseTransportFrame"]()
            tf.ParseFromString(plain)
            sr = P["ServiceResponse"]()
            sr.ParseFromString(tf.payload)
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
                raise MuseProtocolError(f"Muse reset stream: {sf.reset.reason}")
        return status, collected

    def call_json(self, method: str, *, body: dict | None = None, query: dict | None = None, timeout: float = 40.0) -> Any:
        route = ROUTES[method]
        path = route["path"] + (("?" + urllib.parse.urlencode(query)) if query else "")
        raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
        with self._lock:
            sid = self._stream_id
            self._stream_id += 2
            self._send_envelope(sid, route["http"], path, raw_body)
            status, collected = self._recv_response(sid, timeout)
        if status >= 400:
            raise MuseProtocolError(f"Muse VM HTTP {status}: {collected.decode('utf-8', 'replace')[:200]}")
        return json.loads(collected.decode("utf-8") or "{}")

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


class DirectMuseClient:
    """Async adapter implementing the Majelis AI provider interface for direct Muse."""

    def __init__(
        self,
        cookies: str,
        *,
        vm_id: str = "",
        poll_interval: float = 1.5,
        quiet_seconds: float = 6.0,
        reply_timeout: float = 240.0,
    ) -> None:
        self.cookies = parse_cookies(cookies)
        self.vm_id = vm_id
        self.poll_interval = poll_interval
        self.quiet_seconds = quiet_seconds
        self.reply_timeout = reply_timeout
        self._lock = asyncio.Lock()
        self._gw: MuseNoiseGateway | None = None
        self._last_used = 0.0

    async def _gateway(self) -> MuseNoiseGateway:
        if self._gw is not None and (time.monotonic() - self._last_used) > IDLE_CLOSE_SECONDS:
            self._gw.close()
            self._gw = None
        if self._gw is None:
            self._gw = await asyncio.to_thread(MuseNoiseGateway, self.cookies, vm_id=self.vm_id or None)
            self.vm_id = self._gw.vm_id
        self._last_used = time.monotonic()
        return self._gw

    async def test_connection(self) -> ProviderResult:
        try:
            info = await asyncio.to_thread(fetch_session_info, self.cookies)
            self.vm_id = str(info.get("vm_id") or "")
            return ProviderResult(ok=True, text=f"VM {self.vm_id}", models=(f"muse-vm:{self.vm_id}",))
        except Exception as exc:
            return ProviderResult.failure(str(exc))

    async def list_models(self) -> ProviderResult:
        return await self.test_connection()

    @staticmethod
    def _format_prompt(messages: list[dict[str, str]]) -> str:
        parts = [f"[{m.get('role', 'user').upper()}]\n{m.get('content', '')}" for m in messages if m.get("content")]
        return "\n\n".join(parts)[-24_000:]

    @staticmethod
    def _extract_history_text(hist: dict) -> str:
        items = hist.get("messages") or hist.get("items") or []
        parts = [
            str(item.get("content") or item.get("text") or "")
            for item in items
            if isinstance(item, dict) and item.get("role") in ("assistant", "model")
        ]
        return "\n".join(t for t in parts if t).strip()

    async def _poll_reply(
        self, gw: MuseNoiseGateway, thread_id: str, on_delta: Callable[[str], None] | None
    ) -> str:
        deadline = time.monotonic() + self.reply_timeout
        last_text = ""
        last_change = time.monotonic()
        while time.monotonic() < deadline:
            await asyncio.sleep(self.poll_interval)
            hist = await asyncio.to_thread(gw.call_json, "chat.history", query={"thread_id": thread_id})
            current = self._extract_history_text(hist)
            if current != last_text:
                if on_delta and current.startswith(last_text):
                    on_delta(current[len(last_text) :])
                last_text = current
                last_change = time.monotonic()
            elif last_text and (time.monotonic() - last_change) >= self.quiet_seconds:
                break
        return last_text

    async def chat(
        self,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
        max_tokens: int | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> ProviderResult:
        prompt = self._format_prompt(messages)
        try:
            async with self._lock:
                gw = await self._gateway()
                thread = await asyncio.to_thread(gw.call_json, "session.start", body={"title": f"Majelis-{uuid.uuid4().hex[:6]}"})
                thread_id = str(thread.get("thread_id") or thread.get("id") or "")
                await asyncio.to_thread(gw.call_json, "chat.stream", body={"thread_id": thread_id, "message": prompt})
                reply = await self._poll_reply(gw, thread_id, on_delta)
                return ProviderResult.success(reply) if reply else ProviderResult.failure("Muse tidak mengembalikan teks.")
        except Exception as exc:
            if self._gw is not None:
                self._gw.close()
                self._gw = None
            return ProviderResult.failure(str(exc))

    async def close(self) -> None:
        if self._gw is not None:
            self._gw.close()
            self._gw = None
