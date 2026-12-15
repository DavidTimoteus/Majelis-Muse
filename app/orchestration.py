"""Durable room FIFO runner with a strict, inspectable work pipeline.

Model text is data, never authority. Every artifact comes from a real provider
call; failures and cancellations are recorded, never fabricated.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final

from app import database as db, db_v2
from app.crypto import SecretStore
from app.domain import SEATS, ContextBudgetExceeded, build_context
from app.events import bus
from app.muse_protocol import DirectMuseClient
from app.muselink import ALLOWED_OPERATIONS
from app.providers import ProviderResult, _BaseClient, build_client

KEY_PATH: Path = Path(__file__).parent.parent / "data" / "secret.key"
TASK_DEADLINE: Final = timedelta(seconds=600)

WORK_PIPELINE: tuple[tuple[str, str], ...] = (
    ("arya", "Susun rencana kerja"),
    ("bayu", "Kumpulkan bahan sumber"),
    ("darma", "Tinjau awal"),
    ("bayu", "Nilai kegunaan bahan"),
    ("danu", "Analisis bukti dan peringkat"),
    ("baskara", "Berikan perspektif dan risiko"),
    ("darma", "Tinjau akhir"),
    ("muse", "Sintesiskan hasil"),
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _deadline_reached(task: dict | None) -> bool:
    if not task or not task.get("deadline_at"):
        return False
    try:
        deadline = datetime.fromisoformat(task["deadline_at"])
    except (ValueError, TypeError):
        return False
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return _utcnow() >= deadline


def _remaining(task: dict | None) -> float | None:
    if not task or not task.get("deadline_at"):
        return None
    try:
        deadline = datetime.fromisoformat(task["deadline_at"])
    except (ValueError, TypeError):
        return None
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return max(1.0, (deadline - _utcnow()).total_seconds())


class RoomOrchestrator:
    def __init__(
        self,
        connection,
        providers: dict[str, _BaseClient] | None = None,
        secret_store: SecretStore | None = None,
    ) -> None:
        self.db = connection
        self._providers = providers
        self._secrets = secret_store or SecretStore(KEY_PATH)

    def clients(self) -> dict[str, _BaseClient]:
        if self._providers is not None:
            return self._providers
        clients: dict[str, _BaseClient] = {}
        for provider_type in ("muse", "gemini"):
            setting = db.get_provider_setting(self.db, provider_type)
            if not setting or not setting["enabled"]:
                continue
            try:
                credential = self._secrets.decrypt(
                    bytes(setting["encrypted_credential"]), provider_type.encode("utf-8")
                )
                clients[provider_type] = build_client(dict(setting), credential)
            except (ValueError, RuntimeError):
                continue
        return clients

    def _client_for_seat(self, seat: dict) -> Any | None:
        """Resolve provider client: seat account_id > legacy provider_settings > matching v2 account."""
        if self._providers is not None:
            return self._providers.get(seat["provider"])
        account_id = seat.get("account_id")
        if account_id:
            acct = db_v2.get_account(self.db, account_id)
            if acct and acct["enabled"]:
                return self._build_account_client(acct)
        legacy = self.clients().get(seat["provider"])
        if legacy is not None:
            return legacy
        # Fallback to first enabled v2 account matching seat's provider family
        target_kinds = {"gemini"} if seat["provider"] == "gemini" else {"muse_direct", "openai_compat"}
        for acct in db_v2.list_accounts(self.db, include_secret=True):
            if acct["enabled"] and acct["kind"] in target_kinds:
                return self._build_account_client(acct)
        return None

    def _build_account_client(self, acct: dict) -> Any | None:
        try:
            secret = self._secrets.decrypt(bytes(acct["encrypted_secret"]), f"acct:{acct['id']}".encode("utf-8"))
        except (ValueError, RuntimeError):
            return None
        if acct["kind"] == "muse_direct":
            return DirectMuseClient(secret, vm_id=acct.get("vm_id") or "")
        return build_client(
            {"provider_type": acct["kind"], "endpoint": acct["endpoint"], "model_id": acct["model_id"]}, secret
        )

    def _context(
        self, room_id: str, seat: Any, user_text: str, artifacts: list[str] | None = None
    ) -> list[dict[str, str]]:
        seat_id = seat.get("id", "") if isinstance(seat, dict) else ""
        raw_messages = db.get_room_messages(self.db, room_id, limit=30)
        # Avoid duplicating the just-persisted owner message that also arrives as user_text.
        if (
            raw_messages
            and raw_messages[-1]["kind"] == "user"
            and raw_messages[-1]["content"].strip() == user_text.strip()
        ):
            raw_messages = raw_messages[:-1]
        transcript: list[dict[str, str]] = []
        for m in raw_messages:
            if m["kind"] == "system":
                continue
            speaker = m.get("speaker_name") or m.get("speaker_id") or "User"
            is_self = m["kind"] == "assistant" and seat_id and m.get("speaker_id") == seat_id
            if is_self:
                transcript.append({"role": "assistant", "content": m["content"]})
            else:
                transcript.append({"role": "user", "content": f"[{speaker}]: {m['content']}"})
        notes = [note["content"] for note in db.get_room_memory(self.db, room_id)]
        persona_text = f"{seat['name']} — {seat['role']}. {seat['persona']}"
        if isinstance(seat, dict) and seat.get("skills"):
            persona_text += f"\n\nSKILLS:\n{seat['skills']}"
        return build_context(
            core_memory=db.get_core_memory(self.db),
            persona=persona_text,
            room_memory=notes,
            transcript=transcript,
            user_text=user_text,
            artifacts=artifacts,
        )

    @staticmethod
    def _mentions(text: str, members: list[dict]) -> list[dict]:
        found: list[dict] = []
        for word in text.split():
            if not word.startswith("@"):
                continue
            token = word[1:].rstrip(",.:;!?").lower()
            if token == "semua":
                continue
            for member in members:
                if token in {member["id"].lower(), member["name"].lower()}:
                    if member not in found:
                        found.append(member)
        return found

    @staticmethod
    def _is_group_call(text: str) -> bool:
        return any(word.lower().rstrip(",.:;!?") == "@semua" for word in text.split())

    @staticmethod
    def _is_discuss_call(text: str) -> bool:
        return any(word.lower().rstrip(",.:;!?") in {"@all", "@diskusi"} for word in text.split())

    def _fail_step(
        self, step_id: int | None, task_id: int, required: bool, message: str
    ) -> ProviderResult:
        if step_id is not None:
            db.update_task_step(self.db, step_id, status="failed", error_message=message)
        if required:
            db.update_task_status(self.db, task_id, "failed", message)
        return ProviderResult.failure(message)

    def _safe_context(
        self, room_id: str, seat: dict, user_text: str, artifacts: list[str] | None
    ) -> tuple[list[dict[str, str]] | None, str | None]:
        try:
            return self._context(room_id, seat, user_text, artifacts), None
        except ContextBudgetExceeded as exc:
            return None, str(exc)

    @staticmethod
    async def _call_client(client: _BaseClient, context: list[dict[str, str]], task: dict | None) -> ProviderResult:
        try:
            return await asyncio.wait_for(client.chat(context), timeout=_remaining(task))
        except asyncio.TimeoutError:
            return ProviderResult.failure("task_deadline_exceeded")

    def _guard_task(self, task_id: int, required: bool) -> str | None:
        """Return a failure reason when a task is cancelled or past deadline."""
        task = db.get_task(self.db, task_id)
        if task and task["status"] == "cancelled":
            return "cancelled_by_owner"
        if _deadline_reached(task):
            reason = "task_deadline_exceeded"
            if required:
                db.update_task_status(self.db, task_id, "failed", reason)
            return reason
        return None

    async def _invoke(
        self,
        room_id: str,
        seat: dict,
        user_text: str,
        task_id: int,
        *,
        required: bool = True,
        artifacts: list[str] | None = None,
        record_step: bool = True,
    ) -> ProviderResult:
        reason = self._guard_task(task_id, required)
        if reason:
            return ProviderResult.failure(reason)
        task = db.get_task(self.db, task_id)
        step_id = db.create_task_step(self.db, task_id, seat["id"], seat["name"]) if record_step else None

        provider_key = seat["provider"]
        client = self._client_for_seat(seat)
        if client is None:
            return self._fail_step(step_id, task_id, required, f"{provider_key} belum dikonfigurasi atau tidak aktif.")
        context, context_error = self._safe_context(room_id, seat, user_text, artifacts)
        if context_error:
            return self._fail_step(step_id, task_id, required, context_error)

        result = await self._call_client(client, context or [], task)
        if not result.ok or not result.text:
            return self._fail_step(step_id, task_id, required, result.error or "Provider tidak mengembalikan teks.")

        if step_id is not None:
            db.update_task_step(self.db, step_id, status="completed", artifact=result.text)
        db.add_message(
            self.db, room_id, seat["id"], seat["name"], result.text, "assistant", task_id, step_id
        )
        bus.publish("message.created", {"room_id": room_id, "task_id": task_id, "speaker": seat["name"]})
        self._queue_tool_requests(room_id, task_id, seat["name"], result.text)
        return result

    @staticmethod
    def _parse_tool_marker(text: str) -> dict | None:
        match = re.search(r"\[\[MUSELINK:(\{.*?\})\]\]", text)
        if not match:
            return None
        try:
            payload = json.loads(match.group(1))
        except json.JSONDecodeError:
            return None
        if payload.get("op") not in ALLOWED_OPERATIONS:
            return None
        root = str(payload.get("root", ""))[:64]
        rel = str(payload.get("path", ""))[:500]
        if not root or ".." in rel:
            return None
        return {"operation": payload["op"], "root": root, "path": rel}

    def _queue_tool_requests(self, room_id: str, task_id: int, seat_name: str, text: str) -> None:
        setting = db.get_provider_setting(self.db, "muselink")
        if not setting or not setting["enabled"]:
            return
        request = self._parse_tool_marker(text)
        if not request:
            return
        db.create_tool_request(
            self.db, room_id, task_id, seat_name,
            request["operation"], request["root"], request["path"],
        )
        db.add_message(
            self.db, room_id, "system", "Sistem",
            f"Permintaan {request['operation']} pada {request['root']}/{request['path']} menunggu persetujuan Anda.",
            "system", task_id,
        )

    @staticmethod
    def _parse_classification(text: str) -> tuple[str, bool, bool]:
        """Return (mode, visual, failed). Invalid JSON falls back to casual."""
        try:
            start, end = text.find("{"), text.rfind("}")
            payload = json.loads(text[start : end + 1]) if start >= 0 and end > start else {}
        except (json.JSONDecodeError, AttributeError):
            return "casual", False, True
        mode = payload.get("mode")
        if mode not in {"casual", "work"}:
            return "casual", False, True
        return mode, bool(payload.get("visual", False)), False

    async def _classify(self, room_id: str, text: str, task_id: int) -> tuple[str | None, bool]:
        muse = self._client_for_seat({"id": "muse", "provider": "muse"})
        if muse is None:
            db.update_task_status(self.db, task_id, "failed", "muse_not_configured")
            return None, False
        seat = next((s for s in SEATS if s.id == "muse"), None)
        instruction = (
            text
            + '\n\nKlasifikasi pesan ini. Balas HANYA JSON valid: {"mode":"casual"|"work","visual":true|false}.'
        )
        context = self._context(
            room_id,
            {"name": "Muse", "role": "Klasifikator", "persona": seat.persona if seat else ""},
            instruction,
        )
        task = db.get_task(self.db, task_id)
        try:
            result = await asyncio.wait_for(
                muse.chat(context, temperature=0.0, max_tokens=64), timeout=_remaining(task)
            )
        except asyncio.TimeoutError:
            db.update_task_status(self.db, task_id, "failed", "task_deadline_exceeded")
            return None, False
        if not result.ok or not result.text:
            db.update_task_status(self.db, task_id, "failed", result.error or "classification_failed")
            return None, False

        mode, visual, failed = self._parse_classification(result.text)
        db.set_classification(self.db, task_id, mode, failed, visual)
        if failed:
            db.add_message(
                self.db, room_id, "system", "Sistem",
                "Klasifikasi tidak terbaca; pesan dirutekan sebagai percakapan biasa.",
                "system", task_id,
            )
        return mode, visual

    def _finish_if_running(self, task_id: int, result: ProviderResult | None = None) -> None:
        fresh = db.get_task(self.db, task_id)
        if not fresh or fresh["status"] != "running":
            return
        ok = result is None or result.ok
        db.update_task_status(self.db, task_id, "completed" if ok else "failed", None if ok else result.error)

    async def _handle_mentions(self, room_id: str, text: str, task_id: int, members: list[dict]) -> None:
        for member in self._mentions(text, members):
            if member["id"] == "gemini" and self._client_for_seat(member) is None:
                db.add_message(
                    self.db, room_id, "system", "Sistem",
                    "Gemini tidak aktif. Tidak ada pengganti otomatis.", "system", task_id,
                )
                continue
            result = await self._invoke(room_id, member, text, task_id, required=True)
            if not result.ok:
                return
        self._finish_if_running(task_id)

    async def _handle_discuss(self, room_id: str, text: str, task_id: int, members: list[dict]) -> None:
        """Two-round bounded group discussion (A -> B -> ... -> A -> B -> ...), stop-aware."""
        rounds = 1 if len(members) <= 1 else 2
        failures: list[str] = []
        for round_idx in range(1, rounds + 1):
            for member in members:
                if self._guard_task(task_id, required=False):
                    return
                prompt = text if round_idx == 1 else f"[Putaran {round_idx} — tanggapi dan tajamkan pendapat anggota sebelumnya]\n{text}"
                result = await self._invoke(room_id, member, prompt, task_id, required=False)
                if not result.ok:
                    failures.append(f"{member['name']}: {result.error}")
        db.update_task_status(self.db, task_id, "completed", "; ".join(failures) or None)
        bus.publish("task.updated", {"room_id": room_id, "task_id": task_id, "status": "completed"})

    async def _handle_group(self, room_id: str, text: str, task_id: int, members: list[dict]) -> None:
        failures: list[str] = []
        for member in members:
            result = await self._invoke(room_id, member, text, task_id, required=False)
            if not result.ok:
                failures.append(f"{member['name']}: {result.error}")
        db.add_message(
            self.db, room_id, "muse", "Muse",
            "Panggilan grup selesai." + (" Kendala: " + "; ".join(failures) if failures else ""),
            "assistant", task_id,
        )
        db.update_task_status(self.db, task_id, "completed", "; ".join(failures) or None)

    async def _handle_casual(self, room_id: str, text: str, task_id: int, seat_map: dict[str, dict]) -> None:
        muse = seat_map.get("muse") or {
            "id": "muse", "name": "Muse", "role": "Admin", "persona": "", "provider": "muse",
        }
        result = await self._invoke(room_id, muse, text, task_id, required=True, record_step=False)
        self._finish_if_running(task_id, result)

    async def _dispatch_auto_mode(
        self, auto_mode: str, room: dict, text: str, task_id: int, members: list[dict], seat_map: dict[str, dict]
    ) -> str | None:
        room_id = room.get("name") or ""
        if auto_mode == "mentions_only":
            db.update_task_status(self.db, task_id, "completed")
            bus.publish("task.updated", {"room_id": room_id, "task_id": task_id, "status": "completed"})
            return "mentions_only"
        if auto_mode == "discuss":
            await self._handle_discuss(room_id, text, task_id, members)
            return "discuss"
        if auto_mode == "all_once":
            await self._handle_group(room_id, text, task_id, members)
            bus.publish("task.updated", {"room_id": room_id, "task_id": task_id})
            return "group_call"
        if auto_mode == "default_seat":
            target = seat_map.get(room.get("default_seat_id") or "") or (members[0] if members else None)
            if target:
                res = await self._invoke(room_id, target, text, task_id, required=True)
                self._finish_if_running(task_id, res)
            else:
                db.update_task_status(self.db, task_id, "failed", "no_room_members")
            bus.publish("task.updated", {"room_id": room_id, "task_id": task_id})
            return "default_seat"
        return None

    async def process_task(self, task_id: int) -> str:
        task = db.get_task(self.db, task_id)
        if not task or task["status"] != "queued":
            return "skipped"
        db.update_task_status(self.db, task_id, "running")
        room_id, text = task["room_id"], task["original_prompt"]
        bus.publish("task.updated", {"room_id": room_id, "task_id": task_id, "status": "running"})
        room = db.get_room(self.db, room_id) or {"name": room_id}
        members = db.get_room_members(self.db, room_id)
        seat_map = {member["id"]: member for member in members}

        if self._mentions(text, members):
            await self._handle_mentions(room_id, text, task_id, members)
            bus.publish("task.updated", {"room_id": room_id, "task_id": task_id})
            return "seat"
        if self._is_discuss_call(text):
            await self._handle_discuss(room_id, text, task_id, members)
            return "discuss"
        if self._is_group_call(text):
            await self._handle_group(room_id, text, task_id, members)
            bus.publish("task.updated", {"room_id": room_id, "task_id": task_id})
            return "group_call"

        handled = await self._dispatch_auto_mode(room.get("auto_mode") or "auto_pipeline", room, text, task_id, members, seat_map)
        if handled is not None:
            return handled

        mode, visual = await self._classify(room_id, text, task_id)
        if mode is None:
            bus.publish("task.updated", {"room_id": room_id, "task_id": task_id, "status": "failed"})
            return "failed"
        if mode == "casual":
            await self._handle_casual(room_id, text, task_id, seat_map)
            bus.publish("task.updated", {"room_id": room_id, "task_id": task_id})
            return "casual"
        out = await self._work(room_id, text, task_id, seat_map, visual)
        bus.publish("task.updated", {"room_id": room_id, "task_id": task_id})
        return out

    async def _run_step(
        self,
        room_id: str,
        text: str,
        task_id: int,
        seat_map: dict[str, dict],
        artifacts: list[str],
        seat_id: str,
        label: str,
        *,
        required: bool = True,
    ) -> bool:
        task = db.get_task(self.db, task_id)
        if task and task["status"] == "cancelled":
            return False
        seat = seat_map.get(seat_id)
        if seat is None:
            if required:
                db.update_task_status(self.db, task_id, "failed", f"seat_unavailable:{seat_id}")
            return False
        result = await self._invoke(
            room_id, seat, f"{label}.\n\nPermintaan: {text}", task_id,
            required=required, artifacts=artifacts,
        )
        if result.ok:
            artifacts.append(result.text)
            return True
        return not required

    async def _run_sequence(
        self, room_id: str, text: str, task_id: int, seat_map: dict[str, dict],
        artifacts: list[str], steps: tuple[tuple[str, str], ...],
    ) -> tuple[bool, bool]:
        ran = False
        for seat_id, label in steps:
            if seat_id not in seat_map:
                continue
            ran = True
            if not await self._run_step(room_id, text, task_id, seat_map, artifacts, seat_id, label):
                return False, ran
        return True, ran

    async def _work(
        self, room_id: str, text: str, task_id: int, seat_map: dict[str, dict], visual: bool
    ) -> str:
        artifacts: list[str] = []
        first = WORK_PIPELINE[:5] + ((("nara", "Rancang konsep visual"),) if visual and "nara" in seat_map else ())
        ok, ran1 = await self._run_sequence(room_id, text, task_id, seat_map, artifacts, first)
        if not ok:
            return "work"
        ok, ran2 = await self._run_sequence(room_id, text, task_id, seat_map, artifacts, (("baskara", "Berikan perspektif dan risiko"),))
        if not ok:
            return "work"
        ran3 = "gemini" in seat_map
        if ran3:
            await self._run_step(room_id, text, task_id, seat_map, artifacts, "gemini", "Berikan second opinion", required=False)
        ok, ran4 = await self._run_sequence(room_id, text, task_id, seat_map, artifacts, WORK_PIPELINE[6:])
        if not ok:
            return "work"
        if not (ran1 or ran2 or ran3 or ran4) and seat_map:
            fallback = tuple((sid, "Kerjakan permintaan") for sid in seat_map)
            ok, _ = await self._run_sequence(room_id, text, task_id, seat_map, artifacts, fallback)
            if not ok:
                return "work"
        self._finish_if_running(task_id)
        return "work"


async def _process_room_queue(orchestrator: RoomOrchestrator, room_id: str) -> None:
    while True:
        with db.get_db() as conn:
            if db.count_running_tasks(conn) >= 3:
                return
            pending = [
                task for task in db.get_active_tasks(conn)
                if task["room_id"] == room_id and task["status"] == "queued"
            ]
        if not pending:
            return
        task_id = pending[0]["id"]
        try:
            with db.get_db() as conn:
                worker = RoomOrchestrator(conn, orchestrator._providers, orchestrator._secrets)
                await asyncio.wait_for(worker.process_task(task_id), timeout=TASK_DEADLINE.total_seconds() + 30)
        except asyncio.TimeoutError:
            with db.get_db() as conn:
                db.update_task_status(conn, task_id, "failed", "reply_watchdog_timeout")
        except Exception as exc:  # never leave a task stuck in running
            with db.get_db() as conn:
                db.update_task_status(conn, task_id, "failed", f"worker_error:{type(exc).__name__}"[:200])


async def run_room_queue(orchestrator: RoomOrchestrator) -> None:
    """Per-room FIFO with a global running cap of three tasks."""
    active: dict[str, asyncio.Task] = {}
    while True:
        with db.get_db() as conn:
            pending = db.get_active_tasks(conn)
        for room_id in {task["room_id"] for task in pending}:
            current = active.get(room_id)
            if current is not None and not current.done():
                continue
            active[room_id] = asyncio.create_task(_process_room_queue(orchestrator, room_id))
        await asyncio.sleep(0.5)
