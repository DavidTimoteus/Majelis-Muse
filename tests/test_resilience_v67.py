"""Regression tests for v6.7.0 Resilience, Video, Region-Lock & WireGuard sing-box Bridge."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import MAX_GENERATED_MEDIA_BYTES, AttachmentError, AttachmentStore
from app.hub import MuseHub
from app.keepalive import SessionKeepalive
from app.muse_client import ReplyResult
from app.muse_cookies import merge_cookie_updates
from app.proxy_utils import (
    accept_language_for_region,
    classify_ip_risk,
    detect_quota_or_video_limit,
    detect_region_lock_text,
    is_video_intent,
)
from app.routes_workspace import bind_wg_bridge
from app.wireguard_bridge import WireGuardBridgeManager, build_singbox_config, parse_wireguard_conf

SAMPLE_WG_CONF = """
[Interface]
PrivateKey = c2VjcmV0X3ByaXZhdGVfa2V5X2V4YW1wbGVfMTIzNDU2Nzg=
Address = 10.2.0.2/32
MTU = 1280

[Peer]
PublicKey = cHVibGljX2tleV9leGFtcGxlXzEyMzQ1Njc4OTAxMjM0NTY=
Endpoint = us-ny.vpn.example:51820
AllowedIPs = 0.0.0.0/0
Reserved = 12,34,56
"""


class _FailoverClient:
    def __init__(self, name: str, *, hit_limit: bool = False, video_bytes: bytes = b"") -> None:
        self.name = name
        self.hit_limit = hit_limit
        self.video_bytes = video_bytes

    async def reply(self, prompt: str, **_kw) -> ReplyResult:
        if self.hit_limit:
            return ReplyResult(ok=False, error="HTTP 429: Usage limit reached for video generation")
        return ReplyResult(ok=True, text=f"Video selesai dibuat oleh {self.name}!", session_id="s-ok", baseline_seq=5)

    async def fetch_recent_media(self, sid: str = "", **_kw) -> list[tuple[bytes, str]]:
        return [(self.video_bytes, "rendered-clip.mp4")] if self.video_bytes else []

    async def close(self) -> None:
        pass


class ResilienceUnitTests(unittest.TestCase):
    def test_wireguard_conf_parser_and_fail_closed_singbox_config(self):
        parsed = parse_wireguard_conf(SAMPLE_WG_CONF)
        self.assertEqual(parsed["server"], "us-ny.vpn.example")
        self.assertEqual(parsed["server_port"], 51820)
        self.assertEqual(parsed["local_address"], ["10.2.0.2/32"])
        self.assertEqual(parsed["reserved"], [12, 34, 56])

        cfg = build_singbox_config([{**parsed, "id": "wg-1", "local_port": 10810}])
        self.assertEqual(cfg["inbounds"][0]["listen"], "127.0.0.1")
        self.assertEqual(cfg["inbounds"][0]["listen_port"], 10810)
        self.assertEqual(cfg["endpoints"][0]["type"], "wireguard")
        self.assertEqual(cfg["endpoints"][0]["peers"][0]["reserved"], [12, 34, 56])
        self.assertIn({"action": "reject"}, cfg["route"]["rules"])  # fail-closed!
        self.assertEqual(cfg["outbounds"], [])

        with self.assertRaises(ValueError):
            parse_wireguard_conf("[Interface]\nAddress = 10.0.0.2/32")

    def test_singbox_binary_validates_wireguard_and_mixed_config(self):
        import subprocess
        from app.wireguard_bridge import find_singbox_binary, parse_vless_uri

        binary = find_singbox_binary(Path(__file__).parent.parent)
        if not binary:
            self.skipTest("sing-box binary not installed")
        parsed = parse_wireguard_conf(SAMPLE_WG_CONF)
        vless = parse_vless_uri(
            "vless://11111111-2222-3333-4444-555555555555@sg.example.com:443"
            "?encryption=none&security=tls&sni=sg.example.com&type=ws&path=%2Fws#SG"
        )
        for label, tunnels in (
            ("wg", [{**parsed, "id": "wg-1", "local_port": 10810}]),
            ("mixed", [{**parsed, "id": "wg-1", "local_port": 10810}, {**vless, "id": "v-1", "local_port": 10811}]),
        ):
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
                json.dump(build_singbox_config(tunnels), tf)
                cfg_path = Path(tf.name)
            try:
                chk = subprocess.run([str(binary), "check", "-c", str(cfg_path)], capture_output=True, text=True)
                self.assertEqual(chk.returncode, 0, f"{label}: {chk.stdout} {chk.stderr}")
            finally:
                cfg_path.unlink(missing_ok=True)

    def test_cookie_merge_region_ip_risk_and_video_detectors(self):
        merged, changed = merge_cookie_updates(
            "hatch_sess=old1; hatch_vml=oldvml",
            ["hatch_vml=freshvml; Path=/; HttpOnly", "deleted=; Max-Age=0"],
        )
        self.assertTrue(changed)
        self.assertIn("hatch_vml=freshvml", merged)
        self.assertIn("hatch_sess=old1", merged)
        self.assertNotIn("deleted=", merged)

        dc = classify_ip_risk("DigitalOcean LLC", "US")
        self.assertTrue(dc["is_datacenter"])
        self.assertTrue(dc["rollout_supported"])
        self.assertIn("datacenter", dc["region_advice"].lower())

        non_us = classify_ip_risk("Telkom Indonesia", "ID")
        self.assertFalse(non_us["rollout_supported"])
        self.assertEqual(accept_language_for_region("US"), "en-US,en;q=0.9")

        self.assertIsNotNone(detect_region_lock_text("Sorry, Meta Muse is not available in your country."))
        self.assertIsNone(detect_region_lock_text("Everything is ok"))
        self.assertTrue(detect_quota_or_video_limit("Usage limit reached on video generation"))
        self.assertTrue(is_video_intent("tolong buatkan video animasi 10 detik"))
        self.assertFalse(is_video_intent("rangkum artikel ini dalam 3 poin"))

    def test_generated_media_size_limit_exceeds_user_upload_cap(self):
        with tempfile.TemporaryDirectory() as td:
            store = AttachmentStore(Path(td), max_bytes=1024)
            big_mp4 = b"\x00" * 2048
            with self.assertRaises(AttachmentError):
                store.save("user-upload.mp4", big_mp4)
            saved = store.save("vm-output.mp4", big_mp4, max_bytes=MAX_GENERATED_MEDIA_BYTES)
            self.assertEqual(saved["size_bytes"], 2048)


class ResilienceApiAndFailoverTests(unittest.TestCase):
    def test_wireguard_import_rotate_and_delete(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            with patch.object(db, "DB_FILE", td_path / "wg.db"):
                db.init_db()
                hub = MuseHub(td_path / "k.key", attachment_store=AttachmentStore(td_path / "uploads"))
                wg_mgr = WireGuardBridgeManager(td_path, td_path / "data")
                bind_wg_bridge(lambda: wg_mgr)

                with patch.object(main, "HUB", hub), patch.object(main, "WG_BRIDGE", wg_mgr), \
                     TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    r = client.post("/api/wireguard/import", json={
                        "label": "Proton-US-1", "region": "US", "conf": SAMPLE_WG_CONF,
                    })
                    self.assertEqual(r.status_code, 200, r.text)
                    body = r.json()
                    self.assertEqual(body["local_port"], 10810)
                    self.assertEqual(body["socks_url"], "socks5h://127.0.0.1:10810")
                    sb = json.loads((td_path / "data" / "singbox.json").read_text(encoding="utf-8"))
                    self.assertIn({"action": "reject"}, sb["route"]["rules"])
                    self.assertEqual(sb["endpoints"][0]["type"], "wireguard")

                    listed = client.get("/api/wireguard").json()
                    self.assertEqual(len(listed["tunnels"]), 1)
                    self.assertNotIn("c2VjcmV0", str(listed))

                    rot = client.post("/api/security/rotate-key").json()
                    self.assertTrue(rot["ok"])
                    d = client.delete(f"/api/wireguard/{body['id']}")
                    self.assertEqual(d.status_code, 200)
                    self.assertEqual(len(client.get("/api/wireguard").json()["tunnels"]), 0)

    def test_keepalive_uses_decrypted_proxy_and_refreshes_cookie(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            with patch.object(db, "DB_FILE", td_path / "ka.db"):
                db.init_db()
                hub = MuseHub(td_path / "k.key", attachment_store=AttachmentStore(td_path / "uploads"))
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    aid = client.post("/api/accounts", json={
                        "name": "AgentOne",
                        "secret": "hatch_sess=s1; hatch_vml=v1",
                        "proxy_url": "socks5://u:p@127.0.0.1:10810",
                    }).json()["id"]

                seen_proxy: list[str] = []

                def fake_session(cookies: str, *, proxy_url: str = "", on_cookie_refresh=None, **_kw):
                    seen_proxy.append(proxy_url)
                    if on_cookie_refresh:
                        on_cookie_refresh("hatch_sess=s1; hatch_vml=v2_refreshed")
                    return {"vm_id": "vm-777"}

                ka = SessionKeepalive(hub)
                with patch("app.keepalive.fetch_session_info", side_effect=fake_session), \
                     patch.object(hub, "sync_usage", return_value=None):
                    self.assertEqual(asyncio.run(ka.ping_all_once()), 1)
                self.assertEqual(seen_proxy, ["socks5h://u:p@127.0.0.1:10810"])
                with db.get_db() as conn:
                    acct = db.get_account(conn, aid)
                refreshed = hub.secrets.decrypt(bytes(acct["encrypted_secret"]), f"acct:{aid}".encode())
                self.assertIn("hatch_vml=v2_refreshed", refreshed)

    def test_smart_quota_failover_and_pull_media_endpoint(self):
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            with patch.object(db, "DB_FILE", td_path / "fo.db"):
                db.init_db()
                store = AttachmentStore(td_path / "uploads")
                clients = {
                    "LimitAgent": _FailoverClient("LimitAgent", hit_limit=True),
                    "FreshAgent": _FailoverClient("FreshAgent", hit_limit=False, video_bytes=b"FAKE_MP4_DATA"),
                }
                hub = MuseHub(td_path / "k.key", attachment_store=store, client_factory=lambda row, _s: clients[row["name"]])
                with db.get_db() as conn:
                    a1 = db.upsert_account(conn, account_id="a1", name="LimitAgent",
                                           ciphertext=hub.secrets.encrypt("hatch_sess=1", b"acct:a1"))
                    a2 = db.upsert_account(conn, account_id="a2", name="FreshAgent",
                                           ciphertext=hub.secrets.encrypt("hatch_sess=2", b"acct:a2"))
                    room_id = db.create_room(conn, "Studio Video", "group", [a1], auto_mode="all")

                async def _run_turn():
                    await hub._run_turn(room_id, "buatkan video pendek produk", [], gen=0)

                asyncio.run(_run_turn())
                with db.get_db() as conn:
                    msgs = db.list_messages(conn, room_id)
                self.assertEqual(len(msgs), 1)
                self.assertIn("Auto-Failover Kuota → FreshAgent", msgs[0]["content"])
                self.assertEqual(msgs[0]["status"], "done")

                # Pull delayed video via POST /api/rooms/{room_id}/messages/{msg_id}/pull-media
                with db.get_db() as conn:
                    conn.execute("UPDATE messages SET sender_id=? WHERE id=?", (a2, msgs[0]["id"]))
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    pr = client.post(f"/api/rooms/{room_id}/messages/{msgs[0]['id']}/pull-media")
                    self.assertEqual(pr.status_code, 200, pr.text)
                    self.assertEqual(pr.json()["count"], 1)
                    self.assertEqual(pr.json()["attachments"][0]["filename"], "rendered-clip.mp4")


if __name__ == "__main__":
    unittest.main()
