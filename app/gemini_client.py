"""Google Gemini API key connector, streaming SSE client, and exact usage tracker (v10.2.0)."""

from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from app import db, gemini_db
from app.events import bus
from app.muse_client import ReplyResult
from app.proxy_utils import build_curl_proxies, sanitize_error_text

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_INLINE_MAX_BYTES = 15 * 1024 * 1024
_RETRY_SEC_RE = re.compile(r"(\d+(?:\.\d+)?)s")

# Official per-1M token pricing estimates for Paid tiers (USD). Free tier is always $0.00.
_MODEL_PRICING_PER_1M: list[tuple[str, tuple[float, float, float]]] = [
    ("gemini-2.5-pro", (1.25, 10.00, 0.3125)),
    ("gemini-2.5-flash-lite", (0.10, 0.40, 0.025)),
    ("gemini-2.5-flash", (0.30, 2.50, 0.075)),
    ("gemini-2.0-flash-lite", (0.075, 0.30, 0.01875)),
    ("gemini-2.0-flash", (0.10, 0.40, 0.025)),
    ("gemini-3", (0.50, 3.00, 0.125)),
]
_RECOMMENDED_PREFIXES = (
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash",
    "gemini-3",
)


def mask_api_key(raw: str) -> str:
    s = (raw or "").strip()
    if len(s) <= 8:
        return "***"
    return f"{s[:6]}…{s[-4:]}"


_DUTY_METADATA: dict[str, dict[str, str]] = {
    "advisor": {
        "desk_role": "Pemberi Saran (Gemini)",
        "role_prompt": (
            "Agen khusus Pemberi Saran strategis & teknis (tanpa akses VM Linux). "
            "Fokus memberi masukan tajam, analisis multimodal, kritik ide, dan merekomendasikan agen VM muse.ai sebagai eksekutor."
        ),
        "duty_label": "Pemberi Saran",
    },
    "reviewer": {
        "desk_role": "Penilai QC (Gemini)",
        "role_prompt": (
            "Agen khusus Penilai Kualitas / QC Reviewer independen (tanpa akses VM Linux). "
            "Fokus mengaudit hasil teks, kode, gambar, dan dokumen karya eksekutor muse.ai secara objektif."
        ),
        "duty_label": "Penilai Kualitas (QC)",
    },
    "advisor_reviewer": {
        "desk_role": "Saran & Penilai (Gemini)",
        "role_prompt": (
            "Agen khusus Pemberi Saran & Penilai QC multimodal (tanpa akses VM Linux). "
            "Memberi saran tajam saat diskusi dan mengaudit kualitas hasil eksekutor muse.ai."
        ),
        "duty_label": "Saran & Penilai Kualitas (QC)",
    },
    "off": {
        "desk_role": "API Pool (Gemini)",
        "role_prompt": "Konektor API khusus /v1 pool dan suntik Vault VM muse.ai (nonaktif di chat).",
        "duty_label": "API Pool",
    },
}


def gemini_duty_meta(duty: str) -> dict[str, str]:
    key = str(duty or "advisor_reviewer").strip().lower()
    base = _DUTY_METADATA.get(key, _DUTY_METADATA["advisor_reviewer"])
    label = base["duty_label"]
    sys_inst = (
        f"Kamu adalah agen Google Gemini API dengan tugas khusus: {label}.\n"
        "BATAS KERAS (WAJIB): Kamu berjalan lewat API tanpa VM Linux sandbox maupun workspace file. "
        "JANGAN PERNAH mengklaim menjalankan perintah terminal, menyimpan file di VM, atau membuat/merender gambar/video sendiri. "
        "Eksekusi file/skrip/media hanya boleh dikerjakan oleh agen VM muse.ai.\n"
        "- Saat fase diskusi: berikan analisis, saran konkret, atau kritik tajam, lalu rekomendasikan SATU agen VM muse.ai "
        "dengan format `[EKSEKUTOR: NamaAgenMuse]` bila diperlukan (jangan pernah menunjuk dirimu sendiri).\n"
        "- Saat `[FASE PENILAIAN (QC)]`: nilai hasil karya/lampiran eksekutor muse.ai secara objektif terhadap tujuan pemilik, "
        "lalu tutup dengan baris persis `VERDICT: LOLOS` atau `VERDICT: PERLU REVISI — <alasan konkret singkat>`."
    )
    return {
        "desk_role": base["desk_role"],
        "role_prompt": base["role_prompt"],
        "duty_label": label,
        "system_instruction": sys_inst,
    }


