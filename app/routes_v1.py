"""Unified pooled OpenAI-compatible /v1 API (v9.3.0): /v1/models & /v1/chat/completions."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Callable, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app import db, gemini_client, gemini_db, resilience

router = APIRouter()
_hub_getter: Callable | None = None
_in_flight: dict[str, int] = {}

POOL_STRATEGIES: dict[str, str] = {
    "muse-pool": "best-quota",
    "muse-best-quota": "best-quota",
    "muse-lowest-latency": "lowest-latency",
    "muse-least-busy": "least-busy",
}


def bind_v1_hub(getter: Callable) -> APIRouter:
    global _hub_getter
    _hub_getter = getter
    return router


class ChatMessageIn(BaseModel):
    role: Literal["system", "user", "assistant", "tool"] = "user"
    content: str | list = Field(default="")


class ChatCompletionIn(BaseModel):
    model: str = Field(default="muse-pool", min_length=1, max_length=120)
    messages: list[ChatMessageIn] = Field(min_length=1, max_length=100)
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None


def _extract_api_key(request: Request) -> str:
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (request.headers.get("x-api-key") or "").strip()


def _require_v1_key(request: Request, tier: str) -> dict:
    raw = _extract_api_key(request)
    if not raw:
        raise HTTPException(status_code=401, detail="API key wajib (Authorization: Bearer atau X-API-Key).")
    with db.get_db() as conn:
        key = db.verify_api_key(conn, raw, tier)
    if not key:
        raise HTTPException(status_code=401, detail="API key tidak sah atau tier kurang.")
    return key


def _extract_text_content(content: str | list) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [str(p.get("text") or "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
        return "\n".join(x for x in parts if x).strip()
    return str(content or "").strip()


def _flatten_messages(messages: list[ChatMessageIn]) -> str:
    lines: list[str] = []
    for msg in messages:
        text = _extract_text_content(msg.content)
        if not text:
            continue
        if msg.role == "system":
            lines.append(f"[Instruksi Sistem]\n{text}")
        elif msg.role == "assistant":
            lines.append(f"[Asisten]: {text}")
        elif msg.role == "tool":
            lines.append(f"[Tool]: {text}")
        else:
            lines.append(text if len(messages) == 1 else f"[Pengguna]: {text}")
    return "\n\n".join(lines).strip()


def _pick_target_account(model: str, exclude_ids: set[str]) -> tuple[dict | None, str]:
    with db.get_db() as conn:
        if model.startswith("muse/"):
            wanted = model[5:].strip().lower()
            for acct in db.list_accounts(conn):
                if acct.get("enabled", 1) and acct["id"] not in exclude_ids and acct["name"].strip().lower() == wanted:
                    return acct, "direct"
            return None, "direct"
        strategy = POOL_STRATEGIES.get(model, "best-quota")
        pick = resilience.pick_pooled_account(conn, strategy, in_flight=_in_flight, exclude_ids=exclude_ids)
        if not pick:
            return None, strategy
        acct = db.get_account(conn, pick["id"])
        return acct, strategy


async def _invoke_one_account(hub, acct: dict, prompt: str) -> tuple[bool, str, str]:
    aid = acct["id"]
    _in_flight[aid] = _in_flight.get(aid, 0) + 1
    try:
        client = hub._get_client(acct)
        res = await asyncio.wait_for(
            client.reply(prompt, session_id="", room_title="API Pool"),
            timeout=180.0,
        )
        ok = bool(getattr(res, "ok", False))
        text = str(getattr(res, "text", "") or "")
        err = str(getattr(res, "error", "") or "")
        with db.get_db() as conn:
            resilience.record_success(conn, "account", aid) if ok else resilience.record_failure(conn, "account", aid, err)
            db.record_usage(conn, aid, "api-v1", len(prompt), len(text), ok=ok)
        return ok, text, err
    except Exception as exc:
        err = str(exc)[:240]
        with db.get_db() as conn:
            resilience.record_failure(conn, "account", aid, err)
        return False, "", err
    finally:
        left = _in_flight.get(aid, 1) - 1
        if left <= 0:
            _in_flight.pop(aid, None)
        else:
            _in_flight[aid] = left


async def _run_pooled_chat(hub, model: str, prompt: str) -> tuple[dict, str]:
    excluded: set[str] = set()
    last_err = "Tidak ada akun muse.ai siap pakai di pool."
    max_attempts = 1 if model.startswith("muse/") else 2
    for _ in range(max_attempts):
        acct, _strategy = _pick_target_account(model, excluded)
        if not acct:
            break
        excluded.add(acct["id"])
        ok, text, err = await _invoke_one_account(hub, acct, prompt)
        if ok:
            return acct, text
        last_err = err or f"Akun {acct['name']} gagal menjawab."
    raise HTTPException(status_code=503, detail=last_err)


def _decrypt_gemini_creds(hub, row: dict) -> tuple[str, str]:
    api_key = hub.secrets.decrypt(bytes(row["encrypted_key"]), f"gemini-key:{row['id']}".encode("utf-8"))
    px = hub.secrets.decrypt(bytes(row["encrypted_proxy"]), f"gemini-proxy:{row['id']}".encode("utf-8")) if row.get("encrypted_proxy") else ""
    return api_key, px


async def _run_gemini_v1_chat(hub, model: str, prompt: str, temperature: float | None, max_tokens: int | None) -> tuple[dict, str, dict]:
    hint = model.split("/", 1)[1].strip() if model.startswith("gemini/") else ""
    excluded: set[str] = set()
    last_err = "Tidak ada konektor Gemini API aktif."
    for _ in range(3):
        with db.get_db() as conn:
            row = gemini_db.pick_healthy_connector(conn, model_hint=hint, exclude_ids=excluded)
        if not row:
            break
        excluded.add(row["id"])
        api_key, px = _decrypt_gemini_creds(hub, row)
        chosen_model = hint or str(row.get("default_model") or "gemini-2.5-flash")
        res = await asyncio.to_thread(
            gemini_client.stream_gemini_generate, api_key, chosen_model, [{"text": prompt}],
            proxy_url=px, temperature=temperature, max_tokens=max_tokens,
        )
        gemini_client.record_and_publish_gemini_result(row, chosen_model, res, source="v1")
        if res.get("ok"):
            return {"name": row["label"]}, str(res.get("text") or ""), res.get("usage") or {}
        last_err = str((res.get("error") or {}).get("message") or last_err)
        if res.get("status_code") != 429:
            break
    raise HTTPException(status_code=503, detail=last_err)


def _completion_payload(cid: str, model: str, acct_name: str, text: str, created: int, usage: dict | None = None) -> dict:
    u = usage or {}
    pt = int(u.get("prompt_tokens") or 0)
    ct = int(u.get("output_tokens") or 0) + int(u.get("thought_tokens") or 0)
    tt = int(u.get("total_tokens") or (pt + ct))
    return {
        "id": cid,
        "object": "chat.completion",
        "created": created,
        "model": model,
        "x_muse_account": acct_name,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": tt},
    }


def _stream_sse(cid: str, model: str, acct_name: str, text: str, created: int):
    step = 64
    head = {
        "id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
        "x_muse_account": acct_name,
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
    }
    yield f"data: {json.dumps(head, ensure_ascii=False)}\n\n"
    for i in range(0, len(text), step):
        chunk = {
            "id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
            "choices": [{"index": 0, "delta": {"content": text[i:i + step]}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
    tail = {
        "id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    yield f"data: {json.dumps(tail, ensure_ascii=False)}\n\n"
    yield "data: [DONE]\n\n"


@router.get("/v1/models")
def v1_models(request: Request) -> dict:
    _require_v1_key(request, "read")
    now_ts = int(time.time())
    models = [
        {"id": mid, "object": "model", "created": now_ts, "owned_by": "majelis-muse"}
        for mid in POOL_STRATEGIES
    ]
    with db.get_db() as conn:
        for acct in db.list_accounts(conn):
            if acct.get("enabled", 1) and acct.get("kind", "muse") == "muse":
                models.append({
                    "id": f"muse/{acct['name']}",
                    "object": "model",
                    "created": now_ts,
                    "owned_by": "muse.ai",
                })
        gem_conns = [c for c in gemini_db.list_connectors(conn) if c.get("enabled")]
        if gem_conns:
            models.append({"id": "gemini-pool", "object": "model", "created": now_ts, "owned_by": "google-gemini"})
            for m in sorted({c.get("default_model") for c in gem_conns if c.get("default_model")}):
                models.append({"id": f"gemini/{m}", "object": "model", "created": now_ts, "owned_by": "google-gemini"})
    return {"object": "list", "data": models}


@router.post("/v1/chat/completions")
async def v1_chat_completions(request: Request, payload: ChatCompletionIn):
    _require_v1_key(request, "generate")
    assert _hub_getter is not None
    prompt = _flatten_messages(payload.messages)
    if not prompt:
        raise HTTPException(status_code=422, detail="Pesan tidak boleh kosong.")
    exact_usage: dict | None = None
    if payload.model == "gemini-pool" or payload.model.startswith("gemini/"):
        acct, text, exact_usage = await _run_gemini_v1_chat(_hub_getter(), payload.model, prompt, payload.temperature, payload.max_tokens)
    else:
        acct, text = await _run_pooled_chat(_hub_getter(), payload.model, prompt)
    cid = f"chatcmpl-{uuid.uuid4().hex[:16]}"
    created = int(time.time())
    if payload.stream:
        return StreamingResponse(
            _stream_sse(cid, payload.model, acct["name"], text, created),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )
    return _completion_payload(cid, payload.model, acct["name"], text, created, exact_usage)
