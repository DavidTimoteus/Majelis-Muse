"""Tests for v8.7 unified role editor, AGENTS.md VM sync, and team presets."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import db, main
from app.routes_workspace import _ROLE_END, _ROLE_START, _merge_role_into_agents_md
from app.security import invalidate_lock_cache


class RolesAndPresetsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._prev_no_lock = os.environ.get("MAJELIS_ALLOW_NO_LOCK")
        os.environ["MAJELIS_ALLOW_NO_LOCK"] = "1"
        self._patches = [
            patch.object(db, "DB_FILE", Path(self._tmp.name) / "roles.db"),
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

    def _seed_account(self, name: str = "AgenA") -> str:
        with db.get_db() as conn:
            return db.upsert_account(
                conn,
                account_id=None,
                name=name,
                ciphertext=b"enc-cookie",
                hint="hatch_sess=***",
                desk_role="Agen Muse",
                role_prompt="Awal",
                linked_email="agena@example.com",
                status="online",
            )

    def test_room_presets_endpoint(self):
        r = self.client.get("/api/rooms/presets")
        self.assertEqual(r.status_code, 200, r.text)
        presets = r.json()["presets"]
        ids = {p["id"] for p in presets}
        self.assertEqual(ids, {"konten", "audit", "dev", "diskusi"})
        modes = {p["id"]: p["auto_mode"] for p in presets}
        self.assertEqual(modes["audit"], "majelis")
        self.assertEqual(modes["konten"], "relay")

    def test_update_role_preserves_secret_and_validates(self):
        aid = self._seed_account("Mustein")
        res = self.client.put(
            f"/api/accounts/{aid}/role",
            json={
                "desk_role": "Video Editor",
                "role_prompt": "Fokus retensi 3 detik pertama.",
                "org_role": "mandor",
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["desk_role"], "Video Editor")
        self.assertEqual(body["org_role"], "mandor")

        with db.get_db() as conn:
            acct = db.get_account(conn, aid)
        self.assertEqual(bytes(acct["encrypted_secret"]), b"enc-cookie")
        self.assertEqual(acct["linked_email"], "agena@example.com")
        self.assertEqual(acct["role_prompt"], "Fokus retensi 3 detik pertama.")

        bad = self.client.put(f"/api/accounts/{aid}/role", json={"desk_role": "X", "org_role": "ceo"})
        self.assertEqual(bad.status_code, 422)
        missing = self.client.put("/api/accounts/nope/role", json={"desk_role": "X"})
        self.assertEqual(missing.status_code, 404)

    def test_merge_role_into_agents_md_is_idempotent(self):
        base = "# Aturan Pemilik\nJangan hapus file.\n"
        acct1 = {"name": "Muse 1", "org_role": "karyawan", "desk_role": "Researcher", "role_prompt": "Cari sumber primer."}
        merged1 = _merge_role_into_agents_md(base, acct1)
        self.assertIn("# Aturan Pemilik", merged1)
        self.assertIn(_ROLE_START, merged1)
        self.assertIn(_ROLE_END, merged1)
        self.assertIn("Researcher", merged1)

        acct2 = {"name": "Muse 1", "org_role": "mandor", "desk_role": "AI Mandor", "role_prompt": "Pecah tugas tim."}
        merged2 = _merge_role_into_agents_md(merged1, acct2)
        self.assertEqual(merged2.count(_ROLE_START), 1)
        self.assertIn("# Aturan Pemilik", merged2)
        self.assertIn("AI Mandor", merged2)
        self.assertNotIn("Researcher", merged2)

    def test_sync_role_to_vm_route_and_apply_skill(self):
        aid = self._seed_account("Muse1")
        tpls = self.client.get("/api/skills/templates").json()["templates"]
        self.assertTrue(len(tpls) >= 6)
        chosen = tpls[0]
        ap = self.client.post(f"/api/accounts/{aid}/apply-skill/{chosen['id']}")
        self.assertEqual(ap.status_code, 200, ap.text)

        hub = main.HUB
        with (
            patch.object(hub, "read_vm_file", AsyncMock(return_value="# Header\nCatatan lama.\n")),
            patch.object(hub, "write_vm_file", AsyncMock(return_value={"ok": True})) as w_mock,
        ):
            sync = self.client.post(f"/api/accounts/{aid}/role/sync-vm")
            self.assertEqual(sync.status_code, 200, sync.text)
            self.assertEqual(sync.json()["path"], "AGENTS.md")
            w_mock.assert_awaited_once()
            written = w_mock.await_args.args[2]
            self.assertIn("# Header", written)
            self.assertIn(chosen["desk_role"], written)

    def test_static_roles_asset_and_sw_cache(self):
        import re
        static_dir = Path(__file__).resolve().parent.parent / "app" / "static"
        self.assertTrue((static_dir / "roles.js").is_file())
        sw = (static_dir / "sw.js").read_text(encoding="utf-8")
        self.assertIn('"/static/roles.js"', sw)
        m = re.search(r"majelis-shell-v(\d+)", sw)
        self.assertIsNotNone(m)
        self.assertGreaterEqual(int(m.group(1)), 36)


if __name__ == "__main__":
    unittest.main()