def _us_pt_offset_hours(utc_dt: datetime) -> int:
    """Fallback Pacific Time UTC offset (PDT -7: 2nd Sun Mar..1st Sun Nov, else PST -8)."""
    year = utc_dt.year
    mar1 = datetime(year, 3, 1, tzinfo=timezone.utc)
    dst_start_day = 1 + ((6 - mar1.weekday()) % 7) + 7
    nov1 = datetime(year, 11, 1, tzinfo=timezone.utc)
    dst_end_day = 1 + ((6 - nov1.weekday()) % 7)
    dst_start = datetime(year, 3, dst_start_day, 10, 0, tzinfo=timezone.utc)
    dst_end = datetime(year, 11, dst_end_day, 9, 0, tzinfo=timezone.utc)
    return -7 if dst_start <= utc_dt < dst_end else -8


def _pt_tz(utc_dt: datetime):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("America/Los_Angeles")
    except Exception:
        return timezone(timedelta(hours=_us_pt_offset_hours(utc_dt)))


def pacific_day_window(now_ts: float | None = None) -> dict[str, Any]:
    """Compute today's Google RPD quota cycle in America/Los_Angeles and countdown in WIB."""
    ts = float(now_ts if now_ts is not None else time.time())
    utc_now = datetime.fromtimestamp(ts, tz=timezone.utc)
    pt_tz = _pt_tz(utc_now)
    pt_now = utc_now.astimezone(pt_tz)
    pt_start = pt_now.replace(hour=0, minute=0, second=0, microsecond=0)
    next_reset_pt = pt_start + timedelta(days=1)
    next_reset_utc = next_reset_pt.astimezone(timezone.utc)
    wib_reset = next_reset_utc.astimezone(timezone(timedelta(hours=7)))
    return {
        "date_pt": pt_now.strftime("%Y-%m-%d"),
        "start_ts": pt_start.astimezone(timezone.utc).timestamp(),
        "reset_in_seconds": max(0, int(next_reset_utc.timestamp() - ts)),
        "reset_label_wib": wib_reset.strftime("%d/%m %H:%M WIB"),
    }


def estimate_gemini_cost_usd(
    tier: str,
    model: str,
    prompt_tokens: int,
    output_tokens: int,
    thought_tokens: int = 0,
    cached_tokens: int = 0,
) -> float:
    if (tier or "free").lower() == "free":
        return 0.0
    low = (model or "").lower()
    in_rate, out_rate, cache_rate = (0.30, 2.50, 0.075)
    for prefix, rates in _MODEL_PRICING_PER_1M:
        if prefix in low:
            in_rate, out_rate, cache_rate = rates
            break
    billable_in = max(0, prompt_tokens - cached_tokens)
    billable_out = max(0, output_tokens + thought_tokens)
    cost = (billable_in * in_rate + cached_tokens * cache_rate + billable_out * out_rate) / 1_000_000.0
    return round(cost, 6)


def _classify_quota_metric(blob: str) -> str:
    low = blob.lower()
    if any(k in low for k in ("perday", "requestsperday", "rpd", "daily")):
        return "rpd"
    if any(k in low for k in ("token", "tpm", "input_token")):
        return "tpm"
    if any(k in low for k in ("spend", "budget", "billing")):
        return "spend"
    return "rpm"


def _extract_error_details(details: list[Any]) -> tuple[str, float]:
    kind = ""
    retry_s = 0.0
    for d in details:
        if not isinstance(d, dict):
            continue
        t = str(d.get("@type") or "")
        if "RetryInfo" in t:
            m = _RETRY_SEC_RE.search(str(d.get("retryDelay") or ""))
            if m:
                retry_s = max(retry_s, float(m.group(1)))
        elif "QuotaFailure" in t:
            viols = d.get("violations") or []
            blob = " ".join(str(v.get("quotaId") or "") + " " + str(v.get("quotaMetric") or "") for v in viols if isinstance(v, dict))
            kind = _classify_quota_metric(blob)
    return kind, retry_s


def parse_gemini_error(status_code: int, raw_text: str) -> dict[str, Any]:
    """Parse Google API JSON error into structured kind (auth/rpd/rpm/tpm/spend/http) & retry_after_s."""
    message = (raw_text or "").strip()[:260]
    kind = "auth" if status_code in (401, 403) else ("rpm" if status_code == 429 else "http")
    retry_s = 0.0
    try:
        err = (json.loads(raw_text or "{}") or {}).get("error") or {}
        if isinstance(err, dict):
            message = str(err.get("message") or message)[:260]
            det_kind, det_retry = _extract_error_details(err.get("details") or [])
            if det_kind:
                kind = det_kind
            retry_s = det_retry
    except Exception:
        pass
    if status_code == 429 and retry_s <= 0:
        retry_s = 300.0 if kind == "rpd" else 60.0
    return {"code": int(status_code), "kind": kind, "message": sanitize_error_text(message), "retry_after_s": retry_s}


