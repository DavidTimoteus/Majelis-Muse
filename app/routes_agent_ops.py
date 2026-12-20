"""Agent Ops routes (v9.5.0): sidechat delete/rename, per-agent watchdog, dual-layer scheduler,
enhanced Kontrol Muse (VM files/memory/subagents/activity) & Izin/Alat (sentinel/skills/goals/connectors)."""

from __future__ import annotations

import re
from typing import Callable, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import db
from app.events import bus
from app.proxy_utils import sanitize_error_text
from app.scheduler import ScheduleError, compute_next_run

router = APIRouter()
_hub_getter: Callable | None = None
_keepalive_getter: Callable | None = None

_DELETABLE_VM_RE = re.compile(r"^(?:memory/[A-Za-z0-9._-]+\.md|skills/[a-z0-9][a-z0-9_-]{0,47}/SKILL\.md)$")


def bind_ops_hub(hub_getter: Callable, keepalive_getter: Callable | None = None) -> APIRouter:
    global _hub_getter, _keepalive_getter
    _hub_getter = hub_getter
    _keepalive_getter = keepalive_getter
    return router


def _ka():
    return _keepalive_getter() if _keepalive_getter is not None else None


def _err_502(label: str, exc: Exception) -> HTTPException:
    return HTTPException(status_code=502, detail=f"{label}: {sanitize_error_text(str(exc))[:220]}")


# ---------------------------------------------------------------------------
# Sidechat Delete & Rename
# ---------------------------------------------------------------------------


class SessionRenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=80)


