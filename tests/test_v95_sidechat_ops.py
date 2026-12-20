"""Unit tests for v9.5.0: protocol path fixes, sidechat delete/rename, isolated system sync session,
approval inbox unpacking, per-agent watchdog & dual-layer scheduler, and Kontrol Muse/Izin/Alat routes."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import db, main, resilience
from app.hub import MuseHub, SYSTEM_SESSION_TITLE
from app.muse_client import ROUTES, ReplyResult


class FakeV95Client:
    def __init__(self) -> None:
        self.sessions = [
            {"session_id": "main-1", "title": "Main chat", "is_primary": True, "pinned": False, "updated_at": 100},
            {"session_id": "side-1", "title": "Riset Lama", "is_primary": False, "pinned": False, "updated_at": 200},
        ]
        self.reply_calls: list[dict] = []
        self.deleted: list[str] = []
        self.renamed: list[tuple[str, str]] = []
        self.tasks = [{"job_id": "job-1", "name": "Cek Pagi", "status": "active", "schedule": "0 9 * * *"}]
        self.task_actions: list[tuple[str, str]] = []
        self.skills = [{"skill_id": "web-search", "name": "Web Search", "disabled": False}]
        self.goals = [{"id": "g-1", "title": "Launch v9.5", "status": "active"}]
        self.history_map: dict[str, list[dict]] = {
            "main-1": [{"id": "vm-1", "vm_seq": 1, "sender_kind": "muse", "sender_name": "Muse", "content": "Halo main"}],
        }

    def is_tunnel_open(self) -> bool:
        return True

    async def warm(self, session_id: str = "") -> bool:
        return True

    async def wake(self) -> tuple[bool, str]:
        return True, "awake"

    async def close(self) -> None:
        return None

    async def list_sessions(self) -> list[dict]:
        return list(self.sessions)

    async def create_side_chat(self, title: str = "") -> str:
        sid = f"sys-{len(self.sessions)}"
        self.sessions.append({"session_id": sid, "title": title or "Side chat", "is_primary": False, "pinned": False, "updated_at": 300})
        return sid

    async def rename_side_chat(self, session_id: str, title: str) -> dict:
        self.renamed.append((session_id, title))
        for s in self.sessions:
            if s["session_id"] == session_id:
                s["title"] = title
        return {"ok": True}

    async def delete_side_chat(self, session_id: str) -> dict:
        self.deleted.append(session_id)
        self.sessions = [s for s in self.sessions if s["session_id"] != session_id]
        return {"ok": True, "session_id": session_id, "mode": "delete"}

    async def fetch_session_history(self, session_id: str, **kwargs) -> list[dict]:
        return list(self.history_map.get(session_id, []))

    async def reply(self, prompt: str, *, session_id: str = "", room_title: str = "", **kwargs) -> ReplyResult:
        self.reply_calls.append({"prompt": prompt, "session_id": session_id, "room_title": room_title})
        if "[MAJELIS-QUOTA]" in prompt:
            return ReplyResult(
                ok=True,
                text="PLAN: Free\nWEEKLY_USED_PCT: 12%\nWEEKLY_RESET: Dec 28\nADDITIONAL_USED_PCT: 0%\nADDITIONAL_LEFT: 2B\nADDITIONAL_EXPIRY: -",
                session_id=session_id,
                baseline_seq=1,
            )
        if "[MAJELIS-REFERRAL]" in prompt:
            return ReplyResult(ok=True, text="CODE: ABCD1234\nUSES_LEFT: 3\nREWARD: 1B", session_id=session_id, baseline_seq=2)
        return ReplyResult(ok=True, text="OK isolated", session_id=session_id, baseline_seq=3)

    async def get_vm_health_bundle(self) -> dict:
        return {"health": {"ok": True, "cpu": "12%"}, "enrollment": {"enrolled": True}}

    async def get_permissions_full(self) -> dict:
        return {
            "permissions": {"hitl_mode": "balanced"},
            "approvals": {"pending_approvals": [{"approval_id": "ap-1", "host": "example.com", "path": "/ok", "purpose_summary": "Read"}]},
            "active": {"rules": [{"id": "r-1", "host": "example.com", "scope": "read"}]},
            "history": {"items": []},
        }

    async def revoke_permission(self, payload: dict) -> dict:
        return {"ok": True, "revoked": payload}

    async def reset_permissions(self) -> dict:
        return {"ok": True}

    async def list_vm_files(self, path: str = "") -> list[dict]:
        return [{"name": "2026-12-20.md", "type": "file"}]

    async def delete_vm_file(self, path: str) -> dict:
        return {"ok": True, "deleted": path}

    async def search_memory(self, query: str, limit: int = 12) -> dict:
        return {"results": [{"text": f"match: {query}"}]}

    async def consolidate_memory(self) -> dict:
        return {"ok": True}

    async def reindex_memory(self) -> dict:
        return {"ok": True}

    async def get_vm_activity(self, limit: int = 25) -> dict:
        return {"activity": [{"summary": "Checked email"}], "config": {"lang": "id"}}

    async def get_subagents_state(self) -> dict:
        return {"subagents": [{"id": "sub-1", "name": "Researcher", "status": "idle"}], "status": {"count": 1}}

    async def list_vm_skills(self) -> dict:
        return {"skills": self.skills}

    async def set_vm_skill_disabled(self, skill_id: str, disabled: bool) -> dict:
        for s in self.skills:
            if s["skill_id"] == skill_id:
                s["disabled"] = disabled
        return {"ok": True}

    async def list_vm_goals(self) -> dict:
        return {"goals": self.goals}

    async def delete_vm_goal(self, goal_id: str) -> dict:
        self.goals = [g for g in self.goals if g["id"] != goal_id]
        return {"ok": True}

    async def list_vm_tasks(self) -> dict:
        return {"tasks": self.tasks, "runs": [{"job_id": "job-1", "status": "ok"}]}

    async def act_vm_task(self, job_id: str, action: str) -> dict:
        self.task_actions.append((job_id, action))
        return {"ok": True}


class TestV95SidechatAndOps(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.key_path = Path(self.tmp.name) / "secret.key"
        self.orig_db = db.DB_FILE
        db.DB_FILE = self.db_path
        db.init_db()
        self.fake = FakeV95Client()
        self.hub = MuseHub(self.key_path, client_factory=lambda _row, _sec: self.fake)
        enc = self.hub.secrets.encrypt("hatch_sess=TESTCOOKIE123456", b"acct:a1")
        with db.get_db() as conn:
            db.upsert_account(
                conn,
                account_id="a1",
                name="Muse Alpha",
                ciphertext=enc,
                hint="TEST",
                color="#b8532f",
                desk_role="Agen",
                role_prompt="",
                avatar_style="cat",
            )
            self.rid = db.create_room(conn, "Muse Alpha", "direct", ["a1"], auto_mode="none")
            db.set_member_muse_session(conn, self.rid, "a1", "side-1")
            db.add_message(conn, self.rid, "user", "Kamu", "user", "Halo side-1", muse_session_id="side-1")
            db.add_message(conn, self.rid, "user", "Kamu", "user", "Halo main-1", muse_session_id="main-1")

    def _client(self) -> TestClient:
        return TestClient(main.app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"})

    def tearDown(self) -> None:
        db.DB_FILE = self.orig_db
        self.tmp.cleanup()

    def test_verified_protocol_routes_fixed(self) -> None:
        self.assertEqual(ROUTES["identity"]["path"], "/identity")
        self.assertEqual(ROUTES["goals.list"]["path"], "/goals")
        self.assertEqual(ROUTES["tasks.list"]["path"], "/tasks")
        self.assertEqual(ROUTES["skills.list"]["path"], "/skills")
        self.assertEqual(ROUTES["session.delete"]["path"], "/session/delete")
        self.assertEqual(ROUTES["session.rename"]["path"], "/session/rename")
        self.assertEqual(ROUTES["tasks.runs"]["path"], "/tasks/runs")
        self.assertEqual(ROUTES["egress.permissions.revoke"]["service"], 1)

    def test_sidechat_delete_protects_primary_and_switches_back(self) -> None:
        with mock.patch.object(main, "HUB", self.hub), mock.patch.dict("os.environ", {"MAJELIS_ALLOW_NO_LOCK": "1"}):
            with self._client() as client:
                # Primary Main chat must NOT be deleted
                r_prim = client.delete(f"/api/rooms/{self.rid}/sessions/main-1")
                self.assertEqual(r_prim.status_code, 400)
                # Active sidechat deleted -> auto switch back to main-1 and remove local side-1 msgs
                r_del = client.delete(f"/api/rooms/{self.rid}/sessions/side-1")
                self.assertEqual(r_del.status_code, 200)
                body = r_del.json()
                self.assertTrue(body["ok"])
                self.assertTrue(body["switched_to_primary"])
                self.assertEqual(body["active_session_id"], "main-1")
                self.assertIn("side-1", self.fake.deleted)
                with db.get_db() as conn:
                    msgs = db.list_messages(conn, self.rid, limit=50)
                    self.assertEqual([m["content"] for m in msgs], ["Halo main-1"])

    def test_isolated_system_session_reused_and_never_pollutes_main_chat(self) -> None:
        with mock.patch.object(main, "HUB", self.hub), mock.patch.dict("os.environ", {"MAJELIS_ALLOW_NO_LOCK": "1"}):
            with self._client() as client:
                # 1. Quota feature via /api/accounts/a1/feature
                r1 = client.post("/api/accounts/a1/feature", json={"action": "quota"})
                self.assertEqual(r1.status_code, 200)
                sid1 = r1.json()["system_session_id"]
                self.assertTrue(sid1)
                self.assertTrue(r1.json()["isolated"])
                # 2. Referral feature reuses the EXACT same system session
                r2 = client.post("/api/accounts/a1/feature", json={"action": "referral"})
                self.assertEqual(r2.status_code, 200)
                self.assertEqual(r2.json()["system_session_id"], sid1)
                # 3. Matrix bulk endpoint /usage/sync also reuses it
                r3 = client.post("/api/accounts/a1/usage/sync")
                self.assertEqual(r3.status_code, 200)
                self.assertEqual(r3.json()["system_session_id"], sid1)
                # Main room's active session AND message history remain completely untouched!
                with db.get_db() as conn:
                    room = db.get_room(conn, self.rid)
                    self.assertEqual(room["members"][0]["muse_session_id"], "side-1")
                    msgs = db.list_messages(conn, self.rid, limit=50)
                    self.assertEqual(len(msgs), 2)
                    self.assertFalse(any("[MAJELIS-" in m["content"] for m in msgs))
                    acct = db.get_account(conn, "a1")
                    self.assertEqual(acct["system_session_id"], sid1)
                    self.assertEqual(acct["referral_code"], "ABCD1234")
                # Listing direct sessions tags the system session cleanly
                r_list = client.get(f"/api/rooms/{self.rid}/sessions")
                self.assertEqual(r_list.status_code, 200)
                sys_item = next(s for s in r_list.json()["sessions"] if s["session_id"] == sid1)
                self.assertTrue(sys_item["is_system"])
                self.assertEqual(sys_item["title"], SYSTEM_SESSION_TITLE)

    def test_poll_quota_followup_uses_fetch_session_history(self) -> None:
        self.fake.history_map["sys-q"] = [
            {"id": "vm-10", "vm_seq": 10, "sender_kind": "muse", "content": "Checking status..."},
            {"id": "vm-11", "vm_seq": 11, "sender_kind": "muse", "content": "PLAN: Pro\nWEEKLY_USED_PCT: 20%\nWEEKLY_RESET: Jan 1\nADDITIONAL_USED_PCT: 0%\nADDITIONAL_LEFT: 1B\nADDITIONAL_EXPIRY: -"},
        ]
        found = asyncio.run(self.hub._poll_quota_followup(self.fake, "sys-q", baseline_seq=9, window_s=3.0))
        self.assertIn("PLAN: Pro", found)

    def test_approval_inbox_watchdog_scheduler_and_power_routes(self) -> None:
        with mock.patch.object(main, "HUB", self.hub), mock.patch.dict("os.environ", {"MAJELIS_ALLOW_NO_LOCK": "1"}):
            with self._client() as client:
                # Global approval inbox unpacks approvals.pending_approvals
                inbox = client.get("/api/approvals/pending")
                self.assertEqual(inbox.status_code, 200)
                self.assertEqual(inbox.json()["total"], 1)
                self.assertEqual(inbox.json()["items"][0]["approval_id"], "ap-1")
                # Watchdog endpoints
                self.assertEqual(client.get("/api/accounts/a1/watchdog").status_code, 200)
                chk = client.post("/api/accounts/a1/watchdog/check")
                self.assertEqual(chk.status_code, 200)
                self.assertEqual(chk.json()["vm_health"]["cpu"], "12%")
                with db.get_db() as conn:
                    resilience.record_failure(conn, "account", "a1", "401 unauthorized")
                rst = client.post("/api/accounts/a1/watchdog/reset")
                self.assertEqual(rst.status_code, 200)
                self.assertEqual(rst.json()["account_breaker"]["state"], "closed")
                self.assertTrue(client.post("/api/accounts/a1/watchdog/reconnect").json()["ok"])
                # Native VM tasks
                vt = client.get("/api/accounts/a1/vm-tasks")
                self.assertEqual(vt.status_code, 200)
                self.assertEqual(len(vt.json()["tasks"]), 1)
                self.assertEqual(client.post("/api/accounts/a1/vm-tasks/job-1/run").status_code, 200)
                self.assertEqual(self.fake.task_actions, [("job-1", "run")])
                # Per-agent local schedules + toggle
                sc = client.post("/api/accounts/a1/schedules", json={"name": "Pagi", "prompt": "Ringkas", "schedule_type": "daily", "time_hm": "08:00", "isolated": True})
                self.assertEqual(sc.status_code, 200)
                sid = sc.json()["id"]
                self.assertTrue(sc.json()["isolated"])
                self.assertEqual(len(client.get("/api/accounts/a1/schedules").json()["schedules"]), 1)
                self.assertFalse(client.patch(f"/api/schedules/{sid}/toggle", json={"enabled": False}).json()["enabled"])
                # Kontrol Muse & Izin/Alat extensions
                self.assertEqual(client.post("/api/accounts/a1/memory/search", json={"query": "halo"}).status_code, 200)
                self.assertEqual(client.post("/api/accounts/a1/memory/consolidate").status_code, 200)
                self.assertEqual(client.get("/api/accounts/a1/vm-activity").status_code, 200)
                self.assertEqual(client.get("/api/accounts/a1/subagents").status_code, 200)
                self.assertEqual(client.get("/api/accounts/a1/vm-files?path=memory").status_code, 200)
                # Core files must be blocked from DELETE
                self.assertEqual(client.delete("/api/accounts/a1/vm-file?path=SOUL.md").status_code, 422)
                self.assertEqual(client.delete("/api/accounts/a1/vm-file?path=memory/2026-12-20.md").status_code, 200)
                self.assertEqual(client.post("/api/accounts/a1/vm-skills/toggle", json={"skill_id": "web-search", "disabled": True}).status_code, 200)
                self.assertEqual(client.delete("/api/accounts/a1/vm-goals/g-1").status_code, 200)
                self.assertEqual(client.post("/api/accounts/a1/permissions/revoke", json={"rule_id": "r-1"}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
