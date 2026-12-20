"""Tests for v8.9 clickable redirect links and per-room member role overrides."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main
from app.hub import build_prompt
from app.security import invalidate_lock_cache


class LinksAndRoomRolesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._prev_no_lock = os.environ.get("MAJELIS_ALLOW_NO_LOCK")
        os.environ["MAJELIS_ALLOW_NO_LOCK"] = "1"
        self._patches = [
            patch.object(db, "DB_FILE", Path(self._tmp.name) / "v89.db"),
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

    def _seed_account(self, name: str, desk_role: str = "Agen Muse", role_prompt: str = "Default prompt") -> str:
        with db.get_db() as conn:
            return db.upsert_account(
                conn,
                account_id=None,
                name=name,
                ciphertext=b"enc",
                hint="hatch_sess=***",
                desk_role=desk_role,
                role_prompt=role_prompt,
                status="online",
            )

    def test_per_room_role_overrides_are_isolated_and_injected_into_prompt(self):
        aid = self._seed_account("Mustein", desk_role="Researcher", role_prompt="Fokus riset global.")
        r1 = self.client.post("/api/rooms", json={"name": "Tim Konten", "kind": "group", "member_ids": [aid], "auto_mode": "discuss"}).json()["room"]["id"]
        r2 = self.client.post("/api/rooms", json={"name": "Tim Audit", "kind": "group", "member_ids": [aid], "auto_mode": "majelis"}).json()["room"]["id"]

        u1 = self.client.put(f"/api/rooms/{r1}", json={
            "member_ids": [aid],
            "member_roles": {aid: {"room_role": "Video Editor", "room_role_prompt": "Fokus hook 3 detik."}},
        })
        self.assertEqual(u1.status_code, 200, u1.text)
        m1 = u1.json()["room"]["members"][0]
        self.assertEqual(m1["desk_role"], "Video Editor")
        self.assertEqual(m1["default_desk_role"], "Researcher")
        self.assertEqual(m1["room_role"], "Video Editor")

        u2 = self.client.put(f"/api/rooms/{r2}", json={
            "member_ids": [aid],
            "member_roles": {aid: {"room_role": "Auditor", "room_role_prompt": "Cari celah & bukti."}},
        })
        self.assertEqual(u2.status_code, 200, u2.text)
        m2 = u2.json()["room"]["members"][0]
        self.assertEqual(m2["desk_role"], "Auditor")

        # Global account profile remains untouched!
        with db.get_db() as conn:
            acct = db.get_account(conn, aid)
            room1 = db.get_room(conn, r1)
            room2 = db.get_room(conn, r2)
        self.assertEqual(acct["desk_role"], "Researcher")
        self.assertEqual(acct["role_prompt"], "Fokus riset global.")

        p1 = build_prompt(room1, room1["members"][0], [], "Buat ide", mode="discuss", round_idx=1)
        p2 = build_prompt(room2, room2["members"][0], [], "Audit draf", mode="majelis", round_idx=1)
        self.assertIn("Video Editor", p1)
        self.assertIn("Fokus hook 3 detik.", p1)
        self.assertIn("Auditor", p2)
        self.assertIn("Cari celah & bukti.", p2)

        # Reordering preserves existing room_role overrides when member_roles omitted
        reord = self.client.put(f"/api/rooms/{r1}", json={"member_ids": [aid]})
        self.assertEqual(reord.json()["room"]["members"][0]["room_role"], "Video Editor")

        # Clearing override restores global profile default
        clr = self.client.put(f"/api/rooms/{r1}", json={"member_roles": {aid: {"room_role": "", "room_role_prompt": ""}}})
        self.assertEqual(clr.json()["room"]["members"][0]["desk_role"], "Researcher")
        self.assertEqual(clr.json()["room"]["members"][0]["room_role"], "")

    def test_markdown_js_autolinks_and_blocks_unsafe_schemes(self):
        md_path = Path(__file__).resolve().parent.parent / "app" / "static" / "markdown.js"
        src = md_path.read_text(encoding="utf-8")
        self.assertIn("safeExternalUrl", src)
        self.assertIn('target = "_blank"', src)
        self.assertIn('rel = "noopener noreferrer"', src)
        self.assertIn("https?:\\/\\/[^\\s<>]+", src)
        self.assertIn("www\\.[^\\s<>]+", src)
        self.assertIn('u.protocol !== "http:" && u.protocol !== "https:"', src)


if __name__ == "__main__":
    unittest.main()