@router.delete("/api/rooms/{room_id}/sessions/{session_id}")
async def delete_room_session(room_id: str, session_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return await _hub_getter().delete_direct_session(room_id, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from exc
    except Exception as exc:
        raise _err_502("Gagal menghapus side chat", exc) from exc


@router.patch("/api/rooms/{room_id}/sessions/{session_id}")
async def rename_room_session(room_id: str, session_id: str, payload: SessionRenameIn) -> dict:
    assert _hub_getter is not None
    try:
        return await _hub_getter().rename_direct_session(room_id, session_id, payload.title)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise _err_502("Gagal mengganti judul side chat", exc) from exc


# ---------------------------------------------------------------------------
# Matrix Bulk Quota Sync (runs on dedicated system_session_id)
# ---------------------------------------------------------------------------


@router.post("/api/accounts/{account_id}/usage/sync")
async def sync_single_account_usage(account_id: str) -> dict:
    assert _hub_getter is not None
    res = await _hub_getter().sync_quota_via_agent(account_id)
    if not res.get("ok"):
        raise HTTPException(status_code=502, detail=res.get("detail") or "Gagal sinkron kuota akun.")
    return res


@router.post("/api/accounts/sync-avatars")
async def sync_all_avatars_route() -> dict:
    """Pull native Muse avatars and interactive MP4 clips for every awake account (0 tokens)."""
    assert _hub_getter is not None
    synced = await _hub_getter().sync_all_avatars()
    return {"ok": True, "synced": synced}


# ---------------------------------------------------------------------------
# Per-Agent Watchdog Diagnostics & Recovery
# ---------------------------------------------------------------------------


@router.get("/api/accounts/{account_id}/watchdog")
def get_account_watchdog(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **_hub_getter().get_account_watchdog_status(account_id, keepalive=_ka())}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None


@router.post("/api/accounts/{account_id}/watchdog/check")
async def check_account_watchdog_route(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().check_account_watchdog(account_id, keepalive=_ka()))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Cek watchdog gagal", exc) from exc


@router.post("/api/accounts/{account_id}/watchdog/reset")
def reset_account_watchdog_route(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **_hub_getter().reset_account_watchdog(account_id)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None


@router.post("/api/accounts/{account_id}/watchdog/reconnect")
async def reconnect_account_tunnel_route(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return await _hub_getter().reconnect_account_tunnel(account_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Reconnect tunnel gagal", exc) from exc


# ---------------------------------------------------------------------------
# Per-Agent Dual-Layer Scheduler (Native VM Tasks + Local Majelis Schedules)
# ---------------------------------------------------------------------------


@router.get("/api/accounts/{account_id}/vm-tasks")
async def list_account_vm_tasks(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().list_vm_tasks(account_id))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal membaca scheduler VM", exc) from exc


@router.post("/api/accounts/{account_id}/vm-tasks/{job_id}/{action}")
async def act_account_vm_task(
    account_id: str, job_id: str, action: Literal["run", "pause", "resume", "delete"]
) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().act_vm_task(account_id, job_id, action)
        return {"ok": True, "action": action, "job_id": job_id, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502(f"Gagal {action} job VM", exc) from exc


class AgentScheduleIn(BaseModel):
    room_id: str = Field(default="", max_length=64)
    name: str = Field(default="", max_length=80)
    prompt: str = Field(min_length=1, max_length=4000)
    schedule_type: Literal["daily", "weekdays", "weekly", "interval"] = "daily"
    time_hm: str = Field(default="09:00", max_length=8)
    interval_minutes: int = Field(default=60, ge=1, le=1440)
    weekdays: str = Field(default="1,2,3,4,5", max_length=32)
    isolated: bool = True


class ScheduleToggleIn(BaseModel):
    enabled: bool


@router.get("/api/accounts/{account_id}/schedules")
def list_account_schedules_route(account_id: str) -> dict:
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
        if not acct:
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
        schedules = db.list_schedules_for_account(conn, account_id)
        direct = db.find_direct_room(conn, account_id)
        rooms = [
            {"id": r["id"], "name": r["name"], "kind": r["kind"]}
            for r in db.list_rooms(conn)
            if any(m["id"] == account_id for m in (r.get("members") or []))
        ]
    return {"ok": True, "schedules": schedules, "direct_room_id": direct["id"] if direct else "", "rooms": rooms}


@router.post("/api/accounts/{account_id}/schedules")
def create_account_schedule_route(account_id: str, payload: AgentScheduleIn) -> dict:
    fields = payload.model_dump()
    try:
        fields["next_run_at"] = compute_next_run(fields)
    except ScheduleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
        if not acct:
            raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
        rid = fields.get("room_id") or ""
        if not rid:
            direct = db.find_direct_room(conn, account_id)
            rid = direct["id"] if direct else db.create_room(conn, acct["name"], "direct", [account_id], auto_mode="none")
        fields["room_id"] = rid
        sid = db.create_schedule(conn, fields)
    bus.publish("schedules.changed", {"room_id": rid})
    return {"ok": True, "id": sid, "room_id": rid, "next_run_at": fields["next_run_at"], "isolated": bool(fields["isolated"])}


@router.patch("/api/schedules/{schedule_id}/toggle")
def toggle_schedule_route(schedule_id: int, payload: ScheduleToggleIn) -> dict:
    with db.get_db() as conn:
        item = db.get_schedule(conn, schedule_id)
        if not item:
            raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan.")
        nxt = compute_next_run(item) if payload.enabled else None
        db.toggle_schedule(conn, schedule_id, payload.enabled, next_run_at=nxt)
    bus.publish("schedules.changed", {"room_id": item["room_id"]})
    return {"ok": True, "id": schedule_id, "enabled": payload.enabled, "next_run_at": nxt}


# ---------------------------------------------------------------------------
# Kontrol Muse Extensions (VM Files, Memory Studio, Activity, Subagents)
# ---------------------------------------------------------------------------


@router.get("/api/accounts/{account_id}/vm-files")
async def list_account_vm_files(account_id: str, path: str = "memory") -> dict:
    assert _hub_getter is not None
    clean = (path or "").strip().strip("/").replace("\\", "/")
    if clean not in ("", "memory", "skills"):
        raise HTTPException(status_code=422, detail="Folder harus '', 'memory', atau 'skills'.")
    try:
        entries = await _hub_getter().list_vm_files(account_id, clean)
        return {"ok": True, "path": clean, "entries": entries}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal membaca daftar file VM", exc) from exc


@router.delete("/api/accounts/{account_id}/vm-file")
async def delete_account_vm_file(account_id: str, path: str) -> dict:
    assert _hub_getter is not None
    clean = (path or "").strip().lstrip("/").replace("\\", "/")
    if not _DELETABLE_VM_RE.match(clean) or ".." in clean:
        raise HTTPException(status_code=422, detail="Hanya file memory/*.md atau skills/*/SKILL.md yang boleh dihapus.")
    try:
        res = await _hub_getter().delete_vm_file(account_id, clean)
        return {"ok": True, "path": clean, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal menghapus file VM", exc) from exc


class MemorySearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=300)
    limit: int = Field(default=12, ge=1, le=50)


@router.post("/api/accounts/{account_id}/memory/search")
async def search_account_memory(account_id: str, payload: MemorySearchIn) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().search_memory(account_id, payload.query, limit=payload.limit))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal mencari memory VM", exc) from exc


@router.post("/api/accounts/{account_id}/memory/consolidate")
async def consolidate_account_memory(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, "result": await _hub_getter().consolidate_memory(account_id)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal konsolidasi memory VM", exc) from exc


@router.post("/api/accounts/{account_id}/memory/reindex")
async def reindex_account_memory(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, "result": await _hub_getter().reindex_memory(account_id)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal reindex memory VM", exc) from exc


@router.get("/api/accounts/{account_id}/vm-activity")
async def get_account_vm_activity(account_id: str, limit: int = 25) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().get_vm_activity(account_id, limit=min(max(limit, 1), 100)))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal membaca aktivitas VM", exc) from exc


@router.get("/api/accounts/{account_id}/subagents")
async def get_account_subagents(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().get_subagents_state(account_id))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal membaca subagents VM", exc) from exc


# ---------------------------------------------------------------------------
# Izin & Alat Extensions (Permissions Revoke/Reset, Connectors, Skills, Goals)
# ---------------------------------------------------------------------------


class PermissionRevokeIn(BaseModel):
    rule_id: str = Field(default="", max_length=160)
    host: str = Field(default="", max_length=200)
    scope: str = Field(default="", max_length=80)


@router.post("/api/accounts/{account_id}/permissions/revoke")
async def revoke_account_permission(account_id: str, payload: PermissionRevokeIn) -> dict:
    assert _hub_getter is not None
    body = {k: v for k, v in payload.model_dump().items() if v}
    try:
        return {"ok": True, "result": await _hub_getter().revoke_permission(account_id, body)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal mencabut izin Sentinel", exc) from exc


@router.post("/api/accounts/{account_id}/permissions/reset")
async def reset_account_permissions(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, "result": await _hub_getter().reset_permissions(account_id)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal reset izin Sentinel", exc) from exc


@router.post("/api/accounts/{account_id}/connectors/{connector_id}/reconnect")
async def reconnect_account_connector(account_id: str, connector_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, "result": await _hub_getter().connector_reconnect(account_id, connector_id)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal reconnect connector", exc) from exc


@router.get("/api/accounts/{account_id}/connectors/{connector_id}/accounts")
async def get_connector_accounts_route(account_id: str, connector_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().connector_accounts(account_id, connector_id))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal membaca akun connector", exc) from exc


class SkillToggleIn(BaseModel):
    skill_id: str = Field(min_length=1, max_length=120)
    disabled: bool


@router.get("/api/accounts/{account_id}/vm-skills")
async def list_account_vm_skills(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().list_vm_skills(account_id))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal membaca skills VM", exc) from exc


@router.post("/api/accounts/{account_id}/vm-skills/toggle")
async def toggle_account_vm_skill(account_id: str, payload: SkillToggleIn) -> dict:
    assert _hub_getter is not None
    try:
        res = await _hub_getter().set_vm_skill_disabled(account_id, payload.skill_id, payload.disabled)
        return {"ok": True, "skill_id": payload.skill_id, "disabled": payload.disabled, "result": res}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal mengubah status skill VM", exc) from exc


@router.get("/api/accounts/{account_id}/vm-goals")
async def list_account_vm_goals(account_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, **(await _hub_getter().list_vm_goals(account_id))}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal membaca goals VM", exc) from exc


@router.delete("/api/accounts/{account_id}/vm-goals/{goal_id}")
async def delete_account_vm_goal(account_id: str, goal_id: str) -> dict:
    assert _hub_getter is not None
    try:
        return {"ok": True, "goal_id": goal_id, "result": await _hub_getter().delete_vm_goal(account_id, goal_id)}
    except KeyError:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.") from None
    except Exception as exc:
        raise _err_502("Gagal menghapus goal VM", exc) from exc
