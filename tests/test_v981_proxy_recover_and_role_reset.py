"""Tests for v9.8.1: fast proxy connect timeout, live-verified auto-recover proxy,
and resetting agent/room roles back to Default ('Agen Muse').
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import db, main, routes_workspace, security
from app.hub import MuseHub
from app.muse_client import ReplyResult
from app.proxy_utils import build_ws_curl_options, is_proxy_connect_error
from app.routes_workspace import _merge_role_into_agents_md, _strip_role_from_agents_md


class _ProxyRetryClient:
    def __init__(self, fail_once_proxy: str, calls: list[str]):
        self._fail_once_proxy = fail_once_proxy
        self._calls = calls
        self.proxy_url = ""

    async def reply(self, prompt: str, **_kw) -> ReplyResult:
        self._calls.append(self.proxy_url)
        if self.proxy_url == self._fail_once_proxy:
            return ReplyResult(
                ok=False,
                error="Failed to perform, curl: (28) Failed to connect to muse.ai:443 over proxy 101.36.104.46 after 8000 ms",
            )
        return ReplyResult(ok=True, text="Balasan lancar lewat proxy standby!", session_id="s-ok", baseline_seq=1)

    async def close(self) -> None:
        return None


class TestV981ProxyRecoverAndRoleReset(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_file = self.root / "v981.db"
        self.key_file = self.root / "secret.key"
        self.key_file.write_bytes(os.urandom(32))
        self.p_db = patch.object(db, "DB_FILE", self.db_file)
        self.p_db.start()
        db.init_db()
        with db.get_db() as conn:
            db.kv_set(conn, security.LOCK_DISABLED_KV_KEY, "1")
        security.invalidate_lock_cache()

    def tearDown(self) -> None:
        security.invalidate_lock_cache()
        self.p_db.stop()
        self.tmp.cleanup()

    def test_proxy_connect_error_and_curl_connecttimeout(self) -> None:
        self.assertTrue(
            is_proxy_connect_error("Failed to perform, curl: (28) Failed to connect to muse.ai:443 over proxy 1.2.3.4")
        )
        self.assertTrue(is_proxy_connect_error("curl: (97) cannot complete SOCKS5 connection to muse.ai"))
        self.assertFalse(is_proxy_connect_error("401 Unauthorized cookie expired"))

        from curl_cffi import CurlOpt

        opts_direct = build_ws_curl_options("")
        opts_socks = build_ws_curl_options("socks5h://1.2.3.4:1080")
        self.assertIsNotNone(opts_direct)
        self.assertIsNotNone(opts_socks)
        self.assertNotIn(CurlOpt.CONNECTTIMEOUT, opts_direct)
        self.assertEqual(opts_socks[CurlOpt.CONNECTTIMEOUT], 8)

    async def test_live_failover_skips_dead_and_recovers_in_turn(self) -> None:
        calls: list[str] = []

        def factory(row: dict, _sec: str):
            c = _ProxyRetryClient("socks5h://10.0.0.1:1080", calls)
            c.proxy_url = hub.resolve_proxy(row)
            return c

        hub = MuseHub(self.key_file, client_factory=factory)
        with db.get_db() as conn:
            aid = db.upsert_account(
                conn,
                account_id="m1",
                name="Mustein",
                ciphertext=hub.secrets.encrypt("hatch_sess=1", b"acct:m1"),
                enabled=1,
            )
            rid = db.create_room(conn, "Mustein", "direct", [aid])
            for pid, lbl, reg, url in (
                ("p-old", "JP-Old", "JP", "socks5h://10.0.0.1:1080"),
                ("p-dead", "JP-Dead", "JP", "socks5h://10.0.0.2:1080"),
                ("p-live", "HK-Live", "HK", "socks5h://10.0.0.3:1080"),
            ):
                db.add_proxy(conn, pid, lbl, reg, hub.secrets.encrypt(url, f"proxy:{pid}".encode()))
                db.set_proxy_health(conn, pid, ip=url.split("//")[1].split(":")[0], country=reg, latency_ms=500, status="ok")
            db.assign_proxy(
                conn, "p-old", aid, "socks5h://10.0.0.1:1080",
                encrypted_proxy=hub.secrets.encrypt("socks5h://10.0.0.1:1080", f"acct-proxy:{aid}".encode()),
            )

        def fake_probe(url: str, timeout: float = 6.0):
            if "10.0.0.2" in url:
                return {"ok": False, "latency_ms": 6000, "error": "curl: (28) timeout"}
            return {"ok": True, "latency_ms": 480, "error": ""}

        with patch("app.hub.probe_muse_tls", side_effect=fake_probe):
            await hub._run_turn_locked(rid, "Tes koneksi proxy", None, None)

        self.assertEqual(calls, ["socks5h://10.0.0.1:1080", "socks5h://10.0.0.3:1080"])
        with db.get_db() as conn:
            acct = db.get_account(conn, aid)
            msgs = db.list_messages(conn, rid)
            proxies = {p["id"]: p for p in db.list_proxies(conn)}
        self.assertEqual(proxies["p-old"]["last_status"], "error")
        self.assertEqual(proxies["p-dead"]["last_status"], "error")
        self.assertEqual(proxies["p-live"]["last_status"], "ok")
        self.assertEqual(proxies["p-live"]["assigned_account_id"], aid)
        self.assertTrue(hub.resolve_proxy(acct).endswith("10.0.0.3:1080"))
        self.assertEqual(msgs[-1]["status"], "done")
        self.assertIn("proxy standby", msgs[-1]["content"])
        await hub.aclose()

    def test_role_reset_endpoint_clears_overrides_and_agents_md_block(self) -> None:
        base = "# Aturan Pemilik\nSelalu teliti.\n"
        merged = _merge_role_into_agents_md(base, {"name": "Mustein", "org_role": "mandor", "desk_role": "Video Editor", "role_prompt": "Hook cepat."})
        stripped = _strip_role_from_agents_md(merged)
        self.assertIn("# Aturan Pemilik", stripped)
        self.assertNotIn("MAJELIS-ROLE-START", stripped)
        self.assertNotIn("Video Editor", stripped)

        hub = MuseHub(self.key_file)
        with db.get_db() as conn:
            aid = db.upsert_account(
                conn, account_id="r1", name="Mustein",
                ciphertext=hub.secrets.encrypt("hatch_sess=1", b"acct:r1"), enabled=1,
            )
            db.update_account_role(conn, aid, desk_role="Video Editor", role_prompt="Fokus hook.", org_role="mandor")
            rid = db.create_room(conn, "Grup", "group", [aid])
            db.update_room(conn, rid, member_roles={aid: {"room_role": "Lead QC", "room_role_prompt": "Cek tajam."}})

        with (
            patch.object(routes_workspace, "_hub_getter", lambda: hub),
            patch.object(main, "HUB", hub),
            patch.object(hub, "read_vm_file", AsyncMock(return_value=merged)),
            patch.object(hub, "write_vm_file", AsyncMock(return_value={"ok": True})) as w_mock,
            TestClient(main.app, base_url="http://127.0.0.1:8765") as client,
        ):
            res = client.post(
                f"/api/accounts/{aid}/role/reset",
                json={"clear_room_overrides": True, "reset_org_role": True, "sync_vm": True},
            )
            self.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            self.assertEqual(body["desk_role"], "Agen Muse")
            self.assertEqual(body["role_prompt"], "")
            self.assertEqual(body["org_role"], "karyawan")
            self.assertTrue(body["vm_cleaned"])
            w_mock.assert_awaited_once()
            self.assertNotIn("MAJELIS-ROLE-START", w_mock.await_args.args[2])

        with db.get_db() as conn:
            room = db.get_room(conn, rid)
        self.assertEqual(room["members"][0]["room_role"], "")
        self.assertEqual(room["members"][0]["room_role_prompt"], "")

    def test_frontend_zero_innerhtml_and_sw_v49(self) -> None:
        static = Path(__file__).parent.parent / "app" / "static"
        sw = (static / "sw.js").read_text(encoding="utf-8")
        self.assertIn("majelis-shell-v50", sw)
        for fname in ("roles.js", "rooms_ui.js"):
            src = (static / fname).read_text(encoding="utf-8")
            self.assertNotIn("inner" + "HTML", src)


if __name__ == "__main__":
    unittest.main()
