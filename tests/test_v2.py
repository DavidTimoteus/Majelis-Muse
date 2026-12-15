"""Comprehensive v2.0 regression & feature tests (P0-P2 fixes, Noise XX,
cookie parser, multi-accounts, 2-round @all, room modes, attachments,
scheduler, EventBus, and Bearer Briefing API).
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import database as db, db_v2, main, routes_v2
from app.attachments import AttachmentError, AttachmentStore
from app.events import EventBus
from app.muse_noise import NoiseXXSession
from app.muse_protocol import CookieParseError, parse_cookies
from app.orchestration import RoomOrchestrator, _process_room_queue
from app.providers import ProviderResult, extract_openai_text
from app.scheduler import DiscussionScheduler, compute_next_run

ORIGIN_IP = {"Origin": "http://127.0.0.1:8765"}
ORIGIN_LH = {"Origin": "http://localhost:8765"}
CREDS = {"username": "owner", "password": "a-very-long-password", "display_name": "Pemilik"}


class FakeClient:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls: list[list[dict]] = []

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        if self.responses:
            nxt = self.responses.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt
        return ProviderResult.success("balasan-asli")


class NoiseAndProtocolTests(unittest.TestCase):
    def test_noise_xx_full_handshake_and_transport(self):
        client = NoiseXXSession(initiator=True)
        server = NoiseXXSession(initiator=False)
        m1 = client.write_message(b"")
        self.assertEqual(server.read_message(m1), b"")
        m2 = server.write_message(b"")
        self.assertEqual(client.read_message(m2), b"")
        m3 = client.write_message(b"")
        self.assertEqual(server.read_message(m3), b"")
        self.assertTrue(client.handshake_complete and server.handshake_complete)

        ct1 = client.encrypt(b"halo-muse-vm")
        self.assertEqual(server.decrypt(ct1), b"halo-muse-vm")
        ct2 = server.encrypt(b"balasan-vm")
        self.assertEqual(client.decrypt(ct2), b"balasan-vm")

    def test_cookie_parser_multi_format_and_validation(self):
        self.assertIn("hatch_sess=abc", parse_cookies("Cookie: hatch_sess=abc; datr=xyz"))
        self.assertIn("hatch_sess=j1", parse_cookies('{"hatch_sess": "j1", "datr": "d1"}'))
        self.assertIn("hatch_sess=arr1", parse_cookies('[{"name":"hatch_sess","value":"arr1"}]'))
        netscape = ".muse.ai\tTRUE\t/\tTRUE\t0\thatch_sess\tn1\n"
        self.assertIn("hatch_sess=n1", parse_cookies(netscape))
        with self.assertRaises(CookieParseError):
            parse_cookies("datr=only_without_sess")

    def test_sse_parser_fm10_unicode_line_separator_safe(self):
        payload = 'data: {"choices":[{"delta":{"content":"baris1\u2028baris2"}}]}\n\ndata: [DONE]\n'
        self.assertEqual(extract_openai_text(payload), "baris1\u2028baris2")


class OrchestrationV2Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "v2.db"
        self.patcher = patch.object(db, "DB_FILE", self.db_path)
        self.patcher.start()
        db.init_db()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    async def test_b01_casual_without_muse_seat_does_not_crash(self):
        with db.get_db() as conn:
            db.create_room(conn, "Custom", ["arya"])
            tid = db.create_task(conn, "Custom", "halo santai", "auto")
            muse = FakeClient([ProviderResult.success('{"mode":"casual"}'), ProviderResult.success("hai")])
            worker = RoomOrchestrator(conn, {"muse": muse})
            mode = await worker.process_task(tid)
            self.assertEqual(mode, "casual")
            self.assertEqual(db.get_task(conn, tid)["status"], "completed")

    async def test_b02_worker_exception_does_not_stick_running(self):
        with db.get_db() as conn:
            tid = db.create_task(conn, "#umum", "@Arya tes crash", "auto")
        boom = FakeClient([RuntimeError("boom")])
        await _process_room_queue(RoomOrchestrator(None, {"muse": boom}), "#umum")
        with db.get_db() as conn:
            task = db.get_task(conn, tid)
            self.assertEqual(task["status"], "failed")
            self.assertIn("worker_error", task["error_message"])

    async def test_b03_context_attributes_speakers_and_no_duplicate_user(self):
        with db.get_db() as conn:
            db.add_message(conn, "#umum", "arya", "Arya", "Rencana awal", "assistant")
            db.add_message(conn, "#umum", "owner", "Owner", "@Bayu lanjutkan", "user")
            tid = db.create_task(conn, "#umum", "@Bayu lanjutkan", "auto")
            muse = FakeClient([ProviderResult.success("siap")])
            await RoomOrchestrator(conn, {"muse": muse}).process_task(tid)
        sent = muse.calls[0]
        user_msgs = [m["content"] for m in sent if m["role"] == "user"]
        self.assertTrue(any("[Arya]: Rencana awal" in c for c in user_msgs))
        self.assertEqual(sum(1 for c in user_msgs if "@Bayu lanjutkan" in c), 1)

    async def test_b04_visual_room_work_pipeline_adapts_to_members(self):
        with db.get_db() as conn:
            tid = db.create_task(conn, "Visual", "buat konsep poster", "auto")
            muse = FakeClient([ProviderResult.success('{"mode":"work","visual":true}')])
            gemini = FakeClient([ProviderResult.success("opini gemini")])
            mode = await RoomOrchestrator(conn, {"muse": muse, "gemini": gemini}).process_task(tid)
            self.assertEqual(mode, "work")
            self.assertEqual(db.get_task(conn, tid)["status"], "completed")

    async def test_two_round_discuss_and_mentions_only_mode(self):
        with db.get_db() as conn:
            db.create_room(conn, "Debat", ["arya", "bayu"])
            tid = db.create_task(conn, "Debat", "@all evaluasi opsi", "auto")
            muse = FakeClient()
            mode = await RoomOrchestrator(conn, {"muse": muse}).process_task(tid)
            self.assertEqual(mode, "discuss")
            steps = db.get_task_steps(conn, tid)
            self.assertEqual([s["seat_id"] for s in steps], ["arya", "bayu", "arya", "bayu"])

            db_v2.update_room_mode(conn, "Debat", "mentions_only")
            tid2 = db.create_task(conn, "Debat", "catatan tanpa mention", "auto")
            mode2 = await RoomOrchestrator(conn, {"muse": muse}).process_task(tid2)
            self.assertEqual(mode2, "mentions_only")
            self.assertEqual(db.get_task_steps(conn, tid2), [])


class SchedulerAttachmentEventTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "sched.db"
        self.patcher = patch.object(db, "DB_FILE", self.db_path)
        self.patcher.start()
        db.init_db()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_schedule_compute_and_atomic_fire(self):
        base = datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc)
        nxt = compute_next_run(
            {"schedule_type": "interval", "interval_minutes": 30, "weekdays": "1,2,3,4,5", "window_start": "09:00", "window_end": "17:00", "timezone": "Asia/Jakarta"},
            after_utc=base,
        )
        self.assertIsNotNone(nxt)

        due_time = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        with db.get_db() as conn:
            sid = db_v2.create_schedule(
                conn,
                {"room_id": "#umum", "name": "Pagi", "prompt": "@all cek", "schedule_type": "daily", "time_hm": "09:00", "next_run_at": due_time},
            )
        sched = DiscussionScheduler()
        self.assertEqual(sched.tick_once(), 1)
        self.assertEqual(sched.tick_once(), 0)  # atomic dedup prevents double-fire
        with db.get_db() as conn:
            self.assertEqual(db_v2.get_schedule(conn, sid)["run_count"], 1)

    def test_attachment_store_validation(self):
        store = AttachmentStore(Path(self.tmp.name) / "uploads", max_bytes=1024)
        meta = store.save("notes.txt", b"hello world", "text/plain")
        self.assertTrue(store.resolve_path(meta["storage_rel"]).is_file())
        with self.assertRaises(AttachmentError):
            store.save("bad.exe", b"mz")
        with self.assertRaises(AttachmentError):
            store.save("big.txt", b"x" * 2048)

    def test_event_bus_pub_sub(self):
        async def _run():
            b = EventBus()
            gen = b.subscribe()
            task = asyncio.create_task(gen.__anext__())
            await asyncio.sleep(0)
            b.publish("message.created", {"room_id": "#umum"})
            ev = await task
            await gen.aclose()
            return ev

        ev = asyncio.run(_run())
        self.assertEqual(ev["event"], "message.created")


class ApiV2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_FILE", Path(self.tmp.name) / "api2.db")
        self.key_patch = patch.object(main, "KEY_PATH", Path(self.tmp.name) / "secret.key")
        self.r2_key_patch = patch.object(routes_v2, "KEY_PATH", Path(self.tmp.name) / "secret.key")
        self.up_patch = patch.object(routes_v2, "UPLOAD_STORE", AttachmentStore(Path(self.tmp.name) / "uploads"))
        for p in (self.db_patch, self.key_patch, self.r2_key_patch, self.up_patch):
            p.start()

    def tearDown(self):
        for p in (self.up_patch, self.r2_key_patch, self.key_patch, self.db_patch):
            p.stop()
        self.tmp.cleanup()

    def test_localhost_origin_multi_accounts_media_and_briefing_api(self):
        with TestClient(main.app, base_url="http://localhost:8765") as client:
            r = client.post("/api/setup", json=CREDS, headers={**ORIGIN_LH, "X-Setup-Token": main._setup_token})
            self.assertEqual(r.status_code, 200, r.text)
            login = client.post("/api/login", json={"username": CREDS["username"], "password": CREDS["password"]}, headers=ORIGIN_LH)
            self.assertEqual(login.status_code, 200)
            headers = {**ORIGIN_LH, "X-CSRF-Token": login.json()["csrf_token"]}

            # B-07: is_system returned in room list
            rooms = client.get("/api/rooms").json()["rooms"]
            self.assertIn("is_system", rooms[0])

            # Multi-account Muse Direct (secret never echoed)
            acc = client.post(
                "/api/accounts",
                json={"name": "Muse Satu", "kind": "muse_direct", "secret": "hatch_sess=SECRET_COOKIE_VAL; datr=1"},
                headers=headers,
            )
            self.assertEqual(acc.status_code, 200, acc.text)
            listed = str(client.get("/api/accounts").json())
            self.assertNotIn("SECRET_COOKIE_VAL", listed)

            # Seat profile update & room mode
            self.assertEqual(
                client.put("/api/seats/arya/profile", json={"account_id": acc.json()["id"], "skills": "planning"}, headers=headers).status_code,
                200,
            )
            self.assertEqual(
                client.put("/api/rooms/%23umum/mode", json={"auto_mode": "discuss"}, headers=headers).status_code,
                200,
            )

            # Upload & fetch attachment
            up = client.post(
                "/api/rooms/%23umum/attachments",
                files={"file": ("doc.txt", b"isi lampiran", "text/plain")},
                headers=headers,
            )
            self.assertEqual(up.status_code, 200, up.text)
            att_url = up.json()["attachment"]["url"]
            self.assertEqual(client.get(att_url).content, b"isi lampiran")

            # Briefing API (Bearer token without Origin/CSRF)
            tok_resp = client.post("/api/briefing-tokens", json={"name": "Hermes"}, headers=headers)
            self.assertEqual(tok_resp.status_code, 200)
            bearer = {"Authorization": f"Bearer {tok_resp.json()['token']}"}
            brief = client.post("/api/v1/brief", json={"room_id": "#umum", "seat_id": "arya", "prompt": "audit cepat"}, headers=bearer)
            self.assertEqual(brief.status_code, 200, brief.text)
            self.assertEqual(client.get(f"/api/v1/tasks/{brief.json()['task_id']}", headers=bearer).status_code, 200)

    def test_no_auth_tester_mode_bypasses_login_safely(self):
        with patch.dict("os.environ", {"MAJELIS_NO_AUTH": "1"}):
            with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                sess = client.get("/api/session").json()
                self.assertFalse(sess["setup_required"])
                self.assertTrue(sess["authenticated"])
                self.assertTrue(sess["no_auth_mode"])
                self.assertEqual(client.get("/api/rooms").status_code, 200)
                csrf = client.get("/api/csrf").json()["csrf_token"]
                res = client.post(
                    "/api/rooms",
                    json={"name": "RuangTester", "seat_ids": ["muse"]},
                    headers={**ORIGIN_IP, "X-CSRF-Token": csrf},
                )
                self.assertEqual(res.status_code, 200, res.text)


if __name__ == "__main__":
    unittest.main()
