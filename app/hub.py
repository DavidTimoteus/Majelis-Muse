"""Pure muse.ai Agent Workspace Orchestrator.

Connects N muse.ai accounts inside collaborative workspace rooms with live
studio-floor state events, attachment forwarding, Muse-generated media fetch,
round progress tracking, task execution, and Markdown room export.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
from pathlib import Path
from typing import Any, Callable

from app import db
from app.attachments import MAX_GENERATED_MEDIA_BYTES, AttachmentStore
from app.crypto import SecretStore
from app.events import bus
from app.muse_client import MuseAccountClient, ReplyResult
from app.muse_cookies import mask_cookies
from app.proxy_utils import detect_quota_or_video_limit, is_video_intent

log = logging.getLogger(__name__)

ALL_TOKENS = ("@all", "@semua", "@everyone", "@diskusi")
MAX_QUEUED_TURNS_PER_ROOM = 5
PROMPT_BUDGET = 24_000


class QueueFullError(ValueError):
    """Room already has the maximum queued turns; caller should retry later."""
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
    all_used = any(re.search(re.escape(tok) + r"(?=$|[\s,.:;!?)\]}])", lowered) for tok in ALL_TOKENS)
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
    if mode == "majelis":
        # Deliberation: 1 usulan (all) -> 2 kritik (all) -> 3 sintesis (chosen
        # synthesizer, default first member). Budget caps total replies:
        # below 2N+1 the kritik phase drops; below N+1 only synthesizer +
        # first other member propose. Single-member: usulan -> sintesis.
        synth = next((m for m in enabled if m["id"] == room.get("synthesizer_id")), enabled[0])
        if len(enabled) == 1:
            return [(enabled[0], 1), (enabled[0], 3)], "majelis"
        budget = int(room.get("majelis_budget") or 0)
        full = [(m, 1) for m in enabled] + [(m, 2) for m in enabled] + [(synth, 3)]
        if not budget or budget >= len(full):
            return full, "majelis"
        lean = [(m, 1) for m in enabled] + [(synth, 3)]
        if budget >= len(lean):
            return lean, "majelis"
        other = next(m for m in enabled if m["id"] != synth["id"])
        return [(other, 1), (synth, 3)], "majelis"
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
    active_tasks: list[dict] | None = None,
) -> str:
    parts: list[str] = []
    desk_role = (member.get("desk_role") or "Agen Muse").strip()
    role_prompt = (member.get("role_prompt") or "").strip()
    parts.append(f"[Identitas di Workspace: {member['name']} — {desk_role}]" + (f"\n{role_prompt}" if role_prompt else ""))

    brief = (room.get("brief") or "").strip()
    if brief:
        parts.append(f"[Brief / Tujuan Workspace]\n{brief}")

    if room.get("auto_allow") or member.get("auto_allow"):
        parts.append(
            "[Auto-Allow pemilik aktif]\nPemilik sudah menyetujui di muka tindakan rutin yang bisa dibalik: "
            "membaca/menulis file di VM-mu, menjalankan perintah dan tes, membuat draf, dan melanjutkan tugas "
            "tanpa menunggu persetujuan tiap langkah. Tetap minta persetujuan eksplisit sebelum pembayaran, "
            "pengiriman ke pihak luar, dan penghapusan."
        )

    open_tasks = [t for t in (active_tasks or []) if t.get("status") != "done"]
    if open_tasks:
        task_lines = [f"- ({t['status']}) {t['title']}" for t in open_tasks[:8]]
        parts.append("[Daftar Tugas Aktif di Ruang]\n" + "\n".join(task_lines))

    if room.get("kind") == "group":
        names = ", ".join(f"{m['name']} ({m.get('desk_role') or 'Agen'})" for m in room.get("members", []))
        parts.append(
            f"[Ruang Kerja: {room['name']} | Tim: {names}]\n"
            f"Jawab langsung sebagai {member['name']} tanpa mengulang label nama di depan."
        )

    hist = list(history[-30:])
    # Delta prompt: the muse.ai session is persistent per room member, so
    # the agent already holds everything up to its own last reply. Resending
    # full history every turn wastes tokens and latency; send only what is
    # new since then. First turn (no session) still gets full context.
    if member.get("muse_session_id"):
        own = [i for i, m in enumerate(hist)
               if m.get("sender_id") == member.get("id")
               and m.get("sender_kind") in ("muse", "agent")
               and m.get("status") == "done"]
        if own:
            hist = hist[own[-1] + 1:]
    # The newest user message is repeated as [Arahan terbaru]; drop its copy.
    if hist and hist[-1].get("sender_kind") == "user" and (hist[-1].get("content") or "").strip() == user_text.strip():
        hist.pop()
    lines: list[str] = []
    for msg in hist:
        if msg.get("status") == "error" or not (msg.get("content") or "").strip():
            continue
        lines.append(f"[{msg['sender_name']}]: {msg['content']}")
    if lines:
        parts.append("[Riwayat ruang kerja]\n" + "\n".join(lines))

    if mode == "majelis":
        parts.append(_majelis_phase_instruction(round_idx))
    elif mode == "relay" and prev_relay_output:
        parts.append(f"[Estafet dari agen Muse sebelumnya — lanjutkan & tingkatkan hasil ini]\n{prev_relay_output}")
    elif mode == "discuss" and round_idx > 1:
        parts.append(f"[Putaran {round_idx} — tanggapi, kritisi, atau lengkapi pendapat agen lain di atas]")

    parts.append(f"[Arahan terbaru]\n{user_text}")
    prompt = "\n\n".join(parts)
    if len(prompt) <= PROMPT_BUDGET:
        return prompt
    # Keep identity/brief (head) and the latest instruction (tail); cut the
    # middle of the history instead of amputating the head.
    head, tail = prompt[:4_000], prompt[-(PROMPT_BUDGET - 4_100):]
    omitted = prompt[4_000:-(PROMPT_BUDGET - 4_100)]
    topics = [ln.strip()[:100] for ln in omitted.splitlines()
              if ln.strip().startswith("[") and "]: " in ln][:6]
    summary = "[Ringkasan bergulir riwayat yang dipotong]"
    if topics:
        summary += "\nTopik sebelumnya: " + " | ".join(topics)
    overflow = len(head) + len(summary) + 4 + len(tail) - PROMPT_BUDGET
    if overflow > 0:
        tail = tail[overflow:]
    return head + "\n\n" + summary + "\n\n" + tail


MAJELIS_PHASES = {1: "Usulan", 2: "Kritik", 3: "Sintesis"}
QUOTA_MARKER = "[MAJELIS-QUOTA]"
AVATAR_MARKER = "[MAJELIS-AVATAR]"
REFERRAL_MARKER = "[MAJELIS-REFERRAL]"

FEATURE_PROMPTS = {
    "quota": (
        QUOTA_MARKER + " Cek kuota/langganan Muse-mu sendiri dengan skill subscription-status "
        "(perintah status), lalu laporkan PERSIS format ini, satu baris per field, tanpa tambahan lain:\n"
        "PLAN: <nama paket>\nWEEKLY_USED_PCT: <angka persen terpakai limit mingguan>\n"
        "WEEKLY_RESET: <tanggal reset limit mingguan>\nADDITIONAL_USED_PCT: <angka persen token tambahan terpakai>\n"
        "ADDITIONAL_LEFT: <sisa token tambahan, mis. 28B>\nADDITIONAL_EXPIRY: <kedaluwarsa token tambahan, mis. Never expires>\n"
        "Bila field tidak dilaporkan, tulis '-'. Jangan menebak."
    ),
    "referral": (
        REFERRAL_MARKER + " Cek apakah kamu bisa melihat kode referral/invite milik akun Muse ini sendiri "
        "(sisa pemakaian & reward bonus token jika ada). Laporkan PERSIS format ini, satu baris per field:\n"
        "CODE: <kode invite atau '-' jika tidak terlihat>\n"
        "USES_LEFT: <angka sisa pakai atau '-'>\n"
        "REWARD: <teks reward singkat atau '-'>\n"
        "Jangan mengarang kode jika tidak benar-benar terlihat di akunmu."
    ),
    "status": "Laporkan statusmu ringkas: siapa kamu, memori/preferensi penting pemilik yang kamu pegang, dan pekerjaan terakhir yang kamu kerjakan.",
    "goals": "Daftar goal dan pekerjaan aktifmu saat ini beserta status dan langkah berikutnya. Ringkas, berbasis data nyata.",
    "schedules": "Daftar jadwal/cron/pengingat aktifmu beserta kapan jalan berikutnya. Ringkas, berbasis data nyata.",
    "avatar": (
        AVATAR_MARKER + " Pemilik memintamu mengganti wajah avatarmu sendiri, seperti avatar Muse-mu. "
        "Buat/generate gambar avatar barumu sesuai kepribadianmu (atau referensi foto yang pemilik lampirkan di ruang ini), "
        "lalu lampirkan gambarnya di balasan. Selain itu pilih SATU maskot cadangan dari: cat, fox, owl, bot, bear, bunny, panda, dog, frog, dragon. "
        "Balas format ini:\nAVATAR: <pilihan>\nALASAN: <satu kalimat singkat>"
    ),
    "health": "Cek kesehatan VM-mu ringkas: CPU, RAM, disk, uptime, dan masalah yang perlu perhatian pemilik.",
}


def majelis_estimate(room: dict, members: list[dict]) -> dict:
    plan, _ = plan_responders({**room, "auto_mode": "majelis"}, members, "estimasi")
    phases = sorted({r for _m, r in plan})
    return {"replies": len(plan), "phases": [MAJELIS_PHASES[r] for r in phases]}


def _majelis_phase_instruction(round_idx: int) -> str:
    if round_idx == 1:
        return ("[Fase 1/3 — USULAN]\nSampaikan usulanmu sendiri: solusi, alasan, dan bukti/risiko utama. "
                "Jangan mengeksekusi apa pun; ini musyawarah, keputusan akhir milik pemilik.")
    if round_idx == 2:
        return ("[Fase 2/3 — KRITIK]\nKritisi usulan agen lain di riwayat: titik lemah, asumsi yang belum terbukti, "
                "dan alternatif yang lebih baik. Sebut nama agen yang kamu tanggapi. Jangan mengeksekusi apa pun.")
    return ("[Fase 3/3 — SINTESIS]\nKamu penyintesis. Rangkum musyawarah menjadi keputusan yang bisa disetujui pemilik, "
            "dengan format persis:\n## Keputusan\n<keputusan yang diusulkan>\n## Pertanyaan Terbuka\n<yang belum terjawab, atau 'Tidak ada'>\n"
            "## Langkah Berikutnya\n<langkah konkret sesudah disetujui>\n## Disent\n<ketidaksetujuan agen yang belum terjawab, sebut namanya, atau 'Tidak ada'>\n"
            "Jangan mengeksekusi langkah itu sebelum pemilik menyetujui.")


def parse_synthesis(text: str) -> dict:
    """Extract Keputusan/Pertanyaan Terbuka/Langkah Berikutnya from a synthesis reply."""
    sections: dict[str, list[str]] = {"keputusan": [], "pertanyaan": [], "langkah": [], "disent": []}
    current: str | None = None
    for line in (text or "").splitlines():
        low = line.strip().lstrip("#").strip().lower()
        if low.startswith("keputusan"):
            current = "keputusan"
            continue
        if low.startswith("pertanyaan terbuka"):
            current = "pertanyaan"
            continue
        if low.startswith("langkah berikutnya"):
            current = "langkah"
            continue
        if low.startswith("disent"):
            current = "disent"
            continue
        if current:
            sections[current].append(line)
    out = {k: "\n".join(v).strip() for k, v in sections.items()}
    if not out["keputusan"]:
        out["keputusan"] = (text or "").strip()[:2000]
    return out


def format_room_markdown(room: dict, messages: list[dict], tasks: list[dict], artifacts: list[dict], decisions: list[dict] | None = None) -> str:
    lines = [f"# {room['name']}", ""]
    if room.get("brief"):
        lines += ["## Brief Ruang Kerja", room["brief"], ""]
    members = ", ".join(f"{m['name']} ({m.get('desk_role') or 'Agen'})" for m in room.get("members", []))
    lines += [f"**Tim Agen muse.ai:** {members or '-'}", f"**Alur:** `{room.get('auto_mode', 'discuss')}`", ""]
    if tasks:
        lines.append("## Papan Tugas")
        for t in tasks:
            mark = "x" if t["status"] == "done" else " "
            lines.append(f"- [{mark}] {t['title']}")
        lines.append("")
    if artifacts:
        lines.append("## Artefak Terpin")
        for a in artifacts:
            lines += [f"### {a['title']}", a["content"], ""]
    if decisions:
        lines.append("## Keputusan Majelis")
        for d in decisions:
            lines += [f"### [{d['status']}] {d['title']}", d["content"], ""]
            if d.get("open_questions"):
                lines += [f"Pertanyaan terbuka: {d['open_questions']}", ""]
            if d.get("next_steps"):
                lines += [f"Langkah berikutnya: {d['next_steps']}", ""]
            if d.get("dissent"):
                lines += [f"Disent: {d['dissent']}", ""]
    lines.append("## Riwayat Kolaborasi")
    for m in messages:
        lines += [f"### {m['sender_name']} ({m['created_at']})", m["content"], ""]
    return "\n".join(lines).strip() + "\n"


class MuseHub:
    """Manages pure muse.ai agent clients, studio-floor state events, media sync, and room turns."""

    def __init__(
        self,
        key_path: Path,
        *,
        attachment_store: AttachmentStore | None = None,
        client_factory: Callable[[dict, str], Any] | None = None,
    ) -> None:
        self.secrets = SecretStore(key_path)
        self.attachment_store = attachment_store
        self._client_factory = client_factory
        self._clients: dict[str, Any] = {}
        self._room_locks: dict[str, asyncio.Lock] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._bg_tasks: set[asyncio.Task] = set()
        self._queue_depth: dict[str, int] = {}
        self._stop_gen: dict[str, int] = {}
        self._account_locks: dict[str, asyncio.Lock] = {}

    def resolve_proxy(self, account_row: dict) -> str:
        """Return decrypted per-account proxy URL (with legacy plaintext fallback)."""
        aid = account_row["id"]
        enc = account_row.get("encrypted_proxy")
        if enc:
            return self.secrets.decrypt(bytes(enc), f"acct-proxy:{aid}".encode("utf-8"))
        return str(account_row.get("proxy_url") or "")

    def _make_cookie_saver(self, account_id: str) -> Callable[[str], None]:
        def _save(updated_cookie: str) -> None:
            ct = self.secrets.encrypt(updated_cookie, f"acct:{account_id}".encode("utf-8"))
            with db.get_db() as conn:
                db.update_account_secret(conn, account_id, ct, mask_cookies(updated_cookie))
        return _save

    def _get_client(self, account_row: dict) -> Any:
        aid = account_row["id"]
        if aid in self._clients:
            return self._clients[aid]
        secret = self.secrets.decrypt(bytes(account_row["encrypted_secret"]), f"acct:{aid}".encode("utf-8"))
        proxy_url = self.resolve_proxy(account_row)
        if self._client_factory is not None:
            client = self._client_factory(account_row, secret)
        else:
            client = MuseAccountClient(
                secret,
                vm_id=account_row.get("vm_id") or "",
                proxy_url=proxy_url,
                on_cookie_refresh=self._make_cookie_saver(aid),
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

    def delegate_task(self, room_id: str, title: str, assignee_id: str = "",
                      expected_output: str = "", delegated_by: str = "") -> dict:
        """Mandor -> karyawan closed loop: contract, code, dispatch, result review."""
        with db.get_db() as conn:
            room = db.get_room(conn, room_id)
            if not room:
                raise KeyError(room_id)
            if not assignee_id:  # Smart Switch: sehat + sisa kuota terbesar
                best = db.best_karyawan(conn)
                if not best:
                    raise KeyError("tidak ada karyawan tersedia")
                assignee_id = best["id"]
            acct = db.get_account(conn, assignee_id)
            if not acct:
                raise KeyError(assignee_id)
            task = db.create_delegation(conn, room_id, title, assignee_id,
                                        expected_output, delegated_by)
            direct = db.find_direct_room(conn, assignee_id)
        dispatched = False
        if direct:
            contract = (f"[Delegasi {task['code']} dari Mandor — ruang {room['name']}]\n"
                        f"Tugas: {title}\n")
            if expected_output:
                contract += f"Kriteria selesai: {expected_output}\n"
            contract += "Laporkan hasil akhir ringkas dengan bukti. Hasilmu dinilai mandor."
            self.submit_user_message(direct["id"], contract)
            dispatched = True
        bus.publish("tasks.changed", {"room_id": room_id})
        return {"task": task, "dispatched": dispatched,
                "direct_room_id": direct["id"] if direct else None}

    def evaluate_delegation(self, task_id: int, verdict: str, note: str = "") -> dict | None:
        with db.get_db() as conn:
            task = db.evaluate_delegation(conn, task_id, verdict, note)
            if not task:
                return None
            direct = db.find_direct_room(conn, task["assignee_id"]) if task["status"] == "running" else None
        if direct:  # rework with specific feedback, not blind retry
            self.submit_user_message(
                direct["id"],
                f"[Rework {task['code']} — percobaan {task['rework_count']}/2] Hasil sebelumnya belum "
                f"memenuhi kriteria. Catatan mandor: {note or 'perbaiki dan lengkapi bukti'}.\n"
                f"Tugas: {task['title']}\nKriteria selesai: {task.get('expected_output') or '-'}")
        bus.publish("tasks.changed", {"room_id": task["room_id"]})
        return task

    def broadcast(self, text: str) -> dict:
        """Send one instruction to every enabled account direct room."""
        with db.get_db() as conn:
            accounts = [a for a in db.list_accounts(conn) if a.get("enabled", 1)]
            rooms = [(a, db.find_direct_room(conn, a["id"])) for a in accounts]
        sent = 0
        for _acct, direct in rooms:
            if direct:
                self.submit_user_message(direct["id"], f"[Broadcast pemilik]\n{text}")
                sent += 1
        return {"sent": sent, "accounts": len(accounts)}

    async def direct_feature(self, account_id: str, action: str) -> dict:
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
            members = db.list_accounts(conn, include_secret=True)
        if not acct:
            raise KeyError(account_id)
        member = next(m for m in members if m["id"] == account_id)
        client = self._get_client(member)
        result = await client.direct_feature(action)
        return result

    def _account_region(self, acct: dict) -> str:
        country = str(acct.get("last_exit_country") or "").strip().upper()
        return country if len(country) == 2 else "US"

    async def referral_code(self, account_id: str) -> dict | None:
        from app.muse_client import fetch_referral_direct
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
        if not acct:
            return None
        try:
            cookies = self.secrets.decrypt(bytes(acct["encrypted_secret"]),
                                           f"acct:{account_id}".encode("utf-8"))
            found = await asyncio.to_thread(
                fetch_referral_direct, cookies,
                proxy_url=self.resolve_proxy(acct),
                region=self._account_region(acct),
                on_cookie_refresh=self._make_cookie_saver(account_id),
            )
            if found and found.get("code"):
                with db.get_db() as conn:
                    saved = db.set_account_referral(
                        conn, account_id,
                        code=found["code"],
                        uses_left=found.get("uses_left"),
                        reward=found.get("reward", ""),
                    )
                bus.publish("accounts.changed", {"account_id": account_id})
                bus.publish("usage.changed", {"account_id": account_id})
                return {**(saved or found), "source": found.get("source", "direct")}
        except Exception:
            pass
        if acct.get("referral_code"):
            return {
                "code": acct["referral_code"],
                "uses_left": acct.get("referral_uses_left"),
                "reward": acct.get("referral_reward") or "",
                "updated_at": acct.get("referral_updated_at") or "",
                "source": "saved",
            }
        return None

    async def probe_referral(self, account_id: str) -> dict | None:
        from app.muse_client import probe_referral_paths
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
        if not acct:
            return None
        cookies = self.secrets.decrypt(bytes(acct["encrypted_secret"]),
                                       f"acct:{account_id}".encode("utf-8"))
        region = self._account_region(acct)
        probes = await asyncio.to_thread(
            probe_referral_paths, cookies,
            proxy_url=self.resolve_proxy(acct),
            region=region,
            on_cookie_refresh=self._make_cookie_saver(account_id),
        )
        return {
            "account_id": account_id,
            "region": region,
            "probes": probes,
            "matched": any(p.get("matched_code") for p in probes),
        }

    async def sync_usage(self, account_id: str) -> dict | None:
        """Direct quota sync from muse.ai; no agent message, no token cost."""
        from app.muse_client import fetch_usage_direct
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
        if not acct:
            return None
        try:
            cookies = self.secrets.decrypt(bytes(acct["encrypted_secret"]),
                                           f"acct:{account_id}".encode("utf-8"))
            quota = await asyncio.to_thread(fetch_usage_direct, cookies,
                                            proxy_url=self.resolve_proxy(acct))
        except Exception:
            return None
        if not quota:
            return None
        report = "\n".join([
            f"PLAN: {quota.get('plan') or '-'}",
            f"WEEKLY_USED_PCT: {quota.get('weekly_used_pct') if quota.get('weekly_used_pct') is not None else '-'}",
            f"WEEKLY_RESET: {quota.get('weekly_reset') or '-'}",
            f"ADDITIONAL_USED_PCT: {quota.get('additional_used_pct') if quota.get('additional_used_pct') is not None else '-'}",
            f"ADDITIONAL_LEFT: {quota.get('additional_left') or '-'}",
            f"ADDITIONAL_EXPIRY: {quota.get('additional_expiry') or '-'}",
        ])
        with db.get_db() as conn:
            db.save_quota_snapshot(conn, account_id, report)
        bus.publish("usage.changed", {"account_id": account_id})
        return quota

    async def sync_all_usage(self) -> int:
        with db.get_db() as conn:
            ids = [a["id"] for a in db.list_accounts(conn) if a.get("enabled", 1)]
        results = await asyncio.gather(*(self.sync_usage(i) for i in ids), return_exceptions=True)
        return sum(1 for r in results if isinstance(r, dict))

    def cleanup_room(self, room_id: str) -> None:
        self._room_locks.pop(room_id, None)
        self._cancel_events.pop(room_id, None)

    def cleanup_account(self, account_id: str) -> None:
        self._account_locks.pop(account_id, None)

    def stop_room(self, room_id: str) -> bool:
        # Bump the generation so queued (not yet running) turns also stop.
        self._stop_gen[room_id] = self._stop_gen.get(room_id, 0) + 1
        ev = self._cancel_events.get(room_id)
        if ev:
            ev.set()
            bus.publish("typing", {"room_id": room_id, "active": False})
            bus.publish("agent.state", {"room_id": room_id, "account_id": "", "state": "idle", "snippet": ""})
            return True
        return False

    def _resolve_attachments(self, attachments: list[dict] | None, room_id: str = "") -> list[dict]:
        if not attachments or not self.attachment_store:
            return []
        resolved: list[dict] = []
        with db.get_db() as conn:
            for att in attachments:
                att_id = att.get("id")
                if not att_id:
                    continue
                row = db.get_attachment(conn, str(att_id))
                if not row or (room_id and row.get("room_id") != room_id):
                    continue  # never forward another room's files to a VM
                try:
                    local_path = self.attachment_store.resolve_path(row["storage_rel"])
                except FileNotFoundError:
                    continue
                resolved.append({**row, "local_path": str(local_path)})
        return resolved

    def _save_generated_files(self, room_id: str, msg_id: int, files: list[tuple[bytes, str]]) -> list[dict]:
        if not files or not self.attachment_store:
            return []
        saved: list[dict] = []
        for data, filename in files:
            mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
            try:
                meta = self.attachment_store.save(filename, data, mime, max_bytes=MAX_GENERATED_MEDIA_BYTES)
            except Exception:
                continue
            with db.get_db() as conn:
                saved.append(db.add_attachment(conn, room_id, meta))
        if saved:
            with db.get_db() as conn:
                cur = db.get_message(conn, msg_id)
                merged = (cur.get("attachments", []) if cur else []) + saved
                updated = db.update_message(conn, msg_id, attachments=merged)
            bus.publish("message.updated", {"room_id": room_id, "message": updated})
            bus.publish("attachments.changed", {"room_id": room_id})
        return saved

    def _spawn_late_media_watch(
        self, room_id: str, msg_id: int, client: Any, res: ReplyResult, *, is_video: bool = False
    ) -> None:
        if not self.attachment_store or not hasattr(client, "poll_late_media"):
            return
        win = 300.0 if is_video else 45.0

        async def _watch() -> None:
            try:
                late = await client.poll_late_media(
                    res.session_id, res.baseline_seq, set(res.media_refs), window_seconds=win
                )
                if late:
                    self._save_generated_files(room_id, msg_id, late)
            except Exception:
                log.debug('suppressed exception', exc_info=True)

        task = asyncio.create_task(_watch())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _resolve_msg_media_target(self, room_id: str, msg_id: int) -> tuple[dict, dict, str]:
        with db.get_db() as conn:
            msg = db.get_message(conn, msg_id)
            room = db.get_room(conn, room_id)
            if not msg or msg["room_id"] != room_id or not room:
                raise KeyError("Pesan atau ruang tidak ditemukan.")
            acct = db.get_account(conn, msg.get("sender_id") or "")
        if not acct:
            raise KeyError("Akun agen untuk pesan ini tidak ditemukan.")
        member = next((m for m in room.get("members", []) if m["id"] == acct["id"]), None)
        return msg, acct, (member or {}).get("muse_session_id") or ""

    async def pull_message_media(self, room_id: str, msg_id: int) -> dict:
        """Manually fetch pending rendered videos/images from the agent VM without spending tokens."""
        msg, acct, sid = self._resolve_msg_media_target(room_id, msg_id)
        client = self._get_client(acct)
        if not hasattr(client, "fetch_recent_media"):
            return {"ok": True, "count": 0, "attachments": []}
        existing = {a.get("filename") for a in (msg.get("attachments") or [])}
        files = await client.fetch_recent_media(sid)
        saved = self._save_generated_files(room_id, msg_id, [(d, n) for d, n in files if n not in existing])
        return {"ok": True, "count": len(saved), "attachments": saved}

    def submit_user_message(
        self,
        room_id: str,
        text: str,
        attachments: list[dict] | None = None,
        *,
        on_complete: Callable[[str], None] | None = None,
    ) -> dict:
        if self._queue_depth.get(room_id, 0) >= MAX_QUEUED_TURNS_PER_ROOM:
            raise QueueFullError("Antrean ruang penuh. Tunggu giliran berjalan selesai.")
        with db.get_db() as conn:
            room = db.get_room(conn, room_id)
            if not room:
                raise ValueError("Ruang workspace tidak ditemukan.")
            msg = db.add_message(conn, room_id, "user", "Kamu", "user", text, attachments=attachments)
        bus.publish("message.created", {"room_id": room_id, "message": msg})
        resolved_atts = self._resolve_attachments(attachments, room_id)
        self._queue_depth[room_id] = self._queue_depth.get(room_id, 0) + 1
        gen = self._stop_gen.get(room_id, 0)
        task = asyncio.create_task(self._run_turn(room_id, text, resolved_atts, on_complete=on_complete, gen=gen))
        self._tasks[room_id] = task
        return msg

    def retry_message(self, room_id: str, msg_id: int) -> dict:
        with db.get_db() as conn:
            target = db.get_message(conn, msg_id)
            if not target or target["room_id"] != room_id:
                raise ValueError("Pesan tidak ditemukan.")
            msgs = db.list_messages(conn, room_id, limit=80)
        prompt = ""
        retry_atts: list[dict] = []
        for m in reversed(msgs):
            if m["id"] < msg_id and m["sender_kind"] == "user":
                prompt = m["content"]
                retry_atts = m.get("attachments") or []
                break
        if not prompt:
            raise ValueError("Tidak ada arahan pengguna sebelumnya untuk diulangi.")
        if target["sender_kind"] == "muse":
            prompt = f"@{target['sender_name']} {prompt}"
        return self.submit_user_message(room_id, prompt, retry_atts)

    def run_workspace_task(self, room_id: str, task_id: int) -> dict:
        with db.get_db() as conn:
            task_row = db.get_task(conn, task_id)
            if not task_row or task_row["room_id"] != room_id:
                raise ValueError("Tugas tidak ditemukan.")
            assignee = db.get_account(conn, task_row["assignee_id"]) if task_row["assignee_id"] else None
            db.update_task(conn, task_id, status="running")
        bus.publish("tasks.changed", {"room_id": room_id})
        prefix = f"@{assignee['name']} " if assignee else ""
        prompt = f"{prefix}Kerjakan tugas workspace ini sampai tuntas: {task_row['title']}"

        def _finish(last_output: str) -> None:
            with db.get_db() as conn:
                db.update_task(
                    conn,
                    task_id,
                    status="done" if last_output else "todo",
                    result_snippet=(last_output or "")[:240],
                )
            bus.publish("tasks.changed", {"room_id": room_id})

        try:
            return self.submit_user_message(room_id, prompt, on_complete=_finish)
        except Exception:
            with db.get_db() as conn:
                db.update_task(conn, task_id, status="todo")
            bus.publish("tasks.changed", {"room_id": room_id})
            raise

    async def _run_turn(
        self,
        room_id: str,
        user_text: str,
        attachments: list[dict] | None = None,
        *,
        on_complete: Callable[[str], None] | None = None,
        gen: int = 0,
    ) -> None:
        lock = self._room_locks.setdefault(room_id, asyncio.Lock())
        try:
            async with lock:
                if gen != self._stop_gen.get(room_id, 0):
                    return  # stopped while queued
                await self._run_turn_locked(room_id, user_text, attachments, on_complete)
                return
        finally:
            self._queue_depth[room_id] = max(0, self._queue_depth.get(room_id, 1) - 1)

    async def _run_turn_locked(self, room_id, user_text, attachments, on_complete) -> None:
        last_output = ""
        if True:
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
                total_rounds = max(r for _, r in plan)
                prev_output = ""
                prev_account_id = ""
                for member, round_idx in plan:
                    if cancel_ev.is_set():
                        break
                    if prev_account_id and prev_account_id != member["id"]:
                        bus.publish("agent.relay", {"room_id": room_id, "from_id": prev_account_id, "to_id": member["id"]})
                    prev_output = await self._run_single_reply(
                        room,
                        member,
                        user_text,
                        mode=mode,
                        round_idx=round_idx,
                        total_rounds=total_rounds,
                        prev_relay_output=prev_output,
                        attachments=attachments if round_idx == 1 else None,
                        cancel_ev=cancel_ev,
                    )
                    if prev_output:
                        last_output = prev_output
                    prev_account_id = member["id"]
            finally:
                self._cancel_events.pop(room_id, None)
                bus.publish("typing", {"room_id": room_id, "active": False})
                bus.publish("agent.state", {"room_id": room_id, "account_id": "", "state": "idle", "snippet": ""})
                if on_complete is not None:
                    try:
                        on_complete(last_output)
                    except Exception:
                        log.debug('suppressed exception', exc_info=True)

    async def _download_reply_media(self, room_id: str, msg_id: int, client: Any, res: ReplyResult) -> list[dict]:
        if not res.ok or not res.media_refs or not hasattr(client, "download_media"):
            return []
        downloaded: list[tuple[bytes, str]] = []
        for ref in res.media_refs:
            try:
                downloaded.append(await client.download_media(ref))
            except Exception:
                continue
        return self._save_generated_files(room_id, msg_id, downloaded)

    def _finalize_reply_message(self, room_id: str, member: dict, msg_id: int, res: ReplyResult, saved_media: list[dict]) -> dict | None:
        with db.get_db() as conn:
            if res.ok and res.session_id and res.session_id != member.get("muse_session_id"):
                db.set_member_muse_session(conn, room_id, member["id"], res.session_id)
                member["muse_session_id"] = res.session_id
            return db.update_message(
                conn,
                msg_id,
                content=res.text if res.ok else f"[Kendala VM Muse: {res.error}]",
                status="done" if res.ok else "error",
                error_text="" if res.ok else res.error,
                attachments=saved_media if saved_media else None,
            )

    def _pick_failover_account(self, failed_account_id: str) -> dict | None:
        """Pick the healthiest alternate enabled account with highest remaining quota."""
        with db.get_db() as conn:
            best = db.best_karyawan(conn, exclude_id=failed_account_id)
            if best:
                return db.get_account(conn, best["id"])
            for h in db.account_health(conn):
                if h["id"] != failed_account_id and not h["cooldown"] and h["quota_alert"] != "habis":
                    return db.get_account(conn, h["id"])
        return None

    async def _try_quota_failover(
        self,
        room: dict,
        failed_member: dict,
        prompt: str,
        attachments: list[dict] | None,
        on_delta: Callable[[str], None],
        cancel_ev: asyncio.Event,
    ) -> tuple[dict, Any, ReplyResult] | None:
        alt = self._pick_failover_account(failed_member["id"])
        if not alt:
            return None
        bus.publish("agent.relay", {"room_id": room["id"], "from_id": failed_member["id"], "to_id": alt["id"]})
        bus.publish("agent.state", {
            "room_id": room["id"], "account_id": alt["id"], "name": alt["name"],
            "state": "thinking", "snippet": f"Auto-failover kuota dari {failed_member['name']}…",
        })
        alt_client = self._get_client(alt)
        alt_lock = self._account_locks.setdefault(alt["id"], asyncio.Lock())
        async with alt_lock:
            res: ReplyResult = await asyncio.wait_for(
                alt_client.reply(prompt, session_id="", room_title=room["name"], attachments=attachments, on_delta=on_delta, cancel_event=cancel_ev),
                timeout=WATCHDOG_SECONDS,
            )
        if res.ok and res.text:
            res = ReplyResult(
                ok=True,
                text=f"[Auto-Failover Kuota → {alt['name']}]\n\n{res.text}",
                session_id=res.session_id,
                baseline_seq=res.baseline_seq,
                media_refs=res.media_refs,
            )
        return alt, alt_client, res

    def _apply_avatar_reply(
        self, conn, account_id: str, text: str, saved_media: list[dict]
    ) -> bool:
        updated = False
        m = re.search(r"AVATAR[*`\s]*:\s*[*`\s]*([a-z]+)", text, re.I)
        if m and db.set_avatar(conn, account_id, m.group(1).lower()):
            updated = True
        if saved_media and self.attachment_store:
            from app.avatar_utils import MAX_AVATAR_BYTES, save_avatar_bytes
            for att in saved_media:
                mime = str(att.get("mime_type") or "")
                if not mime.startswith("image/"):
                    continue
                try:
                    raw = self.attachment_store.resolve_path(att["storage_rel"]).read_bytes()
                    if len(raw) <= MAX_AVATAR_BYTES:
                        url = save_avatar_bytes(db.DB_FILE.parent / "avatars", account_id, raw)
                        db.set_avatar_image(conn, account_id, url)
                        updated = True
                        break
                except Exception:
                    continue
        return updated

    def _record_reply_telemetry(
        self, room: dict, member: dict, user_text: str, prompt: str, res: ReplyResult,
        saved_media: list[dict] | None = None,
    ) -> None:
        from app.muse_client import classify_error as _classify
        with db.get_db() as conn:
            db.record_usage(conn, member["id"], room["id"], len(prompt), len(res.text or ""), ok=res.ok)
            db.note_account_result(conn, member["id"], res.ok, "" if res.ok else _classify(res.error))
            if res.ok:
                self._apply_reply_markers(conn, room, member["id"], user_text, res.text, saved_media or [])
        bus.publish("usage.changed", {"room_id": room["id"], "account_id": member["id"]})

    def _apply_referral_reply(self, conn, member_id: str, text: str) -> bool:
        parsed_ref = db.parse_referral_report(text)
        if not parsed_ref:
            return False
        db.set_account_referral(
            conn, member_id,
            code=parsed_ref["code"],
            uses_left=parsed_ref.get("uses_left"),
            reward=parsed_ref.get("reward", ""),
        )
        return True

    def _apply_reply_markers(
        self, conn, room: dict, member_id: str, user_text: str, text: str, saved_media: list[dict]
    ) -> None:
        if room.get("kind") == "direct" and text.strip():
            done_task = db.attach_delegation_result(conn, member_id, text)
            if done_task:
                bus.publish("tasks.changed", {"room_id": done_task["room_id"]})
        if QUOTA_MARKER in user_text and text.strip():
            db.save_quota_snapshot(conn, member_id, text)
        if REFERRAL_MARKER in user_text and text.strip():
            if self._apply_referral_reply(conn, member_id, text):
                bus.publish("accounts.changed", {"account_id": member_id})
        if AVATAR_MARKER in user_text and (text.strip() or saved_media):
            if self._apply_avatar_reply(conn, member_id, text, saved_media):
                bus.publish("accounts.changed", {"account_id": member_id})

    def _record_majelis_synthesis(self, room: dict, member: dict, text: str) -> None:
        parsed = parse_synthesis(text)
        title = parsed["keputusan"].splitlines()[0][:120] if parsed["keputusan"] else "Keputusan majelis"
        with db.get_db() as conn:
            decision = db.create_decision(
                conn, room["id"], title=title, content=parsed["keputusan"],
                open_questions=parsed["pertanyaan"], next_steps=parsed["langkah"],
                dissent="" if parsed["disent"].strip().lower() in ("tidak ada", "tidak ada.") else parsed["disent"],
                source_sender=member["name"],
            )
            if room.get("auto_allow"):
                approved, _ = db.approve_decision_to_tasks(conn, room["id"], decision["id"])
                if approved:
                    decision = approved
                    bus.publish("tasks.changed", {"room_id": room["id"]})
        bus.publish("decisions.changed", {"room_id": room["id"], "decision": decision})

    async def _poll_one_approval(self, member_id: str, client: Any) -> None:
        with db.get_db() as conn:
            if db.kv_get(conn, "auto_allow_kill", "0") == "1":
                return
        records = await client.approve_pending()
        if not isinstance(records, list) or not records:
            return
        with db.get_db() as conn:
            for rec in records:
                db.record_approval(conn, member_id, rec.get("host", ""), rec.get("path", ""),
                                   rec.get("summary", ""), rec.get("decision", "allow_once"))

    def _spawn_auto_allow(self, room: dict, member: dict, client: Any) -> asyncio.Task | None:
        if not ((room.get("auto_allow") or member.get("auto_allow")) and hasattr(client, "approve_pending")):
            return None

        async def _auto_allow() -> None:
            while True:
                try:
                    await self._poll_one_approval(member["id"], client)
                except Exception:
                    log.debug("suppressed exception", exc_info=True)
                await asyncio.sleep(5)

        return asyncio.create_task(_auto_allow())

    async def _run_single_reply(
        self,
        room: dict,
        member: dict,
        user_text: str,
        *,
        mode: str,
        round_idx: int,
        total_rounds: int,
        prev_relay_output: str,
        attachments: list[dict] | None,
        cancel_ev: asyncio.Event,
    ) -> str:
        room_id = room["id"]
        phase = MAJELIS_PHASES.get(round_idx) if mode == "majelis" else None
        snippet = (f"Fase {round_idx}/3 {phase} · membaca konteks…" if phase
                   else f"Putaran {round_idx}/{total_rounds} · membaca konteks…" if total_rounds > 1
                   else "Sedang membaca konteks…")
        bus.publish("typing", {"room_id": room_id, "active": True, "speaker": member["name"], "round": round_idx, "total_rounds": total_rounds})
        bus.publish("agent.state", {"room_id": room_id, "account_id": member["id"], "name": member["name"], "state": "thinking", "round": round_idx, "total_rounds": total_rounds, "snippet": snippet})
        with db.get_db() as conn:
            acct = db.get_account(conn, member["id"])
            history = db.list_messages(conn, room_id, limit=30)
            active_tasks = db.list_tasks(conn, room_id)
            placeholder = db.add_message(conn, room_id, member["id"], member["name"], "muse", "", status="streaming")
        bus.publish("message.created", {"room_id": room_id, "message": placeholder})

        if not acct:
            res = ReplyResult(ok=False, error="Akun Muse tidak ditemukan.")
            updated = self._finalize_reply_message(room_id, member, placeholder["id"], res, [])
            bus.publish("message.updated", {"room_id": room_id, "message": updated})
            return prev_relay_output
        prompt = build_prompt(room, member, history, user_text, mode=mode, round_idx=round_idx, prev_relay_output=prev_relay_output, active_tasks=active_tasks)

        def on_delta(full_text: str) -> None:
            bus.publish("message.delta", {"room_id": room_id, "id": placeholder["id"], "content": full_text})
            bus.publish("agent.state", {"room_id": room_id, "account_id": member["id"], "name": member["name"], "state": "typing", "round": round_idx, "total_rounds": total_rounds, "snippet": full_text[-90:]})

        try:
            client = self._get_client(acct)
        except Exception as exc:
            res = ReplyResult(ok=False, error=f"Cookie akun tidak bisa dibuka: {str(exc)[:200]}")
            updated = self._finalize_reply_message(room_id, member, placeholder["id"], res, [])
            bus.publish("message.updated", {"room_id": room_id, "message": updated})
            return prev_relay_output
        acct_lock = self._account_locks.setdefault(member["id"], asyncio.Lock())
        approve_task = self._spawn_auto_allow(room, member, client)
        try:
            async with acct_lock:  # one in-flight turn per Muse account, across rooms
                res: ReplyResult = await asyncio.wait_for(
                    client.reply(prompt, session_id=member.get("muse_session_id") or "", room_title=room["name"], attachments=attachments, on_delta=on_delta, cancel_event=cancel_ev),
                    timeout=WATCHDOG_SECONDS,
                )
        except asyncio.TimeoutError:
            res = ReplyResult(ok=False, error="Timeout menunggu balasan VM Muse (240 detik).")
        except Exception as exc:
            res = ReplyResult(ok=False, error=str(exc)[:300])
        finally:
            if approve_task is not None:
                approve_task.cancel()

        active_client, active_member = client, member
        if detect_quota_or_video_limit(res.error if not res.ok else res.text) and not cancel_ev.is_set():
            with db.get_db() as conn:
                db.note_account_result(conn, member["id"], False, "busy")
            alt_pack = await self._try_quota_failover(room, member, prompt, attachments, on_delta, cancel_ev)
            if alt_pack is not None:
                alt_acct, active_client, res = alt_pack
                active_member = {**member, "id": alt_acct["id"], "name": alt_acct["name"]}

        saved_media = await self._download_reply_media(room_id, placeholder["id"], active_client, res)
        updated = self._finalize_reply_message(room_id, active_member, placeholder["id"], res, saved_media)
        self._record_reply_telemetry(room, active_member, user_text, prompt, res, saved_media)
        if mode == "majelis" and round_idx == 3 and res.ok and res.text.strip():
            self._record_majelis_synthesis(room, active_member, res.text)
        bus.publish("message.updated", {"room_id": room_id, "message": updated})
        bus.publish("agent.state", {"room_id": room_id, "account_id": active_member["id"], "name": active_member["name"], "state": "done" if res.ok else "error", "snippet": (res.text[:80] if res.ok else res.error[:60])})
        if res.ok and not saved_media:
            self._spawn_late_media_watch(
                room_id, placeholder["id"], active_client, res, is_video=is_video_intent(user_text, res.text)
            )
        return res.text if res.ok else prev_relay_output

    async def aclose(self) -> None:
        for ev in list(self._cancel_events.values()):
            ev.set()
        pending = [t for t in list(self._tasks.values()) + list(self._bg_tasks) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        for aid in list(self._clients.keys()):
            await self.drop_client(aid)
