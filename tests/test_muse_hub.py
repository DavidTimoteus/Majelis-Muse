"""Comprehensive tests for Majelis Muse v3.0 (Multi-Account muse.ai Hub)."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import MuseHub, extract_mentions, plan_responders
from app.muse_client import ReplyResult, event_text, is_assistant_reply
from app.muse_cookies import CookieParseError, parse_cookies
from app.muse_noise import NoiseXXSession
from app.scheduler import DiscussionScheduler, compute_next_run


class FakeMuseClient:
    def __init__(self, name: str):
        self.name = name
        self.prompts: list[str] = []

    async def test(self):
        return True, f"VM-{self.name}", f"vm-{self.name}"

    async def wake(self):
        return True, "Woke"

    async def reply(self, prompt: str, **kwargs) -> ReplyResult:
        self.prompts.append(prompt)
        return ReplyResult(ok=True, text=f"Jawaban dari {self.name} (#{len(self.prompts)})", session_id=f"sess-{self.name}")


class ProtocolUnitTests(unittest.TestCase):
    def test_noise_xx_handshake_and_cipher(self):
        c, s = NoiseXXSession(initiator=True), NoiseXXSession(initiator=False)
        self.assertEqual(s.read_message(c.write_message(b"")), b"")
        self.assertEqual(c.read_message(s.write_message(b"")), b"")
        self.assertEqual(s.read_message(c.write_message(b"")), b"")
        self.assertEqual(s.decrypt(c.encrypt(b"ping-muse")), b"ping-muse")
        self.assertEqual(c.decrypt(s.encrypt(b"pong-muse")), b"pong-muse")

    def test_cookie_parser_all_formats(self):
        self.assertIn("hatch_sess=s1", parse_cookies("Cookie: hatch_sess=s1; datr=d1"))
        self.assertIn("hatch_sess=s2", parse_cookies('{"hatch_sess":"s2"}'))
        self.assertIn("hatch_sess=s3", parse_cookies('[{"name":"hatch_sess","value":"s3"}]'))
        self.assertIn("hatch_sess=s4", parse_cookies(".muse.ai\tTRUE\t/\tTRUE\t0\thatch_sess\ts4\n"))
        with self.assertRaises(CookieParseError):
            parse_cookies("datr=only")

    def test_proactive_push_filter_and_display_text(self):
        self.assertFalse(is_assistant_reply({"event_name": "message.user"}))
        self.assertFalse(is_assistant_reply({"event_name": "message.assistant", "id": "m1", "reply_to_message_id": "m1"}))
        good = {"event_name": "message.assistant", "id": "m2", "payload": {"display_text": "Halo dari Muse"}}
        self.assertTrue(is_assistant_reply(good))
        self.assertEqual(event_text(good), "Halo dari Muse")


class HubOrchestrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_FILE", Path(self.tmp.name) / "hub.db")
        self.db_patch.start()
        db.init_db()
        self.clients: dict[str, FakeMuseClient] = {}
        self.hub = MuseHub(
            Path(self.tmp.name) / "secret.key",
            client_factory=lambda row, _sec: self.clients.setdefault(row["name"], FakeMuseClient(row["name"])),
        )
        with db.get_db() as conn:
            self.a1 = db.upsert_account(conn, account_id=None, name="Muse-1", kind="muse", ciphertext=self.hub.secrets.encrypt("hatch_sess=a", b"acct:tmp"))
            # Re-encrypt with real AAD
            conn.execute("UPDATE accounts SET encrypted_secret = ? WHERE id = ?", (self.hub.secrets.encrypt("hatch_sess=a", f"acct:{self.a1}".encode()), self.a1))
            self.a2 = db.upsert_account(conn, account_id=None, name="Muse-2", kind="muse", ciphertext=self.hub.secrets.encrypt("hatch_sess=b", b"acct:tmp"))
            conn.execute("UPDATE accounts SET encrypted_secret = ? WHERE id = ?", (self.hub.secrets.encrypt("hatch_sess=b", f"acct:{self.a2}".encode()), self.a2))

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    async def test_group_discuss_two_rounds_and_relay_mode(self):
        with db.get_db() as conn:
            rid = db.create_room(conn, "Diskusi Muse", "group", [self.a1, self.a2], auto_mode="discuss")
        self.hub.submit_user_message(rid, "Bahas strategi konten")
        await self.hub._tasks[rid]
        with db.get_db() as conn:
            msgs = db.list_messages(conn, rid)
        senders = [m["sender_name"] for m in msgs if m["sender_kind"] != "user"]
        self.assertEqual(senders, ["Muse-1", "Muse-2", "Muse-1", "Muse-2"])
        self.assertIn("[Muse-1]:", self.clients["Muse-2"].prompts[0])

        # Relay mode: Muse-2 explicitly gets Muse-1 output as handoff
        with db.get_db() as conn:
            rid2 = db.create_room(conn, "Estafet Muse", "group", [self.a1, self.a2], auto_mode="relay")
        self.hub.submit_user_message(rid2, "Riset lalu tulis ringkasan")
        await self.hub._tasks[rid2]
        self.assertIn("[Estafet dari akun Muse sebelumnya", self.clients["Muse-2"].prompts[-1])

    async def test_mention_only_calls_mentioned_muse(self):
        with db.get_db() as conn:
            rid = db.create_room(conn, "Manual", "group", [self.a1, self.a2], auto_mode="none")
        self.hub.submit_user_message(rid, "@Muse-2 cek ini")
        await self.hub._tasks[rid]
        with db.get_db() as conn:
            msgs = [m for m in db.list_messages(conn, rid) if m["sender_kind"] != "user"]
        self.assertEqual([m["sender_name"] for m in msgs], ["Muse-2"])


class ApiAndUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.p_db = patch.object(db, "DB_FILE", Path(self.tmp.name) / "api.db")
        self.p_hub = patch.object(main, "HUB", MuseHub(Path(self.tmp.name) / "secret.key"))
        self.p_up = patch.object(main, "UPLOAD_STORE", AttachmentStore(Path(self.tmp.name) / "uploads"))
        for p in (self.p_db, self.p_hub, self.p_up):
            p.start()

    def tearDown(self):
        for p in (self.p_up, self.p_hub, self.p_db):
            p.stop()
        self.tmp.cleanup()

    def test_full_api_lifecycle_and_no_secret_leak(self):
        with TestClient(main.app) as client:
            self.assertEqual(client.get("/health").status_code, 200)
            a1 = client.post("/api/accounts", json={"name": "Muse-Alpha", "kind": "muse", "secret": "hatch_sess=RAHASIA_BESAR; datr=1"})
            self.assertEqual(a1.status_code, 200, a1.text)
            self.assertNotIn("RAHASIA_BESAR", client.get("/api/accounts").text)

            r = client.post("/api/rooms", json={"name": "Grup Alpha", "kind": "group", "member_ids": [a1.json()["id"]], "auto_mode": "discuss"})
            self.assertEqual(r.status_code, 200)
            rid = r.json()["room"]["id"]

            up = client.post(f"/api/rooms/{rid}/attachments", files={"file": ("catatan.txt", b"data", "text/plain")})
            self.assertEqual(up.status_code, 200)
            self.assertEqual(client.get(up.json()["attachment"]["url"]).content, b"data")

            sc = client.post("/api/schedules", json={"room_id": rid, "name": "Pagi", "prompt": "@all cek", "schedule_type": "daily", "time_hm": "09:00"})
            self.assertEqual(sc.status_code, 200)

    def test_ui_has_no_innerhtml(self):
        js = (Path(__file__).parent.parent / "app" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertIn("textContent", js)


if __name__ == "__main__":
    unittest.main()
