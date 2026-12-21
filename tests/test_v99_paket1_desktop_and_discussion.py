"""Tests for v9.9.0 (Paket 1): Electron muse-deck hybrid desktop bridge & shell,
plus 4 group discussion upgrades (live progress events, 1x auto-revision on QC REVISI,
force-execute, and summarize routes).
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main, routes_workspace, security
from app.desktop_bridge import export_account_session, normalize_electron_proxy, parse_cookie_items
from app.discussion import build_group_protocol_instruction, needs_auto_revision, parse_review_verdict
from app.events import bus
from app.hub import MuseHub


class _ReviseScriptClient:
    def __init__(self, name: str, calls: list[dict], *, first_verdict: str = "revisi"):
        self.name = name
        self._calls = calls
        self._first_verdict = first_verdict
        self._review_count = 0

    async def warm(self, session_id: str = "") -> bool:
        return True

    async def reply(self, prompt: str, **_kw):
        self._calls.append({"name": self.name, "prompt": prompt})
        if "[FASE EKSEKUSI" in prompt:
            return SimpleNamespace(ok=True, text="Draft v1 selesai.", error="", session_id=f"s-{self.name}", baseline_seq=1, media_refs=())
        if "[FASE REVISI OTOMATIS" in prompt:
            return SimpleNamespace(ok=True, text="Revisi v2 selesai sesuai catatan QC.", error="", session_id=f"s-{self.name}", baseline_seq=2, media_refs=())
        if "[FASE PENILAIAN (QC)" in prompt:
            self._review_count += 1
            if self._review_count == 1 and self._first_verdict == "revisi":
                return SimpleNamespace(ok=True, text="Kontras kurang kuat.\nVERDICT: PERLU REVISI — Naikkan kontras judul", error="", session_id=f"s-{self.name}", baseline_seq=3, media_refs=())
            return SimpleNamespace(ok=True, text="Sekarang sudah rapi.\nVERDICT: LOLOS", error="", session_id=f"s-{self.name}", baseline_seq=4, media_refs=())
        return SimpleNamespace(ok=True, text="Rangkuman singkat selesai.", error="", session_id=f"s-{self.name}", baseline_seq=5, media_refs=())


class TestDesktopBridgeAndShell(unittest.TestCase):
    def test_cookie_and_proxy_conversion(self) -> None:
        cookies = parse_cookie_items("hatch_sess=TOK123; datr=XYZ; theme=light")
        by_name = {c["name"]: c for c in cookies}
        self.assertEqual(by_name["hatch_sess"]["domain"], ".muse.ai")
        self.assertTrue(by_name["hatch_sess"]["httpOnly"])
        self.assertFalse(by_name["theme"]["httpOnly"])

        px = normalize_electron_proxy("socks5h://alice:s3cr3t@10.2.3.4:1080")
        self.assertTrue(px["has_proxy"])
        self.assertEqual(px["proxy_rules"], "socks5://10.2.3.4:1080")
        self.assertEqual(px["username"], "alice")
        self.assertEqual(px["password"], "s3cr3t")
        self.assertFalse(normalize_electron_proxy("")["has_proxy"])

    def test_export_account_session_decrypts_from_sqlite(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            key_path = data_dir / "secret.key"
            key_path.write_bytes(os.urandom(32))
            db_file = data_dir / "musehub.db"
            with patch.object(db, "DB_FILE", db_file), patch.dict(os.environ, {"MAJELIS_KEY_PATH": str(key_path)}):
                db.init_db()
                hub = MuseHub(key_path)
                with db.get_db() as conn:
                    ct_sec = hub.secrets.encrypt("hatch_sess=SESS_OK; datr=D1", b"acct:a1")
                    ct_px = hub.secrets.encrypt("socks5h://127.0.0.1:10810", b"acct-proxy:a1")
                    db.upsert_account(conn, account_id="a1", name="Mustein", ciphertext=ct_sec, encrypted_proxy=ct_px, enabled=1)
                exported = export_account_session("a1", data_dir=data_dir)
                self.assertTrue(exported["ok"])
                self.assertEqual(exported["proxy"]["proxy_rules"], "socks5://127.0.0.1:10810")
                self.assertGreaterEqual(len(exported["cookies"]), 2)

    def test_desktop_files_and_sw_v51_zero_innerhtml(self) -> None:
        root = Path(__file__).parent.parent
        pkg = json.loads((root / "desktop" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], "10.0.0")
        self.assertTrue((root / "desktop" / "main.js").is_file())
        self.assertTrue((root / "desktop" / "preload.js").is_file())
        self.assertTrue((root / "launch_desktop.py").is_file())
        static = root / "app" / "static"
        sw = (static / "sw.js").read_text(encoding="utf-8")
        self.assertIn("majelis-shell-v53", sw)
        self.assertIn("/static/desktop_webview.js", sw)
        app_js = (static / "app.js").read_text(encoding="utf-8")
        self.assertIn("_formatApiError", app_js)
        self.assertIn("_numericReplyId", app_js)
        for fname in ("desktop_webview.js", "sse.js", "app.js", "rooms_ui.js"):
            self.assertNotIn("inner" + "HTML", (static / fname).read_text(encoding="utf-8"))

    def test_desktop_launch_endpoint_spawns_silently(self) -> None:
        fake_proc = SimpleNamespace(pid=4242)
        with (
            patch("subprocess.Popen", return_value=fake_proc) as popen_mock,
            patch("pathlib.Path.is_file", return_value=True),
        ):
            r = routes_workspace.launch_desktop_shell()
            self.assertEqual(r, {"ok": True, "pid": 4242})
            popen_mock.assert_called_once()


class TestDiscussionUpgradesV99(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_file = self.root / "v99.db"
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

    def test_verdict_parser_and_revise_protocol(self) -> None:
        self.assertEqual(parse_review_verdict("Sip!\nVERDICT: LOLOS"), ("lolos", ""))
        self.assertEqual(parse_review_verdict("VERDICT: PERLU REVISI — Rapikan margin"), ("revisi", "Rapikan margin"))
        should, notes = needs_auto_revision([
            ({"name": "Mandor", "org_role": "mandor"}, "revisi", "Kurang tajam"),
            ({"name": "Peer", "org_role": "karyawan"}, "lolos", ""),
        ])
        self.assertTrue(should)
        self.assertIn("Kurang tajam", notes)
        self.assertFalse(needs_auto_revision([({"name": "Peer", "org_role": "karyawan"}, "lolos", "")])[0])
        inst = build_group_protocol_instruction("revise", 1, 1, member={"id": "a", "name": "Alpha"}, room_members=[])
        self.assertIn("FASE REVISI OTOMATIS", inst)

    async def test_auto_revise_runs_once_and_emits_progress(self) -> None:
        calls: list[dict] = []
        progress_events: list[dict] = []

        orig_pub = bus.publish

        def spy(event: str, data: dict):
            if event == "discussion.progress":
                progress_events.append(data)
            return orig_pub(event, data)

        hub = MuseHub(self.key_file, client_factory=lambda r, _s: _ReviseScriptClient(r["name"], calls, first_verdict="revisi"))
        with db.get_db() as conn:
            for aid, name, role in (("a", "Alpha", "karyawan"), ("b", "Beta", "mandor")):
                ct = hub.secrets.encrypt("hatch_sess=1", f"acct:{aid}".encode())
                db.upsert_account(conn, account_id=aid, name=name, ciphertext=ct, enabled=1)
                db.set_org_role(conn, aid, role)
            rid = db.create_room(conn, "GrupV99", "group", ["a", "b"], auto_mode="discuss")

        with patch.object(bus, "publish", side_effect=spy):
            hub.force_execute_room(rid, "a", "Kerjakan banner final")
            await hub._tasks[rid]

        # Sequence: Alpha execute -> Beta review (REVISI) -> Alpha revise (1x) -> Beta re-review (LOLOS)
        self.assertEqual([c["name"] for c in calls], ["Alpha", "Beta", "Alpha", "Beta"])
        self.assertIn("[FASE EKSEKUSI", calls[0]["prompt"])
        self.assertIn("[FASE REVISI OTOMATIS", calls[2]["prompt"])
        phases = [e["phase"] for e in progress_events]
        self.assertIn("execute", phases)
        self.assertIn("review", phases)
        self.assertIn("revise", phases)
        self.assertEqual(phases[-1], "idle")

        # When auto_revise=0, no revision pass runs
        calls.clear()
        with db.get_db() as conn:
            db.update_room(conn, rid, auto_revise=False)
        hub.force_execute_room(rid, "a", "Kerjakan tanpa auto-revise")
        await hub._tasks[rid]
        self.assertEqual([c["name"] for c in calls], ["Alpha", "Beta"])
        await hub.aclose()

    def test_force_execute_and_summarize_routes(self) -> None:
        calls: list[dict] = []
        hub = MuseHub(self.key_file, client_factory=lambda r, _s: _ReviseScriptClient(r["name"], calls, first_verdict="lolos"))
        with db.get_db() as conn:
            for aid, name, role in (("a", "Alpha", "karyawan"), ("b", "Beta", "mandor")):
                ct = hub.secrets.encrypt("hatch_sess=1", f"acct:{aid}".encode())
                db.upsert_account(conn, account_id=aid, name=name, ciphertext=ct, enabled=1)
                db.set_org_role(conn, aid, role)
            rid = db.create_room(conn, "GrupAPI", "group", ["a", "b"], auto_mode="discuss")

        with patch.object(routes_workspace, "_hub_getter", lambda: hub), patch.object(main, "HUB", hub):
            with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                r_upd = client.put(f"/api/rooms/{rid}", json={"auto_revise": False})
                self.assertEqual(r_upd.status_code, 200)
                self.assertEqual(r_upd.json()["room"]["auto_revise"], 0)
                r_exec = client.post(f"/api/rooms/{rid}/force-execute", json={"account_id": "a"})
                self.assertEqual(r_exec.status_code, 200, r_exec.text)
                r_sum = client.post(f"/api/rooms/{rid}/summarize")
                self.assertEqual(r_sum.status_code, 200, r_sum.text)
                self.assertIn("@Beta", r_sum.json()["message"]["content"])


if __name__ == "__main__":
    unittest.main()
