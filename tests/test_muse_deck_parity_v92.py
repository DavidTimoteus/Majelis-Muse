"""Tests for v9.2 Muse-Deck parity upgrades: leak test, VLESS/VMess, Sleep On/Off, magic-bytes downloads, DB restore, and update checker."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import attachments, db, db_maintenance, main, proxy_utils, wireguard_bridge
from app.security import invalidate_lock_cache


class MuseDeckParityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._db_file = Path(self._tmp.name) / "v92.db"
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

    def test_vless_and_vmess_uri_parsing_and_singbox_config(self):
        vless = wireguard_bridge.parse_vless_uri(
            "vless://11111111-2222-3333-4444-555555555555@sg.example.com:443"
            "?encryption=none&security=tls&sni=sg.example.com&type=ws&path=%2Fws&host=cdn.example.com#SG-Node"
        )
        self.assertEqual(vless["kind"], "vless")
        self.assertEqual(vless["server"], "sg.example.com")
        self.assertEqual(vless["transport"]["type"], "ws")
        self.assertEqual(vless["tls"]["server_name"], "sg.example.com")

        vmess_payload = base64.b64encode(json.dumps({
            "add": "jp.example.com", "port": "443", "id": "aaaa-bbbb", "aid": "0",
            "net": "ws", "tls": "tls", "sni": "jp.example.com", "path": "/v", "ps": "JP-VMess",
        }).encode()).decode()
        vmess = wireguard_bridge.parse_vmess_uri(f"vmess://{vmess_payload}")
        self.assertEqual(vmess["kind"], "vmess")
        self.assertEqual(vmess["label"], "JP-VMess")

        cfg = wireguard_bridge.build_singbox_config([
            {**vless, "id": "v1", "local_port": 10810},
            {**vmess, "id": "m1", "local_port": 10811},
        ])
        self.assertIn({"action": "reject"}, cfg["route"]["rules"])
        self.assertEqual(cfg["endpoints"], [])
        types = {o["type"] for o in cfg["outbounds"]}
        self.assertEqual(types, {"vless", "vmess"})

    def test_leak_test_detects_safe_vs_leaking_vs_blocked(self):
        with (
            patch.object(proxy_utils, "probe_proxy_exit_ip", side_effect=[
                {"exit_ip": "114.1.2.3", "country": "ID"},
                {"exit_ip": "101.36.104.46", "country": "JP", "latency_ms": 620},
            ]),
            patch.object(proxy_utils, "probe_muse_tls", return_value={"ok": True, "latency_ms": 640}),
        ):
            r = proxy_utils.run_leak_test("socks5://101.36.104.46:10808")
        self.assertTrue(r["ok"])
        self.assertFalse(r["leaking"])
        self.assertTrue(r["fail_closed"])

        with (
            patch.object(proxy_utils, "probe_proxy_exit_ip", side_effect=[
                {"exit_ip": "114.1.2.3", "country": "ID"},
                {"exit_ip": "114.1.2.3", "country": "ID"},
            ]),
            patch.object(proxy_utils, "probe_muse_tls", return_value={"ok": True, "latency_ms": 100}),
        ):
            leak = proxy_utils.run_leak_test("http://1.2.3.4:8080")
        self.assertFalse(leak["ok"])
        self.assertTrue(leak["leaking"])

        with (
            patch.object(proxy_utils, "probe_proxy_exit_ip", side_effect=[
                {"exit_ip": "114.1.2.3", "country": "ID"},
                {"exit_ip": ""},
            ]),
            patch.object(proxy_utils, "probe_muse_tls", return_value={"ok": False, "error": "timeout"}),
        ):
            blk = proxy_utils.run_leak_test("http://dead:8080")
        self.assertFalse(blk["ok"])
        self.assertTrue(blk["leaking"])
        self.assertIn("fail-closed", blk["verdict"].lower())

    def test_account_sleep_toggle_drops_tunnel_and_keeps_cookie(self):
        with db.get_db() as conn:
            aid = db.upsert_account(conn, account_id=None, name="Sleepy", ciphertext=b"keep-me", hint="h", status="online")
        with (
            patch.object(main.HUB, "drop_client", AsyncMock()) as drop_mock,
            patch.object(main.HUB, "invalidate_session_cache") as inv_mock,
        ):
            off = self.client.post(f"/api/accounts/{aid}/enabled", json={"enabled": False})
            self.assertEqual(off.status_code, 200, off.text)
            self.assertFalse(off.json()["enabled"])
            drop_mock.assert_awaited_once_with(aid)
            inv_mock.assert_called_once_with(aid)

        with db.get_db() as conn:
            acct = db.get_account(conn, aid)
        self.assertEqual(acct["enabled"], 0)
        self.assertEqual(bytes(acct["encrypted_secret"]), b"keep-me")

        on = self.client.post(f"/api/accounts/{aid}/enabled", json={"enabled": True})
        self.assertTrue(on.json()["enabled"])

    def test_media_magic_bytes_and_no_overwrite(self):
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 16
        mp4 = b"\x00\x00\x00\x18ftypmp42" + b"0" * 16
        self.assertEqual(attachments.safe_filename("download.bin", png), "download.png")
        self.assertEqual(attachments.safe_filename("clip", mp4), "clip.mp4")

        d = Path(self._tmp.name) / "dl"
        d.mkdir()
        p1 = attachments.unique_target_path(d, "video.mp4")
        p1.write_bytes(mp4)
        p2 = attachments.unique_target_path(d, "video.mp4")
        self.assertEqual(p1.name, "video.mp4")
        self.assertEqual(p2.name, "video (2).mp4")

    def test_restore_online_backup_and_path_traversal_guard(self):
        with db.get_db() as conn:
            db.upsert_account(conn, account_id=None, name="Original", ciphertext=b"x", hint="h")
        bk = db_maintenance.create_online_backup(self._db_file, label="snap")

        with db.get_db() as conn:
            db.upsert_account(conn, account_id=None, name="AddedLater", ciphertext=b"y", hint="h")

        bad = self.client.post("/api/admin/db/restore", json={"file": "../secret.key"})
        self.assertEqual(bad.status_code, 422)

        res = self.client.post("/api/admin/db/restore", json={"file": bk["file"]})
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["integrity"], "ok")
        self.assertTrue(res.json()["safety_backup"].startswith("musehub-"))

        with db.get_db() as conn:
            names = [a["name"] for a in db.list_accounts(conn)]
        self.assertEqual(names, ["Original"])


if __name__ == "__main__":
    unittest.main()
