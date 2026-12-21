"""Tests for v9.8.0: dual-channel image delivery, history attachment metadata,
sequential turn-by-turn discussion, inter-agent [REPLY:#id] & @tag routing,
and single-executor consensus + peer review QC.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, hub as hub_mod, main, routes_workspace, security
from app.attachments import AttachmentStore
from app.discussion import (
    elect_single_executor,
    extract_executor_nomination,
    extract_reply_target_tag,
    find_followup_mentions,
    format_attachments_summary,
    reorder_queue_for_mentions,
    wants_execution_consensus,
)
from app.hub import MuseHub
from app.muse_client import prepare_stream_items


class _ScriptedAgentClient:
    def __init__(self, name: str, script_fn, calls: list[dict]):
        self.name = name
        self._script_fn = script_fn
        self._calls = calls

    async def warm(self, session_id: str = "") -> bool:
        return True

    async def download_media(self, ref: str):
        return (b"\x89PNG\r\n\x1a\nFIXED_V2", Path(ref).name)

    async def reply(self, prompt: str, **kw):
        rec = {"name": self.name, "prompt": prompt, "attachments": kw.get("attachments")}
        self._calls.append(rec)
        await asyncio.sleep(0.01)
        out_text, media_refs = self._script_fn(self.name, prompt, kw)
        return SimpleNamespace(
            ok=True,
            text=out_text,
            error="",
            session_id=f"sess-{self.name}",
            baseline_seq=len(self._calls),
            media_refs=tuple(media_refs),
        )


class TestDiscussionHelpers(unittest.TestCase):
    def test_pure_helpers(self):
        self.assertEqual(
            format_attachments_summary([{"filename": "thumb.png", "mime_type": "image/png", "size_bytes": 2_097_152}]),
            "GAMBAR thumb.png (image/png, 2.0 MB)",
        )
        clean, rid = extract_reply_target_tag("[REPLY:#42] Setuju dengan poin ini.")
        self.assertEqual(clean, "Setuju dengan poin ini.")
        self.assertEqual(rid, 42)
        self.assertEqual(extract_reply_target_tag("Tanpa tag"), ("Tanpa tag", None))

        members = [
            {"id": "a", "name": "Alpha", "org_role": "karyawan", "enabled": 1},
            {"id": "b", "name": "Beta", "org_role": "mandor", "enabled": 1},
            {"id": "c", "name": "Gamma", "org_role": "karyawan", "enabled": 1},
        ]
        self.assertEqual(extract_executor_nomination("Saran saya [EKSEKUTOR: **@Alpha**]", members)["id"], "a")
        self.assertTrue(wants_execution_consensus("Tolong perbaiki thumbnail ini bareng"))
        self.assertFalse(wants_execution_consensus("Bagaimana pendapat kalian soal gambar ini?"))

        # Tie-break prefers mandor nomination
        winner = elect_single_executor(
            [(members[0], members[2]), (members[1], members[0])],
            members,
        )
        self.assertEqual(winner["id"], "a")

        # Queue reorder moves @Gamma ahead of @Beta in the same round
        rem = [(members[1], 1), (members[2], 1), (members[0], 2)]
        reordered = reorder_queue_for_mentions(rem, "Bagaimana menurutmu @Gamma?", 1, "a")
        self.assertEqual([m["id"] for m, _ in reordered], ["c", "b", "a"])

        # Follow-up returns at most 1 member and respects cap
        fu = find_followup_mentions("Cek ya @Gamma dan @Beta", members, "a", set(), {"b"})
        self.assertEqual([m["id"] for m in fu], ["c"])
        self.assertEqual(find_followup_mentions("@Gamma", members, "a", {"x", "y"}, set()), [])

    def test_prepare_stream_items_header_without_upload_fn(self):
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "kof.png"
            img.write_bytes(b"\x89PNG\r\n\x1a\nPNG")
            items = prepare_stream_items(
                "Review ini",
                [{"id": "i1", "filename": "kof.png", "mime_type": "image/png", "local_path": str(img)}],
                upload_fn=None,
            )
            self.assertIn("GAMBAR kof.png (image/png", items[0]["text"])
            self.assertIn("BUKAN VIDEO/MP4", items[0]["text"])
            self.assertEqual(items[1]["type"], "image")

    def test_history_lines_include_id_and_attachment_summary(self):
        lines = hub_mod._build_delta_history_lines(
            {"id": "a"},
            [
                {
                    "id": 206,
                    "sender_id": "user",
                    "sender_kind": "user",
                    "sender_name": "Kamu",
                    "status": "done",
                    "content": "",
                    "attachments": [{"filename": "thumbnail-kof.png", "mime_type": "image/png", "size_bytes": 2_118_259}],
                }
            ],
            "lanjut bahas",
        )
        self.assertEqual(len(lines), 1)
        self.assertIn("#206 Kamu", lines[0])
        self.assertIn("GAMBAR thumbnail-kof.png (image/png, 2.0 MB)", lines[0])


class TestV98DiscussionOrchestration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_file = self.root / "v98.db"
        self.key_file = self.root / "secret.key"
        self.key_file.write_bytes(os.urandom(32))
        self.store = AttachmentStore(self.root / "uploads")
        self.p_db = patch.object(db, "DB_FILE", self.db_file)
        self.p_db.start()
        db.init_db()
        with db.get_db() as conn:
            db.kv_set(conn, security.LOCK_DISABLED_KV_KEY, "1")
        security.invalidate_lock_cache()

    def tearDown(self):
        security.invalidate_lock_cache()
        self.p_db.stop()
        self.tmp.cleanup()

    async def test_sequential_reply_tag_and_single_executor_review(self):
        calls: list[dict] = []

        def script(name: str, prompt: str, _kw):
            if "[FASE EKSEKUSI" in prompt:
                return (f"Saya {name} sudah memperbaiki thumbnail-nya.", ["outputs/thumb_v2.png"])
            if "[FASE PENILAIAN (QC)" in prompt:
                return ("Komposisi dan teks sudah rapi.\nVERDICT: LOLOS", [])
            if name == "Alpha":
                return ("Gambar ini bukan video. Saya rekomendasikan @Beta dulu. [EKSEKUTOR: Alpha]", [])
            if name == "Beta":
                return ("[REPLY:#2] Setuju dengan Alpha soal komposisi gambar. [EKSEKUTOR: Alpha]", [])
            return ("Catatan tambahan dari Gamma. [EKSEKUTOR: Alpha]", [])

        hub = MuseHub(
            self.key_file,
            attachment_store=self.store,
            client_factory=lambda r, _s: _ScriptedAgentClient(r["name"], script, calls),
        )
        with db.get_db() as conn:
            for aid, name, role in (("a", "Alpha", "karyawan"), ("b", "Beta", "mandor"), ("c", "Gamma", "karyawan")):
                ct = hub.secrets.encrypt("hatch_sess=1", f"acct:{aid}".encode())
                db.upsert_account(conn, account_id=aid, name=name, ciphertext=ct, enabled=1)
                db.set_org_role(conn, aid, role)
            rid = db.create_room(conn, "Obrolan", "group", ["a", "b", "c"], auto_mode="all")
            meta = self.store.save("thumbnail-kof.png", b"\x89PNG\r\n\x1a\nORIG", "image/png")
            att = db.add_attachment(conn, rid, meta)
            db.add_message(conn, rid, "user", "Kamu", "user", "Tolong perbaiki gambar thumbnail ini", attachments=[att])
            resolved = hub._resolve_attachments([att], rid)

        await hub._run_turn_locked(rid, "Tolong perbaiki gambar thumbnail ini", resolved, None)

        # Turn order: Alpha -> Beta -> Gamma (discuss), then ONLY Alpha (execute), then Beta (mandor first) & Gamma (review)
        names = [c["name"] for c in calls]
        self.assertEqual(names, ["Alpha", "Beta", "Gamma", "Alpha", "Beta", "Gamma"])
        exec_calls = [c for c in calls if "[FASE EKSEKUSI" in c["prompt"]]
        rev_calls = [c for c in calls if "[FASE PENILAIAN (QC)" in c["prompt"]]
        self.assertEqual(len(exec_calls), 1)
        self.assertEqual(exec_calls[0]["name"], "Alpha")
        self.assertEqual([c["name"] for c in rev_calls], ["Beta", "Gamma"])
        # Reviewers receive the executor's deliverable attachment!
        self.assertTrue(rev_calls[0]["attachments"])
        self.assertEqual(rev_calls[0]["attachments"][0]["filename"], "thumb_v2.png")

        # Verify Beta's [REPLY:#2] was stripped & persisted as reply_to_id=2
        with db.get_db() as conn:
            msgs = db.list_messages(conn, rid, limit=20)
        beta_discuss = next(m for m in msgs if m["sender_id"] == "b" and "Setuju dengan Alpha" in m["content"])
        self.assertNotIn("[REPLY:", beta_discuss["content"])
        self.assertEqual(beta_discuss["reply_to_id"], 2)

        # Verify review messages auto-linked to execution message
        exec_msg = next(m for m in msgs if "sudah memperbaiki thumbnail-nya" in m["content"])
        rev_msg = next(m for m in msgs if "VERDICT: LOLOS" in m["content"])
        self.assertEqual(rev_msg["reply_to_id"], exec_msg["id"])

        # Reset sessions clears delivery cache for the room
        self.assertTrue(any(item[0] == rid for item in hub._delivered_attachments))
        with patch.object(routes_workspace, "_hub_getter", lambda: hub), patch.object(main, "HUB", hub):
            with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                r = client.post(f"/api/rooms/{rid}/reset-sessions")
                self.assertEqual(r.status_code, 200)
        self.assertFalse(any(item[0] == rid for item in hub._delivered_attachments))
        await hub.aclose()

    async def test_dynamic_mention_reordering_in_round(self):
        calls: list[dict] = []

        def script(name: str, _prompt: str, _kw):
            if name == "Alpha":
                return ("Biar @Gamma cek dulu ya!", [])
            return (f"Siap dari {name}.", [])

        hub = MuseHub(
            self.key_file,
            attachment_store=self.store,
            client_factory=lambda r, _s: _ScriptedAgentClient(r["name"], script, calls),
        )
        with db.get_db() as conn:
            for aid, name in (("a", "Alpha"), ("b", "Beta"), ("c", "Gamma")):
                ct = hub.secrets.encrypt("hatch_sess=1", f"acct:{aid}".encode())
                db.upsert_account(conn, account_id=aid, name=name, ciphertext=ct, enabled=1)
            rid = db.create_room(conn, "Reorder", "group", ["a", "b", "c"], auto_mode="all")

        await hub._run_turn_locked(rid, "Bahas topik umum", None, None)
        self.assertEqual([c["name"] for c in calls], ["Alpha", "Gamma", "Beta"])
        await hub.aclose()


if __name__ == "__main__":
    unittest.main()
