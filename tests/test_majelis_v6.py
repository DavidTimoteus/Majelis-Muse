"""Majelis v6 deliberation: phases, synthesis parsing, decision approval gate."""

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
from app.db import decision_next_step_titles
from app.hub import MuseHub, build_prompt, parse_synthesis, plan_responders
from app.muse_client import ReplyResult


class PlanAndParseTests(unittest.TestCase):
    def test_majelis_plan_three_phases(self):
        room = {"kind": "group", "auto_mode": "majelis"}
        members = [{"id": "a", "name": "A", "enabled": 1}, {"id": "b", "name": "B", "enabled": 1}]
        plan, mode = plan_responders(room, members, "bahas ini")
        self.assertEqual(mode, "majelis")
        self.assertEqual([(m["id"], r) for m, r in plan],
                         [("a", 1), ("b", 1), ("a", 2), ("b", 2), ("a", 3)])
        plan1, _ = plan_responders(room, members[:1], "bahas")
        self.assertEqual([(m["id"], r) for m, r in plan1], [("a", 1), ("a", 3)])

    def test_phase_prompts_and_no_execute(self):
        room = {"name": "R", "kind": "group", "brief": "", "members": []}
        member = {"name": "A", "desk_role": "Dev", "role_prompt": ""}
        for rnd, marker in ((1, "USULAN"), (2, "KRITIK"), (3, "SINTESIS")):
            prompt = build_prompt(room, member, [], "topik", mode="majelis", round_idx=rnd)
            self.assertIn(marker, prompt)
            self.assertIn("Jangan mengeksekusi", prompt)

    def test_synthesizer_choice_and_budget(self):
        members = [{"id": "a", "name": "A", "enabled": 1},
                   {"id": "b", "name": "B", "enabled": 1},
                   {"id": "c", "name": "C", "enabled": 1}]
        room = {"kind": "group", "auto_mode": "majelis", "synthesizer_id": "c", "majelis_budget": 0}
        plan, _ = plan_responders(room, members, "x")
        self.assertEqual(len(plan), 7)
        self.assertEqual(plan[-1][0]["id"], "c")
        lean, _ = plan_responders({**room, "majelis_budget": 4}, members, "x")
        self.assertEqual([(m["id"], r) for m, r in lean],
                         [("a", 1), ("b", 1), ("c", 1), ("c", 3)])
        mini, _ = plan_responders({**room, "majelis_budget": 2}, members, "x")
        self.assertEqual([(m["id"], r) for m, r in mini], [("a", 1), ("c", 3)])
        from app.hub import majelis_estimate
        self.assertEqual(majelis_estimate(room, members)["replies"], 7)
        self.assertEqual(majelis_estimate({**room, "majelis_budget": 4}, members)["phases"],
                         ["Usulan", "Sintesis"])

    def test_dissent_parse(self):
        parsed = parse_synthesis("## Keputusan\nB.\n## Disent\nA menolak: risiko X.")
        self.assertEqual(parsed["disent"], "A menolak: risiko X.")

    def test_next_step_titles(self):
        self.assertEqual(decision_next_step_titles("- A\n* B\n3. C\nTidak ada\n"),
                         ["A", "B", "C"])
        self.assertEqual(decision_next_step_titles("Tidak ada"), [])

    def test_parse_synthesis(self):
        parsed = parse_synthesis(
            "## Keputusan\nPakai opsi B.\n## Pertanyaan Terbuka\nBudget?\n## Langkah Berikutnya\nBuat PR."
        )
        self.assertEqual(parsed["keputusan"], "Pakai opsi B.")
        self.assertEqual(parsed["pertanyaan"], "Budget?")
        self.assertEqual(parsed["langkah"], "Buat PR.")
        fallback = parse_synthesis("tanpa format")
        self.assertEqual(fallback["keputusan"], "tanpa format")


class FakeSynthesisClient:
    def __init__(self, name):
        self.name = name
        self.calls = 0

    async def reply(self, prompt, **kwargs):
        self.calls += 1
        if "SINTESIS" in prompt:
            text = "## Keputusan\nJalan opsi B.\n## Pertanyaan Terbuka\nTidak ada\n## Langkah Berikutnya\nEksekusi B."
        elif "KRITIK" in prompt:
            text = f"Kritik {self.name}"
        else:
            text = f"Usulan {self.name}"
        return ReplyResult(ok=True, text=text, session_id=f"s-{self.name}")

    async def close(self):
        pass


class DeliberationFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_majelis_records_proposed_decision_then_approval_gate(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(db, "DB_FILE", Path(td) / "v6.db"):
                db.init_db()
                hub = MuseHub(Path(td) / "k", client_factory=lambda row, _s: FakeSynthesisClient(row["name"]))
                ids = []
                with db.get_db() as conn:
                    for name in ("A", "B"):
                        cipher = hub.secrets.encrypt("hatch_sess=s", f"acct:muse-{name}".encode())
                        ids.append(db.upsert_account(conn, account_id=f"muse-{name}", name=name, ciphertext=cipher))
                    rid = db.create_room(conn, "Majelis", "group", ids, auto_mode="majelis")
                hub.submit_user_message(rid, "Pilih opsi A atau B?")
                await hub._tasks[rid]
                with db.get_db() as conn:
                    decisions = db.list_decisions(conn, rid)
                    msgs = db.list_messages(conn, rid, limit=50)
                self.assertEqual(len(decisions), 1)
                self.assertEqual(decisions[0]["status"], "proposed")
                self.assertIn("opsi B", decisions[0]["content"])
                self.assertEqual(decisions[0]["next_steps"], "Eksekusi B.")
                replies = [m for m in msgs if m["sender_kind"] == "muse"]
                self.assertEqual(len(replies), 5)  # 2 usulan + 2 kritik + 1 sintesis
                with db.get_db() as conn:
                    approved = db.decide(conn, rid, decisions[0]["id"], "approved")
                    again = db.decide(conn, rid, decisions[0]["id"], "rejected")
                self.assertEqual(approved["status"], "approved")
                self.assertIsNone(again)  # gate: decided once only
                await hub.aclose()


class DecisionApiTests(unittest.TestCase):
    def test_decision_api_scope_and_conflict(self):
        with tempfile.TemporaryDirectory() as td:
            store = AttachmentStore(Path(td) / "up")
            hub = MuseHub(Path(td) / "k", attachment_store=store, client_factory=lambda r, _s: None)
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
                    r = client.post("/api/rooms", json={"name": "R", "member_ids": [aid], "auto_mode": "majelis"})
                    self.assertEqual(r.status_code, 200, r.text)
                    rid = r.json()["room"]["id"]
                    with db.get_db() as conn:
                        d = db.create_decision(conn, rid, title="T", content="C")
                    self.assertEqual(len(client.get(f"/api/rooms/{rid}/decisions").json()["decisions"]), 1)
                    with db.get_db() as conn:
                        d2 = db.create_decision(conn, rid, title="T2", content="C2",
                                                next_steps="- Langkah satu\n2. Langkah dua\nTidak ada",
                                                source_sender="A")
                    ok = client.post(f"/api/rooms/{rid}/decisions/{d2['id']}/approve")
                    self.assertEqual(ok.json()["decision"]["status"], "approved")
                    self.assertEqual([t["title"] for t in ok.json()["tasks_created"]],
                                     ["Langkah satu", "Langkah dua"])
                    self.assertEqual(ok.json()["tasks_created"][0]["assignee_id"], aid)
                    ok = client.post(f"/api/rooms/{rid}/decisions/{d['id']}/approve")
                    self.assertEqual(ok.json()["decision"]["status"], "approved")
                    self.assertEqual([t["title"] for t in ok.json()["tasks_created"]], ["T"])
                    conflict = client.post(f"/api/rooms/{rid}/decisions/{d['id']}/reject")
                    self.assertEqual(conflict.status_code, 409)
                    upd = client.put(f"/api/rooms/{rid}", json={"synthesizer_id": aid, "majelis_budget": 3})
                    self.assertEqual(upd.json()["room"]["synthesizer_id"], aid)
                    self.assertEqual(upd.json()["room"]["majelis_budget"], 3)
                    html = client.get("/").text
                    self.assertIn("Majelis 3 Fase", html)
                    self.assertIn("decisionList", html)
            finally:
                for p in reversed(patchers):
                    p.stop()


if __name__ == "__main__":
    unittest.main()