def _model_sort_key(name: str) -> tuple[int, str]:
    for idx, pref in enumerate(_RECOMMENDED_PREFIXES):
        if name.startswith(pref):
            return idx, name
    return len(_RECOMMENDED_PREFIXES), name


def list_gemini_models(api_key: str, *, proxy_url: str = "", timeout: float = 15.0) -> dict[str, Any]:
    """Validate a Gemini API key and fetch generateContent models (0 tokens consumed)."""
    from curl_cffi import requests as cffi_req

    t0 = time.monotonic()
    r = cffi_req.get(
        f"{GEMINI_BASE_URL}/models?pageSize=100",
        headers={"x-goog-api-key": api_key.strip()},
        proxies=build_curl_proxies(proxy_url) or None,
        timeout=timeout,
    )
    lat_ms = int((time.monotonic() - t0) * 1000)
    if r.status_code >= 400:
        err = parse_gemini_error(r.status_code, r.text)
        return {"ok": False, "latency_ms": lat_ms, "models": [], "error": err}
    raw_models = (r.json() or {}).get("models") or []
    names = sorted(
        {
            str(m.get("name") or "").removeprefix("models/")
            for m in raw_models
            if isinstance(m, dict) and "generateContent" in (m.get("supportedGenerationMethods") or [])
        },
        key=_model_sort_key,
    )
    return {"ok": True, "latency_ms": lat_ms, "models": [n for n in names if n], "error": None}


def build_gemini_parts(prompt: str, attachments: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for att in attachments or []:
        lp = att.get("local_path")
        if not lp:
            continue
        p = Path(lp)
        if not p.is_file():
            continue
        data = p.read_bytes()
        mime = str(att.get("mime_type") or mimetypes.guess_type(p.name)[0] or "application/octet-stream")
        if (mime.startswith(("image/", "audio/")) or mime == "application/pdf") and len(data) <= _INLINE_MAX_BYTES:
            parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode("ascii")}})
        elif mime.startswith("text/") or p.suffix.lower() in (".md", ".txt", ".json", ".csv", ".py", ".js", ".ts"):
            snippet = data.decode("utf-8", "replace")[:60_000]
            parts.append({"text": f"[Lampiran {att.get('filename') or p.name}]\n{snippet}"})
    parts.append({"text": prompt or ""})
    return parts


def _merge_usage(acc: dict[str, int], meta: dict[str, Any]) -> None:
    if not isinstance(meta, dict):
        return
    for src, dst in (
        ("promptTokenCount", "prompt_tokens"),
        ("candidatesTokenCount", "output_tokens"),
        ("thoughtsTokenCount", "thought_tokens"),
        ("cachedContentTokenCount", "cached_tokens"),
        ("totalTokenCount", "total_tokens"),
    ):
        val = meta.get(src)
        if isinstance(val, (int, float)):
            acc[dst] = max(acc.get(dst, 0), int(val))


def _extract_sse_chunk(raw_json: str, out_parts: list[str], usage: dict[str, int]) -> bool:
    try:
        obj = json.loads(raw_json)
    except Exception:
        return False
    _merge_usage(usage, obj.get("usageMetadata") or {})
    changed = False
    for cand in obj.get("candidates") or []:
        if not isinstance(cand, dict):
            continue
        for part in (cand.get("content") or {}).get("parts") or []:
            if isinstance(part, dict) and not part.get("thought") and isinstance(part.get("text"), str):
                out_parts.append(part["text"])
                changed = True
    return changed


def _build_gen_body(
    parts: list[dict[str, Any]],
    system_instruction: str,
    temperature: float | None,
    max_tokens: int | None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"contents": [{"role": "user", "parts": parts}]}
    if system_instruction.strip():
        body["systemInstruction"] = {"parts": [{"text": system_instruction.strip()}]}
    cfg: dict[str, Any] = {}
    if temperature is not None:
        cfg["temperature"] = float(temperature)
    if max_tokens is not None:
        cfg["maxOutputTokens"] = int(max_tokens)
    if cfg:
        body["generationConfig"] = cfg
    return body


