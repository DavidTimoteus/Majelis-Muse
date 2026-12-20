"""Tests for v8.3 file preview (.md/video/image), VM media in side chats, and duplicate late-media fix."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import MuseHub
from app.muse_client import MuseAccountClient


class FilePreviewAndMediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.td = Path(self.tmp.name)
        self.store = AttachmentStore(self.td / "uploads")
        self.hub = MuseHub(self.td / "k.key", attachment_store=self.store)
        self.p_db = patch.object(db, "DB_FILE", self.td / "pv.db")
        self.p_hub = patch.object(main, "HUB", self.hub)
        self.p_up = patch.object(main, "UPLOAD_STORE", self.store)
        self.p_ka = patch.object(main.KEEPALIVE, "start", lambda: None)
        self.p_sc = patch.object(main.SCHEDULER, "start", lambda: None)
        for p in (self.p_db, self.p_hub, self.p_up, self.p_ka, self.p_sc):
            p.start()
        db.init_db()
        with db.get_db() as conn:
            self.a1 = db.upsert_account(
                conn, account_id="m1", name="Muse1", ciphertext=self.hub.secrets.encrypt("hatch_sess=1", b"acct:m1")
            )
            self.r1 = db.create_room(conn, "Studio", "direct", [self.a1])

    def tearDown(self):
        for p in (self.p_sc, self.p_ka, self.p_up, self.p_hub, self.p_db):
            p.stop()
        self.tmp.cleanup()

    def test_media_preview_and_inline_headers(self):
        with db.get_db() as conn:
            md_meta = self.store.save("notes.md", b"# Judul\n\nIsi laporan", "text/markdown")
            md_att = db.add_attachment(conn, self.r1, md_meta)
            mp4_meta = self.store.save("clip.mp4", b"\x00\x00\x00\x18ftypmp42", "video/mp4")
            mp4_att = db.add_attachment(conn, self.r1, mp4_meta)
            big_meta = self.store.save("big.txt", b"A" * (600 * 1024), "text/plain")
            big_att = db.add_attachment(conn, self.r1, big_meta)

        with TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"}) as client:
            pm = client.get(f"/api/media/{md_att['id']}/preview")
            self.assertEqual(pm.status_code, 200)
            self.assertEqual(pm.json()["kind"], "markdown")
            self.assertIn("# Judul", pm.json()["content"])
            self.assertFalse(pm.json()["truncated"])

            pb = client.get(f"/api/media/{big_att['id']}/preview")
            self.assertEqual(pb.status_code, 200)
            self.assertEqual(pb.json()["kind"], "text")
            self.assertTrue(pb.json()["truncated"])

            pv = client.get(f"/api/media/{mp4_att['id']}/preview")
            self.assertEqual(pv.status_code, 200)
            self.assertEqual(pv.json()["kind"], "video")

            # inline serving for markdown & video; attachment when ?download=1
            raw_md = client.get(f"/api/media/{md_att['id']}")
            self.assertIn("inline", raw_md.headers.get("content-disposition", ""))
            self.assertTrue(raw_md.headers.get("content-security-policy"))
            self.assertEqual(raw_md.headers.get("x-content-type-options"), "nosniff")

            dl_md = client.get(f"/api/media/{md_att['id']}?download=1")
            self.assertIn("attachment", dl_md.headers.get("content-disposition", ""))

    def test_fetch_session_history_keeps_delta_presentation_media(self):
        c = MuseAccountClient("hatch_sess=ok", vm_id="vm-1")

        class _GW:
            vm_id = "vm-1"

            def call_json(self, method, **_kw):
                return {
                    "chat_events": [
                        {"seq": 1, "event_name": "message.user", "payload": {"display_text": "Buatkan 2 opsi avatar"}},
                        {
                            "seq": 2,
                            "event_name": "delta.presentation",
                            "payload": {"data": {"images": [{"url": "sandbox://outputs/a1.webp"}, {"url": "sandbox://outputs/a2.webp"}]}},
                        },
                        {"seq": 3, "event_name": "message.assistant", "payload": {"display_text": "Pilih mana yang paling cocok?"}},
                    ]
                }

        c._gw = _GW()
        c._last_used = 1e12
        msgs = asyncio.run(c.fetch_session_history("s1", agent_id="m1", agent_name="Muse1", room_id="room-1"))
        self.assertEqual(len(msgs), 2)
        self.assertEqual(len(msgs[1]["attachments"]), 2)
        self.assertTrue(msgs[1]["attachments"][0]["url"].startswith("/api/rooms/room-1/vm-media?ref="))
        self.assertEqual(msgs[1]["attachments"][0]["mime_type"], "image/webp")

    def test_baseline_seeds_seen_media_refs_to_prevent_duplicates(self):
        c = MuseAccountClient("hatch_sess=ok", vm_id="vm-1")

        class _GW:
            def call_json(self, method, **_kw):
                return {
                    "chat_events": [
                        {"seq": 5, "event_name": "delta.presentation", "payload": {"data": {"images": [{"url": "sandbox://outputs/old.webp"}]}}},
                        {"seq": 6, "event_name": "message.assistant", "payload": {"display_text": "Lama"}},
                    ]
                }

        sid, base = asyncio.run(c._baseline_for(_GW(), "s-dup"))
        self.assertEqual(sid, "s-dup")
        self.assertEqual(base, 6)
        self.assertIn("outputs/old.webp", c._seen_media_by_session["s-dup"])


if __name__ == "__main__":
    unittest.main()
