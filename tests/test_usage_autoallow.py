"""Token ledger, quota snapshot, feature actions, auto-allow."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, main
from app.attachments import AttachmentStore
from app.hub import FEATURE_PROMPTS, QUOTA_MARKER, MuseHub, build_prompt
from app.muse_client import ReplyResult


class FakeClient:
    def __init__(self, name):
        self.name = name

    async def reply(self, prompt, **kwargs):
        if QUOTA_MARKER in prompt:
            text = ("PLAN: Free plan\nWEEKLY_USED_PCT: 100\nWEEKLY_RESET: Dec 21\n"
                    "ADDITIONAL_USED_PCT: 7\nADDITIONAL_LEFT: 28B\nADDITIONAL_EXPIRY: Never expires")
        elif "SINTESIS" in prompt:
            text = "## Keputusan\nJalan B.\n## Langkah Berikutnya\n- Eksekusi B\n## Disent\nTidak ada"
        else:
            text = f"Balasan {self.name} " + "x" * 100
        return ReplyResult(ok=True, text=text, session_id="s")

    async def direct_feature(self, action):
        return {"action": action, "ok": True,
                "lines": [f"{action}: langsung"], "errors": {}}

    async def close(self):
        pass


class UsageTests(unittest.IsolatedAsyncioTestCase):
    async def test_ledger_quota_and_auto_allow(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "u.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: FakeClient(row["name"]))
                with db.get_db() as conn:
                    cipher = hub.secrets.encrypt("hatch_sess=s", b"acct:muse-a")
                    aid = db.upsert_account(conn, account_id="muse-a", name="A", ciphertext=cipher)
                    rid = db.create_room(conn, "R", "group", [aid], auto_mode="majelis")
                    db.update_room(conn, rid, auto_allow=True)
                hub.submit_user_message(rid, "Pilih B?")
                await hub._tasks[rid]
                with db.get_db() as conn:
                    summary = db.usage_summary(conn)
                    decisions = db.list_decisions(conn, rid)
                    tasks = db.list_tasks(conn, rid)
                self.assertEqual(len(summary), 1)
                self.assertGreater(summary[0]["total"]["est_tokens"], 0)
                self.assertEqual(summary[0]["week"]["replies"], 2)  # usulan+sintesis
                self.assertEqual(summary[0]["total"]["replies"], 2)
                # auto-allow: decision auto-approved into tasks
                self.assertEqual(decisions[0]["status"], "approved")
                self.assertEqual([t["title"] for t in tasks], ["Eksekusi B"])
                # quota feature prompt -> snapshot
                hub.submit_user_message(rid, FEATURE_PROMPTS["quota"])
                await hub._tasks[rid]
                with db.get_db() as conn:
                    summary = db.usage_summary(conn)
                self.assertEqual(summary[0]["quota"]["plan"], "Free plan")
                self.assertEqual(summary[0]["quota"]["weekly_used_pct"], 100.0)
                self.assertEqual(summary[0]["quota"]["weekly_reset"], "Dec 21")
                self.assertEqual(summary[0]["quota"]["additional_used_pct"], 7.0)
                self.assertEqual(summary[0]["quota"]["additional_left"], "28B")
                await hub.aclose()

    def test_auto_allow_prompt_guardrails(self):
        room = {"name": "R", "kind": "group", "brief": "", "members": [], "auto_allow": 1}
        member = {"name": "A", "desk_role": "Dev", "role_prompt": ""}
        prompt = build_prompt(room, member, [], "kerja", mode="all", round_idx=1)
        self.assertIn("Auto-Allow", prompt)
        self.assertIn("pembayaran", prompt)
        room["auto_allow"] = 0
        self.assertNotIn("Auto-Allow", build_prompt(room, member, [], "kerja", mode="all", round_idx=1))


class UsageApiTests(unittest.TestCase):
    def test_usage_and_feature_api(self):
        with tempfile.TemporaryDirectory() as td:
            store = AttachmentStore(Path(td) / "up")
            hub = MuseHub(Path(td) / "k", attachment_store=store,
                          client_factory=lambda row, _s: FakeClient(row["name"]))
            patchers = [
                patch.object(db, "DB_FILE", Path(td) / "api.db"),
                patch.object(main, "HUB", hub),
                patch.object(main, "UPLOAD_STORE", store),
                patch.object(main.KEEPALIVE, "start", lambda: None),
                patch.object(main.SCHEDULER, "start", lambda: None),
            ]
            for p in patchers:
                p.start()
            try:
                with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    a = client.post("/api/accounts", json={"name": "A", "secret": "hatch_sess=s"})
                    aid = a.json()["id"]
                    usage = client.get("/api/usage").json()
                    self.assertEqual(usage["accounts"][0]["total"]["est_tokens"], 0)
                    bad = client.post(f"/api/accounts/{aid}/feature", json={"action": "nope"})
                    self.assertEqual(bad.status_code, 422)
                    ok = client.post(f"/api/accounts/{aid}/feature", json={"action": "quota"})
                    self.assertEqual(ok.status_code, 200, ok.text)
                    self.assertTrue(ok.json()["room_id"])
                    with patch("app.hub.MuseHub.sync_all_usage", return_value=1):
                        synced = client.post("/api/usage/sync")
                    self.assertEqual(synced.json()["synced"], 1)
                    html = client.get("/").text
                    self.assertIn("usagePanel", html)
                    self.assertIn("editAutoAllow", html)
            finally:
                for p in reversed(patchers):
                    p.stop()


if __name__ == "__main__":
    unittest.main()


class DirectSyncParseTests(unittest.TestCase):
    def test_parse_usage_payload_shapes(self):
        from app.muse_client import parse_usage_payload
        p = parse_usage_payload({"plan": "Free plan", "weekly_used_pct": 1.0,
                                 "weekly_reset": "Dec 21", "additional_used_pct": 7,
                                 "tokens_left": "28B"})
        self.assertEqual(p["weekly_used_pct"], 100.0)
        self.assertEqual(p["additional_left"], "28B")
        self.assertIsNone(parse_usage_payload({"vm_id": "x"}))
        # plan-only / generic-percent payloads are not quota evidence
        self.assertIsNone(parse_usage_payload({"plan": "Free plan"}))
        self.assertIsNone(parse_usage_payload({"usage_percent": 50, "reset_at": "x"}))

    def test_auto_allow_fails_closed(self):
        from app.muse_client import MuseAccountClient
        risky = MuseAccountClient.RISKY_KEYWORDS
        for word in ("bayar", "kirim", "hapus", "checkout", "upload", "webhook"):
            self.assertIn(word, risky)


class DirectFeatureTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_feature_and_classify(self):
        from app.muse_client import classify_error, summarize_direct
        self.assertEqual(classify_error("HTTP 401"), "auth")
        self.assertEqual(classify_error("unknown method"), "protocol")
        self.assertEqual(classify_error("read timeout"), "busy")
        self.assertIn("- FPL (active)",
                      summarize_direct("goals", {"goals.list": {"goals": [{"title": "FPL", "status": "active"}]}}))
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "d.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: FakeClient(row["name"]))
                with db.get_db() as conn:
                    cipher = hub.secrets.encrypt("hatch_sess=s", b"acct:muse-a")
                    aid = db.upsert_account(conn, account_id="muse-a", name="A", ciphertext=cipher)
                result = await hub.direct_feature(aid, "goals")
                self.assertTrue(result["ok"])
                self.assertIn("goals: langsung", result["lines"])
                await hub.aclose()


class OrgFeatureTests(unittest.TestCase):
    def test_org_skills_dashboard_dev(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "o.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: FakeClient(row["name"]))
                main.app.state.hub = hub
                with db.get_db() as conn:
                    cipher = hub.secrets.encrypt("hatch_sess=s", b"acct:muse-a")
                    aid = db.upsert_account(conn, account_id="muse-a", name="A", ciphertext=cipher)
                    rid = db.create_room(conn, "Grup", "group", [aid])
                with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    self.assertEqual(client.post(f"/api/accounts/{aid}/org-role",
                                                 json={"org_role": "mandor"}).status_code, 200)
                    dash = client.get("/api/dashboard").json()
                    self.assertEqual(dash["mandor"], 1)
                    templates = client.get("/api/skills/templates").json()["templates"]
                    self.assertGreaterEqual(len(templates), 6)
                    created = client.post("/api/skills/templates", json={
                        "name": "Klip", "category": "video", "desk_role": "Clipper",
                        "role_prompt": "Hook kuat."}).json()["template"]
                    applied = client.post(f"/api/accounts/{aid}/apply-skill/{created['id']}")
                    self.assertEqual(applied.status_code, 200)
                    delegated = client.post(f"/api/rooms/{rid}/delegate", json={
                        "title": "Buat klip", "assignee_id": aid}).json()
                    self.assertEqual(delegated["task"]["title"], "Buat klip")
                    self.assertEqual(client.get("/api/dev/info").json()["version"], "6.0.0")
                    self.assertEqual(len(client.get("/api/account-creator/plan").json()["steps"]), 4)
                    proxy = client.post(f"/api/accounts/{aid}/proxy-test").json()
                    self.assertFalse(proxy["proxy"])
