"""Majelis Muse Studio v6.10.0 — Pure muse.ai Agent Workspace (FastAPI application)."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final, Literal

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import db
from app.attachments import AttachmentError, AttachmentStore
from app.auditlog import log_event
from app.avatar_utils import delete_avatar_files
from app.events import bus
from app.hub import MuseHub, QueueFullError
from app.keepalive import SessionKeepalive
from app.muse_cookies import CookieParseError, mask_cookies, parse_cookies
from app.muse_login import BrowserLoginError, BrowserLoginManager
from app.proxy_utils import is_masked_proxy, mask_proxy_url, normalize_proxy_url
from app.routes_workspace import bind_hub_getter, bind_wg_bridge, reload_wg_from_db
from app.scheduler import DiscussionScheduler, ScheduleError, compute_next_run
from app.security import StudioSecurityMiddleware
from app.wireguard_bridge import WireGuardBridgeManager

STATIC_DIR: Final[Path] = Path(__file__).parent / "static"
DATA_DIR: Final[Path] = Path(__file__).parent.parent / "data"
KEY_PATH: Final[Path] = Path(os.environ.get("MAJELIS_KEY_PATH") or (DATA_DIR / "secret.key"))

UPLOAD_STORE = AttachmentStore(DATA_DIR / "uploads")
HUB = MuseHub(KEY_PATH, attachment_store=UPLOAD_STORE)
LOGIN_MANAGER = BrowserLoginManager()
SCHEDULER = DiscussionScheduler(HUB)
KEEPALIVE = SessionKeepalive(HUB)
WG_BRIDGE = WireGuardBridgeManager(Path(__file__).parent.parent, DATA_DIR)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    reload_wg_from_db()
    LOGIN_MANAGER.start_sweeper()
    SCHEDULER.start()
    KEEPALIVE.start()
    try:
        yield
    finally:
        WG_BRIDGE.stop()
        await KEEPALIVE.aclose()
        await SCHEDULER.aclose()
        await LOGIN_MANAGER.aclose()
        await HUB.aclose()


app = FastAPI(title="Majelis Muse Studio", version="6.10.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(StudioSecurityMiddleware)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

@app.get("/sw.js")
def service_worker() -> FileResponse:
    return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/"})
bind_wg_bridge(lambda: WG_BRIDGE)
app.include_router(bind_hub_getter(lambda: HUB))


# ---------------------------------------------------------------------------
# Schemas (100% pure muse.ai)
# ---------------------------------------------------------------------------


class MuseAccountIn(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=48)
    desk_role: str = Field(default="Agen Muse", max_length=48)
    role_prompt: str = Field(default="", max_length=3000)
    avatar_style: Literal["cat", "fox", "owl", "bot", "bear", "bunny", "panda", "dog", "frog", "dragon"] = "cat"
    proxy_url: str = Field(default="", max_length=300)
    secret: str | None = Field(default=None, max_length=60_000)
    enabled: bool = True


class RoomIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    kind: Literal["group", "direct"] = "group"
    member_ids: list[str] = Field(min_length=1, max_length=20)
    auto_mode: Literal["none", "all", "discuss", "relay", "majelis"] = "discuss"
    brief: str = Field(default="", max_length=4000)


class RoomUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    auto_mode: Literal["none", "all", "discuss", "relay", "majelis"] | None = None
    brief: str | None = Field(default=None, max_length=4000)
    member_ids: list[str] | None = Field(default=None, min_length=1, max_length=20)
    synthesizer_id: str | None = Field(default=None, max_length=64)
    majelis_budget: int | None = Field(default=None, ge=0, le=100)
    auto_allow: bool | None = None


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=12_000)
    attachments: list[dict] = Field(default_factory=list, max_length=10)


class LoginStartIn(BaseModel):
    email: str = Field(min_length=3, max_length=160)
    proxy_url: str = Field(default="", max_length=300)
    proxy_id: str = Field(default="", max_length=64)
    region: str = Field(default="", max_length=20)


class LoginCompleteIn(BaseModel):
    session_id: str = Field(min_length=4, max_length=64)
    code: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=48)
    desk_role: str = Field(default="Agen Muse", max_length=48)
    role_prompt: str = Field(default="", max_length=3000)
    avatar_style: Literal["cat", "fox", "owl", "bot", "bear", "bunny", "panda", "dog", "frog", "dragon"] = "cat"
    proxy_url: str = Field(default="", max_length=300)


class ScheduleIn(BaseModel):
    room_id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=80)
    prompt: str = Field(min_length=1, max_length=4000)
    schedule_type: Literal["daily", "weekdays", "weekly", "interval"] = "daily"
    time_hm: str = Field(default="09:00", max_length=8)
    interval_minutes: int = Field(default=60, ge=1, le=1440)
    weekdays: str = Field(default="1,2,3,4,5", max_length=32)


def _validate_proxy(proxy_url: str) -> str:
    p = (proxy_url or "").strip()
    if not p:
        return ""
    try:
        return normalize_proxy_url(p)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _validate_members(conn, member_ids: list[str]) -> None:
    if len(set(member_ids)) != len(member_ids):
        raise HTTPException(status_code=422, detail="Anggota ruang duplikat.")
    known = {a["id"] for a in db.list_accounts(conn)}
    missing = [m for m in member_ids if m not in known]
    if missing:
        raise HTTPException(status_code=422, detail="Anggota ruang tidak ditemukan: " + ", ".join(missing[:3]))


# ---------------------------------------------------------------------------
# Pages, Health & SSE
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "mode": "pure-muse", "version": "6.10.0"}


@app.get("/api/events")
async def sse_events(request: Request) -> StreamingResponse:
    async def _gen():
        yield 'event: connected\ndata: {"ok":true}\n\n'
        try:
            last_id = int(request.headers.get("last-event-id") or 0)
        except ValueError:
            last_id = 0
        gen = bus.subscribe(last_id)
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


def _resolve_account_proxy(
    raw_proxy: str, existing: dict | None, account_id: str
) -> tuple[str, bytes | None]:
    if is_masked_proxy(raw_proxy) and existing:
        enc = bytes(existing["encrypted_proxy"]) if existing.get("encrypted_proxy") else None
        return str(existing.get("proxy_url") or ""), enc
    norm = _validate_proxy(raw_proxy)
    if not norm:
        return "", None
    enc = HUB.secrets.encrypt(norm, f"acct-proxy:{account_id}".encode("utf-8"))
    return mask_proxy_url(norm), enc


@app.post("/api/accounts")
async def save_account(payload: MuseAccountIn) -> dict:
    raw_proxy = (payload.proxy_url or "").strip()
    if not is_masked_proxy(raw_proxy):
        _validate_proxy(raw_proxy)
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
            aid_tmp = payload.id or f"muse-{uuid.uuid4().hex[:12]}"
            ciphertext = HUB.secrets.encrypt(secret, f"acct:{aid_tmp}".encode("utf-8"))
        elif existing:
            aid_tmp = existing["id"]
            ciphertext = bytes(existing["encrypted_secret"])
        else:
            raise HTTPException(status_code=422, detail="Cookie muse.ai wajib diisi (harus ada hatch_sess).")

        stored_proxy, enc_proxy = _resolve_account_proxy(raw_proxy, existing, aid_tmp)
        try:
            aid = db.upsert_account(
                conn,
                account_id=aid_tmp,
                name=payload.name,
                ciphertext=ciphertext,
                desk_role=payload.desk_role,
                role_prompt=payload.role_prompt,
                avatar_style=payload.avatar_style,
                proxy_url=stored_proxy,
                encrypted_proxy=enc_proxy,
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
    HUB.cleanup_account(account_id)
    delete_avatar_files(db.DB_FILE.parent / "avatars", account_id)
    log_event("account.deleted", account_id=account_id)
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
    proxy_url = ""
    region = payload.region.strip()
    if payload.proxy_id.strip():
        with db.get_db() as conn:
            row = db.get_proxy(conn, payload.proxy_id.strip())
        if not row:
            raise HTTPException(status_code=404, detail="Proxy pool tidak ditemukan.")
        proxy_url = HUB.secrets.decrypt(bytes(row["encrypted_url"]), f"proxy:{row['id']}".encode("utf-8"))
        region = region or str(row.get("region") or "US")
    elif payload.proxy_url.strip():
        proxy_url = _validate_proxy(payload.proxy_url)
    try:
        return await LOGIN_MANAGER.start(payload.email, proxy_url=proxy_url, region=region)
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

    chosen_proxy = (payload.proxy_url or "").strip() or str(res.get("proxy_url") or "")
    norm_proxy = _validate_proxy(chosen_proxy)
    aid = f"muse-{uuid.uuid4().hex[:12]}"
    ciphertext = HUB.secrets.encrypt(cookies, f"acct:{aid}".encode("utf-8"))
    enc_proxy = HUB.secrets.encrypt(norm_proxy, f"acct-proxy:{aid}".encode("utf-8")) if norm_proxy else None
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
                proxy_url=mask_proxy_url(norm_proxy) if norm_proxy else "",
                encrypted_proxy=enc_proxy,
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
        _validate_members(conn, payload.member_ids)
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
        if payload.member_ids is not None:
            _validate_members(conn, payload.member_ids)
        if payload.synthesizer_id:
            _validate_members(conn, [payload.synthesizer_id])
        if not db.update_room(
            conn, room_id, name=payload.name, auto_mode=payload.auto_mode, brief=payload.brief,
            member_ids=payload.member_ids, synthesizer_id=payload.synthesizer_id,
            majelis_budget=payload.majelis_budget, auto_allow=payload.auto_allow,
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
    HUB.cleanup_room(room_id)
    log_event("room.deleted", room_id=room_id)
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
    except QueueFullError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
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
    with db.get_db() as conn:
        if not db.get_room(conn, room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
    # Stream with a hard cap: never buffer an unbounded upload in RAM.
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(1024 * 1024):
        total += len(chunk)
        if total > UPLOAD_STORE.max_bytes:
            raise HTTPException(status_code=413, detail=f"Ukuran file melebihi batas {UPLOAD_STORE.max_bytes // (1024 * 1024)} MB.")
        chunks.append(chunk)
    try:
        meta = UPLOAD_STORE.save(file.filename or "file.bin", b"".join(chunks), file.content_type)
    except AttachmentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with db.get_db() as conn:
        att = db.add_attachment(conn, room_id, meta)
    bus.publish("attachments.changed", {"room_id": room_id})
    return {"ok": True, "attachment": att}


@app.delete("/api/rooms/{room_id}/attachments/{att_id}")
def delete_attachment(room_id: str, att_id: str) -> dict:
    with db.get_db() as conn:
        att = db.delete_attachment(conn, room_id, att_id)
    if not att:
        raise HTTPException(status_code=404, detail="Lampiran tidak ditemukan.")
    # Content-addressed dedup: only unlink when no other row shares the file.
    if att["shared_refs"] == 0:
        target = (UPLOAD_STORE.root / att["storage_rel"]).resolve()
        if target.is_relative_to(UPLOAD_STORE.root.resolve()):
            target.unlink(missing_ok=True)
    bus.publish("attachments.changed", {"room_id": room_id})
    return {"ok": True}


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
    resp = FileResponse(path, media_type=att["mime_type"], filename=att["filename"])
    resp.headers["Content-Security-Policy"] = "sandbox"
    return resp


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
