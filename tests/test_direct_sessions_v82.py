"""Tests for 1-on-1 direct room Main chat & Side chats sidebar (muse.ai style)."""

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
from app.hub import MuseHub, ReplyResult


class _FakeSessionClient:
    def __init__(self, name: str):
        self.name = name
        self._sessions = [
            {
                "session_id": "sid-side-old",
                "title": "Old discussion",
                "snippet": "hello",
                "is_primary": False,
                "is_thread": True,
                "unread_count": 1,
                "status": "completed",
                "pinned": False,
                "updated_at": 100,
            },
            {
                "session_id": "sid-main",
                "title": "Main chat",
                "snippet": "Welcome",
                "is_primary": True,
                "is_thread": False,
                "unread_count": 0,
                "status": "completed",
                "pinned": False,
                "updated_at": 200,
            },
        ]

    async def list_sessions(self):
        return sorted(self._sessions, key=lambda x: (0 if x["is_primary"] else 1, -x["updated_at"]))

    async def create_side_chat(self):
        sid = "sid-side-new"
        self._sessions.append({
            "session_id": sid, "title": "Side chat", "snippet": "", "is_primary": False,
            "is_thread": True, "unread_count": 0, "status": "completed", "pinned": False, "updated_at": 300,
        })
        return sid

    async def fetch_session_history(self, session_id: str, **_kw):
        return [{
            "id": "vm-10", "vm_seq": 10, "source": "vm", "muse_session_id": session_id,
            "sender_id": "a1", "sender_name": self.name, "sender_kind": "muse",
            "content": f"Isi dari {session_id}", "status": "done",
            "attachments": [], "reactions": {}, "reply_preview": None, "created_at_ms": 1797700000000,
        }]

    async def reply(self, prompt: str, **_kw):
        return ReplyResult(ok=True, text="OK", session_id="sid-main")


class DirectSessionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.td = Path(self.tmp.name)
        self.db_patch = patch.object(db, "DB_FILE", self.td / "ds.db")
        self.db_patch.start()
        db.init_db()
        self.store = AttachmentStore(self.td / "uploads")
        self.hub = MuseHub(
            self.td / "k.key",
            attachment_store=self.store,
            client_factory=lambda row, _sec: _FakeSessionClient(row["name"]),
        )
        with db.get_db() as conn:
            self.a1 = db.upsert_account(
                conn, account_id="m1", name="Juubi", ciphertext=self.hub.secrets.encrypt("hatch_sess=1", b"acct:m1")
            )
            self.r_direct = db.create_room(conn, "Juubi", "direct", [self.a1])
            self.r_group = db.create_room(conn, "Tim", "group", [self.a1], auto_mode="discuss")

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_direct_sessions_list_create_select_and_group_reject(self):
        with (
            patch.object(main, "HUB", self.hub),
            patch.object(main, "UPLOAD_STORE", self.store),
            patch.object(main.KEEPALIVE, "start", lambda: None),
            patch.object(main.SCHEDULER, "start", lambda: None),
        ):
            with TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"}) as client:
                # Group rooms reject 1-on-1 session sidebar
                g = client.get(f"/api/rooms/{self.r_group}/sessions")
                self.assertEqual(g.status_code, 400)

                # Direct room lists Main chat first
                ls = client.get(f"/api/rooms/{self.r_direct}/sessions")
                self.assertEqual(ls.status_code, 200, ls.text)
                body = ls.json()
                self.assertTrue(body["sessions"][0]["is_primary"])
                self.assertEqual(body["active_session_id"], "sid-main")

                # Select old side chat returns VM transcript and persists active session
                sel = client.post(
                    f"/api/rooms/{self.r_direct}/sessions/select",
                    json={"session_id": "sid-side-old"},
                )
                self.assertEqual(sel.status_code, 200, sel.text)
                self.assertEqual(sel.json()["active_session_id"], "sid-side-old")
                self.assertIn("sid-side-old", sel.json()["messages"][0]["content"])

                # Create new side chat updates active session
                cr = client.post(f"/api/rooms/{self.r_direct}/sessions")
                self.assertEqual(cr.status_code, 200, cr.text)
                self.assertEqual(cr.json()["active_session_id"], "sid-side-new")


if __name__ == "__main__":
    unittest.main()
