"""Tests for v8.2 message reply quoting and emoticon reactions."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import MuseHub, ReplyResult, build_prompt, plan_responders


class _FakeReplyClient:
    def __init__(self, name: str):
        self.name = name
        self.prompts: list[str] = []

    async def reply(self, prompt: str, **_kw) -> ReplyResult:
        self.prompts.append(prompt)
        return ReplyResult(ok=True, text=f"Siap dari {self.name}", session_id=f"s-{self.name}")


class ReplyAndReactionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.td = Path(self.tmp.name)
        self.db_patch = patch.object(db, "DB_FILE", self.td / "rr.db")
        self.db_patch.start()
        db.init_db()
        self.store = AttachmentStore(self.td / "uploads")
        self.clients: dict[str, _FakeReplyClient] = {}
        self.hub = MuseHub(
            self.td / "k.key",
            attachment_store=self.store,
            client_factory=lambda row, _sec: self.clients.setdefault(row["name"], _FakeReplyClient(row["name"])),
        )
        with db.get_db() as conn:
            self.a1 = db.upsert_account(
                conn, account_id="m1", name="Juubi", ciphertext=self.hub.secrets.encrypt("hatch_sess=1", b"acct:m1")
            )
            self.a2 = db.upsert_account(
                conn, account_id="m2", name="Vro", ciphertext=self.hub.secrets.encrypt("hatch_sess=2", b"acct:m2")
            )
            self.r1 = db.create_room(conn, "Tim", "group", [self.a1, self.a2], auto_mode="none")
            self.r2 = db.create_room(conn, "Lain", "direct", [self.a1])

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_reply_quote_and_cross_room_guard(self):
        with db.get_db() as conn:
            orig = db.add_message(conn, self.r1, self.a1, "Juubi", "muse", "Kecepatan cahaya 299.792 km/s")
            foreign = db.add_message(conn, self.r2, self.a1, "Juubi", "muse", "Rahasia ruang lain")
            rep = db.add_message(conn, self.r1, "user", "Kamu", "user", "Bisa jelaskan?", reply_to_id=orig["id"])
            blocked = db.add_message(conn, self.r1, "user", "Kamu", "user", "Test", reply_to_id=foreign["id"])

        self.assertEqual(rep["reply_to_id"], orig["id"])
        self.assertEqual(rep["reply_preview"]["sender_name"], "Juubi")
        self.assertIn("299.792", rep["reply_preview"]["content"])
        self.assertIsNone(blocked["reply_to_id"])
        self.assertIsNone(blocked["reply_preview"])

    def test_toggle_reactions_and_validation(self):
        with db.get_db() as conn:
            msg = db.add_message(conn, self.r1, self.a1, "Juubi", "muse", "Halo")
            m1 = db.toggle_message_reaction(conn, self.r1, msg["id"], "👍", actor="user")
            self.assertEqual(m1["reactions"], {"👍": ["user"]})
            m2 = db.toggle_message_reaction(conn, self.r1, msg["id"], "❤️", actor="user")
            self.assertEqual(set(m2["reactions"].keys()), {"👍", "❤️"})
            m3 = db.toggle_message_reaction(conn, self.r1, msg["id"], "👍", actor="user")
            self.assertEqual(m3["reactions"], {"❤️": ["user"]})
            with self.assertRaises(ValueError):
                db.toggle_message_reaction(conn, self.r1, msg["id"], "   ", actor="user")
            self.assertIsNone(db.toggle_message_reaction(conn, self.r2, msg["id"], "🔥", actor="user"))

    def test_plan_responders_and_prompt_include_reply_context(self):
        with db.get_db() as conn:
            room = db.get_room(conn, self.r1)
            orig = db.add_message(conn, self.r1, self.a2, "Vro", "muse", "Rencana A siap jalan.")
            rep = db.add_message(conn, self.r1, "user", "Kamu", "user", "Lanjut bagian risiko", reply_to_id=orig["id"])
        plan, mode = plan_responders(room, room["members"], rep["content"], reply_preview=rep["reply_preview"])
        self.assertEqual(mode, "reply")
        self.assertEqual([m["id"] for m, _r in plan], [self.a2])

        prompt = build_prompt(
            room, room["members"][1], [orig, rep], rep["content"],
            mode=mode, round_idx=1, reply_preview=rep["reply_preview"],
        )
        self.assertIn("[Membalas pesan dari Vro]", prompt)
        self.assertIn("Rencana A siap jalan.", prompt)

    def test_api_reply_and_reaction_roundtrip(self):
        with (
            patch.object(main, "HUB", self.hub),
            patch.object(main, "UPLOAD_STORE", self.store),
            patch.object(main.KEEPALIVE, "start", lambda: None),
            patch.object(main.SCHEDULER, "start", lambda: None),
        ):
            with db.get_db() as conn:
                orig = db.add_message(conn, self.r1, self.a1, "Juubi", "muse", "Pesan asli")
            with TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"}) as client:
                r = client.post(
                    f"/api/rooms/{self.r1}/messages",
                    json={"text": "Setuju!", "attachments": [], "reply_to_id": orig["id"]},
                )
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["message"]["reply_preview"]["id"], orig["id"])

                rx = client.post(
                    f"/api/rooms/{self.r1}/messages/{orig['id']}/reactions",
                    json={"emoji": "🔥"},
                )
                self.assertEqual(rx.status_code, 200, rx.text)
                self.assertEqual(rx.json()["message"]["reactions"], {"🔥": ["user"]})

                rx_off = client.post(
                    f"/api/rooms/{self.r1}/messages/{orig['id']}/reactions",
                    json={"emoji": "🔥"},
                )
                self.assertEqual(rx_off.status_code, 200)
                self.assertEqual(rx_off.json()["message"]["reactions"], {})

                bad = client.post(
                    f"/api/rooms/{self.r1}/messages/{orig['id']}/reactions",
                    json={"emoji": "   "},
                )
                self.assertEqual(bad.status_code, 422)


if __name__ == "__main__":
    unittest.main()
