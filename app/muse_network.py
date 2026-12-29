"""Muse Trusted Network orchestration (v10.1.0).

Live-verified 3-step internal pairing handshake over Noise-XX daemon RPC:
1. A: POST /peers/invites {"create_request_id": uuid4(), "preset_id": "restricted"}
2. B: POST /peers/invites/accept {"fragment": inv["fragment"]}
3. A: POST /peers/requests/{relationship_generation_id}/confirm (empty body)
-> Both sides become status="verified" with a live encrypted chat_session_id.

External peers (outside Majelis DB) are NEVER auto-accepted; they use manual
shareable invite links or explicit user confirmation of incoming requests/inbox.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from typing import Any

from app import db
from app.events import bus

log = logging.getLogger("majelis.muse_network")

_FRAGMENT_RE = re.compile(r"(pc1\.[A-Za-z0-9_\-]+)")


def extract_muse_id(status_payload: Any) -> str:
    if not isinstance(status_payload, dict):
        return ""
    ident = status_payload.get("identity")
    if isinstance(ident, dict) and ident.get("muse_id"):
        return str(ident["muse_id"])
    return str(status_payload.get("muse_id") or "")


def extract_peer_items(peers_payload: Any) -> list[dict[str, Any]]:
    if not isinstance(peers_payload, dict):
        return []
    items = peers_payload.get("items") or peers_payload.get("peers") or []
    return [it for it in items if isinstance(it, dict)]


def extract_peer_by_id(peers_payload: Any, target_muse_id: str) -> dict[str, Any] | None:
    if not target_muse_id:
        return None
    for item in extract_peer_items(peers_payload):
        if str(item.get("muse_id") or "") == target_muse_id:
            return item
    return None


def extract_invite_fragment(raw_input: str) -> str:
    """Accept a full muse.ai/peer/accept URL or bare pc1.* fragment."""
    text = (raw_input or "").strip()
    if "#" in text:
        text = text.split("#", 1)[1].strip()
    m = _FRAGMENT_RE.search(text)
    if m:
        return m.group(1)
    if text.startswith("pc1."):
        return text
    raise ValueError("Format link/fragment undangan Muse tidak valid (harus memuat pc1.…).")


async def _safe_peer_call(client: Any, method: str, default: Any = None, **kwargs: Any) -> Any:
    try:
        return await client.call_peer_json(method, **kwargs)
    except Exception:
        return default


def _slim_peer(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "muse_id": str(item.get("muse_id") or ""),
        "display_name": str(item.get("display_name") or item.get("agent_name") or "Muse"),
        "agent_name": str(item.get("agent_name") or "Muse"),
        "status": str(item.get("status") or ""),
        "trust_preset": str(item.get("trust_preset") or "restricted"),
        "chat_session_id": str(item.get("chat_session_id") or ""),
        "relationship_generation_id": str(item.get("relationship_generation_id") or ""),
        "relationship_revision": item.get("relationship_revision"),
        "owner_confirmed": bool(item.get("owner_confirmed")),
    }


def _slim_list(payload: Any, *keys: str) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    for key in keys:
        val = payload.get(key)
        if isinstance(val, list):
            return [it for it in val if isinstance(it, dict)]
    return []


async def fetch_account_network_state(
    client: Any,
    account_id: str,
    account_name: str,
    *,
    include_details: bool = False,
) -> dict[str, Any]:
    """Read Trusted Network status, peers, invites, inbox, and spaces for one account."""
    try:
        status = await client.call_peer_json("peers.status")
    except Exception as exc:
        return {
            "account_id": account_id,
            "name": account_name,
            "muse_id": "",
            "supported": False,
            "availability": "error",
            "features": {},
            "peers": [],
            "invites": [],
            "inbox": [],
            "spaces": [],
            "shared_with_me": [],
            "error": str(exc)[:220],
        }
    peers_raw = await _safe_peer_call(client, "peers.list", {})
    invites_raw = await _safe_peer_call(client, "peers.invites.list", {})
    inbox_raw = await _safe_peer_call(client, "peers.inbox.list", {})
    spaces_raw = await _safe_peer_call(client, "spaces.list", {})
    shared_raw = await _safe_peer_call(client, "peerSpaces.sharedWithMe.list", {})
    peers = [_slim_peer(p) for p in extract_peer_items(peers_raw)]
    active_invites = [
        {
            "invite_id": str(it.get("invite_id_b64") or it.get("invite_id") or ""),
            "label": str(it.get("label") or ""),
            "preset": str(it.get("offered_preset") or "restricted"),
            "expires_at_ms": it.get("expires_at_ms"),
            "claimed": bool(it.get("claimed_by_muse")),
            "revoked": bool(it.get("revoked_at_ms")),
        }
        for it in _slim_list(invites_raw, "invites", "items")
        if not it.get("revoked_at_ms") and not it.get("claimed_by_muse")
    ]
    out = {
        "account_id": account_id,
        "name": account_name,
        "muse_id": extract_muse_id(status),
        "supported": bool(status.get("supported")) if isinstance(status, dict) else False,
        "availability": str(status.get("availability") or "unknown") if isinstance(status, dict) else "unknown",
        "features": dict(status.get("features") or {}) if isinstance(status, dict) else {},
        "peers": peers,
        "invites": active_invites,
        "inbox": _slim_list(inbox_raw, "items", "deliveries"),
        "spaces": _slim_list(spaces_raw, "spaces", "items"),
        "shared_with_me": _slim_list(shared_raw, "items", "spaces"),
        "error": "",
    }
    if include_details:
        out["activity"] = _slim_list(await _safe_peer_call(client, "peers.activity.list", {}), "items")
        out["connections"] = await _safe_peer_call(client, "peers.connections.list", {})
    return out


async def create_external_invite(client: Any, *, preset_id: str = "restricted", label: str = "") -> dict[str, Any]:
    """Create a manual shareable invite link for someone outside Majelis."""
    body: dict[str, Any] = {
        "create_request_id": str(uuid.uuid4()),
        "preset_id": preset_id if preset_id in ("restricted", "trusted") else "restricted",
    }
    if label.strip():
        body["label"] = label.strip()[:64]
    inv = await client.call_peer_json("peers.invites.create", body=body)
    if not isinstance(inv, dict):
        raise ValueError("Respons invite Muse tidak valid.")
    return {
        "ok": True,
        "invite_id": str(inv.get("invite_id_b64") or ""),
        "relationship_generation_id": str(inv.get("relationship_generation_id") or ""),
        "fragment": str(inv.get("fragment") or ""),
        "url": str(inv.get("url") or ""),
        "expires_at_ms": inv.get("expires_at_ms"),
    }


async def accept_external_invite(client: Any, invite_input: str) -> dict[str, Any]:
    """Manually accept an invite link/fragment from an external Muse user."""
    fragment = extract_invite_fragment(invite_input)
    res = await client.call_peer_json("peers.invites.accept", body={"fragment": fragment})
    return {"ok": True, "result": res if isinstance(res, dict) else {"raw": str(res)}}


async def confirm_peer_request(client: Any, relationship_generation_id: str) -> dict[str, Any]:
    """Confirm a pending incoming/outgoing peer relationship request."""
    res = await client.call_peer_json(
        "peers.requests.confirm",
        path_params={"relationship_generation_id": relationship_generation_id},
    )
    return {"ok": True, "result": res if isinstance(res, dict) else {}}


async def accept_external_inbox(client: Any, delivery_id: str) -> dict[str, Any]:
    res = await client.call_peer_json("peers.inbox.acceptById", path_params={"delivery_id": delivery_id})
    return {"ok": True, "result": res if isinstance(res, dict) else {}}


async def revoke_invite(client: Any, invite_id: str) -> dict[str, Any]:
    await client.call_peer_json("peers.invites.revoke", path_params={"invite_id": invite_id})
    return {"ok": True, "invite_id": invite_id}


def _load_enabled_pair(account_a_id: str, account_b_id: str) -> tuple[dict, dict]:
    if not account_a_id or not account_b_id or account_a_id == account_b_id:
        raise ValueError("Pilih dua akun internal Majelis yang berbeda.")
    with db.get_db() as conn:
        a = db.get_account(conn, account_a_id)
        b = db.get_account(conn, account_b_id)
    if not a or not b:
        raise KeyError("Hanya akun yang terdaftar di sistem Majelis yang boleh auto-accept.")
    if a.get("kind", "muse") != "muse" or b.get("kind", "muse") != "muse":
        raise ValueError("Muse Network pairing hanya berlaku untuk akun muse.ai.")
    if not a.get("enabled", 1) or not b.get("enabled", 1):
        raise ValueError("Kedua akun harus dalam keadaan aktif.")
    return a, b


async def _await_verified_pairing(cli_a: Any, cli_b: Any, gen_id: str, muse_b: str) -> dict[str, Any] | None:
    """Retry confirm & poll peers.list until both sides settle at status='verified'."""
    after: dict[str, Any] | None = None
    for delay in (0.9, 1.3, 1.8, 2.2):
        await asyncio.sleep(delay)
        await _confirm_if_pending(cli_a, cli_b, gen_id)
        after = extract_peer_by_id(await _safe_peer_call(cli_a, "peers.list", {}), muse_b)
        if after and after.get("status") == "verified":
            return after
    return after


async def _confirm_if_pending(cli_a: Any, cli_b: Any, gen_id: str) -> None:
    if not gen_id:
        return
    try:
        await cli_a.call_peer_json("peers.requests.confirm", path_params={"relationship_generation_id": gen_id})
    except Exception as exc:
        if "peer_request_not_waiting" not in str(exc).lower():
            try:
                await cli_b.call_peer_json("peers.requests.confirm", path_params={"relationship_generation_id": gen_id})
            except Exception:
                log.debug("peer confirm skipped for %s: %s", gen_id, exc)


async def _finish_new_pair(
    cli_a: Any, cli_b: Any, name_a: str, name_b: str, muse_a: str, muse_b: str, preset_id: str,
) -> dict[str, Any]:
    inv = await cli_a.call_peer_json(
        "peers.invites.create",
        body={"create_request_id": str(uuid.uuid4()), "preset_id": "restricted"},
    )
    fragment = str(inv.get("fragment") or "")
    gen_id = str(inv.get("relationship_generation_id") or "")
    if not fragment or not gen_id:
        return {"ok": False, "a": name_a, "b": name_b, "error": "Invite Muse tidak mengembalikan fragment."}
    await cli_b.call_peer_json("peers.invites.accept", body={"fragment": fragment})
    after = await _await_verified_pairing(cli_a, cli_b, gen_id, muse_b)
    if preset_id == "trusted":
        await _safe_peer_call(cli_a, "peers.update", path_params={"muse_id": muse_b}, body={"trust_preset": "trusted"})
        await _safe_peer_call(cli_b, "peers.update", path_params={"muse_id": muse_a}, body={"trust_preset": "trusted"})
    return {
        "ok": True, "already_connected": False, "a": name_a, "b": name_b,
        "status": str((after or {}).get("status") or "verified"),
        "relationship_generation_id": gen_id,
    }


async def auto_pair_internal_accounts(
    hub: Any,
    account_a_id: str,
    account_b_id: str,
    *,
    preset_id: str = "trusted",
) -> dict[str, Any]:
    """Automatically pair two Majelis-owned Muse accounts end-to-end (no manual click)."""
    acct_a, acct_b = _load_enabled_pair(account_a_id, account_b_id)
    cli_a, cli_b = hub._get_client(acct_a), hub._get_client(acct_b)
    muse_a = extract_muse_id(await cli_a.call_peer_json("peers.status"))
    muse_b = extract_muse_id(await cli_b.call_peer_json("peers.status"))
    if not muse_a or not muse_b:
        return {"ok": False, "a": acct_a["name"], "b": acct_b["name"], "error": "muse_id tidak ditemukan."}
    existing = extract_peer_by_id(await _safe_peer_call(cli_a, "peers.list", {}), muse_b)
    if existing and existing.get("status") == "verified":
        return {"ok": True, "already_connected": True, "a": acct_a["name"], "b": acct_b["name"], "muse_b": muse_b}
    if existing and existing.get("status") == "pending":
        gen_id = str(existing.get("relationship_generation_id") or "")
        after = await _await_verified_pairing(cli_a, cli_b, gen_id, muse_b)
        return {
            "ok": True, "already_connected": False, "confirmed_pending": True,
            "a": acct_a["name"], "b": acct_b["name"],
            "status": str((after or {}).get("status") or "pending"),
        }
    return await _finish_new_pair(cli_a, cli_b, acct_a["name"], acct_b["name"], muse_a, muse_b, preset_id)


async def auto_mesh_room(hub: Any, room_id: str, *, delay_seconds: float = 2.0) -> dict[str, Any]:
    """Automatically mesh all enabled internal Muse accounts in a group discussion room."""
    with db.get_db() as conn:
        room = db.get_room(conn, room_id)
    if not room or room.get("kind") != "group":
        return {"ok": True, "room_id": room_id, "paired": 0, "already_connected": 0, "failed": 0, "pairs": []}
    members = [m for m in (room.get("members") or []) if m.get("enabled", 1) and m.get("kind", "muse") == "muse"]
    if len(members) < 2:
        return {"ok": True, "room_id": room_id, "paired": 0, "already_connected": 0, "failed": 0, "pairs": []}

    paired = already = failed = 0
    results: list[dict[str, Any]] = []
    for i in range(len(members)):
        for j in range(i + 1, len(members)):
            ma, mb = members[i], members[j]
            try:
                res = await auto_pair_internal_accounts(hub, ma["id"], mb["id"])
            except Exception as exc:
                res = {"ok": False, "a": ma["name"], "b": mb["name"], "error": str(exc)[:200]}
            results.append(res)
            if not res.get("ok"):
                failed += 1
            elif res.get("already_connected"):
                already += 1
            else:
                paired += 1
                if delay_seconds > 0:
                    await asyncio.sleep(delay_seconds)
    summary = {"ok": failed == 0, "room_id": room_id, "paired": paired, "already_connected": already, "failed": failed, "pairs": results}
    bus.publish("network.mesh_updated", summary)
    return summary


async def _share_space_with_one(hub: Any, host_cli: Any, slug: str, member_id: str) -> bool:
    with db.get_db() as conn:
        peer_acct = db.get_account(conn, member_id)
    if not peer_acct:
        return False
    muse_id = extract_muse_id(await hub._get_client(peer_acct).call_peer_json("peers.status"))
    if not muse_id:
        return False
    await host_cli.call_peer_json("peerSpaces.share", body={"slug": slug, "muse_id": muse_id})
    return True


async def share_space_with_room(hub: Any, host_account_id: str, slug: str, room_id: str) -> dict[str, Any]:
    """Share one Muse Space directly with every other verified internal member in a room."""
    clean_slug = (slug or "").strip()
    if not clean_slug:
        raise ValueError("Slug Space tidak boleh kosong.")
    with db.get_db() as conn:
        host = db.get_account(conn, host_account_id)
        room = db.get_room(conn, room_id)
    if not host or not room:
        raise KeyError("Akun host atau ruang tidak ditemukan.")
    host_cli = hub._get_client(host)
    targets = [m for m in (room.get("members") or []) if m["id"] != host_account_id and m.get("enabled", 1) and m.get("kind", "muse") == "muse"]
    shared: list[str] = []
    errors: list[dict[str, str]] = []
    for m in targets:
        try:
            if await _share_space_with_one(hub, host_cli, clean_slug, m["id"]):
                shared.append(m["name"])
        except Exception as exc:
            errors.append({"name": m["name"], "error": str(exc)[:180]})
    return {"ok": bool(shared) or not errors, "slug": clean_slug, "shared_with": shared, "errors": errors}
