"""Workspace productivity routes: tasks, pinned artifacts, room export/reset, retry, and optional Studio lock."""

from __future__ import annotations

import time
from typing import Callable

from fastapi import APIRouter, File as _File, HTTPException, Request, Response, UploadFile as _UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from app import db
from app.auditlog import log_event
from app.avatar_utils import (
    decode_avatar_data_url,
    delete_avatar_files,
    find_avatar_file,
    save_avatar_bytes,
)
from app.events import bus
from app.hub import FEATURE_PROMPTS, QueueFullError, format_room_markdown
from app.security import (
    AUTH_KV_KEY,
    COOKIE_NAME,
    LOCK_DISABLED_KV_KEY,
    SESSION_TTL_SECONDS,
    hash_password,
    invalidate_lock_cache,
    is_lock_enabled,
    make_session_cookie,
    password_needs_rehash,
    rotate_signing_secret,
    setup_required,
    verify_password,
    verify_session_cookie,
)

router = APIRouter()
_login_failures: list[float] = []


def _load_login_failures() -> list[float]:
    import json as _json
    with db.get_db() as conn:
        raw = db.kv_get(conn, "auth.login_failures", "")
    try:
        return [float(t) for t in _json.loads(raw or "[]")]
    except Exception:
        return []


def _save_login_failures(failures: list[float]) -> None:
    import json as _json
    with db.get_db() as conn:
        db.kv_set(conn, "auth.login_failures", _json.dumps(failures))
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 300.0
_hub_getter: Callable | None = None


def bind_hub_getter(getter: Callable) -> APIRouter:
    global _hub_getter
    _hub_getter = getter
    return router


_wg_getter: Callable | None = None


def bind_wg_bridge(getter: Callable) -> None:
    global _wg_getter
    _wg_getter = getter


def _decrypt_wg_tunnels() -> list[dict]:
    if _hub_getter is None:
        return []
    import json as _json

    hub = _hub_getter()
    out: list[dict] = []
    with db.get_db() as conn:
        for row in db.list_wg_tunnels(conn, include_secret=True):
            raw = hub.secrets.decrypt(bytes(row["encrypted_conf"]), f"wg:{row['id']}".encode("utf-8"))
            parsed = _json.loads(raw)
            parsed["id"] = row["id"]
            parsed["local_port"] = row["local_port"]
            out.append(parsed)
    return out


def reload_wg_from_db() -> dict:
    if _wg_getter is None:
        return {"ok": False, "running": False, "tunnel_count": 0}
    bridge = _wg_getter()
    return bridge.reload(_decrypt_wg_tunnels())


class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    assignee_id: str = Field(default="", max_length=64)


class TaskUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=240)
    assignee_id: str | None = Field(default=None, max_length=64)
    status: str | None = Field(default=None, max_length=16)


class ArtifactIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=12_000)
    source_sender: str = Field(default="", max_length=64)


class AuthPasswordIn(BaseModel):
    password: str = Field(default="", max_length=128)
    remember_device: bool = False


@router.get("/api/auth/status")
def auth_status(request: Request) -> dict:
    enabled = is_lock_enabled()
    need_setup = setup_required()
    unlocked = (not enabled and not need_setup) or verify_session_cookie(request.cookies.get(COOKIE_NAME))
    return {"enabled": enabled, "unlocked": unlocked, "setup_required": need_setup}


@router.post("/api/auth/setup")
def auth_setup(payload: AuthPasswordIn, request: Request, response: Response) -> dict:
    pw = payload.password  # spaces are part of the password; never strip
    _login_failures.clear()
    disabling = not pw
    with db.get_db() as conn:
        if disabling:
            import os
            allow_env = os.environ.get("MAJELIS_ALLOW_NO_LOCK") == "1"
            unlocked_owner = is_lock_enabled() and verify_session_cookie(request.cookies.get(COOKIE_NAME))
            if not allow_env and not unlocked_owner:
                raise HTTPException(
                    status_code=422,
                    detail="Lock wajib saat setup awal; untuk mematikan, buka kunci studio dulu atau set MAJELIS_ALLOW_NO_LOCK=1.",
                )
            db.kv_set(conn, AUTH_KV_KEY, "")
            db.kv_set(conn, LOCK_DISABLED_KV_KEY, "1")
        else:
            if len(pw) < 8:
                raise HTTPException(status_code=422, detail="Password minimal 8 karakter.")
            db.kv_set(conn, AUTH_KV_KEY, hash_password(pw))
            db.kv_set(conn, LOCK_DISABLED_KV_KEY, "")
    invalidate_lock_cache()
    rotate_signing_secret()  # old sessions die when password changes or disables
    if disabling:
        response.delete_cookie(COOKIE_NAME)
        return {"ok": True, "enabled": False}
    ttl = 30 * 24 * 3600 if payload.remember_device else SESSION_TTL_SECONDS
    response.set_cookie(COOKIE_NAME, make_session_cookie(ttl), httponly=True, samesite="strict", max_age=ttl)
    return {"ok": True, "enabled": True, "remember_device": payload.remember_device}


@router.post("/api/auth/login")
def auth_login(payload: AuthPasswordIn, response: Response) -> dict:
    with db.get_db() as conn:
        stored = db.kv_get(conn, AUTH_KV_KEY)
    if not stored:
        return {"ok": True, "unlocked": True}
    now = time.time()
    _login_failures[:] = [t for t in _load_login_failures()
                          if now - t < LOGIN_WINDOW_SECONDS]
    if len(_login_failures) >= LOGIN_MAX_FAILURES:
        log_event("auth.rate_limited", status="429")
        raise HTTPException(status_code=429, detail="Terlalu banyak percobaan. Tunggu 5 menit.")
    if not verify_password(payload.password, stored):
        _login_failures.append(now)
        _save_login_failures(_login_failures)
        log_event("auth.login_failed", status="401")
        raise HTTPException(status_code=401, detail="Password studio salah.")
    _login_failures.clear()
    _save_login_failures([])
    if password_needs_rehash(stored):
        with db.get_db() as conn:
            db.kv_set(conn, AUTH_KV_KEY, hash_password(payload.password))
        invalidate_lock_cache()
    ttl = 30 * 24 * 3600 if payload.remember_device else SESSION_TTL_SECONDS
    response.set_cookie(COOKIE_NAME, make_session_cookie(ttl), httponly=True, samesite="strict", max_age=ttl)
    return {"ok": True, "unlocked": True, "remember_device": payload.remember_device}


@router.post("/api/auth/logout")
def auth_logout(response: Response) -> dict:
    response.delete_cookie(COOKIE_NAME)
    return {"ok": True}


class ForceExecuteIn(BaseModel):
    account_id: str = Field(min_length=1, max_length=64)
    instruction: str = Field(default="", max_length=4000)


@router.post("/api/rooms/{room_id}/force-execute")
async def force_execute_room_route(room_id: str, payload: ForceExecuteIn) -> dict:
    assert _hub_getter is not None
    try:
        msg = _hub_getter().force_execute_room(room_id, payload.account_id, payload.instruction)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "message": msg}


@router.post("/api/rooms/{room_id}/summarize")
async def summarize_room_route(room_id: str) -> dict:
    assert _hub_getter is not None
    try:
        msg = _hub_getter().request_room_summary(room_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "message": msg}


@router.post("/api/rooms/{room_id}/reset-sessions")
def reset_sessions(room_id: str) -> dict:
    with db.get_db() as conn:
        if not db.get_room(conn, room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        cleared = db.reset_room_sessions(conn, room_id)
    hub = _hub_getter()
    if hub and hasattr(hub, "clear_room_delivery_cache"):
        hub.clear_room_delivery_cache(room_id)
    bus.publish("rooms.changed", {"room_id": room_id})
    return {"ok": True, "cleared": cleared}


@router.get("/api/rooms/{room_id}/export")
def export_room(room_id: str) -> PlainTextResponse:
    with db.get_db() as conn:
        room = db.get_room(conn, room_id)
        if not room:
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        msgs = []
        after = 0
        while True:
            batch = db.list_messages(conn, room_id, limit=300, after_id=after)
            msgs.extend(batch)
            if len(batch) < 300:
                break
            after = batch[-1]["id"]
        tasks = db.list_tasks(conn, room_id)
        artifacts = db.list_artifacts(conn, room_id)
        decisions = db.list_decisions(conn, room_id)
    md = format_room_markdown(room, msgs, tasks, artifacts, decisions)
    safe_slug = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in room["name"]).strip("-") or "workspace"
    return PlainTextResponse(
        md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_slug}.md"'},
    )


class MessageReactionIn(BaseModel):
    emoji: str = Field(min_length=1, max_length=16)
    notify_agent: bool = True


class DirectSessionSelectIn(BaseModel):
    session_id: str = Field(min_length=1, max_length=128)


