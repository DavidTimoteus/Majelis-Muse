"""FastAPI router for Muse Trusted Network (v10.1.0)."""

from __future__ import annotations

import asyncio
from typing import Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import db, muse_network

router = APIRouter(tags=["muse-network"])
_hub_getter: Callable | None = None


def bind_muse_network_router(getter: Callable) -> APIRouter:
    global _hub_getter
    _hub_getter = getter
    return router


def _hub():
    assert _hub_getter is not None
    return _hub_getter()


class PairIn(BaseModel):
    account_a_id: str = Field(min_length=1, max_length=64)
    account_b_id: str = Field(min_length=1, max_length=64)
    preset_id: str = Field(default="trusted", max_length=24)


class CreateInviteIn(BaseModel):
    preset_id: str = Field(default="restricted", max_length=24)
    label: str = Field(default="", max_length=64)


class AcceptExternalIn(BaseModel):
    invite_input: str = Field(min_length=6, max_length=2000)


class ShareSpaceIn(BaseModel):
    host_account_id: str = Field(min_length=1, max_length=64)
    slug: str = Field(min_length=1, max_length=120)
    room_id: str = Field(min_length=1, max_length=64)


@router.get("/api/muse-network/overview")
async def get_muse_network_overview() -> dict:
    hub = _hub()
    with db.get_db() as conn:
        accounts = [
            a for a in db.list_accounts(conn, include_secret=True)
            if a.get("enabled", 1) and a.get("kind", "muse") == "muse"
        ]
    sem = asyncio.Semaphore(4)

    async def _one(acct: dict) -> dict:
        async with sem:
            try:
                client = hub._get_client(acct)
                return await asyncio.wait_for(
                    muse_network.fetch_account_network_state(client, acct["id"], acct["name"]),
                    timeout=18.0,
                )
            except Exception as exc:
                return {
                    "account_id": acct["id"], "name": acct["name"], "muse_id": "",
                    "supported": False, "availability": "error", "features": {},
                    "peers": [], "invites": [], "inbox": [], "spaces": [], "shared_with_me": [],
                    "error": str(exc)[:200],
                }

    items = await asyncio.gather(*(_one(a) for a in accounts))
    return {"ok": True, "accounts": list(items)}


@router.get("/api/muse-network/accounts/{account_id}")
async def get_account_network_detail(account_id: str) -> dict:
    hub = _hub()
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    return await muse_network.fetch_account_network_state(
        hub._get_client(acct), acct["id"], acct["name"], include_details=True
    )


@router.post("/api/muse-network/pair")
async def pair_internal_accounts(payload: PairIn) -> dict:
    try:
        return await muse_network.auto_pair_internal_accounts(
            _hub(), payload.account_a_id, payload.account_b_id, preset_id=payload.preset_id
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:240]) from exc


@router.post("/api/muse-network/rooms/{room_id}/mesh")
async def mesh_room_now(room_id: str) -> dict:
    with db.get_db() as conn:
        room = db.get_room(conn, room_id)
    if not room:
        raise HTTPException(status_code=404, detail="Ruang tidak ditemukan.")
    return await muse_network.auto_mesh_room(_hub(), room_id)


@router.post("/api/muse-network/accounts/{account_id}/invite")
async def create_external_invite_route(account_id: str, payload: CreateInviteIn) -> dict:
    hub = _hub()
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    try:
        return await muse_network.create_external_invite(
            hub._get_client(acct), preset_id=payload.preset_id, label=payload.label
        )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:240]) from exc


@router.post("/api/muse-network/accounts/{account_id}/accept-external")
async def accept_external_invite_route(account_id: str, payload: AcceptExternalIn) -> dict:
    hub = _hub()
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    try:
        return await muse_network.accept_external_invite(hub._get_client(acct), payload.invite_input)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:240]) from exc


@router.post("/api/muse-network/accounts/{account_id}/requests/{gen_id}/confirm")
async def confirm_external_request_route(account_id: str, gen_id: str) -> dict:
    hub = _hub()
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    try:
        return await muse_network.confirm_peer_request(hub._get_client(acct), gen_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:240]) from exc


@router.post("/api/muse-network/accounts/{account_id}/inbox/{delivery_id}/accept")
async def accept_external_inbox_route(account_id: str, delivery_id: str) -> dict:
    hub = _hub()
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    try:
        return await muse_network.accept_external_inbox(hub._get_client(acct), delivery_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:240]) from exc


@router.delete("/api/muse-network/accounts/{account_id}/invites/{invite_id}")
async def revoke_invite_route(account_id: str, invite_id: str) -> dict:
    hub = _hub()
    with db.get_db() as conn:
        acct = db.get_account(conn, account_id)
    if not acct:
        raise HTTPException(status_code=404, detail="Akun tidak ditemukan.")
    try:
        return await muse_network.revoke_invite(hub._get_client(acct), invite_id)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:240]) from exc


@router.post("/api/muse-network/spaces/share")
async def share_space_route(payload: ShareSpaceIn) -> dict:
    try:
        return await muse_network.share_space_with_room(
            _hub(), payload.host_account_id, payload.slug, payload.room_id
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:240]) from exc
