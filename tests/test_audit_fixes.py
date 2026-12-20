"""Regression tests for the 2026-12-16 audit fixes (each failed pre-fix)."""

from __future__ import annotations

import os

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")
import asyncio
import base64
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import MuseHub, QueueFullError, build_prompt, extract_mentions
from app.muse_cookies import CookieParseError, parse_cookies
from app.scheduler import ScheduleError, compute_next_run
from app.security import hash_password, is_host_allowed, is_origin_allowed, password_needs_rehash, verify_password


class SecurityUnitTests(unittest.TestCase):
    def test_host_guard_blocks_dns_rebinding(self):
        self.assertTrue(is_host_allowed("127.0.0.1:8765"))
        self.assertTrue(is_host_allowed("localhost:8765"))
        self.assertFalse(is_host_allowed("evil.example.com"))
        self.assertFalse(is_host_allowed("127.0.0.1.evil.com"))
        self.assertFalse(is_host_allowed(None))

    def test_origin_must_match_served_port(self):
        self.assertTrue(is_origin_allowed("http://127.0.0.1:8765", "127.0.0.1:8765"))
        self.assertFalse(is_origin_allowed("http://127.0.0.1:9999", "127.0.0.1:8765"))
        self.assertFalse(is_origin_allowed("https://evil.test", "127.0.0.1:8765"))

    def test_cookie_parser_never_echoes_secret_and_blocks_injection(self):
        with self.assertRaises(CookieParseError) as ctx:
            parse_cookies("hatch_sess=ok; bad chunk with SECRETVALUE123")
        self.assertNotIn("SECRETVALUE123", str(ctx.exception))
        with self.assertRaises(CookieParseError):
            parse_cookies('{"hatch_sess": "a; injected=1", "datr": "d1"}')
        joined = parse_cookies('{"hatch_sess": "good", "x": "a\\r\\nSet-Cookie: evil"}')
        self.assertNotIn("evil", joined)

    def test_attachment_mime_from_extension_and_sibling_path_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            store = AttachmentStore(Path(td) / "uploads")
            meta = store.save("note.txt", b"<script>alert(1)</script>", "text/html")
            self.assertEqual(meta["mime_type"], "text/plain")
            evil = Path(td) / "uploads-evil"
            evil.mkdir()
            (evil / "x.txt").write_text("x")
            with self.assertRaises(FileNotFoundError):
                store.resolve_path("../uploads-evil/x.txt")

    def test_scrypt_parameterized_and_legacy_rehash(self):
        h = hash_password("password123")
        self.assertTrue(h.startswith("scrypt$131072$8$1$"))
        self.assertTrue(verify_password("password123", h))
        self.assertFalse(password_needs_rehash(h))
        salt = os.urandom(16)
        dk = hashlib.scrypt(b"password123", salt=salt, n=2**14, r=8, p=1, dklen=32)
        legacy = f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"
        self.assertTrue(verify_password("password123", legacy))
        self.assertTrue(password_needs_rehash(legacy))

    def test_scheduler_bad_input_is_schedule_error_not_500(self):
        with self.assertRaises(ScheduleError):
            compute_next_run({"schedule_type": "daily", "time_hm": "ab:cd"})
        with self.assertRaises(ScheduleError):
            compute_next_run({"schedule_type": "weekly", "weekdays": "senin"})
        with self.assertRaises(ScheduleError):
            compute_next_run({"schedule_type": "daily", "timezone": "Mars/Olympus"})

    def test_prompt_dedupe_budget_and_all_word_boundary(self):
        room = {"name": "R", "kind": "group", "brief": "BRIEF-PENTING", "members": []}
        member = {"name": "A", "desk_role": "Dev", "role_prompt": ""}
        history = [{"sender_name": "Kamu", "sender_kind": "user", "content": "halo dunia", "status": "done"}]
        prompt = build_prompt(room, member, history, "halo dunia", mode="discuss", round_idx=1)
        self.assertEqual(prompt.count("halo dunia"), 1)
        big = [{"sender_name": "B", "sender_kind": "muse", "content": "x" * 5000, "status": "done"} for _ in range(10)]
        prompt = build_prompt(room, member, big, "tugas akhir", mode="discuss", round_idx=1)
        self.assertLessEqual(len(prompt), 24_000)
        self.assertIn("BRIEF-PENTING", prompt)
        self.assertIn("tugas akhir", prompt)
        _, all_used = extract_mentions("@allergy is bad", [{"id": "1", "name": "A"}])
        self.assertFalse(all_used)
        _, all_used = extract_mentions("@all tolong", [{"id": "1", "name": "A"}])
        self.assertTrue(all_used)


class ApiAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = AttachmentStore(Path(self.tmp.name) / "uploads", max_bytes=1024)
        self.hub = MuseHub(Path(self.tmp.name) / "secret.key", attachment_store=self.store,
                           client_factory=lambda row, _s: None)
        self.patchers = [
            patch.object(db, "DB_FILE", Path(self.tmp.name) / "api.db"),
            patch.object(main, "HUB", self.hub),
            patch.object(main, "UPLOAD_STORE", self.store),
            patch.object(main.KEEPALIVE, "start", lambda: None),
            patch.object(main.SCHEDULER, "start", lambda: None),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self):
        for p in reversed(self.patchers):
            p.stop()
        self.tmp.cleanup()

    def client(self):
        return TestClient(main.app, base_url="http://127.0.0.1:8765")

    def _account_room(self, client):
        a = client.post("/api/accounts", json={"name": "AgenA", "secret": "hatch_sess=s1"})
        self.assertEqual(a.status_code, 200, a.text)
        aid = a.json()["id"]
        self.assertRegex(aid, r"^muse-[0-9a-f]{12}$")
        r = client.post("/api/rooms", json={"name": "Ruang", "member_ids": [aid]})
        self.assertEqual(r.status_code, 200, r.text)
        return aid, r.json()["room"]["id"]

    def test_host_header_and_csp_and_docs_off(self):
        with self.client() as client:
            self.assertEqual(client.get("/health", headers={"Host": "evil.example.com"}).status_code, 403)
            h = client.get("/health")
            self.assertIn("default-src 'self'", h.headers["content-security-policy"])
            self.assertEqual(client.get("/docs").status_code, 404)
            self.assertEqual(client.get("/openapi.json").status_code, 404)

    def test_member_and_proxy_validation(self):
        with self.client() as client:
            aid, _ = self._account_room(client)
            bad = client.post("/api/rooms", json={"name": "X", "member_ids": ["tidak-ada"]})
            self.assertEqual(bad.status_code, 422)
            dup = client.post("/api/rooms", json={"name": "X", "member_ids": [aid, aid]})
            self.assertEqual(dup.status_code, 422)
            proxy = client.post("/api/accounts", json={"name": "B", "secret": "hatch_sess=s2", "proxy_url": "file:///etc/passwd"})
            self.assertEqual(proxy.status_code, 422)

    def test_upload_room_first_and_size_cap(self):
        with self.client() as client:
            _, rid = self._account_room(client)
            missing = client.post("/api/rooms/room-xxx/attachments",
                                  files={"file": ("a.txt", b"halo", "text/plain")})
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(list((Path(self.tmp.name) / "uploads").rglob("*.txt")), [])
            big = client.post(f"/api/rooms/{rid}/attachments",
                              files={"file": ("a.txt", b"x" * 2048, "text/plain")})
            self.assertEqual(big.status_code, 413)

    def test_export_full_history_and_artifact_scope(self):
        with self.client() as client:
            aid, rid = self._account_room(client)
            r2 = client.post("/api/rooms", json={"name": "Lain", "member_ids": [aid]})
            rid2 = r2.json()["room"]["id"]
            with db.get_db() as conn:
                for i in range(305):
                    db.add_message(conn, rid, "user", "Kamu", "user", f"pesan-{i}")
            exp = client.get(f"/api/rooms/{rid}/export")
            self.assertIn("pesan-0", exp.text)
            self.assertIn("pesan-304", exp.text)
            art = client.post(f"/api/rooms/{rid}/artifacts", json={"title": "T", "content": "C"})
            art_id = art.json()["artifact"]["id"]
            cross = client.delete(f"/api/rooms/{rid2}/artifacts/{art_id}")
            self.assertEqual(cross.status_code, 404)
            self.assertEqual(len(client.get(f"/api/rooms/{rid}/artifacts").json()["artifacts"]), 1)

    def test_login_rate_limit_and_password_minimum(self):
        with self.client() as client:
            self.assertEqual(client.post("/api/auth/setup", json={"password": "short"}).status_code, 422)
            self.assertEqual(client.post("/api/auth/setup", json={"password": "password123"}).status_code, 200)
            client.cookies.clear()
            for _ in range(5):
                self.assertEqual(client.post("/api/auth/login", json={"password": "salah"}).status_code, 401)
            self.assertEqual(client.post("/api/auth/login", json={"password": "password123"}).status_code, 429)


class HubQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_bound_and_stop_cancels_queued(self):
        with tempfile.TemporaryDirectory() as td:
            db_file = Path(td) / "q.db"
            with patch.object(db, "DB_FILE", db_file):
                db.init_db()
                hub0 = MuseHub(Path(td) / "k")
                cipher = hub0.secrets.encrypt("hatch_sess=s", b"acct:muse-a")
                with db.get_db() as conn:
                    aid = db.upsert_account(conn, account_id="muse-a", name="A", ciphertext=cipher)
                    rid = db.create_room(conn, "R", "group", [aid])
                started = asyncio.Event()
                release = asyncio.Event()

                class SlowClient:
                    async def reply(self, prompt, **kwargs):
                        started.set()
                        await release.wait()
                        from app.muse_client import ReplyResult
                        return ReplyResult(ok=True, text="selesai", session_id="s")

                    async def close(self):
                        pass

                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: SlowClient())
                hub.submit_user_message(rid, "pertama")
                await asyncio.wait_for(started.wait(), 5)
                for i in range(4):
                    hub.submit_user_message(rid, f"antre-{i}")
                with self.assertRaises(QueueFullError):
                    hub.submit_user_message(rid, "penuh")
                hub.stop_room(rid)
                release.set()
                await asyncio.sleep(0.3)
                with db.get_db() as conn:
                    msgs = db.list_messages(conn, rid, limit=50)
                replies = [m for m in msgs if m["sender_kind"] == "muse" and m["content"] == "selesai"]
                self.assertLessEqual(len(replies), 1, "queued turns must not run after stop")
                await hub.aclose()

    async def test_db_transaction_rollback_and_migration_once(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "t.db"):
                db.init_db()
                with self.assertRaises(RuntimeError):
                    with db.get_db() as conn:
                        db.create_room(conn, "Hilang", "group", [])
                        raise RuntimeError("boom")
                with db.get_db() as conn:
                    self.assertEqual(db.list_rooms(conn), [])
                    version = conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertGreaterEqual(version, 2)
                db.init_db()  # second startup must not re-run destructive migration


if __name__ == "__main__":
    unittest.main()
