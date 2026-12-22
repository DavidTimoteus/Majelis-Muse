"""Comprehensive test suite for Majelis Muse Studio v5.0 — Pure muse.ai Workspace."""

from __future__ import annotations

import os

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")
import asyncio
import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import MuseHub, format_room_markdown
from app.keepalive import SessionKeepalive
from app.muse_client import (
    MuseAccountClient,
    MuseError,
    ReplyResult,
    event_resources,
    event_text,
    is_assistant_reply,
    normalize_media_rel,
    prepare_stream_items,
)
from app.muse_cookies import CookieParseError, parse_cookies
from app.muse_login import detect_secondary_stage
from app.muse_noise import NoiseXXSession
from app.security import hash_password, is_origin_allowed, verify_password


class FakeMuseClient:
    def __init__(self, name: str, *, media_refs: tuple[str, ...] = ()):
        self.name = name
        self.prompts: list[str] = []
        self.received_attachments: list[list[dict]] = []
        self.media_refs = media_refs

    async def test(self):
        return True, f"VM-{self.name}", f"vm-{self.name}"

    async def wake(self):
        return True, "Woke"

    async def reply(self, prompt: str, **kwargs) -> ReplyResult:
        self.prompts.append(prompt)
        self.received_attachments.append(list(kwargs.get("attachments") or []))
        return ReplyResult(
            ok=True,
            text=f"Jawaban {self.name} (#{len(self.prompts)})",
            session_id=f"sess-{self.name}",
            media_refs=self.media_refs,
        )

    async def download_media(self, ref: str) -> tuple[bytes, str]:
        return b"\x89PNG\r\n\x1a\nFAKEPNG", Path(ref).name or "gen.png"


class ProtocolAndSecurityUnitTests(unittest.TestCase):
    def test_noise_xx_handshake_and_cipher(self):
        c, s = NoiseXXSession(initiator=True), NoiseXXSession(initiator=False)
        self.assertEqual(s.read_message(c.write_message(b"")), b"")
        self.assertEqual(c.read_message(s.write_message(b"")), b"")
        self.assertEqual(s.read_message(c.write_message(b"")), b"")
        self.assertEqual(s.decrypt(c.encrypt(b"ping-muse")), b"ping-muse")
        self.assertEqual(c.decrypt(s.encrypt(b"pong-muse")), b"pong-muse")

    def test_cookie_parser_all_formats(self):
        self.assertIn("hatch_sess=s1", parse_cookies("Cookie: hatch_sess=s1; datr=d1"))
        self.assertIn("hatch_sess=s2", parse_cookies('{"hatch_sess":"s2"}'))
        self.assertIn("hatch_sess=s3", parse_cookies('[{"name":"hatch_sess","value":"s3"}]'))
        self.assertIn("hatch_sess=s4", parse_cookies(".muse.ai\tTRUE\t/\tTRUE\t0\thatch_sess\ts4\n"))
        with self.assertRaises(CookieParseError):
            parse_cookies("datr=only")

    def test_proactive_push_filter_and_display_text(self):
        self.assertFalse(is_assistant_reply({"event_name": "message.user"}))
        self.assertFalse(is_assistant_reply({"event_name": "message.assistant", "id": "m1", "reply_to_message_id": "m1"}))
        good = {"event_name": "message.assistant", "id": "m2", "payload": {"display_text": "Halo dari Muse"}}
        self.assertTrue(is_assistant_reply(good))
        self.assertEqual(event_text(good), "Halo dari Muse")

    def test_event_resources_and_path_traversal_guard(self):
        ev = {
            "payload": {
                "display_text": "Lihat sandbox://outputs/render.png dan /media/raw/outputs/clip.mp4",
                "data": {"images": [{"url": "sandbox://outputs/render.png"}, {"path": "outputs/poster.webp"}]},
            }
        }
        refs = event_resources(ev)
        self.assertEqual(refs, ["outputs/render.png", "outputs/poster.webp", "outputs/clip.mp4"])
        with self.assertRaises(MuseError):
            normalize_media_rel("sandbox://../../etc/passwd")

    def test_prepare_stream_items_inline_image_and_fs_upload(self):
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "shot.png"
            doc = Path(td) / "brief.txt"
            img.write_bytes(b"\x89PNG\r\n\x1a\nIMG")
            doc.write_bytes(b"dokumen penting")
            uploaded: list[tuple[str, bytes]] = []
            items = prepare_stream_items(
                "Tolong analisa",
                [
                    {"id": "a1", "filename": "shot.png", "mime_type": "image/png", "local_path": str(img)},
                    {"id": "a2", "filename": "brief.txt", "mime_type": "text/plain", "local_path": str(doc)},
                ],
                upload_fn=lambda rel, data: uploaded.append((rel, data)),
            )
            self.assertEqual(items[0]["type"], "text")
            self.assertIn("[image:image/png workspace/uploads/a1-shot.png]", items[0]["text"])
            self.assertIn("INI ADALAH GAMBAR/IMAGE, BUKAN VIDEO/MP4", items[0]["text"])
            self.assertIn("[file:text/plain workspace/uploads/a2-brief.txt]", items[0]["text"])
            self.assertEqual(items[1]["type"], "image")
            self.assertEqual(base64.b64decode(items[1]["data_base64"]), b"\x89PNG\r\n\x1a\nIMG")
            self.assertEqual(len(uploaded), 2)

    def test_detect_secondary_2fa_stage(self):
        res = detect_secondary_stage("Go to your authenticator app Enter the 6-digit code Confirmation code", "code")
        self.assertIsNotNone(res)
        self.assertEqual(res[0], "totp")
        self.assertIsNone(detect_secondary_stage("Enter the 6-digit code from your authenticator app", "totp"))
        pw = detect_secondary_stage("Enter your password", "code", has_password_input=True)
        self.assertEqual(pw[0], "password")

    def test_scrypt_password_and_origin_guard(self):
        h = hash_password("rahasia123")
        self.assertTrue(verify_password("rahasia123", h))
        self.assertFalse(verify_password("salah", h))
        self.assertTrue(is_origin_allowed("http://127.0.0.1:8765"))
        self.assertTrue(is_origin_allowed("http://localhost:8765"))
        self.assertFalse(is_origin_allowed("https://evil.example.com"))


class AsyncClientAndKeepaliveTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_retries_once_on_broken_tunnel(self):
        client = MuseAccountClient("hatch_sess=abc", vm_id="vm-1")
        calls = 0

        async def fake_once(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise MuseError("WebSocket closed")
            return ReplyResult(ok=True, text="Pulih setelah reconnect", session_id="s1")

        client._reply_once = fake_once  # type: ignore[method-assign]
        client.wake = AsyncMock(return_value=(True, "Woke"))  # type: ignore[method-assign]
        res = await client.reply("halo")
        self.assertTrue(res.ok)
        self.assertEqual(res.text, "Pulih setelah reconnect")
        self.assertEqual(calls, 2)
        client.wake.assert_awaited_once()

    async def test_keepalive_backfills_vm_id(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "ka.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k.key")
                with db.get_db() as conn:
                    aid = db.upsert_account(
                        conn,
                        account_id="muse-ka",
                        name="DrVro",
                        vm_id="",
                        ciphertext=hub.secrets.encrypt("hatch_sess=ok", b"acct:muse-ka"),
                    )
                ka = SessionKeepalive(hub)
                with patch("app.keepalive.fetch_session_info", return_value={"vm_id": "vm-backfilled-99"}):
                    checked = await ka.ping_all_once()
                self.assertEqual(checked, 1)
                with db.get_db() as conn:
                    acct = db.get_account(conn, aid)
                self.assertEqual(acct["vm_id"], "vm-backfilled-99")
                self.assertEqual(acct["status"], "online")


class WorkspaceHubTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(db, "DB_FILE", Path(self.tmp.name) / "studio.db")
        self.db_patch.start()
        db.init_db()
        self.store = AttachmentStore(Path(self.tmp.name) / "uploads")
        self.clients: dict[str, FakeMuseClient] = {}
        self.hub = MuseHub(
            Path(self.tmp.name) / "secret.key",
            attachment_store=self.store,
            client_factory=lambda row, _sec: self.clients.setdefault(
                row["name"],
                FakeMuseClient(row["name"], media_refs=("outputs/render.png",) if row["name"] == "Muse-Kreatif" else ()),
            ),
        )
        with db.get_db() as conn:
            self.a1 = db.upsert_account(
                conn, account_id="muse-1", name="Muse-Riset", desk_role="Analis", avatar_style="owl",
                ciphertext=self.hub.secrets.encrypt("hatch_sess=a", b"acct:muse-1"),
            )
            self.a2 = db.upsert_account(
                conn, account_id="muse-2", name="Muse-Kreatif", desk_role="Penulis", avatar_style="fox",
                ciphertext=self.hub.secrets.encrypt("hatch_sess=b", b"acct:muse-2"),
            )

    def tearDown(self):
        self.db_patch.stop()
        self.tmp.cleanup()

    async def test_discuss_relay_attachments_and_generated_media(self):
        with db.get_db() as conn:
            rid = db.create_room(
                conn, "Studio Konten", "group", [self.a1, self.a2],
                auto_mode="discuss", brief="Target: 3 konsep video pendek",
            )
            meta = self.store.save("ref.png", b"\x89PNG\r\n\x1a\nREF", "image/png")
            att = db.add_attachment(conn, rid, meta)
            db.create_task(conn, rid, "Buat storyboard episode 1", self.a1)

        self.hub.submit_user_message(rid, "Mulai brainstorming", attachments=[att])
        await self.hub._tasks[rid]
        if self.hub._bg_tasks:
            await asyncio.gather(*list(self.hub._bg_tasks), return_exceptions=True)
        with db.get_db() as conn:
            msgs = [m for m in db.list_messages(conn, rid) if m["sender_kind"] != "user"]
            room_atts = db.list_room_attachments(conn, rid)
        self.assertEqual([m["sender_name"] for m in msgs], ["Muse-Riset", "Muse-Kreatif", "Muse-Riset", "Muse-Kreatif"])
        self.assertIn("Target: 3 konsep video pendek", self.clients["Muse-Riset"].prompts[0])
        self.assertIn("Buat storyboard episode 1", self.clients["Muse-Riset"].prompts[0])
        self.assertEqual(len(self.clients["Muse-Riset"].received_attachments[0]), 1)
        # Generated media from Muse-Kreatif automatically downloaded & saved
        self.assertTrue(any(a["filename"] == "render.png" for a in room_atts))
        self.assertTrue(any(len(m["attachments"]) >= 1 for m in msgs if m["sender_name"] == "Muse-Kreatif"))

    async def test_workspace_task_run_and_retry(self):
        with db.get_db() as conn:
            rid = db.create_room(conn, "Estafet", "group", [self.a1, self.a2], auto_mode="relay")
            task = db.create_task(conn, rid, "Audit arsitektur", self.a1)

        self.hub.run_workspace_task(rid, task["id"])
        await self.hub._tasks[rid]
        with db.get_db() as conn:
            updated = db.get_task(conn, task["id"])
            msgs = db.list_messages(conn, rid)
        self.assertEqual(updated["status"], "done")
        self.assertIn("Jawaban Muse-Riset", updated["result_snippet"])

        bot_msg = [m for m in msgs if m["sender_kind"] == "muse"][0]
        self.hub.retry_message(rid, bot_msg["id"])
        await self.hub._tasks[rid]
        self.assertGreaterEqual(len(self.clients["Muse-Riset"].prompts), 2)

    def test_format_room_markdown(self):
        md = format_room_markdown(
            {"name": "Studio", "brief": "B1", "auto_mode": "relay", "members": [{"name": "A", "desk_role": "Dev"}]},
            [{"sender_name": "Kamu", "created_at": "2026-01-01", "content": "Halo"}],
            [{"title": "Tugas 1", "status": "done"}],
            [{"title": "Hasil", "content": "Isi artefak"}],
        )
        self.assertIn("# Studio", md)
        self.assertIn("- [x] Tugas 1", md)
        self.assertIn("### Hasil", md)


class ApiSecurityAndUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = AttachmentStore(Path(self.tmp.name) / "uploads")
        self.hub = MuseHub(
            Path(self.tmp.name) / "secret.key",
            attachment_store=self.store,
            client_factory=lambda row, _sec: FakeMuseClient(row["name"]),
        )
        self.p_db = patch.object(db, "DB_FILE", Path(self.tmp.name) / "api.db")
        self.p_hub = patch.object(main, "HUB", self.hub)
        self.p_up = patch.object(main, "UPLOAD_STORE", self.store)
        self.p_ka = patch.object(main.KEEPALIVE, "start", lambda: None)
        for p in (self.p_db, self.p_hub, self.p_up, self.p_ka):
            p.start()

    def tearDown(self):
        for p in (self.p_ka, self.p_up, self.p_hub, self.p_db):
            p.stop()
        self.tmp.cleanup()

    def test_full_v5_api_edit_tasks_artifacts_reset_export(self):
        with TestClient(main.app, base_url='http://127.0.0.1:8765') as client:
            h = client.get("/health")
            self.assertEqual(h.json()["version"], "10.1.0")
            self.assertEqual(h.headers["x-content-type-options"], "nosniff")
            self.assertEqual(h.headers["x-frame-options"], "DENY")

            # Cross-origin CSRF guard rejects foreign Origin on POST
            bad = client.post("/api/accounts", headers={"Origin": "https://evil.test"}, json={"name": "X", "secret": "hatch_sess=1"})
            self.assertEqual(bad.status_code, 403)

            # Create account & edit in-place without re-submitting cookie
            a1 = client.post(
                "/api/accounts",
                headers={"Origin": "http://127.0.0.1:8765"},
                json={"name": "Muse-Cat", "desk_role": "Desainer", "avatar_style": "cat", "secret": "hatch_sess=RAHASIA_MUSE; datr=1"},
            )
            self.assertEqual(a1.status_code, 200, a1.text)
            aid = a1.json()["id"]
            ed = client.post(
                "/api/accounts",
                json={"id": aid, "name": "Muse-Cat-Pro", "desk_role": "Lead Desainer", "avatar_style": "fox", "secret": None},
            )
            self.assertEqual(ed.status_code, 200, ed.text)
            accts = client.get("/api/accounts").json()["accounts"]
            self.assertEqual(accts[0]["name"], "Muse-Cat-Pro")
            self.assertEqual(accts[0]["avatar_style"], "fox")
            self.assertNotIn("RAHASIA_MUSE", client.get("/api/accounts").text)

            # Create room, task, artifact, reset sessions, export markdown
            r = client.post("/api/rooms", json={"name": "Studio Utama", "kind": "group", "member_ids": [aid], "auto_mode": "relay"})
            rid = r.json()["room"]["id"]
            t = client.post(f"/api/rooms/{rid}/tasks", json={"title": "Riset pasar", "assignee_id": aid})
            self.assertEqual(t.status_code, 200)
            tid = t.json()["task"]["id"]
            self.assertEqual(client.put(f"/api/rooms/{rid}/tasks/{tid}", json={"status": "done"}).json()["task"]["status"], "done")

            art = client.post(f"/api/rooms/{rid}/artifacts", json={"title": "Ringkasan", "content": "Poin A & B"})
            self.assertEqual(art.status_code, 200)
            self.assertEqual(len(client.get(f"/api/rooms/{rid}/artifacts").json()["artifacts"]), 1)

            rst = client.post(f"/api/rooms/{rid}/reset-sessions")
            self.assertEqual(rst.status_code, 200)
            exp = client.get(f"/api/rooms/{rid}/export")
            self.assertEqual(exp.status_code, 200)
            self.assertIn("# Studio Utama", exp.text)
            self.assertIn("Ringkasan", exp.text)

    def test_multistep_2fa_login_endpoint(self):
        with TestClient(main.app, base_url='http://127.0.0.1:8765') as client:
            with patch.object(
                main.LOGIN_MANAGER,
                "complete",
                AsyncMock(
                    side_effect=[
                        {"done": False, "stage": "totp", "session_id": "s123", "prompt": "Masukkan kode 2FA"},
                        {"done": True, "cookies": "hatch_sess=COOKIE_2FA_OK; datr=1"},
                    ]
                ),
            ):
                step1 = client.post("/api/muse/login/complete", json={"session_id": "s123", "code": "111111", "name": "Agen2FA"})
                self.assertEqual(step1.status_code, 200)
                self.assertTrue(step1.json()["needs_more"])
                self.assertEqual(step1.json()["stage"], "totp")

                step2 = client.post("/api/muse/login/complete", json={"session_id": "s123", "code": "222222", "name": "Agen2FA"})
                self.assertEqual(step2.status_code, 200)
                self.assertFalse(step2.json()["needs_more"])

    def test_optional_studio_password_lock_lifecycle(self):
        with TestClient(main.app, base_url='http://127.0.0.1:8765') as client:
            self.assertFalse(client.get("/api/auth/status").json()["enabled"])
            self.assertEqual(client.post("/api/auth/setup", json={"password": "boss2026"}).status_code, 200)
            # Clear cookie to simulate fresh browser -> blocked with 401
            client.cookies.clear()
            self.assertEqual(client.get("/api/accounts").status_code, 401)
            self.assertEqual(client.post("/api/auth/login", json={"password": "wrong"}).status_code, 401)
            self.assertEqual(client.post("/api/auth/login", json={"password": "boss2026"}).status_code, 200)
            self.assertEqual(client.get("/api/accounts").status_code, 200)
            # Disable lock again
            self.assertEqual(client.post("/api/auth/setup", json={"password": ""}).status_code, 200)
            self.assertFalse(client.get("/api/auth/status").json()["enabled"])

    def test_ui_pure_muse_and_zero_innerhtml(self):
        static = Path(__file__).parent.parent / "app" / "static"
        html = (static / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("gemini", html.lower())
        self.assertNotIn("openai", html.lower())
        self.assertIn("studio-floor", html)
        self.assertIn("member-strip", html)
        self.assertIn("deskUsagePanel", html)
        self.assertIn("roomMoreMenu", html)
        self.assertIn("modeSelect", html)
        self.assertIn("taskList", html)
        self.assertIn("artifactList", html)
        self.assertIn("unlockModal", html)
        self.assertIn("setupModal", html)
        for js_name in ("app.js", "mascots.js", "markdown.js", "usage.js", "views.js", "palette.js"):
            src = (static / js_name).read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", src, f"{js_name} must not use innerHTML")
        combined_js = (static / "app.js").read_text(encoding="utf-8") + (static / "views.js").read_text(encoding="utf-8")
        self.assertIn("agent-feature-out", combined_js)
        self.assertNotIn('window.prompt("Buat password studio', (static / "app.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
