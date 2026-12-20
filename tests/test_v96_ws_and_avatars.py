"""Unit tests for v9.6.0: self-healing WS reconnect (curl 56/43), TCP keepalive,
auto-sync default Muse avatars, /avatar/videos fallback, and sync-avatars endpoint."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import db, main
from app.hub import MuseHub
from app.muse_client import IDLE_CLOSE_SECONDS, MuseAccountClient, MuseError, ROUTES, _is_ws_transport_error
from app.proxy_utils import build_ws_curl_options


class _FlakyGateway:
    def __init__(self, fail_first: bool, err_msg: str) -> None:
        self.fail_first = fail_first
        self.err_msg = err_msg
        self._dead = False
        self.closed = False
        self.calls = 0

    def call_json(self, method: str, **kwargs):
        self.calls += 1
        if self.fail_first:
            self._dead = True
            raise MuseError(self.err_msg)
        if method == "sessions.list":
            return {"sessions": [{"session_id": "main-1", "is_primary": True, "title": "Main"}]}
        if method == "fs.read":
            import base64
            return {"data_base64": base64.b64encode(b"# Soul OK").decode("ascii"), "eof": True, "len": 9}
        if method == "tasks.list":
            return {"tasks": [{"job_id": "j1"}]}
        if method == "egress.permissions":
            return {"hitl_mode": "balanced"}
        if method == "egress.approvals":
            return {"pending_approvals": []}
        return {"ok": True}

    def close(self) -> None:
        self._dead = True
        self.closed = True


class TestV96WsAndAvatars(unittest.TestCase):
    def test_ws_transport_error_classifier_and_keepalive(self) -> None:
        self.assertTrue(_is_ws_transport_error(RuntimeError("Failed to WS_RECV, curl: (56) Connection closed abruptly.")))
        self.assertTrue(_is_ws_transport_error(RuntimeError("Failed to WS_SEND, curl: (43) Connection closed abruptly.")))
        self.assertTrue(_is_ws_transport_error(RuntimeError("EOF while reading frame")))
        self.assertTrue(_is_ws_transport_error(RuntimeError("Muse stream reset: broken pipe")))
        self.assertFalse(_is_ws_transport_error(MuseError("Muse VM HTTP 404: not found")))
        self.assertFalse(_is_ws_transport_error(MuseError("Muse VM HTTP 405: method not allowed")))
        self.assertLessEqual(IDLE_CLOSE_SECONDS, 120.0)
        self.assertEqual(ROUTES["avatar.videos"]["path"], "/avatar/videos")
        # TCP keepalive options must be populated even without a proxy
        opts_direct = build_ws_curl_options("")
        opts_http = build_ws_curl_options("http://1.2.3.4:8080")
        self.assertIsNotNone(opts_direct)
        self.assertIsNotNone(opts_http)
        self.assertGreaterEqual(len(opts_http), len(opts_direct))

    def test_client_self_heals_ws_recv_56_and_ws_send_43(self) -> None:
        for err_msg in (
            "Failed to WS_RECV, curl: (56) Connection closed abruptly.",
            "Failed to WS_SEND, curl: (43) Connection closed abruptly.",
        ):
            client = MuseAccountClient("hatch_sess=TEST123456", vm_id="vm-test")
            gw1 = _FlakyGateway(fail_first=True, err_msg=err_msg)
            gw2 = _FlakyGateway(fail_first=False, err_msg="")
            seq = [gw1, gw2]

            async def fake_gw_live():
                async with client._gw_lock:
                    if client._gw is not None and getattr(client._gw, "_dead", False):
                        client._drop_gw()
                    if client._gw is None:
                        client._gw = seq.pop(0)
                    return client._gw

            with (
                mock.patch.object(client, "_gw_live", side_effect=fake_gw_live),
                mock.patch.object(client, "wake", new=mock.AsyncMock(return_value=(True, "awake"))),
            ):
                sessions = asyncio.run(client.list_sessions())
                self.assertEqual(len(sessions), 1)
                self.assertTrue(gw1.closed)
                # Subsequent calls reuse the healthy gw2 cleanly
                self.assertEqual(asyncio.run(client.read_vm_file("SOUL.md")), "# Soul OK")
                self.assertEqual(asyncio.run(client.list_vm_tasks())["tasks"]["tasks"][0]["job_id"], "j1")
                self.assertEqual(asyncio.run(client.get_permissions_panel())["permissions"]["hitl_mode"], "balanced")

    def test_sync_all_avatars_endpoint_and_auto_schedule(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            hub = MuseHub(td_path / "k.key")
            with (
                mock.patch.object(db, "DB_FILE", td_path / "av.db"),
                mock.patch.object(main, "HUB", hub),
                mock.patch.object(main.KEEPALIVE, "start", lambda: None),
                mock.patch.object(main.SCHEDULER, "start", lambda: None),
                mock.patch.dict("os.environ", {"MAJELIS_ALLOW_NO_LOCK": "1"}),
                mock.patch.object(hub, "schedule_avatar_sync") as sched_mock,
                mock.patch.object(hub, "sync_all_avatars", new=mock.AsyncMock(return_value=2)),
            ):
                db.init_db()
                with TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"}) as c:
                    r_add = c.post("/api/accounts", json={"name": "AutoAv", "secret": "hatch_sess=TEST123456"})
                    self.assertEqual(r_add.status_code, 200)
                    sched_mock.assert_called_once_with(r_add.json()["id"])
                    r_sync = c.post("/api/accounts/sync-avatars")
                    self.assertEqual(r_sync.status_code, 200)
                    self.assertEqual(r_sync.json()["synced"], 2)


if __name__ == "__main__":
    unittest.main()
