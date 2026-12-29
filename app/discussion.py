"""Pure helpers for sequential group discussion, inter-agent replies/@tags,
and single-executor consensus + peer review orchestration.
"""

from __future__ import annotations

import re
from typing import Any

_REPLY_TAG_RE = re.compile(r"\[REPLY\s*:\s*#?(\d+)\s*\]", re.IGNORECASE)
_EXECUTOR_TAG_RE = re.compile(r"\[EKSEKUTOR\s*:\s*([^\]]{1,64})\]", re.IGNORECASE)
_EXEC_INTENT_KEYWORDS = (
    "perbaiki",
    "perbaik",
    "revisi",
    "buatkan",
    "buat ",
    "bikin",
    "generate",
    "edit ",
    "tunjuk",
    "penanggung jawab",
    "eksekutor",
    "kerjakan",
    "ubah ",
    "desain",
)
MAX_FOLLOWUPS_PER_TURN = 2


def _fmt_size(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    if size_bytes >= 1024:
        return f"{max(1, round(size_bytes / 1024))} KB"
    return f"{max(0, size_bytes)} B"


def _kind_label(mime: str) -> str:
    low = (mime or "").lower()
    if low.startswith("image/"):
        return "GAMBAR"
    if low.startswith("video/"):
        return "VIDEO"
    if low.startswith("audio/"):
        return "AUDIO"
    return "FILE"


def format_attachments_summary(attachments: list[dict[str, Any]] | None) -> str:
    """Return a concise, unambiguous media-type summary for history & prompts."""
    if not attachments:
        return ""
    parts: list[str] = []
    for att in attachments:
        if not isinstance(att, dict):
            continue
        name = str(att.get("filename") or "lampiran").strip()
        mime = str(att.get("mime_type") or "application/octet-stream").strip()
        size = int(att.get("size_bytes") or 0)
        label = _kind_label(mime)
        size_part = f", {_fmt_size(size)}" if size > 0 else ""
        parts.append(f"{label} {name} ({mime}{size_part})")
    return "; ".join(parts)


def extract_reply_target_tag(text: str) -> tuple[str, int | None]:
    """Strip ``[REPLY:#id]`` marker and return ``(clean_text, msg_id_or_None)``."""
    raw = text or ""
    match = _REPLY_TAG_RE.search(raw)
    if not match:
        return raw, None
    msg_id = int(match.group(1))
    clean = _REPLY_TAG_RE.sub("", raw)
    clean = re.sub(r"[ \t]{2,}", " ", clean).strip()
    return clean, msg_id


def _clean_candidate_name(raw: str) -> str:
    cleaned = (raw or "").strip().strip("*`_\"' ")
    if cleaned.startswith("@"):
        cleaned = cleaned[1:].strip()
    return cleaned


def _match_member_by_name(name: str, members: list[dict[str, Any]]) -> dict[str, Any] | None:
    target = _clean_candidate_name(name).lower()
    if not target:
        return None
    enabled = [m for m in members if m.get("enabled", 1)]
    for m in enabled:
        if str(m.get("name") or "").strip().lower() == target:
            return m
    for m in enabled:
        m_low = str(m.get("name") or "").strip().lower()
        if m_low and (m_low in target or target in m_low):
            return m
    return None


def is_vm_executor_candidate(member: dict[str, Any]) -> bool:
    """Only enabled muse.ai Linux VM accounts may execute files, scripts, or media."""
    return bool(member.get("enabled", 1)) and (member.get("kind") or "muse") == "muse"


def gemini_member_duty(member: dict[str, Any]) -> str:
    if (member.get("kind") or "muse") != "gemini":
        return ""
    return str(member.get("agent_duty") or "advisor_reviewer").strip().lower()


def can_advise_in_discussion(member: dict[str, Any]) -> bool:
    if not member.get("enabled", 1):
        return False
    duty = gemini_member_duty(member)
    return not duty or duty in ("advisor", "advisor_reviewer")


def can_review_qc(member: dict[str, Any]) -> bool:
    if not member.get("enabled", 1):
        return False
    duty = gemini_member_duty(member)
    return not duty or duty in ("reviewer", "advisor_reviewer")


def is_priority_qc_reviewer(member: dict[str, Any]) -> bool:
    return str(member.get("org_role") or "") == "mandor" or (
        (member.get("kind") or "muse") == "gemini" and can_review_qc(member)
    )


def extract_executor_nomination(text: str, members: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Parse ``[EKSEKUTOR: Nama]`` from an agent message and match an enabled VM member."""
    matches = _EXECUTOR_TAG_RE.findall(text or "")
    if not matches:
        return None
    return _match_member_by_name(matches[-1], [m for m in members if is_vm_executor_candidate(m)])


def wants_execution_consensus(user_text: str) -> bool:
    """Return True when the user asks agents to fix/create/edit/revise or pick one executor."""
    low = (user_text or "").lower().strip()
    if not low:
        return False
    return any(kw in low for kw in _EXEC_INTENT_KEYWORDS)


def elect_single_executor(
    nominations: list[tuple[dict[str, Any], dict[str, Any]]],
    members: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Pick exactly one VM executor from ``(voter, nominee)`` pairs.

    Tie-break priority:
    1. Highest vote count.
    2. Nominated by a ``mandor`` member.
    3. Earliest nomination order.
    """
    if not nominations:
        return None
    enabled_by_id = {m["id"]: m for m in members if is_vm_executor_candidate(m)}
    votes: dict[str, int] = {}
    mandor_pick: set[str] = set()
    first_seen: dict[str, int] = {}
    for idx, (voter, nominee) in enumerate(nominations):
        nid = nominee.get("id")
        if not nid or nid not in enabled_by_id:
            continue
        votes[nid] = votes.get(nid, 0) + 1
        first_seen.setdefault(nid, idx)
        if str(voter.get("org_role") or "") == "mandor":
            mandor_pick.add(nid)
    if not votes:
        return None
    winner_id = min(
        votes.keys(),
        key=lambda nid: (-votes[nid], 0 if nid in mandor_pick else 1, first_seen[nid]),
    )
    return enabled_by_id[winner_id]


def _mentioned_ids_in_order(reply_text: str, candidates: list[dict[str, Any]], speaker_id: str) -> list[str]:
    found: list[tuple[int, str]] = []
    for member in candidates:
        mid = member.get("id")
        name = str(member.get("name") or "").strip()
        if not mid or mid == speaker_id or not name:
            continue
        pat = re.compile(r"@" + re.escape(name) + r"(?=$|[\s,.:;!?)\]}])", re.IGNORECASE)
        m = pat.search(reply_text or "")
        if m:
            found.append((m.start(), mid))
    found.sort(key=lambda item: item[0])
    return list(dict.fromkeys(mid for _, mid in found))


def reorder_queue_for_mentions(
    remaining: list[tuple[dict[str, Any], int]],
    reply_text: str,
    current_round: int,
    speaker_id: str,
) -> list[tuple[dict[str, Any], int]]:
    """Move ``@tagged`` pending members in ``current_round`` to the front of ``remaining``."""
    if not remaining or not reply_text:
        return remaining
    round_members = [m for m, r in remaining if r == current_round]
    tagged = _mentioned_ids_in_order(reply_text, round_members, speaker_id)
    if not tagged:
        return remaining
    tagged_set = set(tagged)
    front: list[tuple[dict[str, Any], int]] = []
    for tid in tagged:
        for item in remaining:
            if item[1] == current_round and item[0]["id"] == tid:
                front.append(item)
                break
    rest = [item for item in remaining if not (item[1] == current_round and item[0]["id"] in tagged_set)]
    return front + rest


def find_followup_mentions(
    reply_text: str,
    members: list[dict[str, Any]],
    speaker_id: str,
    already_followed: set[str],
    remaining_ids: set[str],
) -> list[dict[str, Any]]:
    """Return at most 1 follow-up member explicitly ``@tagged`` by ``speaker_id``."""
    if len(already_followed) >= MAX_FOLLOWUPS_PER_TURN or not reply_text:
        return []
    enabled = [m for m in members if m.get("enabled", 1)]
    tagged_ids = _mentioned_ids_in_order(reply_text, enabled, speaker_id)
    by_id = {m["id"]: m for m in enabled}
    for tid in tagged_ids:
        if tid not in remaining_ids and tid not in already_followed and tid in by_id:
            return [by_id[tid]]
    return []


def _format_peer_list(room_members: list[dict[str, Any]], speaker_id: str) -> str:
    peers = [
        f"@{m['name']} ({m.get('desk_role') or 'Agen'})"
        for m in room_members
        if m.get("enabled", 1) and m.get("id") != speaker_id
    ]
    return ", ".join(peers) if peers else "(tidak ada rekan lain)"


_VERDICT_RE = re.compile(r"VERDICT\s*:\s*(LOLOS|PERLU\s+REVISI)\s*(?:[—\-:]\s*(.+))?", re.IGNORECASE)


def parse_review_verdict(text: str) -> tuple[str, str]:
    """Parse ``VERDICT: LOLOS`` or ``VERDICT: PERLU REVISI — <reason>`` from a QC reply."""
    matches = list(_VERDICT_RE.finditer(text or ""))
    if not matches:
        return "unknown", ""
    last = matches[-1]
    raw_kind = last.group(1).strip().lower()
    reason = (last.group(2) or "").strip()[:240]
    return ("lolos" if raw_kind == "lolos" else "revisi"), reason


def needs_auto_revision(verdicts: list[tuple[dict[str, Any], str, str]]) -> tuple[bool, str]:
    """Return ``(should_revise, feedback_summary)`` for at most 1 automatic revision pass."""
    revisi_items = [(m, r) for m, v, r in verdicts if v == "revisi"]
    if not revisi_items:
        return False, ""
    lolos_count = sum(1 for _m, v, _r in verdicts if v == "lolos")
    priority_revisi = any(is_priority_qc_reviewer(m) for m, _r in revisi_items)
    if not priority_revisi and len(revisi_items) < lolos_count:
        return False, ""
    notes = "\n".join(
        f"- {m.get('name', 'Penilai')}: {r or 'Perlu perbaikan sesuai tujuan pemilik.'}"
        for m, r in revisi_items
    )
    return True, notes


def _build_discuss_lines(
    mode: str,
    round_idx: int,
    total_rounds: int,
    member: dict[str, Any],
    room_members: list[dict[str, Any]],
    want_exec: bool,
) -> list[str]:
    peer_list = _format_peer_list(room_members, str(member.get("id") or ""))
    lines = [
        f"[Protokol Diskusi Bergantian — Putaran {round_idx}/{max(1, total_rounds)}]",
        f"Rekan di ruang ini: {peer_list}.",
        "- Baca pesan agen sebelumnya di riwayat lalu jawab secara spesifik — jangan mengulang hal yang sudah disepakati.",
        "- Untuk membalas pesan tertentu, awali jawaban dengan `[REPLY:#id]` (ganti id sesuai angka `#id` di riwayat).",
        "- Sebut `@NamaAgen` bila ingin menanggapi atau mengarahkan pertanyaan ke rekan tertentu.",
        "- JANGAN membuat/generate file hasil atau skrip final selama fase diskusi.",
    ]
    if (member.get("kind") or "muse") == "gemini":
        lines.append(
            "[BATAS PERAN GEMINI — KHUSUS SARAN & PENILAI (TANPA VM)]: "
            "Fokus memberi saran tajam, kritik ide, atau penilaian kualitas. "
            "JANGAN mengklaim membuat/menyimpan file sendiri dan jangan menunjuk dirimu sebagai eksekutor."
        )
    if want_exec:
        vm_names = [str(m.get("name") or "") for m in room_members if is_vm_executor_candidate(m)]
        cand_hint = f" Kandidat eksekutor VM yang sah: {', '.join(vm_names)}." if vm_names else ""
        lines.append(
            "- Karena pemilik meminta perbaikan/pembuatan/pemilihan pelaksana, rekomendasikan SATU agen VM muse.ai "
            "paling mampu untuk mengerjakannya dengan menulis baris PERSIS: `[EKSEKUTOR: NamaAgen]`." + cand_hint
        )
    if round_idx > 1 and mode == "discuss":
        lines.append("- Putaran ini fokus menanggapi argumen rekan, menyepakati kesimpulan, atau memperjelas eksekutor.")
    return lines


def build_group_protocol_instruction(
    mode: str,
    round_idx: int,
    total_rounds: int,
    *,
    member: dict[str, Any],
    room_members: list[dict[str, Any]],
    active_media_summary: str = "",
    want_exec: bool = False,
    executor_name: str = "",
) -> str:
    """Build clear turn-by-turn protocol rules for group discussions, execution, revision & review."""
    media_block = ""
    if active_media_summary:
        media_block = (
            f"[FOKUS MEDIA AKTIF]\n"
            f"Media yang sedang dibahas saat ini: {active_media_summary}.\n"
            "Jangan mengasumsikan atau mencampurkan topik media/file lama (mis. video MP4 lama) "
            "jika tidak diminta pemilik."
        )

    if mode == "execute":
        exec_inst = (
            f"[FASE EKSEKUSI — EKSEKUTOR TERPILIH: {member['name']}]\n"
            "Tim telah menunjuk HANYA kamu sebagai eksekutor tunggal untuk tugas ini.\n"
            "- Kerjakan hasil final secara nyata dan lampirkan/simpan file hasilnya.\n"
            "- Jangan menyuruh rekan lain ikut membuat versi duplikat.\n"
            "- Jelaskan perubahan singkat yang kamu buat agar rekan lain bisa menilainya."
        )
        return "\n\n".join(x for x in (media_block, exec_inst) if x)

    if mode == "revise":
        revise_inst = (
            f"[FASE REVISI OTOMATIS (1×) — EKSEKUTOR: {member['name']}]\n"
            "Hasil sebelumnya mendapat `VERDICT: PERLU REVISI` dari penilai QC.\n"
            "- Perbaiki poin kritik di bawah ini dalam 1 putaran final dan lampirkan hasil terbaru.\n"
            "- Tetap hanya kamu yang mengeksekusi agar tidak ada versi duplikat."
        )
        return "\n\n".join(x for x in (media_block, revise_inst) if x)

    if mode == "review":
        rev_inst = (
            f"[FASE PENILAIAN (QC) — MENILAI HASIL {executor_name or 'EKSEKUTOR'}]\n"
            "JANGAN membuat/generate ulang file atau revisi duplikat.\n"
            "- Nilai hasil karya eksekutor berdasarkan tujuan pemilik & media aktif.\n"
            "- Awali atau akhiri dengan tag `[REPLY:#id]` ke pesan hasil eksekutor bila ID terlihat di riwayat.\n"
            "- Tutup dengan salah satu baris PERSIS:\n"
            "  VERDICT: LOLOS\n"
            "  atau\n"
            "  VERDICT: PERLU REVISI — <alasan konkret singkat>"
        )
        return "\n\n".join(x for x in (media_block, rev_inst) if x)

    lines = _build_discuss_lines(mode, round_idx, total_rounds, member, room_members, want_exec)
    return "\n\n".join(x for x in (media_block, "\n".join(lines)) if x)
