"""Unit tests for v9.3.0 audit fixes, persistent session signing, encrypted backup, and breaker wiring."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import db, db_maintenance, hub as hub_mod, main, resilience, routes_muse_power, security
from app.hub import MuseHub
from app.muse_login import BrowserLoginManager
from app.scheduler import DiscussionScheduler


class _FakePowerClient:
    def __init__(self, pending=None):
        self._pending = list(pending or [])

    async def list_pending_approvals(self):
        return list(self._pending)

    async def approve_pending(self):
        return list(self._pending)


class AuditFixesV93Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_file = self.root / "musehub.db"
        self.key_file = self.root / "secret.key"
        self.key_file.write_bytes(os.urandom(32))
        self.p_db = patch.object(db, "DB_FILE", self.db_file)
        self.p_db.start()
        db.init_db()
        with db.get_db() as conn:
            db.kv_set(conn, security.LOCK_DISABLED_KV_KEY, "1")
        security._signing_cache = None
        security.invalidate_lock_cache()

    def tearDown(self):
        security._signing_cache = None
        security.invalidate_lock_cache()
        self.p_db.stop()
        self.tmp.cleanup()

    async def test_scheduler_tick_on_event_loop_and_skips_sleeping_room(self):
        submitted = []

        class _FakeHub:
            def submit_user_message(self, room_id, prompt):
                # Must be called inside the running event loop thread.
                asyncio.get_running_loop()
                submitted.append((room_id, prompt))

        with db.get_db() as conn:
            db.upsert_account(conn, account_id="a-sleep", name="Sleeper", ciphertext=b"x", enabled=0)
            db.upsert_account(conn, account_id="a-awake", name="Awake", ciphertext=b"y", enabled=1)
            r_sleep = db.create_room(conn, "SleepRoom", "group", ["a-sleep"])
            r_awake = db.create_room(conn, "AwakeRoom", "group", ["a-awake"])
            past = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
            s1 = db.create_schedule(conn, {
                "room_id": r_sleep, "prompt": "ping sleep", "schedule_type": "daily",
                "time_hm": "09:00", "next_run_at": past,
            })
            s2 = db.create_schedule(conn, {
                "room_id": r_awake, "prompt": "ping awake", "schedule_type": "daily",
                "time_hm": "09:00", "next_run_at": past,
            })

        sched = DiscussionScheduler(_FakeHub(), tick_seconds=0.05)
        fired = sched.tick_once()
        self.assertEqual(fired, 1)
        self.assertEqual(submitted, [(r_awake, "ping awake")])
        with db.get_db() as conn:
            sch_sleep = db.get_schedule(conn, s1)
            sch_awake = db.get_schedule(conn, s2)
        self.assertEqual(sch_sleep["last_status"], "skipped")
        self.assertIn("tidur", sch_sleep["last_error"].lower())
        self.assertEqual(sch_awake["last_status"], "ok")

    def test_plan_majelis_defaults_synthesizer_to_mandor(self):
        members = [
            {"id": "k1", "name": "KaryawanSatu", "org_role": "karyawan", "enabled": 1},
            {"id": "m1", "name": "MandorSatu", "org_role": "mandor", "enabled": 1},
        ]
        plan = hub_mod._plan_majelis({"auto_mode": "majelis", "synthesizer_id": "", "majelis_budget": 0}, members)
        phase3 = [m["id"] for m, r in plan if r == 3]
        self.assertEqual(phase3, ["m1"])

    def test_best_karyawan_and_pool_summary_exclude_sleeping(self):
        with db.get_db() as conn:
            db.upsert_account(conn, account_id="k-sleep", name="SleepK", ciphertext=b"1", enabled=0)
            db.set_org_role(conn, "k-sleep", "karyawan")
            db.set_account_status(conn, "k-sleep", "online")
            db.save_quota_snapshot(conn, "k-sleep", "PLAN: Pro\nWEEKLY_USED_PCT: 0%\n")

            db.upsert_account(conn, account_id="k-awake", name="AwakeK", ciphertext=b"2", enabled=1)
            db.set_org_role(conn, "k-awake", "karyawan")
            db.set_account_status(conn, "k-awake", "online")
            db.save_quota_snapshot(conn, "k-awake", "PLAN: Free\nWEEKLY_USED_PCT: 40%\n")

            best = db.best_karyawan(conn)
            summary = db.pool_summary(conn)

        self.assertIsNotNone(best)
        self.assertEqual(best["id"], "k-awake")
        self.assertEqual(summary["awake"], 1)
        self.assertEqual(summary["sleeping"], 1)
        self.assertEqual(summary["ready"], 1)

    def test_auto_allow_kill_blocks_autorun_and_majelis_decision(self):
        fake_hub = MuseHub(self.key_file, client_factory=lambda _r, _s: _FakePowerClient())
        with db.get_db() as conn:
            cipher = fake_hub.secrets.encrypt("hatch_sess=abc", b"acct:a1")
            db.upsert_account(conn, account_id="a1", name="MuseOne", ciphertext=cipher, enabled=1)
            rid = db.create_room(conn, "MajelisRoom", "group", ["a1"])
            conn.execute("UPDATE rooms SET auto_allow = 1 WHERE id = ?", (rid,))
            db.kv_set(conn, "auto_allow_kill", "1")
            room = db.get_room(conn, rid)
            member = room["members"][0]

        with patch.object(routes_muse_power, "_hub_getter", lambda: fake_hub):
            with patch.object(main, "HUB", fake_hub):
                with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    res = client.post("/api/accounts/a1/approvals/auto-run")
                    self.assertEqual(res.status_code, 409)

        fake_hub._record_majelis_synthesis(
            room,
            member,
            "KEPUTUSAN: Rilis v9.3\nPERTANYAAN: Tidak ada\nLANGKAH:\n- Jalankan tes\nDISENT: Tidak ada",
        )
        with db.get_db() as conn:
            decs = db.list_decisions(conn, rid)
            tasks = db.list_tasks(conn, rid)
        self.assertEqual(len(decs), 1)
        self.assertEqual(decs[0]["status"], "proposed")
        self.assertEqual(tasks, [])

    def test_login_complete_duplicate_name_preserves_cache_for_retry(self):
        import time as _t
        mgr = BrowserLoginManager()
        mgr._completed_cache["sess-1"] = (
            _t.monotonic(),
            {"done": True, "cookies": "hatch_sess=REAL_OTP_COOKIE", "proxy_url": ""},
        )

        with db.get_db() as conn:
            db.upsert_account(conn, account_id="dup1", name="Existing", ciphertext=b"c", enabled=1)

        with patch.object(main, "LOGIN_MANAGER", mgr), patch.object(main, "HUB", MuseHub(self.key_file)):
            with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                r1 = client.post("/api/muse/login/complete", json={
                    "session_id": "sess-1", "code": "123456", "name": "Existing", "desk_role": "Agen", "avatar_style": "cat",
                })
                self.assertEqual(r1.status_code, 409)
                self.assertIn("sess-1", mgr._completed_cache)

                r2 = client.post("/api/muse/login/complete", json={
                    "session_id": "sess-1", "code": "123456", "name": "UniqueName", "desk_role": "Agen", "avatar_style": "cat",
                })
                self.assertEqual(r2.status_code, 200, r2.text)
                self.assertNotIn("sess-1", mgr._completed_cache)

    def test_persistent_session_cookie_and_epoch_rotation(self):
        tok = security.make_session_cookie()
        self.assertTrue(security.verify_session_cookie(tok))
        # Simulate restart by clearing in-memory cache
        security._signing_cache = None
        security._SIGNING_SECRET = os.urandom(32)
        self.assertTrue(security.verify_session_cookie(tok))
        # Rotating revokes old tokens even after restart
        security.rotate_signing_secret()
        self.assertFalse(security.verify_session_cookie(tok))

    def test_encrypted_backup_bundle_roundtrip_and_wrong_passphrase(self):
        with db.get_db() as conn:
            db.upsert_account(conn, account_id="bk1", name="BackupMuse", ciphertext=b"enc", enabled=1)
        bundle = db_maintenance.export_encrypted_bundle(self.db_file, self.key_file, "SandiKuat#99")
        self.assertTrue(bundle.startswith(b"MJLBK1"))
        with self.assertRaises(ValueError):
            db_maintenance.import_encrypted_bundle(bundle, "SandiSalah!!", self.db_file, self.key_file)

        dest_dir = self.root / "restored"
        dest_dir.mkdir()
        dest_db = dest_dir / "musehub.db"
        dest_key = dest_dir / "secret.key"
        res = db_maintenance.import_encrypted_bundle(bundle, "SandiKuat#99", dest_db, dest_key)
        self.assertTrue(res["ok"])
        self.assertEqual(dest_key.read_bytes(), self.key_file.read_bytes())

    def test_proxies_test_updates_circuit_breaker(self):
        fake_hub = MuseHub(self.key_file)
        with db.get_db() as conn:
            enc = fake_hub.secrets.encrypt("socks5h://127.0.0.1:10808", b"proxy:p1")
            db.add_proxy(conn, "p1", "JP-1", "JP", enc)
            resilience.record_failure(conn, "proxy", "p1", "connection reset", domain="proxy_net")
            resilience.record_failure(conn, "proxy", "p1", "connection reset", domain="proxy_net")
            self.assertEqual(resilience.get_breaker(conn, "proxy", "p1")["state"], "open")

        fake_probe = {
            "ok": True, "exit_ip": "1.2.3.4", "country": "JP", "latency_ms": 120,
            "is_datacenter": False, "rollout_supported": True, "dns_mode": "socks5h",
        }
        with patch.object(main, "HUB", fake_hub), \
             patch("app.routes_workspace._hub_getter", lambda: fake_hub), \
             patch("app.routes_workspace._probe_pool_proxy_sync", return_value=fake_probe):
            with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                r = client.post("/api/proxies/p1/test")
                self.assertEqual(r.status_code, 200, r.text)
        with db.get_db() as conn:
            br = resilience.get_breaker(conn, "proxy", "p1")
        self.assertEqual(br["state"], "closed")
        self.assertEqual(br["fail_streak"], 0)
