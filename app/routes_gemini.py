"""FastAPI routes for multi-key Gemini API connectors, usage readability & VM vault sync (v10.2.0)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Callable, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import db, gemini_client, gemini_db
from app.events import bus
from app.proxy_utils import is_masked_proxy, normalize_proxy_url

router = APIRouter(tags=["gemini-connectors"])
_hub_getter: Callable | None = None


def bind_gemini_router(getter: Callable) -> APIRouter:
    global _hub_getter
    _hub_getter = getter
    return router


def _hub():
    assert _hub_getter is not None
    return _hub_getter()


class GeminiConnectorIn(BaseModel):
    id: str | None = None
    label: str = Field(min_length=1, max_length=48)
    project_label: str = Field(default="default", max_length=64)
    tier: Literal["free", "tier1", "tier2"] = "free"
    default_model: str = Field(default="gemini-2.5-flash", max_length=80)
    api_key: str | None = Field(default=None, max_length=256)
    proxy_url: str = Field(default="", max_length=300)
    rpm_limit: int | None = Field(default=None, ge=1, le=50_000)
    tpm_limit: int | None = Field(default=None, ge=1_000, le=50_000_000)
    rpd_limit: int | None = Field(default=None, ge=1, le=5_000_000)
    agent_duty: Literal["advisor_reviewer", "advisor", "reviewer", "off"] | None = None
    as_agent: bool = True
    enabled: bool = True
    validate_now: bool = True


class JoinRoomIn(BaseModel):
    room_id: str = Field(min_length=1, max_length=64)


class BaselineIn(BaseModel):
    rpd_baseline: int = Field(ge=0, le=5_000_000)


class VaultSyncIn(BaseModel):
    target_account_id: str = Field(default="all", max_length=64)
    credential_name: str = Field(default="gemini.api_key", min_length=1, max_length=64)


def _resolve_key_and_proxy(hub, cid: str, payload: GeminiConnectorIn, existing: dict | None) -> tuple[str, bytes, str, str, bytes | None]:
    raw_key = (payload.api_key or "").strip()
    if raw_key:
        if len(raw_key) < 16 or any(ch.isspace() for ch in raw_key):
            raise HTTPException(status_code=422, detail="Format Gemini API key tidak valid.")
        enc_key = hub.secrets.encrypt(raw_key, f"gemini-key:{cid}".encode("utf-8"))
        hint = gemini_client.mask_api_key(raw_key)
    elif existing:
        raw_key = hub.secrets.decrypt(bytes(existing["encrypted_key"]), f"gemini-key:{cid}".encode("utf-8"))
        enc_key = bytes(existing["encrypted_key"])
        hint = str(existing.get("key_hint") or gemini_client.mask_api_key(raw_key))
    else:
        raise HTTPException(status_code=422, detail="API key wajib diisi saat menambah konektor baru.")

    px_in = (payload.proxy_url or "").strip()
    if is_masked_proxy(px_in) and existing and existing.get("encrypted_proxy"):
        enc_px = bytes(existing["encrypted_proxy"])
        raw_px = hub.secrets.decrypt(enc_px, f"gemini-proxy:{cid}".encode("utf-8"))
    elif px_in:
        try:
            raw_px = normalize_proxy_url(px_in)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        enc_px = hub.secrets.encrypt(raw_px, f"gemini-proxy:{cid}".encode("utf-8"))
    else:
        raw_px, enc_px = "", None
    return raw_key, enc_key, hint, raw_px, enc_px


def _sync_linked_account(
    conn,
    hub,
    cid: str,
    account_id: str,
    payload: GeminiConnectorIn,
    raw_key: str,
    raw_px: str,
    duty: str,
    effective_as_agent: bool,
) -> str:
    aid = account_id or f"gem-acct-{cid.removeprefix('gem-')}"
    ct_sec = hub.secrets.encrypt(raw_key, f"acct:{aid}".encode("utf-8"))
    enc_px = hub.secrets.encrypt(raw_px, f"acct-proxy:{aid}".encode("utf-8")) if raw_px else None
    unique_name = payload.label.strip()[:48]
    clash = conn.execute("SELECT id FROM accounts WHERE name = ? AND id != ?", (unique_name, aid)).fetchone()
    if clash:
        unique_name = f"{unique_name[:40]} ({cid[-4:]})"
    meta = gemini_client.gemini_duty_meta(duty)
    db.upsert_account(
        conn,
        account_id=aid,
        name=unique_name,
        kind="gemini",
        desk_role=meta["desk_role"],
        role_prompt=meta["role_prompt"],
        avatar_style="bot",
        vm_id=payload.default_model.strip()[:80],
        proxy_url=raw_px,
        encrypted_proxy=enc_px,
        ciphertext=ct_sec,
        hint=gemini_client.mask_api_key(raw_key),
        enabled=bool(payload.enabled and effective_as_agent),
        status="idle",
        agent_duty=duty,
    )
    conn.execute("UPDATE accounts SET agent_duty = ? WHERE id = ?", (duty, aid))
    if effective_as_agent and db.find_direct_room(conn, aid) is None:
        db.create_room(conn, unique_name, "direct", [aid], auto_mode="none", auto_mesh=False)
    return aid


@router.get("/api/gemini/connectors")
def get_gemini_connectors() -> dict:
    pt = gemini_client.pacific_day_window()
    with db.get_db() as conn:
        return gemini_db.compute_gemini_usage_dashboard(conn, pt)


@router.post("/api/gemini/connectors")
async def save_gemini_connector(payload: GeminiConnectorIn) -> dict:
    hub = _hub()
    with db.get_db() as conn:
        existing = gemini_db.get_connector(conn, payload.id, include_secret=True) if payload.id else None
    cid = existing["id"] if existing else f"gem-{uuid.uuid4().hex[:10]}"
    raw_key, enc_key, hint, raw_px, enc_px = _resolve_key_and_proxy(hub, cid, payload, existing)
    duty, effective_as_agent = gemini_db.normalize_agent_duty(payload.agent_duty, payload.as_agent)
    with db.get_db() as conn:
        aid = _sync_linked_account(
            conn, hub, cid, (existing or {}).get("account_id") or "", payload,
            raw_key, raw_px, duty, effective_as_agent,
        )
        gemini_db.upsert_connector(
            conn,
            connector_id=cid,
            account_id=aid,
            label=payload.label,
            project_label=payload.project_label,
            tier=payload.tier,
            default_model=payload.default_model,
            available_models=(existing or {}).get("available_models"),
            encrypted_key=enc_key,
            key_hint=hint,
            proxy_url=raw_px,
            encrypted_proxy=enc_px,
            rpm_limit=payload.rpm_limit,
            tpm_limit=payload.tpm_limit,
            rpd_limit=payload.rpd_limit,
            agent_duty=duty,
            as_agent=effective_as_agent,
            enabled=payload.enabled,
        )
    await hub.drop_client(aid)

    probe = None
    if payload.validate_now:
        probe = await asyncio.to_thread(gemini_client.list_gemini_models, raw_key, proxy_url=raw_px)
        err = probe.get("error") or {}
        with db.get_db() as conn:
            gemini_db.update_connector_health(
                conn, cid,
                status="online" if probe["ok"] else "error",
                latency_ms=int(probe.get("latency_ms") or 0),
                error="" if probe["ok"] else str(err.get("message") or ""),
                error_code=0 if probe["ok"] else int(err.get("code") or 0),
                error_kind="" if probe["ok"] else str(err.get("kind") or ""),
                available_models=probe.get("models") if probe["ok"] else None,
            )
            db.set_account_status(conn, aid, "online" if probe["ok"] else "error", error="" if probe["ok"] else str(err.get("message") or ""))
    bus.publish("accounts.changed", {"account_id": aid})
    bus.publish("rooms.changed", {})
    bus.publish("gemini.usage_changed", {"connector_id": cid})
    with db.get_db() as conn:
        pub = gemini_db.get_connector(conn, cid)
    return {"ok": True, "connector": pub, "probe": probe}


@router.post("/api/gemini/connectors/{connector_id}/test")
async def test_gemini_connector(connector_id: str) -> dict:
    hub = _hub()
    with db.get_db() as conn:
        row = gemini_db.get_connector(conn, connector_id, include_secret=True)
    if not row:
        raise HTTPException(status_code=404, detail="Konektor Gemini tidak ditemukan.")
    raw_key = hub.secrets.decrypt(bytes(row["encrypted_key"]), f"gemini-key:{connector_id}".encode("utf-8"))
    raw_px = hub.secrets.decrypt(bytes(row["encrypted_proxy"]), f"gemini-proxy:{connector_id}".encode("utf-8")) if row.get("encrypted_proxy") else ""
    probe = await asyncio.to_thread(gemini_client.list_gemini_models, raw_key, proxy_url=raw_px)
    err = probe.get("error") or {}
    with db.get_db() as conn:
        gemini_db.update_connector_health(
            conn, connector_id,
            status="online" if probe["ok"] else "error",
            latency_ms=int(probe.get("latency_ms") or 0),
            error="" if probe["ok"] else str(err.get("message") or ""),
            error_code=0 if probe["ok"] else int(err.get("code") or 0),
            error_kind="" if probe["ok"] else str(err.get("kind") or ""),
            available_models=probe.get("models") if probe["ok"] else None,
        )
        if row.get("account_id"):
            db.set_account_status(conn, row["account_id"], "online" if probe["ok"] else "error", error="" if probe["ok"] else str(err.get("message") or ""))
    bus.publish("gemini.usage_changed", {"connector_id": connector_id})
    bus.publish("accounts.changed", {"account_id": row.get("account_id") or ""})
    return {"ok": probe["ok"], "latency_ms": probe["latency_ms"], "models": probe["models"], "error": probe["error"]}


@router.post("/api/gemini/connectors/{connector_id}/baseline")
def set_gemini_baseline(connector_id: str, payload: BaselineIn) -> dict:
    pt = gemini_client.pacific_day_window()
    with db.get_db() as conn:
        if not gemini_db.set_connector_baseline(conn, connector_id, payload.rpd_baseline, pt["date_pt"]):
            raise HTTPException(status_code=404, detail="Konektor Gemini tidak ditemukan.")
    bus.publish("gemini.usage_changed", {"connector_id": connector_id})
    return {"ok": True, "rpd_baseline": payload.rpd_baseline, "date_pt": pt["date_pt"]}


@router.post("/api/gemini/connectors/{connector_id}/sync-vault")
async def sync_gemini_to_muse_vault(connector_id: str, payload: VaultSyncIn) -> dict:
    hub = _hub()
    with db.get_db() as conn:
        row = gemini_db.get_connector(conn, connector_id, include_secret=True)
        if not row:
            raise HTTPException(status_code=404, detail="Konektor Gemini tidak ditemukan.")
        all_muse = [a for a in db.list_accounts(conn) if a.get("enabled", 1) and a.get("kind", "muse") == "muse"]
    raw_key = hub.secrets.decrypt(bytes(row["encrypted_key"]), f"gemini-key:{connector_id}".encode("utf-8"))
    targets = all_muse if payload.target_account_id == "all" else [a for a in all_muse if a["id"] == payload.target_account_id]
    if not targets:
        raise HTTPException(status_code=404, detail="Tidak ada VM muse.ai aktif yang dipilih.")
    synced: list[str] = []
    errors: list[dict[str, str]] = []
    for acct in targets:
        try:
            await hub.register_credential(
                acct["id"],
                payload.credential_name.strip(),
                ["generativelanguage.googleapis.com"],
                raw_key,
                placement="custom_header",
                header_or_param="x-goog-api-key",
                key_name="x-goog-api-key",
            )
            synced.append(acct["name"])
        except Exception as exc:
            errors.append({"name": acct["name"], "error": str(exc)[:180]})
    return {"ok": len(synced) > 0, "synced": synced, "errors": errors}


@router.post("/api/gemini/connectors/{connector_id}/join-room")
def join_gemini_to_room(connector_id: str, payload: JoinRoomIn) -> dict:
    with db.get_db() as conn:
        row = gemini_db.get_connector(conn, connector_id)
        if not row:
            raise HTTPException(status_code=404, detail="Konektor Gemini tidak ditemukan.")
        room = db.get_room(conn, payload.room_id)
        if not room or room.get("kind") != "group":
            raise HTTPException(status_code=404, detail="Ruang diskusi grup tidak ditemukan.")
        aid = str(row.get("account_id") or "")
        if not aid:
            raise HTTPException(status_code=422, detail="Konektor belum memiliki kursi agen tertaut.")
        if row.get("agent_duty") == "off" or not row.get("as_agent"):
            meta = gemini_client.gemini_duty_meta("advisor_reviewer")
            conn.execute(
                "UPDATE gemini_connectors SET agent_duty='advisor_reviewer', as_agent=1, updated_at=? WHERE id=?",
                (db.now_iso(), connector_id),
            )
            conn.execute(
                "UPDATE accounts SET agent_duty='advisor_reviewer', desk_role=?, role_prompt=?, enabled=1, updated_at=? WHERE id=?",
                (meta["desk_role"], meta["role_prompt"], db.now_iso(), aid),
            )
        next_ord = int(
            conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM room_members WHERE room_id = ?", (payload.room_id,)).fetchone()[0]
        )
        conn.execute(
            "INSERT OR IGNORE INTO room_members (room_id, account_id, sort_order) VALUES (?, ?, ?)",
            (payload.room_id, aid, next_ord),
        )
        conn.execute("UPDATE rooms SET updated_at = ? WHERE id = ?", (db.now_iso(), payload.room_id))
        updated_room = db.get_room(conn, payload.room_id)
    bus.publish("accounts.changed", {"account_id": aid})
    bus.publish("rooms.changed", {"room_id": payload.room_id})
    bus.publish("gemini.usage_changed", {"connector_id": connector_id})
    return {"ok": True, "room": updated_room}


@router.delete("/api/gemini/connectors/{connector_id}")
async def delete_gemini_connector(connector_id: str) -> dict:
    hub = _hub()
    with db.get_db() as conn:
        removed = gemini_db.delete_connector(conn, connector_id)
        if not removed:
            raise HTTPException(status_code=404, detail="Konektor Gemini tidak ditemukan.")
        aid = str(removed.get("account_id") or "")
        if aid:
            db.delete_account(conn, aid)
    if aid:
        await hub.drop_client(aid)
    bus.publish("accounts.changed", {"account_id": aid})
    bus.publish("gemini.usage_changed", {"connector_id": connector_id})
    return {"ok": True, "id": connector_id}
