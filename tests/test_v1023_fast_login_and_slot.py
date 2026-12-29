"""Tests for v10.2.3: instant muse-deck-style account slots, email autofill bridge,
fast-fail invalid OTP handling, Next button priority, and resend_code.
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import db, desktop_bridge, main, muse_login, security
from app.hub import MuseHub
from app.muse_client import MuseAccountClient, MuseError


class TestV1023FastLoginAndSlot(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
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
        self.hub = MuseHub(self.key_file)

    def tearDown(self) -> None:
        security.invalidate_lock_cache()
        self.p_db.stop()
        self.tmp.cleanup()

    def test_instant_slot_auto_names_and_exports_cleanly(self) -> None:
        with patch.object(main, "HUB", self.hub):
            client = TestClient(main.app, base_url="http://127.0.0.1:8765")
            r1 = client.post("/api/accounts/slot", json={"name": "", "linked_email": "alpha@example.com"})
            r2 = client.post("/api/accounts/slot", json={"name": "Muse", "linked_email": "beta@example.com"})
            self.assertEqual(r1.status_code, 200, r1.text)
            self.assertEqual(r2.status_code, 200, r2.text)
            self.assertEqual(r1.json()["name"], "Muse 1")
            self.assertEqual(r2.json()["name"], "Muse 2")

            exp = desktop_bridge.export_account_session(r1.json()["id"], data_dir=self.root)
            self.assertEqual(exp["linked_email"], "alpha@example.com")
            self.assertEqual(exp["cookies"], [])

            # Empty slot client constructs safely without ValueError, fails clearly on tunnel connect
            cli = MuseAccountClient("")
            self.assertEqual(cli.cookies, "")

    async def test_empty_slot_tunnel_raises_clear_error(self) -> None:
        cli = MuseAccountClient("")
        with self.assertRaises(MuseError) as ctx:
            await cli._gw_live()
        self.assertIn("belum login", str(ctx.exception).lower())

    def test_submit_selectors_prioritize_next_and_invalid_code_detection(self) -> None:
        self.assertIn('button:has-text("Next")', muse_login.SUBMIT_SELECTORS[:2])
        self.assertIn('button:has-text("Berikutnya")', muse_login.SUBMIT_SELECTORS[:2])
        self.assertTrue(muse_login._has_invalid_code_text("That code is incorrect or has expired."))
        self.assertFalse(muse_login._has_invalid_code_text("Enter your 6-digit code"))

    async def test_resend_code_keeps_session_alive(self) -> None:
        mgr = muse_login.BrowserLoginManager()
        sess = muse_login._LoginSession(session_id="sid-1", email="a@b.com", page=SimpleNamespace())
        mgr._sessions["sid-1"] = sess
        with patch.object(muse_login, "_click_any", new=AsyncMock(return_value=True)):
            res = await mgr.resend_code("sid-1")
        self.assertTrue(res["ok"])
        self.assertIn("sid-1", mgr._sessions)

    def test_index_html_clean_and_zero_innerhtml(self) -> None:
        root = Path(__file__).parent.parent
        html = (root / "app" / "static" / "index.html").read_text(encoding="utf-8")
        ids = re.findall(r'\bid="([^"]+)"', html)
        self.assertEqual({k: v for k, v in Counter(ids).items() if v > 1}, {})
        self.assertNotIn("gemini", html.lower())
        self.assertIn('id="tabInstant"', html)
        self.assertIn('id="resendLoginBtn"', html)
        for js in (root / "app" / "static").glob("*.js"):
            self.assertNotIn("inner" + "HTML", js.read_text(encoding="utf-8"), js.name)


if __name__ == "__main__":
    unittest.main()
