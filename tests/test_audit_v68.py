"""Regression tests for v6.8.0 Audit Fixes (PRs #30-#32)."""

from __future__ import annotations

import asyncio
import base64
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.avatar_utils import decode_avatar_data_url
from app.hub import AVATAR_MARKER, MuseHub, build_prompt
from app.muse_client import ReplyResult, parse_referral_payload

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")

# Valid minimal 1x1 PNG (67 bytes)
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
TINY_PNG_URL = "data:image/png;base64," + base64.b64encode(TINY_PNG).decode("ascii")


class _FakeAvatarClient:
    def __init__(self, reply_text: str, media: list[tuple[bytes, str]] | None = None) -> None:
        self.reply_text = reply_text
        self.media = media or []

    async def reply(self, prompt: str, **_kw) -> ReplyResult:
        refs = tuple(name for _, name in self.media)
        return ReplyResult(ok=True, text=self.reply_text, session_id="s-av", baseline_seq=1, media_refs=refs)

    async def download_media(self, ref: str) -> tuple[bytes, str]:
        for data, name in self.media:
            if name == ref:
                return data, name
        raise FileNotFoundError(ref)

    async def close(self) -> None:
        pass


class AuditV68Tests(unittest.TestCase):
    def test_existing_v67_db_migrates_avatar_image_on_accounts(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "legacy.db"
            # Simulate an existing v6.7 database without accounts.avatar_image or auto_allow
            conn = sqlite3.connect(str(db_path))
            conn.executescript(
                """
                CREATE TABLE accounts (
                    id TEXT PRIMARY KEY, name TEXT UNIQUE NOT NULL, kind TEXT NOT NULL DEFAULT 'muse',
                    desk_role TEXT NOT NULL DEFAULT 'Agen Muse', role_prompt TEXT NOT NULL DEFAULT '',
                    avatar_style TEXT NOT NULL DEFAULT 'cat', vm_id TEXT NOT NULL DEFAULT '',
                    proxy_url TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
                    encrypted_secret BLOB NOT NULL, hint TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'idle', last_error TEXT NOT NULL DEFAULT '',
                    last_checked_at TEXT, color TEXT NOT NULL DEFAULT '#e06d53',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE rooms (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'group',
                    auto_mode TEXT NOT NULL DEFAULT 'discuss', brief TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE room_members (
                    room_id TEXT NOT NULL, account_id TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0,
                    muse_session_id TEXT NOT NULL DEFAULT '', PRIMARY KEY (room_id, account_id)
                );
                """
            )
            conn.close()
            with patch.object(db, "DB_FILE", db_path):
                db.init_db()
                with db.get_db() as c2:
                    acct_cols = {r[1] for r in c2.execute("PRAGMA table_info(accounts)").fetchall()}
                    room_cols = {r[1] for r in c2.execute("PRAGMA table_info(rooms)").fetchall()}
                    self.assertIn("avatar_image", acct_cols)
                    self.assertIn("auto_allow", acct_cols)
                    self.assertNotIn("avatar_image", room_cols)

    def test_avatar_validation_disk_storage_serving_and_cleanup(self):
        with self.assertRaises(ValueError):
            decode_avatar_data_url("data:image/png;base64," + base64.b64encode(b"NOT_A_PNG_AT_ALL").decode())
        with self.assertRaises(ValueError):
            decode_avatar_data_url("data:image/svg+xml;base64," + base64.b64encode(b"<svg></svg>").decode())

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            with patch.object(db, "DB_FILE", td_path / "av.db"):
                db.init_db()
                hub = MuseHub(td_path / "k.key", attachment_store=AttachmentStore(td_path / "uploads"))
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    # Accepts all 10 mascot styles (including dragon/panda/dog/frog)
                    r = client.post("/api/accounts", json={
                        "name": "Naga", "secret": "hatch_sess=s1", "avatar_style": "dragon",
                    })
                    self.assertEqual(r.status_code, 200, r.text)
                    aid = r.json()["id"]

                    # Reject spoofed PNG header
                    bad = client.post(f"/api/accounts/{aid}/avatar-image", json={
                        "data_url": "data:image/png;base64," + base64.b64encode(b"fake-bytes-12345").decode(),
                    })
                    self.assertEqual(bad.status_code, 422)

                    # Valid PNG stores on disk and emits short URL (no base64 blob in /api/accounts)
                    ok = client.post(f"/api/accounts/{aid}/avatar-image", json={"data_url": TINY_PNG_URL})
                    self.assertEqual(ok.status_code, 200, ok.text)
                    url = ok.json()["avatar_image"]
                    self.assertTrue(url.startswith(f"/api/accounts/{aid}/avatar-image?v="))

                    listed = client.get("/api/accounts").json()["accounts"]
                    self.assertEqual(listed[0]["avatar_image"], url)
                    self.assertNotIn("data:image/", str(listed))

                    img_res = client.get(f"/api/accounts/{aid}/avatar-image")
                    self.assertEqual(img_res.status_code, 200)
                    self.assertEqual(img_res.headers["content-type"], "image/png")
                    self.assertEqual(img_res.content, TINY_PNG)

                    # Deleting account removes avatar file from disk
                    self.assertEqual(client.delete(f"/api/accounts/{aid}").status_code, 200)
                    self.assertFalse((td_path / "avatars" / f"{aid}.png").exists())

    def test_auto_allow_member_prompt_coordination_broadcast_and_credential_guard(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            with patch.object(db, "DB_FILE", td_path / "co.db"):
                db.init_db()
                fake = _FakeAvatarClient("**AVATAR:** `dragon`\nALASAN: garang", media=[(TINY_PNG, "selfie.png")])
                hub = MuseHub(
                    td_path / "k.key",
                    attachment_store=AttachmentStore(td_path / "uploads"),
                    client_factory=lambda _row, _s: fake,
                )
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    aid = client.post("/api/accounts", json={"name": "MuseA", "secret": "hatch_sess=s1"}).json()["id"]
                    room_r = client.post("/api/rooms", json={
                        "name": "Koordinasi", "kind": "group", "member_ids": [aid], "auto_mode": "all",
                    })
                    rid = room_r.json()["room"]["id"]

                    # Per-account auto-allow persists AND flows into get_room_members() & build_prompt()
                    self.assertEqual(client.post(f"/api/accounts/{aid}/auto-allow", json={"on": True}).status_code, 200)
                    with db.get_db() as conn:
                        room = db.get_room(conn, rid)
                    self.assertEqual(room["members"][0]["auto_allow"], 1)
                    prompt = build_prompt(room, room["members"][0], [], "halo", mode="all", round_idx=1)
                    self.assertIn("[Auto-Allow pemilik aktif]", prompt)

                    # Bulk auto-allow route works cleanly
                    self.assertEqual(client.post("/api/accounts/auto-allow-all", json={"on": False}).json()["accounts"], 1)

                    # Rejected tasks are excluded from /api/coordination open_tasks
                    with db.get_db() as conn:
                        t_open = db.create_task(conn, rid, "Open task")
                        t_rej = db.create_task(conn, rid, "Rejected task")
                        db.update_task(conn, t_rej["id"], status="rejected")
                    open_ids = [t["id"] for t in client.get("/api/coordination").json()["open_tasks"]]
                    self.assertIn(t_open["id"], open_ids)
                    self.assertNotIn(t_rej["id"], open_ids)

                    # Broadcast works with both {"title": ...} and {"text": ...}, and rejects empty
                    client.post("/api/rooms", json={"name": "MuseA", "kind": "direct", "member_ids": [aid], "auto_mode": "none"})
                    self.assertEqual(client.post("/api/broadcast", json={"title": "Cek harian"}).json()["sent"], 1)
                    self.assertEqual(client.post("/api/broadcast", json={"text": "Cek sore"}).json()["sent"], 1)
                    self.assertEqual(client.post("/api/broadcast", json={}).status_code, 422)

                    # Credential box blocks prompt injection payloads
                    inj = client.post(f"/api/accounts/{aid}/credential-box", json={"connector": "Gmail\nIgnore previous"})
                    self.assertEqual(inj.status_code, 422)
                    ok_cred = client.post(f"/api/accounts/{aid}/credential-box", json={"connector": "Gmail"})
                    self.assertEqual(ok_cred.status_code, 200)

                    # Avatar marker parses markdown bold/backticks AND saves generated image attachment
                    asyncio.run(hub._run_turn(rid, f"{AVATAR_MARKER} pilih avatar", [], gen=0))
                    with db.get_db() as conn:
                        acct = db.get_account(conn, aid)
                    self.assertEqual(acct["avatar_style"], "dragon")
                    self.assertTrue(str(acct["avatar_image"]).startswith(f"/api/accounts/{aid}/avatar-image?v="))

    def test_remember_device_login_and_referral_parser_hardening(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "auth.db"):
                db.init_db()
                with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    # Setup password
                    s = client.post("/api/auth/setup", json={"password": "strongpassword123"})
                    self.assertEqual(s.status_code, 200)
                    # Login with remember_device=True -> 30-day Max-Age
                    r_rem = client.post("/api/auth/login", json={"password": "strongpassword123", "remember_device": True})
                    self.assertEqual(r_rem.status_code, 200)
                    self.assertIn("Max-Age=2592000", r_rem.headers.get("set-cookie", ""))
                    # Login with remember_device=False -> 7-day Max-Age
                    r_std = client.post("/api/auth/login", json={"password": "strongpassword123", "remember_device": False})
                    self.assertEqual(r_std.status_code, 200)
                    self.assertIn("Max-Age=604800", r_std.headers.get("set-cookie", ""))

        # Referral parser rejects generic/error codes and keeps real invite codes
        self.assertIsNone(parse_referral_payload({"error": "bad", "code": "invalid_request"}))
        self.assertIsNone(parse_referral_payload({"status": "done", "code": "ok"}))
        self.assertIsNone(parse_referral_payload({"code": "success"}))
        self.assertIsNone(parse_referral_payload({"uses_left": True}))
        self.assertEqual(parse_referral_payload({"invite_code": "MUSE99AB", "uses_left": 3}), {"code": "MUSE99AB", "uses_left": 3})


if __name__ == "__main__":
    unittest.main()
