"""Tests for v9.0 SQLite hardening: indexes, PRAGMAs, orphan cleanup, online backup, maintenance, and admin APIs."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, db_maintenance, main, resilience
from app.security import invalidate_lock_cache


class DatabaseHardeningTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._db_file = Path(self._tmp.name) / "hardened.db"
        self._prev_no_lock = os.environ.get("MAJELIS_ALLOW_NO_LOCK")
        os.environ["MAJELIS_ALLOW_NO_LOCK"] = "1"
        self._patches = [
            patch.object(db, "DB_FILE", self._db_file),
            patch.object(main.KEEPALIVE, "start", lambda: None),
            patch.object(main.SCHEDULER, "start", lambda: None),
        ]
        for p in self._patches:
            p.start()
        db.init_db()
        invalidate_lock_cache()
        self.client = TestClient(
            main.app,
            base_url="http://127.0.0.1:8765",
            headers={"Origin": "http://127.0.0.1:8765"},
        )
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        for p in reversed(self._patches):
            p.stop()
        invalidate_lock_cache()
        if self._prev_no_lock is None:
            os.environ.pop("MAJELIS_ALLOW_NO_LOCK", None)
        else:
            os.environ["MAJELIS_ALLOW_NO_LOCK"] = self._prev_no_lock
        self._tmp.cleanup()

    def test_pragmas_indexes_and_circuit_breakers_created_on_init(self):
        with db.get_db() as conn:
            health = db_maintenance.verify_database(conn, self._db_file)
            indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        self.assertTrue(health["ok"])
        self.assertEqual(health["journal_mode"], "wal")
        self.assertEqual(health["synchronous"], 1)  # NORMAL
        self.assertEqual(health["foreign_keys"], 1)
        self.assertEqual(health["user_version"], 3)
        self.assertIn("circuit_breakers", health["row_counts"])
        for idx in (
            "idx_rooms_updated", "idx_room_members_account", "idx_messages_reply",
            "idx_messages_room_session", "idx_attachments_room_time",
            "idx_tasks_status_assignee", "idx_tasks_code", "idx_decisions_status_time",
            "idx_approvals_time", "idx_proxy_assigned",
        ):
            self.assertIn(idx, indexes)

    def test_delete_account_and_proxy_cleanup_zero_orphans(self):
        with db.get_db() as conn:
            aid = db.upsert_account(conn, account_id=None, name="GhostTest", ciphertext=b"x", hint="h")
            db.add_proxy(conn, "p1", "JP-1", "JP", b"enc")
            db.assign_proxy(conn, "p1", aid, "http://1.2.3.4:8080")
            db.upsert_employee_profile(conn, aid, "ghost")
            resilience.record_failure(conn, "account", aid, "timeout")
            resilience.record_failure(conn, "proxy", "p1", "timeout")

            self.assertTrue(db.delete_account(conn, aid))
            self.assertEqual(db.get_proxy(conn, "p1")["assigned_account_id"], "")
            self.assertIsNone(db.get_employee_profile(conn, aid))
            self.assertEqual(resilience.list_breakers(conn, scope="account"), [])

            self.assertTrue(db.delete_proxy(conn, "p1"))
            self.assertEqual(resilience.list_breakers(conn, scope="proxy"), [])

    def test_repair_orphans_and_maintenance_pruning(self):
        with db.get_db() as conn:
            aid = db.upsert_account(conn, account_id=None, name="KeepMe", ciphertext=b"x", hint="h")
            db.add_proxy(conn, "p-ghost", "US-Ghost", "US", b"enc")
            conn.execute("UPDATE proxy_pool SET assigned_account_id = 'deleted-acct' WHERE id = 'p-ghost'")
            db.upsert_employee_profile(conn, "deleted-acct", "orphan-handle")
            resilience.record_failure(conn, "account", "deleted-acct", "timeout")

            old_ts = (datetime.now(timezone.utc) - timedelta(days=120)).isoformat()
            new_ts = db.now_iso()
            conn.execute(
                "INSERT INTO usage_events (account_id, room_id, prompt_chars, reply_chars, est_tokens, ok, created_at) VALUES (?, '', 10, 10, 5, 1, ?)",
                (aid, old_ts),
            )
            conn.execute(
                "INSERT INTO usage_events (account_id, room_id, prompt_chars, reply_chars, est_tokens, ok, created_at) VALUES (?, '', 10, 10, 5, 1, ?)",
                (aid, new_ts),
            )
            for i in range(6):
                conn.execute(
                    "INSERT INTO quota_snapshots (account_id, report, created_at) VALUES (?, ?, ?)",
                    (aid, f"PLAN: Free {i}", new_ts),
                )

            res = db_maintenance.run_maintenance(conn, prune_usage_days=90, keep_quota_per_account=3)
            self.assertEqual(res["orphans"]["released_proxies"], 1)
            self.assertEqual(res["orphans"]["removed_profiles"], 1)
            self.assertEqual(res["orphans"]["removed_breakers"], 1)
            self.assertEqual(res["pruned_usage"], 1)
            self.assertEqual(res["pruned_quota"], 3)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM quota_snapshots").fetchone()[0], 3)

    def test_online_backup_rotation_and_admin_endpoints(self):
        bdir = self._db_file.parent / "backup"
        # init_db already took 1 auto backup; calling maybe_auto_backup again should skip
        self.assertIsNone(db_maintenance.maybe_auto_backup(self._db_file, max_age_hours=24.0))

        # Manual backups via API + verify rotation keeps latest 2
        b1 = db_maintenance.create_online_backup(self._db_file, bdir, label="one", keep=2)
        b2 = db_maintenance.create_online_backup(self._db_file, bdir, label="two", keep=2)
        self.assertEqual(b1["integrity"], "ok")
        self.assertEqual(b2["integrity"], "ok")
        self.assertLessEqual(len(list(bdir.glob("musehub-*.db"))), 2)

        h = self.client.get("/api/admin/db/health")
        self.assertEqual(h.status_code, 200, h.text)
        self.assertTrue(h.json()["ok"])
        self.assertGreaterEqual(len(h.json()["backups"]), 1)

        bk = self.client.post("/api/admin/db/backup")
        self.assertEqual(bk.status_code, 200, bk.text)
        self.assertEqual(bk.json()["integrity"], "ok")

        mt = self.client.post("/api/admin/db/maintain")
        self.assertEqual(mt.status_code, 200, mt.text)
        self.assertTrue(mt.json()["ok"])

    def test_recover_stale_streaming_on_init(self):
        with db.get_db() as conn:
            aid = db.upsert_account(conn, account_id=None, name="StreamBot", ciphertext=b"x", hint="h")
            rid = db.create_room(conn, "Stale", "direct", [aid], auto_mode="none")
            msg = db.add_message(conn, rid, aid, "StreamBot", "muse", "", status="streaming")
        db.init_db()
        with db.get_db() as conn:
            after = db.get_message(conn, msg["id"])
        self.assertEqual(after["status"], "error")
        self.assertIn("restart", after["error_text"].lower())


if __name__ == "__main__":
    unittest.main()
