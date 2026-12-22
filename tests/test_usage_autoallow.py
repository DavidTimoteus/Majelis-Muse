"""Token ledger, quota snapshot, feature actions, auto-allow."""

from __future__ import annotations

import os

os.environ.setdefault("MAJELIS_ALLOW_NO_LOCK", "1")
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
                    self.assertTrue(ok.json()["isolated"])
                    self.assertEqual(ok.json()["action"], "quota")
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
                    self.assertEqual(client.get("/api/dev/info").json()["version"], "10.1.0")
                    self.assertEqual(len(client.get("/api/account-creator/plan").json()["steps"]), 4)
                    proxy = client.post(f"/api/accounts/{aid}/proxy-test").json()
                    self.assertFalse(proxy["proxy"])


class PaketCDETests(unittest.IsolatedAsyncioTestCase):
    async def test_closed_loop_employee_api_quota(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "c.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: FakeClient(row["name"]))
                main.app.state.hub = hub
                with db.get_db() as conn:
                    for aid, name in (("muse-a", "A"), ("muse-b", "B")):
                        cipher = hub.secrets.encrypt("hatch_sess=s", f"acct:{aid}".encode())
                        db.upsert_account(conn, account_id=aid, name=name, ciphertext=cipher)
                    rid = db.create_room(conn, "Grup", "group", ["muse-a", "muse-b"])
                    direct_id = db.create_room(conn, "B", "direct", ["muse-b"])
                    db.set_org_role(conn, "muse-a", "mandor")
                # C: contract + dispatch + result returns to review + evaluate
                out = hub.delegate_task(rid, "Buat ringkasan", "muse-b", "3 poin dengan bukti")
                self.assertTrue(out["task"]["code"].startswith("T-"))
                await hub._tasks[direct_id]
                with db.get_db() as conn:
                    task = db.get_task(conn, out["task"]["id"])
                self.assertEqual(task["status"], "review")
                self.assertTrue(task["result_full"])
                reworked = hub.evaluate_delegation(task["id"], "rework", "kurang bukti")
                self.assertEqual(reworked["status"], "running")
                await hub._tasks[direct_id]
                accepted = hub.evaluate_delegation(task["id"], "accept")
                self.assertEqual(accepted["status"], "done")
                with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    # D: employee profile + switch + api key tiers + broadcast
                    put = client.put("/api/accounts/muse-b/employee",
                                     json={"handle": "scriptwriter", "identity": "Penulis"})
                    self.assertEqual(put.status_code, 200, put.text)
                    switched = client.post("/api/employees/muse-b/switch/muse-a")
                    self.assertEqual(switched.json()["employee"]["account_id"], "muse-a")
                    key = client.post("/api/api-keys", json={"name": "claude", "tier": "generate"}).json()
                    self.assertTrue(key["key"].startswith("msk_"))
                    self.assertEqual(client.get("/v1/employees").status_code, 401)
                    ok = client.get("/v1/employees", headers={"x-api-key": key["key"]})
                    self.assertEqual(ok.status_code, 200)
                    assigned = client.post("/v1/tasks", headers={"x-api-key": key["key"]},
                                           json={"title": "Tugas API", "assignee_id": "muse-b"})
                    self.assertEqual(assigned.status_code, 200, assigned.text)
                    self.assertGreaterEqual(client.post("/api/broadcast",
                                                        json={"title": "Halo semua",
                                                              "assignee_id": "x"}).json()["sent"], 1)
                    # E: kill switch + approval history + health
                    self.assertTrue(client.post("/api/approvals/kill-switch",
                                                json={"org_role": "on"}).json()["kill_switch"])
                    hist = client.get("/api/approvals/history").json()
                    self.assertTrue(hist["kill_switch"])
                    health = client.get("/api/employees").json()["health"]
                    self.assertEqual(len(health), 2)
                # E: circuit breaker after 3 busy failures
                with db.get_db() as conn:
                    for _ in range(3):
                        db.note_account_result(conn, "muse-b", False, "busy")
                    acct = db.get_account(conn, "muse-b")
                self.assertTrue(acct["cooldown_until"])
                await hub.aclose()


class PaketCDEAuditTests(unittest.TestCase):
    def test_rework_budget_stuck_and_smart_switch(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "a.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: FakeClient(row["name"]))
                with db.get_db() as conn:
                    for aid, name in (("muse-a", "A"), ("muse-b", "B")):
                        cipher = hub.secrets.encrypt("hatch_sess=s", f"acct:{aid}".encode())
                        db.upsert_account(conn, account_id=aid, name=name, ciphertext=cipher)
                    rid = db.create_room(conn, "Grup", "group", ["muse-a", "muse-b"])
                    task = db.create_delegation(conn, rid, "T", "muse-b", "kriteria")
                    for _ in range(3):
                        db.attach_delegation_result(conn, "muse-b", "hasil")
                        task = db.evaluate_delegation(conn, task["id"], "rework", "kurang")
                    self.assertEqual(task["status"], "stuck")
                    # quota habis -> Smart Switch melewati akun itu
                    db.save_quota_snapshot(conn, "muse-b",
                                           "PLAN: Free\nWEEKLY_USED_PCT: 100\nWEEKLY_RESET: Dec 21")
                    self.assertIsNone(db.best_karyawan(conn, exclude_id="muse-a"))
                    # api key tier: read tidak cukup untuk generate
                    key = db.create_api_key(conn, "ro", "read")
                    self.assertIsNotNone(db.verify_api_key(conn, key["key"], "read"))
                    self.assertIsNone(db.verify_api_key(conn, key["key"], "generate"))
                    self.assertIsNone(db.verify_api_key(conn, "msk_salah", "read"))


class PaketFTests(unittest.TestCase):
    def test_pool_latency_morning(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "f.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: FakeClient(row["name"]))
                main.app.state.hub = hub
                with db.get_db() as conn:
                    for aid, name in (("muse-a", "A"), ("muse-b", "B")):
                        cipher = hub.secrets.encrypt("hatch_sess=s", f"acct:{aid}".encode())
                        db.upsert_account(conn, account_id=aid, name=name, ciphertext=cipher)
                    db.create_room(conn, "Grup", "group", ["muse-a", "muse-b"])
                    db.set_latency(conn, "muse-a", 377)
                    pool = db.pool_summary(conn)
                self.assertEqual(pool["total"], 2)
                self.assertEqual(pool["ready"], 2)
                self.assertEqual(pool["avg_latency_ms"], 377)
                with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    brief = client.post("/api/overnight-brief",
                                        json={"title": "Kerja semalam", "assignee_id": "muse-b"})
                    self.assertEqual(brief.status_code, 200, brief.text)
                    report = client.get("/api/morning-report").json()
                    self.assertGreaterEqual(report["running"] + report["review"], 1)
                    self.assertEqual(client.get("/api/pool").json()["pool"]["total"], 2)
                    dash = client.get("/api/dashboard").json()
                    self.assertIn("pool", dash)


class PaketGTests(unittest.TestCase):
    def test_setup_required_blocks_api(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "g.db"), \
                 patch.dict("os.environ", {}, clear=False):
                import os
                os.environ.pop("MAJELIS_ALLOW_NO_LOCK", None)
                try:
                    db.init_db()
                    with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                        status = client.get("/api/auth/status").json()
                        self.assertTrue(status["setup_required"])
                        self.assertEqual(client.get("/api/accounts").status_code, 428)
                        setup = client.post("/api/auth/setup", json={"password": "password-kuat"})
                        self.assertEqual(setup.status_code, 200, setup.text)
                        self.assertEqual(client.get("/api/accounts").status_code, 200)
                finally:
                    os.environ["MAJELIS_ALLOW_NO_LOCK"] = "1"

    def test_key_rotation_and_aad_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "g2.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: FakeClient(row["name"]))
                main.app.state.hub = hub
                cipher = hub.secrets.encrypt("hatch_sess=rahasia", b"acct:muse-a")
                with self.assertRaises(Exception) as _aad:  # AAD akun lain tidak bisa membuka
                    hub.secrets.decrypt(cipher, b"acct:muse-b")
                with db.get_db() as conn:
                    db.upsert_account(conn, account_id="muse-a", name="A", ciphertext=cipher)
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    self.assertEqual(client.post("/api/security/rotate-key").json()["accounts"], 1)
                with db.get_db() as conn:
                    row = conn.execute("SELECT encrypted_secret FROM accounts WHERE id='muse-a'").fetchone()
                self.assertEqual(hub.secrets.decrypt(bytes(row[0]), b"acct:muse-a"),
                                 "hatch_sess=rahasia")

    def test_setup_cannot_bypass_existing_lock(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "g3.db"), \
                 patch.dict("os.environ", {}, clear=False):
                import os
                os.environ.pop("MAJELIS_ALLOW_NO_LOCK", None)
                try:
                    db.init_db()
                    with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                        # First-time setup succeeds
                        self.assertEqual(client.post("/api/auth/setup", json={"password": "owner-secret-1"}).status_code, 200)
                        # Unauthenticated caller MUST NOT overwrite password via /api/auth/setup
                        client.cookies.clear()
                        hijack = client.post("/api/auth/setup", json={"password": "attacker-pw-99"})
                        self.assertEqual(hijack.status_code, 401)
                        # Original owner password still works and attacker password fails
                        self.assertEqual(client.post("/api/auth/login", json={"password": "attacker-pw-99"}).status_code, 401)
                        self.assertEqual(client.post("/api/auth/login", json={"password": "owner-secret-1"}).status_code, 200)
                        # Authenticated owner CAN change password
                        self.assertEqual(client.post("/api/auth/setup", json={"password": "owner-secret-2"}).status_code, 200)
                finally:
                    os.environ["MAJELIS_ALLOW_NO_LOCK"] = "1"

    def test_key_rotation_crash_recovery(self):
        from app.crypto import SecretStore
        with tempfile.TemporaryDirectory() as td:
            key_path = Path(td) / "secret.key"
            store = SecretStore(key_path)
            orig = store.encrypt("hatch_sess=crash-proof", b"acct:muse-x")
            # Simulate DB commit succeeded with rotated ciphertext, but process crashed before commit_rotation()
            rotated = store.rotate([("muse-x", orig)])
            self.assertTrue(key_path.with_suffix(".key.new").is_file())
            restarted = SecretStore(key_path)
            self.assertEqual(restarted.decrypt(rotated[0][1], b"acct:muse-x"), "hatch_sess=crash-proof")
            self.assertFalse(key_path.with_suffix(".key.new").is_file())


class QuotaDirectTests(unittest.TestCase):
    def test_quota_sync_endpoint_no_agent_message(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "q.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: FakeClient(row["name"]))
                cipher = hub.secrets.encrypt("hatch_sess=s", b"acct:muse-a")
                with db.get_db() as conn:
                    db.upsert_account(conn, account_id="muse-a", name="A", ciphertext=cipher)
                fake = {"plan": "Free", "weekly_used_pct": 100, "weekly_reset": "Dec 21",
                        "additional_used_pct": 7, "additional_left": "28B",
                        "additional_expiry": "Never expires"}
                with patch.object(main, "HUB", hub), \
                     patch("app.muse_client.fetch_usage_direct", return_value=fake), \
                     TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    r = client.post("/api/accounts/muse-a/quota-sync")
                    self.assertEqual(r.status_code, 200, r.text)
                    self.assertEqual(r.json()["quota"]["weekly_used_pct"], 100)
                with db.get_db() as conn:
                    msgs = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                self.assertEqual(msgs, 0)  # tidak ada prompt agent terkirim


class PaketHTests(unittest.TestCase):
    def test_attachment_dedup_by_hash(self):
        from app.attachments import AttachmentStore
        with tempfile.TemporaryDirectory() as td:
            store = AttachmentStore(Path(td))
            first = store.save("a.png", b"same-bytes")
            second = store.save("b.png", b"same-bytes")
            self.assertFalse(first["deduped"])
            self.assertTrue(second["deduped"])
            self.assertEqual(first["storage_rel"], second["storage_rel"])
            self.assertEqual(len(first["sha256"]), 64)


class ProxyPoolTests(unittest.TestCase):
    def test_pool_assign_one_ip_one_account(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "p.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: FakeClient(row["name"]))
                with db.get_db() as conn:
                    for aid in ("muse-a", "muse-b"):
                        db.upsert_account(conn, account_id=aid, name=aid,
                                          ciphertext=hub.secrets.encrypt("s", f"acct:{aid}".encode()))
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    pid = client.post("/api/proxies", json={
                        "label": "US-1", "url": "http://user:pass@us.example:8080"}).json()["id"]
                    listed = client.get("/api/proxies").json()
                    self.assertEqual(listed["proxies"][0]["region"], "US")
                    self.assertNotIn("pass", str(listed))  # url terenkripsi, tidak tampil
                    r = client.post("/api/accounts/muse-a/assign-proxy", json={"proxy_id": pid})
                    self.assertEqual(r.status_code, 200, r.text)
                    # pool habis untuk akun kedua
                    self.assertEqual(client.post("/api/accounts/muse-b/assign-proxy",
                                                 json={}).status_code, 409)
                    # public API never leaks proxy password
                    accts_api = client.get("/api/accounts").json()
                    self.assertNotIn("pass", str(accts_api))
                with db.get_db() as conn:
                    acct = db.get_account(conn, "muse-a")
                self.assertEqual(acct["proxy_url"], "http://***@us.example:8080")
                self.assertEqual(hub.resolve_proxy(acct), "http://user:pass@us.example:8080")


class AuditFase12Tests(unittest.TestCase):
    def test_sse_replay_and_csrf_cross_site(self):
        import asyncio as _a

        from app.events import EventBus
        bus = EventBus()
        bus.publish("x", {"n": 1})
        bus.publish("x", {"n": 2})
        async def first():
            gen = bus.subscribe(last_event_id=1)
            item = await gen.__anext__()
            await gen.aclose()
            return item
        async def fresh_has_no_stale_replay():
            gen = bus.subscribe(last_event_id=0)
            try:
                await _a.wait_for(gen.__anext__(), timeout=0.05)
                return False
            except _a.TimeoutError:
                return True
            finally:
                await gen.aclose()
        self.assertEqual(_a.run(first())["data"], {"n": 2})
        self.assertTrue(_a.run(fresh_has_no_stale_replay()))
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "c.db"):
                db.init_db()
                with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    r = client.post("/api/rooms", json={"name": "X", "member_ids": []},
                                    headers={"sec-fetch-site": "cross-site"})
                    self.assertEqual(r.status_code, 403)


class DeltaPromptTests(unittest.TestCase):
    def test_delta_only_new_since_own_reply(self):
        room = {"name": "Riset", "kind": "group", "brief": "", "members": []}
        member = {"id": "a1", "name": "Dr.Vro", "desk_role": "Strategis",
                  "muse_session_id": "sess-1"}
        history = [
            {"sender_id": "u", "sender_kind": "user", "sender_name": "Kamu",
             "content": "topik lama sekali", "status": "done"},
            {"sender_id": "a1", "sender_kind": "muse", "sender_name": "Dr.Vro",
             "content": "jawaban lama saya", "status": "done"},
            {"sender_id": "a2", "sender_kind": "muse", "sender_name": "Juubi-kun",
             "content": "ide baru dari Juubi", "status": "done"},
            {"sender_id": "a1", "sender_kind": "muse", "sender_name": "Dr.Vro",
             "content": "", "status": "streaming"},
        ]
        prompt = build_prompt(room, member, history, "lanjut", mode="discuss", round_idx=2)
        self.assertNotIn("topik lama sekali", prompt)
        self.assertNotIn("jawaban lama saya", prompt)
        self.assertIn("ide baru dari Juubi", prompt)

    def test_delete_attachment_respects_dedup_refcount(self):
        from app.attachments import AttachmentStore
        with tempfile.TemporaryDirectory() as td:
            store = AttachmentStore(Path(td) / "uploads")
            with patch.object(db, "DB_FILE", Path(td) / "del.db"), patch.object(main, "UPLOAD_STORE", store):
                db.init_db()
                hub = MuseHub(Path(td) / "k", attachment_store=store, client_factory=lambda row, _s: FakeClient(row["name"]))
                with db.get_db() as conn:
                    aid = db.upsert_account(conn, account_id="m1", name="M1",
                                            ciphertext=hub.secrets.encrypt("hatch_sess=1", b"acct:m1"))
                    rid = db.create_room(conn, "R1", "group", [aid])
                with patch.object(main, "HUB", hub), TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                    u1 = client.post(f"/api/rooms/{rid}/attachments", files={"file": ("a.txt", b"identical", "text/plain")}).json()["attachment"]
                    u2 = client.post(f"/api/rooms/{rid}/attachments", files={"file": ("b.txt", b"identical", "text/plain")}).json()["attachment"]
                    p = store.resolve_path(u1["storage_rel"])
                    self.assertTrue(p.is_file())
                    self.assertEqual(client.delete(f"/api/rooms/{rid}/attachments/{u1['id']}").status_code, 200)
                    self.assertTrue(p.is_file())  # masih dipakai u2
                    self.assertEqual(client.delete(f"/api/rooms/{rid}/attachments/{u2['id']}").status_code, 200)
                    self.assertFalse(p.is_file())  # refcount 0 -> file dihapus


class ReferralRememberAuditTests(unittest.TestCase):
    def test_parse_referral(self):
        from app.muse_client import parse_referral_payload
        self.assertEqual(parse_referral_payload(
            {"data": {"invite_code": "CII29K", "remaining_uses": 2}})["code"], "CII29K")
        self.assertIsNone(parse_referral_payload({"code": 123}))
        self.assertIsNone(parse_referral_payload(None))
        self.assertIsNone(parse_referral_payload({"unrelated": "x"}))

    def test_remember_device_ttl(self):
        from app.security import make_session_cookie, verify_session_cookie
        self.assertTrue(verify_session_cookie(make_session_cookie(30 * 24 * 3600)))
        self.assertFalse(verify_session_cookie(make_session_cookie(-10)))


class AvatarChoiceAuditTests(unittest.TestCase):
    def test_set_avatar_valid_only(self):
        with tempfile.TemporaryDirectory() as td, patch.object(db, "DB_FILE", Path(td) / "av.db"):
            db.init_db()
            with db.get_db() as conn:
                acct = db.upsert_account(conn, account_id=None, name="AvatarTest",
                                         ciphertext=b"x", avatar_style="cat")
                self.assertTrue(db.set_avatar(conn, acct, "dragon"))
                self.assertFalse(db.set_avatar(conn, acct, "hacker"))
                self.assertEqual(db.get_account(conn, acct)["avatar_style"], "dragon")


class CoordinationAuditTests(unittest.TestCase):
    def test_coordination_endpoint(self):
        with tempfile.TemporaryDirectory() as td, patch.object(db, "DB_FILE", Path(td) / "co.db"):
            db.init_db()
            with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                r = client.get("/api/coordination")
                self.assertEqual(r.status_code, 200)
                body = r.json()
                for key in ("rooms", "open_tasks", "pending_decisions", "dashboard"):
                    self.assertIn(key, body)
