"""Tests for v8.1 Muse VM Power Console (routes, service mux, path safety, zero innerHTML)."""

from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import MuseHub
from app.muse_client import ROUTES


class MusePowerConsoleTests(unittest.TestCase):
    def test_sentinel_and_authd_service_mux_routes(self):
        self.assertEqual(ROUTES["egress.approvals"]["service"], 1)
        self.assertEqual(ROUTES["egress.approval.decide"]["service"], 1)
        self.assertEqual(ROUTES["egress.permissions"]["service"], 1)
        self.assertEqual(ROUTES["egress.permissions.hitl"]["service"], 1)
        self.assertEqual(ROUTES["credentials.list"]["service"], 3)
        self.assertEqual(ROUTES["credentials.delete"]["service"], 3)

    def test_vm_file_and_memory_api_and_path_traversal_guard(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("SOUL.md", "# Soul")
            zf.writestr("memory/2026-12-19.md", "log")
        fake_zip = buf.getvalue()

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            hub = MuseHub(td_path / "k.key", attachment_store=AttachmentStore(td_path / "up"))
            with (
                patch.object(db, "DB_FILE", td_path / "power.db"),
                patch.object(main, "HUB", hub),
                patch.object(main.KEEPALIVE, "start", lambda: None),
                patch.object(main.SCHEDULER, "start", lambda: None),
                patch.dict("os.environ", {"MAJELIS_ALLOW_NO_LOCK": "1"}),
            ):
                db.init_db()
                with db.get_db() as conn:
                    ct = hub.secrets.encrypt("hatch_sess=qa1", b"acct:p1")
                    db.upsert_account(conn, account_id="p1", name="PowerAgent", ciphertext=ct)

                client = TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"})
                # Path traversal blocked
                self.assertEqual(client.get("/api/accounts/p1/vm-file?path=../../etc/passwd").status_code, 422)
                self.assertEqual(client.put("/api/accounts/p1/vm-file", json={"path": ".ssh/id_rsa", "content": "x"}).status_code, 422)

                with (
                    patch.object(hub, "read_vm_file", AsyncMock(return_value="# Juubi Soul")),
                    patch.object(hub, "write_vm_file", AsyncMock(return_value={"ok": True})),
                    patch.object(hub, "export_memory_zip", AsyncMock(return_value=fake_zip)),
                    patch.object(hub, "import_memory_files", AsyncMock(return_value={"written": ["SOUL.md", "memory/2026-12-19.md"], "reindexed": True})),
                    patch.object(hub, "get_permissions_panel", AsyncMock(return_value={"permissions": {"hitl_mode": "full"}, "approvals": {"pending_approvals": []}})),
                    patch.object(hub, "auto_approve_now", AsyncMock(return_value=[{"host": "example.com"}])),
                    patch.object(hub, "list_credentials", AsyncMock(return_value={"credentials": [{"name": "google.gmail"}]})),
                    patch.object(hub, "list_connectors", AsyncMock(return_value={"connectors": [{"id": "adobe", "name": "Adobe"}]})),
                    patch.object(hub, "browser_context", AsyncMock(return_value={"tasks": []})),
                ):
                    self.assertEqual(client.get("/api/accounts/p1/vm-file?path=SOUL.md").json()["content"], "# Juubi Soul")
                    self.assertEqual(client.put("/api/accounts/p1/vm-file", json={"path": "IDENTITY.md", "content": "# ID"}).status_code, 200)
                    rz = client.get("/api/accounts/p1/memory/export")
                    self.assertEqual(rz.status_code, 200)
                    self.assertEqual(rz.headers["content-type"], "application/zip")
                    with zipfile.ZipFile(io.BytesIO(rz.content)) as zf:
                        self.assertIn("SOUL.md", zf.namelist())
                    self.assertEqual(client.post("/api/accounts/p1/memory/import", json={"target": "MEMORY.md", "content": "- note", "append": True}).status_code, 200)
                    self.assertEqual(client.get("/api/accounts/p1/permissions").json()["permissions"]["hitl_mode"], "full")
                    self.assertEqual(client.post("/api/accounts/p1/approvals/auto-run").json()["count"], 1)
                    self.assertEqual(client.get("/api/accounts/p1/credentials").json()["credentials"][0]["name"], "google.gmail")
                    self.assertEqual(client.get("/api/accounts/p1/connectors").json()["connectors"][0]["id"], "adobe")
                    self.assertEqual(client.get("/api/accounts/p1/browser").status_code, 200)

        static = Path(__file__).parent.parent / "app" / "static"
        self.assertNotIn("inner" + "HTML", (static / "muse_power.js").read_text(encoding="utf-8"))
        self.assertIn('["power", "Kontrol Muse"]', (static / "views.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
