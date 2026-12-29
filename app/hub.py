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

from app import db, resilience
from app.attachments import MAX_GENERATED_MEDIA_BYTES, AttachmentStore
from app.crypto import SecretStore
from app.discussion import (
    build_group_protocol_instruction,
    can_advise_in_discussion,
    can_review_qc,
    elect_single_executor,
    extract_executor_nomination,
    extract_reply_target_tag,
    find_followup_mentions,
    format_attachments_summary,
    gemini_member_duty,
    is_vm_executor_candidate,
    needs_auto_revision,
    parse_review_verdict,
    reorder_queue_for_mentions,
    wants_execution_consensus,
)
from app.events import bus
from app.muse_client import MuseAccountClient, ReplyResult
from app.muse_cookies import mask_cookies
from app.proxy_utils import detect_quota_or_video_limit, is_proxy_connect_error, is_video_intent, probe_muse_tls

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


def _default_synthesizer(enabled: list[dict]) -> dict:
    return next((m for m in enabled if m.get("org_role") == "mandor"), enabled[0])


def _plan_majelis(room: dict, enabled: list[dict]) -> list[tuple[dict, int]]:
    fallback = _default_synthesizer(enabled)
    synth = next((m for m in enabled if m["id"] == room.get("synthesizer_id")), fallback)
    if len(enabled) == 1:
        return [(enabled[0], 1), (enabled[0], 3)]
    budget = int(room.get("majelis_budget") or 0)
    full = [(m, 1) for m in enabled] + [(m, 2) for m in enabled] + [(synth, 3)]
    if not budget or budget >= len(full):
        return full
    lean = [(m, 1) for m in enabled] + [(synth, 3)]
    if budget >= len(lean):
        return lean
    other = next(m for m in enabled if m["id"] != synth["id"])
    return [(other, 1), (synth, 3)]


def plan_responders(
    room: dict, members: list[dict], text: str, *, reply_preview: dict | None = None
) -> tuple[list[tuple[dict, int]], str]:
    enabled = [m for m in members if m.get("enabled", 1)]
    if not enabled:
        return [], "none"
    if room.get("kind") == "direct":
        return [(enabled[0], 1)], "direct"

    mentioned, all_used = extract_mentions(text, enabled)
    if mentioned:
        return [(m, 1) for m in mentioned], "mention"
    speakers = [m for m in enabled if can_advise_in_discussion(m)] or enabled
    if all_used:
        rounds = 1 if len(speakers) == 1 else 2
        return [(m, r) for r in range(1, rounds + 1) for m in speakers], "discuss"
    if reply_preview and reply_preview.get("sender_kind") in ("muse", "gemini", "agent"):
        target = next((m for m in enabled if m["id"] == reply_preview.get("sender_id")), None)
        if target:
            return [(target, 1)], "reply"

    mode = room.get("auto_mode") or "none"
    if mode == "majelis":
        return _plan_majelis(room, speakers), "majelis"
    if mode == "discuss":
        rounds = 1 if len(speakers) == 1 else 2
        return [(m, r) for r in range(1, rounds + 1) for m in speakers], "discuss"
    if mode in ("all", "relay"):
        return [(m, 1) for m in speakers], mode
    return [], "none"


def _format_reply_block(reply_preview: dict | None) -> str:
    if not reply_preview:
        return ""
    r_name = reply_preview.get("sender_name") or "pesan"
    r_body = (reply_preview.get("content") or "").strip() or "(lampiran media)"
    return f'[Membalas pesan dari {r_name}]\n> "{r_body}"'


def _format_turn_instruction(mode: str, round_idx: int, prev_relay_output: str) -> str:
    if mode == "majelis":
        return _majelis_phase_instruction(round_idx)
    if mode == "relay" and prev_relay_output:
        return f"[Estafet dari agen Muse sebelumnya — lanjutkan & tingkatkan hasil ini]\n{prev_relay_output}"
    return ""


_EMOJI_SEMANTICS: dict[str, str] = {
    "👍": "setuju / lanjutkan",
    "✅": "selesai / terkonfirmasi",
    "❤️": "sangat suka / apresiasi",
    "🔥": "mantap / sangat bagus",
    "👏": "apresiasi / kerja bagus",
    "🎉": "selamat / berhasil",
    "😂": "lucu / tertawa",
    "😮": "kaget / terkesan",
    "😢": "sedih / kecewa",
    "🙏": "terima kasih / mohon bantuan",
    "🤔": "ragu / butuh penjelasan",
    "❓": "bertanya / klarifikasi",
    "👎": "kurang cocok / perlu revisi",
    "❌": "batal / salah",
}
_AGENT_REACT_RE = re.compile(r"\s*\[REACT:\s*([^\s\]]{1,8})\s*\]\s*")


def describe_reaction_emoji(emoji: str) -> str:
    return _EMOJI_SEMANTICS.get((emoji or "").strip(), "memberi tanggapan emoticon")


def extract_agent_react_tags(text: str) -> tuple[str, list[str]]:
    """Strip [REACT:emoji] tags from agent reply text and return (clean_text, emojis)."""
    found = [m.strip() for m in _AGENT_REACT_RE.findall(text or "") if m.strip()]
    if not found:
        return text, []
    clean = _AGENT_REACT_RE.sub(" ", text or "").strip()
    deduped = list(dict.fromkeys(found))[:3]
    return clean, deduped


def _format_reactions_suffix(msg: dict) -> str:
    rmap = msg.get("reactions") or {}
    if not isinstance(rmap, dict) or not rmap:
        return ""
    parts = []
    for em, actors in rmap.items():
        if isinstance(actors, list) and actors:
            who = ", ".join("Kamu" if a == "user" else str(a) for a in actors[:4])
            parts.append(f"{em}({who})")
    return f" {{Reaksi: {', '.join(parts)}}}" if parts else ""


def _format_history_entry(msg: dict) -> str:
    if msg.get("status") == "error":
        return ""
    body = (msg.get("content") or "").strip()
    att_summary = format_attachments_summary(msg.get("attachments"))
    if not body and not att_summary:
        return ""
    mid = msg.get("id")
    id_prefix = f"#{mid} " if mid is not None else ""
    att_suffix = f" [Lampiran: {att_summary}]" if att_summary else ""
    return f"[{id_prefix}{msg['sender_name']}]: {body or '(lampiran media)'}{att_suffix}{_format_reactions_suffix(msg)}"


def _build_delta_history_lines(member: dict, history: list[dict], user_text: str) -> list[str]:
    hist = list(history[-30:])
    if member.get("muse_session_id"):
        own = [i for i, m in enumerate(hist)
               if m.get("sender_id") == member.get("id")
               and m.get("sender_kind") in ("muse", "agent")
               and m.get("status") == "done"]
        if own:
            hist = hist[own[-1] + 1:]
    if hist and hist[-1].get("sender_kind") == "user" and (hist[-1].get("content") or "").strip() == user_text.strip():
        hist.pop()
    return [line for msg in hist if (line := _format_history_entry(msg))]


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
    reply_preview: dict | None = None,
    total_rounds: int = 1,
    active_media_summary: str = "",
    want_exec: bool = False,
    executor_name: str = "",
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
        proto = build_group_protocol_instruction(
            mode,
            round_idx,
            total_rounds,
            member=member,
            room_members=room.get("members", []),
            active_media_summary=active_media_summary,
            want_exec=want_exec,
            executor_name=executor_name,
        )
        if proto:
            parts.append(proto)

    lines = _build_delta_history_lines(member, history, user_text)
    if lines:
        parts.append("[Riwayat ruang kerja]\n" + "\n".join(lines))

    turn_inst = _format_turn_instruction(mode, round_idx, prev_relay_output)
    if turn_inst:
        parts.append(turn_inst)

    reply_block = _format_reply_block(reply_preview)
    if reply_block:
        parts.append(reply_block)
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
SYSTEM_SESSION_TITLE = "Majelis · Sync & Utilitas"

