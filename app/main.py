"""Majelis Muse Studio v5.0 — Pure muse.ai Agent Workspace (FastAPI application)."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import db
from app.attachments import AttachmentError, AttachmentStore
from app.events import bus
from app.hub import MuseHub
from app.keepalive import SessionKeepalive
from app.muse_cookies import CookieParseError, mask_cookies, parse_cookies
from app.muse_login import BrowserLoginError, BrowserLoginManager
from app.routes_workspace import bind_hub_getter
from app.scheduler import DiscussionScheduler, ScheduleError, compute_next_run
from app.security import StudioSecurityMiddleware

STATIC_DIR: Final[Path] = Path(__file__).parent / "static"
DATA_DIR: Final[Path] = Path(__file__).parent.parent / "data"
KEY_PATH: Final[Path] = DATA_DIR / "secret.key"

UPLOAD_STORE = AttachmentStore(DATA_DIR / "uploads")
HUB = MuseHub(KEY_PATH, attachment_store=UPLOAD_STORE)
LOGIN_MANAGER = BrowserLoginManager()
SCHEDULER = DiscussionScheduler(HUB)
KEEPALIVE = SessionKeepalive(HUB)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    LOGIN_MANAGER.start_sweeper()
    SCHEDULER.start()
    KEEPALIVE.start()
    try:
        yield
    finally:
        await KEEPALIVE.aclose()
        await SCHEDULER.aclose()
        await LOGIN_MANAGER.aclose()
        await HUB.aclose()


app = FastAPI(title="Majelis Muse Studio", version="5.0.0", lifespan=lifespan)
app.add_middleware(StudioSecurityMiddleware)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(bind_hub_getter(lambda: HUB))


# ---------------------------------------------------------------------------
# Schemas (100% pure muse.ai)
# ---------------------------------------------------------------------------


class MuseAccountIn(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=48)
    desk_role: str = Field(default="Agen Muse", max_length=48)
    role_prompt: str = Field(default="", max_length=3000)
    avatar_style: str = Field(default="cat", max_length=16)
    proxy_url: str = Field(default="", max_length=300)
    secret: str | None = Field(default=None, max_length=60_000)
    enabled: bool = True


class RoomIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    kind: str = Field(default="group", max_length=16)
    member_ids: list[str] = Field(min_length=1, max_length=20)
    auto_mode: str = Field(default="discuss", max_length=16)
    brief: str = Field(default="", max_length=4000)


class RoomUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    auto_mode: str | None = Field(default=None, max_length=16)
    brief: str | None = Field(default=None, max_length=4000)
    member_ids: list[str] | None = Field(default=None, min_length=1, max_length=20)


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=12_000)
    attachments: list[dict] = Field(default_factory=list)


class LoginStartIn(BaseModel):
    email: str = Field(min_length=3, max_length=160)


class LoginCompleteIn(BaseModel):
    session_id: str = Field(min_length=4, max_length=64)
    code: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=48)
    desk_role: str = Field(default="Agen Muse", max_length=48)
    role_prompt: str = Field(default="", max_length=3000)
    avatar_style: str = Field(default="cat", max_length=16)
    proxy_url: str = Field(default="", max_length=300)


class ScheduleIn(BaseModel):
    room_id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=80)
    prompt: str = Field(min_length=1, max_length=4000)
    schedule_type: str = Field(default="daily", max_length=24)
    time_hm: str = Field(default="09:00", max_length=8)
    interval_minutes: int = Field(default=60, ge=1, le=1440)
    weekdays: str = Field(default="1,2,3,4,5", max_length=32)


# ---------------------------------------------------------------------------
# Pages, Health & SSE
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": "pure-muse", "version": "5.0.0"}


@app.get("/api/events")
async def sse_events(request: Request) -> StreamingResponse:
    async def _gen():
        yield 'event: connected\ndata: {"ok":true}\n\n'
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
                except StopAsyncIteration:
                    break
        finally:
            await gen.aclose()

    return StreamingResponse(_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------------------
# Pure muse.ai Accounts
# ---------------------------------------------------------------------------


@app.get("/api/accounts")
def get_accounts() -> dict:
    with db.get_db() as conn:
        return {"accounts": db.list_accounts(conn), "avatars": list(db.AVATAR_STYLES)}


@app.post("/api/accounts")
async def save_account(payload: MuseAccountIn) -> dict:
    with db.get_db() as conn:
        existing = db.get_account(conn, payload.id) if payload.id else None
        secret = (payload.secret or "").strip()
        hint = existing["hint"] if existing else ""
        if secret:
            try:
                secret = parse_cookies(secret)
            except CookieParseError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            hint = mask_cookies(secret)
            aid_tmp = payload.id or f"muse-{abs(hash(payload.name)) % 10**8:08d}"
            ciphertext = HUB.secrets.encrypt(secret, f"acct:{aid_tmp}".encode("utf-8"))
        elif existing:
            aid_tmp = existing["id"]
            ciphertext = bytes(existing["encrypted_secret"])
        else:
            raise HTTPException(status_code=422, detail="Cookie muse.ai wajib diisi (harus ada hatch_sess).")
        try:
            aid = db.upsert_account(
                conn,
                account_id=aid_tmp,
                name=payload.name,
                ciphertext=ciphertext,
                desk_role=payload.desk_role,
                role_prompt=payload.role_prompt,
                avatar_style=payload.avatar_style,
                proxy_url=payload.proxy_url,
                hint=hint,
                enabled=payload.enabled,
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Nama agen Muse sudah dipakai.") from exc
    await HUB.drop_client(aid)
    bus.publish("accounts.changed", {"account_id": aid})
    return {"ok": True, "id": aid}


@app.delete("/api/accounts/{account_id}")
async def remove_account(account_id: str) -> dict:
    await HUB.drop_client(account_id)
    with db.get_db() as conn:
        if not db.delete_account(conn, account_id):
            raise HTTPException(status_code=404, detail="Agen Muse tidak ditemukan.")
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True}


@app.post("/api/accounts/{account_id}/test")
async def test_account(account_id: str) -> dict:
    return await HUB.test_account(account_id)


@app.post("/api/accounts/{account_id}/wake")
async def wake_account(account_id: str) -> dict:
    return await HUB.wake_account(account_id)


# ---------------------------------------------------------------------------
# Headless Muse Email / OTP / 2FA Auto-Login
# ---------------------------------------------------------------------------


@app.post("/api/muse/login/start")
async def muse_login_start(payload: LoginStartIn) -> dict:
    try:
        return await LOGIN_MANAGER.start(payload.email)
    except BrowserLoginError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/muse/login/complete")
async def muse_login_complete(payload: LoginCompleteIn) -> dict:
    try:
        res = await LOGIN_MANAGER.complete(payload.session_id, payload.code)
    except BrowserLoginError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not res.get("done"):
        return {
            "ok": True,
            "needs_more": True,
            "stage": res.get("stage", "totp"),
            "session_id": res.get("session_id", payload.session_id),
            "prompt": res.get("prompt", "Masukkan kode verifikasi tambahan dari muse.ai."),
        }

    try:
        cookies = parse_cookies(str(res.get("cookies") or ""))
    except CookieParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    aid = f"muse-{abs(hash(payload.name)) % 10**8:08d}"
    ciphertext = HUB.secrets.encrypt(cookies, f"acct:{aid}".encode("utf-8"))
    with db.get_db() as conn:
        try:
            aid = db.upsert_account(
                conn,
                account_id=aid,
                name=payload.name,
                ciphertext=ciphertext,
                desk_role=payload.desk_role,
                role_prompt=payload.role_prompt,
                avatar_style=payload.avatar_style,
                proxy_url=payload.proxy_url,
                hint=mask_cookies(cookies),
                enabled=True,
                status="online",
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Nama agen Muse sudah dipakai.") from exc
    bus.publish("accounts.changed", {"account_id": aid})
    return {"ok": True, "needs_more": False, "id": aid}


@app.post("/api/muse/login/cancel")
async def muse_login_cancel(session_id: str) -> dict:
    await LOGIN_MANAGER.cancel(session_id)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Workspace Rooms, Messages, Stop, Attachments & Schedules
# ---------------------------------------------------------------------------


@app.get("/api/rooms")
def get_rooms() -> dict:
    with db.get_db() as conn:
        return {"rooms": db.list_rooms(conn)}


@app.post("/api/rooms")
def create_room(payload: RoomIn) -> dict:
    with db.get_db() as conn:
        if payload.kind == "direct":
            existing = db.find_direct_room(conn, payload.member_ids[0])
            if existing:
                return {"ok": True, "room": existing}
        rid = db.create_room(conn, payload.name, payload.kind, payload.member_ids, payload.auto_mode, payload.brief)
        room = db.get_room(conn, rid)
    bus.publish("rooms.changed", {"room_id": rid})
    return {"ok": True, "room": room}


@app.put("/api/rooms/{room_id}")
def edit_room(room_id: str, payload: RoomUpdateIn) -> dict:
    with db.get_db() as conn:
        if not db.update_room(
            conn, room_id, name=payload.name, auto_mode=payload.auto_mode, brief=payload.brief, member_ids=payload.member_ids
        ):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        room = db.get_room(conn, room_id)
    bus.publish("rooms.changed", {"room_id": room_id})
    return {"ok": True, "room": room}


@app.delete("/api/rooms/{room_id}")
def remove_room(room_id: str) -> dict:
    HUB.stop_room(room_id)
    with db.get_db() as conn:
        if not db.delete_room(conn, room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
    bus.publish("rooms.changed", {"room_id": room_id})
    return {"ok": True}


@app.get("/api/rooms/{room_id}/messages")
def get_messages(room_id: str, limit: int = 80, after_id: int | None = None) -> dict:
    with db.get_db() as conn:
        return {"messages": db.list_messages(conn, room_id, limit=limit, after_id=after_id)}


@app.post("/api/rooms/{room_id}/messages")
async def send_message(room_id: str, payload: MessageIn) -> dict:
    try:
        msg = HUB.submit_user_message(room_id, payload.text.strip(), payload.attachments)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "message": msg}


@app.post("/api/rooms/{room_id}/stop")
def stop_room(room_id: str) -> dict:
    return {"ok": True, "stopped": HUB.stop_room(room_id)}


@app.get("/api/rooms/{room_id}/attachments")
def get_room_attachments(room_id: str) -> dict:
    with db.get_db() as conn:
        return {"attachments": db.list_room_attachments(conn, room_id)}


@app.post("/api/rooms/{room_id}/attachments")
async def upload_attachment(room_id: str, file: UploadFile = File(...)) -> dict:
    data = await file.read()
    try:
        meta = UPLOAD_STORE.save(file.filename or "file.bin", data, file.content_type)
    except AttachmentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with db.get_db() as conn:
        if not db.get_room(conn, room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        att = db.add_attachment(conn, room_id, meta)
    bus.publish("attachments.changed", {"room_id": room_id})
    return {"ok": True, "attachment": att}


@app.get("/api/media/{att_id}")
def serve_media(att_id: str) -> FileResponse:
    with db.get_db() as conn:
        att = db.get_attachment(conn, att_id)
    if not att:
        raise HTTPException(status_code=404, detail="File tidak ditemukan.")
    try:
        path = UPLOAD_STORE.resolve_path(att["storage_rel"])
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="File tidak ada di disk.") from exc
    return FileResponse(path, media_type=att["mime_type"], filename=att["filename"])


@app.get("/api/schedules")
def get_schedules(room_id: str | None = None) -> dict:
    with db.get_db() as conn:
        return {"schedules": db.list_schedules(conn, room_id)}


@app.post("/api/schedules")
def add_schedule(payload: ScheduleIn) -> dict:
    fields = payload.model_dump()
    try:
        fields["next_run_at"] = compute_next_run(fields)
    except ScheduleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with db.get_db() as conn:
        if not db.get_room(conn, payload.room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        sid = db.create_schedule(conn, fields)
    bus.publish("schedules.changed", {"room_id": payload.room_id})
    return {"ok": True, "id": sid, "next_run_at": fields["next_run_at"]}


@app.delete("/api/schedules/{schedule_id}")
def remove_schedule(schedule_id: int) -> dict:
    with db.get_db() as conn:
        if not db.delete_schedule(conn, schedule_id):
            raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
    bus.publish("schedules.changed", {})
    return {"ok": True}


@app.post("/api/schedules/{schedule_id}/run")
async def run_schedule(schedule_id: int) -> dict:
    with db.get_db() as conn:
        item = db.get_schedule(conn, schedule_id)
    if not item:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
    msg = HUB.submit_user_message(item["room_id"], item["prompt"])
    return {"ok": True, "message_id": msg["id"]}
