"""Tests for unlocked owner disabling Studio password lock without env override."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main
from app.security import invalidate_lock_cache


class StudioLockOptOutTests(unittest.TestCase):
    def test_first_run_requires_lock_then_unlocked_owner_can_disable_and_reenable(self):
        with tempfile.TemporaryDirectory() as td:
            prev = os.environ.pop("MAJELIS_ALLOW_NO_LOCK", None)
            try:
                with (
                    patch.object(db, "DB_FILE", Path(td) / "optout.db"),
                    patch.object(main.KEEPALIVE, "start", lambda: None),
                    patch.object(main.SCHEDULER, "start", lambda: None),
                ):
                    db.init_db()
                    invalidate_lock_cache()
                    with TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"}) as client:
                        # 1. Fresh DB blocks API and refuses empty password
                        st0 = client.get("/api/auth/status").json()
                        self.assertTrue(st0["setup_required"])
                        self.assertEqual(client.get("/api/accounts").status_code, 428)
                        self.assertEqual(client.post("/api/auth/setup", json={"password": ""}).status_code, 422)

                        # 2. Setup password enables lock and unlocks current browser cookie
                        ok_setup = client.post("/api/auth/setup", json={"password": "password-kuat-1"})
                        self.assertEqual(ok_setup.status_code, 200, ok_setup.text)
                        self.assertTrue(ok_setup.json()["enabled"])

                        # 3. Unauthenticated caller cannot disable lock with empty password
                        saved_cookies = dict(client.cookies)
                        client.cookies.clear()
                        self.assertEqual(client.get("/api/accounts").status_code, 401)
                        self.assertEqual(client.post("/api/auth/setup", json={"password": ""}).status_code, 401)

                        # 4. Unlocked owner CAN disable lock via empty password
                        client.cookies.update(saved_cookies)
                        dis = client.post("/api/auth/setup", json={"password": ""})
                        self.assertEqual(dis.status_code, 200, dis.text)
                        self.assertFalse(dis.json()["enabled"])
                        client.cookies.clear()
                        st_off = client.get("/api/auth/status").json()
                        self.assertFalse(st_off["enabled"])
                        self.assertFalse(st_off["setup_required"])
                        self.assertEqual(client.get("/api/accounts").status_code, 200)

                        # 5. Re-enabling password locks Studio again
                        re_on = client.post("/api/auth/setup", json={"password": "password-baru-2"})
                        self.assertEqual(re_on.status_code, 200)
                        client.cookies.clear()
                        self.assertEqual(client.get("/api/accounts").status_code, 401)
            finally:
                invalidate_lock_cache()
                if prev is not None:
                    os.environ["MAJELIS_ALLOW_NO_LOCK"] = prev


if __name__ == "__main__":
    unittest.main()
