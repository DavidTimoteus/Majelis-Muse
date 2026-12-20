"""Tests for v8.8 3-state circuit breaker, proxy auto-failover, LRU tunnel cap, adaptive keepalive, and Best-Quota handoff."""

from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import db, main, resilience
from app.hub import MuseHub
from app.keepalive import SessionKeepalive
from app.security import invalidate_lock_cache


class _DummyClient:
    def __init__(self, aid: str):
        self.aid = aid
        self.closed = False

    async def close(self):
        self.closed = True


class ResilienceAndHandoffTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._prev_no_lock = os.environ.get("MAJELIS_ALLOW_NO_LOCK")
        os.environ["MAJELIS_ALLOW_NO_LOCK"] = "1"
        self._patches = [
            patch.object(db, "DB_FILE", Path(self._tmp.name) / "resilience.db"),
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

    def _seed_account(self, name: str, *, latency_ms: int = 500) -> str:
        with db.get_db() as conn:
            ct = main.HUB.secrets.encrypt("hatch_sess=abc", b"tmp")
            aid = db.upsert_account(
                conn, account_id=None, name=name, ciphertext=ct, hint="hatch_sess=***", status="online",
            )
            enc = main.HUB.secrets.encrypt("hatch_sess=abc", f"acct:{aid}".encode("utf-8"))
            db.update_account_secret(conn, aid, enc, "hatch_sess=***")
            db.set_latency(conn, aid, latency_ms)
            return aid

    def test_circuit_breaker_two_strike_half_open_and_reset(self):
        with db.get_db() as conn:
            b1 = resilience.record_failure(conn, "account", "a1", "curl: (28) timed out")
            self.assertEqual(b1["state"], "closed")
            self.assertEqual(b1["fail_streak"], 1)
            self.assertEqual(b1["last_domain"], "proxy_net")

            b2 = resilience.record_failure(conn, "account", "a1", "curl: (35) connection was reset")
            self.assertEqual(b2["state"], "open")
            self.assertGreater(b2["remaining_seconds"], 0)

            past = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
            conn.execute("UPDATE circuit_breakers SET open_until = ? WHERE scope='account' AND target_id='a1'", (past,))
            b3 = resilience.get_breaker(conn, "account", "a1")
            self.assertEqual(b3["state"], "half_open")

            b4 = resilience.record_success(conn, "account", "a1")
            self.assertEqual(b4["state"], "closed")
            self.assertEqual(b4["fail_streak"], 0)

            ba = resilience.record_failure(conn, "account", "a2", "401 unauthorized cookie invalid")
            self.assertEqual(ba["state"], "open")
            self.assertEqual(ba["last_domain"], "auth_expired")

            br = resilience.record_failure(conn, "account", "a3", "HTTP 429 rate limit", retry_after=180)
            self.assertEqual(br["state"], "open")
            self.assertGreaterEqual(br["remaining_seconds"], 175)

    def test_proxy_scoring_and_auto_failover_route(self):
        aid = self._seed_account("Mustein")
        with db.get_db() as conn:
            p_old = main.HUB.secrets.encrypt("http://1.1.1.1:8080", b"proxy:p-old")
            p_dead = main.HUB.secrets.encrypt("http://2.2.2.2:8080", b"proxy:p-dead")
            p_slow = main.HUB.secrets.encrypt("http://3.3.3.3:8080", b"proxy:p-slow")
            p_fast = main.HUB.secrets.encrypt("socks5h://4.4.4.4:1080", b"proxy:p-fast")
            db.add_proxy(conn, "p-old", "JP-Old", "JP", p_old)
            db.add_proxy(conn, "p-dead", "JP-Dead", "JP", p_dead)
            db.add_proxy(conn, "p-slow", "US-Slow", "US", p_slow)
            db.add_proxy(conn, "p-fast", "JP-Fast", "JP", p_fast)
            db.set_proxy_health(conn, "p-old", ip="1.1.1.1", country="JP", latency_ms=9000, status="fail")
            db.set_proxy_health(conn, "p-dead", ip="2.2.2.2", country="JP", latency_ms=400, status="fail")
            db.set_proxy_health(conn, "p-slow", ip="3.3.3.3", country="US", latency_ms=2500, status="ok")
            db.set_proxy_health(conn, "p-fast", ip="4.4.4.4", country="JP", latency_ms=520, status="ok")
            db.assign_proxy(conn, "p-old", aid, "http://1.1.1.1:8080", encrypted_proxy=main.HUB.secrets.encrypt("http://1.1.1.1:8080", f"acct-proxy:{aid}".encode()))

        r = self.client.post(f"/api/accounts/{aid}/proxy/auto-failover")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["new_proxy_id"], "p-fast")
        self.assertEqual(body["region"], "JP")

        st = self.client.get("/api/resilience/status")
        self.assertEqual(st.status_code, 200)
        self.assertEqual(st.json()["standby_proxy"]["id"], "p-slow")

    def test_keepalive_avoids_single_strike_flapping(self):
        aid = self._seed_account("FlapTest")
        with db.get_db() as conn:
            acct = db.get_account(conn, aid)
        ka = SessionKeepalive(main.HUB, jitter_max_seconds=0.0)

        with patch("app.keepalive.fetch_session_info", side_effect=RuntimeError("curl: (28) timed out")):
            ok1 = asyncio.run(ka._ping_one(acct, asyncio.Semaphore(1)))
            self.assertFalse(ok1)
            with db.get_db() as conn:
                self.assertEqual(db.get_account(conn, aid)["status"], "online")
                self.assertEqual(resilience.get_breaker(conn, "account", aid)["state"], "closed")

            ok2 = asyncio.run(ka._ping_one(acct, asyncio.Semaphore(1)))
            self.assertFalse(ok2)
            with db.get_db() as conn:
                self.assertEqual(db.get_account(conn, aid)["status"], "error")
                self.assertEqual(resilience.get_breaker(conn, "account", aid)["state"], "open")

            # While open, keepalive skips probing immediately
            self.assertTrue(ka._should_skip_account(aid))

    def test_lru_tunnel_cap_and_session_cache(self):
        hub = MuseHub(
            Path(self._tmp.name) / "secret.key",
            client_factory=lambda row, _sec: _DummyClient(row["id"]),
        )
        hub.max_open_tunnels = 2

        async def _run():
            rows = []
            for i in range(3):
                enc = hub.secrets.encrypt("hatch_sess=x", f"acct:a{i}".encode())
                rows.append({"id": f"a{i}", "encrypted_secret": enc, "vm_id": ""})
            c0 = hub._get_client(rows[0])
            c1 = hub._get_client(rows[1])
            hub._get_client(rows[0])  # touch a0 so a1 becomes LRU
            hub._get_client(rows[2])
            await asyncio.sleep(0.05)
            self.assertTrue(c1.closed)
            self.assertFalse(c0.closed)
            self.assertEqual(set(hub._clients.keys()), {"a0", "a2"})
            await hub.aclose()

        asyncio.run(_run())
        hub.put_cached_session_info("a0", {"vm_id": "vm-1"})
        self.assertEqual(hub.get_cached_session_info("a0")["vm_id"], "vm-1")
        hub.invalidate_session_cache("a0")
        self.assertIsNone(hub.get_cached_session_info("a0"))

    def test_handoff_ranking_and_room_transfer(self):
        src = self._seed_account("Mustein", latency_ms=2800)
        busy = self._seed_account("MuseBusy", latency_ms=400)
        best = self._seed_account("MuseFresh", latency_ms=550)
        dead = self._seed_account("MuseAuthDead", latency_ms=300)

        with db.get_db() as conn:
            db.save_quota_snapshot(conn, busy, "PLAN: Free\nWEEKLY_USED_PCT: 95\nADDITIONAL_LEFT: -\n")
            db.save_quota_snapshot(conn, best, "PLAN: Free\nWEEKLY_USED_PCT: 5\nADDITIONAL_LEFT: 1B\n")
            resilience.record_failure(conn, "account", dead, "401 unauthorized cookie expired")
            rid = db.create_room(conn, "Mustein", "direct", [src], auto_mode="none")
            db.add_message(conn, rid, "user", "Kamu", "user", "Buatkan outline artikel AI.")
            db.add_message(conn, rid, src, "Mustein", "muse", "Ini outline bagian 1 dan 2.")

        c_res = self.client.get(f"/api/accounts/{src}/handoff-candidates?room_id={rid}")
        self.assertEqual(c_res.status_code, 200, c_res.text)
        data = c_res.json()
        self.assertEqual(data["best"]["id"], best)
        self.assertTrue(data["best"]["eligible"])
        dead_entry = next(x for x in data["candidates"] if x["id"] == dead)
        self.assertFalse(dead_entry["eligible"])
        self.assertIn("outline artikel AI", data["summary_preview"])

        with patch.object(main.HUB, "submit_user_message", return_value={"id": 999}) as sub_mock:
            h_res = self.client.post(
                f"/api/rooms/{rid}/handoff",
                json={"target_account_id": best, "instruction": "Lanjutkan bagian 3.", "send_now": True},
            )
        self.assertEqual(h_res.status_code, 200, h_res.text)
        hb = h_res.json()
        self.assertEqual(hb["target_account_id"], best)
        self.assertEqual(hb["message_id"], 999)
        sent_prompt = sub_mock.call_args.args[1]
        self.assertIn("[HANDOFF DARI Mustein]", sent_prompt)
        self.assertIn("Lanjutkan bagian 3.", sent_prompt)

    def test_static_handoff_asset_and_sw_cache(self):
        import re
        static_dir = Path(__file__).resolve().parent.parent / "app" / "static"
        self.assertTrue((static_dir / "handoff.js").is_file())
        sw = (static_dir / "sw.js").read_text(encoding="utf-8")
        self.assertIn('"/static/handoff.js"', sw)
        m = re.search(r"majelis-shell-v(\d+)", sw)
        self.assertIsNotNone(m)
        self.assertGreaterEqual(int(m.group(1)), 37)


if __name__ == "__main__":
    unittest.main()