def stream_gemini_generate(
    api_key: str,
    model: str,
    parts: list[dict[str, Any]],
    *,
    system_instruction: str = "",
    proxy_url: str = "",
    temperature: float | None = None,
    max_tokens: int | None = None,
    on_delta: Callable[[str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Stream Gemini generateContent SSE and collect exact usageMetadata."""
    from curl_cffi import requests as cffi_req

    t0 = time.monotonic()
    clean_model = (model or "gemini-2.5-flash").strip().removeprefix("models/")
    url = f"{GEMINI_BASE_URL}/models/{clean_model}:streamGenerateContent?alt=sse"
    body = _build_gen_body(parts, system_instruction, temperature, max_tokens)
    usage = {"prompt_tokens": 0, "output_tokens": 0, "thought_tokens": 0, "cached_tokens": 0, "total_tokens": 0}
    out_parts: list[str] = []

    with cffi_req.Session() as sess:
        r = sess.post(
            url,
            headers={"x-goog-api-key": api_key.strip(), "Content-Type": "application/json"},
            json=body,
            proxies=build_curl_proxies(proxy_url) or None,
            stream=True,
            timeout=timeout,
        )
        if r.status_code >= 400:
            err_text = r.text if hasattr(r, "text") else b"".join(r.iter_content()).decode("utf-8", "replace")
            return {
                "ok": False, "text": "", "usage": usage,
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "status_code": r.status_code, "error": parse_gemini_error(r.status_code, err_text),
            }
        for line in r.iter_lines():
            if is_cancelled and is_cancelled():
                break
            if not line:
                continue
            s = line.decode("utf-8", "replace") if isinstance(line, (bytes, bytearray)) else str(line)
            if not s.startswith("data:"):
                continue
            payload = s[5:].strip()
            if payload and payload != "[DONE]" and _extract_sse_chunk(payload, out_parts, usage) and on_delta:
                on_delta("".join(out_parts))

    if usage["total_tokens"] <= 0:
        usage["total_tokens"] = usage["prompt_tokens"] + usage["output_tokens"] + usage["thought_tokens"]
    return {
        "ok": True,
        "text": "".join(out_parts).strip(),
        "usage": usage,
        "duration_ms": int((time.monotonic() - t0) * 1000),
        "status_code": 200,
        "error": None,
    }


def record_and_publish_gemini_result(
    conn_row: dict[str, Any],
    model: str,
    result: dict[str, Any],
    *,
    source: str = "chat",
    room_id: str = "",
) -> None:
    pt = pacific_day_window()
    u = result.get("usage") or {}
    ok = bool(result.get("ok"))
    err = result.get("error") or {}
    status_code = int(result.get("status_code") or (200 if ok else 500))
    cost = estimate_gemini_cost_usd(
        str(conn_row.get("tier") or "free"), model,
        int(u.get("prompt_tokens") or 0), int(u.get("output_tokens") or 0),
        int(u.get("thought_tokens") or 0), int(u.get("cached_tokens") or 0),
    )
    cooldown_until = ""
    if not ok and status_code == 429:
        retry_s = float(err.get("retry_after_s") or 60.0)
        cooldown_until = (datetime.now(timezone.utc) + timedelta(seconds=retry_s)).isoformat()
    with db.get_db() as conn:
        gemini_db.record_gemini_usage(
            conn,
            connector_id=conn_row["id"],
            project_label=str(conn_row.get("project_label") or "default"),
            model=model,
            source=source,
            room_id=room_id,
            prompt_tokens=int(u.get("prompt_tokens") or 0),
            output_tokens=int(u.get("output_tokens") or 0),
            thought_tokens=int(u.get("thought_tokens") or 0),
            cached_tokens=int(u.get("cached_tokens") or 0),
            total_tokens=int(u.get("total_tokens") or 0),
            cost_usd=cost,
            status_code=status_code,
            ok=ok,
            error_kind=str(err.get("kind") or ""),
            duration_ms=int(result.get("duration_ms") or 0),
            date_pt=pt["date_pt"],
        )
        gemini_db.update_connector_health(
            conn,
            conn_row["id"],
            status="online" if ok else ("cooldown" if status_code == 429 else "error"),
            latency_ms=int(result.get("duration_ms") or 0),
            error="" if ok else str(err.get("message") or ""),
            error_code=0 if ok else status_code,
            error_kind="" if ok else str(err.get("kind") or ""),
            cooldown_until=cooldown_until,
        )
    bus.publish("gemini.usage_changed", {"connector_id": conn_row["id"]})


class GeminiAccountClient:
    """Async adapter so a Gemini API key connector can sit inside Majelis rooms."""

    def __init__(self, api_key: str, *, account_id: str, model: str = "gemini-2.5-flash", proxy_url: str = "", hub: Any = None) -> None:
        self.api_key = api_key
        self.account_id = account_id
        self.model = model or "gemini-2.5-flash"
        self.proxy_url = proxy_url
        self.hub = hub

    async def warm(self, session_id: str = "") -> bool:
        return True

    async def wake(self) -> tuple[bool, str]:
        ok, detail, _m = await self.test()
        return ok, detail

    async def test(self) -> tuple[bool, str, str]:
        res = await asyncio.to_thread(list_gemini_models, self.api_key, proxy_url=self.proxy_url)
        with db.get_db() as conn:
            row = gemini_db.get_connector_by_account_id(conn, self.account_id)
            if row:
                err = res.get("error") or {}
                gemini_db.update_connector_health(
                    conn, row["id"],
                    status="online" if res["ok"] else "error",
                    latency_ms=int(res.get("latency_ms") or 0),
                    error="" if res["ok"] else str(err.get("message") or ""),
                    error_code=0 if res["ok"] else int(err.get("code") or 0),
                    error_kind="" if res["ok"] else str(err.get("kind") or ""),
                    available_models=res.get("models") if res["ok"] else None,
                )
        bus.publish("gemini.usage_changed", {"account_id": self.account_id})
        if res["ok"]:
            return True, f"Gemini API OK · {len(res['models'])} model · {res['latency_ms']}ms", self.model
        err_msg = (res.get("error") or {}).get("message") or "Gagal validasi API key."
        return False, err_msg, self.model

    def _decrypt_connector(self, row: dict[str, Any]) -> tuple[str, str]:
        if self.hub is None:
            return self.api_key, self.proxy_url
        key = self.hub.secrets.decrypt(bytes(row["encrypted_key"]), f"gemini-key:{row['id']}".encode("utf-8"))
        px = ""
        if row.get("encrypted_proxy"):
            px = self.hub.secrets.decrypt(bytes(row["encrypted_proxy"]), f"gemini-proxy:{row['id']}".encode("utf-8"))
        return key, px

    async def _run_with_failover(
        self,
        parts: list[dict[str, Any]],
        on_delta: Callable[[str], None] | None,
        cancel_event: asyncio.Event | None,
        timeout: float,
    ) -> dict[str, Any]:
        with db.get_db() as conn:
            primary = gemini_db.get_connector_by_account_id(conn, self.account_id)
        loop = asyncio.get_running_loop()
        delta_cb = (lambda t: loop.call_soon_threadsafe(on_delta, t)) if on_delta else None
        is_cancel = (lambda: bool(cancel_event and cancel_event.is_set()))
        candidates = [primary] if primary else []
        last_res: dict[str, Any] = {"ok": False, "text": "", "error": {"message": "Konektor Gemini tidak ditemukan."}}
        seen: set[str] = set()
        for attempt in range(2):
            row = candidates[0] if candidates else None
            if row:
                seen.add(row["id"])
                key, px = self._decrypt_connector(row)
                model = str(row.get("default_model") or self.model)
            else:
                key, px, model = self.api_key, self.proxy_url, self.model
            duty = str((row or {}).get("agent_duty") or "advisor_reviewer")
            sys_inst = gemini_duty_meta(duty)["system_instruction"]
            res = await asyncio.to_thread(
                stream_gemini_generate, key, model, parts,
                system_instruction=sys_inst, proxy_url=px, on_delta=delta_cb,
                is_cancelled=is_cancel, timeout=timeout,
            )
            if row:
                record_and_publish_gemini_result(row, model, res, source="chat")
            last_res = res
            if res.get("ok") or res.get("status_code") != 429 or attempt > 0:
                return res
            with db.get_db() as conn:
                alt = gemini_db.pick_healthy_connector(conn, exclude_ids=seen)
            if not alt:
                return res
            candidates = [alt]
        return last_res

    async def reply(
        self,
        prompt: str,
        *,
        session_id: str = "",
        room_title: str = "Majelis",
        attachments: list[dict[str, Any]] | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_activity: Callable[[dict[str, str]], None] | None = None,
        cancel_event: asyncio.Event | None = None,
        timeout: float = 180.0,
    ) -> ReplyResult:
        del room_title, on_activity
        parts = await asyncio.to_thread(build_gemini_parts, prompt, attachments)
        res = await self._run_with_failover(parts, on_delta, cancel_event, timeout)
        if res.get("ok"):
            return ReplyResult(ok=True, text=res.get("text") or "(kosong)", session_id=session_id)
        err = res.get("error") or {}
        return ReplyResult(ok=False, error=str(err.get("message") or "Gemini API error")[:280], session_id=session_id)

    async def close(self) -> None:
        return None
