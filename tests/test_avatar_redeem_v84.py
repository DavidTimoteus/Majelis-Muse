"""Tests for v8.4 interactive MP4 animated avatars & invite code redemption."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")

from fastapi.testclient import TestClient

from app import db, main
from app.avatar_utils import find_avatar_video_file, save_avatar_video_bytes
from app.hub import MuseHub
from app.muse_client import parse_referral_payload, redeem_invite_code


class _FakeBundleClient:
    async def fetch_native_avatar_bundle(self):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
        mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        return png, "av.png", {"idle": mp4, "working": mp4}


class AvatarAndRedeemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.td = Path(self.tmp.name)
        self.db_patch = patch.object(db, "DB_FILE", self.td / "v84.db")
        self.db_patch.start()
        db.init_db()
        self.hub = MuseHub(
            self.td / "k.key",
            client_factory=lambda _row, _sec: _FakeBundleClient(),
        )
        with db.get_db() as conn:
            self.a1 = db.upsert_account(
                conn, account_id="m1", name="MuseOne", ciphertext=self.hub.secrets.encrypt("hatch_sess=1", b"acct:m1")
            )

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    def test_avatar_video_save_and_find(self):
        mp4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        url = save_avatar_video_bytes(self.td / "avatars", "m1", "idle", mp4)
        self.assertTrue(url.startswith("/api/accounts/m1/avatar-video/idle?v="))
        found = find_avatar_video_file(self.td / "avatars", "m1", "idle")
        self.assertIsNotNone(found)
        with self.assertRaises(ValueError):
            save_avatar_video_bytes(self.td / "avatars", "m1", "evil", mp4)
        with self.assertRaises(ValueError):
            save_avatar_video_bytes(self.td / "avatars", "m1", "idle", b"not-a-video")

    def test_parse_referral_extracts_redeem_flag(self):
        parsed = parse_referral_payload({
            "code": "WGYS4J",
            "uses_remaining": 3,
            "has_redeemed_invite_code": False,
            "subtitle": "Get 1 billion Muse tokens",
        })
        self.assertEqual(parsed["code"], "WGYS4J")
        self.assertIs(parsed["has_redeemed_invite_code"], False)

    def test_sync_avatar_bundle_and_redeem_endpoints(self):
        with (
            patch.object(main, "HUB", self.hub),
            patch.object(main.KEEPALIVE, "start", lambda: None),
            patch.object(main.SCHEDULER, "start", lambda: None),
            patch("app.muse_client.redeem_invite_code", return_value={
                "ok": True, "code": "WGYS4J", "redemption_status": "redeemed",
                "already_redeemed": False, "message": "Berhasil!",
            }),
        ):
            with TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"}) as client:
                sy = client.post(f"/api/accounts/{self.a1}/avatar/sync-muse")
                self.assertEqual(sy.status_code, 200, sy.text)
                self.assertIn("idle", sy.json()["avatar_videos"])
                self.assertIn("working", sy.json()["avatar_videos"])

                vid = client.get(f"/api/accounts/{self.a1}/avatar-video/idle")
                self.assertEqual(vid.status_code, 200)
                self.assertEqual(vid.headers.get("content-type"), "video/mp4")

                rd = client.post(f"/api/accounts/{self.a1}/referral/redeem", json={"code": "WGYS4J"})
                self.assertEqual(rd.status_code, 200, rd.text)
                self.assertTrue(rd.json()["ok"])

                acct = client.get("/api/accounts").json()["accounts"][0]
                self.assertEqual(acct["has_redeemed_invite"], 1)
                self.assertIn("idle", acct["avatar_videos"])

    def test_redeem_invite_code_validates_format(self):
        with self.assertRaises(ValueError):
            redeem_invite_code("hatch_sess=1", "x")


if __name__ == "__main__":
    unittest.main()
