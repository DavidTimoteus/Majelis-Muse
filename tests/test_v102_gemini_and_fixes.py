"""Tests for v10.2.0: duplicate DOM ID regression, Smart Auto-Approve v2,
Muse Network 1-pass retry & mixed-room filtering, Gemini API key connector,
exact usageMetadata tracking (RPM/TPM/RPD/PT reset/cost/429 failover), and VM vault sync.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app import db, gemini_client, gemini_db, main, muse_network, routes_gemini, routes_v1, security
from app.hub import MuseHub
from app.muse_client import MuseAccountClient


class TestV102AuditFixes(unittest.IsolatedAsyncioTestCase):
    def test_index_html_has_zero_duplicate_ids_and_single_muse_network(self) -> None:
        html = (Path(__file__).parent.parent / "app" / "static" / "index.html").read_text(encoding="utf-8")
        ids = re.findall(r'\bid="([^"]+)"', html)
        dups = {k: v for k, v in Counter(ids).items() if v > 1}
        self.assertEqual(dups, {}, f"Duplicate DOM IDs found in index.html: {dups}")
        self.assertEqual(html.count('id="museNetworkCard"'), 1)
        self.assertEqual(html.count('id="apiConnectorsMount"'), 1)

    def test_smart_auto_approve_v2_allows_read_only_and_blocks_writes_and_multi(self) -> None:
        c = MuseAccountClient("hatch_sess=ok", vm_id="vm-1")
        # Multi-item combined card MUST be skipped
        multi = {
            "approval_id": "a1", "host": "api.example.com",
            "purpose_summary": "Read calendar", "combined": True,
        }
        self.assertIsNone(c._is_safe_approval_row(multi, c.RISKY_KEYWORDS))
        # Read-only email check allowed as allow_once
        read_email = {
            "approval_id": "a2", "host": "mail.google.com", "method": "GET",
            "purpose_summary": "Read inbox email headers",
        }
        self.assertIsNotNone(c._is_safe_approval_row(read_email, c.RISKY_KEYWORDS))
        # Sending email MUST still be blocked
        send_email = {
            "approval_id": "a3", "host": "mail.google.com", "method": "POST",
            "purpose_summary": "Send email to client",
        }
        self.assertIsNone(c._is_safe_approval_row(send_email, c.RISKY_KEYWORDS))
        # Paying invoice MUST still be blocked even if read_only=True
        pay = {
            "approval_id": "a4", "host": "stripe.com", "method": "GET",
            "read_only": True, "purpose_summary": "Pay invoice #10",
        }
        self.assertIsNone(c._is_safe_approval_row(pay, c.RISKY_KEYWORDS))
        # Decision body always uses allow_once (never allow_always)
        body_item = c._approval_decision_body(read_email, c.RISKY_KEYWORDS)
        self.assertIsNotNone(body_item)
        self.assertEqual(body_item[1]["decision"], "allow_once")

    async def test_await_verified_pairing_retries_until_verified(self) -> None:
        calls = {"n": 0}

        class _Cli:
            async def call_peer_json(self, method, **_kw):
                if method == "peers.requests.confirm":
                    calls["n"] += 1
                    return {"state": "confirmed_local"}
                if method == "peers.list":
                    st = "verified" if calls["n"] >= 2 else "pending"
                    return {"items": [{"muse_id": "muse1b", "status": st}]}
                return {}

        with patch("asyncio.sleep", new=AsyncMock()):
            after = await muse_network._await_verified_pairing(_Cli(), _Cli(), "gen-1", "muse1b")
        self.assertIsNotNone(after)
        self.assertEqual(after["status"], "verified")
        self.assertEqual(calls["n"], 2)


class TestV102GeminiConnectorAndUsage(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_file = self.root / "v102.db"
        self.key_file = self.root / "secret.key"
        self.key_file.write_bytes(os.urandom(32))
        self.p_db = patch.object(db, "DB_FILE", self.db_file)
        self.p_db.start()
        db.init_db()
        with db.get_db() as conn:
            db.kv_set(conn, security.LOCK_DISABLED_KV_KEY, "1")
        security.invalidate_lock_cache()
        self.hub = MuseHub(self.key_file)

    def tearDown(self) -> None:
        security.invalidate_lock_cache()
        self.p_db.stop()
        self.tmp.cleanup()

    def test_pt_window_cost_and_error_forensics(self) -> None:
        win = gemini_client.pacific_day_window(1_798_500_000.0)
        self.assertRegex(win["date_pt"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertGreaterEqual(win["reset_in_seconds"], 0)
        self.assertIn("WIB", win["reset_label_wib"])
        self.assertEqual(gemini_client.estimate_gemini_cost_usd("free", "gemini-2.5-pro", 10_000, 5_000), 0.0)
        paid = gemini_client.estimate_gemini_cost_usd("tier1", "gemini-2.5-flash", 100_000, 10_000, thought_tokens=5_000, cached_tokens=20_000)
        self.assertGreater(paid, 0.0)

        err_json = json.dumps({
            "error": {
                "message": "Quota exceeded",
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}]},
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "45s"},
                ],
            }
        })
        parsed = gemini_client.parse_gemini_error(429, err_json)
        self.assertEqual(parsed["kind"], "rpd")
        self.assertEqual(parsed["retry_after_s"], 45.0)

    def test_connector_crud_usage_dashboard_vault_sync_and_v1_pool(self) -> None:
        fake_models = {"ok": True, "latency_ms": 110, "models": ["gemini-2.5-flash", "gemini-2.5-pro"], "error": None}
        with (
            patch.object(main, "HUB", self.hub),
            patch.object(routes_gemini, "_hub_getter", lambda: self.hub),
            patch.object(routes_v1, "_hub_getter", lambda: self.hub),
            patch.object(gemini_client, "list_gemini_models", return_value=fake_models),
        ):
            # Add one Muse account so we can test Vault injection
            with db.get_db() as conn:
                db.upsert_account(
                    conn, account_id="muse-v1", name="MuseHost", kind="muse",
                    ciphertext=self.hub.secrets.encrypt("hatch_sess=ok", b"acct:muse-v1"),
                    enabled=1,
                )
            client = TestClient(main.app, base_url="http://127.0.0.1:8765")
            r = client.post("/api/gemini/connectors", json={
                "label": "Gemini Flash A",
                "project_label": "proj-alpha",
                "tier": "tier1",
                "default_model": "gemini-2.5-flash",
                "api_key": "AIzaSyFAKE_SECRET_KEY_VALUE_123456",
                "as_agent": True,
            })
            self.assertEqual(r.status_code, 200, r.text)
            cid = r.json()["connector"]["id"]
            self.assertNotIn("AIzaSyFAKE_SECRET_KEY_VALUE_123456", r.text)
            self.assertNotIn("AIzaSyFAKE_SECRET_KEY_VALUE_123456", client.get("/api/gemini/connectors").text)
            self.assertNotIn("AIzaSyFAKE_SECRET_KEY_VALUE_123456", client.get("/api/accounts").text)

            # Set baseline & record exact usage
            self.assertEqual(client.post(f"/api/gemini/connectors/{cid}/baseline", json={"rpd_baseline": 7}).status_code, 200)
            with db.get_db() as conn:
                row = gemini_db.get_connector(conn, cid, include_secret=True)
            gemini_client.record_and_publish_gemini_result(
                row, "gemini-2.5-flash",
                {
                    "ok": True, "text": "ok", "status_code": 200, "duration_ms": 420,
                    "usage": {"prompt_tokens": 1200, "output_tokens": 300, "thought_tokens": 150, "cached_tokens": 400, "total_tokens": 1650},
                },
                source="chat",
            )
            dash = client.get("/api/gemini/connectors").json()
            conn_info = dash["connectors"][0]
            self.assertEqual(conn_info["rates"]["rpd_used"], 8)  # 1 event + 7 baseline
            self.assertEqual(conn_info["rates"]["rpm_used"], 1)
            self.assertEqual(conn_info["usage"]["today_pt"]["thought_tokens"], 150)
            self.assertEqual(conn_info["usage"]["today_pt"]["cached_tokens"], 400)
            self.assertGreater(conn_info["usage"]["today_pt"]["cost_usd"], 0.0)

            # Inject key into Muse VM vault
            self.hub.register_credential = AsyncMock(return_value={"ok": True})
            sv = client.post(f"/api/gemini/connectors/{cid}/sync-vault", json={"target_account_id": "muse-v1"})
            self.assertEqual(sv.status_code, 200)
            self.assertEqual(sv.json()["synced"], ["MuseHost"])
            self.hub.register_credential.assert_awaited_once()

            # /v1/models & /v1/chat/completions with gemini-pool
            with db.get_db() as conn:
                raw_api_key = db.create_api_key(conn, "test-key", "generate")["key"]
            models_resp = client.get("/v1/models", headers={"Authorization": f"Bearer {raw_api_key}"})
            self.assertIn("gemini-pool", [m["id"] for m in models_resp.json()["data"]])
            fake_gen = {
                "ok": True, "text": "Halo dari Gemini!", "status_code": 200, "duration_ms": 210,
                "usage": {"prompt_tokens": 20, "output_tokens": 10, "thought_tokens": 0, "cached_tokens": 0, "total_tokens": 30},
                "error": None,
            }
            with patch.object(gemini_client, "stream_gemini_generate", return_value=fake_gen):
                comp = client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": f"Bearer {raw_api_key}"},
                    json={"model": "gemini-pool", "messages": [{"role": "user", "content": "hi"}]},
                )
            self.assertEqual(comp.status_code, 200, comp.text)
            self.assertEqual(comp.json()["choices"][0]["message"]["content"], "Halo dari Gemini!")
            self.assertEqual(comp.json()["usage"]["total_tokens"], 30)

    def test_v102_static_assets_and_zero_innerhtml(self) -> None:
        root = Path(__file__).parent.parent
        pkg = json.loads((root / "desktop" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(pkg["version"], "10.2.1")
        static = root / "app" / "static"
        sw = (static / "sw.js").read_text(encoding="utf-8")
        self.assertIn("majelis-shell-v56", sw)
        self.assertIn("/static/gemini_ui.js", sw)
        for js in static.glob("*.js"):
            self.assertNotIn("inner" + "HTML", js.read_text(encoding="utf-8"), f"Unsafe markup in {js.name}")

    def test_gemini_advisor_reviewer_role_lock_and_join_room(self) -> None:
        from app import discussion
        from app.hub import plan_responders

        fake_models = {"ok": True, "latency_ms": 95, "models": ["gemini-2.5-flash"], "error": None}
        with (
            patch.object(main, "HUB", self.hub),
            patch.object(routes_gemini, "_hub_getter", lambda: self.hub),
            patch.object(gemini_client, "list_gemini_models", return_value=fake_models),
        ):
            with db.get_db() as conn:
                db.upsert_account(
                    conn, account_id="muse-1", name="MuseOne", kind="muse",
                    ciphertext=self.hub.secrets.encrypt("hatch_sess=ok", b"acct:muse-1"), enabled=1,
                )
                db.upsert_account(
                    conn, account_id="muse-2", name="MuseTwo", kind="muse",
                    ciphertext=self.hub.secrets.encrypt("hatch_sess=ok", b"acct:muse-2"), enabled=1,
                )
                gid = db.create_room(conn, "Tim Diskusi", "group", ["muse-1", "muse-2"], auto_mode="discuss")

            client = TestClient(main.app, base_url="http://127.0.0.1:8765")
            r_adv = client.post("/api/gemini/connectors", json={
                "label": "GemAdvisor", "api_key": "AIzaSyFAKE_ADVISOR_KEY_1234567890", "agent_duty": "advisor",
            })
            r_rev = client.post("/api/gemini/connectors", json={
                "label": "GemQC", "api_key": "AIzaSyFAKE_REVIEWER_KEY_1234567890", "agent_duty": "reviewer",
            })
            r_both = client.post("/api/gemini/connectors", json={
                "label": "GemBoth", "api_key": "AIzaSyFAKE_BOTH_KEY_1234567890", "agent_duty": "advisor_reviewer",
            })
            self.assertEqual(r_adv.status_code, 200, r_adv.text)
            self.assertEqual(r_rev.status_code, 200, r_rev.text)
            self.assertEqual(r_both.status_code, 200, r_both.text)
            adv_c = r_adv.json()["connector"]
            rev_c = r_rev.json()["connector"]
            both_c = r_both.json()["connector"]
            self.assertEqual(adv_c["agent_duty"], "advisor")
            self.assertEqual(rev_c["agent_duty"], "reviewer")
            self.assertEqual(both_c["agent_duty"], "advisor_reviewer")

            # Auto-created 1-on-1 consultation room exists for advisor
            with db.get_db() as conn:
                self.assertIsNotNone(db.find_direct_room(conn, adv_c["account_id"]))
                # reset_account_role preserves Gemini advisor/reviewer defaults instead of 'Agen Muse'
                self.assertTrue(db.reset_account_role(conn, rev_c["account_id"]))
                rev_acct = db.get_account(conn, rev_c["account_id"])
                self.assertEqual(rev_acct["desk_role"], "Penilai QC (Gemini)")
                # best_karyawan MUST skip Gemini accounts
                best = db.best_karyawan(conn, exclude_id="muse-1")
                self.assertEqual(best["id"], "muse-2")

            # Join all 3 Gemini connectors to group room via 1-click endpoint
            for cid in (adv_c["id"], rev_c["id"], both_c["id"]):
                jr = client.post(f"/api/gemini/connectors/{cid}/join-room", json={"room_id": gid})
                self.assertEqual(jr.status_code, 200, jr.text)

            with db.get_db() as conn:
                room = db.get_room(conn, gid)
            members = room["members"]

            # Hard-lock anti-executor: nomination, election, force_execute_room, failover
            self.assertIsNone(discussion.extract_executor_nomination("[EKSEKUTOR: @GemAdvisor]", members))
            self.assertIsNone(discussion.extract_executor_nomination("[EKSEKUTOR: @GemQC]", members))
            self.assertEqual(discussion.extract_executor_nomination("[EKSEKUTOR: @MuseOne]", members)["id"], "muse-1")
            adv_m = next(m for m in members if m["id"] == adv_c["account_id"])
            rev_m = next(m for m in members if m["id"] == rev_c["account_id"])
            both_m = next(m for m in members if m["id"] == both_c["account_id"])
            muse1 = next(m for m in members if m["id"] == "muse-1")
            self.assertIsNone(discussion.elect_single_executor([(muse1, adv_m), (muse1, rev_m)], members))
            self.assertEqual(discussion.elect_single_executor([(adv_m, muse1)], members)["id"], "muse-1")
            with self.assertRaises(ValueError):
                self.hub.force_execute_room(gid, adv_c["account_id"])
            self.assertEqual(self.hub._pick_failover_account("muse-1")["id"], "muse-2")

            # Duty-aware discussion scheduling: reviewer-only skipped in discuss, included when @mentioned
            plan_disc, _ = plan_responders(room, members, "Bahas strategi desain")
            disc_ids = {m["id"] for m, _r in plan_disc}
            self.assertIn(adv_c["account_id"], disc_ids)
            self.assertIn(both_c["account_id"], disc_ids)
            self.assertNotIn(rev_c["account_id"], disc_ids)
            plan_tag, mode_tag = plan_responders(room, members, "@GemQC cek hasil ini")
            self.assertEqual(mode_tag, "mention")
            self.assertEqual([m["id"] for m, _r in plan_tag], [rev_c["account_id"]])

            # QC review rules: advisor-only cannot review QC; Gemini reviewer triggers auto-revision
            self.assertFalse(discussion.can_review_qc(adv_m))
            self.assertTrue(discussion.can_review_qc(rev_m))
            self.assertTrue(discussion.can_review_qc(both_m))
            self.assertEqual(self.hub._reviewer_sort_key(rev_m), 0)
            self.assertEqual(self.hub._reviewer_sort_key(both_m), 1)
            self.assertEqual(self.hub._reviewer_sort_key(muse1), 2)
            should_rev, fb = discussion.needs_auto_revision([
                (muse1, "lolos", ""),
                (muse1, "lolos", ""),
                (rev_m, "revisi", "Teks judul kurang kontras"),
            ])
            self.assertTrue(should_rev)
            self.assertIn("Teks judul kurang kontras", fb)

            # Protocol prompt locks Gemini without VM & lists only VM executor candidates
            proto_gem = discussion.build_group_protocol_instruction(
                "discuss", 1, 2, member=adv_m, room_members=members, want_exec=True,
            )
            self.assertIn("BATAS PERAN GEMINI", proto_gem)
            self.assertIn("MuseOne, MuseTwo", proto_gem)
            self.assertNotIn("GemAdvisor", proto_gem.split("Kandidat eksekutor VM yang sah:")[1])

            # System instruction locks Gemini API client boundaries
            sys_inst = gemini_client.gemini_duty_meta("reviewer")["system_instruction"]
            self.assertIn("tanpa VM Linux sandbox", sys_inst)
            self.assertIn("VERDICT: LOLOS", sys_inst)


if __name__ == "__main__":
    unittest.main()
