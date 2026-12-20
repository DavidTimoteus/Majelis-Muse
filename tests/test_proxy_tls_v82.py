"""Tests for strict https://muse.ai TLS proxy verification, check-all, and prune-dead."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")

from fastapi.testclient import TestClient

from app import db, main
from app.hub import MuseHub


class ProxyTlsPoolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.td = Path(self.tmp.name)
        self.db_patch = patch.object(db, "DB_FILE", self.td / "ptls.db")
        self.db_patch.start()
        db.init_db()
        self.hub = MuseHub(self.td / "k.key")
        with db.get_db() as conn:
            self.a1 = db.upsert_account(
                conn, account_id="m1", name="Agent1", ciphertext=self.hub.secrets.encrypt("hatch_sess=1", b"acct:m1")
            )
            db.add_proxy(conn, "p-good", "Good JP", "JP", self.hub.secrets.encrypt("http://1.1.1.1:8080", b"proxy:p-good"))
            db.add_proxy(conn, "p-dead", "Dead MITM", "US", self.hub.secrets.encrypt("http://2.2.2.2:80", b"proxy:p-dead"))
            db.add_proxy(conn, "p-busy-dead", "Assigned Dead", "SG", self.hub.secrets.encrypt("http://3.3.3.3:80", b"proxy:p-busy-dead"))
            db.assign_proxy(conn, "p-busy-dead", self.a1, "http://3.3.3.3:80")

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_single_test_check_all_and_prune_dead(self):
        def fake_tls(url: str, *, timeout: float = 8.0):
            if "1.1.1.1" in url:
                return {"ok": True, "status": 200, "latency_ms": 210, "error": ""}
            return {"ok": False, "status": 0, "latency_ms": 95, "error": "curl: (60) SSL mismatch"}

        def fake_ip(url: str, *, timeout: float = 12.0):
            return {"ok": True, "exit_ip": "1.2.3.4", "country": "US", "latency_ms": 150, "dns_mode": "proxy"}

        with (
            patch.object(main, "HUB", self.hub),
            patch.object(main.KEEPALIVE, "start", lambda: None),
            patch.object(main.SCHEDULER, "start", lambda: None),
            patch("app.proxy_utils.probe_muse_tls", side_effect=fake_tls),
            patch("app.proxy_utils.probe_proxy_exit_ip", side_effect=fake_ip),
        ):
            with TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"}) as client:
                # Single test marks MITM proxy as error even if ip probe succeeded
                t_bad = client.post("/api/proxies/p-dead/test").json()
                self.assertFalse(t_bad["ok"])
                self.assertIn("TLS muse.ai gagal", t_bad["error"])

                t_good = client.post("/api/proxies/p-good/test").json()
                self.assertTrue(t_good["ok"])
                self.assertTrue(t_good["muse_tls"]["ok"])

                # check-all updates every proxy
                ca = client.post("/api/proxies/check-all").json()
                self.assertEqual(ca["checked"], 3)
                self.assertEqual(ca["ok_count"], 1)
                self.assertEqual(ca["failed_count"], 2)

                # prune-dead deletes unassigned dead proxy, skips assigned dead proxy
                pr = client.post("/api/proxies/prune-dead", json={"check_first": False}).json()
                self.assertEqual(pr["removed"], 1)
                self.assertEqual(pr["removed_ids"], ["p-dead"])
                self.assertEqual(pr["skipped_assigned"], ["p-busy-dead"])
                self.assertEqual(pr["kept"], 2)


if __name__ == "__main__":
    unittest.main()
