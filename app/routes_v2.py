"""FastAPI v2 router: SSE events, multi-account providers, direct Muse login,
editable seat profiles, room modes, media uploads, schedules, and Briefing API.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from app import auditlog, auth, database as db, db_v2
from app.attachments import AttachmentError, AttachmentStore
from app.crypto import SecretStore
from app.events import bus
from app.muse_login import BrowserLoginError, BrowserLoginManager
from app.muse_protocol import CookieParseError, DirectMuseClient, mask_cookies, parse_cookies
from app.providers import build_client, validate_provider_url
from app.scheduler import ScheduleError, compute_next_run, enqueue_scheduled_prompt

router = APIRouter()
DATA_DIR = Path(__file__).parent.parent / "data"
KEY_PATH = DATA_DIR / "secret.key"
UPLOAD_STORE = AttachmentStore(DATA_DIR / "uploads")
LOGIN_MANAGER = BrowserLoginManager()


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class AccountIn(BaseModel):
    id: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    kind: str = Field(min_length=1, max_length=32)
    endpoint: str = Field(default="", max_length=300)
    model_id: str = Field(default="", max_length=200)
    secret: str | None = Field(default=None, max_length=60_000)
    hint: str = Field(default="", max_length=120)
    enabled: bool = True


class MuseLoginStartIn(BaseModel):
    email: str = Field(min_length=3, max_length=160)


class MuseLoginCompleteIn(BaseModel):
    session_id: str = Field(min_length=4, max_length=64)
    code: str = Field(min_length=1, max_length=128)
    account_name: str = Field(default="Muse Direct", max_length=80)
    account_id: str | None = Field(default=None, max_length=64)


class SeatProfileIn(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=32)
    role: str | None = Field(default=None, max_length=80)
    persona: str | None = Field(default=None, max_length=4000)
    provider: str | None = Field(default=None, max_length=32)
    account_id: str | None = Field(default=None, max_length=64)
    clear_account: bool = False
    skills: str | None = Field(default=None, max_length=8000)
    soul: str | None = Field(default=None, max_length=4000)


class CustomSeatIn(BaseModel):
    id: str = Field(min_length=2, max_length=32)
    name: str = Field(min_length=1, max_length=32)
    role: str = Field(min_length=1, max_length=80)
    persona: str = Field(default="", max_length=4000)
    provider: str = Field(default="muse", max_length=32)
    account_id: str | None = Field(default=None, max_length=64)
    skills: str = Field(default="", max_length=8000)
    soul: str = Field(default="", max_length=4000)


class RoomModeIn(BaseModel):
    auto_mode: str = Field(min_length=1, max_length=32)
    default_seat_id: str | None = Field(default=None, max_length=32)


class ScheduleIn(BaseModel):
    room_id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=80)
    prompt: str = Field(min_length=1, max_length=4000)
    schedule_type: str = Field(default="daily", max_length=24)
    time_hm: str = Field(default="09:00", max_length=8)
    interval_minutes: int = Field(default=60, ge=1, le=1440)
    weekdays: str = Field(default="1,2,3,4,5", max_length=32)
    window_start: str = Field(default="", max_length=8)
    window_end: str = Field(default="", max_length=8)
    date_start: str = Field(default="", max_length=16)
    date_end: str = Field(default="", max_length=16)
    timezone: str = Field(default="Asia/Jakarta", max_length=64)
    enabled: bool = True


class BriefingTokenIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scope: str = Field(default="brief", max_length=32)


class BriefIn(BaseModel):
    room_id: str = Field(default="#umum", min_length=1, max_length=64)
    seat_id: str | None = Field(default=None, max_length=32)
    prompt: str = Field(min_length=1, max_length=12_000)


# ---------------------------------------------------------------------------
# SSE realtime event stream
# ---------------------------------------------------------------------------


@router.get("/api/events", tags=["realtime"])
async def sse_events(request: Request) -> StreamingResponse:
    auth.require_session(request)

    async def _gen():
        yield "event: connected\ndata: {\"ok\":true}\n\n"
        gen = bus.subscribe()
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(gen.__anext__(), timeout=20.0)
                    yield f"id: {msg['id']}\nevent: {msg['event']}\ndata: {json.dumps(msg['data'], ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            await gen.aclose()

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Multi-account / multi-provider registry
# ---------------------------------------------------------------------------


@router.get("/api/accounts", tags=["providers"])
def list_accounts(request: Request) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        return {"accounts": db_v2.list_accounts(conn)}


@router.post("/api/accounts", tags=["providers"])
def save_account(request: Request, payload: AccountIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    if payload.kind not in db_v2.ACCOUNT_KINDS:
        raise HTTPException(status_code=422, detail="Jenis akun tidak didukung.")

    account_id = (payload.id or f"{payload.kind}-{uuid.uuid4().hex[:8]}").strip()
    endpoint = payload.endpoint.strip()
    if payload.kind != "muse_direct":
        try:
            endpoint = validate_provider_url(endpoint)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    with db.get_db() as conn:
        existing = db_v2.get_account(conn, account_id)
        secret_plain = payload.secret
        hint = payload.hint.strip()
        if secret_plain:
            if payload.kind == "muse_direct":
                try:
                    secret_plain = parse_cookies(secret_plain)
                except CookieParseError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc
                hint = hint or mask_cookies(secret_plain)
            ciphertext = SecretStore(KEY_PATH).encrypt(secret_plain, f"acct:{account_id}".encode("utf-8"))
        elif existing:
            ciphertext = bytes(existing["encrypted_secret"])
            hint = hint or existing["hint"]
        else:
            raise HTTPException(status_code=422, detail="Kredensial/Cookie wajib diisi untuk akun baru.")

        db_v2.upsert_account(
            conn, account_id, payload.name.strip(), payload.kind, endpoint,
            payload.model_id.strip(), ciphertext, hint=hint, enabled=payload.enabled,
        )
    auditlog.log_event("account_saved", account_id=account_id, kind=payload.kind)
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True, "id": account_id}


@router.delete("/api/accounts/{account_id}", tags=["providers"])
def remove_account(request: Request, account_id: str) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        if not db_v2.delete_account(conn, account_id):
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    auditlog.log_event("account_deleted", account_id=account_id)
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True}


@router.post("/api/accounts/{account_id}/test", tags=["providers"])
async def test_account(request: Request, account_id: str) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        acct = db_v2.get_account(conn, account_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    secret = SecretStore(KEY_PATH).decrypt(bytes(acct["encrypted_secret"]), f"acct:{account_id}".encode("utf-8"))
    if acct["kind"] == "muse_direct":
        client = DirectMuseClient(secret, vm_id=acct.get("vm_id") or "")
        result = await client.test_connection()
        with db.get_db() as conn:
            db_v2.update_account_status(conn, account_id, "ok" if result.ok else "error", vm_id=client.vm_id or None)
        return {"ok": result.ok, "error": result.error, "models": list(result.models), "vm_id": client.vm_id}
    client = build_client(
        {"provider_type": acct["kind"], "endpoint": acct["endpoint"], "model_id": acct["model_id"]}, secret
    )
    result = await client.list_models()
    with db.get_db() as conn:
        db_v2.update_account_status(conn, account_id, "ok" if result.ok else "error")
    return {"ok": result.ok, "error": result.error, "models": list(result.models)}


# ---------------------------------------------------------------------------
# Headless browser auto-login for muse.ai
# ---------------------------------------------------------------------------


@router.post("/api/muse/login/start", tags=["providers"])
async def muse_login_start(request: Request, payload: MuseLoginStartIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    try:
        return await LOGIN_MANAGER.start(payload.email)
    except BrowserLoginError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/muse/login/complete", tags=["providers"])
async def muse_login_complete(request: Request, payload: MuseLoginCompleteIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    try:
        cookies = parse_cookies(await LOGIN_MANAGER.complete(payload.session_id, payload.code))
    except (BrowserLoginError, CookieParseError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    account_id = (payload.account_id or f"muse-{uuid.uuid4().hex[:8]}").strip()
    ciphertext = SecretStore(KEY_PATH).encrypt(cookies, f"acct:{account_id}".encode("utf-8"))
    with db.get_db() as conn:
        db_v2.upsert_account(
            conn, account_id, payload.account_name.strip() or "Muse Direct",
            "muse_direct", "https://muse.ai", "muse-direct", ciphertext,
            hint=mask_cookies(cookies), enabled=True, status="logged_in",
        )
    auditlog.log_event("muse_browser_login_ok", account_id=account_id)
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True, "account_id": account_id}


@router.post("/api/muse/login/cancel", tags=["providers"])
async def muse_login_cancel(request: Request, session_id: str) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    await LOGIN_MANAGER.cancel(session_id)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Editable seat profiles, skills, custom seats & room modes
# ---------------------------------------------------------------------------


@router.get("/api/seats/full", tags=["seats"])
def seats_full(request: Request) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        return {"seats": db_v2.list_seats_full(conn)}


@router.post("/api/seats", tags=["seats"])
def create_custom_seat(request: Request, payload: CustomSeatIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    seat_id = payload.id.strip().lower()
    if not seat_id.replace("_", "").replace("-", "").isalnum():
        raise HTTPException(status_code=422, detail="ID kursi hanya boleh huruf, angka, - atau _.")
    if " " in payload.name.strip():
        raise HTTPException(status_code=422, detail="Nama kursi tidak boleh mengandung spasi.")
    with db.get_db() as conn:
        try:
            db_v2.create_seat(
                conn, seat_id, payload.name.strip(), payload.role.strip(),
                payload.persona.strip(), payload.provider, payload.account_id,
                payload.skills.strip(), payload.soul.strip(),
            )
        except Exception as exc:
            raise HTTPException(status_code=409, detail="ID kursi sudah dipakai.") from exc
    bus.publish("seats.changed", {"seat_id": seat_id})
    return {"ok": True, "seat_id": seat_id}


@router.put("/api/seats/{seat_id}/profile", tags=["seats"])
def update_seat_profile(request: Request, seat_id: str, payload: SeatProfileIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    if payload.display_name and " " in payload.display_name:
        raise HTTPException(status_code=422, detail="Nama kursi tidak boleh mengandung spasi.")
    with db.get_db() as conn:
        ok = db_v2.update_seat_profile(
            conn, seat_id,
            display_name=payload.display_name, role=payload.role, persona=payload.persona,
            provider=payload.provider, account_id=payload.account_id,
            clear_account=payload.clear_account, skills=payload.skills, soul=payload.soul,
        )
        if not ok:
            raise HTTPException(status_code=404, detail="Kursi tidak ditemukan.")
    bus.publish("seats.changed", {"seat_id": seat_id})
    return {"ok": True}


@router.put("/api/rooms/{room_id}/mode", tags=["rooms"])
def set_room_mode(request: Request, room_id: str, payload: RoomModeIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        try:
            if not db_v2.update_room_mode(conn, room_id, payload.auto_mode, payload.default_seat_id):
                raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    bus.publish("room.updated", {"room_id": room_id, "auto_mode": payload.auto_mode})
    return {"ok": True}


# ---------------------------------------------------------------------------
# Attachments & authenticated media serving
# ---------------------------------------------------------------------------


@router.post("/api/rooms/{room_id}/attachments", tags=["media"])
async def upload_attachment(request: Request, room_id: str, file: UploadFile = File(...)) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    data = await file.read()
    with db.get_db() as conn:
        if not db.get_room(conn, room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        try:
            meta = UPLOAD_STORE.save(file.filename or "upload.bin", data, file.content_type)
        except AttachmentError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        db_v2.add_attachment(
            conn, meta["id"], room_id, meta["filename"], meta["mime_type"],
            meta["size_bytes"], meta["storage_rel"],
        )
    bus.publish("attachment.created", {"room_id": room_id, "id": meta["id"], "filename": meta["filename"]})
    return {"ok": True, "attachment": {**meta, "url": f"/api/media/{meta['id']}"}}


@router.get("/api/rooms/{room_id}/attachments", tags=["media"])
def list_attachments(request: Request, room_id: str) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        rows = db_v2.list_room_attachments(conn, room_id)
    for row in rows:
        row["url"] = f"/api/media/{row['id']}"
    return {"attachments": rows}


@router.get("/api/media/{att_id}", tags=["media"])
def get_media(request: Request, att_id: str) -> FileResponse:
    auth.require_session(request)
    with db.get_db() as conn:
        att = db_v2.get_attachment(conn, att_id)
    if not att:
        raise HTTPException(status_code=404, detail="Lampiran tidak ditemukan.")
    try:
        path = UPLOAD_STORE.resolve_path(att["storage_rel"])
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="File lampiran tidak ada di disk.") from exc
    return FileResponse(path, media_type=att["mime_type"], filename=att["filename"])


# ---------------------------------------------------------------------------
# Scheduled discussions
# ---------------------------------------------------------------------------


@router.get("/api/schedules", tags=["schedules"])
def list_schedules(request: Request, room_id: str | None = None) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        return {"schedules": db_v2.list_schedules(conn, room_id)}


@router.post("/api/schedules", tags=["schedules"])
def create_schedule(request: Request, payload: ScheduleIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    fields = payload.model_dump()
    try:
        fields["next_run_at"] = compute_next_run(fields) if payload.enabled else None
    except ScheduleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with db.get_db() as conn:
        if not db.get_room(conn, payload.room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        sid = db_v2.create_schedule(conn, fields)
    bus.publish("schedules.changed", {"room_id": payload.room_id, "schedule_id": sid})
    return {"ok": True, "id": sid, "next_run_at": fields["next_run_at"]}


@router.put("/api/schedules/{schedule_id}", tags=["schedules"])
def edit_schedule(request: Request, schedule_id: int, payload: ScheduleIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    fields = payload.model_dump()
    try:
        fields["next_run_at"] = compute_next_run(fields) if payload.enabled else None
    except ScheduleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with db.get_db() as conn:
        if not db_v2.update_schedule(conn, schedule_id, fields):
            raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
    bus.publish("schedules.changed", {"room_id": payload.room_id, "schedule_id": schedule_id})
    return {"ok": True, "next_run_at": fields["next_run_at"]}


@router.delete("/api/schedules/{schedule_id}", tags=["schedules"])
def remove_schedule(request: Request, schedule_id: int) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        item = db_v2.get_schedule(conn, schedule_id)
        if not item or not db_v2.delete_schedule(conn, schedule_id):
            raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
    bus.publish("schedules.changed", {"room_id": item["room_id"], "schedule_id": schedule_id})
    return {"ok": True}


@router.post("/api/schedules/{schedule_id}/run", tags=["schedules"])
def run_schedule_now(request: Request, schedule_id: int) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        item = db_v2.get_schedule(conn, schedule_id)
        if not item:
            raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
        task_id = enqueue_scheduled_prompt(conn, item["room_id"], item["prompt"], item.get("name", ""))
    return {"ok": True, "task_id": task_id}


# ---------------------------------------------------------------------------
# Local Briefing API (Bearer token scoped — for Hermes / CLI / MCP agents)
# ---------------------------------------------------------------------------


def _require_briefing_token(request: Request) -> dict:
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Bearer token diperlukan.")
    raw = header[7:].strip()
    with db.get_db() as conn:
        tok = db_v2.verify_briefing_token(conn, raw)
    if not tok:
        raise HTTPException(status_code=401, detail="Token briefing tidak valid.")
    return tok


@router.get("/api/briefing-tokens", tags=["briefing"])
def get_briefing_tokens(request: Request) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        return {"tokens": db_v2.list_briefing_tokens(conn)}


@router.post("/api/briefing-tokens", tags=["briefing"])
def issue_briefing_token(request: Request, payload: BriefingTokenIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    token_id = f"btk_{uuid.uuid4().hex[:8]}"
    raw = f"mjl_{secrets.token_urlsafe(32)}"
    with db.get_db() as conn:
        db_v2.create_briefing_token(conn, token_id, payload.name.strip(), raw, payload.scope)
    auditlog.log_event("briefing_token_created", token_id=token_id, name=payload.name.strip())
    return {"ok": True, "id": token_id, "token": raw}


@router.delete("/api/briefing-tokens/{token_id}", tags=["briefing"])
def revoke_briefing_token(request: Request, token_id: str) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        if not db_v2.delete_briefing_token(conn, token_id):
            raise HTTPException(status_code=404, detail="Token tidak ditemukan.")
    return {"ok": True}


@router.get("/api/v1/seats", tags=["briefing"])
def v1_list_seats(request: Request) -> dict:
    _require_briefing_token(request)
    with db.get_db() as conn:
        return {"seats": db_v2.list_seats_full(conn)}


@router.post("/api/v1/brief", tags=["briefing"])
def v1_brief(request: Request, payload: BriefIn) -> dict[str, Any]:
    tok = _require_briefing_token(request)
    text = f"@{payload.seat_id} {payload.prompt}" if payload.seat_id else payload.prompt
    with db.get_db() as conn:
        if not db.get_room(conn, payload.room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        db.add_message(conn, payload.room_id, "owner", f"Agent:{tok['name']}", text, "user")
        deadline = (auth._utcnow() + timedelta(seconds=600)).isoformat()
        task_id = db.create_task(conn, payload.room_id, text, "auto", deadline_at=deadline)
    bus.publish("message.created", {"room_id": payload.room_id, "task_id": task_id})
    auditlog.log_event("brief_created", token_id=tok["id"], task_id=task_id, room=payload.room_id)
    return {"ok": True, "task_id": task_id, "status": "queued"}


@router.get("/api/v1/tasks/{task_id}", tags=["briefing"])
def v1_task_status(request: Request, task_id: int) -> dict:
    _require_briefing_token(request)
    with db.get_db() as conn:
        task = db.get_task(conn, task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Tugas tidak ditemukan.")
        return {"task": task, "steps": db.get_task_steps(conn, task_id)}
