"""Tests for v10.0.0: Zero-overhead Noise-XX engine (pipelined subscribe/stream,
non-blocking trailing widgets, warm tunnel keepalive, upload dedupe/preupload),
Electron Split-Deck & 2-way cookie sync, and unified muse.ai skin hygiene.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import db, security
from app.desktop_bridge import export_account_session, import_account_cookies
from app.events import bus
from app.hub import MuseHub
from app.muse_client import IDLE_CLOSE_SECONDS, MuseAccountClient, MuseGateway, ReplyResult
from app.muse_proto import get_proto_classes


class _FakePipeGateway:
    """Minimal MuseGateway stand-in to verify pipelined /chat/subscribe + /chat/stream."""

    def __init__(self, frames):
        self._lock = __import__("threading").Lock()
        self._dead = False
        self._stream_id = 1
        self.sent: list[tuple[int, str, str]] = []
        self._frames = list(frames)

    def _send_req(self, stream_id: int, verb: str, path: str, body: bytes, *, service: int = 0) -> None:
        self.sent.append((stream_id, verb, path))

    def _read_service_frame(self, timeout: float):
        if not self._frames:
            raise TimeoutError("no more frames")
        return self._frames.pop(0)

    def _cancel_stream_unlocked(self, stream_id: int, reason: str = "done") -> None:
        pass

    _handle_sub_response = MuseGateway._handle_sub_response
    _drain_sub_chunk = MuseGateway._drain_sub_chunk
    _cs_frame_error = MuseGateway._cs_frame_error
    _read_subscribe_loop = MuseGateway._read_subscribe_loop
    _finalize_stream_reply = MuseGateway._finalize_stream_reply
    _stream_reply_unlocked = MuseGateway._stream_reply_unlocked


class TestV10ZeroDelayEngine(unittest.IsolatedAsyncioTestCase):
    def test_idle_close_raised_for_warm_tunnels(self) -> None:
        self.assertGreaterEqual(IDLE_CLOSE_SECONDS, 600.0)

    def test_pipelined_subscribe_and_stream_sent_before_reading(self) -> None:
        P = get_proto_classes()
        ndjson_done = json.dumps({
            "event": "message.assistant",
            "payload": {"session_id": "s1", "message_id": "m1", "message_seq": 5, "display_text": "Halo!", "status": "completed"},
        }).encode("utf-8") + b"\n"
        frames = [
            P["ServiceFrame"](stream_id=1, response=P["ApplicationResponse"](status=200, end_body=False)),
            P["ServiceFrame"](stream_id=1, body_chunk=P["BodyChunk"](data=ndjson_done, end_body=True)),
        ]
        gw = _FakePipeGateway(frames)
        # Ensure both requests are sent BEFORE any _read_service_frame executes.
        orig_read = gw._read_service_frame
        sent_at_first_read: list[str] = []

        def _spy_read(timeout: float):
            if not sent_at_first_read:
                sent_at_first_read.extend(path for _id, _v, path in gw.sent)
            return orig_read(timeout)

        gw._read_service_frame = _spy_read
        res = gw._stream_reply_unlocked("s1", {"items": []}, 4, None, None, None, 10.0)
        self.assertEqual(sent_at_first_read, ["/chat/subscribe", "/chat/stream"])
        self.assertIsNotNone(res)
        self.assertEqual(res[0], "Halo!")

    def test_pipelined_subscribe_reject_returns_none_for_fallback(self) -> None:
        P = get_proto_classes()
        frames = [
            P["ServiceFrame"](stream_id=1, response=P["ApplicationResponse"](status=400, end_body=True)),
        ]
        gw = _FakePipeGateway(frames)
        res = gw._stream_reply_unlocked("s1", {"items": []}, 0, None, None, None, 5.0)
        self.assertIsNone(res)

    async def test_keep_tunnel_warm_skips_recent_and_pings_idle(self) -> None:
        c = MuseAccountClient("hatch_sess=ok", vm_id="vm-1")
        pinged: list[int] = []

        class _WarmGW:
            _dead = False

            def keepalive_ping(self, timeout: float = 6.0) -> bool:
                pinged.append(1)
                return True

            def close(self) -> None:
                self._dead = True

        c._gw = _WarmGW()
        c._last_used = time.monotonic()
        self.assertFalse(await c.keep_tunnel_warm(min_idle_seconds=75.0))
        self.assertEqual(len(pinged), 0)
        c._last_used = time.monotonic() - 120.0
        self.assertTrue(await c.keep_tunnel_warm(min_idle_seconds=75.0))
        self.assertEqual(len(pinged), 1)

    async def test_upload_once_dedupes_and_preupload_works(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "sample.png"
            f.write_bytes(b"\x89PNGfake")
            c = MuseAccountClient("hatch_sess=ok", vm_id="vm-1")
            uploads: list[str] = []

            class _UploadGW:
                _dead = False

                def upload_file(self, rel_path: str, data: bytes) -> None:
                    uploads.append(rel_path)

                def close(self) -> None:
                    self._dead = True

            c._gw = _UploadGW()
            c._last_used = time.monotonic()
            atts = [{"id": "att1", "filename": "sample.png", "local_path": str(f)}]
            self.assertEqual(await c.preupload_attachments(atts), 1)
            self.assertEqual(await c.preupload_attachments(atts), 0)
            self.assertEqual(uploads, ["workspace/uploads/att1-sample.png"])
            c._drop_gw()
            self.assertEqual(c._uploaded_paths, set())

    async def test_reply_once_does_not_block_on_merge_trailing_widgets(self) -> None:
        c = MuseAccountClient("hatch_sess=ok", vm_id="vm-1")
        sync_merge_called = False

        async def _fake_merge(*_a, **_kw):
            nonlocal sync_merge_called
            sync_merge_called = True
            return "x", [], 1

        async def _fake_gw_live():
            return SimpleNamespace(upload_file=lambda *_a: None)

        async def _fake_baseline(_gw, sid):
            return sid or "s1", 10

        async def _fake_transport(*_a, **_kw):
            return "Jawaban instan.", [], 12

        c._merge_trailing_widgets = _fake_merge
        c._gw_live = _fake_gw_live
        c._baseline_for = _fake_baseline
        c._run_reply_transport = _fake_transport
        res = await c._reply_once(
            "hi", session_id="s1", attachments=None, on_delta=None, cancel_event=None, timeout=5.0
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.text, "Jawaban instan.")
        self.assertEqual(res.baseline_seq, 12)
        self.assertFalse(sync_merge_called)

    async def test_hub_trailing_widget_watch_emits_message_updated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_file = root / "v10.db"
            key_file = root / "secret.key"
            key_file.write_bytes(os.urandom(32))
            events: list[tuple[str, dict]] = []
            orig_pub = bus.publish

            def _spy(ev: str, data: dict):
                events.append((ev, data))
                return orig_pub(ev, data)

            with patch.object(db, "DB_FILE", db_file), patch.object(bus, "publish", _spy):
                db.init_db()
                with db.get_db() as conn:
                    db.kv_set(conn, security.LOCK_DISABLED_KV_KEY, "1")
                hub = MuseHub(key_file)
                with db.get_db() as conn:
                    ct = hub.secrets.encrypt("hatch_sess=1", b"acct:a1")
                    db.upsert_account(conn, account_id="a1", name="Alpha", ciphertext=ct, enabled=1)
                    rid = db.create_room(conn, "R1", "direct", ["a1"])
                    msg = db.add_message(conn, rid, "a1", "Alpha", "muse", "Awal", status="done")

                class _WidgetClient:
                    async def check_trailing_widgets(self, sid, text, refs, last_seq):
                        return f"{text}\n\n[PILIHAN-MUSE]\n- Opsi A\n[/PILIHAN-MUSE]", [], last_seq + 1

                res = ReplyResult(ok=True, text="Awal", session_id="s1", baseline_seq=10)
                hub._spawn_trailing_widget_watch(rid, msg["id"], _WidgetClient(), res)
                await __import__("asyncio").gather(*list(hub._bg_tasks), return_exceptions=True)
                updated = [d["message"] for e, d in events if e == "message.updated"]
                self.assertEqual(len(updated), 1)
                self.assertIn("[PILIHAN-MUSE]", updated[0]["content"])


class TestV10DesktopBridgeAndSkin(unittest.TestCase):
    def test_import_account_cookies_and_region_profile(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            key_path = data_dir / "secret.key"
            key_path.write_bytes(os.urandom(32))
            db_file = data_dir / "musehub.db"
            with patch.object(db, "DB_FILE", db_file), patch.dict(os.environ, {"MAJELIS_KEY_PATH": str(key_path)}):
                db.init_db()
                hub = MuseHub(key_path)
                with db.get_db() as conn:
                    ct = hub.secrets.encrypt("hatch_sess=OLD; datr=KEEP", b"acct:a1")
                    db.upsert_account(conn, account_id="a1", name="Mustein", ciphertext=ct, enabled=1)
                    conn.execute(
                        "INSERT INTO proxy_pool (id, label, region, encrypted_url, assigned_account_id, last_country, created_at) "
                        "VALUES ('p1', 'JP-1', 'JP', ?, 'a1', 'JP', datetime('now'))",
                        (hub.secrets.encrypt("socks5h://127.0.0.1:10810", b"pool:p1"),),
                    )
                exported = export_account_session("a1", data_dir=data_dir)
                self.assertEqual(exported["region"], "JP")
                self.assertEqual(exported["timezone"], "Asia/Tokyo")
                self.assertIn("ja-JP", exported["accept_language"])

                res = import_account_cookies(
                    "a1",
                    [
                        {"domain": ".muse.ai", "name": "hatch_sess", "value": "NEW_ROTATED"},
                        {"domain": ".example.com", "name": "evil", "value": "IGNORED"},
                    ],
                    data_dir=data_dir,
                )
                self.assertTrue(res["ok"])
                self.assertTrue(res["changed"])
                self.assertEqual(res["cookie_count"], 1)

                # Same cookie again -> changed=False
                res2 = import_account_cookies(
                    "a1", [{"domain": ".muse.ai", "name": "hatch_sess", "value": "NEW_ROTATED"}], data_dir=data_dir
                )
                self.assertFalse(res2["changed"])

                exported_after = export_account_session("a1", data_dir=data_dir)
                jar = {c["name"]: c["value"] for c in exported_after["cookies"]}
                self.assertEqual(jar["hatch_sess"], "NEW_ROTATED")
                self.assertEqual(jar["datr"], "KEEP")
                self.assertNotIn("evil", jar)

    def test_v10_static_assets_and_zero_innerhtml(self) -> None:
        root = Path(__file__).parent.parent
        pkg = json.loads((root / "desktop" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], "10.1.0")
        static = root / "app" / "static"
        sw = (static / "sw.js").read_text(encoding="utf-8")
        self.assertIn("majelis-shell-v54", sw)
        html = (static / "index.html").read_text(encoding="utf-8")
        self.assertIn("split-toggle", html)
        self.assertIn("data-split=\"3\"", html)
        css = (static / "styles.css").read_text(encoding="utf-8")
        self.assertIn("native-muse-host.split-2", css)
        self.assertIn("native-muse-host.split-3", css)
        main_js = (root / "desktop" / "main.js").read_text(encoding="utf-8")
        self.assertIn("majelis:sync-partition-cookies", main_js)
        self.assertIn("onBeforeSendHeaders", main_js)
        for js in static.glob("*.js"):
            self.assertNotIn("inner" + "HTML", js.read_text(encoding="utf-8"), f"Unsafe markup in {js.name}")


if __name__ == "__main__":
    unittest.main()