FEATURE_PROMPTS = {
    "quota": (
        QUOTA_MARKER + " Jalankan skill subscription-status (perintah status) SEKARANG. "
        "Jangan tulis pesan pembuka seperti 'Saya akan cek...' atau 'Checking...'. "
        "Kirim SATU balasan final berisi PERSIS 6 baris berikut tanpa tambahan kalimat lain:\n"
        "PLAN: <nama paket atau Free jika tidak berlangganan>\n"
        "WEEKLY_USED_PCT: <angka persen terpakai limit mingguan>\n"
        "WEEKLY_RESET: <tanggal reset limit mingguan>\n"
        "ADDITIONAL_USED_PCT: <angka persen token tambahan terpakai>\n"
        "ADDITIONAL_LEFT: <sisa token tambahan dalam satuan Inggris: gunakan B untuk Miliar/Billion atau M untuk Juta/Million; mis. '7B' bukan '7 M token'>\n"
        "ADDITIONAL_EXPIRY: <kedaluwarsa token tambahan atau '-' jika tidak disebutkan>\n"
        "Bila field tidak dilaporkan, tulis '-'. Jangan menebak atau menerjemahkan B (Billion/Miliar) menjadi M."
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
        self._client_last_used: dict[str, float] = {}
        self._session_cache: dict[str, tuple[float, dict]] = {}
        self.max_open_tunnels: int = 10
        self._media_watch_sem: asyncio.Semaphore = asyncio.Semaphore(3)
        self._quota_watch_sem: asyncio.Semaphore = asyncio.Semaphore(4)
        self._warm_at: dict[str, float] = {}
        self._reaction_timers: dict[tuple[str, int], asyncio.Task] = {}
        self._room_locks: dict[str, asyncio.Lock] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._bg_tasks: set[asyncio.Task] = set()
        self._queue_depth: dict[str, int] = {}
        self._stop_gen: dict[str, int] = {}
        self._account_locks: dict[str, asyncio.Lock] = {}
        self._delivered_attachments: set[tuple[str, str, str]] = set()

    def resolve_proxy(self, account_row: dict) -> str:
        """Return decrypted per-account proxy URL (with legacy plaintext fallback)."""
        aid = account_row["id"]
        enc = account_row.get("encrypted_proxy")
        if enc:
            return self.secrets.decrypt(bytes(enc), f"acct-proxy:{aid}".encode("utf-8"))
        return str(account_row.get("proxy_url") or "")

    def resolve_sso_jar(self, account_row: dict) -> list[dict[str, Any]]:
        enc = account_row.get("encrypted_sso_jar")
        if not enc:
            return []
        try:
            import json as _j
            from app.muse_cookies import normalize_sso_jar
            data = _j.loads(self.secrets.decrypt(bytes(enc), f"acct-jar:{account_row['id']}".encode("utf-8")))
            return normalize_sso_jar(data) if isinstance(data, list) else []
        except Exception:
            return []

    def profile_dir_for_account(self, account_id: str) -> Path:
        safe = re.sub(r"[^a-zA-Z0-9_-]", "_", str(account_id or "default"))[:64]
        return db.DB_FILE.parent / "browser_profiles" / safe

    def _make_cookie_saver(self, account_id: str) -> Callable[[str], None]:
        def _save(updated_cookie: str) -> None:
            ct = self.secrets.encrypt(updated_cookie, f"acct:{account_id}".encode("utf-8"))
            with db.get_db() as conn:
                db.update_account_secret(conn, account_id, ct, mask_cookies(updated_cookie))
        return _save

    def _make_sso_saver(self, account_id: str) -> Callable[[str, list[dict[str, Any]]], None]:
        def _save(updated_cookie: str, updated_jar: list[dict[str, Any]]) -> None:
            import json as _j
            ct = self.secrets.encrypt(updated_cookie, f"acct:{account_id}".encode("utf-8"))
            ct_jar = (
                self.secrets.encrypt(_j.dumps(updated_jar, ensure_ascii=False), f"acct-jar:{account_id}".encode("utf-8"))
                if updated_jar else None
            )
            with db.get_db() as conn:
                db.update_account_secret(conn, account_id, ct, mask_cookies(updated_cookie))
                if ct_jar is not None:
                    db.update_account_sso_jar(conn, account_id, ct_jar)
        return _save

    def _evict_idle_clients_if_needed(self, *, keep_id: str) -> None:
        """Bound warm Noise-XX tunnels via LRU eviction when managing many accounts."""
        while len(self._clients) >= self.max_open_tunnels:
            candidates = [
                (self._client_last_used.get(cid, 0.0), cid)
                for cid in list(self._clients.keys())
                if cid != keep_id and not (self._account_locks.get(cid) and self._account_locks[cid].locked())
            ]
            if not candidates:
                break
            _ts, victim_id = min(candidates)
            victim = self._clients.pop(victim_id, None)
            self._client_last_used.pop(victim_id, None)
            if victim and hasattr(victim, "close"):
                try:
                    loop = asyncio.get_running_loop()
                    task = loop.create_task(victim.close())
                    self._bg_tasks.add(task)
                    task.add_done_callback(self._bg_tasks.discard)
                except RuntimeError:
                    pass

    def get_cached_session_info(self, account_id: str, *, ttl: float = 900.0) -> dict | None:
        import time as _t
        hit = self._session_cache.get(account_id)
        if not hit:
            return None
        ts, data = hit
        if (_t.monotonic() - ts) > ttl:
            self._session_cache.pop(account_id, None)
            return None
        return data

    def put_cached_session_info(self, account_id: str, info: dict) -> None:
        import time as _t
        self._session_cache[account_id] = (_t.monotonic(), dict(info or {}))

    def invalidate_session_cache(self, account_id: str) -> None:
        self._session_cache.pop(account_id, None)

    def _record_breaker_outcome(self, conn, account_id: str, ok: bool, error_text: str = "") -> tuple[dict, dict | None]:
        """Update persistent 3-state circuit breakers for account and (on proxy_net) its bound pool proxy."""
        from app import resilience

        pool_proxy = resilience.find_account_pool_proxy(conn, account_id)
        if ok:
            acct_b = resilience.record_success(conn, "account", account_id)
            proxy_b = resilience.record_success(conn, "proxy", pool_proxy["id"]) if pool_proxy else None
            return acct_b, proxy_b
        domain = resilience.classify_failure_domain(error_text)
        proxy_b = None
        if domain == "proxy_net" and pool_proxy:
            proxy_b = resilience.record_failure(conn, "proxy", pool_proxy["id"], error_text, domain=domain)
        acct_b = resilience.record_failure(conn, "account", account_id, error_text, domain=domain)
        return acct_b, proxy_b

    def _mark_proxy_dead(self, proxy_row: dict, err_text: str) -> None:
        with db.get_db() as conn:
            db.set_proxy_health(
                conn,
                proxy_row["id"],
                ip=str(proxy_row.get("last_ip") or ""),
                country=str(proxy_row.get("last_country") or proxy_row.get("region") or ""),
                latency_ms=int(proxy_row.get("last_latency_ms") or 0),
                status="error",
            )
            resilience.record_failure(conn, "proxy", proxy_row["id"], err_text, domain="proxy_net")

    def _decrypt_pool_proxy(self, proxy_id: str) -> str:
        with db.get_db() as conn:
            raw_proxy = db.get_proxy(conn, proxy_id)
        if not raw_proxy or not raw_proxy.get("encrypted_url"):
            return ""
        return self.secrets.decrypt(bytes(raw_proxy["encrypted_url"]), f"proxy:{proxy_id}".encode("utf-8"))

    def _record_proxy_ok(self, cand: dict, latency_ms: int) -> dict:
        with db.get_db() as conn:
            db.set_proxy_health(
                conn,
                cand["id"],
                ip=str(cand.get("last_ip") or ""),
                country=str(cand.get("last_country") or cand.get("region") or ""),
                latency_ms=latency_ms,
                status="ok",
            )
        return {**cand, "last_latency_ms": latency_ms}

    async def _pick_live_standby_proxy(
        self,
        old_proxy: dict | None,
        preferred_region: str,
        *,
        verify_live: bool,
    ) -> tuple[dict, str] | None:
        exclude_id = old_proxy["id"] if old_proxy else ""
        with db.get_db() as conn:
            candidates = (
                resilience.rank_standby_proxies(conn, exclude_proxy_id=exclude_id, preferred_region=preferred_region)
                if verify_live
                else [c for c in [resilience.pick_best_standby_proxy(conn, exclude_proxy_id=exclude_id, preferred_region=preferred_region)] if c]
            )
        for cand in candidates:
            real_url = self._decrypt_pool_proxy(cand["id"])
            if not real_url:
                continue
            if not verify_live:
                return cand, real_url
            probe = await asyncio.to_thread(probe_muse_tls, real_url, timeout=6.0)
            if probe.get("ok"):
                return self._record_proxy_ok(cand, int(probe.get("latency_ms") or 0)), real_url
            self._mark_proxy_dead(cand, str(probe.get("error") or "TLS probe gagal"))
        return None

    async def auto_failover_proxy(
        self,
        account_id: str,
        *,
        preferred_region: str = "",
        verify_live: bool = False,
        mark_old_dead: bool = False,
    ) -> dict:
        """Promote the highest-scoring TLS-valid standby proxy from proxy_pool for an account."""
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
            if not acct:
                raise KeyError(account_id)
            old_proxy = resilience.find_account_pool_proxy(conn, account_id)
        if mark_old_dead and old_proxy:
            self._mark_proxy_dead(old_proxy, "Auto-failover: koneksi proxy gagal")
        region = preferred_region or (old_proxy.get("region") if old_proxy else "") or ""
        picked = await self._pick_live_standby_proxy(old_proxy, region, verify_live=verify_live)
        if not picked:
            return {"ok": False, "detail": "Tidak ada proxy standby hidup (TLS-valid) tersedia di pool."}
        standby, real_url = picked
        enc_acct = self.secrets.encrypt(real_url, f"acct-proxy:{account_id}".encode("utf-8"))
        with db.get_db() as conn:
            db.assign_proxy(conn, standby["id"], account_id, real_url, encrypted_proxy=enc_acct)
            resilience.record_success(conn, "account", account_id)
            resilience.record_success(conn, "proxy", standby["id"])
        await self.drop_client(account_id)
        self.invalidate_session_cache(account_id)
        bus.publish("accounts.changed", {"account_id": account_id})
        return {
            "ok": True,
            "account_id": account_id,
            "old_proxy": old_proxy["label"] if old_proxy else "Langsung",
            "new_proxy_id": standby["id"],
            "new_proxy_label": standby["label"],
            "region": standby["region"],
            "score": standby["score"],
            "latency_ms": int(standby.get("last_latency_ms") or 0),
        }

    def _get_client(self, account_row: dict) -> Any:
        import time as _t

        aid = account_row["id"]
        if aid in self._clients:
            self._client_last_used[aid] = _t.monotonic()
            return self._clients[aid]
        self._evict_idle_clients_if_needed(keep_id=aid)
        secret = self.secrets.decrypt(bytes(account_row["encrypted_secret"]), f"acct:{aid}".encode("utf-8"))
        proxy_url = self.resolve_proxy(account_row)
        if self._client_factory is not None:
            client = self._client_factory(account_row, secret)
        elif account_row.get("kind") == "gemini":
            from app.gemini_client import GeminiAccountClient
            client = GeminiAccountClient(
                secret,
                account_id=aid,
                model=account_row.get("vm_id") or "gemini-2.5-flash",
                proxy_url=proxy_url,
                hub=self,
            )
        else:
            client = MuseAccountClient(
                secret,
                vm_id=account_row.get("vm_id") or "",
                proxy_url=proxy_url,
                on_cookie_refresh=self._make_cookie_saver(aid),
                sso_jar=self.resolve_sso_jar(account_row),
                profile_dir=self.profile_dir_for_account(aid),
                on_sso_refresh=self._make_sso_saver(aid),
            )
        self._clients[aid] = client
        self._client_last_used[aid] = _t.monotonic()
        return client

    async def drop_client(self, account_id: str) -> None:
        self._client_last_used.pop(account_id, None)
        client = self._clients.pop(account_id, None)
        if client and hasattr(client, "close"):
            await client.close()

    async def test_account(self, account_id: str) -> dict:
        await self.drop_client(account_id)
        self.invalidate_session_cache(account_id)
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
        if not acct:
            return {"ok": False, "detail": "Akun Muse tidak ditemukan."}
        client = self._get_client(acct)
        ok, detail, vm_id = await client.test()
        with db.get_db() as conn:
            acct_b, _proxy_b = self._record_breaker_outcome(conn, account_id, ok, "" if ok else detail)
            if ok:
                db.set_account_status(conn, account_id, "online", error="", vm_id=vm_id or None)
            elif acct_b.get("state") == "open":
                db.set_account_status(conn, account_id, "error", error=detail, vm_id=vm_id or None)
        bus.publish("accounts.changed", {"account_id": account_id, "status": "online" if ok else acct_b.get("state")})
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

    def _client_for(self, account_id: str) -> Any:
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
            members = db.list_accounts(conn, include_secret=True)
        if not acct:
            raise KeyError(account_id)
        member = next(m for m in members if m["id"] == account_id)
        return self._get_client(member)

    async def direct_feature(self, account_id: str, action: str) -> dict:
        return await self._client_for(account_id).direct_feature(action)

    async def voice_info(self, account_id: str) -> dict:
        return await self._client_for(account_id).voice_info()

    async def set_voice(self, account_id: str, voice_id: str, voice_name: str = "") -> dict:
        return await self._client_for(account_id).set_active_voice(voice_id, voice_name)

    async def speak_text(self, account_id: str, text: str, *, voice_id: str = "") -> bytes:
        return await self._client_for(account_id).speak(text, voice_id=voice_id)

    async def read_vm_file(self, account_id: str, path: str) -> str:
        return await self._client_for(account_id).read_vm_file(path)

    async def write_vm_file(self, account_id: str, path: str, text: str, *, append: bool = False) -> dict:
        return await self._client_for(account_id).write_vm_file(path, text, append=append)

    async def export_memory_zip(self, account_id: str, core_files: tuple[str, ...]) -> bytes:
        return await self._client_for(account_id).export_memory_zip(core_files)

    async def import_memory_files(self, account_id: str, files: dict[str, str], *, append: bool = False) -> dict:
        return await self._client_for(account_id).import_memory_files(files, append=append)

    async def get_permissions_panel(self, account_id: str) -> dict:
        client = self._client_for(account_id)
        if hasattr(client, "get_permissions_full"):
            return await client.get_permissions_full()
        return await client.get_permissions_panel()

    async def set_hitl_mode(self, account_id: str, mode: str) -> dict:
        return await self._client_for(account_id).set_hitl_mode(mode)

    async def decide_approval(self, account_id: str, approval_id: str, decision: str = "allow_once") -> dict:
        return await self._client_for(account_id).decide_approval(approval_id, decision)

    async def auto_approve_now(self, account_id: str) -> list[dict]:
        client = self._client_for(account_id)
        records = await client.approve_pending()
        if records:
            with db.get_db() as conn:
                for rec in records:
                    db.record_approval(conn, account_id, rec.get("host", ""), rec.get("path", ""),
                                       rec.get("summary", ""), rec.get("decision", "allow_once"))
        return records

    async def list_credentials(self, account_id: str) -> dict:
        return await self._client_for(account_id).list_credentials()

    async def register_credential(
        self,
        account_id: str,
        name: str,
        domains: list[str],
        secret_value: str,
        *,
        placement: str = "bearer_header",
        header_or_param: str = "",
        key_name: str = "Authorization",
    ) -> dict:
        return await self._client_for(account_id).register_credential(
            name, domains, secret_value, placement=placement, header_or_param=header_or_param, key_name=key_name
        )

    async def delete_credential(self, account_id: str, name: str) -> dict:
        return await self._client_for(account_id).delete_credential(name)

    async def list_connectors(self, account_id: str) -> dict:
        return await self._client_for(account_id).list_connectors()

    async def connector_action(self, account_id: str, connector_id: str, action: str) -> dict:
        return await self._client_for(account_id).connector_action(connector_id, action)

    async def browser_context(self, account_id: str) -> dict:
        return await self._client_for(account_id).browser_context()

    async def browser_action(self, account_id: str, task_id: str, action: str) -> dict:
        return await self._client_for(account_id).browser_action(task_id, action)

    def _direct_room_member(self, room_id: str) -> tuple[dict, dict, dict]:
        with db.get_db() as conn:
            room = db.get_room(conn, room_id)
            if not room or room.get("kind") != "direct" or not room.get("members"):
                raise ValueError("Hanya tersedia untuk ruang chat 1-on-1 muse.ai.")
            member = room["members"][0]
            acct = db.get_account(conn, member["id"])
            if not acct:
                raise KeyError(member["id"])
        return room, member, acct

    async def list_direct_sessions(self, room_id: str) -> dict:
        """Fetch live Main chat & Side chats for a 1-on-1 direct room."""
        _room, member, acct = self._direct_room_member(room_id)
        client = self._get_client(acct)
        sys_sid = str(acct.get("system_session_id") or "")
        raw_sessions = await client.list_sessions()
        sessions = [
            {
                **s,
                "is_system": bool(
                    (sys_sid and s.get("session_id") == sys_sid)
                    or str(s.get("title") or "").strip().lower() == SYSTEM_SESSION_TITLE.lower()
                ),
            }
            for s in raw_sessions
        ]
        active_sid = str(member.get("muse_session_id") or "")
        if not active_sid and sessions:
            prim = next((s for s in sessions if s.get("is_primary")), sessions[0])
            active_sid = str(prim.get("session_id") or "")
        return {
            "account_id": acct["id"],
            "agent_name": acct["name"],
            "active_session_id": active_sid,
            "system_session_id": sys_sid,
            "sessions": sessions,
        }

    def _tag_system_sessions(self, sessions: list[dict], sys_sid: str) -> list[dict]:
        low_title = SYSTEM_SESSION_TITLE.lower()
        return [
            {
                **s,
                "is_system": bool(
                    (sys_sid and s.get("session_id") == sys_sid)
                    or str(s.get("title") or "").strip().lower() == low_title
                ),
            }
            for s in sessions
        ]

    async def _load_session_messages_hybrid(self, room_id: str, acct: dict, sid: str) -> list[dict]:
        from datetime import datetime, timezone

        with db.get_db() as conn:
            local_msgs = [m for m in db.list_messages(conn, room_id, limit=120) if m.get("muse_session_id") == sid]
        client = self._get_client(acct)
        try:
            vm_msgs = await client.fetch_session_history(
                sid, limit=60, agent_id=acct["id"], agent_name=acct["name"], room_id=room_id
            )
        except Exception:
            vm_msgs = []
        for m in vm_msgs:
            ms = m.pop("created_at_ms", 0)
            m["created_at"] = (
                datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat() if ms > 0 else db.now_iso()
            )
        return local_msgs if len(local_msgs) >= len(vm_msgs) and local_msgs else vm_msgs

    async def _maybe_switch_to_primary(self, room_id: str, acct: dict, deleted_sid: str, member: dict, refreshed: list[dict]) -> tuple[bool, str, list[dict]]:
        active_sid = str(member.get("muse_session_id") or "")
        if active_sid and active_sid != deleted_sid:
            return False, active_sid, []
        prim = next((s for s in refreshed if s.get("is_primary")), refreshed[0] if refreshed else None)
        new_active = str(prim.get("session_id") or "") if prim else ""
        with db.get_db() as conn:
            db.set_member_muse_session(conn, room_id, acct["id"], new_active)
        msgs = await self._load_session_messages_hybrid(room_id, acct, new_active) if new_active else []
        return True, new_active, msgs

    async def delete_direct_session(self, room_id: str, session_id: str) -> dict:
        """Delete (or archive fallback) one sidechat and auto-switch to Main chat if active."""
        _room, member, acct = self._direct_room_member(room_id)
        sid = (session_id or "").strip()
        if not sid:
            raise ValueError("session_id kosong.")
        client = self._get_client(acct)
        target = next((s for s in await client.list_sessions() if s.get("session_id") == sid), None)
        if target and target.get("is_primary"):
            raise ValueError("Main chat tidak boleh dihapus.")
        del_res = await client.delete_side_chat(sid)
        sys_sid = str(acct.get("system_session_id") or "")
        with db.get_db() as conn:
            db.delete_messages_by_session(conn, room_id, sid)
            if sys_sid == sid:
                db.set_account_system_session(conn, acct["id"], "")
                sys_sid = ""
        refreshed = [s for s in await client.list_sessions() if s.get("session_id") != sid]
        switched, active_sid, messages = await self._maybe_switch_to_primary(room_id, acct, sid, member, refreshed)
        bus.publish("rooms.changed", {"room_id": room_id})
        return {
            "ok": True, "deleted": sid, "mode": (del_res or {}).get("mode", "delete"),
            "switched_to_primary": switched, "active_session_id": active_sid,
            "system_session_id": sys_sid, "sessions": self._tag_system_sessions(refreshed, sys_sid), "messages": messages,
        }

    async def rename_direct_session(self, room_id: str, session_id: str, title: str) -> dict:
        """Rename one sidechat on the agent VM."""
        _room, _member, acct = self._direct_room_member(room_id)
        sid = (session_id or "").strip()
        clean = (title or "").strip()[:80]
        if not sid or not clean:
            raise ValueError("session_id dan judul baru wajib diisi.")
        client = self._get_client(acct)
        await client.rename_side_chat(sid, clean)
        sessions = self._tag_system_sessions(await client.list_sessions(), str(acct.get("system_session_id") or ""))
        return {"ok": True, "session_id": sid, "title": clean, "sessions": sessions}

    async def list_vm_files(self, account_id: str, path: str = "") -> list[dict]:
        return await self._client_for(account_id).list_vm_files(path)

    async def delete_vm_file(self, account_id: str, path: str) -> dict:
        return await self._client_for(account_id).delete_vm_file(path)

    async def search_memory(self, account_id: str, query: str, limit: int = 12) -> dict:
        return await self._client_for(account_id).search_memory(query, limit=limit)

    async def consolidate_memory(self, account_id: str) -> dict:
        return await self._client_for(account_id).consolidate_memory()

    async def reindex_memory(self, account_id: str) -> dict:
        return await self._client_for(account_id).reindex_memory()

    async def get_vm_activity(self, account_id: str, limit: int = 25) -> dict:
        return await self._client_for(account_id).get_vm_activity(limit=limit)

    async def get_subagents_state(self, account_id: str) -> dict:
        return await self._client_for(account_id).get_subagents_state()

    async def get_permissions_full(self, account_id: str) -> dict:
        client = self._client_for(account_id)
        if hasattr(client, "get_permissions_full"):
            return await client.get_permissions_full()
        return await client.get_permissions_panel()

    async def revoke_permission(self, account_id: str, payload: dict) -> dict:
        return await self._client_for(account_id).revoke_permission(payload)

    async def reset_permissions(self, account_id: str) -> dict:
        return await self._client_for(account_id).reset_permissions()

    async def connector_reconnect(self, account_id: str, connector_id: str) -> dict:
        return await self._client_for(account_id).connector_reconnect(connector_id)

    async def connector_accounts(self, account_id: str, connector_id: str) -> dict:
        return await self._client_for(account_id).connector_accounts(connector_id)

    async def list_vm_skills(self, account_id: str) -> dict:
        return await self._client_for(account_id).list_vm_skills()

    async def set_vm_skill_disabled(self, account_id: str, skill_id: str, disabled: bool) -> dict:
        return await self._client_for(account_id).set_vm_skill_disabled(skill_id, disabled)

    async def list_vm_goals(self, account_id: str) -> dict:
        return await self._client_for(account_id).list_vm_goals()

    async def delete_vm_goal(self, account_id: str, goal_id: str) -> dict:
        return await self._client_for(account_id).delete_vm_goal(goal_id)

    async def list_vm_tasks(self, account_id: str) -> dict:
        return await self._client_for(account_id).list_vm_tasks()

    async def act_vm_task(self, account_id: str, job_id: str, action: str) -> dict:
        return await self._client_for(account_id).act_vm_task(job_id, action)

    def _runtime_flags(self, account_id: str, keepalive: Any) -> dict:
        client = self._clients.get(account_id)
        lock = self._account_locks.get(account_id)
        ka_fn = getattr(keepalive, "get_last_ping", None)
        return {
            "tunnel_open": bool(client.is_tunnel_open()) if client and hasattr(client, "is_tunnel_open") else False,
            "busy": bool(lock.locked()) if lock else False,
            "watchdog_seconds": WATCHDOG_SECONDS,
            "last_keepalive": ka_fn(account_id) if callable(ka_fn) else None,
        }

    def get_account_watchdog_status(self, account_id: str, keepalive: Any = None) -> dict:
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
            if not acct:
                raise KeyError(account_id)
            acct_breaker = resilience.get_breaker(conn, "account", account_id)
            proxy_row = resilience.find_account_pool_proxy(conn, account_id)
            proxy_breaker = resilience.get_breaker(conn, "proxy", proxy_row["id"]) if proxy_row else None
        return {
            "account_id": account_id, "name": acct["name"], "enabled": bool(acct.get("enabled", 1)),
            "status": acct.get("status") or "idle", "latency_ms": int(acct.get("latency_ms") or 0),
            "last_error": acct.get("last_error") or "", "last_exit_ip": acct.get("last_exit_ip") or "",
            "last_exit_country": acct.get("last_exit_country") or "",
            "system_session_id": acct.get("system_session_id") or "",
            "account_breaker": acct_breaker, "proxy": proxy_row, "proxy_breaker": proxy_breaker,
            **self._runtime_flags(account_id, keepalive),
        }

    async def check_account_watchdog(self, account_id: str, keepalive: Any = None) -> dict:
        ping_res: dict | None = None
        if keepalive and hasattr(keepalive, "ping_account_now"):
            ping_res = await keepalive.ping_account_now(account_id)
        vm_bundle: dict = {"health": None, "enrollment": None}
        try:
            client = self._client_for(account_id)
            if hasattr(client, "get_vm_health_bundle"):
                vm_bundle = await asyncio.wait_for(client.get_vm_health_bundle(), timeout=20.0)
        except Exception as exc:
            vm_bundle["error"] = str(exc)[:180]
        snap = self.get_account_watchdog_status(account_id, keepalive=keepalive)
        return {**snap, "ping": ping_res, "vm_health": vm_bundle.get("health"), "enrollment_health": vm_bundle.get("enrollment"), "vm_error": vm_bundle.get("error", "")}

    def reset_account_watchdog(self, account_id: str) -> dict:
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
            if not acct:
                raise KeyError(account_id)
            resilience.record_success(conn, "account", account_id)
            proxy_row = resilience.find_account_pool_proxy(conn, account_id)
            if proxy_row:
                resilience.record_success(conn, "proxy", proxy_row["id"])
            db.set_account_status(conn, account_id, "online", error="")
        bus.publish("accounts.changed", {"account_id": account_id})
        return self.get_account_watchdog_status(account_id)

    async def reconnect_account_tunnel(self, account_id: str) -> dict:
        await self.drop_client(account_id)
        self.invalidate_session_cache(account_id)
        wake_res = await self.wake_account(account_id)
        warmed = False
        try:
            client = self._client_for(account_id)
            if hasattr(client, "warm"):
                warmed = bool(await asyncio.wait_for(client.warm(""), timeout=25.0))
        except Exception:
            warmed = False
        return {"ok": bool(wake_res.get("ok") or warmed), "wake": wake_res, "warmed": warmed}

    async def create_direct_session(self, room_id: str) -> dict:
        """Create a fresh Side chat on the agent VM and select it for the direct room."""
        _room, _member, acct = self._direct_room_member(room_id)
        client = self._get_client(acct)
        sid = await client.create_side_chat()
        with db.get_db() as conn:
            db.set_member_muse_session(conn, room_id, acct["id"], sid)
        bus.publish("rooms.changed", {"room_id": room_id})
        sessions = await client.list_sessions()
        return {"ok": True, "session_id": sid, "active_session_id": sid, "sessions": sessions}

    async def select_direct_session(self, room_id: str, session_id: str) -> dict:
        """Switch the direct room's active Muse VM session and return its messages."""
        from datetime import datetime, timezone

        _room, _member, acct = self._direct_room_member(room_id)
        sid = (session_id or "").strip()
        if not sid:
            raise ValueError("session_id kosong.")
        with db.get_db() as conn:
            db.set_member_muse_session(conn, room_id, acct["id"], sid)
            local_msgs = [m for m in db.list_messages(conn, room_id, limit=120) if m.get("muse_session_id") == sid]
        client = self._get_client(acct)
        vm_msgs = await client.fetch_session_history(
            sid, limit=60, agent_id=acct["id"], agent_name=acct["name"], room_id=room_id
        )
        for m in vm_msgs:
            ms = m.pop("created_at_ms", 0)
            m["created_at"] = (
                datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat() if ms > 0 else db.now_iso()
            )
        messages = local_msgs if len(local_msgs) >= len(vm_msgs) and local_msgs else vm_msgs
        return {"ok": True, "active_session_id": sid, "source": "local" if messages is local_msgs else "vm", "messages": messages}

    async def fetch_direct_vm_media(self, room_id: str, ref: str) -> tuple[bytes, str]:
        """Proxy one safe media file directly from the direct room's Muse VM."""
        _room, _member, acct = self._direct_room_member(room_id)
        client = self._get_client(acct)
        return await client.download_media(ref)

    async def sync_avatar_from_muse(self, account_id: str) -> dict:
        """Pull active native avatar image + interactive MP4 clips from Muse VM and persist locally."""
        from app.avatar_utils import save_avatar_bytes, save_avatar_video_bytes

        client = self._client_for(account_id)
        if hasattr(client, "fetch_native_avatar_bundle"):
            data, _filename, raw_videos = await client.fetch_native_avatar_bundle()
        else:
            data, _filename = await client.fetch_native_avatar()
            raw_videos = {}
        avatar_dir = db.DB_FILE.parent / "avatars"
        rel = save_avatar_bytes(avatar_dir, account_id, data)
        video_urls: dict[str, str] = {}
        for variant, blob in raw_videos.items():
            try:
                video_urls[variant] = save_avatar_video_bytes(avatar_dir, account_id, variant, blob)
            except Exception:
                continue
        with db.get_db() as conn:
            db.set_avatar_image(conn, account_id, rel)
            if video_urls:
                db.set_avatar_videos(conn, account_id, video_urls)
            native_name = str(getattr(client, "_last_native_name", "") or "")
            renamed, final_name = db.sync_account_name(conn, account_id, native_name) if native_name else (False, "")
        bus.publish("accounts.changed", {"account_id": account_id})
        if renamed:
            bus.publish("rooms.changed", {"account_id": account_id})
        return {"avatar_image": rel, "avatar_videos": video_urls, "synced_name": final_name if renamed else ""}

    async def sync_account_name_from_muse(self, account_id: str) -> dict:
        """Pull native agent display name from Muse VM /api/identity or IDENTITY.md (0 tokens)."""
        client = self._client_for(account_id)
        if not hasattr(client, "fetch_native_identity"):
            return {"ok": False, "detail": "Client tidak mendukung pembacaan identitas VM."}
        info = await client.fetch_native_identity()
        native = str((info or {}).get("name") or "").strip()
        if not native:
            return {"ok": False, "account_id": account_id, "detail": "Nama asli tidak ditemukan di VM muse.ai."}
        with db.get_db() as conn:
            changed, final_name = db.sync_account_name(conn, account_id, native)
        if changed:
            bus.publish("accounts.changed", {"account_id": account_id})
            bus.publish("rooms.changed", {"account_id": account_id})
        return {"ok": True, "account_id": account_id, "changed": changed, "name": final_name, "native_name": native}

    async def sync_all_account_names(self) -> dict:
        with db.get_db() as conn:
            ids = [a["id"] for a in db.list_accounts(conn) if a.get("enabled", 1)]
        results = await asyncio.gather(*(self.sync_account_name_from_muse(i) for i in ids), return_exceptions=True)
        synced = sum(1 for r in results if isinstance(r, dict) and r.get("ok"))
        changed = sum(1 for r in results if isinstance(r, dict) and r.get("changed"))
        return {"ok": True, "synced": synced, "changed": changed, "total": len(ids)}

    async def push_name_to_muse_vm(self, account_id: str, new_name: str) -> bool:
        """Push local agent rename cleanly into Muse VM IDENTITY.md."""
        from app.muse_client import update_identity_md_name
        try:
            current = await self.read_vm_file(account_id, "IDENTITY.md")
        except Exception:
            current = ""
        updated = update_identity_md_name(current, new_name)
        await self.write_vm_file(account_id, "IDENTITY.md", updated, append=False)
        return True

    def prewarm_account(self, account_id: str, session_id: str = "") -> None:
        """Fire-and-forget Noise tunnel warm-up with a 15s cooldown per account (0 tokens)."""
        import time as _t
        now = _t.monotonic()
        if (now - self._warm_at.get(account_id, 0.0)) < 15.0:
            return
        self._warm_at[account_id] = now

        async def _go() -> None:
            try:
                client = self._client_for(account_id)
                if hasattr(client, "warm"):
                    await asyncio.wait_for(client.warm(session_id), timeout=20.0)
            except Exception:
                log.debug("prewarm skipped for %s", account_id, exc_info=True)

        try:
            task = asyncio.get_running_loop().create_task(_go())
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
        except RuntimeError:
            pass

    async def warm_room(self, room_id: str) -> dict:
        """Speculatively warm Noise tunnels for all awake members of a room (0 tokens)."""
        with db.get_db() as conn:
            room = db.get_room(conn, room_id)
        if not room:
            return {"ok": False, "warmed": 0}
        members = [m for m in (room.get("members") or []) if m.get("enabled", 1)]
        for m in members:
            self.prewarm_account(m["id"], m.get("muse_session_id") or "")
        return {"ok": True, "warmed": len(members)}

    async def ensure_system_session(self, account_id: str, client: Any) -> str:
        """Return one dedicated persistent sidechat id per account for sync/utilities."""
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
        if not acct:
            return ""
        saved = str(acct.get("system_session_id") or "").strip()
        if saved:
            return saved
        found = await self._find_named_system_session(client)
        if found:
            with db.get_db() as conn:
                db.set_account_system_session(conn, account_id, found)
            return found
        created = await self._create_named_system_session(client)
        if created:
            with db.get_db() as conn:
                db.set_account_system_session(conn, account_id, created)
        return created

    async def _find_named_system_session(self, client: Any) -> str:
        if not hasattr(client, "list_sessions"):
            return ""
        try:
            items = await client.list_sessions()
        except Exception:
            return ""
        low = SYSTEM_SESSION_TITLE.lower()
        for s in items or []:
            if not s.get("is_primary") and str(s.get("title") or "").strip().lower() == low:
                return str(s.get("session_id") or "")
        return ""

    async def _create_named_system_session(self, client: Any) -> str:
        import inspect as _inspect

        if not hasattr(client, "create_side_chat"):
            return ""
        try:
            sig = _inspect.signature(client.create_side_chat)
            if "title" in sig.parameters:
                return str(await client.create_side_chat(title=SYSTEM_SESSION_TITLE) or "")
            sid = str(await client.create_side_chat() or "")
            if sid and hasattr(client, "rename_side_chat"):
                try:
                    await client.rename_side_chat(sid, SYSTEM_SESSION_TITLE)
                except Exception:
                    pass
            return sid
        except Exception:
            return ""

    async def _run_in_system_session(
        self, account_id: str, prompt: str, *, room_title: str = SYSTEM_SESSION_TITLE, timeout: float = 90.0
    ) -> tuple[Any, ReplyResult, str]:
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
        if not acct:
            raise KeyError(account_id)
        client = self._get_client(acct)
        acct_lock = self._account_locks.setdefault(account_id, asyncio.Lock())
        async with acct_lock:
            sid = await self.ensure_system_session(account_id, client)
            res: ReplyResult = await asyncio.wait_for(
                client.reply(prompt, session_id=sid, room_title=room_title, timeout=timeout),
                timeout=timeout,
            )
            final_sid = str(res.session_id or sid or "")
            if final_sid and final_sid != sid:
                with db.get_db() as conn:
                    db.set_account_system_session(conn, account_id, final_sid)
                if hasattr(client, "rename_side_chat"):
                    try:
                        await client.rename_side_chat(final_sid, SYSTEM_SESSION_TITLE)
                    except Exception:
                        pass
            return client, res, final_sid

    async def run_isolated_prompt(self, account_id: str, prompt: str, *, timeout: float = 90.0) -> dict:
        """Run a scheduled/utility prompt inside the account's dedicated system sidechat."""
        try:
            _client, res, sid = await self._run_in_system_session(account_id, prompt, timeout=timeout)
            with db.get_db() as conn:
                db.record_usage(conn, account_id, "", len(prompt), len(res.text or ""), ok=res.ok)
            bus.publish("usage.changed", {"account_id": account_id})
            return {"ok": res.ok, "reply": res.text, "error": res.error, "system_session_id": sid}
        except Exception as exc:
            return {"ok": False, "reply": "", "error": str(exc)[:180], "system_session_id": ""}

    def _extract_valid_quota_msg(self, msgs: list[dict], baseline_seq: int) -> str:
        for m in reversed(msgs or []):
            if m.get("sender_kind") == "user":
                continue
            seq = int(m.get("vm_seq") or m.get("seq") or 0)
            if baseline_seq > 0 and seq > 0 and seq <= baseline_seq:
                continue
            txt = str(m.get("content") or "").strip()
            if txt and db.is_valid_quota_report(db.parse_quota_report(txt), txt):
                return txt
        return ""

    async def _poll_quota_followup(self, client: Any, session_id: str, baseline_seq: int, window_s: float = 35.0) -> str:
        import time as _t
        deadline = _t.monotonic() + window_s
        fetch_fn = getattr(client, "fetch_session_history", None) or getattr(client, "fetch_session_messages", None)
        if not callable(fetch_fn):
            return ""
        while _t.monotonic() < deadline:
            await asyncio.sleep(2.5)
            try:
                msgs = await fetch_fn(session_id, limit=12)
            except Exception:
                continue
            found = self._extract_valid_quota_msg(msgs, baseline_seq)
            if found:
                return found
        return ""

    async def sync_quota_via_agent(self, account_id: str) -> dict:
        """Sync quota on the account's dedicated system sidechat without polluting Main chat."""
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
        if not acct:
            return {"account_id": account_id, "ok": False, "detail": "Akun tidak ditemukan."}
        try:
            async with self._quota_watch_sem:
                client, res, sid = await self._run_in_system_session(
                    account_id, FEATURE_PROMPTS["quota"], room_title=SYSTEM_SESSION_TITLE, timeout=90.0
                )
            text = (res.text or "").strip() if res.ok else ""
            if res.ok and not db.is_valid_quota_report(db.parse_quota_report(text), text):
                text = await self._poll_quota_followup(client, sid, res.baseline_seq)
            with db.get_db() as conn:
                db.record_usage(conn, account_id, "", len(FEATURE_PROMPTS["quota"]), len(text), ok=bool(text))
            if not text:
                return {"account_id": account_id, "name": acct["name"], "ok": False, "system_session_id": sid, "detail": res.error or "Balasan kuota kosong / masih preamble."}
            with db.get_db() as conn:
                saved = db.save_quota_snapshot(conn, account_id, text)
            bus.publish("usage.changed", {"account_id": account_id})
            if saved:
                return {"account_id": account_id, "name": acct["name"], "ok": True, "system_session_id": sid, "quota": db.parse_quota_report(text)}
            return {"account_id": account_id, "name": acct["name"], "ok": False, "system_session_id": sid, "detail": "Format kuota belum valid."}
        except Exception as exc:
            return {"account_id": account_id, "name": acct["name"], "ok": False, "detail": str(exc)[:180]}

    async def _apply_isolated_avatar(self, account_id: str, client: Any, res: ReplyResult) -> bool:
        from app.avatar_utils import MAX_AVATAR_BYTES, save_avatar_bytes
        updated = False
        m = re.search(r"AVATAR[*`\s]*:\s*[*`\s]*([a-z]+)", res.text or "", re.I)
        if m:
            with db.get_db() as conn:
                updated = bool(db.set_avatar(conn, account_id, m.group(1).lower())) or updated
        if res.media_refs and hasattr(client, "download_media"):
            for ref in res.media_refs:
                try:
                    raw, _fname = await client.download_media(ref)
                    if raw and len(raw) <= MAX_AVATAR_BYTES:
                        rel = save_avatar_bytes(db.DB_FILE.parent / "avatars", account_id, raw)
                        with db.get_db() as conn:
                            db.set_avatar_image(conn, account_id, rel)
                        updated = True
                        break
                except Exception:
                    continue
        return updated

    async def run_account_feature_isolated(self, account_id: str, action: str) -> dict:
        """Run any built-in agent feature inside the dedicated system sidechat (never touches Main chat)."""
        prompt = FEATURE_PROMPTS.get(action)
        if not prompt:
            raise ValueError("Aksi fitur tidak dikenal.")
        if action == "quota":
            res_q = await self.sync_quota_via_agent(account_id)
            return {**res_q, "action": "quota", "isolated": True}
        client, res, sid = await self._run_in_system_session(account_id, prompt, timeout=120.0)
        text = (res.text or "").strip()
        with db.get_db() as conn:
            db.record_usage(conn, account_id, "", len(prompt), len(text), ok=res.ok)
            if res.ok and action == "referral" and text:
                if self._apply_referral_reply(conn, account_id, text):
                    bus.publish("accounts.changed", {"account_id": account_id})
        if res.ok and action == "avatar":
            if await self._apply_isolated_avatar(account_id, client, res):
                bus.publish("accounts.changed", {"account_id": account_id})
        bus.publish("usage.changed", {"account_id": account_id})
        return {
            "ok": res.ok,
            "action": action,
            "isolated": True,
            "system_session_id": sid,
            "reply": text,
            "error": "" if res.ok else res.error,
        }

    async def sync_all_quotas_via_agents(self) -> dict:
        with db.get_db() as conn:
            ids = [a["id"] for a in db.list_accounts(conn) if a.get("enabled", 1)]
        results = await asyncio.gather(*(self.sync_quota_via_agent(i) for i in ids)) if ids else []
        synced = sum(1 for r in results if r.get("ok"))
        return {"ok": True, "synced": synced, "total": len(ids), "results": list(results)}

    def schedule_reaction_notice(self, room_id: str, msg_id: int, emoji: str) -> None:
        """Debounce user emoji reactions (1.5s) and dispatch one contextual turn to the target agent."""
        key = (room_id, msg_id)
        old = self._reaction_timers.pop(key, None)
        if old and not old.done():
            old.cancel()

        async def _fire() -> None:
            try:
                await asyncio.sleep(1.5)
                await self._dispatch_reaction_turn(room_id, msg_id, emoji)
            except asyncio.CancelledError:
                return
            finally:
                self._reaction_timers.pop(key, None)

        try:
            task = asyncio.get_running_loop().create_task(_fire())
            self._reaction_timers[key] = task
        except RuntimeError:
            pass

    async def _dispatch_reaction_turn(self, room_id: str, msg_id: int, emoji: str) -> None:
        with db.get_db() as conn:
            room = db.get_room(conn, room_id)
            target = db.get_message(conn, msg_id)
        if not room or not target:
            return
        members = [m for m in (room.get("members") or []) if m.get("enabled", 1)]
        if not members:
            return
        if target.get("sender_kind") == "muse":
            member = next((m for m in members if m["id"] == target.get("sender_id")), None)
        elif room.get("kind") == "direct":
            member = members[0]
        else:
            return
        if not member:
            return
        snippet = " ".join((target.get("content") or "(lampiran)").split())[:180]
        meaning = describe_reaction_emoji(emoji)
        prompt = (
            f"[REAKSI EMOTICON PEMILIK] Pemilik baru saja memberi reaksi {emoji} ({meaning}) "
            f'pada pesan: "{snippet}". '
            "Tanggapilah secara singkat, natural, dan kontekstual seperti obrolan muse.ai. "
            "Jika cocok, kamu juga boleh menempelkan reaksi emoticon balik di akhir dengan [REACT:emoji]."
        )
        lock = self._room_locks.setdefault(room_id, asyncio.Lock())
        cancel_ev = asyncio.Event()
        async with lock:
            await self._run_single_reply(
                room, member, prompt, mode="reaction", round_idx=1, total_rounds=1,
                prev_relay_output="", attachments=None, cancel_ev=cancel_ev,
            )

    def schedule_avatar_sync(self, account_id: str) -> None:
        """Fire-and-forget native Muse avatar + interactive MP4 clip sync (0 tokens)."""
        async def _go() -> None:
            try:
                await asyncio.wait_for(self.sync_avatar_from_muse(account_id), timeout=90.0)
            except Exception:
                log.debug("auto avatar sync skipped for %s", account_id, exc_info=True)

        try:
            task = asyncio.get_running_loop().create_task(_go())
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
        except RuntimeError:
            pass

    async def backfill_missing_avatars(self) -> int:
        """Sync native avatar image + MP4 clips for any enabled account missing either."""
        with db.get_db() as conn:
            targets = [
                a["id"] for a in db.list_accounts(conn)
                if a.get("enabled", 1) and (not a.get("avatar_image") or not a.get("avatar_videos"))
            ]
        if not targets:
            return 0
        sem = asyncio.Semaphore(2)

        async def _one(aid: str) -> bool:
            async with sem:
                try:
                    await self.sync_avatar_from_muse(aid)
                    return True
                except Exception:
                    return False

        results = await asyncio.gather(*(_one(i) for i in targets))
        return sum(1 for ok in results if ok)

    async def sync_all_avatars(self) -> int:
        with db.get_db() as conn:
            ids = [a["id"] for a in db.list_accounts(conn) if a.get("enabled", 1)]
        results = await asyncio.gather(*(self.sync_avatar_from_muse(i) for i in ids), return_exceptions=True)
        return sum(1 for r in results if isinstance(r, dict))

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
            if found and (found.get("code") or found.get("has_redeemed_invite_code") is not None):
                with db.get_db() as conn:
                    if found.get("code"):
                        saved = db.set_account_referral(
                            conn, account_id,
                            code=found["code"],
                            uses_left=found.get("uses_left"),
                            reward=found.get("reward", ""),
                            has_redeemed=found.get("has_redeemed_invite_code"),
                        )
                    else:
                        db.set_invite_redeemed(conn, account_id, bool(found["has_redeemed_invite_code"]))
                        saved = {"code": acct.get("referral_code") or "", "has_redeemed_invite": 1 if found["has_redeemed_invite_code"] else 0}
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

    async def redeem_invite_code(self, account_id: str, code: str) -> dict:
        from app.muse_client import redeem_invite_code as _redeem
        with db.get_db() as conn:
            acct = db.get_account(conn, account_id)
        if not acct:
            raise KeyError(account_id)
        cookies = self.secrets.decrypt(bytes(acct["encrypted_secret"]), f"acct:{account_id}".encode("utf-8"))
        res = await asyncio.to_thread(
            _redeem, cookies, code,
            proxy_url=self.resolve_proxy(acct),
            region=self._account_region(acct),
            on_cookie_refresh=self._make_cookie_saver(account_id),
        )
        if res.get("ok") or res.get("already_redeemed"):
            with db.get_db() as conn:
                db.set_invite_redeemed(conn, account_id, True)
            bus.publish("accounts.changed", {"account_id": account_id})
            bus.publish("usage.changed", {"account_id": account_id})
        return res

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

    async def sync_all_referrals(self) -> int:
        """Fetch live invite codes directly from /api/hatch/invite (0 tokens)."""
        with db.get_db() as conn:
            ids = [a["id"] for a in db.list_accounts(conn) if a.get("enabled", 1)]
        results = await asyncio.gather(*(self.referral_code(i) for i in ids), return_exceptions=True)
        return sum(1 for r in results if isinstance(r, dict) and r.get("code"))

    def clear_room_delivery_cache(self, room_id: str) -> None:
        self._delivered_attachments = {
            item for item in self._delivered_attachments if item[0] != room_id
        }

    def cleanup_room(self, room_id: str) -> None:
        self._room_locks.pop(room_id, None)
        self._cancel_events.pop(room_id, None)
        self.clear_room_delivery_cache(room_id)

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

    def _room_known_media_hashes(self, room_id: str) -> set[str]:
        with db.get_db() as conn:
            recent = db.list_messages(conn, room_id, limit=20)
        return {
            str(a.get("sha256") or "")
            for m in recent
            for a in (m.get("attachments") or [])
            if a.get("sha256")
        }

    def _spawn_late_media_watch(
        self, room_id: str, msg_id: int, client: Any, res: ReplyResult, *, is_video: bool = False
    ) -> None:
        if not self.attachment_store or not hasattr(client, "poll_late_media"):
            return
        win = 300.0 if is_video else 45.0

        async def _watch() -> None:
            import hashlib as _hashlib
            try:
                async with self._media_watch_sem:
                    late = await client.poll_late_media(
                        res.session_id, res.baseline_seq, set(res.media_refs), window_seconds=win
                    )
                if not late:
                    return
                known_hashes = self._room_known_media_hashes(room_id)
                fresh = [(d, n) for d, n in late if _hashlib.sha256(d).hexdigest() not in known_hashes]
                if fresh:
                    saved = self._save_generated_files(room_id, msg_id, fresh)
                    if saved:
                        bus.publish("media.ready", {
                            "room_id": room_id, "message_id": msg_id,
                            "count": len(saved), "filenames": [s["filename"] for s in saved],
                        })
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
        reply_to_id: int | None = None,
        on_complete: Callable[[str], None] | None = None,
    ) -> dict:
        if self._queue_depth.get(room_id, 0) >= MAX_QUEUED_TURNS_PER_ROOM:
            raise QueueFullError("Antrean ruang penuh. Tunggu giliran berjalan selesai.")
        with db.get_db() as conn:
            room = db.get_room(conn, room_id)
            if not room:
                raise ValueError("Ruang workspace tidak ditemukan.")
            active_sid = (
                (room["members"][0].get("muse_session_id") or "")
                if room.get("kind") == "direct" and room.get("members")
                else ""
            )
            msg = db.add_message(
                conn, room_id, "user", "Kamu", "user", text,
                attachments=attachments, reply_to_id=reply_to_id, muse_session_id=active_sid,
            )
        bus.publish("message.created", {"room_id": room_id, "message": msg})
        resolved_atts = self._resolve_attachments(attachments, room_id)
        self._queue_depth[room_id] = self._queue_depth.get(room_id, 0) + 1
        gen = self._stop_gen.get(room_id, 0)
        reply_preview = msg.get("reply_preview")
        task = asyncio.create_task(
            self._run_turn(room_id, text, resolved_atts, on_complete=on_complete, gen=gen, reply_preview=reply_preview)
        )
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
        reply_preview: dict | None = None,
    ) -> None:
        lock = self._room_locks.setdefault(room_id, asyncio.Lock())
        try:
            async with lock:
                if gen != self._stop_gen.get(room_id, 0):
                    return  # stopped while queued
                await self._run_turn_locked(room_id, user_text, attachments, on_complete, reply_preview=reply_preview)
                return
        finally:
            self._queue_depth[room_id] = max(0, self._queue_depth.get(room_id, 1) - 1)

    def _resolve_active_room_attachments(
        self, room_id: str, direct_attachments: list[dict] | None
    ) -> list[dict]:
        if direct_attachments:
            return list(direct_attachments)
        with db.get_db() as conn:
            recent = db.list_messages(conn, room_id, limit=8)
        for msg in reversed(recent):
            if msg.get("sender_kind") == "user" and msg.get("attachments"):
                resolved = self._resolve_attachments(msg.get("attachments"), room_id)
                if resolved:
                    return resolved
        return []

    def _attachments_for_member(
        self,
        room_id: str,
        member_id: str,
        atts: list[dict] | None,
        *,
        force_attach: bool = False,
    ) -> list[dict]:
        if not atts:
            return []
        if force_attach:
            return list(atts)
        return [
            att for att in atts
            if (room_id, member_id, str(att.get("id") or att.get("sha256") or att.get("filename") or ""))
            not in self._delivered_attachments
        ]

    def _mark_attachments_delivered(self, room_id: str, member_id: str, atts: list[dict] | None) -> None:
        for att in atts or []:
            key = str(att.get("id") or att.get("sha256") or att.get("filename") or "")
            if key:
                self._delivered_attachments.add((room_id, member_id, key))

    def _advance_discussion_queue(
        self,
        remaining: list[tuple[dict, int]],
        out: str,
        round_idx: int,
        speaker: dict,
        room_members: list[dict],
        mode: str,
        already_followed: set[str],
        nominations: list[tuple[dict, dict]],
    ) -> list[tuple[dict, int]]:
        nom = extract_executor_nomination(out, room_members)
        if nom is not None:
            nominations.append((speaker, nom))
        remaining = reorder_queue_for_mentions(remaining, out, round_idx, speaker["id"])
        if mode == "discuss":
            rem_ids = {m["id"] for m, _ in remaining}
            for extra in find_followup_mentions(out, room_members, speaker["id"], already_followed, rem_ids):
                already_followed.add(extra["id"])
                remaining.append((extra, round_idx))
        return remaining

    def _emit_discussion_progress(
        self,
        room_id: str,
        phase: str,
        *,
        speaker: str = "",
        next_speaker: str = "",
        round_idx: int = 0,
        total_rounds: int = 0,
        votes: dict[str, int] | None = None,
        executor: str = "",
        verdicts: list[dict[str, str]] | None = None,
    ) -> None:
        bus.publish("discussion.progress", {
            "room_id": room_id,
            "phase": phase,
            "speaker": speaker,
            "next_speaker": next_speaker,
            "round": round_idx,
            "total_rounds": total_rounds,
            "votes": dict(votes or {}),
            "executor": executor,
            "verdicts": list(verdicts or []),
        })

    def _tally_vote_counts(self, nominations: list[tuple[dict, dict]]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for _voter, nominee in nominations:
            name = str(nominee.get("name") or "")
            if name:
                counts[name] = counts.get(name, 0) + 1
        return counts

    def force_execute_room(self, room_id: str, account_id: str, instruction: str = "") -> dict:
        """Manually elect one executor in a group room and run execute -> QC review."""
        with db.get_db() as conn:
            room = db.get_room(conn, room_id)
            if not room:
                raise ValueError("Ruang tidak ditemukan.")
            target = next((m for m in room.get("members", []) if m["id"] == account_id and m.get("enabled", 1)), None)
            if not target:
                raise ValueError("Agen eksekutor tidak ditemukan di ruang ini.")
            if not is_vm_executor_candidate(target):
                raise ValueError("Agen Gemini API bertugas khusus sebagai Pemberi Saran / Penilai QC — pilih agen VM muse.ai sebagai Eksekutor.")
            text = (instruction or "").strip() or f"Pemilik menunjuk @{target['name']} sebagai eksekutor tunggal. Kerjakan hasil final sekarang."
            msg = db.add_message(conn, room_id, "user", "Kamu", "user", text)
        bus.publish("message.created", {"room_id": room_id, "message": msg})
        gen = self._stop_gen.get(room_id, 0)
        self._queue_depth[room_id] = self._queue_depth.get(room_id, 0) + 1
        task = asyncio.create_task(self._run_force_execute(room_id, target, text, gen=gen))
        self._tasks[room_id] = task
        return msg

    async def _run_force_execute(self, room_id: str, target: dict, text: str, *, gen: int = 0) -> None:
        lock = self._room_locks.setdefault(room_id, asyncio.Lock())
        cancel_ev = asyncio.Event()
        try:
            async with lock:
                if gen != self._stop_gen.get(room_id, 0):
                    return
                self._cancel_events[room_id] = cancel_ev
                with db.get_db() as conn:
                    room = db.get_room(conn, room_id)
                if not room:
                    return
                active_atts = self._resolve_active_room_attachments(room_id, None)
                await self._maybe_run_single_executor_and_review(
                    room, text, [(target, target)], active_atts, format_attachments_summary(active_atts), cancel_ev,
                )
        finally:
            self._cancel_events.pop(room_id, None)
            self._queue_depth[room_id] = max(0, self._queue_depth.get(room_id, 1) - 1)
            self._emit_discussion_progress(room_id, "idle")
            bus.publish("typing", {"room_id": room_id, "active": False})
            bus.publish("agent.state", {"room_id": room_id, "account_id": "", "state": "idle", "snippet": ""})

    def request_room_summary(self, room_id: str) -> dict:
        """Ask the room synthesizer (or mandor / first enabled member) for a concise consensus summary."""
        with db.get_db() as conn:
            room = db.get_room(conn, room_id)
            if not room:
                raise ValueError("Ruang tidak ditemukan.")
            enabled = [m for m in room.get("members", []) if m.get("enabled", 1)]
            if not enabled:
                raise ValueError("Belum ada agen aktif di ruang ini.")
            synth = next((m for m in enabled if m["id"] == room.get("synthesizer_id")), _default_synthesizer(enabled))
        prompt = (
            f"@{synth['name']} Rangkum seluruh diskusi terakhir menjadi keputusan singkat: "
            "1) Kesepakatan utama, 2) Blocker/keputusan yang menunggu pemilik, "
            "3) Eksekutor tunggal & langkah berikutnya."
        )
        return self.submit_user_message(room_id, prompt)

    def schedule_room_mesh(self, room_id: str) -> bool:
        """Fire-and-forget Trusted Network auto-mesh for all internal members of a group room."""
        async def _go() -> None:
            try:
                from app.muse_network import auto_mesh_room
                await auto_mesh_room(self, room_id)
            except Exception:
                log.debug("auto-mesh skipped for %s", room_id, exc_info=True)

        try:
            task = asyncio.get_running_loop().create_task(_go())
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
            return True
        except RuntimeError:
            return False

    async def keep_open_tunnels_warm(self) -> int:
        """Send lightweight keepalive pings to open Noise-XX tunnels so chat stays near-0ms."""
        clients = [c for c in list(self._clients.values()) if hasattr(c, "keep_tunnel_warm")]
        if not clients:
            return 0
        results = await asyncio.gather(*(c.keep_tunnel_warm() for c in clients), return_exceptions=True)
        return sum(1 for r in results if r is True)

    def _spawn_next_speaker_prep(self, room: dict, next_member: dict, active_atts: list[dict]) -> None:
        self.prewarm_account(next_member["id"], next_member.get("muse_session_id") or "")
        send_atts = self._attachments_for_member(room["id"], next_member["id"], active_atts)
        if not send_atts:
            return

        async def _upload() -> None:
            try:
                client = self._client_for(next_member["id"])
                if hasattr(client, "preupload_attachments"):
                    await asyncio.wait_for(client.preupload_attachments(send_atts), timeout=25.0)
            except Exception:
                log.debug("speculative preupload skipped for %s", next_member["id"], exc_info=True)

        task = asyncio.create_task(_upload())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _prepare_queue_step(
        self,
        room: dict,
        member: dict,
        round_idx: int,
        total_rounds: int,
        remaining: list[tuple[dict, int]],
        nominations: list[tuple[dict, dict]],
        prev_account_id: str,
        active_atts: list[dict] | None = None,
    ) -> None:
        if remaining:
            self._spawn_next_speaker_prep(room, remaining[0][0], active_atts or [])
        if room.get("kind") == "group":
            self._emit_discussion_progress(
                room["id"], "discuss",
                speaker=member["name"],
                next_speaker=remaining[0][0]["name"] if remaining else "",
                round_idx=round_idx, total_rounds=total_rounds,
                votes=self._tally_vote_counts(nominations),
            )
        if prev_account_id and prev_account_id != member["id"]:
            bus.publish("agent.relay", {"room_id": room["id"], "from_id": prev_account_id, "to_id": member["id"]})

    async def _run_discussion_queue(
        self,
        room: dict,
        plan: list[tuple[dict, int]],
        user_text: str,
        *,
        mode: str,
        total_rounds: int,
        active_atts: list[dict],
        active_media_summary: str,
        want_exec: bool,
        cancel_ev: asyncio.Event,
        reply_preview: dict | None,
    ) -> tuple[str, list[tuple[dict, dict]]]:
        """Run group/direct responders strictly sequentially so each reads prior replies."""
        remaining = list(plan)
        room_members = room.get("members", [])
        already_followed: set[str] = set()
        nominations: list[tuple[dict, dict]] = []
        prev_output, prev_account_id, last_output = "", "", ""
        is_group = room.get("kind") == "group"

        while remaining and not cancel_ev.is_set():
            member, round_idx = remaining.pop(0)
            self._prepare_queue_step(room, member, round_idx, total_rounds, remaining, nominations, prev_account_id, active_atts)
            send_atts = self._attachments_for_member(room["id"], member["id"], active_atts)
            turn_meta: dict[str, Any] = {}
            out = await self._run_single_reply(
                room, member, user_text,
                mode=mode, round_idx=round_idx, total_rounds=total_rounds,
                prev_relay_output=prev_output, attachments=send_atts or None,
                cancel_ev=cancel_ev, reply_preview=reply_preview,
                active_media_summary=active_media_summary, want_exec=want_exec,
                turn_meta=turn_meta,
            )
            if turn_meta.get("ok") and send_atts:
                self._mark_attachments_delivered(room["id"], member["id"], send_atts)
            prev_output = out or prev_output
            last_output = out or last_output
            prev_account_id = member["id"]
            if is_group and turn_meta.get("ok") and out:
                remaining = self._advance_discussion_queue(
                    remaining, out, round_idx, member, room_members, mode, already_followed, nominations,
                )
        return last_output, nominations

    @staticmethod
    def _reviewer_sort_key(member: dict) -> int:
        duty = gemini_member_duty(member)
        if duty == "reviewer":
            return 0
        if duty == "advisor_reviewer" or str(member.get("org_role") or "") == "mandor":
            return 1
        return 2

    async def _run_peer_reviews(
        self,
        room: dict,
        elected: dict,
        room_members: list[dict],
        user_text: str,
        review_atts: list[dict],
        review_summary: str,
        exec_reply_preview: dict | None,
        cancel_ev: asyncio.Event,
        *,
        max_reviewers: int = 3,
    ) -> tuple[str, list[tuple[dict, str, str]]]:
        reviewers = sorted(
            (m for m in room_members if m["id"] != elected["id"] and can_review_qc(m)),
            key=self._reviewer_sort_key,
        )[:max_reviewers]
        last_out = ""
        verdicts: list[tuple[dict, str, str]] = []
        for idx, rev in enumerate(reviewers):
            if cancel_ev.is_set():
                break
            nxt_name = reviewers[idx + 1]["name"] if idx + 1 < len(reviewers) else ""
            self._emit_discussion_progress(
                room["id"], "review", speaker=rev["name"], next_speaker=nxt_name,
                executor=elected["name"],
                verdicts=[{"name": m["name"], "verdict": v} for m, v, _r in verdicts],
            )
            bus.publish("agent.relay", {"room_id": room["id"], "from_id": elected["id"], "to_id": rev["id"]})
            rev_out = await self._run_single_reply(
                room, rev, user_text,
                mode="review", round_idx=1, total_rounds=1,
                prev_relay_output="", attachments=review_atts or None,
                cancel_ev=cancel_ev, reply_preview=exec_reply_preview,
                active_media_summary=review_summary, executor_name=elected["name"],
                force_attach=True,
            )
            v_kind, v_reason = parse_review_verdict(rev_out)
            verdicts.append((rev, v_kind, v_reason))
            last_out = rev_out or last_out
        return last_out, verdicts

    async def _maybe_run_auto_revision(
        self,
        room: dict,
        elected: dict,
        room_members: list[dict],
        user_text: str,
        active_atts: list[dict],
        active_media_summary: str,
        feedback: str,
        cancel_ev: asyncio.Event,
    ) -> str:
        self._emit_discussion_progress(room["id"], "revise", speaker=elected["name"], executor=elected["name"])
        rev_meta: dict[str, Any] = {}
        rev_out = await self._run_single_reply(
            room, elected, user_text,
            mode="revise", round_idx=1, total_rounds=1,
            prev_relay_output=feedback, attachments=active_atts or None,
            cancel_ev=cancel_ev, active_media_summary=active_media_summary,
            executor_name=elected["name"], force_attach=True, turn_meta=rev_meta,
        )
        if not rev_meta.get("ok") or cancel_ev.is_set():
            return rev_out
        deliverable = self._resolve_attachments(rev_meta.get("saved_media") or [], room["id"]) or active_atts
        summary = format_attachments_summary(deliverable) or active_media_summary
        mid = rev_meta.get("msg_id")
        preview = {"id": mid, "sender_name": elected["name"], "content": rev_out[:240]} if mid else None
        recheck_out, recheck_verdicts = await self._run_peer_reviews(
            room, elected, room_members, user_text, deliverable, summary, preview, cancel_ev, max_reviewers=1,
        )
        self._emit_discussion_progress(
            room["id"], "review", executor=elected["name"],
            verdicts=[{"name": m["name"], "verdict": v} for m, v, _r in recheck_verdicts],
        )
        return recheck_out or rev_out

    async def _finish_executor_with_review(
        self,
        room: dict,
        elected: dict,
        room_members: list[dict],
        user_text: str,
        exec_out: str,
        exec_meta: dict[str, Any],
        active_atts: list[dict],
        active_media_summary: str,
        cancel_ev: asyncio.Event,
    ) -> str:
        if active_atts:
            self._mark_attachments_delivered(room["id"], elected["id"], active_atts)
        deliverable_atts = self._resolve_attachments(exec_meta.get("saved_media") or [], room["id"])
        review_atts = deliverable_atts or active_atts
        review_summary = format_attachments_summary(review_atts) or active_media_summary
        exec_msg_id = exec_meta.get("msg_id")
        exec_preview = {"id": exec_msg_id, "sender_name": elected["name"], "content": exec_out[:240]} if exec_msg_id else None
        rev_out, verdicts = await self._run_peer_reviews(
            room, elected, room_members, user_text, review_atts, review_summary, exec_preview, cancel_ev,
        )
        if room.get("auto_revise", 1) and not cancel_ev.is_set():
            do_rev, feedback = needs_auto_revision(verdicts)
            if do_rev:
                revised_out = await self._maybe_run_auto_revision(
                    room, elected, room_members, user_text, active_atts, active_media_summary, feedback, cancel_ev,
                )
                return revised_out or rev_out or exec_out
        return rev_out or exec_out

    async def _maybe_run_single_executor_and_review(
        self,
        room: dict,
        user_text: str,
        nominations: list[tuple[dict, dict]],
        active_atts: list[dict],
        active_media_summary: str,
        cancel_ev: asyncio.Event,
    ) -> str:
        """Execute with ONE elected agent, have peers score it, and auto-revise once if needed."""
        room_members = [m for m in room.get("members", []) if m.get("enabled", 1)]
        elected = elect_single_executor(nominations, room_members)
        if not elected or cancel_ev.is_set():
            return ""
        self._emit_discussion_progress(
            room["id"], "execute", speaker=elected["name"],
            votes=self._tally_vote_counts(nominations), executor=elected["name"],
        )
        exec_meta: dict[str, Any] = {}
        exec_out = await self._run_single_reply(
            room, elected, user_text,
            mode="execute", round_idx=1, total_rounds=1,
            prev_relay_output="", attachments=active_atts or None,
            cancel_ev=cancel_ev, active_media_summary=active_media_summary,
            executor_name=elected["name"], force_attach=True, turn_meta=exec_meta,
        )
        if not exec_meta.get("ok") or cancel_ev.is_set():
            return exec_out
        return await self._finish_executor_with_review(
            room, elected, room_members, user_text, exec_out, exec_meta, active_atts, active_media_summary, cancel_ev,
        )

    async def _run_turn_locked(self, room_id, user_text, attachments, on_complete, *, reply_preview=None) -> None:
        last_output = ""
        cancel_ev = asyncio.Event()
        self._cancel_events[room_id] = cancel_ev
        try:
            with db.get_db() as conn:
                room = db.get_room(conn, room_id)
            if not room:
                return
            plan, mode = plan_responders(room, room.get("members", []), user_text, reply_preview=reply_preview)
            if not plan:
                return
            total_rounds = max(r for _, r in plan)
            active_atts = self._resolve_active_room_attachments(room_id, attachments)
            active_media_summary = format_attachments_summary(active_atts)
            is_group = room.get("kind") == "group"
            want_exec = is_group and mode in ("discuss", "majelis", "all", "relay") and wants_execution_consensus(user_text)
            last_output, nominations = await self._run_discussion_queue(
                room, plan, user_text,
                mode=mode, total_rounds=total_rounds,
                active_atts=active_atts, active_media_summary=active_media_summary,
                want_exec=want_exec, cancel_ev=cancel_ev, reply_preview=reply_preview,
            )
            if want_exec and nominations and not cancel_ev.is_set():
                exec_last = await self._maybe_run_single_executor_and_review(
                    room, user_text, nominations, active_atts, active_media_summary, cancel_ev,
                )
                if exec_last:
                    last_output = exec_last
        finally:
            self._cancel_events.pop(room_id, None)
            self._emit_discussion_progress(room_id, "idle")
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
        sem = asyncio.Semaphore(3)

        async def _one(ref: str):
            async with sem:
                return await client.download_media(ref)

        results = await asyncio.gather(*(_one(r) for r in res.media_refs), return_exceptions=True)
        downloaded = [r for r in results if isinstance(r, tuple) and len(r) == 2]
        return self._save_generated_files(room_id, msg_id, downloaded)

    def _finalize_reply_message(
        self,
        room_id: str,
        member: dict,
        msg_id: int,
        res: ReplyResult,
        saved_media: list[dict],
        *,
        reply_to_id: int | None = None,
    ) -> dict | None:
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
                reply_to_id=reply_to_id,
            )

    def _pick_failover_account(self, failed_account_id: str) -> dict | None:
        """Pick the healthiest alternate enabled account with highest remaining quota."""
        with db.get_db() as conn:
            best = db.best_karyawan(conn, exclude_id=failed_account_id)
            if best:
                return db.get_account(conn, best["id"])
            for h in db.account_health(conn):
                if (
                    h["id"] != failed_account_id
                    and h.get("enabled", 1)
                    and (h.get("kind") or "muse") == "muse"
                    and not h["cooldown"]
                    and h["quota_alert"] != "habis"
                ):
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
            self._record_breaker_outcome(conn, member["id"], res.ok, "" if res.ok else res.error)
            if res.ok:
                db.set_account_status(conn, member["id"], "online", error="")
                self._apply_reply_markers(conn, room, member["id"], user_text, res.text, saved_media or [])
        if res.ok:
            bus.publish("accounts.changed", {"account_id": member["id"], "status": "online"})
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
            if db.save_quota_snapshot(conn, member_id, text):
                bus.publish("usage.changed", {"account_id": member_id})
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
            if room.get("auto_allow") and db.kv_get(conn, "auto_allow_kill", "0") != "1":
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

    def _apply_agent_reactions(self, room_id: str, reply_msg_id: int, actor_name: str, emojis: list[str]) -> None:
        if not emojis:
            return
        with db.get_db() as conn:
            row = conn.execute(
                "SELECT id FROM messages WHERE room_id = ? AND sender_kind = 'user' AND id < ? ORDER BY id DESC LIMIT 1",
                (room_id, reply_msg_id),
            ).fetchone()
            if not row:
                return
            for em in emojis:
                try:
                    updated = db.toggle_message_reaction(conn, room_id, int(row["id"]), em, actor=actor_name)
                    if updated:
                        bus.publish("message.updated", {"room_id": room_id, "message": updated})
                except ValueError:
                    continue

    def _spawn_late_quota_watch(self, room_id: str, msg_id: int, member_id: str, client: Any, res: ReplyResult) -> None:
        async def _watch() -> None:
            async with self._quota_watch_sem:
                follow = await self._poll_quota_followup(client, res.session_id, res.baseline_seq)
            if not follow:
                return
            with db.get_db() as conn:
                saved = db.save_quota_snapshot(conn, member_id, follow)
                updated = db.update_message(conn, msg_id, content=follow, status="done") if saved else None
            if saved:
                if updated:
                    bus.publish("message.updated", {"room_id": room_id, "message": updated})
                bus.publish("usage.changed", {"account_id": member_id})

        task = asyncio.create_task(_watch())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _spawn_trailing_widget_watch(self, room_id: str, msg_id: int, client: Any, res: ReplyResult) -> None:
        async def _watch() -> None:
            try:
                merged_text, merged_refs, _seq = await client.check_trailing_widgets(
                    res.session_id, res.text, list(res.media_refs), res.baseline_seq
                )
                extra_refs = [r for r in merged_refs if r not in res.media_refs]
                text_changed = bool(merged_text and merged_text != res.text)
                if not text_changed and not extra_refs:
                    return
                updated = None
                if text_changed:
                    with db.get_db() as conn:
                        updated = db.update_message(conn, msg_id, content=merged_text, status="done")
                if extra_refs:
                    patch_res = ReplyResult(
                        ok=True, text=merged_text, session_id=res.session_id,
                        baseline_seq=res.baseline_seq, media_refs=tuple(extra_refs),
                    )
                    await self._download_reply_media(room_id, msg_id, client, patch_res)
                    with db.get_db() as conn:
                        updated = db.get_message(conn, msg_id)
                if updated:
                    bus.publish("message.updated", {"room_id": room_id, "message": updated})
            except Exception:
                log.debug("trailing widget watch failed", exc_info=True)

        task = asyncio.create_task(_watch())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _schedule_post_reply_tasks(self, room_id: str, msg_id: int, member_id: str, user_text: str, client: Any, res: ReplyResult) -> None:
        if not res.ok:
            return
        if res.session_id and "[PILIHAN-MUSE]" not in (res.text or "") and hasattr(client, "check_trailing_widgets"):
            self._spawn_trailing_widget_watch(room_id, msg_id, client, res)
        if res.media_refs:
            self._spawn_nonblocking_media_fetch(room_id, msg_id, client, res)
        elif QUOTA_MARKER in user_text and not db.is_valid_quota_report(db.parse_quota_report(res.text), res.text):
            self._spawn_late_quota_watch(room_id, msg_id, member_id, client, res)
        else:
            self._spawn_late_media_watch(room_id, msg_id, client, res, is_video=is_video_intent(user_text, res.text))

    def _strip_and_apply_reactions(self, room_id: str, msg_id: int, actor_name: str, res: ReplyResult) -> ReplyResult:
        if not (res.ok and res.text):
            return res
        clean_text, emojis = extract_agent_react_tags(res.text)
        if not emojis:
            return res
        self._apply_agent_reactions(room_id, msg_id, actor_name, emojis)
        return ReplyResult(
            ok=res.ok, text=clean_text, error=res.error,
            session_id=res.session_id, baseline_seq=res.baseline_seq, media_refs=res.media_refs,
        )

    def _spawn_nonblocking_media_fetch(self, room_id: str, msg_id: int, active_client: Any, res: ReplyResult) -> None:
        async def _fetch() -> None:
            try:
                saved = await self._download_reply_media(room_id, msg_id, active_client, res)
                if not saved:
                    return
                with db.get_db() as conn:
                    msg = db.get_message(conn, msg_id)
                if msg:
                    bus.publish("message.updated", {"room_id": room_id, "message": msg})
                bus.publish("media.ready", {
                    "room_id": room_id, "message_id": msg_id,
                    "count": len(saved), "filenames": [s["filename"] for s in saved],
                })
            except Exception:
                log.debug("nonblocking media fetch failed", exc_info=True)

        task = asyncio.create_task(_fetch())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _spawn_auto_allow(self, room: dict, member: dict, client: Any) -> asyncio.Task | None:
        if not ((room.get("auto_allow") or member.get("auto_allow")) and hasattr(client, "approve_pending")):
            return None

        async def _auto_allow() -> None:
            while True:
                try:
                    await self._poll_one_approval(member["id"], client)
                except Exception:
                    log.debug("suppressed exception", exc_info=True)
                await asyncio.sleep(2.5)

        return asyncio.create_task(_auto_allow())

    def _phase_snippet(self, mode: str, round_idx: int, total_rounds: int, executor_name: str) -> str:
        if mode == "execute":
            return f"Eksekutor Terpilih · {executor_name or 'mengerjakan'}…"
        if mode == "revise":
            return f"Revisi Otomatis (1×) · {executor_name or 'eksekutor'}…"
        if mode == "review":
            return f"Penilai (QC) · menilai hasil {executor_name or 'eksekutor'}…"
        phase = MAJELIS_PHASES.get(round_idx) if mode == "majelis" else None
        if phase:
            return f"Fase {round_idx}/3 {phase} · membaca konteks…"
        if mode == "discuss" and total_rounds > 1:
            return f"Diskusi · Putaran {round_idx}/{total_rounds} · membaca konteks…"
        if total_rounds > 1:
            return f"Putaran {round_idx}/{total_rounds} · membaca konteks…"
        return "Sedang membaca konteks…"

    def _strip_reply_tag_for_turn(
        self, res: ReplyResult, mode: str, reply_preview: dict | None
    ) -> tuple[ReplyResult, int | None]:
        reply_to_id: int | None = None
        if res.ok and res.text:
            clean_text, parsed_reply_id = extract_reply_target_tag(res.text)
            reply_to_id = parsed_reply_id
            if clean_text != res.text:
                res = ReplyResult(
                    ok=res.ok, text=clean_text, error=res.error,
                    session_id=res.session_id, baseline_seq=res.baseline_seq, media_refs=res.media_refs,
                )
        if reply_to_id is None and mode == "review" and reply_preview and reply_preview.get("id"):
            reply_to_id = int(reply_preview["id"])
        return res, reply_to_id

    def _build_reply_callbacks(
        self, room_id: str, msg_id: int, member_id: str, member_name: str, round_idx: int, total_rounds: int
    ) -> tuple[Callable[[str], None], Callable[[dict], None]]:
        last_state_emit = [0.0]

        def on_delta(full_text: str) -> None:
            import time as _t
            bus.publish("message.delta", {"room_id": room_id, "id": msg_id, "content": full_text})
            now = _t.monotonic()
            if (now - last_state_emit[0]) >= 0.15:
                last_state_emit[0] = now
                bus.publish("agent.state", {
                    "room_id": room_id, "account_id": member_id, "name": member_name,
                    "state": "typing", "round": round_idx, "total_rounds": total_rounds, "snippet": full_text[-90:],
                })

        def on_activity(step: dict) -> None:
            bus.publish("agent.activity", {
                "room_id": room_id, "message_id": msg_id, "account_id": member_id, "step": step,
            })

        return on_delta, on_activity

    async def _invoke_client_reply(
        self,
        client: Any,
        room: dict,
        member: dict,
        prompt: str,
        attachments: list[dict] | None,
        on_delta: Callable[[str], None],
        on_activity: Callable[[dict], None],
        cancel_ev: asyncio.Event,
    ) -> ReplyResult:
        import inspect as _inspect
        reply_kwargs: dict[str, Any] = {
            "session_id": member.get("muse_session_id") or "",
            "room_title": room["name"],
            "attachments": attachments,
            "on_delta": on_delta,
            "cancel_event": cancel_ev,
        }
        if "on_activity" in _inspect.signature(client.reply).parameters:
            reply_kwargs["on_activity"] = on_activity
        acct_lock = self._account_locks.setdefault(member["id"], asyncio.Lock())
        approve_task = self._spawn_auto_allow(room, member, client)
        try:
            async with acct_lock:  # one in-flight turn per Muse account, across rooms
                return await asyncio.wait_for(client.reply(prompt, **reply_kwargs), timeout=WATCHDOG_SECONDS)
        except asyncio.TimeoutError:
            return ReplyResult(ok=False, error="Timeout menunggu balasan VM Muse (240 detik).")
        except Exception as exc:
            return ReplyResult(ok=False, error=str(exc)[:300])
        finally:
            if approve_task is not None:
                approve_task.cancel()

    async def _finalize_and_emit_reply(
        self,
        room: dict,
        active_member: dict,
        active_client: Any,
        msg_id: int,
        user_text: str,
        prompt: str,
        res: ReplyResult,
        *,
        mode: str,
        round_idx: int,
        reply_preview: dict | None,
        turn_meta: dict[str, Any] | None,
    ) -> None:
        room_id = room["id"]
        res = self._strip_and_apply_reactions(room_id, msg_id, active_member["name"], res)
        res, reply_to_id = self._strip_reply_tag_for_turn(res, mode, reply_preview)
        sync_media = (mode in ("execute", "revise") or AVATAR_MARKER in user_text) and res.ok and bool(res.media_refs)
        saved_media = await self._download_reply_media(room_id, msg_id, active_client, res) if sync_media else []
        updated = self._finalize_reply_message(room_id, active_member, msg_id, res, saved_media, reply_to_id=reply_to_id)
        self._record_reply_telemetry(room, active_member, user_text, prompt, res, saved_media)
        if mode == "majelis" and round_idx == 3 and res.ok and res.text.strip():
            self._record_majelis_synthesis(room, active_member, res.text)
        bus.publish("message.updated", {"room_id": room_id, "message": updated})
        bus.publish("agent.state", {
            "room_id": room_id, "account_id": active_member["id"], "name": active_member["name"],
            "state": "done" if res.ok else "error",
            "snippet": (res.text[:80] if res.ok else res.error[:60]),
        })
        if not saved_media:
            self._schedule_post_reply_tasks(room_id, msg_id, active_member["id"], user_text, active_client, res)
        if turn_meta is not None:
            turn_meta.update({"ok": bool(res.ok), "msg_id": msg_id, "saved_media": saved_media})

    async def _try_proxy_failover(
        self,
        room: dict,
        acct: dict,
        member: dict,
        prompt: str,
        attachments: list[dict] | None,
        on_delta: Callable[[str], None],
        on_activity: Callable[[dict], None],
        cancel_ev: asyncio.Event,
        res: ReplyResult,
    ) -> tuple[Any, ReplyResult] | None:
        if res.ok or cancel_ev.is_set() or not self.resolve_proxy(acct) or not is_proxy_connect_error(res.error):
            return None
        bus.publish("agent.state", {
            "room_id": room["id"], "account_id": member["id"], "name": member["name"],
            "state": "thinking", "snippet": "Proxy gagal — pindah otomatis ke proxy standby…",
        })
        fo = await self.auto_failover_proxy(member["id"], verify_live=True, mark_old_dead=True)
        if not fo.get("ok"):
            detail = fo.get("detail", "tidak ada standby hidup")
            return None, ReplyResult(ok=False, error=f"{res.error} | Auto-recover proxy: {detail}")
        with db.get_db() as conn:
            fresh_acct = db.get_account(conn, member["id"])
        if not fresh_acct:
            return None, res
        fresh_client = self._get_client(fresh_acct)
        retry_res = await self._invoke_client_reply(fresh_client, room, member, prompt, attachments, on_delta, on_activity, cancel_ev)
        return fresh_client, retry_res

    async def _run_reply_with_failovers(
        self,
        client: Any,
        room: dict,
        acct: dict,
        member: dict,
        prompt: str,
        attachments: list[dict] | None,
        on_delta: Callable[[str], None],
        on_activity: Callable[[dict], None],
        cancel_ev: asyncio.Event,
    ) -> tuple[Any, dict, ReplyResult]:
        res = await self._invoke_client_reply(client, room, member, prompt, attachments, on_delta, on_activity, cancel_ev)
        active_client, active_member = client, member
        px_pack = await self._try_proxy_failover(room, acct, member, prompt, attachments, on_delta, on_activity, cancel_ev, res)
        if px_pack is not None:
            px_client, res = px_pack
            if px_client is not None:
                active_client = px_client
        if detect_quota_or_video_limit(res.error if not res.ok else res.text) and not cancel_ev.is_set():
            with db.get_db() as conn:
                db.note_account_result(conn, member["id"], False, "busy")
            alt_pack = await self._try_quota_failover(room, member, prompt, attachments, on_delta, cancel_ev)
            if alt_pack is not None:
                alt_acct, active_client, res = alt_pack
                active_member = {**member, "id": alt_acct["id"], "name": alt_acct["name"]}
        return active_client, active_member, res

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
        reply_preview: dict | None = None,
        active_media_summary: str = "",
        want_exec: bool = False,
        executor_name: str = "",
        force_attach: bool = False,
        turn_meta: dict[str, Any] | None = None,
    ) -> str:
        del force_attach
        room_id = room["id"]
        snippet = self._phase_snippet(mode, round_idx, total_rounds, executor_name or member["name"])
        bus.publish("typing", {"room_id": room_id, "active": True, "speaker": member["name"], "round": round_idx, "total_rounds": total_rounds})
        bus.publish("agent.state", {"room_id": room_id, "account_id": member["id"], "name": member["name"], "state": "thinking", "round": round_idx, "total_rounds": total_rounds, "snippet": snippet})
        with db.get_db() as conn:
            acct = db.get_account(conn, member["id"])
            history = db.list_messages(conn, room_id, limit=30)
            active_tasks = db.list_tasks(conn, room_id)
            placeholder = db.add_message(
                conn, room_id, member["id"], member["name"], "muse", "", status="streaming",
                muse_session_id=(member.get("muse_session_id") or "") if room.get("kind") == "direct" else "",
            )
        bus.publish("message.created", {"room_id": room_id, "message": placeholder})
        if not acct:
            updated = self._finalize_reply_message(room_id, member, placeholder["id"], ReplyResult(ok=False, error="Akun Muse tidak ditemukan."), [])
            bus.publish("message.updated", {"room_id": room_id, "message": updated})
            return prev_relay_output
        prompt = build_prompt(
            room, member, history, user_text,
            mode=mode, round_idx=round_idx, prev_relay_output=prev_relay_output,
            active_tasks=active_tasks, reply_preview=reply_preview,
            total_rounds=total_rounds, active_media_summary=active_media_summary,
            want_exec=want_exec, executor_name=executor_name,
        )
        on_delta, on_activity = self._build_reply_callbacks(room_id, placeholder["id"], member["id"], member["name"], round_idx, total_rounds)
        try:
            client = self._get_client(acct)
        except Exception as exc:
            updated = self._finalize_reply_message(room_id, member, placeholder["id"], ReplyResult(ok=False, error=f"Cookie akun tidak bisa dibuka: {str(exc)[:200]}"), [])
            bus.publish("message.updated", {"room_id": room_id, "message": updated})
            return prev_relay_output
        active_client, active_member, res = await self._run_reply_with_failovers(
            client, room, acct, member, prompt, attachments, on_delta, on_activity, cancel_ev,
        )
        await self._finalize_and_emit_reply(
            room, active_member, active_client, placeholder["id"], user_text, prompt, res,
            mode=mode, round_idx=round_idx, reply_preview=reply_preview, turn_meta=turn_meta,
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