@router.get("/api/rooms/{room_id}/sessions")
async def list_room_sessions(room_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return await _hub_getter().list_direct_sessions(room_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from exc
    except Exception as exc:
        from app.proxy_utils import sanitize_error_text
        raise HTTPException(status_code=502, detail=sanitize_error_text(str(exc))[:240]) from exc


@router.post("/api/rooms/{room_id}/sessions")
async def create_room_session(room_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return await _hub_getter().create_direct_session(room_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        from app.proxy_utils import sanitize_error_text
        raise HTTPException(status_code=502, detail=sanitize_error_text(str(exc))[:240]) from exc


@router.post("/api/rooms/{room_id}/sessions/select")
async def select_room_session(room_id: str, payload: DirectSessionSelectIn) -> dict:
    assert _hub_getter is not None
    try:
        return await _hub_getter().select_direct_session(room_id, payload.session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        from app.proxy_utils import sanitize_error_text
        raise HTTPException(status_code=502, detail=sanitize_error_text(str(exc))[:240]) from exc


@router.get("/api/rooms/{room_id}/vm-media")
async def serve_direct_vm_media(room_id: str, ref: str, download: int = 0) -> Response:
    """Stream one safe media file directly from the 1-on-1 agent's Muse VM."""
    import mimetypes as _mimetypes

    assert _hub_getter is not None
    try:
        data, filename = await _hub_getter().fetch_direct_vm_media(room_id, ref)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        from app.proxy_utils import sanitize_error_text
        raise HTTPException(status_code=502, detail=sanitize_error_text(str(exc))[:240]) from exc
    mime = _mimetypes.guess_type(filename)[0] or "application/octet-stream"
    inline_ok = not download and (
        mime.startswith(("image/", "video/", "audio/"))
        or mime in ("application/pdf", "text/markdown", "text/plain", "text/csv", "application/json")
    )
    safe_fn = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in filename) or "media.bin"
    disp = "inline" if inline_ok else "attachment"
    return Response(
        content=data,
        media_type=mime,
        headers={
            "Content-Disposition": f'{disp}; filename="{safe_fn}"',
            "Content-Security-Policy": "sandbox",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=300",
        },
    )


@router.post("/api/rooms/{room_id}/messages/{msg_id}/reactions")
def toggle_room_message_reaction(room_id: str, msg_id: int, payload: MessageReactionIn) -> dict:
    try:
        with db.get_db() as conn:
            updated = db.toggle_message_reaction(conn, room_id, msg_id, payload.emoji, actor="user")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="Pesan tidak ditemukan.")
    bus.publish("message.updated", {"room_id": room_id, "message": updated})
    added = "user" in ((updated.get("reactions") or {}).get(payload.emoji.strip()) or [])
    notified = False
    if added and payload.notify_agent and _hub_getter is not None:
        _hub_getter().schedule_reaction_notice(room_id, msg_id, payload.emoji.strip())
        notified = True
    return {"ok": True, "message": updated, "added": added, "notified_agent": notified}


@router.post("/api/rooms/{room_id}/warm")
async def warm_room_route(room_id: str) -> dict:
    """Speculatively warm Noise tunnels for awake room members (0 tokens)."""
    assert _hub_getter is not None
    return await _hub_getter().warm_room(room_id)


@router.post("/api/rooms/{room_id}/messages/{msg_id}/retry")
async def retry_room_message(room_id: str, msg_id: int) -> dict:
    assert _hub_getter is not None
    try:
        msg = _hub_getter().retry_message(room_id, msg_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "message": msg}


@router.post("/api/rooms/{room_id}/messages/{msg_id}/pull-media")
async def pull_room_message_media(room_id: str, msg_id: int) -> dict:
    """Pull late-rendered videos/images from Muse VM for a message without spending tokens."""
    assert _hub_getter is not None
    try:
        return await _hub_getter().pull_message_media(room_id, msg_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        from app.proxy_utils import sanitize_error_text
        raise HTTPException(status_code=502, detail=sanitize_error_text(str(exc))[:240]) from exc


@router.get("/api/rooms/{room_id}/tasks")
def list_room_tasks(room_id: str) -> dict:
    with db.get_db() as conn:
        return {"tasks": db.list_tasks(conn, room_id)}


@router.post("/api/rooms/{room_id}/tasks")
def add_room_task(room_id: str, payload: TaskIn) -> dict:
    with db.get_db() as conn:
        if not db.get_room(conn, room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        task = db.create_task(conn, room_id, payload.title, payload.assignee_id)
    bus.publish("tasks.changed", {"room_id": room_id})
    return {"ok": True, "task": task}


@router.put("/api/rooms/{room_id}/tasks/{task_id}")
def edit_room_task(room_id: str, task_id: int, payload: TaskUpdateIn) -> dict:
    with db.get_db() as conn:
        existing = db.get_task(conn, task_id)
        if not existing or existing["room_id"] != room_id:
            raise HTTPException(status_code=404, detail="Tugas tidak ditemukan.")
        task = db.update_task(conn, task_id, title=payload.title, assignee_id=payload.assignee_id, status=payload.status)
    bus.publish("tasks.changed", {"room_id": room_id})
    return {"ok": True, "task": task}


@router.delete("/api/rooms/{room_id}/tasks/{task_id}")
def remove_room_task(room_id: str, task_id: int) -> dict:
    with db.get_db() as conn:
        existing = db.get_task(conn, task_id)
        if not existing or existing["room_id"] != room_id or not db.delete_task(conn, task_id):
            raise HTTPException(status_code=404, detail="Tugas tidak ditemukan.")
    bus.publish("tasks.changed", {"room_id": room_id})
    return {"ok": True}


@router.post("/api/rooms/{room_id}/tasks/{task_id}/run")
async def run_room_task(room_id: str, task_id: int) -> dict:
    assert _hub_getter is not None
    try:
        msg = _hub_getter().run_workspace_task(room_id, task_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "message": msg}


@router.get("/api/rooms/{room_id}/artifacts")
def list_room_artifacts(room_id: str) -> dict:
    with db.get_db() as conn:
        return {"artifacts": db.list_artifacts(conn, room_id)}


@router.post("/api/rooms/{room_id}/artifacts")
def add_room_artifact(room_id: str, payload: ArtifactIn) -> dict:
    with db.get_db() as conn:
        if not db.get_room(conn, room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        art = db.create_artifact(conn, room_id, payload.title, payload.content, payload.source_sender)
    bus.publish("artifacts.changed", {"room_id": room_id})
    return {"ok": True, "artifact": art}


@router.delete("/api/rooms/{room_id}/artifacts/{artifact_id}")
def remove_room_artifact(room_id: str, artifact_id: int) -> dict:
    with db.get_db() as conn:
        owned = [a for a in db.list_artifacts(conn, room_id, limit=200) if a["id"] == artifact_id]
        if not owned or not db.delete_artifact(conn, artifact_id):
            raise HTTPException(status_code=404, detail="Artefak tidak ditemukan.")
    bus.publish("artifacts.changed", {"room_id": room_id})
    return {"ok": True}


@router.get("/api/rooms/{room_id}/decisions")
def list_room_decisions(room_id: str) -> dict:
    with db.get_db() as conn:
        if not db.get_room(conn, room_id):
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        return {"decisions": db.list_decisions(conn, room_id)}


@router.post("/api/rooms/{room_id}/decisions/{decision_id}/approve")
def approve_decision(room_id: str, decision_id: int) -> dict:
    with db.get_db() as conn:
        decision, tasks = db.approve_decision_to_tasks(conn, room_id, decision_id)
        if not decision:
            raise HTTPException(status_code=409, detail="Keputusan tidak ditemukan atau sudah diputuskan.")
    log_event("decision.approved", room_id=room_id, status="approved")
    bus.publish("decisions.changed", {"room_id": room_id, "decision": decision})
    bus.publish("tasks.changed", {"room_id": room_id})
    return {"ok": True, "decision": decision, "tasks_created": tasks}


@router.post("/api/rooms/{room_id}/decisions/{decision_id}/reject")
def reject_decision(room_id: str, decision_id: int) -> dict:
    return _decide(room_id, decision_id, "rejected")


def _decide(room_id: str, decision_id: int, status: str) -> dict:
    with db.get_db() as conn:
        decision = db.decide(conn, room_id, decision_id, status)
        if not decision:
            raise HTTPException(status_code=409, detail="Keputusan tidak ditemukan atau sudah diputuskan.")
    log_event("decision." + status, room_id=room_id, status=status)
    bus.publish("decisions.changed", {"room_id": room_id, "decision": decision})
    return {"ok": True, "decision": decision}


@router.get("/api/usage")
def get_usage() -> dict:
    with db.get_db() as conn:
        accounts = db.usage_summary(conn)
        totals = db.usage_totals(accounts)
        return {
            "accounts": accounts,
            "totals": totals,
            "note": "est_tokens = estimasi lokal chars/4 dari lalu lintas Majelis; kuota resmi Muse dilaporkan terhadap jatah langganan, lihat quota_snapshot.",
        }


class FeatureIn(BaseModel):
    action: str = Field(min_length=1, max_length=32)


@router.post("/api/accounts/{account_id}/feature")
async def run_account_feature(account_id: str, payload: FeatureIn) -> dict:
    """Run built-in Muse features on the account's dedicated system sidechat (zero Main chat pollution)."""
    if payload.action not in FEATURE_PROMPTS:
        raise HTTPException(status_code=422, detail="Aksi fitur tidak dikenal.")
    assert _hub_getter is not None
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
        if not acct:
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    try:
        res = await _hub_getter().run_account_feature_isolated(account_id, payload.action)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        from app.proxy_utils import sanitize_error_text
        raise HTTPException(status_code=502, detail=sanitize_error_text(str(exc))[:240]) from exc
    log_event("account.feature", account_id=account_id, status=payload.action)
    return {**res, "account_id": account_id, "action": payload.action}


@router.post("/api/usage/sync")
async def sync_usage() -> dict:
    """Direct automatic quota & referral sync for every account; costs no agent tokens."""
    assert _hub_getter is not None
    hub = _hub_getter()
    synced = await hub.sync_all_usage()
    synced_refs = await hub.sync_all_referrals()
    note = (
        f"Referral tersinkron: {synced_refs} akun (0 token)."
        + (" Endpoint kuota HTTP langsung tidak tersedia di muse.ai — gunakan 'Cek Kuota via Agent' untuk snapshot resmi." if synced == 0 else f" Kuota langsung: {synced} akun.")
    )
    with db.get_db() as conn:
        accounts = db.usage_summary(conn)
        return {"ok": True, "synced": synced, "synced_referrals": synced_refs, "note": note, "totals": db.usage_totals(accounts), "accounts": accounts}


@router.post("/api/usage/sync-agents")
async def sync_usage_via_agents() -> dict:
    """Sync quota for all awake accounts in parallel on isolated sessions (no Main Chat clutter)."""
    assert _hub_getter is not None
    hub = _hub_getter()
    res = await hub.sync_all_quotas_via_agents()
    synced_refs = await hub.sync_all_referrals()
    with db.get_db() as conn:
        accounts = db.usage_summary(conn)
        totals = db.usage_totals(accounts)
    note = f"Kuota tersinkron: {res['synced']}/{res['total']} akun · Referral: {synced_refs} akun."
    return {"ok": True, **res, "synced_referrals": synced_refs, "note": note, "totals": totals, "accounts": accounts}


@router.post("/api/accounts/sync-names")
async def sync_all_account_names_route() -> dict:
    """Pull native agent display names from Muse VMs for every awake account."""
    assert _hub_getter is not None
    return await _hub_getter().sync_all_account_names()


@router.post("/api/accounts/{account_id}/sync-name")
async def sync_one_account_name_route(account_id: str) -> dict:
    """Pull native agent display name from one Muse VM and sync direct room name."""
    assert _hub_getter is not None
    return await _hub_getter().sync_account_name_from_muse(account_id)


class AccountEmailIn(BaseModel):
    email: str = Field(default="", max_length=160)


@router.put("/api/accounts/{account_id}/email")
def save_account_email_route(account_id: str, payload: AccountEmailIn) -> dict:
    """Save or clear the linked login email/contact for a muse.ai account."""
    clean = payload.email.strip()
    if clean and ("@" not in clean or " " in clean):
        raise HTTPException(status_code=422, detail="Format email tidak valid.")
    with db.get_db() as conn:
        saved = db.set_account_email(conn, account_id, clean)
    if saved is None:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    bus.publish("accounts.changed", {"account_id": account_id})
    bus.publish("usage.changed", {"account_id": account_id})
    return {"ok": True, "account_id": account_id, "linked_email": saved}


@router.post("/api/referrals/sync")
async def sync_all_referrals_route() -> dict:
    """Direct /api/hatch/invite sync for every enabled account (0 tokens)."""
    assert _hub_getter is not None
    hub = _hub_getter()
    synced_refs = await hub.sync_all_referrals()
    with db.get_db() as conn:
        return {"ok": True, "synced_referrals": synced_refs, "accounts": db.usage_summary(conn)}


class VoiceSelectIn(BaseModel):
    voice_id: str = Field(min_length=2, max_length=160)
    voice_name: str = Field(default="", max_length=80)


class VoiceSpeakIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    voice_id: str = Field(default="", max_length=160)


@router.get("/api/accounts/{account_id}/voice")
async def get_account_voice(account_id: str) -> dict:
    """Active Muse voice and available voice library for Talk to Muse."""
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().voice_info(account_id))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal memuat suara Muse: {exc}") from None


@router.post("/api/accounts/{account_id}/voice")
async def set_account_voice(account_id: str, payload: VoiceSelectIn) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().set_voice(account_id, payload.voice_id, payload.voice_name)
        return {"ok": True, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal mengganti suara Muse: {exc}") from None


@router.post("/api/accounts/{account_id}/voice/speak")
async def speak_account_voice(account_id: str, payload: VoiceSpeakIn) -> Response:
    """Synthesize real Muse voice audio (audio/wav 24kHz mono) via VM gateway."""
    assert _hub_getter is not None
    try:
        wav_bytes = await _hub_getter().speak_text(account_id, payload.text, voice_id=payload.voice_id)
        return Response(content=wav_bytes, media_type="audio/wav", headers={"Cache-Control": "no-store"})
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal sintesis suara Muse: {exc}") from None


@router.post("/api/accounts/{account_id}/direct/{action}")
async def direct_feature(account_id: str, action: str) -> dict:
    """Direct gateway feature read; costs no agent tokens."""
    assert _hub_getter is not None
    try:
        return await _hub_getter().direct_feature(account_id, action)
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except Exception as exc:
        from app.muse_client import classify_error
        raise HTTPException(status_code=502,
                            detail=f"[{classify_error(str(exc))}] {exc}") from None


@router.get("/api/health/accounts")
def accounts_health() -> dict:
    with db.get_db() as conn:
        accounts = db.list_accounts(conn)
    return {"accounts": [{"id": a["id"], "name": a["name"], "status": a.get("status"),
                          "error": a.get("last_error") or a.get("error") or "",
                          "vm_id": a.get("vm_id") or ""} for a in accounts]}


class OrgRoleIn(BaseModel):
    org_role: str = Field(max_length=16)


class AccountRoleIn(BaseModel):
    desk_role: str = Field(default="Agen Muse", max_length=48)
    role_prompt: str = Field(default="", max_length=3000)
    org_role: str | None = Field(default=None, max_length=16)


class AccountRoleResetIn(BaseModel):
    clear_room_overrides: bool = True
    reset_org_role: bool = False
    sync_vm: bool = False


TEAM_PRESETS: list[dict] = [
    {
        "id": "konten",
        "name": "Tim Konten",
        "auto_mode": "relay",
        "mode_label": "Estafet Relay",
        "brief": "Estafet produksi konten: riset ide → naskah & hook → review visual & kualitas sebelum tayang.",
        "suggested_roles": ["Researcher", "Video Editor", "Graphic Designer"],
    },
    {
        "id": "audit",
        "name": "Tim Audit & Riset",
        "auto_mode": "majelis",
        "mode_label": "Majelis 3 Fase",
        "brief": "Musyawarah 3 fase: ajukan temuan berbasis bukti, kritik asumsi & celah, lalu sintesis keputusan final.",
        "suggested_roles": ["Researcher", "AI Mandor"],
    },
    {
        "id": "dev",
        "name": "Tim Software",
        "auto_mode": "relay",
        "mode_label": "Estafet Relay",
        "brief": "Alur rekayasa: bedah kode & desain → implementasi minimal & rapi → verifikasi tes dan risiko.",
        "suggested_roles": ["Software Engineer", "Researcher"],
    },
    {
        "id": "diskusi",
        "name": "Brainstorming",
        "auto_mode": "discuss",
        "mode_label": "Diskusi 2x",
        "brief": "Diskusi bebas 2 putaran antar agen untuk menggali sudut pandang, ide baru, dan opsi solusi konkret.",
        "suggested_roles": ["Marketer", "Researcher"],
    },
]

_ROLE_START = "<!-- MAJELIS-ROLE-START -->"
_ROLE_END = "<!-- MAJELIS-ROLE-END -->"


def _merge_role_into_agents_md(existing: str, account: dict) -> str:
    """Idempotently embed or update the managed Majelis role block in AGENTS.md."""
    org_label = "Mandor (koordinator & penyintesis)" if account.get("org_role") == "mandor" else "Karyawan (spesialis)"
    desk = (account.get("desk_role") or "Agen Muse").strip()
    prompt = (account.get("role_prompt") or "").strip() or "Fokus bekerja teliti sesuai arahan pemilik."
    block = "\n".join([
        _ROLE_START,
        f"## Peran Aktif dari Majelis Studio ({account.get('name', 'Agen')})",
        f"- **Level Organisasi**: {org_label}",
        f"- **Jabatan**: {desk}",
        f"- **Instruksi Peran**: {prompt}",
        _ROLE_END,
    ])
    src = (existing or "").strip()
    if _ROLE_START in src and _ROLE_END in src:
        head, _, rest = src.partition(_ROLE_START)
        _, _, tail = rest.partition(_ROLE_END)
        parts = [p for p in (head.strip(), block, tail.strip()) if p]
        return "\n\n".join(parts) + "\n"
    return (f"{src}\n\n{block}\n" if src else f"{block}\n")


def _strip_role_from_agents_md(existing: str) -> str:
    """Remove the managed Majelis role block from AGENTS.md while preserving owner text."""
    src = (existing or "").strip()
    if _ROLE_START not in src or _ROLE_END not in src:
        return existing or ""
    head, _, rest = src.partition(_ROLE_START)
    _, _, tail = rest.partition(_ROLE_END)
    parts = [p for p in (head.strip(), tail.strip()) if p]
    return ("\n\n".join(parts) + "\n") if parts else ""


class SkillTemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    category: str = Field(default="umum", max_length=32)
    desk_role: str = Field(default="Agen Muse", max_length=48)
    role_prompt: str = Field(default="", max_length=3000)


class DelegateIn(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    assignee_id: str = Field(min_length=1, max_length=64)


@router.get("/api/dashboard")
def dashboard() -> dict:
    with db.get_db() as conn:
        return db.dashboard_summary(conn)


@router.post("/api/desktop/launch")
def launch_desktop_shell() -> dict:
    """Launch the local Electron hybrid desktop shell silently (zero screen disturbance)."""
    import os as _os
    import subprocess as _subprocess
    from pathlib import Path as _Path

    root = _Path(__file__).resolve().parent.parent
    desktop = root / "desktop"
    bin_name = "electron.cmd" if _os.name == "nt" else "electron"
    electron_bin = desktop / "node_modules" / ".bin" / bin_name
    if not electron_bin.is_file():
        raise HTTPException(
            status_code=400,
            detail=f"Binary Electron belum terpasang di {electron_bin}. Jalankan npm install di folder desktop/.",
        )
    flags = 0x08000000 if _os.name == "nt" else 0
    proc = _subprocess.Popen(
        [str(electron_bin), str(desktop)],
        cwd=str(root),
        stdout=_subprocess.DEVNULL,
        stderr=_subprocess.DEVNULL,
        stdin=_subprocess.DEVNULL,
        creationflags=flags,
    )
    return {"ok": True, "pid": proc.pid}


class DesktopCookieSyncedIn(BaseModel):
    account_id: str = Field(min_length=1, max_length=64)


async def _verify_synced_desktop_account(hub, aid: str) -> None:
    try:
        with db.get_db() as conn:
            acct = db.get_account(conn, aid)
        if not acct:
            return
        client = hub._get_client(acct)
        if not getattr(client, "cookies", ""):
            return
        ok, detail, vm_id = await client.test()
        if ok:
            with db.get_db() as conn:
                db.set_account_status(conn, aid, "online", error="", vm_id=vm_id or None)
            hub.schedule_avatar_sync(aid)
        else:
            with db.get_db() as conn:
                db.set_account_status(conn, aid, "error", error=detail[:240])
        bus.publish("accounts.changed", {"account_id": aid})
    except Exception:
        pass


@router.post("/api/desktop/cookie-synced")
async def notify_desktop_cookie_synced(payload: DesktopCookieSyncedIn) -> dict:
    """Refresh in-memory client and verify account online after Electron syncs muse.ai cookies."""
    import asyncio as _asyncio

    assert _hub_getter is not None
    hub = _hub_getter()
    aid = payload.account_id.strip()
    await hub.drop_client(aid)
    hub.invalidate_session_cache(aid)
    bus.publish("accounts.changed", {"account_id": aid})
    _asyncio.create_task(_verify_synced_desktop_account(hub, aid))
    return {"ok": True, "account_id": aid}


@router.get("/api/rooms/presets")
def room_presets() -> dict:
    return {"presets": TEAM_PRESETS}


@router.post("/api/accounts/{account_id}/org-role")
def set_org_role(account_id: str, payload: OrgRoleIn) -> dict:
    with db.get_db() as conn:
        ok = db.set_org_role(conn, account_id, payload.org_role)
    if not ok:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True, "org_role": payload.org_role}


@router.put("/api/accounts/{account_id}/role")
def update_account_role_route(account_id: str, payload: AccountRoleIn) -> dict:
    if payload.org_role is not None and payload.org_role not in ("mandor", "karyawan"):
        raise HTTPException(status_code=422, detail="org_role harus 'mandor' atau 'karyawan'.")
    with db.get_db() as conn:
        ok = db.update_account_role(
            conn,
            account_id,
            desk_role=payload.desk_role,
            role_prompt=payload.role_prompt,
            org_role=payload.org_role,
        )
        acct = db.get_account(conn, account_id) if ok else None
    if not ok or not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    log_event("account.role_updated", account_id=account_id, status=acct.get("org_role") or "karyawan")
    bus.publish("accounts.changed", {"account_id": account_id})
    return {
        "ok": True,
        "account_id": account_id,
        "org_role": acct.get("org_role") or "karyawan",
        "desk_role": acct.get("desk_role") or "Agen Muse",
        "role_prompt": acct.get("role_prompt") or "",
    }


@router.post("/api/accounts/{account_id}/role/sync-vm")
async def sync_role_to_vm(account_id: str) -> dict:
    assert _hub_getter is not None
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    hub = _hub_getter()
    try:
        existing = await hub.read_vm_file(account_id, "AGENTS.md")
    except Exception:
        existing = ""
    merged = _merge_role_into_agents_md(existing, acct)
    try:
        await hub.write_vm_file(account_id, "AGENTS.md", merged, append=False)
    except Exception as exc:
        from app.proxy_utils import sanitize_error_text
        raise HTTPException(status_code=502, detail=f"Gagal menulis AGENTS.md ke VM: {sanitize_error_text(str(exc))[:200]}") from exc
    log_event("account.role_synced_vm", account_id=account_id, status="ok")
    return {"ok": True, "path": "AGENTS.md", "bytes": len(merged.encode("utf-8"))}


@router.post("/api/accounts/{account_id}/role/reset")
async def reset_account_role_route(account_id: str, payload: AccountRoleResetIn | None = None) -> dict:
    opts = payload or AccountRoleResetIn()
    with db.get_db() as conn:
        ok = db.reset_account_role(
            conn,
            account_id,
            clear_room_overrides=opts.clear_room_overrides,
            reset_org_role=opts.reset_org_role,
        )
        acct = db.get_account(conn, account_id) if ok else None
    if not ok or not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    vm_cleaned = False
    if opts.sync_vm and _hub_getter is not None:
        hub = _hub_getter()
        try:
            existing = await hub.read_vm_file(account_id, "AGENTS.md")
            if _ROLE_START in (existing or ""):
                cleaned = _strip_role_from_agents_md(existing)
                await hub.write_vm_file(account_id, "AGENTS.md", cleaned, append=False)
                vm_cleaned = True
        except Exception:
            vm_cleaned = False
    log_event("account.role_reset", account_id=account_id, status="default")
    bus.publish("accounts.changed", {"account_id": account_id})
    bus.publish("rooms.changed", {})
    return {
        "ok": True,
        "account_id": account_id,
        "desk_role": acct.get("desk_role") or "Agen Muse",
        "role_prompt": acct.get("role_prompt") or "",
        "org_role": acct.get("org_role") or "karyawan",
        "vm_cleaned": vm_cleaned,
    }


class AutoAllowIn(BaseModel):
    on: bool = True


@router.post("/api/accounts/auto-allow-all")
def set_all_auto_allow(payload: AutoAllowIn) -> dict:
    with db.get_db() as conn:
        ids = [a["id"] for a in db.list_accounts(conn)]
        for aid in ids:
            db.set_account_auto_allow(conn, aid, payload.on)
    log_event("account.auto_allow_all", status="on" if payload.on else "off")
    bus.publish("accounts.changed", {})
    return {"ok": True, "auto_allow": payload.on, "accounts": len(ids)}


@router.post("/api/accounts/{account_id}/auto-allow")
def set_account_auto_allow(account_id: str, payload: AutoAllowIn) -> dict:
    with db.get_db() as conn:
        ok = db.set_account_auto_allow(conn, account_id, payload.on)
    if not ok:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    log_event("account.auto_allow", account_id=account_id, status="on" if payload.on else "off")
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True, "auto_allow": payload.on}


class CredentialBoxIn(BaseModel):
    connector: str = Field(min_length=1, max_length=80)


def _clean_connector_name(raw: str) -> str:
    import re as _re
    if any(ord(c) < 32 or ord(c) == 127 for c in (raw or "")):
        raise HTTPException(status_code=422, detail="Nama connector tidak boleh mengandung karakter kontrol atau baris baru.")
    cleaned = " ".join((raw or "").split())
    if not cleaned or not _re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-+/]{0,31}(?: [A-Za-z0-9._\-+/]{1,31}){0,2}", cleaned):
        raise HTTPException(status_code=422, detail="Nama connector hanya boleh huruf, angka, spasi (maks 3 kata), atau ._-+/ (maks 64 karakter).")
    return cleaned


@router.post("/api/accounts/{account_id}/credential-box")
async def credential_box(account_id: str, payload: CredentialBoxIn) -> dict:
    """Ask that account's Muse to open its secure credential box for a connector."""
    assert _hub_getter is not None
    connector = _clean_connector_name(payload.connector)
    prompt = (
        f"[MAJELIS-CREDENTIAL] Pemilik meminta kotak keamanan kredensial untuk connector "
        f"'{connector}' di akunmu. Buka kotak kredensial aman resmi Muse untuk "
        f"connector itu sekarang (secure entry, bukan chat), supaya pemilik bisa mengisi "
        f"sendiri. Jangan pernah meminta password/API key lewat chat. Sesudah kotak dibuka, "
        f"laporkan singkat statusnya."
    )
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
        if not acct:
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
        room = db.find_direct_room(conn, account_id)
        if not room:
            rid = db.create_room(conn, acct["name"], "direct", [account_id], auto_mode="none")
            room = db.get_room(conn, rid)
    try:
        msg = _hub_getter().submit_user_message(room["id"], prompt)
    except QueueFullError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    log_event("account.credential_box", account_id=account_id, status=connector[:40])
    return {"ok": True, "room_id": room["id"], "message_id": msg["id"]}


class AvatarImageIn(BaseModel):
    data_url: str = Field(default="", max_length=950_000)


@router.post("/api/accounts/{account_id}/avatar-image")
def set_avatar_image(account_id: str, payload: AvatarImageIn) -> dict:
    url = payload.data_url.strip()
    avatar_dir = db.DB_FILE.parent / "avatars"
    with db.get_db() as conn:
        if not db.get_account(conn, account_id):
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
        if not url:
            delete_avatar_files(avatar_dir, account_id)
            db.set_avatar_image(conn, account_id, "")
            stored_url = ""
        else:
            try:
                raw, _ext, _mime = decode_avatar_data_url(url)
                stored_url = save_avatar_bytes(avatar_dir, account_id, raw)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            db.set_avatar_image(conn, account_id, stored_url)
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True, "avatar_image": stored_url}


@router.get("/api/accounts/{account_id}/avatar-image")
def get_avatar_image(account_id: str) -> Response:
    avatar_dir = db.DB_FILE.parent / "avatars"
    found = find_avatar_file(avatar_dir, account_id)
    if found:
        path, mime = found
        return FileResponse(path, media_type=mime, headers={"Cache-Control": "private, max-age=3600"})
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
    legacy = str((acct or {}).get("avatar_image") or "")
    if legacy.startswith("data:"):
        try:
            raw, _ext, mime = decode_avatar_data_url(legacy)
            return Response(content=raw, media_type=mime, headers={"Cache-Control": "private, max-age=3600"})
        except ValueError:
            pass
    raise HTTPException(status_code=404, detail="Avatar belum diatur.")


@router.get("/api/coordination")
def coordination() -> dict:
    """One workspace view: who coordinates where, open work, pending decisions."""
    with db.get_db() as conn:
        rooms = db.list_rooms(conn)
        tasks = [dict(r) for r in conn.execute(
            "SELECT t.id, t.room_id, t.title, t.status, t.code, a.name AS assignee "
            "FROM workspace_tasks t LEFT JOIN accounts a ON a.id = t.assignee_id "
            "WHERE t.status NOT IN ('done', 'rejected') ORDER BY t.updated_at DESC LIMIT 50").fetchall()]
        decisions = [dict(r) for r in conn.execute(
            "SELECT id, room_id, title, status FROM room_decisions "
            "WHERE status = 'proposed' ORDER BY created_at DESC LIMIT 20").fetchall()]
        return {
            "rooms": [{"id": r["id"], "name": r["name"], "kind": r["kind"],
                       "auto_mode": r.get("auto_mode"), "auto_allow": bool(r.get("auto_allow")),
                       "members": [m["name"] for m in r.get("members", [])]} for r in rooms],
            "open_tasks": tasks,
            "pending_decisions": decisions,
            "dashboard": db.dashboard_summary(conn),
        }


@router.get("/api/skills/templates")
def skill_templates() -> dict:
    with db.get_db() as conn:
        return {"templates": db.list_skill_templates(conn)}


@router.post("/api/skills/templates")
def create_skill_template(payload: SkillTemplateIn) -> dict:
    with db.get_db() as conn:
        tpl = db.create_skill_template(conn, payload.name, payload.category,
                                       payload.desk_role, payload.role_prompt)
    log_event("skill_template.create", name=payload.name)
    return {"template": tpl}


class ApplySkillIn(BaseModel):
    sync_vm: bool = False


class ApplySkillBulkIn(BaseModel):
    account_ids: list[str] = Field(min_length=1, max_length=30)
    sync_vm: bool = False


async def _plant_skill_on_vm(hub, account_id: str, tpl: dict) -> tuple[bool, str]:
    from app.skill_import import render_vm_skill_markdown, slugify_skill
    vm_path = f"skills/{slugify_skill(tpl['name'])}/SKILL.md"
    try:
        await hub.write_vm_file(account_id, vm_path, render_vm_skill_markdown(tpl), append=False)
        return True, vm_path
    except Exception:
        return False, vm_path


@router.put("/api/skills/templates/{template_id}")
def update_skill_template_route(template_id: int, payload: SkillTemplateIn) -> dict:
    with db.get_db() as conn:
        tpl = db.update_skill_template(
            conn, template_id,
            name=payload.name, category=payload.category,
            desk_role=payload.desk_role, role_prompt=payload.role_prompt,
        )
    if not tpl:
        raise HTTPException(status_code=404, detail="Template skill tidak ditemukan")
    return {"ok": True, "template": tpl}


@router.delete("/api/skills/templates/{template_id}")
def delete_skill_template_route(template_id: int) -> dict:
    with db.get_db() as conn:
        ok = db.delete_skill_template(conn, template_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Template skill tidak ditemukan")
    return {"ok": True}


@router.post("/api/skills/templates/import")
async def import_skill_templates_route(file: _UploadFile = _File(...)) -> dict:
    from app.skill_import import MAX_SKILL_UPLOAD_BYTES, parse_skill_upload
    raw = await file.read(MAX_SKILL_UPLOAD_BYTES + 1)
    try:
        items = parse_skill_upload(file.filename or "skill.md", raw)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    saved: list[dict] = []
    with db.get_db() as conn:
        for item in items:
            saved.append(db.create_skill_template(
                conn, item["name"], item["category"], item["desk_role"], item["role_prompt"]
            ))
    log_event("skill_template.import", count=len(saved))
    return {"ok": True, "imported": len(saved), "templates": saved}


@router.post("/api/skills/templates/{template_id}/apply-bulk")
async def apply_skill_bulk_route(template_id: int, payload: ApplySkillBulkIn) -> dict:
    import asyncio as _asyncio
    with db.get_db() as conn:
        tpl = db.get_skill_template(conn, template_id)
        if not tpl:
            raise HTTPException(status_code=404, detail="Template skill tidak ditemukan")
        applied_ids = [aid for aid in payload.account_ids if db.apply_skill_template(conn, aid, tpl)]
    vm_ok = 0
    if payload.sync_vm and applied_ids and _hub_getter is not None:
        hub = _hub_getter()
        res = await _asyncio.gather(*(_plant_skill_on_vm(hub, aid, tpl) for aid in applied_ids))
        vm_ok = sum(1 for ok, _p in res if ok)
    bus.publish("accounts.changed", {})
    return {"ok": True, "applied": len(applied_ids), "vm_synced": vm_ok, "template": tpl["name"]}


@router.post("/api/accounts/{account_id}/apply-skill/{template_id}")
async def apply_skill(account_id: str, template_id: int, payload: ApplySkillIn | None = None) -> dict:
    with db.get_db() as conn:
        tpl = db.get_skill_template(conn, template_id)
        if not tpl:
            raise HTTPException(status_code=404, detail="Template skill tidak ditemukan")
        ok = db.apply_skill_template(conn, account_id, tpl)
    if not ok:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    vm_synced, vm_path = False, ""
    if payload and payload.sync_vm and _hub_getter is not None:
        vm_synced, vm_path = await _plant_skill_on_vm(_hub_getter(), account_id, tpl)
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True, "template": tpl["name"], "vm_synced": vm_synced, "vm_path": vm_path}


@router.post("/api/rooms/{room_id}/delegate")
async def delegate(room_id: str, payload: DelegateIn) -> dict:
    assert _hub_getter is not None
    try:
        return _hub_getter().delegate_task(room_id, payload.title, payload.assignee_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Ruang atau akun tidak ditemukan") from None


def _collect_ip_collisions(conn) -> dict:
    from app.proxy_utils import find_ip_collisions

    ip_map: dict[str, str] = {}
    for a in db.list_accounts(conn):
        if a.get("last_exit_ip"):
            ip_map[a["name"]] = a["last_exit_ip"]
    for p in db.list_proxies(conn):
        if p.get("last_ip") and not p.get("assigned_account_id"):
            ip_map[f"pool:{p['label']}"] = p["last_ip"]
    return find_ip_collisions(ip_map)


def _record_exit_and_shared(account_id: str, acct_name: str, exit_info: dict) -> list[str]:
    exit_ip = exit_info.get("exit_ip") or ""
    with db.get_db() as conn:
        if exit_ip:
            db.set_account_exit_ip(conn, account_id, ip=exit_ip, country=exit_info.get("country") or "")
        collisions = _collect_ip_collisions(conn)
    return [n for n in collisions["shared"].get(exit_ip, []) if n != acct_name]


def _proxy_base_info(exit_info: dict, real_proxy: str) -> dict:
    from app.proxy_utils import dns_mode_label
    return {
        "proxy": True,
        "exit_ip": exit_info.get("exit_ip") or "",
        "country": exit_info.get("country") or "",
        "isp": exit_info.get("isp") or "",
        "ip_class": exit_info.get("ip_class") or "",
        "is_datacenter": bool(exit_info.get("is_datacenter")),
        "rollout_supported": bool(exit_info.get("rollout_supported", True)),
        "region_advice": exit_info.get("region_advice") or "",
        "latency_ms": exit_info.get("latency_ms") or 0,
        "dns_mode": dns_mode_label(real_proxy),
    }


@router.post("/api/accounts/{account_id}/proxy-test")
async def proxy_test(account_id: str) -> dict:
    """Test the account proxy/VPN route: Exit IP, remote DNS, muse.ai session, and Same-IP cap."""
    import asyncio as _asyncio

    from app.muse_client import classify_error, fetch_session_info
    from app.proxy_utils import detect_region_lock_text, probe_proxy_exit_ip, sanitize_error_text
    assert _hub_getter is not None
    hub = _hub_getter()
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
    real_proxy = hub.resolve_proxy(acct)
    if not real_proxy:
        return {"ok": False, "proxy": False, "detail": "Proxy belum diatur untuk akun ini"}
    exit_info = await _asyncio.wait_for(
        _asyncio.to_thread(probe_proxy_exit_ip, real_proxy, timeout=12.0), timeout=16
    )
    base = _proxy_base_info(exit_info, real_proxy)
    try:
        cookies = hub.secrets.decrypt(bytes(acct["encrypted_secret"]), f"acct:{account_id}".encode("utf-8"))
        info = await _asyncio.wait_for(_asyncio.to_thread(fetch_session_info, cookies, proxy_url=real_proxy), timeout=30)
        shared = _record_exit_and_shared(account_id, acct["name"], exit_info)
        return {**base, "ok": True, "vm_id": info.get("vm_id") or "", "wss_proxy_enforced": True,
                "shared_with": shared, "same_ip_warning": bool(shared), "region_lock_detected": False}
    except Exception as exc:
        clean = sanitize_error_text(str(exc))
        reg_lock = bool(detect_region_lock_text(clean)) or ("lock region" in clean.lower())
        return {**base, "ok": False, "region_lock_detected": reg_lock,
                "detail": f"[{classify_error(clean)}] {clean}"[:240]}


def _read_sw_cache_name() -> str:
    import re as _re
    from pathlib import Path as _Path

    sw_file = _Path(__file__).parent / "static" / "sw.js"
    try:
        m = _re.search(r'const\s+CACHE\s*=\s*"([^"]+)"', sw_file.read_text(encoding="utf-8"))
        return m.group(1) if m else "unknown"
    except OSError:
        return "unknown"


@router.get("/api/dev/info")
def dev_info() -> dict:
    """Developer tools: version, gateway routes, table counts (no secrets)."""
    from app.muse_client import DIRECT_FEATURES, ROUTES
    with db.get_db() as conn:
        counts = {}
        for table in ("accounts", "rooms", "messages", "workspace_tasks",
                      "room_decisions", "usage_events", "skill_templates"):
            try:
                counts[table] = int(conn.execute(
                    "SELECT COUNT(*) FROM " + table).fetchone()[0])  # noqa: S608 fixed list
            except Exception:
                counts[table] = None
    return {"version": "10.2.3", "sw_cache": _read_sw_cache_name(), "gateway_routes": sorted(ROUTES),
            "direct_features": {k: list(v) for k, v in DIRECT_FEATURES.items()},
            "tables": counts}


@router.get("/api/account-creator/plan")
def account_creator_plan() -> dict:
    """Account Creator wizard plan. Signup itself stays with the owner:
    muse.ai registration needs a human email/OTP/captcha, so Majelis prepares
    the slot, surfaces saved referral codes for the 48h bonus, and imports
    cookies (single or batch) or runs owner-assisted OTP login."""
    with db.get_db() as conn:
        accounts = db.list_accounts(conn)
        proxies = db.list_proxies(conn)
        skills = db.list_skill_templates(conn)
    saved_referrals = [
        {"account_id": a["id"], "name": a["name"], "code": a["referral_code"], "uses_left": a.get("referral_uses_left")}
        for a in accounts if a.get("referral_code")
    ]
    return {
        "steps": [
            {"step": 1, "title": "Buat slot akun", "detail": "Nama + peran mandor/karyawan + skill template + proxy"},
            {"step": 2, "title": "Daftar di muse.ai", "detail": "Pemilik daftar sendiri (email/OTP/captcha manusia)",
             "url": "https://muse.ai/"},
            {"step": 3, "title": "Impor cookie", "detail": "Tempel 1 cookie, Batch (label | cookie), atau Email/OTP"},
            {"step": 4, "title": "Masuk ruang", "detail": "Uji VM, masukkan ke ruang grup, dan cek kuota awal"},
        ],
        "saved_referrals": saved_referrals,
        "proxy_count": len(proxies),
        "skill_templates": [{"id": s["id"], "name": s["name"], "desk_role": s["desk_role"]} for s in skills],
    }


class DelegateContractIn(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    assignee_id: str = Field(default="", max_length=64)
    expected_output: str = Field(default="", max_length=1000)


class EvaluateIn(BaseModel):
    verdict: str = Field(max_length=16)
    note: str = Field(default="", max_length=500)


class EmployeeIn(BaseModel):
    handle: str = Field(min_length=1, max_length=48)
    identity: str = Field(default="", max_length=4000)
    soul: str = Field(default="", max_length=4000)
    memory: str = Field(default="", max_length=8000)
    skills: str = Field(default="", max_length=4000)


class ApiKeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    tier: str = Field(default="read", max_length=16)


@router.post("/api/rooms/{room_id}/delegate-contract")
async def delegate_contract(room_id: str, payload: DelegateContractIn) -> dict:
    assert _hub_getter is not None
    try:
        return _hub_getter().delegate_task(room_id, payload.title, payload.assignee_id,
                                           payload.expected_output)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.post("/api/tasks/{task_id}/evaluate")
async def evaluate_task(task_id: int, payload: EvaluateIn) -> dict:
    assert _hub_getter is not None
    task = _hub_getter().evaluate_delegation(task_id, payload.verdict, payload.note)
    if not task:
        raise HTTPException(status_code=409, detail="Tugas tidak dalam status review")
    return {"task": task}


class BroadcastIn(BaseModel):
    text: str = Field(default="", max_length=4000)
    title: str = Field(default="", max_length=4000)


@router.post("/api/broadcast")
async def broadcast(payload: BroadcastIn) -> dict:
    assert _hub_getter is not None
    message = (payload.text or payload.title).strip()
    if not message:
        raise HTTPException(status_code=422, detail="Pesan broadcast wajib diisi.")
    return _hub_getter().broadcast(message)


@router.get("/api/employees")
def employees() -> dict:
    with db.get_db() as conn:
        return {"employees": db.list_employee_profiles(conn),
                "health": db.account_health(conn)}


@router.put("/api/accounts/{account_id}/employee")
def put_employee(account_id: str, payload: EmployeeIn) -> dict:
    with db.get_db() as conn:
        if not db.get_account(conn, account_id):
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
        profile = db.upsert_employee_profile(conn, account_id, payload.handle,
                                             payload.identity, payload.soul,
                                             payload.memory, payload.skills)
    return {"employee": profile}


@router.post("/api/employees/{from_id}/switch/{to_id}")
def switch_employee(from_id: str, to_id: str) -> dict:
    with db.get_db() as conn:
        profile = db.switch_employee_account(conn, from_id, to_id)
    if not profile:
        raise HTTPException(status_code=404, detail="Profil atau akun tujuan tidak ditemukan")
    return {"employee": profile}


@router.post("/api/api-keys")
def create_key(payload: ApiKeyIn) -> dict:
    with db.get_db() as conn:
        return db.create_api_key(conn, payload.name, payload.tier)


@router.get("/api/approvals/history")
def approvals_history() -> dict:
    with db.get_db() as conn:
        return {"records": db.list_approvals(conn),
                "kill_switch": db.kv_get(conn, "auto_allow_kill", "0") == "1"}


@router.post("/api/approvals/kill-switch")
def kill_switch(payload: OrgRoleIn) -> dict:
    on = payload.org_role in ("on", "1", "true")
    with db.get_db() as conn:
        db.kv_set(conn, "auto_allow_kill", "1" if on else "0")
    log_event("auto_allow.kill_switch", on=on)
    return {"kill_switch": on}


def _require_key(request: Request, tier: str) -> dict:
    raw = request.headers.get("x-api-key", "")
    with db.get_db() as conn:
        key = db.verify_api_key(conn, raw, tier)
    if not key:
        raise HTTPException(status_code=401, detail="API key tidak sah atau tier kurang")
    return key


@router.get("/v1/employees")
def v1_employees(request: Request) -> dict:
    _require_key(request, "read")
    with db.get_db() as conn:
        return {"employees": db.list_employee_profiles(conn)}


@router.post("/v1/tasks")
async def v1_assign(request: Request, payload: DelegateContractIn) -> dict:
    _require_key(request, "generate")
    assert _hub_getter is not None
    with db.get_db() as conn:
        rooms = db.list_rooms(conn)
    if not rooms:
        raise HTTPException(status_code=409, detail="Belum ada ruang")
    try:
        return _hub_getter().delegate_task(rooms[0]["id"], payload.title,
                                           payload.assignee_id, payload.expected_output,
                                           delegated_by="api")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.get("/api/pool")
def pool() -> dict:
    with db.get_db() as conn:
        return {"pool": db.pool_summary(conn), "health": db.account_health(conn)}


@router.post("/api/overnight-brief")
async def overnight_brief(payload: DelegateContractIn) -> dict:
    """Brief semalam: delegasikan sekarang, laporan pagi dari /api/morning-report."""
    assert _hub_getter is not None
    with db.get_db() as conn:
        rooms = db.list_rooms(conn)
        db.kv_set(conn, "overnight_brief_at", db.now_iso())
    if not rooms:
        raise HTTPException(status_code=409, detail="Belum ada ruang")
    try:
        return _hub_getter().delegate_task(rooms[0]["id"], payload.title,
                                           payload.assignee_id, payload.expected_output,
                                           delegated_by="overnight")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None


@router.get("/api/morning-report")
def morning_report() -> dict:
    with db.get_db() as conn:
        since = db.kv_get(conn, "overnight_brief_at", "")
        report = db.morning_report(conn, since)
        report["since"] = since
        report["pool"] = db.pool_summary(conn)
        return report


def _build_rotation_bundle(conn) -> tuple[list[tuple[str, bytes, bytes]], int, int]:
    acct_rows = conn.execute(
        "SELECT id, encrypted_secret, encrypted_proxy FROM accounts WHERE encrypted_secret IS NOT NULL"
    ).fetchall()
    pool_rows = conn.execute(
        "SELECT id, encrypted_url FROM proxy_pool WHERE encrypted_url IS NOT NULL"
    ).fetchall()
    wg_rows = conn.execute(
        "SELECT id, encrypted_conf FROM wg_tunnels WHERE encrypted_conf IS NOT NULL"
    ).fetchall()
    bundle: list[tuple[str, bytes, bytes]] = []
    for r in acct_rows:
        bundle.append((f"secret:{r['id']}", bytes(r["encrypted_secret"]), f"acct:{r['id']}".encode()))
        if r["encrypted_proxy"]:
            bundle.append((f"acctproxy:{r['id']}", bytes(r["encrypted_proxy"]), f"acct-proxy:{r['id']}".encode()))
    for p in pool_rows:
        bundle.append((f"pool:{p['id']}", bytes(p["encrypted_url"]), f"proxy:{p['id']}".encode()))
    for w in wg_rows:
        bundle.append((f"wg:{w['id']}", bytes(w["encrypted_conf"]), f"wg:{w['id']}".encode()))
    return bundle, len(acct_rows), len(pool_rows)


def _apply_rotation_bundle(conn, rotated: list[tuple[str, bytes]]) -> None:
    sql_map = {
        "secret": "UPDATE accounts SET encrypted_secret=? WHERE id=?",
        "acctproxy": "UPDATE accounts SET encrypted_proxy=? WHERE id=?",
        "pool": "UPDATE proxy_pool SET encrypted_url=? WHERE id=?",
        "wg": "UPDATE wg_tunnels SET encrypted_conf=? WHERE id=?",
    }
    for key_tag, ciphertext in rotated:
        kind, rid = key_tag.split(":", 1)
        conn.execute(sql_map[kind], (ciphertext, rid))


@router.post("/api/security/rotate-key")
async def rotate_key() -> dict:
    """Re-encrypt every account secret, account proxy, and proxy_pool URL atomically."""
    assert _hub_getter is not None
    import os
    if os.environ.get("MAJELIS_SECRET_KEY"):
        raise HTTPException(status_code=409, detail="Kunci dari environment; rotasi lewat environment.")
    hub = _hub_getter()
    with db.get_db() as conn:
        bundle, n_acct, n_pool = _build_rotation_bundle(conn)
        rotated = hub.secrets.rotate_items(bundle)
        _apply_rotation_bundle(conn, rotated)
    hub.secrets.commit_rotation()
    for account_id in list(hub._clients.keys()):
        await hub.drop_client(account_id)
    log_event("security.rotate_key", status="ok")
    return {"ok": True, "accounts": n_acct, "proxies": n_pool}


class ReferralManualIn(BaseModel):
    code: str = Field(default="", max_length=32)
    uses_left: int | None = Field(default=None, ge=0, le=9999)
    reward: str = Field(default="", max_length=200)


@router.post("/api/accounts/{account_id}/referral")
async def referral(account_id: str) -> dict:
    assert _hub_getter is not None
    ref = await _hub_getter().referral_code(account_id)
    if not ref:
        raise HTTPException(
            status_code=502,
            detail="Kode referral belum terbaca otomatis. Pakai tombol Cek via Agent, Probe Endpoint, atau simpan kode manual dari Settings → General di muse.ai.",
        )
    return {"ok": True, "referral": ref}


@router.put("/api/accounts/{account_id}/referral")
def save_manual_referral(account_id: str, payload: ReferralManualIn) -> dict:
    """Save or clear a manual referral/invite code for one account."""
    from app.muse_client import _valid_referral_code
    raw = payload.code.strip()
    if raw and not _valid_referral_code("invite_code", raw):
        raise HTTPException(status_code=422, detail="Format kode referral tidak valid (4–32 huruf/angka/-/_).")
    with db.get_db() as conn:
        saved = db.set_account_referral(
            conn, account_id, code=raw, uses_left=payload.uses_left, reward=payload.reward
        )
    if saved is None:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    bus.publish("accounts.changed", {"account_id": account_id})
    bus.publish("usage.changed", {"account_id": account_id})
    log_event("account.referral_manual", account_id=account_id, status="saved" if raw else "cleared")
    return {"ok": True, "referral": {**saved, "source": "manual"}}


class ReferralRedeemIn(BaseModel):
    code: str = Field(min_length=4, max_length=32)


@router.post("/api/accounts/{account_id}/referral/redeem")
async def redeem_account_referral(account_id: str, payload: ReferralRedeemIn) -> dict:
    """Redeem a Muse invite code via POST /api/hatch/invite-code/redeem."""
    assert _hub_getter is not None
    try:
        res = await _hub_getter().redeem_invite_code(account_id, payload.code)
        return res
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        from app.proxy_utils import sanitize_error_text
        raise HTTPException(status_code=502, detail=sanitize_error_text(str(exc))[:240]) from None


@router.get("/api/accounts/{account_id}/referral/probe")
async def probe_account_referral(account_id: str) -> dict:
    """Read-only HTTP status/content-type diagnostic for referral candidate endpoints (no secrets)."""
    assert _hub_getter is not None
    try:
        res = await _hub_getter().probe_referral(account_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Probe gagal: {exc}") from None
    if res is None:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    return {"ok": True, **res}


@router.post("/api/accounts/{account_id}/quota-sync")
async def quota_sync(account_id: str) -> dict:
    """Direct quota sync for one account; no agent message, no token cost."""
    assert _hub_getter is not None
    quota = await _hub_getter().sync_usage(account_id)
    if not quota:
        raise HTTPException(status_code=502,
                            detail="Endpoint kuota muse.ai belum menjawab untuk akun ini.")
    return {"ok": True, "quota": quota}


class ProxyIn(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=4, max_length=500)
    region: str = Field(default="US", max_length=20)


@router.get("/api/proxies")
def proxies_list() -> dict:
    with db.get_db() as conn:
        return {
            "proxies": db.list_proxies(conn),
            "collisions": _collect_ip_collisions(conn),
            "guide": [
                "1. Pakai proxy/SOCKS5 per akun (maks. 2 akun per IP untuk aman). socks5:// otomatis di-upgrade ke socks5h:// (anti DNS leak) dan tunnel wss:// ikut ter-proxy.",
                "2. Hindari menyalakan VPN desktop global Windows saat memakai banyak akun tanpa proxy: semua akun tanpa proxy akan berbagi 1 IP datacenter yang sama.",
                "3. Gunakan tombol Tes pada setiap proxy untuk memeriksa Exit IP, negara, latensi, dan deteksi tabrakan IP.",
                "4. Jangan pakai proxy gratis publik tidak dikenal: cookie & sesi akun lewat server orang.",
            ],
        }


@router.post("/api/proxies")
def proxies_add(payload: ProxyIn) -> dict:
    assert _hub_getter is not None
    import uuid as _uuid

    from app.proxy_utils import normalize_proxy_url
    try:
        norm = normalize_proxy_url(payload.url)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    pid = "proxy-" + _uuid.uuid4().hex[:10]
    cipher = _hub_getter().secrets.encrypt(norm, f"proxy:{pid}".encode())
    with db.get_db() as conn:
        db.add_proxy(conn, pid, payload.label.strip(), payload.region.strip() or "US", cipher)
    return {"ok": True, "id": pid}


def _probe_pool_proxy_sync(url: str, *, include_ip: bool = True) -> dict:
    from app.proxy_utils import probe_muse_tls, probe_proxy_exit_ip

    tls = probe_muse_tls(url, timeout=8.0)
    if not include_ip:
        return {
            "ok": bool(tls["ok"]),
            "exit_ip": "",
            "country": "",
            "latency_ms": int(tls["latency_ms"]),
            "muse_tls": tls,
            "error": tls["error"],
        }
    res = probe_proxy_exit_ip(url, timeout=12.0)
    res["muse_tls"] = tls
    if not tls["ok"]:
        res["ok"] = False
        res["error"] = f"TLS muse.ai gagal: {tls['error'] or 'ditolak'}"
    elif tls["latency_ms"] and not res.get("latency_ms"):
        res["latency_ms"] = tls["latency_ms"]
    return res


@router.post("/api/proxies/{proxy_id}/test")
async def proxies_test(proxy_id: str) -> dict:
    """Probe Exit IP, country, ISP, latency, and strict https://muse.ai TLS for a pool proxy."""
    import asyncio as _asyncio

    assert _hub_getter is not None
    hub = _hub_getter()
    with db.get_db() as conn:
        proxy = db.get_proxy(conn, proxy_id)
    if not proxy:
        raise HTTPException(status_code=404, detail="Proxy tidak ditemukan")
    url = hub.secrets.decrypt(bytes(proxy["encrypted_url"]), f"proxy:{proxy['id']}".encode())
    res = await _asyncio.wait_for(
        _asyncio.to_thread(_probe_pool_proxy_sync, url, include_ip=True),
        timeout=24,
    )
    with db.get_db() as conn:
        db.set_proxy_health(
            conn,
            proxy_id,
            ip=res.get("exit_ip") or "",
            country=res.get("country") or "",
            latency_ms=res.get("latency_ms") or 0,
            status="ok" if res.get("ok") else "error",
        )
        from app import resilience
        if res.get("ok"):
            resilience.record_success(conn, "proxy", proxy_id)
        else:
            resilience.record_failure(conn, "proxy", proxy_id, str(res.get("error") or "proxy_test failed"), domain="proxy_net")
        collisions = _collect_ip_collisions(conn)
    res["collisions"] = collisions
    return res


def _check_all_proxies_sync(hub, rows: list[dict]) -> list[dict]:
    from concurrent.futures import ThreadPoolExecutor

    def _one(row: dict) -> dict:
        pid = row["id"]
        url = hub.secrets.decrypt(bytes(row["encrypted_url"]), f"proxy:{pid}".encode())
        res = _probe_pool_proxy_sync(url, include_ip=False)
        return {"id": pid, "label": row["label"], "assigned_account_id": row.get("assigned_account_id") or "", **res}

    if not rows:
        return []
    with ThreadPoolExecutor(max_workers=min(10, len(rows))) as ex:
        return list(ex.map(_one, rows))


@router.post("/api/proxies/check-all")
async def proxies_check_all() -> dict:
    """Verify strict TLS to https://muse.ai across every proxy in the pool in parallel."""
    import asyncio as _asyncio

    assert _hub_getter is not None
    hub = _hub_getter()
    with db.get_db() as conn:
        rows = conn.execute("SELECT id, label, region, encrypted_url, assigned_account_id, last_ip, last_country FROM proxy_pool").fetchall()
        items = [dict(r) for r in rows]
    results = await _asyncio.to_thread(_check_all_proxies_sync, hub, items)
    by_id = {x["id"]: x for x in items}
    ok_count = 0
    with db.get_db() as conn:
        from app import resilience
        for r in results:
            if r["ok"]:
                ok_count += 1
                resilience.record_success(conn, "proxy", r["id"])
            else:
                resilience.record_failure(conn, "proxy", r["id"], str(r.get("error") or "tls check failed"), domain="proxy_net")
            old = by_id.get(r["id"], {})
            db.set_proxy_health(
                conn,
                r["id"],
                ip=old.get("last_ip") or "",
                country=old.get("last_country") or "",
                latency_ms=r.get("latency_ms") or 0,
                status="ok" if r["ok"] else "error",
            )
    return {"ok": True, "checked": len(results), "ok_count": ok_count, "failed_count": len(results) - ok_count, "results": results}


@router.post("/api/proxies/prune-dead")
async def proxies_prune_dead(payload: dict | None = None) -> dict:
    """Delete pool proxies that failed muse.ai TLS verification (skips assigned proxies unless cleared)."""
    check_first = bool((payload or {}).get("check_first", True))
    if check_first:
        await proxies_check_all()
    removed_ids: list[str] = []
    skipped_assigned: list[str] = []
    with db.get_db() as conn:
        dead = conn.execute("SELECT id, label, assigned_account_id FROM proxy_pool WHERE last_status = 'error'").fetchall()
        for row in dead:
            if row["assigned_account_id"]:
                skipped_assigned.append(str(row["id"]))
                continue
            if db.delete_proxy(conn, row["id"]):
                removed_ids.append(str(row["id"]))
        kept = conn.execute("SELECT COUNT(*) FROM proxy_pool").fetchone()[0]
    return {"ok": True, "removed": len(removed_ids), "removed_ids": removed_ids, "skipped_assigned": skipped_assigned, "kept": int(kept)}


@router.delete("/api/proxies/{proxy_id}")
def proxies_delete(proxy_id: str) -> dict:
    with db.get_db() as conn:
        if not db.delete_proxy(conn, proxy_id):
            raise HTTPException(status_code=404, detail="Proxy tidak ditemukan")
    return {"ok": True}


@router.post("/api/accounts/{account_id}/assign-proxy")
async def assign_proxy(account_id: str, payload: dict | None = None) -> dict:
    """Assign a pool proxy (specific id or first free) to one account and reset active tunnel."""
    from app.proxy_utils import normalize_proxy_url
    assert _hub_getter is not None
    hub = _hub_getter()
    wanted = (payload or {}).get("proxy_id", "")
    with db.get_db() as conn:
        if not db.get_account(conn, account_id):
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
        proxy = db.get_proxy(conn, wanted) if wanted else db.free_proxy(conn)
        if not proxy:
            raise HTTPException(status_code=409, detail="Tidak ada proxy bebas di pool")
        raw_url = hub.secrets.decrypt(bytes(proxy["encrypted_url"]), f"proxy:{proxy['id']}".encode())
        norm_url = normalize_proxy_url(raw_url)
        enc_acct = hub.secrets.encrypt(norm_url, f"acct-proxy:{account_id}".encode("utf-8"))
        db.assign_proxy(conn, proxy["id"], account_id, norm_url, encrypted_proxy=enc_acct)
    await hub.drop_client(account_id)
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True, "proxy_id": proxy["id"], "label": proxy["label"],
            "region": proxy["region"]}


# --- Native Multi-WireGuard sing-box Bridge (no Docker) ---------------------


class WireGuardIn(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    region: str = Field(default="US", max_length=16)
    conf: str = Field(min_length=20, max_length=16_000)


@router.get("/api/wireguard")
def wireguard_list() -> dict:
    with db.get_db() as conn:
        tunnels = db.list_wg_tunnels(conn)
    status = _wg_getter().status(len(tunnels)) if _wg_getter else {"binary_found": False, "running": False}
    return {"tunnels": tunnels, "bridge": status}


@router.post("/api/wireguard/import")
def wireguard_import(payload: WireGuardIn) -> dict:
    """Import a WireGuard .conf, allocate a local SOCKS5 port, register in proxy_pool, and reload sing-box."""
    import json as _json
    import uuid as _uuid

    from app.wireguard_bridge import parse_wireguard_conf
    assert _hub_getter is not None
    try:
        parsed = parse_wireguard_conf(payload.conf)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    hub = _hub_getter()
    tid = "wg-" + _uuid.uuid4().hex[:8]
    pid = "proxy-" + _uuid.uuid4().hex[:10]
    endpoint = f"{parsed['server']}:{parsed['server_port']}"
    enc_conf = hub.secrets.encrypt(_json.dumps(parsed), f"wg:{tid}".encode("utf-8"))
    with db.get_db() as conn:
        port = db.next_free_wg_port(conn)
        socks_url = f"socks5h://127.0.0.1:{port}"
        enc_proxy = hub.secrets.encrypt(socks_url, f"proxy:{pid}".encode("utf-8"))
        db.add_proxy(conn, pid, f"WG: {payload.label.strip()}", payload.region.strip() or "US", enc_proxy)
        db.add_wg_tunnel(conn, tid, payload.label.strip(), payload.region.strip() or "US", port, pid, endpoint, enc_conf)
    bridge_res = reload_wg_from_db()
    return {
        "ok": True,
        "id": tid,
        "proxy_id": pid,
        "local_port": port,
        "socks_url": f"socks5h://127.0.0.1:{port}",
        "bridge": bridge_res,
    }


@router.post("/api/wireguard/reload")
def wireguard_reload() -> dict:
    return reload_wg_from_db()


@router.delete("/api/wireguard/{tunnel_id}")
def wireguard_delete(tunnel_id: str) -> dict:
    with db.get_db() as conn:
        deleted = db.delete_wg_tunnel(conn, tunnel_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Tunnel WireGuard tidak ditemukan")
        if deleted.get("proxy_id"):
            db.delete_proxy(conn, deleted["proxy_id"])
    bridge_res = reload_wg_from_db()
    return {"ok": True, "bridge": bridge_res}


# --- v8.8 Resilience (3-state Circuit Breaker, Proxy Auto-Failover) & Best-Quota Handoff ---


class BreakerResetIn(BaseModel):
    scope: str = Field(default="", max_length=16)
    target_id: str = Field(default="", max_length=64)


class HandoffIn(BaseModel):
    target_account_id: str = Field(min_length=1, max_length=64)
    instruction: str = Field(default="", max_length=2000)
    summary_override: str = Field(default="", max_length=4000)
    send_now: bool = True


@router.get("/api/resilience/status")
def resilience_status() -> dict:
    from app import resilience

    hub = _hub_getter() if _hub_getter else None
    cached_vms: dict[str, str] = {}
    with db.get_db() as conn:
        acct_b = resilience.list_breakers(conn, scope="account")
        proxy_b = resilience.list_breakers(conn, scope="proxy")
        standby = resilience.pick_best_standby_proxy(conn)
        if hub:
            for a in db.list_accounts(conn):
                info = hub.get_cached_session_info(a["id"])
                if info and info.get("vm_id"):
                    cached_vms[a["id"]] = str(info["vm_id"])
    return {
        "account_breakers": acct_b,
        "proxy_breakers": proxy_b,
        "warm_tunnels": len(hub._clients) if hub else 0,
        "max_open_tunnels": getattr(hub, "max_open_tunnels", 10) if hub else 10,
        "session_cache_count": len(getattr(hub, "_session_cache", {})) if hub else 0,
        "cached_vms": cached_vms,
        "standby_proxy": standby,
    }


@router.post("/api/resilience/breakers/reset")
def reset_breaker_route(payload: BreakerResetIn) -> dict:
    from app import resilience

    with db.get_db() as conn:
        resilience.ensure_schema(conn)
        if payload.scope and payload.target_id:
            resilience.record_success(conn, payload.scope, payload.target_id)
        else:
            conn.execute("DELETE FROM circuit_breakers")
    bus.publish("accounts.changed", {})
    return {"ok": True}


@router.post("/api/accounts/{account_id}/proxy/auto-failover")
async def account_proxy_auto_failover(account_id: str, verify_live: bool = False) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().auto_failover_proxy(account_id, verify_live=verify_live, mark_old_dead=verify_live)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan") from exc
    if res.get("ok"):
        log_event("proxy.auto_failover", account_id=account_id, status=res.get("new_proxy_label", "ok"))
    return res


@router.get("/api/accounts/{account_id}/handoff-candidates")
def handoff_candidates(account_id: str, room_id: str = "") -> dict:
    from app import resilience

    with db.get_db() as conn:
        if not db.get_account(conn, account_id):
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan")
        candidates = resilience.rank_handoff_candidates(conn, account_id)
        summary = ""
        if room_id and db.get_room(conn, room_id):
            msgs = db.list_messages(conn, room_id, limit=30)
            summary = resilience.build_handoff_summary(msgs)
    return {"candidates": candidates, "best": candidates[0] if candidates else None, "summary_preview": summary}


@router.post("/api/rooms/{room_id}/handoff")
def handoff_room(room_id: str, payload: HandoffIn) -> dict:
    from app import resilience

    assert _hub_getter is not None
    with db.get_db() as conn:
        room = db.get_room(conn, room_id)
        if not room:
            raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
        target = db.get_account(conn, payload.target_account_id)
        if not target:
            raise HTTPException(status_code=404, detail="Akun tujuan tidak ditemukan.")
        source_name = room["members"][0]["name"] if room.get("members") else room["name"]
        summary = payload.summary_override.strip()
        if not summary:
            msgs = db.list_messages(conn, room_id, limit=30)
            summary = resilience.build_handoff_summary(msgs)
        target_room = db.find_direct_room(conn, target["id"])
        if not target_room:
            rid = db.create_room(conn, target["name"], "direct", [target["id"]], auto_mode="none")
            target_room = db.get_room(conn, rid)
    prompt = resilience.build_handoff_prompt(source_name, summary, payload.instruction)
    msg_id = None
    if payload.send_now and target_room:
        try:
            msg = _hub_getter().submit_user_message(target_room["id"], prompt)
            msg_id = msg["id"]
        except QueueFullError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
    log_event("room.handoff", room_id=room_id, account_id=target["id"], status="ok")
    bus.publish("rooms.changed", {"room_id": target_room["id"]})
    return {
        "ok": True,
        "target_room_id": target_room["id"],
        "target_account_id": target["id"],
        "target_name": target["name"],
        "message_id": msg_id,
    }


# --- v9.0 SQLite Database Health, Online Backup & Safe Maintenance ---


@router.get("/api/admin/db/health")
def admin_db_health() -> dict:
    from app import db_maintenance

    with db.get_db() as conn:
        return db_maintenance.verify_database(conn, db.DB_FILE)


@router.post("/api/admin/db/backup")
def admin_db_backup() -> dict:
    from app import db_maintenance

    try:
        res = db_maintenance.create_online_backup(db.DB_FILE, label="manual", keep=10)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Backup DB gagal: {exc}") from exc
    log_event("db.backup", status="ok")
    return res


@router.post("/api/admin/db/maintain")
def admin_db_maintain() -> dict:
    from app import db_maintenance

    with db.get_db() as conn:
        res = db_maintenance.run_maintenance(conn)
    log_event("db.maintain", status="ok")
    return {"ok": True, **res}

@router.get("/api/update/check")
def update_check() -> dict:
    """Cek rilis GitHub terbaru tanpa token; gagal jaringan = jujur unknown."""
    import json as _json
    import urllib.request as _u
    try:
        req = _u.Request("https://api.github.com/repos/DavidTimoteus/Majelis-Muse/releases/latest",
                         headers={"Accept": "application/vnd.github+json", "User-Agent": "MajelisMuse"})
        with _u.urlopen(req, timeout=8) as r:  # noqa: S310 URL https tetap
            d = _json.load(r)
        return {"latest": d.get("tag_name", ""), "url": d.get("html_url", ""), "rollback": "git checkout v6.10.0"}
    except Exception as e:
        return {"latest": "", "error": type(e).__name__, "rollback": "git checkout v6.10.0"}

# --- v9.2 Muse-Deck Inspired: Fail-Closed Leak Test, VLESS/VMess, Sleep On/Off, Restore & Updates ---


class AccountEnabledIn(BaseModel):
    enabled: bool = True


class LeakTestIn(BaseModel):
    account_id: str = Field(default="", max_length=64)
    proxy_url: str = Field(default="", max_length=400)


class XrayUriIn(BaseModel):
    label: str = Field(default="", max_length=80)
    region: str = Field(default="US", max_length=16)
    uri: str = Field(min_length=12, max_length=8000)


class DbRestoreIn(BaseModel):
    file: str = Field(min_length=8, max_length=120)


@router.post("/api/accounts/{account_id}/enabled")
async def set_account_enabled_route(account_id: str, payload: AccountEnabledIn) -> dict:
    """Toggle awake (On) vs sleeping RAM-saver (Off) while preserving cookies & roles."""
    with db.get_db() as conn:
        ok = db.set_account_enabled(conn, account_id, payload.enabled)
    if not ok:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    if not payload.enabled and _hub_getter is not None:
        hub = _hub_getter()
        await hub.drop_client(account_id)
        hub.invalidate_session_cache(account_id)
    log_event("account.sleep_toggle", account_id=account_id, status="awake" if payload.enabled else "sleep")
    bus.publish("accounts.changed", {"account_id": account_id})
    return {"ok": True, "account_id": account_id, "enabled": payload.enabled}


@router.post("/api/network/leak-test")
async def network_leak_test(payload: LeakTestIn) -> dict:
    """Fail-closed leak test comparing host direct IP vs account/custom proxy IP + Muse TLS."""
    import asyncio as _asyncio
    from app.proxy_utils import run_leak_test

    proxy_url = payload.proxy_url.strip()
    if not proxy_url and payload.account_id and _hub_getter is not None:
        with db.get_db() as conn:
            acct = db.get_account(conn, payload.account_id)
        if not acct:
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
        proxy_url = _hub_getter().resolve_proxy(acct)
    return await _asyncio.wait_for(_asyncio.to_thread(run_leak_test, proxy_url, timeout=10.0), timeout=28.0)


@router.post("/api/network/xray-import")
def xray_uri_import(payload: XrayUriIn) -> dict:
    """Import a vless:// or vmess:// link into sing-box bridge + encrypted proxy_pool."""
    import json as _json
    import uuid as _uuid

    from app.wireguard_bridge import parse_proxy_uri

    assert _hub_getter is not None
    try:
        parsed = parse_proxy_uri(payload.uri)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    hub = _hub_getter()
    kind = parsed["kind"].upper()
    label = (payload.label.strip() or parsed.get("label") or f"{kind}-{parsed['server']}")[:80]
    tid = f"{parsed['kind']}-" + _uuid.uuid4().hex[:8]
    pid = "proxy-" + _uuid.uuid4().hex[:10]
    endpoint = f"{parsed['server']}:{parsed['server_port']}"
    enc_conf = hub.secrets.encrypt(_json.dumps(parsed), f"wg:{tid}".encode("utf-8"))
    with db.get_db() as conn:
        port = db.next_free_wg_port(conn)
        socks_url = f"socks5h://127.0.0.1:{port}"
        enc_proxy = hub.secrets.encrypt(socks_url, f"proxy:{pid}".encode("utf-8"))
        db.add_proxy(conn, pid, f"{kind}: {label}", payload.region.strip() or "US", enc_proxy)
        db.add_wg_tunnel(conn, tid, label, payload.region.strip() or "US", port, pid, endpoint, enc_conf)
    bridge_res = reload_wg_from_db()
    return {
        "ok": True,
        "id": tid,
        "kind": parsed["kind"],
        "proxy_id": pid,
        "local_port": port,
        "socks_url": f"socks5h://127.0.0.1:{port}",
        "bridge": bridge_res,
    }


import threading as _threading
from fastapi import File as _File, Form as _Form, UploadFile as _UploadFile

_MAINT_LOCK = _threading.Lock()


class EncryptedExportIn(BaseModel):
    passphrase: str = Field(min_length=8, max_length=256)


async def _reset_hub_after_restore() -> None:
    if _hub_getter is None:
        return
    hub = _hub_getter()
    for aid in list(hub._clients.keys()):
        await hub.drop_client(aid)
    hub._session_cache.clear()
    hub.secrets._key = None


@router.post("/api/admin/db/restore")
async def admin_db_restore(payload: DbRestoreIn) -> dict:
    from app import db_maintenance

    with _MAINT_LOCK:
        try:
            res = db_maintenance.restore_online_backup(db.DB_FILE, payload.file)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Restore gagal: {exc}") from exc
    await _reset_hub_after_restore()
    log_event("db.restore", status="ok")
    bus.publish("accounts.changed", {})
    bus.publish("rooms.changed", {})
    return res


@router.post("/api/admin/db/export-encrypted")
def admin_db_export_encrypted(payload: EncryptedExportIn) -> Response:
    from app import db_maintenance

    key_path = db.DB_FILE.parent / "secret.key"
    try:
        blob = db_maintenance.export_encrypted_bundle(db.DB_FILE, key_path, payload.passphrase)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Ekspor terenkripsi gagal: {exc}") from exc
    log_event("db.export_encrypted", status="ok")
    return Response(
        content=blob,
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="majelis-backup.mjbak"', "Cache-Control": "no-store"},
    )


@router.post("/api/admin/db/import-encrypted")
async def admin_db_import_encrypted(
    file: _UploadFile = _File(...),
    passphrase: str = _Form(...),
) -> dict:
    from app import db_maintenance

    raw = await file.read(50 * 1024 * 1024 + 1)
    if not raw or len(raw) > 50 * 1024 * 1024:
        raise HTTPException(status_code=422, detail="File backup harus 1 byte – 50 MB.")
    key_path = db.DB_FILE.parent / "secret.key"
    with _MAINT_LOCK:
        try:
            res = db_maintenance.import_encrypted_bundle(raw, passphrase, db.DB_FILE, key_path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Impor backup gagal: {exc}") from exc
    invalidate_lock_cache()
    await _reset_hub_after_restore()
    log_event("db.import_encrypted", status="ok")
    bus.publish("accounts.changed", {})
    bus.publish("rooms.changed", {})
    return res


@router.post("/api/wireguard/install-engine")
async def wireguard_install_engine() -> dict:
    import asyncio as _asyncio
    from pathlib import Path as _Path
    from app.wireguard_bridge import install_singbox_binary

    root = _Path(__file__).resolve().parent.parent
    try:
        res = await _asyncio.wait_for(_asyncio.to_thread(install_singbox_binary, root), timeout=120.0)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Gagal memasang sing-box: {str(exc)[:220]}") from exc
    if res.get("ok"):
        reload_wg_from_db()
    return res


def _version_tuple(raw: str) -> tuple[int, ...]:
    import re as _re
    nums = [int(x) for x in _re.findall(r"\d+", raw or "")]
    return tuple(nums[:3]) if nums else (0,)


def _gh_get_json(url: str) -> dict:
    import json as _json
    import urllib.request

    req = urllib.request.Request(
        url, headers={"User-Agent": "Majelis-Muse-Studio", "Accept": "application/vnd.github+json"}
    )
    with urllib.request.urlopen(req, timeout=8.0) as resp:
        return _json.loads(resp.read().decode("utf-8"))


def _fetch_github_latest(current: str) -> dict:
    try:
        rel = _gh_get_json("https://api.github.com/repos/DavidTimoteus/Majelis-Muse/releases/latest")
        tag = str(rel.get("tag_name") or "").lstrip("v")
        return {
            "ok": True, "source": "release", "current_version": current,
            "latest_version": tag or current,
            "update_available": _version_tuple(tag) > _version_tuple(current),
            "url": str(rel.get("html_url") or "https://github.com/DavidTimoteus/Majelis-Muse/releases"),
            "published_at": str(rel.get("published_at") or ""),
        }
    except Exception:
        cm = _gh_get_json("https://api.github.com/repos/DavidTimoteus/Majelis-Muse/commits/main")
        msg = str((cm.get("commit") or {}).get("message") or "").splitlines()[0][:120]
        return {
            "ok": True, "source": "commit", "current_version": current,
            "latest_version": str(cm.get("sha") or "")[:7], "latest_message": msg,
            "update_available": False,
            "url": str(cm.get("html_url") or "https://github.com/DavidTimoteus/Majelis-Muse"),
            "published_at": str(((cm.get("commit") or {}).get("committer") or {}).get("date") or ""),
        }


@router.get("/api/admin/updates/check")
async def check_github_updates() -> dict:
    """Check public GitHub Releases/commits for DavidTimoteus/Majelis-Muse (zero token required)."""
    import asyncio as _asyncio

    current = "10.2.3"
    try:
        return await _asyncio.wait_for(_asyncio.to_thread(_fetch_github_latest, current), timeout=12.0)
    except Exception as exc:
        return {"ok": False, "current_version": current, "update_available": False, "detail": f"Tidak bisa mengecek GitHub: {str(exc)[:140]}"}
