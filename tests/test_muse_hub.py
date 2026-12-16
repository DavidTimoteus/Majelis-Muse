"""Tests for Majelis Muse Studio v4.0 — 100% Pure muse.ai Agent Workspace."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import MuseHub
from app.muse_client import ReplyResult, event_text, is_assistant_reply
from app.muse_cookies import CookieParseError, parse_cookies
from app.muse_noise import NoiseXXSession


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
        return ReplyResult(ok=True, text=f"Jawaban {self.name} (#{len(self.prompts)})", session_id=f"sess-{self.name}")


class ProtocolTests(unittest.TestCase):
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


class WorkspaceHubTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_FILE", Path(self.tmp.name) / "studio.db")
        self.db_patch.start()
        db.init_db()
        self.clients: dict[str, FakeMuseClient] = {}
        self.hub = MuseHub(
            Path(self.tmp.name) / "secret.key",
            client_factory=lambda row, _sec: self.clients.setdefault(row["name"], FakeMuseClient(row["name"])),
        )
        with db.get_db() as conn:
            self.a1 = db.upsert_account(conn, account_id="muse-1", name="Muse-Riset", desk_role="Analis", avatar_style="owl", ciphertext=self.hub.secrets.encrypt("hatch_sess=a", b"acct:muse-1"))
            self.a2 = db.upsert_account(conn, account_id="muse-2", name="Muse-Kreatif", desk_role="Penulis", avatar_style="fox", ciphertext=self.hub.secrets.encrypt("hatch_sess=b", b"acct:muse-2"))

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    async def test_workspace_brief_discuss_and_relay(self):
        with db.get_db() as conn:
            rid = db.create_room(
                conn, "Studio Konten", "group", [self.a1, self.a2],
                auto_mode="discuss", brief="Target: buat 3 konsep video pendek minggu ini",
            )
        self.hub.submit_user_message(rid, "Mulai brainstorming")
        await self.hub._tasks[rid]
        with db.get_db() as conn:
            msgs = [m for m in db.list_messages(conn, rid) if m["sender_kind"] != "user"]
        self.assertEqual([m["sender_name"] for m in msgs], ["Muse-Riset", "Muse-Kreatif", "Muse-Riset", "Muse-Kreatif"])
        self.assertIn("Target: buat 3 konsep video pendek minggu ini", self.clients["Muse-Riset"].prompts[0])
        self.assertIn("[Muse-Riset]:", self.clients["Muse-Kreatif"].prompts[0])

        with db.get_db() as conn:
            rid2 = db.create_room(conn, "Estafet", "group", [self.a1, self.a2], auto_mode="relay")
        self.hub.submit_user_message(rid2, "Riset lalu susun skrip")
        await self.hub._tasks[rid2]
        self.assertIn("[Estafet dari agen Muse sebelumnya", self.clients["Muse-Kreatif"].prompts[-1])


class ApiAndPureMuseUiTests(unittest.TestCase):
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

    def test_pure_muse_api_brief_and_shared_files(self):
        with TestClient(main.app) as client:
            h = client.get("/health").json()
            self.assertEqual(h["mode"], "pure-muse")

            a1 = client.post(
                "/api/accounts",
                json={"name": "Muse-Cat", "desk_role": "Desainer", "avatar_style": "cat", "secret": "hatch_sess=RAHASIA_MUSE; datr=1"},
            )
            self.assertEqual(a1.status_code, 200, a1.text)
            listed = client.get("/api/accounts").text
            self.assertNotIn("RAHASIA_MUSE", listed)
            self.assertIn("Desainer", listed)

            r = client.post(
                "/api/rooms",
                json={"name": "Studio Utama", "kind": "group", "member_ids": [a1.json()["id"]], "auto_mode": "discuss", "brief": "Fokus riset produk"},
            )
            self.assertEqual(r.status_code, 200)
            rid = r.json()["room"]["id"]
            self.assertEqual(r.json()["room"]["brief"], "Fokus riset produk")

            up = client.post(f"/api/rooms/{rid}/attachments", files={"file": ("brief.txt", b"materi", "text/plain")})
            self.assertEqual(up.status_code, 200)
            self.assertEqual(len(client.get(f"/api/rooms/{rid}/attachments").json()["attachments"]), 1)

            # Verify POST /messages runs inside async event loop (no HTTP 500 RuntimeError)
            sent = client.post(f"/api/rooms/{rid}/messages", json={"text": "tes pesan ke ruang"})
            self.assertEqual(sent.status_code, 200, sent.text)

    def test_ui_pure_muse_and_safe_dom(self):
        static = Path(__file__).parent.parent / "app" / "static"
        html = (static / "index.html").read_text(encoding="utf-8")
        app_js = (static / "app.js").read_text(encoding="utf-8")
        mascots_js = (static / "mascots.js").read_text(encoding="utf-8")
        self.assertNotIn("gemini", html.lower())
        self.assertNotIn("openai", html.lower())
        self.assertIn("studio-floor", html)
        self.assertNotIn("innerHTML", app_js)
        self.assertNotIn("innerHTML", mascots_js)


if __name__ == "__main__":
    unittest.main()
