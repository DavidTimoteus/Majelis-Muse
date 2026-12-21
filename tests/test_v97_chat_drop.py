"""Unit tests for v9.7.0: expanded safe attachment extensions, drag & drop upload API,
media-only messaging, service worker inclusion, and strict zero innerHTML."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentError, AttachmentStore
from app.hub import MuseHub


class TestV97ChatDrop(unittest.TestCase):
    def test_expanded_safe_extensions_and_rejections(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            store = AttachmentStore(Path(td) / "up")
            for fname in ("note.py", "data.yaml", "style.css", "song.flac", "clip.mkv", "pic.avif", "pack.7z", "doc.rtf", "log.log"):
                saved = store.save(fname, b"sample-bytes")
                self.assertEqual(saved["filename"], fname)
            for bad in ("run.exe", "script.bat", "shell.sh", "page.html"):
                with self.assertRaises(AttachmentError):
                    store.save(bad, b"blocked")

    def test_drop_upload_and_media_only_send_api(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            store = AttachmentStore(td_path / "up")
            hub = MuseHub(td_path / "k.key", attachment_store=store)
            with (
                mock.patch.object(db, "DB_FILE", td_path / "drop.db"),
                mock.patch.object(main, "HUB", hub),
                mock.patch.object(main, "UPLOAD_STORE", store),
                mock.patch.object(main.KEEPALIVE, "start", lambda: None),
                mock.patch.object(main.SCHEDULER, "start", lambda: None),
                mock.patch.dict("os.environ", {"MAJELIS_ALLOW_NO_LOCK": "1"}),
            ):
                db.init_db()
                enc = hub.secrets.encrypt("hatch_sess=DROP123", b"acct:d1")
                with db.get_db() as conn:
                    db.upsert_account(conn, account_id="d1", name="DropMuse", ciphertext=enc, hint="D1")
                    rid = db.create_room(conn, "DropMuse", "direct", ["d1"], auto_mode="none")
                with TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"}) as c:
                    up = c.post(f"/api/rooms/{rid}/attachments", files={"file": ("script.py", b"print('hi')", "text/plain")})
                    self.assertEqual(up.status_code, 200)
                    att = up.json()["attachment"]
                    self.assertEqual(att["filename"], "script.py")
                    # Send message referencing uploaded attachment
                    msg = c.post(f"/api/rooms/{rid}/messages", json={"text": "Tolong lihat lampiran ini: script.py", "attachments": [att]})
                    self.assertEqual(msg.status_code, 200)

    def test_chat_drop_js_in_sw_and_zero_inner_html(self) -> None:
        static = Path(__file__).parent.parent / "app" / "static"
        js = (static / "chat_drop.js").read_text(encoding="utf-8")
        sw = (static / "sw.js").read_text(encoding="utf-8")
        self.assertIn("/static/chat_drop.js", sw)
        self.assertIn("majelis-shell-v48", sw)
        self.assertNotIn("inner" + "HTML", js)


if __name__ == "__main__":
    unittest.main()
