"""Regression tests for v6.6.0 Proxy & VPN Hardening (Paket A)."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import db, main
from app.hub import MuseHub
from app.proxy_utils import (
    Socks5AuthBridge,
    build_curl_proxies,
    build_ws_curl_options,
    find_ip_collisions,
    is_masked_proxy,
    mask_proxy_url,
    normalize_proxy_url,
    parse_playwright_proxy,
    region_to_browser_profile,
    sanitize_error_text,
)


class _DummyClient:
    def __init__(self, name: str) -> None:
        self.name = name
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class ProxyUtilsUnitTests(unittest.TestCase):
    def test_socks5_upgrades_to_socks5h_and_covers_wss(self):
        norm = normalize_proxy_url("socks5://alice:s3cr3t@1.2.3.4:1080")
        self.assertEqual(norm, "socks5h://alice:s3cr3t@1.2.3.4:1080")

        proxies = build_curl_proxies("socks5://alice:s3cr3t@1.2.3.4:1080")
        assert proxies is not None
        for scheme in ("http", "https", "ws", "wss", "all"):
            self.assertEqual(proxies[scheme], "socks5h://alice:s3cr3t@1.2.3.4:1080")

        ws_opts = build_ws_curl_options("http://user:pw@proxy.local:8080")
        self.assertIsNotNone(ws_opts)
        self.assertIn(1, ws_opts.values())
        from curl_cffi import CurlOpt

        socks_opts = build_ws_curl_options("socks5://127.0.0.1:1080")
        self.assertIsNotNone(socks_opts)
        self.assertIn(CurlOpt.TCP_KEEPALIVE, socks_opts)
        self.assertNotIn(CurlOpt.HTTPPROXYTUNNEL, socks_opts)

        with self.assertRaises(ValueError):
            normalize_proxy_url("ftp://bad.example:21")
        with self.assertRaises(ValueError):
            normalize_proxy_url("http://has space.example:8080")

    def test_masking_error_scrubbing_and_region_profiles(self):
        masked = mask_proxy_url("socks5h://alice:topsecret@us.vpn.test:1080")
        self.assertEqual(masked, "socks5h://***@us.vpn.test:1080")
        self.assertNotIn("topsecret", masked)
        self.assertTrue(is_masked_proxy(masked))
        self.assertFalse(is_masked_proxy("http://127.0.0.1:8080"))

        err = sanitize_error_text("connect failed via socks5h://alice:topsecret@us.vpn.test:1080 timeout")
        self.assertNotIn("topsecret", err)
        self.assertIn("socks5h://***@us.vpn.test:1080", err)

        self.assertEqual(region_to_browser_profile("SG"), ("Asia/Singapore", "en-SG"))
        self.assertEqual(region_to_browser_profile("DE"), ("Europe/Berlin", "de-DE"))

        cfg, needs_bridge = parse_playwright_proxy("socks5://alice:pw@1.2.3.4:1080")
        self.assertIsNone(cfg)
        self.assertTrue(needs_bridge)

        cfg2, needs_bridge2 = parse_playwright_proxy("http://alice:pw@1.2.3.4:8080")
        self.assertFalse(needs_bridge2)
        self.assertEqual(cfg2, {"server": "http://1.2.3.4:8080", "username": "alice", "password": "pw"})

    def test_same_ip_collision_detector(self):
        c = find_ip_collisions({"A": "1.1.1.1", "B": "1.1.1.1", "C": "1.1.1.1", "D": "2.2.2.2"}, cap=2)
        self.assertTrue(c["has_collision"])
        self.assertTrue(c["exceeds_cap"])
        self.assertIn("1.1.1.1", c["over_cap"])
        self.assertNotIn("2.2.2.2", c["shared"])

    def test_socks5_auth_bridge_rfc1928_rfc1929_loopback(self):
        async def _run():
            seen: dict[str, bytes] = {}

            async def fake_upstream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
                try:
                    # Method negotiation
                    hdr = await reader.readexactly(2)
                    methods = await reader.readexactly(hdr[1])
                    seen["methods"] = methods
                    writer.write(b"\x05\x02")
                    await writer.drain()
                    # RFC 1929 user/pass
                    ver = await reader.readexactly(1)
                    ulen = (await reader.readexactly(1))[0]
                    user = await reader.readexactly(ulen)
                    plen = (await reader.readexactly(1))[0]
                    pw = await reader.readexactly(plen)
                    seen["auth"] = ver + user + b":" + pw
                    writer.write(b"\x01\x00")
                    await writer.drain()
                    # Echo payload byte
                    payload = await reader.readexactly(4)
                    writer.write(payload[::-1])
                    await writer.drain()
                finally:
                    writer.close()

            up_srv = await asyncio.start_server(fake_upstream, "127.0.0.1", 0)
            up_port = up_srv.sockets[0].getsockname()[1]
            bridge = Socks5AuthBridge(f"socks5://boss:p4ss@{ '127.0.0.1' }:{up_port}")
            try:
                await bridge.start()
                cr, cw = await asyncio.open_connection("127.0.0.1", bridge.local_port)
                cw.write(b"\x05\x01\x00")
                await cw.drain()
                self.assertEqual(await cr.readexactly(2), b"\x05\x00")
                cw.write(b"PING")
                await cw.drain()
                self.assertEqual(await cr.readexactly(4), b"GNIP")
                cw.close()
            finally:
                await bridge.close()
                up_srv.close()
                await up_srv.wait_closed()
            self.assertEqual(seen["auth"], b"\x01boss:p4ss")

        asyncio.run(_run())


class ProxyHardeningApiTests(unittest.TestCase):
    def test_proxy_validation_encryption_drop_client_and_key_rotation(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "ph.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k.key", client_factory=lambda row, _s: _DummyClient(row["name"]))
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    # Invalid pool proxy rejected
                    bad = client.post("/api/proxies", json={"label": "Bad", "url": "file:///etc/passwd"})
                    self.assertEqual(bad.status_code, 422)

                    # Save account with SOCKS5 credentials -> stored encrypted & masked in API
                    r = client.post("/api/accounts", json={
                        "name": "Alpha",
                        "secret": "hatch_sess=abc123",
                        "proxy_url": "socks5://alice:topsecret@us1.example:1080",
                    })
                    self.assertEqual(r.status_code, 200, r.text)
                    aid = r.json()["id"]

                    listed = client.get("/api/accounts").json()["accounts"]
                    self.assertNotIn("topsecret", str(listed))
                    self.assertEqual(listed[0]["proxy_url"], "socks5h://***@us1.example:1080")

                    # Editing account without touching masked proxy preserves real encrypted proxy
                    r_edit = client.post("/api/accounts", json={
                        "id": aid,
                        "name": "Alpha",
                        "desk_role": "Lead",
                        "proxy_url": listed[0]["proxy_url"],
                    })
                    self.assertEqual(r_edit.status_code, 200)
                    with db.get_db() as conn:
                        acct = db.get_account(conn, aid)
                    self.assertEqual(hub.resolve_proxy(acct), "socks5h://alice:topsecret@us1.example:1080")

                    # Pool proxy add + test + assign drops cached client
                    pid = client.post("/api/proxies", json={
                        "label": "SG-1", "region": "SG", "url": "socks5://bob:sgpass@sg1.example:1080",
                    }).json()["id"]

                    dummy = _DummyClient("Alpha")
                    hub._clients[aid] = dummy

                    with (
                        patch("app.proxy_utils.probe_proxy_exit_ip", return_value={
                            "ok": True, "exit_ip": "198.51.100.9", "country": "SG",
                            "isp": "TestISP", "latency_ms": 42, "dns_mode": "remote (socks5h)",
                        }),
                        patch("app.proxy_utils.probe_muse_tls", return_value={
                            "ok": True, "status": 200, "latency_ms": 55, "error": "",
                        }),
                    ):
                        pt = client.post(f"/api/proxies/{pid}/test").json()
                        self.assertTrue(pt["ok"])
                        self.assertEqual(pt["exit_ip"], "198.51.100.9")

                    ass = client.post(f"/api/accounts/{aid}/assign-proxy", json={"proxy_id": pid})
                    self.assertEqual(ass.status_code, 200)
                    self.assertTrue(dummy.closed)
                    self.assertNotIn(aid, hub._clients)

                    # Rotate key atomically re-encrypts account secret, account proxy, AND pool proxy
                    rot = client.post("/api/security/rotate-key").json()
                    self.assertTrue(rot["ok"])
                    self.assertEqual(rot["accounts"], 1)
                    self.assertEqual(rot["proxies"], 1)

                    with db.get_db() as conn:
                        acct2 = db.get_account(conn, aid)
                        pool2 = db.get_proxy(conn, pid)
                    self.assertEqual(hub.resolve_proxy(acct2), "socks5h://bob:sgpass@sg1.example:1080")
                    self.assertEqual(
                        hub.secrets.decrypt(bytes(pool2["encrypted_url"]), f"proxy:{pid}".encode()),
                        "socks5h://bob:sgpass@sg1.example:1080",
                    )

                    # Upgraded account proxy-test reports Exit IP, dns_mode, wss_proxy_enforced, and collision
                    with patch("app.proxy_utils.probe_proxy_exit_ip", return_value={
                        "ok": True, "exit_ip": "198.51.100.9", "country": "SG",
                        "isp": "TestISP", "latency_ms": 55, "dns_mode": "remote (socks5h)",
                    }), patch("app.muse_client.fetch_session_info", return_value={"vm_id": "vm-999"}):
                        t = client.post(f"/api/accounts/{aid}/proxy-test").json()
                        self.assertTrue(t["ok"])
                        self.assertEqual(t["exit_ip"], "198.51.100.9")
                        self.assertTrue(t["wss_proxy_enforced"])
                        self.assertEqual(t["dns_mode"], "remote (socks5h)")

                    # Login start forwards proxy_url & region to LOGIN_MANAGER
                    with patch.object(main.LOGIN_MANAGER, "start", new=AsyncMock(return_value={
                        "session_id": "sid-1", "stage": "code", "ttl_seconds": 360,
                    })) as mock_start:
                        ls = client.post("/api/muse/login/start", json={
                            "email": "u@example.com",
                            "proxy_url": "socks5://bob:sgpass@sg1.example:1080",
                            "region": "SG",
                        })
                        self.assertEqual(ls.status_code, 200)
                        mock_start.assert_awaited_once_with(
                            "u@example.com",
                            proxy_url="socks5h://bob:sgpass@sg1.example:1080",
                            region="SG",
                        )


if __name__ == "__main__":
    unittest.main()
