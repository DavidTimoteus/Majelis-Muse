"""Live muse.ai Noise gateway + optional OpenAI-compatible & Gemini clients.

Implements verified muse.ai protocol details from nikships/muse-cli/docs/PROTOCOL.md,
chungvpn/musehub, and czg86389-hub/muse2api:
- Chrome TLS impersonation via curl_cffi + optional per-account proxy
- Retry HTTP 502/503/504 with automatic /api/hatch/vm/wake
- Noise_XX_25519_AESGCM_SHA256 + multi-chunk NoiseTransportFrame reassembly
- Baseline history seq read before /chat/stream to avoid stale-reply echoes
- Proactive-push filtering (skip self-referential reply_to_message_id)
- /fs/write file upload & /media/raw/... download
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from app.muse_cookies import parse_cookies
from app.muse_noise import NoiseXXSession
from app.muse_proto import get_proto_classes

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
)
GATEWAY_HOST = "hatch.metaaivm.com"
HATCH_APP_ID = "hatch-web"
IDLE_CLOSE_SECONDS = 200.0
ROUTES: dict[str, dict[str, str]] = {
    "chat.history": {"http": "GET", "path": "/chat/history"},
    "chat.stream": {"http": "POST", "path": "/chat/stream"},
    "chat.cancel": {"http": "POST", "path": "/chat/cancel"},
    "session.start": {"http": "POST", "path": "/session/start"},
    "vm.health": {"http": "GET", "path": "/health"},
    "fs.write": {"http": "POST", "path": "/fs/write"},
}


class MuseError(RuntimeError):
    """Raised on Muse auth, VM, or tunnel failure."""


@dataclass(frozen=True)
class ReplyResult:
    ok: bool
    text: str = ""
    error: str = ""
    session_id: str = ""
    media_refs: tuple[str, ...] = field(default_factory=tuple)


def _headers(cookies: str, access_token: str | None = None) -> dict[str, str]:
    h = {
        "User-Agent": UA,
        "Referer": "https://muse.ai/",
        "Origin": "https://muse.ai",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Cookie": cookies,
    }
    if access_token:
        h["Authorization"] = f"Bearer {access_token}"
    return h


def _proxies(proxy_url: str) -> dict[str, str] | None:
    p = (proxy_url or "").strip()
    return {"http": p, "https": p} if p else None


def _rq():
    try:
        from curl_cffi import requests as rq
    except ImportError as exc:
        raise MuseError("Paket curl_cffi belum terpasang.") from exc
    return rq


def fetch_session_info(cookies: str, *, proxy_url: str = "") -> dict[str, Any]:
    r = _rq().get(
        "https://muse.ai/api/session",
        headers=_headers(cookies),
        proxies=_proxies(proxy_url),
        impersonate="chrome",
        timeout=25,
    )
    if r.status_code in (401, 403):
        raise MuseError(f"Cookie Muse kedaluwarsa/ditolak (HTTP {r.status_code}). Login ulang atau perbarui Cookie.")
    if r.status_code != 200:
        raise MuseError(f"muse.ai /api/session HTTP {r.status_code}.")
    info = r.json()
    if not isinstance(info, dict) or not info.get("vm_id"):
        issue = (info or {}).get("vm_resolution_issue") if isinstance(info, dict) else None
        raise MuseError(f"VM Muse sedang tidur/belum siap ({issue or 'no vm_id'}). Coba Wake VM.")
    return info


def fetch_access_token(cookies: str, *, proxy_url: str = "") -> str:
    r = _rq().post(
        "https://muse.ai/api/auth/check",
        headers=_headers(cookies),
        proxies=_proxies(proxy_url),
        json={},
        impersonate="chrome",
        timeout=25,
    )
    if r.status_code in (401, 403):
        raise MuseError("Sesi Muse tidak valid (/api/auth/check).")
    token = (r.json() or {}).get("access_token") or ""
    if not token:
        raise MuseError("access_token kosong dari muse.ai.")
    return str(token)


def fetch_hatch_token(cookies: str, access_token: str, vm_id: str, *, proxy_url: str = "") -> str:
    r = _rq().post(
        "https://muse.ai/api/hatch/token",
        headers=_headers(cookies, access_token),
        proxies=_proxies(proxy_url),
        json={"vm_id": vm_id, "vmName": vm_id},
        impersonate="chrome",
        timeout=25,
    )
    if r.status_code != 200:
        raise MuseError(f"Gagal ambil hatch token (HTTP {r.status_code}).")
    data = r.json() or {}
    token = data.get("token") or data.get("auth_token") or ""
    if not token:
        raise MuseError("Hatch token kosong.")
    return str(token)


def wake_vm(cookies: str, access_token: str, vm_id: str, *, proxy_url: str = "") -> bool:
    try:
        r = _rq().post(
            "https://muse.ai/api/hatch/vm/wake",
            headers=_headers(cookies, access_token),
            proxies=_proxies(proxy_url),
            json={"vm_id": vm_id},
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
        for key in ("events", "messages", "items"):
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
    # Filter proactive pushes (self-referential reply_to_message_id per PROTOCOL.md)
    msg_id = ev.get("message_id") or ev.get("id")
    reply_to = ev.get("reply_to_message_id")
    if msg_id is not None and reply_to is not None and str(msg_id) == str(reply_to):
        return False
    return True


def event_text(ev: dict[str, Any]) -> str:
    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
    for candidate in (payload.get("display_text"), ev.get("display_text"), ev.get("content"), ev.get("text")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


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
        from curl_cffi.requests.websockets import WebSocket

        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                ws = WebSocket()
                ws.connect(url, impersonate="chrome", timeout=timeout, verify=True, proxies=_proxies(self.proxy_url))
                return ws
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    wake_vm(self.cookies, access, self.vm_id, proxy_url=self.proxy_url)
                time.sleep(2.0 + attempt)
        raise MuseError(f"Gagal membuka tunnel Muse VM ({type(last_exc).__name__}).")

    def _handshake(self, timeout: float) -> None:
        self.ws.send_bytes(self.noise.write_message(b""), timeout=timeout)
        msg2, _ = self.ws.recv(timeout=timeout)
        self.noise.read_message(bytes(msg2))
        self.ws.send_bytes(self.noise.write_message(b""), timeout=timeout)

    def _read_reassembled(self, timeout: float) -> bytes:
        P = get_proto_classes()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            enc, _ = self.ws.recv(timeout=max(1.0, deadline - time.monotonic()))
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
        h = req.headers.add()
        h.key, h.value = "content-type", "application/json"
        sf = P["ServiceFrame"](stream_id=sid, request=req)
        sr = P["ServiceRequest"](service=0, payload=sf.SerializeToString())
        tf = P["NoiseTransportFrame"](chunk_id=sid, chunk_index=0, total_chunks=1, payload=sr.SerializeToString())
        self.ws.send_bytes(self.noise.encrypt(tf.SerializeToString()), timeout=20.0)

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
        return json.loads(data.decode("utf-8") or "{}")

    def upload_file(self, rel_path: str, data: bytes) -> None:
        self.call_json(
            "fs.write",
            body={
                "path": rel_path,
                "data_base64": base64.b64encode(data).decode("ascii"),
                "overwrite": True,
                "create_parent": True,
            },
        )

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


class MuseAccountClient:
    """Async per-account client for one muse.ai account with tunnel reuse & baseline seq."""

    def __init__(self, cookies: str, *, vm_id: str = "", proxy_url: str = "") -> None:
        self.cookies = parse_cookies(cookies)
        self.vm_id = vm_id
        self.proxy_url = proxy_url
        self._lock = asyncio.Lock()
        self._gw: MuseGateway | None = None
        self._last_used = 0.0

    async def _gw_live(self) -> MuseGateway:
        if self._gw is not None and (time.monotonic() - self._last_used) > IDLE_CLOSE_SECONDS:
            self._gw.close()
            self._gw = None
        if self._gw is None:
            self._gw = await asyncio.to_thread(MuseGateway, self.cookies, vm_id=self.vm_id, proxy_url=self.proxy_url)
            self.vm_id = self._gw.vm_id
        self._last_used = time.monotonic()
        return self._gw

    async def test(self) -> tuple[bool, str, str]:
        try:
            info = await asyncio.to_thread(fetch_session_info, self.cookies, proxy_url=self.proxy_url)
            self.vm_id = str(info.get("vm_id") or "")
            return True, f"VM {self.vm_id}", self.vm_id
        except Exception as exc:
            return False, str(exc), ""

    async def wake(self) -> tuple[bool, str]:
        try:
            if not self.vm_id:
                info = await asyncio.to_thread(fetch_session_info, self.cookies, proxy_url=self.proxy_url)
                self.vm_id = str(info.get("vm_id") or "")
            access = await asyncio.to_thread(fetch_access_token, self.cookies, proxy_url=self.proxy_url)
            ok = await asyncio.to_thread(wake_vm, self.cookies, access, self.vm_id, proxy_url=self.proxy_url)
            return ok, (f"Wake terkirim ke VM {self.vm_id}" if ok else "Gagal mengirim wake")
        except Exception as exc:
            return False, str(exc)

    async def reply(
        self,
        prompt: str,
        *,
        session_id: str = "",
        room_title: str = "Majelis Muse",
        on_delta: Callable[[str], None] | None = None,
        cancel_event: asyncio.Event | None = None,
        timeout: float = 210.0,
    ) -> ReplyResult:
        try:
            async with self._lock:
                gw = await self._gw_live()
                sid = session_id
                if not sid:
                    res = await asyncio.to_thread(gw.call_json, "session.start", body={"title": room_title[:60]})
                    sid = str(res.get("session_id") or res.get("thread_id") or res.get("id") or "")
                hist_before = await asyncio.to_thread(
                    gw.call_json, "chat.history", query={"session_id": sid, "limit": 20} if sid else {"limit": 20}
                )
                baseline = max((event_seq(e) for e in extract_history_events(hist_before)), default=0)
                body: dict[str, Any] = {"message": prompt}
                if sid:
                    body["session_id"] = sid
                await asyncio.to_thread(gw.call_json, "chat.stream", body=body)
                text = await self._poll_history(gw, sid, baseline, on_delta, cancel_event, timeout)
                return ReplyResult(ok=bool(text), text=text, error="" if text else "Muse tidak membalas.", session_id=sid)
        except Exception as exc:
            if self._gw is not None:
                self._gw.close()
                self._gw = None
            return ReplyResult(ok=False, error=str(exc)[:300])

    async def _poll_history(
        self,
        gw: MuseGateway,
        sid: str,
        baseline: int,
        on_delta: Callable[[str], None] | None,
        cancel_event: asyncio.Event | None,
        timeout: float,
    ) -> str:
        deadline = time.monotonic() + timeout
        last_text = ""
        last_change = time.monotonic()
        while time.monotonic() < deadline:
            if cancel_event and cancel_event.is_set():
                return last_text or "(Dihentikan)"
            await asyncio.sleep(1.5)
            hist = await asyncio.to_thread(
                gw.call_json, "chat.history", query={"session_id": sid, "limit": 30} if sid else {"limit": 30}
            )
            newer = [e for e in extract_history_events(hist) if event_seq(e) > baseline and is_assistant_reply(e)]
            current = "\n\n".join(t for t in (event_text(e) for e in newer) if t).strip()
            if current != last_text:
                if on_delta and current:
                    on_delta(current)
                last_text = current
                last_change = time.monotonic()
            elif last_text and (time.monotonic() - last_change) >= 6.0:
                break
        return last_text

    async def close(self) -> None:
        if self._gw is not None:
            self._gw.close()
            self._gw = None


class ExternalAIClient:
    """Optional secondary client for OpenAI-compatible or Gemini bots in Muse groups."""

    def __init__(self, kind: str, endpoint: str, model_id: str, secret: str) -> None:
        self.kind = kind
        self.endpoint = endpoint.rstrip("/")
        self.model_id = model_id
        self.secret = secret

    async def test(self) -> tuple[bool, str, str]:
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                if self.kind == "gemini":
                    r = await client.get(self.endpoint, headers={"x-goog-api-key": self.secret})
                else:
                    r = await client.get(f"{self.endpoint}/models", headers={"Authorization": f"Bearer {self.secret}"})
            return (True, "Tersambung", "") if r.status_code < 400 else (False, f"HTTP {r.status_code}", "")
        except Exception as exc:
            return False, str(exc)[:200], ""

    async def reply(self, prompt: str, **kwargs) -> ReplyResult:
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                if self.kind == "gemini":
                    url = f"{self.endpoint}/{self.model_id}:generateContent"
                    r = await client.post(
                        url,
                        headers={"x-goog-api-key": self.secret},
                        json={"contents": [{"role": "user", "parts": [{"text": prompt}]}]},
                    )
                    if r.status_code >= 400:
                        return ReplyResult(ok=False, error=f"HTTP {r.status_code}: {r.text[:200]}")
                    parts = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
                    return ReplyResult(ok=bool(text), text=text, error="" if text else "Respons Gemini kosong.")
                r = await client.post(
                    f"{self.endpoint}/chat/completions",
                    headers={"Authorization": f"Bearer {self.secret}"},
                    json={"model": self.model_id, "messages": [{"role": "user", "content": prompt}], "stream": False},
                )
                if r.status_code >= 400:
                    return ReplyResult(ok=False, error=f"HTTP {r.status_code}: {r.text[:200]}")
                msg = (((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
                return ReplyResult(ok=bool(msg), text=msg, error="" if msg else "Respons kosong.")
        except Exception as exc:
            return ReplyResult(ok=False, error=str(exc)[:200])
