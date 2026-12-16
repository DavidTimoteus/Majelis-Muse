"""Pure muse.ai Agent Workspace Orchestrator.

Connects N muse.ai accounts inside collaborative workspace rooms with live
studio-floor agent state events (thinking / typing / relaying / idle / error).
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, Callable

from app import db
from app.crypto import SecretStore
from app.events import bus
from app.muse_client import MuseAccountClient, ReplyResult

ALL_TOKENS = ("@all", "@semua", "@everyone", "@diskusi")
WATCHDOG_SECONDS = 240.0


def _mention_re(name: str) -> re.Pattern[str]:
    return re.compile(r"@" + re.escape(name) + r"(?=$|[\s,.:;!?)\]}])", re.IGNORECASE)


def extract_mentions(text: str, members: list[dict]) -> tuple[list[dict], bool]:
    found: list[tuple[int, dict]] = []
    for member in members:
        name = (member.get("name") or "").strip()
        if not name:
            continue
        m = _mention_re(name).search(text)
        if m:
            found.append((m.start(), member))
    found.sort(key=lambda item: item[0])
    seen: set[str] = set()
    ordered: list[dict] = []
    for _, member in found:
        if member["id"] not in seen:
            seen.add(member["id"])
            ordered.append(member)
    lowered = text.lower()
    all_used = any(tok in lowered for tok in ALL_TOKENS)
    return ordered, all_used


def plan_responders(room: dict, members: list[dict], text: str) -> tuple[list[tuple[dict, int]], str]:
    enabled = [m for m in members if m.get("enabled", 1)]
    if not enabled:
        return [], "none"
    if room.get("kind") == "direct":
        return [(enabled[0], 1)], "direct"

    mentioned, all_used = extract_mentions(text, enabled)
    if mentioned:
        return [(m, 1) for m in mentioned], "mention"
    if all_used:
        rounds = 1 if len(enabled) == 1 else 2
        return [(m, r) for r in range(1, rounds + 1) for m in enabled], "discuss"

    mode = room.get("auto_mode") or "none"
    if mode == "discuss":
        rounds = 1 if len(enabled) == 1 else 2
        return [(m, r) for r in range(1, rounds + 1) for m in enabled], "discuss"
    if mode == "all":
        return [(m, 1) for m in enabled], "all"
    if mode == "relay":
        return [(m, 1) for m in enabled], "relay"
    return [], "none"


def build_prompt(
    room: dict,
    member: dict,
    history: list[dict],
    user_text: str,
    *,
    mode: str,
    round_idx: int,
    prev_relay_output: str = "",
) -> str:
    parts: list[str] = []
    desk_role = (member.get("desk_role") or "Agen Muse").strip()
    role_prompt = (member.get("role_prompt") or "").strip()
    parts.append(f"[Identitas di Workspace: {member['name']} — {desk_role}]" + (f"\n{role_prompt}" if role_prompt else ""))

    brief = (room.get("brief") or "").strip()
    if brief:
        parts.append(f"[Brief / Tujuan Workspace]\n{brief}")

    if room.get("kind") == "group":
        names = ", ".join(f"{m['name']} ({m.get('desk_role') or 'Agen'})" for m in room.get("members", []))
        parts.append(
            f"[Ruang Kerja: {room['name']} | Tim: {names}]\n"
            f"Jawab langsung sebagai {member['name']} tanpa mengulang label nama di depan."
        )

    lines: list[str] = []
    for msg in history[-30:]:
        if msg.get("status") == "error" or not (msg.get("content") or "").strip():
            continue
        lines.append(f"[{msg['sender_name']}]: {msg['content']}")
    if lines:
        parts.append("[Riwayat ruang kerja]\n" + "\n".join(lines))

    if mode == "relay" and prev_relay_output:
        parts.append(f"[Estafet dari agen Muse sebelumnya — lanjutkan & tingkatkan hasil ini]\n{prev_relay_output}")
    elif mode == "discuss" and round_idx > 1:
        parts.append(f"[Putaran {round_idx} — tanggapi, kritisi, atau lengkapi pendapat agen lain di atas]")

    parts.append(f"[Arahan terbaru]\n{user_text}")
    return "\n\n".join(parts)[-24_000:]


class MuseHub:
    """Manages pure muse.ai agent clients, studio-floor state events, and room turns."""

    def __init__(
        self,
        key_path: Path,
        *,
        client_factory: Callable[[dict, str], Any] | None = None,
    ) -> None:
        self.secrets = SecretStore(key_path)
        self._client_factory = client_factory
        self._clients: dict[str, Any] = {}
        self._room_locks: dict[str, asyncio.Lock] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def _get_client(self, account_row: dict) -> Any:
        aid = account_row["id"]
        if aid in self._clients:
            return self._clients[aid]
        secret = self.secrets.decrypt(bytes(account_row["encrypted_secret"]), f"acct:{aid}".encode("utf-8"))
        if self._client_factory is not None:
            client = self._client_factory(account_row, secret)
        else:
            client = MuseAccountClient(
                secret, vm_id=account_row.get("vm_id") or "", proxy_url=account_row.get("proxy_url") or ""
            )
        self._clients[aid] = client
        return client

    async def drop_client(self, account_id: str) -> None:
        client = self._clients.pop(account_id, None)
        if client and hasattr(client, "close"):
            await client.close()

    async def test_account(self, account_id: str) -> dict:
        await self.drop_client(account_id)
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
        if not acct:
            return {"ok": False, "detail": "Akun Muse tidak ditemukan."}
        client = self._get_client(acct)
        ok, detail, vm_id = await client.test()
        with db.get_db() as conn:
            db.set_account_status(conn, account_id, "online" if ok else "error", error="" if ok else detail, vm_id=vm_id or None)
        bus.publish("accounts.changed", {"account_id": account_id, "status": "online" if ok else "error"})
        return {"ok": ok, "detail": detail, "vm_id": vm_id}

    async def wake_account(self, account_id: str) -> dict:
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
        if not acct:
            return {"ok": False, "detail": "Akun Muse tidak ditemukan."}
        client = self._get_client(acct)
        ok, detail = await client.wake()
        return {"ok": ok, "detail": detail}

    def stop_room(self, room_id: str) -> bool:
        ev = self._cancel_events.get(room_id)
        if ev:
            ev.set()
            bus.publish("typing", {"room_id": room_id, "active": False})
            bus.publish("agent.state", {"room_id": room_id, "account_id": "", "state": "idle", "snippet": ""})
            return True
        return False

    def submit_user_message(self, room_id: str, text: str, attachments: list[dict] | None = None) -> dict:
        with db.get_db() as conn:
            room = db.get_room(conn, room_id)
            if not room:
                raise ValueError("Ruang workspace tidak ditemukan.")
            msg = db.add_message(conn, room_id, "user", "Kamu", "user", text, attachments=attachments)
        bus.publish("message.created", {"room_id": room_id, "message": msg})
        task = asyncio.create_task(self._run_turn(room_id, text))
        self._tasks[room_id] = task
        return msg

    async def _run_turn(self, room_id: str, user_text: str) -> None:
        lock = self._room_locks.setdefault(room_id, asyncio.Lock())
        async with lock:
            cancel_ev = asyncio.Event()
            self._cancel_events[room_id] = cancel_ev
            try:
                with db.get_db() as conn:
                    room = db.get_room(conn, room_id)
                if not room:
                    return
                plan, mode = plan_responders(room, room.get("members", []), user_text)
                if not plan:
                    return
                prev_output = ""
                prev_account_id = ""
                for idx, (member, round_idx) in enumerate(plan):
                    if cancel_ev.is_set():
                        break
                    if prev_account_id and prev_account_id != member["id"]:
                        bus.publish("agent.relay", {"room_id": room_id, "from_id": prev_account_id, "to_id": member["id"]})
                    prev_output = await self._run_single_reply(
                        room, member, user_text, mode=mode, round_idx=round_idx,
                        prev_relay_output=prev_output, cancel_ev=cancel_ev,
                    )
                    prev_account_id = member["id"]
            finally:
                self._cancel_events.pop(room_id, None)
                bus.publish("typing", {"room_id": room_id, "active": False})
                bus.publish("agent.state", {"room_id": room_id, "account_id": "", "state": "idle", "snippet": ""})

    async def _run_single_reply(
        self,
        room: dict,
        member: dict,
        user_text: str,
        *,
        mode: str,
        round_idx: int,
        prev_relay_output: str,
        cancel_ev: asyncio.Event,
    ) -> str:
        room_id = room["id"]
        bus.publish("typing", {"room_id": room_id, "active": True, "speaker": member["name"]})
        bus.publish("agent.state", {
            "room_id": room_id, "account_id": member["id"], "name": member["name"],
            "state": "thinking", "snippet": "Sedang membaca konteks...",
        })
        with db.get_db() as conn:
            acct = db.get_account(conn, member["id"])
            history = db.list_messages(conn, room_id, limit=30)
            placeholder = db.add_message(conn, room_id, member["id"], member["name"], "muse", "", status="streaming")
        bus.publish("message.created", {"room_id": room_id, "message": placeholder})

        if not acct:
            return prev_relay_output
        prompt = build_prompt(room, member, history, user_text, mode=mode, round_idx=round_idx, prev_relay_output=prev_relay_output)

        def on_delta(full_text: str) -> None:
            bus.publish("message.delta", {"room_id": room_id, "id": placeholder["id"], "content": full_text})
            bus.publish("agent.state", {
                "room_id": room_id, "account_id": member["id"], "name": member["name"],
                "state": "typing", "snippet": full_text[-90:],
            })

        try:
            client = self._get_client(acct)
            res: ReplyResult = await asyncio.wait_for(
                client.reply(
                    prompt,
                    session_id=member.get("muse_session_id") or "",
                    room_title=room["name"],
                    on_delta=on_delta,
                    cancel_event=cancel_ev,
                ),
                timeout=WATCHDOG_SECONDS,
            )
        except asyncio.TimeoutError:
            res = ReplyResult(ok=False, error="Timeout menunggu balasan VM Muse (240 detik).")
        except Exception as exc:
            res = ReplyResult(ok=False, error=str(exc)[:300])

        with db.get_db() as conn:
            if res.ok and res.session_id and res.session_id != member.get("muse_session_id"):
                db.set_member_muse_session(conn, room_id, member["id"], res.session_id)
                member["muse_session_id"] = res.session_id
            updated = db.update_message(
                conn,
                placeholder["id"],
                content=res.text if res.ok else f"[Kendala VM Muse: {res.error}]",
                status="done" if res.ok else "error",
                error_text="" if res.ok else res.error,
            )
        bus.publish("message.updated", {"room_id": room_id, "message": updated})
        bus.publish("agent.state", {
            "room_id": room_id, "account_id": member["id"], "name": member["name"],
            "state": "done" if res.ok else "error",
            "snippet": (res.text[:80] if res.ok else res.error[:60]),
        })
        return res.text if res.ok else prev_relay_output

    async def aclose(self) -> None:
        for ev in list(self._cancel_events.values()):
            ev.set()
        for aid in list(self._clients.keys()):
            await self.drop_client(aid)
