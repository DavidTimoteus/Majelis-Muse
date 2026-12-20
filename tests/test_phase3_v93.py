"""Unit tests for v9.3.0 Phase 3: approval inbox, /v1 pooled API, activity extraction, SW cache, sing-box SHA-256."""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main, routes_muse_power, routes_v1, security
from app.hub import MuseHub
from app.muse_client import _SubscribeTracker
from app.wireguard_bridge import _parse_checksum_for_asset, _resolve_asset_sha256


class _FakeClient:
    def __init__(self, *, pending=None, ok=True, text="Halo dari Muse", error=""):
        self._pending = list(pending or [])
        self._ok = ok
        self._text = text
        self._error = error

    async def get_permissions_panel(self):
        return {"pending": list(self._pending)}

    async def list_pending_approvals(self):
        return list(self._pending)

    async def reply(self, prompt, session_id="", room_title=""):
        return SimpleNamespace(ok=self._ok, text=self._text, error=self._error)


class Phase3V93Tests(unittest.TestCase):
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
        security.invalidate_lock_cache()
        routes_v1._in_flight.clear()

    def tearDown(self):
        routes_v1._in_flight.clear()
        self.p_db.stop()
        self.tmp.cleanup()

    def test_approvals_pending_aggregates_awake_only(self):
        clients = {
            "a1": _FakeClient(pending=[{"id": "ap-1", "host": "example.com", "path": "/run", "summary": "Jalankan tes", "risk": "medium"}]),
            "a2": _FakeClient(pending=[{"id": "ap-2", "host": "sleep.test", "path": "/", "summary": "Skip me"}]),
        }
        fake_hub = MuseHub(self.key_file, client_factory=lambda row, _s: clients[row["id"]])
        with db.get_db() as conn:
            for aid, name, en in (("a1", "AwakeOne", 1), ("a2", "SleepOne", 0)):
                db.upsert_account(conn, account_id=aid, name=name, ciphertext=fake_hub.secrets.encrypt("hatch_sess=x", f"acct:{aid}".encode()), enabled=en)
        with patch.object(routes_muse_power, "_hub_getter", lambda: fake_hub), patch.object(main, "HUB", fake_hub):
            with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                r = client.get("/api/approvals/pending")
                self.assertEqual(r.status_code, 200, r.text)
                data = r.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["account_id"], "a1")
        self.assertEqual(data["items"][0]["approval_id"], "ap-1")

    def test_v1_models_chat_failover_and_sse(self):
        clients = {
            "bad": _FakeClient(ok=False, error="502 proxy timeout"),
            "good": _FakeClient(ok=True, text="Jawaban cadangan sukses!"),
        }
        fake_hub = MuseHub(self.key_file, client_factory=lambda row, _s: clients[row["id"]])
        with db.get_db() as conn:
            db.upsert_account(conn, account_id="bad", name="MuseBad", ciphertext=fake_hub.secrets.encrypt("hatch_sess=1", b"acct:bad"), enabled=1)
            db.save_quota_snapshot(conn, "bad", "PLAN: Pro\nWEEKLY_USED_PCT: 5%\n")
            db.upsert_account(conn, account_id="good", name="MuseGood", ciphertext=fake_hub.secrets.encrypt("hatch_sess=2", b"acct:good"), enabled=1)
            db.save_quota_snapshot(conn, "good", "PLAN: Free\nWEEKLY_USED_PCT: 30%\n")
            read_key = db.create_api_key(conn, "reader", "read")["key"]
            gen_key = db.create_api_key(conn, "gen", "generate")["key"]

        with patch.object(routes_v1, "_hub_getter", lambda: fake_hub), patch.object(main, "HUB", fake_hub):
            with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                self.assertEqual(client.get("/v1/models").status_code, 401)
                self.assertEqual(client.get("/v1/models", headers={"Authorization": "Bearer bad"}).status_code, 401)

                rm = client.get("/v1/models", headers={"X-API-Key": read_key})
                self.assertEqual(rm.status_code, 200, rm.text)
                ids = [m["id"] for m in rm.json()["data"]]
                self.assertIn("muse-pool", ids)
                self.assertIn("muse/MuseGood", ids)

                # Read-only key cannot call chat completions
                self.assertEqual(
                    client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {read_key}"}, json={"model": "muse-pool", "messages": [{"role": "user", "content": "hi"}]}).status_code,
                    401,
                )

                # Pooled call tries MuseBad (higher score), fails over 1x to MuseGood
                rc = client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {gen_key}"},
                    json={"model": "muse-pool", "messages": [{"role": "user", "content": "Tes failover"}]},
                )
                self.assertEqual(rc.status_code, 200, rc.text)
                body = rc.json()
                self.assertEqual(body["x_muse_account"], "MuseGood")
                self.assertEqual(body["choices"][0]["message"]["content"], "Jawaban cadangan sukses!")

                # Direct model + SSE stream
                rs = client.post(
                    "/v1/chat/completions",
                    headers={"X-API-Key": gen_key},
                    json={"model": "muse/MuseGood", "stream": True, "messages": [{"role": "user", "content": "stream"}]},
                )
                self.assertEqual(rs.status_code, 200, rs.text)
                self.assertIn("text/event-stream", rs.headers["content-type"])
                self.assertIn("data: [DONE]", rs.text)
                first_line = next(ln for ln in rs.text.splitlines() if ln.startswith("data: {"))
                parsed = json.loads(first_line[6:])
                self.assertEqual(parsed["x_muse_account"], "MuseGood")

    def test_subscribe_tracker_extract_activity(self):
        tracker = _SubscribeTracker("sid-1")
        step1 = tracker.extract_activity({"event": "tool.call", "payload": {"session_id": "sid-1", "tool": "web_search", "query": "muse"}})
        self.assertIsNotNone(step1)
        self.assertEqual(step1["kind"], "tool")
        self.assertIn("web_search", step1["label"])
        step2 = tracker.extract_activity({"event": "browser.open", "payload": {"session_id": "other-sid", "url": "https://x"}})
        self.assertIsNone(step2)
        step3 = tracker.extract_activity({"event": "browser.open", "payload": {"session_id": "sid-1", "url": "https://muse.ai"}})
        self.assertEqual(step3["kind"], "browser")
        self.assertEqual(len(tracker.activities), 2)

    def test_sw_js_lists_all_static_js_modules(self):
        static_dir = Path(__file__).resolve().parent.parent / "app" / "static"
        sw_text = (static_dir / "sw.js").read_text(encoding="utf-8")
        m_ver = re.search(r'const CACHE = "majelis-shell-v(\d+)";', sw_text)
        self.assertIsNotNone(m_ver)
        self.assertGreaterEqual(int(m_ver.group(1)), 42)
        m = re.search(r"const SHELL = \[(.*?)\];", sw_text, re.S)
        self.assertIsNotNone(m)
        shell_entries = set(re.findall(r'"(/static/[^"]+)"', m.group(1)))
        for js in static_dir.glob("*.js"):
            if js.name == "sw.js":
                continue
            self.assertIn(f"/static/{js.name}", shell_entries, f"Missing {js.name} in sw.js SHELL")

    def test_parse_checksum_for_asset(self):
        digest = "a" * 64
        sample = f"{'b' * 64}  other.tar.gz\n{digest}  sing-box-1.11.0-windows-amd64.zip\n"
        self.assertEqual(_parse_checksum_for_asset(sample, "sing-box-1.11.0-windows-amd64.zip"), digest)
        self.assertEqual(_parse_checksum_for_asset(sample, "missing.zip"), "")

    def test_resolve_asset_sha256_from_github_digest(self):
        digest = "a" * 64
        pkg = {"name": "sing-box-1.14.10-windows-amd64.zip", "digest": f"sha256:{digest}"}
        self.assertEqual(_resolve_asset_sha256(pkg, []), digest)
        self.assertEqual(_resolve_asset_sha256({"name": "x.zip", "digest": "sha256:bad"}, []), "")
        self.assertEqual(_resolve_asset_sha256({"name": "x.zip"}, []), "")
