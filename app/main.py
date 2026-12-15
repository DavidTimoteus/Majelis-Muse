"""FastAPI app factory: one loopback origin for API and static UI."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import secrets
import sqlite3
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Final

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.base import BaseHTTPMiddleware

from app import auditlog, auth, database as db, routes_v2
from app.crypto import SecretStore
from app.domain import SEATS
from app.events import bus
from app.muselink import MuseLinkClient, decode_read_payload
from app.orchestration import RoomOrchestrator, run_room_queue
from app.providers import ProviderResult, build_client, validate_provider_url
from app.scheduler import DiscussionScheduler

STATIC_DIR: Final[Path] = Path(__file__).parent / "static"
KEY_PATH: Final[Path] = Path(__file__).parent.parent / "data" / "secret.key"
ALLOWED_BINDS: Final[frozenset[str]] = frozenset({"127.0.0.1", "localhost", "::1"})

# Server-side map of raw CSRF tokens by session id. Session secrets and CSRF
# tokens never live in localStorage or any other browser-accessible storage.
_csrf_tokens: dict[str, str] = {}

# One-time first-run setup token, printed to the owner's console at startup.
_setup_token: str | None = None
_setup_expires = None
EXPECTED_ORIGIN: Final[str] = "http://127.0.0.1:8765"
PROVIDER_TEST_LIMIT: Final[int] = 10
_provider_test_calls: dict[str, list[float]] = {}


def _allowed_origins(request: Request) -> set[str]:
    port = request.url.port or 8765
    return {
        EXPECTED_ORIGIN,
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://[::1]:{port}",
    }


class OriginGuard(BaseHTTPMiddleware):
    """Reject cookie-based mutations whose Origin is missing or not a loopback origin."""

    async def dispatch(self, request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            # Bearer-authenticated local Briefing API (/api/v1/...) does not use cookies.
            if request.url.path.startswith("/api/v1/") and request.headers.get("authorization", "").startswith("Bearer "):
                return await call_next(request)
            origin = request.headers.get("origin", "").rstrip("/")
            if origin not in _allowed_origins(request):
                return JSONResponse({"detail": "Origin tidak valid"}, status_code=403)
        return await call_next(request)


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Permissions-Policy"] = (
            "geolocation=(), microphone=(), camera=(), interest-cohort=()"
        )
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return response


def _issue_setup_token() -> None:
    """Create the one-time owner token and print it to the console/log."""
    global _setup_token, _setup_expires
    _setup_token = secrets.token_urlsafe(32)
    _setup_expires = auth._utcnow() + timedelta(minutes=30)
    print(
        "\n=== MAJELIS AI — FIRST RUN ===\n"
        f"Setup token: {_setup_token}\n"
        "Kirimkan token ini pada header X-Setup-Token saat membuat akun pemilik.\n"
        "Token hangus setelah satu kali pakai atau 30 menit.\n",
        flush=True,
    )
    auditlog.log_event("setup_token_issued")


@asynccontextmanager
async def lifespan(application: FastAPI):
    global _setup_token
    db.init_db()
    with db.get_db() as conn:
        interrupted = db.mark_running_tasks_failed(conn)
        if db.user_count(conn) == 0:
            _issue_setup_token()
    auditlog.log_event("startup", interrupted_tasks=interrupted)
    queue = asyncio.create_task(run_room_queue(RoomOrchestrator(None)))
    scheduler = DiscussionScheduler()
    scheduler.start()
    routes_v2.LOGIN_MANAGER.start_sweeper()
    try:
        yield
    finally:
        await scheduler.aclose()
        await routes_v2.LOGIN_MANAGER.aclose()
        queue.cancel()
        try:
            await queue
        except asyncio.CancelledError:
            pass
        _setup_token = None


app = FastAPI(title="Majelis AI", version="2.0.0", lifespan=lifespan)
app.add_middleware(SecurityHeaders)
app.add_middleware(OriginGuard)
app.include_router(routes_v2.router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class SetupIn(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=auth.MIN_PASSWORD_LENGTH, max_length=256)
    display_name: str = Field(min_length=1, max_length=100)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class RoomIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    seat_ids: list[str] = Field(default_factory=list, max_length=16)


class MessageIn(BaseModel):
    room_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=12_000)


class MemoryIn(BaseModel):
    content: str = Field(default="", max_length=12_000)


class ProviderIn(BaseModel):
    endpoint: str = Field(min_length=1, max_length=300)
    model_id: str = Field(min_length=1, max_length=200)
    credential: str | None = Field(default=None, max_length=2000)
    hint: str = Field(default="", max_length=120)
    enabled: bool = False


class ProviderTestIn(BaseModel):
    """Draft values for a live test; nothing here is persisted."""

    endpoint: str | None = Field(default=None, max_length=300)
    model_id: str | None = Field(default=None, max_length=200)
    credential: str | None = Field(default=None, max_length=2000)


class RoomUpdateIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    seat_ids: list[str] = Field(default_factory=list, max_length=16)


class SeatUpdateIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=32)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _validate_room_name(raw: str) -> str:
    """Canonical room name: bounded, printable, and safe inside a URL path."""
    name = raw.strip()
    if not 1 <= len(name) <= 64:
        raise HTTPException(status_code=422, detail="Nama ruang harus 1–64 karakter.")
    if any(char.isspace() and char not in {" "} for char in name):
        raise HTTPException(status_code=422, detail="Nama ruang mengandung karakter kontrol.")
    if "/" in name or "\\" in name:
        raise HTTPException(status_code=422, detail="Nama ruang tidak boleh mengandung slash.")
    return name


def _public_provider(row: dict | None) -> dict | None:
    """Never include the credential or ciphertext in a response."""
    if row is None:
        return None
    return {
        "provider_type": row["provider_type"],
        "endpoint": row["endpoint"],
        "model_id": row["model_id"],
        "enabled": bool(row["enabled"]),
        "hint": row["hint"],
        "updated_at": row["updated_at"],
    }


def _csrf_for(session_id: str, conn) -> str:
    if session_id == auth.NO_AUTH_SESSION_ID:
        return auth.no_auth_csrf_token()
    token = _csrf_tokens.get(session_id)
    if token:
        return token
    token = auth.generate_csrf_token()
    conn.execute(
        "UPDATE sessions SET csrf_hash = ? WHERE session_id = ?",
        (auth.csrf_hash(token), session_id),
    )
    _csrf_tokens[session_id] = token
    return token


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/setup", include_in_schema=False)
def setup_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "setup.html")


@app.get("/login", include_in_schema=False)
def login_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "login.html")


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Session and setup
# ---------------------------------------------------------------------------


@app.get("/api/session", tags=["auth"])
def session_state(request: Request) -> dict:
    no_auth = auth.is_no_auth_mode()
    with db.get_db() as conn:
        setup_required = False if no_auth else (db.user_count(conn) == 0)
    session = auth.get_authenticated_session(request)
    display_name = ""
    if session:
        with db.get_db() as conn:
            row = conn.execute("SELECT display_name FROM users WHERE id = ?", (session["user_id"],)).fetchone()
            display_name = str(row["display_name"]) if row else ("Pemilik (Tester)" if no_auth else "")
    return {
        "setup_required": setup_required,
        "authenticated": session is not None,
        "display_name": display_name,
        "no_auth_mode": no_auth,
    }


def _valid_setup_token(provided: str | None) -> bool:
    if not provided or not _setup_token or not _setup_expires:
        return False
    if auth._utcnow() > _setup_expires:
        return False
    return hmac.compare_digest(provided, _setup_token)


@app.post("/api/setup", tags=["auth"])
def setup(
    payload: SetupIn,
    x_setup_token: str | None = Header(default=None, alias="X-Setup-Token"),
) -> dict[str, bool]:
    global _setup_token, _setup_expires
    with db.get_db() as conn:
        if db.user_count(conn) != 0:
            raise HTTPException(status_code=403, detail="Setup already completed")
    if not _valid_setup_token(x_setup_token):
        raise HTTPException(status_code=403, detail="Setup token tidak valid atau kedaluwarsa")
    with db.get_db() as conn:
        try:
            db.create_user(conn, payload.username, auth.hash_password(payload.password), payload.display_name)
        except Exception as exc:  # unique constraint is the only realistic failure
            raise HTTPException(status_code=409, detail="Username already exists") from exc
    _setup_token = None
    _setup_expires = None
    auditlog.log_event("setup_ok", username=payload.username)
    return {"ok": True}


@app.post("/api/login", tags=["auth"])
def login(payload: LoginIn) -> JSONResponse:
    with db.get_db() as conn:
        if auth.too_many_attempts(conn, payload.username):
            raise HTTPException(status_code=429, detail="Too many attempts. Try again later.")
        user = db.get_user_by_username(conn, payload.username)
        if not user or not auth.verify_password(payload.password, user["password_hash"]):
            db.record_login_attempt(conn, payload.username)
            auditlog.log_event("login_fail", username=payload.username)
            raise HTTPException(status_code=401, detail="Invalid username or password")
        if auth.needs_rehash(user["password_hash"]):
            db.update_password_hash(conn, int(user["id"]), auth.hash_password(payload.password))
            auditlog.log_event("password_rehashed", user_id=user["id"])
        db.clear_login_attempts(conn, payload.username)
        auditlog.log_event("login_ok", user_id=user["id"])
        session_id = auth.create_session_token()
        csrf_token = auth.generate_csrf_token()
        expires_at = (auth._utcnow() + auth.SESSION_EXPIRE).isoformat()
        db.insert_session(conn, session_id, int(user["id"]), auth.csrf_hash(csrf_token), expires_at)
        _csrf_tokens[session_id] = csrf_token

    response = JSONResponse({"csrf_token": csrf_token, "display_name": user["display_name"]})
    auth.set_session_cookie(response, session_id)
    return response


@app.post("/api/logout", tags=["auth"])
def logout(request: Request) -> Response:
    session_id = auth.get_session_id(request)
    auth.require_session(request)
    with db.get_db() as conn:
        db.delete_session(conn, session_id)
    _csrf_tokens.pop(session_id, None)
    response = JSONResponse({"ok": True})
    auth.clear_session_cookie(response)
    return response


@app.get("/api/csrf", tags=["auth"])
def csrf_token(request: Request) -> dict[str, str]:
    session = auth.require_session(request)
    with db.get_db() as conn:
        return {"csrf_token": _csrf_for(session["session_id"], conn)}


# ---------------------------------------------------------------------------
# Rooms and messages
# ---------------------------------------------------------------------------


@app.get("/api/rooms", tags=["rooms"])
def list_rooms(request: Request) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        return {"rooms": db.get_all_rooms(conn)}


@app.post("/api/rooms", tags=["rooms"])
def create_room(request: Request, payload: RoomIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    name = _validate_room_name(payload.name)
    valid = {seat.id for seat in SEATS}
    if any(seat_id not in valid for seat_id in payload.seat_ids) or not payload.seat_ids:
        raise HTTPException(status_code=422, detail="Pilih anggota yang valid.")
    with db.get_db() as conn:
        if db.get_room(conn, name):
            raise HTTPException(status_code=409, detail="Ruang sudah ada.")
        try:
            db.create_room(conn, name, payload.seat_ids)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Ruang sudah ada.") from exc
    auditlog.log_event("room_created", room=name)
    return {"ok": True, "room": name}


@app.put("/api/rooms/{room_id}", tags=["rooms"])
def edit_room(request: Request, room_id: str, payload: RoomUpdateIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    name = _validate_room_name(payload.name)
    valid = {seat.id for seat in SEATS}
    if not payload.seat_ids or any(seat not in valid for seat in payload.seat_ids):
        raise HTTPException(status_code=422, detail="Pilih anggota yang valid.")
    with db.get_db() as conn:
        if name != room_id and db.get_room(conn, name):
            raise HTTPException(status_code=409, detail="Nama ruang sudah dipakai.")
        try:
            if not db.update_room(conn, room_id, name, payload.seat_ids):
                raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Nama ruang sudah dipakai.") from exc
    auditlog.log_event("room_updated", room=room_id, new_name=name)
    return {"ok": True}


@app.get("/api/rooms/{room_id}", tags=["rooms"])
def get_room(request: Request, room_id: str) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        room = db.get_room(conn, room_id)
        if not room:
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        return {"room": room, "members": db.get_room_members(conn, room_id)}


@app.delete("/api/rooms/{room_id}", tags=["rooms"])
def remove_room(request: Request, room_id: str) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        room = db.get_room(conn, room_id)
        if not room:
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        if not db.delete_room(conn, room_id):
            raise HTTPException(status_code=409, detail="Ruang sistem tidak bisa dihapus.")
    auditlog.log_event("room_deleted", room=room_id)
    return {"ok": True}


@app.get("/api/rooms/{room_id}/messages", tags=["rooms"])
def room_messages(request: Request, room_id: str, limit: int = 100, after_id: int | None = None) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        messages = db.get_room_messages(conn, room_id, limit)
    if after_id is not None:
        messages = [message for message in messages if message["id"] > after_id]
    return {"messages": messages}


@app.post("/api/messages", tags=["messages"])
def send_message(request: Request, payload: MessageIn) -> JSONResponse:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        if not db.get_room(conn, payload.room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        if db.count_running_tasks(conn) >= 3:
            raise HTTPException(status_code=429, detail="Batas 3 pekerjaan bersamaan tercapai.")
        if db.count_queued_tasks(conn, payload.room_id) >= 5:
            raise HTTPException(status_code=429, detail="Antrean ruang penuh (maksimal 5).")
        db.add_message(conn, payload.room_id, "owner", "Owner", payload.text, "user")
        deadline = (auth._utcnow() + timedelta(seconds=600)).isoformat()
        task_id = db.create_task(conn, payload.room_id, payload.text, "auto", deadline_at=deadline)
    auditlog.log_event("task_created", task_id=task_id, room=payload.room_id)
    bus.publish("message.created", {"room_id": payload.room_id, "task_id": task_id})
    return JSONResponse({"task_id": task_id, "status": "queued"}, status_code=202)


@app.get("/api/tasks", tags=["tasks"])
def list_tasks(request: Request, room_id: str | None = None) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        tasks = db.get_active_tasks(conn)
    if room_id:
        tasks = [task for task in tasks if task["room_id"] == room_id]
    return {"tasks": tasks}


@app.get("/api/tasks/{task_id}", tags=["tasks"])
def get_task(request: Request, task_id: int) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        task = db.get_task(conn, task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Tugas tidak ditemukan.")
        return {"task": task, "steps": db.get_task_steps(conn, task_id)}


@app.get("/api/tasks/{task_id}/steps", tags=["tasks"])
def get_steps(request: Request, task_id: int) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        return {"steps": db.get_task_steps(conn, task_id)}


@app.post("/api/tasks/{task_id}/cancel", tags=["tasks"])
def cancel_task(request: Request, task_id: int) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        if not db.cancel_task(conn, task_id):
            raise HTTPException(status_code=409, detail="Tugas tidak dapat dibatalkan.")
    auditlog.log_event("task_cancelled", task_id=task_id)
    bus.publish("task.updated", {"task_id": task_id, "status": "cancelled"})
    return {"ok": True}


@app.post("/api/tasks/{task_id}/retry", tags=["tasks"])
def retry_task(request: Request, task_id: int) -> JSONResponse:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        old = db.get_task(conn, task_id)
        if not old:
            raise HTTPException(status_code=404, detail="Tugas tidak ditemukan.")
        if db.count_queued_tasks(conn, old["room_id"]) >= 5:
            raise HTTPException(status_code=429, detail="Antrean ruang penuh (maksimal 5).")
        deadline = (auth._utcnow() + timedelta(seconds=600)).isoformat()
        new_id = db.create_task(conn, old["room_id"], old["original_prompt"], "auto", deadline_at=deadline)
    auditlog.log_event("task_retried", from_task=task_id, new_task=new_id)
    return JSONResponse({"task_id": new_id, "status": "queued"}, status_code=202)


# ---------------------------------------------------------------------------
# MuseLink tool requests: model proposes, owner approves, server executes
# ---------------------------------------------------------------------------


def _muselink_client(conn) -> MuseLinkClient:
    setting = db.get_provider_setting(conn, "muselink")
    if not setting or not setting["enabled"]:
        raise HTTPException(status_code=409, detail="MuseLink belum aktif.")
    credential = SecretStore(KEY_PATH).decrypt(
        bytes(setting["encrypted_credential"]), b"muselink"
    )
    return MuseLinkClient(setting["endpoint"], credential)


@app.get("/api/tools/requests", tags=["tools"])
def tool_requests(request: Request) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        return {"requests": db.get_tool_requests(conn)}


async def _execute_tool(client: MuseLinkClient, item: dict) -> tuple[str, str | None]:
    operation = item["operation"]
    if operation == "list":
        result = await client.list_dir(item["root_name"], item["rel_path"])
    elif operation == "read":
        result = await client.read_file(item["root_name"], item["rel_path"])
    else:
        return "", f"Operasi {operation} tidak diizinkan."
    if not result.ok:
        return "", result.error
    if operation == "read":
        text, version = decode_read_payload(result.text)
        return f"{text}\n\n[versi: {version}]", None
    return result.text[:4_000], None


@app.post("/api/tools/requests/{request_id}/approve", tags=["tools"])
async def approve_tool(request: Request, request_id: int) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        item = db.get_tool_request(conn, request_id)
    if not item or item["status"] != "pending":
        raise HTTPException(status_code=409, detail="Permintaan tidak tersedia.")
    with db.get_db() as conn:
        client = _muselink_client(conn)
    result_text, error = await _execute_tool(client, item)
    with db.get_db() as conn:
        db.resolve_tool_request(conn, request_id, "failed" if error else "completed", result_text, error)
        db.add_message(
            conn, item["room_id"], "system", "Sistem",
            (f"Hasil {item['operation']}:\n{result_text}" if not error else f"Gagal: {error}"),
            "system", item["task_id"],
        )
    auditlog.log_event("tool_approved", request_id=request_id, operation=item["operation"], ok=not bool(error))
    return {"ok": not bool(error), "error": error, "result": result_text}


@app.post("/api/tools/requests/{request_id}/deny", tags=["tools"])
def deny_tool(request: Request, request_id: int) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        item = db.get_tool_request(conn, request_id)
        if not item or item["status"] != "pending":
            raise HTTPException(status_code=409, detail="Permintaan tidak tersedia.")
        db.resolve_tool_request(conn, request_id, "denied", None, "denied_by_owner")
    auditlog.log_event("tool_denied", request_id=request_id)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Explicit owner memory
# ---------------------------------------------------------------------------


@app.get("/api/core-memory", tags=["memory"])
def core_memory(request: Request) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        return {"content": db.get_core_memory(conn)}


@app.put("/api/core-memory", tags=["memory"])
def save_core_memory(request: Request, payload: MemoryIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        db.update_core_memory(conn, payload.content)
    return {"ok": True}


@app.get("/api/rooms/{room_id}/memory", tags=["memory"])
def room_memory(request: Request, room_id: str) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        return {"notes": db.get_room_memory(conn, room_id)}


@app.post("/api/rooms/{room_id}/memory", tags=["memory"])
def add_memory(request: Request, room_id: str, payload: MemoryIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    if not payload.content.strip():
        raise HTTPException(status_code=422, detail="Catatan tidak boleh kosong.")
    with db.get_db() as conn:
        db.add_room_memory(conn, room_id, payload.content)
    return {"ok": True}


@app.delete("/api/rooms/{room_id}/memory/{note_id}", tags=["memory"])
def remove_memory(request: Request, room_id: str, note_id: int) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        if not db.delete_room_memory(conn, room_id, note_id):
            raise HTTPException(status_code=404, detail="Catatan tidak ditemukan.")
    return {"ok": True}


# ---------------------------------------------------------------------------
# Provider settings — ciphertext in, status out
# ---------------------------------------------------------------------------


@app.get("/api/providers", tags=["providers"])
def providers(request: Request) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        return {"providers": [row for row in map(_public_provider, db.get_provider_settings(conn)) if row]}


@app.get("/api/providers/{provider_type}", tags=["providers"])
def provider(request: Request, provider_type: str) -> dict:
    auth.require_session(request)
    if provider_type not in {"muse", "gemini", "muselink"}:
        raise HTTPException(status_code=404, detail="Provider tidak ditemukan.")
    with db.get_db() as conn:
        result = _public_provider(db.get_provider_setting(conn, provider_type))
    if result is None:
        raise HTTPException(status_code=404, detail="Provider belum dikonfigurasi.")
    return result


@app.post("/api/providers/{provider_type}", tags=["providers"])
def save_provider(request: Request, provider_type: str, payload: ProviderIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    if provider_type not in {"muse", "gemini", "muselink"}:
        raise HTTPException(status_code=404, detail="Provider tidak ditemukan.")
    try:
        endpoint = validate_provider_url(payload.endpoint)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with db.get_db() as conn:
        existing = db.get_provider_setting(conn, provider_type)
        if payload.credential:
            ciphertext = SecretStore(KEY_PATH).encrypt(payload.credential, provider_type.encode("utf-8"))
        elif existing:
            # Blank field means "keep the stored key"; never overwrite with empty.
            ciphertext = bytes(existing["encrypted_credential"])
        else:
            raise HTTPException(status_code=422, detail="API key wajib diisi untuk penyedia baru.")
        db.set_provider_setting(
            conn, provider_type, endpoint, payload.model_id, ciphertext, payload.hint, payload.enabled
        )
    return {"ok": True}


@app.delete("/api/providers/{provider_type}", tags=["providers"])
def delete_provider(request: Request, provider_type: str) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    with db.get_db() as conn:
        db.delete_provider_setting(conn, provider_type)
    return {"ok": True}


def _rate_limited(key: str, limit: int, window: float = 60.0) -> bool:
    now = auth._utcnow().timestamp()
    calls = _provider_test_calls.setdefault(key, [])
    calls[:] = [stamp for stamp in calls if now - stamp < window]
    if len(calls) >= limit:
        return True
    calls.append(now)
    return False


def _provider_inputs(provider_type: str, payload: ProviderTestIn | None) -> tuple[str, str, str]:
    if provider_type not in {"muse", "gemini", "muselink"}:
        raise HTTPException(status_code=404, detail="Provider tidak ditemukan.")
    with db.get_db() as conn:
        setting = db.get_provider_setting(conn, provider_type)
    draft = payload or ProviderTestIn()
    endpoint, model_id = _draft_values(draft, setting)
    if not endpoint or not model_id:
        raise HTTPException(status_code=422, detail="Endpoint dan model ID wajib diisi.")
    try:
        endpoint = validate_provider_url(endpoint)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return endpoint, model_id, _resolve_credential(provider_type, draft, setting)


def _draft_values(draft: ProviderTestIn, setting: dict | None) -> tuple[str | None, str | None]:
    return (
        draft.endpoint or (setting["endpoint"] if setting else None),
        draft.model_id or (setting["model_id"] if setting else None),
    )


def _resolve_credential(provider_type: str, draft: ProviderTestIn, setting: dict | None) -> str:
    if draft.credential:
        return draft.credential
    if setting:
        return SecretStore(KEY_PATH).decrypt(
            bytes(setting["encrypted_credential"]), provider_type.encode("utf-8")
        )
    raise HTTPException(status_code=422, detail="API key wajib diisi.")


async def _client_for(provider_type: str, payload: ProviderTestIn | None):
    endpoint, model_id, credential = _provider_inputs(provider_type, payload)
    return build_client(
        {"provider_type": provider_type, "endpoint": endpoint, "model_id": model_id}, credential
    )


@app.get("/api/providers/{provider_type}/models", tags=["providers"])
async def provider_models(request: Request, provider_type: str) -> dict:
    auth.require_session(request)
    client = await _client_for(provider_type, None)
    result: ProviderResult = await client.list_models()
    if not result.ok:
        return {"ok": False, "error": result.error}
    return {"ok": True, "models": list(result.models)}


@app.post("/api/providers/{provider_type}/test", tags=["providers"])
async def test_provider(request: Request, provider_type: str, payload: ProviderTestIn | None = None) -> dict:
    """Owner-triggered live check of draft or saved values; never persisted."""
    session = auth.require_session(request)
    auth.require_csrf(request)
    if _rate_limited(f"{session['session_id']}:{provider_type}", PROVIDER_TEST_LIMIT):
        raise HTTPException(status_code=429, detail="Terlalu banyak uji koneksi. Tunggu satu menit.")
    if provider_type == "muselink":
        endpoint, _, credential = _provider_inputs(provider_type, payload)
        result = await MuseLinkClient(endpoint, credential).health()
        auditlog.log_event("provider_test", provider=provider_type, ok=result.ok)
        return {"ok": result.ok, "error": result.error, "models": []}
    client = await _client_for(provider_type, payload)
    result: ProviderResult = await client.list_models()
    auditlog.log_event("provider_test", provider=provider_type, ok=result.ok)
    if not result.ok:
        return {"ok": False, "error": result.error}
    return {"ok": True, "models": list(result.models)}


@app.get("/api/seats", tags=["seats"])
def seats(request: Request) -> dict:
    auth.require_session(request)
    with db.get_db() as conn:
        rows = conn.execute("SELECT id, name, role, persona, provider FROM seats").fetchall()
        return {"seats": [dict(row) for row in rows]}


@app.put("/api/seats/{seat_id}", tags=["seats"])
def rename_seat(request: Request, seat_id: str, payload: SeatUpdateIn) -> dict:
    auth.require_csrf(request)
    auth.require_session(request)
    if " " in payload.display_name:
        raise HTTPException(status_code=422, detail="Nama kursi tidak boleh mengandung spasi.")
    with db.get_db() as conn:
        if not db.update_seat_display_name(conn, seat_id, payload.display_name):
            raise HTTPException(status_code=404, detail="Kursi tidak ditemukan.")
    return {"ok": True}


def assert_loopback_host(host: str) -> None:
    """Fail closed if asked to bind beyond loopback."""
    if host not in ALLOWED_BINDS:
        raise ValueError(f"Refusing to bind to {host!r}; this build is loopback-only.")
    try:
        address = ipaddress.ip_address(host)
        if not address.is_loopback:
            raise ValueError("Bind address is not loopback.")
    except ValueError:
        pass
