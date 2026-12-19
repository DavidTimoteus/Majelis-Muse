"""Tests for v6.9.0: 3-Layer Referral, Probe Endpoint, Usage ID fix & Activity Rail Shell."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import FEATURE_PROMPTS, REFERRAL_MARKER, MuseHub
from app.muse_client import ReplyResult, probe_referral_paths

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")


class _FakeRefClient:
    def __init__(self, reply_text: str) -> None:
        self.reply_text = reply_text

    async def reply(self, prompt: str, **_kw) -> ReplyResult:
        return ReplyResult(ok=True, text=self.reply_text, session_id="s-ref", baseline_seq=1)

    async def close(self) -> None:
        pass


class ReferralAndShellV69Tests(unittest.TestCase):
    def test_v68_db_migrates_referral_columns(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "v68.db"
            conn = sqlite3.connect(str(db_path))
            conn.execute(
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
                """
            )
            conn.close()
            with patch.object(db, "DB_FILE", db_path):
                db.init_db()
                with db.get_db() as c2:
                    cols = {r[1] for r in c2.execute("PRAGMA table_info(accounts)").fetchall()}
                    for col in ("referral_code", "referral_uses_left", "referral_reward", "referral_updated_at"):
                        self.assertIn(col, cols)

    def test_manual_referral_save_clear_validation_and_usage_id(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            with patch.object(db, "DB_FILE", td_path / "ref.db"):
                db.init_db()
                hub = MuseHub(td_path / "k.key", attachment_store=AttachmentStore(td_path / "uploads"))
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    aid = client.post("/api/accounts", json={"name": "RefMuse", "secret": "hatch_sess=s1"}).json()["id"]

                    # Invalid code rejected
                    bad = client.put(f"/api/accounts/{aid}/referral", json={"code": "no"})
                    self.assertEqual(bad.status_code, 422)

                    # Save valid manual code
                    ok = client.put(f"/api/accounts/{aid}/referral", json={
                        "code": "MUSE-AB12", "uses_left": 5, "reward": "1B tokens",
                    })
                    self.assertEqual(ok.status_code, 200, ok.text)
                    self.assertEqual(ok.json()["referral"]["code"], "MUSE-AB12")
                    self.assertEqual(ok.json()["referral"]["uses_left"], 5)

                    # POST /referral falls back to saved manual code when direct probe fails
                    with patch("app.muse_client.fetch_referral_direct", return_value=None):
                        got = client.post(f"/api/accounts/{aid}/referral")
                    self.assertEqual(got.status_code, 200, got.text)
                    self.assertEqual(got.json()["referral"]["code"], "MUSE-AB12")
                    self.assertEqual(got.json()["referral"]["source"], "saved")

                    # usage_summary includes BOTH id and account_id + referral metadata
                    u = client.get("/api/usage").json()["accounts"][0]
                    self.assertEqual(u["id"], aid)
                    self.assertEqual(u["account_id"], aid)
                    self.assertEqual(u["referral_code"], "MUSE-AB12")

                    # Clear manual code -> POST /referral returns 502 with honest instructions
                    clr = client.put(f"/api/accounts/{aid}/referral", json={"code": ""})
                    self.assertEqual(clr.status_code, 200)
                    self.assertEqual(clr.json()["referral"]["code"], "")
                    with patch("app.muse_client.fetch_referral_direct", return_value=None):
                        miss = client.post(f"/api/accounts/{aid}/referral")
                    self.assertEqual(miss.status_code, 502)

    def test_referral_agent_marker_autoparses_and_persists(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            with patch.object(db, "DB_FILE", td_path / "m.db"):
                db.init_db()
                fake = _FakeRefClient("CODE: INVITE77\nUSES_LEFT: 3\nREWARD: 1B bonus tokens")
                hub = MuseHub(
                    td_path / "k.key",
                    attachment_store=AttachmentStore(td_path / "uploads"),
                    client_factory=lambda _row, _s: fake,
                )
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    aid = client.post("/api/accounts", json={"name": "AgentR", "secret": "hatch_sess=s1"}).json()["id"]
                    rid = client.post("/api/rooms", json={
                        "name": "AgentR", "kind": "direct", "member_ids": [aid], "auto_mode": "none",
                    }).json()["room"]["id"]
                    self.assertIn("referral", FEATURE_PROMPTS)
                    asyncio.run(hub._run_turn(rid, f"{REFERRAL_MARKER} cek kode", [], gen=0))
                    with db.get_db() as conn:
                        acct = db.get_account(conn, aid)
                    self.assertEqual(acct["referral_code"], "INVITE77")
                    self.assertEqual(acct["referral_uses_left"], 3)
                    self.assertEqual(acct["referral_reward"], "1B bonus tokens")

    def test_probe_referral_sanitizes_and_reports_status(self):
        fake_resp_404 = MagicMock(status_code=404, headers={"content-type": "text/html"})
        fake_resp_200 = MagicMock(status_code=200, headers={"content-type": "application/json; charset=utf-8"})
        fake_resp_200.json.return_value = {"invite_code": "MUSE99", "uses_left": 2}

        def _fake_req(method, url, **_kw):
            return fake_resp_200 if url.endswith("/api/referrals") else fake_resp_404

        with patch("app.muse_client._request_with_retry", side_effect=_fake_req):
            probes = probe_referral_paths("hatch_sess=supersecretcookie")
        self.assertTrue(any(p["path"] == "/api/referrals" and p["matched_code"] for p in probes))
        self.assertTrue(any(p["path"] == "/api/referrals/me" for p in probes))
        self.assertNotIn("supersecretcookie", str(probes))
        # Reject English/placeholder words in REFERRAL: agent replies
        self.assertIsNone(db.parse_referral_report("REFERRAL: unknown\nUSES_LEFT: -"))
        self.assertIsNone(db.parse_referral_report("REFERRAL: none"))
        parsed_alias = db.parse_referral_report("REFERRAL: MUSE-7788\nUSES_LEFT: 2")
        self.assertEqual(parsed_alias, {"code": "MUSE-7788", "uses_left": 2, "reward": ""})

    def test_v69_activity_rail_shell_and_zero_innerhtml(self):
        static = Path(__file__).parent.parent / "app" / "static"
        html = (static / "index.html").read_text(encoding="utf-8")
        for token in (
            "activity-rail", "mobile-nav", "page-agents", "page-quota",
            "page-org", "page-network", "page-security", "paletteModal",
            "studioToast", "referralOverview", "quotaSummaryStrip",
            "agentsListCol", "agentDetailCol", "proxyPanel", "wgBridgeBox",
        ):
            self.assertIn(token, html, f"missing {token}")
        # Ensure Proxy/WireGuard live under page-network, NOT inside page-org
        org_start = html.index('id="page-org"')
        net_start = html.index('id="page-network"')
        sec_start = html.index('id="page-security"')
        self.assertNotIn("proxyPanel", html[org_start:net_start])
        self.assertIn("proxyPanel", html[net_start:sec_start])
        self.assertIn("wgBridgeBox", html[net_start:sec_start])
        for js_name in ("app.js", "mascots.js", "markdown.js", "usage.js", "views.js", "palette.js"):
            src = (static / js_name).read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", src, f"{js_name} must not use innerHTML")


if __name__ == "__main__":
    unittest.main()
