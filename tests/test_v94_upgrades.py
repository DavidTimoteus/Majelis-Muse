"""Unit tests for v9.4.0: quota validation/recovery/totals, skill import/CRUD/VM plant, emoji reactions, parallel fan-out, room warm, and native name sync."""

from __future__ import annotations

import asyncio
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import db, hub as hub_mod, main, routes_workspace, security
from app.hub import MuseHub, extract_agent_react_tags
from app.muse_client import extract_native_agent_name, update_identity_md_name
from app.skill_import import parse_skill_upload, render_vm_skill_markdown, slugify_skill


class _SequentialCheckClient:
    def __init__(self, name: str, log: list[str] | None = None, prompts: dict[str, str] | None = None):
        self.name = name
        self._log = log if log is not None else []
        self._prompts = prompts if prompts is not None else {}
        self.warmed = False
        self.written: dict[str, str] = {}

    async def warm(self, session_id: str = "") -> bool:
        self.warmed = True
        return True

    async def write_vm_file(self, path: str, text: str, append: bool = False) -> dict:
        self.written[path] = text
        return {"ok": True}

    async def read_vm_file(self, path: str) -> str:
        return self.written.get(path, "")

    async def reply(self, prompt: str, **_kw):
        self._log.append(f"start:{self.name}")
        self._prompts[self.name] = prompt
        await asyncio.sleep(0.02)
        self._log.append(f"end:{self.name}")
        return SimpleNamespace(ok=True, text=f"Halo dari {self.name} [REACT:🔥]", error="", session_id=f"s-{self.name}", baseline_seq=1, media_refs=())


class V94UpgradesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_file = self.root / "musehub.db"
        self.key_file = self.root / "secret.key"
        self.key_file.write_bytes(os.urandom(32))
        self.p_db = patch.object(db, "DB_FILE", self.db_file)
        self.p_db.start()
        db.init_db()
        with db.get_db() as conn:
            db.kv_set(conn, security.LOCK_DISABLED_KV_KEY, "1")
        security.invalidate_lock_cache()

    def tearDown(self):
        security.invalidate_lock_cache()
        self.p_db.stop()
        self.tmp.cleanup()

    def test_quota_validation_recovery_and_totals(self):
        with db.get_db() as conn:
            db.upsert_account(conn, account_id="q1", name="MuseOne", ciphertext=b"1", enabled=1)
            db.upsert_account(conn, account_id="q2", name="MuseTwo", ciphertext=b"2", enabled=1)
            self.assertTrue(db.save_quota_snapshot(conn, "q1", "PLAN: Free\nWEEKLY_USED_PCT: 10%\nADDITIONAL_LEFT: 2B\n"))
            self.assertFalse(db.save_quota_snapshot(conn, "q1", "Aku akan cek kuota langganan Muse untukmu."))
            # Simulate legacy corrupted row forced into DB after a valid row
            self.assertTrue(db.save_quota_snapshot(conn, "q2", "PLAN: Free\nWEEKLY_USED_PCT: 5%\nADDITIONAL_LEFT: 1B\n"))
            db.save_quota_snapshot(conn, "q2", "Checking your Muse subscription status now.", force=True)
            db.record_usage(conn, "q1", "r1", 400, 800, ok=True)
            db.record_usage(conn, "q2", "r1", 200, 200, ok=True)
            accts = db.usage_summary(conn)
            totals = db.usage_totals(accts)
        q2 = next(a for a in accts if a["id"] == "q2")
        self.assertTrue(q2["quota_valid"])
        self.assertEqual(q2["quota"]["additional_left"], "1B")
        self.assertEqual(totals["total_est_tokens"], 400)
        self.assertEqual(totals["total_replies"], 2)
        self.assertIn("3B", totals["total_extra_label"])

        prose = db.parse_quota_report("Paket Pro, limit mingguan terpakai 22%, sisa bonus 1.5B, reset Dec 28.")
        self.assertTrue(db.is_valid_quota_report(prose, "Paket Pro..."))
        self.assertEqual(prose["weekly_used_pct"], 22.0)
        self.assertEqual(prose["additional_left"], "1.5B")

    def test_skill_import_crud_and_vm_render(self):
        md = b'---\nname: "QA Auditor"\ncategory: "qa"\ndesk_role: "QA Lead"\n---\nPeriksa semua bug sebelum rilis.\n'
        parsed_md = parse_skill_upload("SKILL.md", md)
        self.assertEqual(parsed_md[0]["name"], "QA Auditor")
        self.assertEqual(parsed_md[0]["category"], "qa")

        jraw = json.dumps([{"name": "S1", "role_prompt": "P1"}, {"name": "S2", "role_prompt": "P2"}]).encode("utf-8")
        self.assertEqual(len(parse_skill_upload("pack.json", jraw)), 2)

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../evil.md", "bad")
            zf.writestr("safe/SKILL.md", md.decode("utf-8"))
        z_items = parse_skill_upload("skills.zip", buf.getvalue())
        self.assertEqual(len(z_items), 1)
        self.assertEqual(slugify_skill("QA Auditor!"), "qa-auditor")
        self.assertIn('name: "QA Auditor"', render_vm_skill_markdown(z_items[0]))

        fake_hub = MuseHub(self.key_file, client_factory=lambda r, _s: _SequentialCheckClient(r["name"]))
        with db.get_db() as conn:
            db.upsert_account(conn, account_id="a1", name="Alpha", ciphertext=fake_hub.secrets.encrypt("hatch_sess=1", b"acct:a1"), enabled=1)
        with patch.object(routes_workspace, "_hub_getter", lambda: fake_hub), patch.object(main, "HUB", fake_hub):
            with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                imp = client.post("/api/skills/templates/import", files={"file": ("qa.md", md, "text/markdown")})
                self.assertEqual(imp.status_code, 200, imp.text)
                tid = imp.json()["templates"][0]["id"]
                upd = client.put(f"/api/skills/templates/{tid}", json={"name": "QA Pro", "category": "qa", "desk_role": "QA Lead", "role_prompt": "Audit ketat."})
                self.assertEqual(upd.status_code, 200, upd.text)
                blk = client.post(f"/api/skills/templates/{tid}/apply-bulk", json={"account_ids": ["a1"], "sync_vm": True})
                self.assertEqual(blk.status_code, 200, blk.text)
                self.assertEqual(blk.json()["vm_synced"], 1)
                self.assertEqual(client.delete(f"/api/skills/templates/{tid}").status_code, 200)

    def test_native_name_extraction_and_collision_safe_sync(self):
        self.assertEqual(extract_native_agent_name({"display_name": "Kiro"}), "Kiro")
        self.assertEqual(extract_native_agent_name({}, "- **Name:** Nova\n# Role"), "Nova")
        self.assertEqual(update_identity_md_name("- **Name:** Old\nBio", "NewName"), "- **Name:** NewName\nBio")

        with db.get_db() as conn:
            db.upsert_account(conn, account_id="u1", name="Muse", ciphertext=b"1", enabled=1)
            db.upsert_account(conn, account_id="u2", name="Temp", ciphertext=b"2", enabled=1)
            rid = db.create_room(conn, "Temp", "direct", ["u2"])
            changed, final = db.sync_account_name(conn, "u2", "Muse")
            room = db.get_room(conn, rid)
        self.assertTrue(changed)
        self.assertEqual(final, "Muse (2)")
        self.assertEqual(room["name"], "Muse (2)")

    def test_reaction_context_and_agent_react_tags(self):
        clean, emojis = extract_agent_react_tags("Siap bos! [REACT:🔥] [REACT:👍]")
        self.assertEqual(clean, "Siap bos!")
        self.assertEqual(emojis, ["🔥", "👍"])

        lines = hub_mod._build_delta_history_lines(
            {"id": "a1"},
            [{"sender_id": "user", "sender_kind": "user", "sender_name": "Kamu", "status": "done", "content": "Tes", "reactions": {"👍": ["user"]}}],
            "lanjut",
        )
        self.assertIn("{Reaksi: 👍(Kamu)}", lines[0])

        scheduled = []
        fake_hub = MuseHub(self.key_file)
        fake_hub.schedule_reaction_notice = lambda rid, mid, em: scheduled.append((rid, mid, em))
        with db.get_db() as conn:
            db.upsert_account(conn, account_id="a1", name="MuseOne", ciphertext=b"1", enabled=1)
            rid = db.create_room(conn, "MuseOne", "direct", ["a1"])
            msg = db.add_message(conn, rid, "a1", "MuseOne", "muse", "Jawaban awal")
        with patch.object(routes_workspace, "_hub_getter", lambda: fake_hub), patch.object(main, "HUB", fake_hub):
            with TestClient(main.app, base_url="http://127.0.0.1:8765") as client:
                r_add = client.post(f"/api/rooms/{rid}/messages/{msg['id']}/reactions", json={"emoji": "🔥", "notify_agent": True})
                self.assertEqual(r_add.status_code, 200)
                self.assertTrue(r_add.json()["notified_agent"])
                r_rem = client.post(f"/api/rooms/{rid}/messages/{msg['id']}/reactions", json={"emoji": "🔥", "notify_agent": True})
                self.assertFalse(r_rem.json()["notified_agent"])
        self.assertEqual(scheduled, [(rid, msg["id"], "🔥")])

    async def test_parallel_fanout_and_room_warm(self):
        order_log: list[str] = []
        prompts: dict[str, str] = {}
        fake_hub = MuseHub(self.key_file, client_factory=lambda r, _s: _SequentialCheckClient(r["name"], order_log, prompts))
        with db.get_db() as conn:
            for aid, name in (("p1", "Satu"), ("p2", "Dua")):
                db.upsert_account(conn, account_id=aid, name=name, ciphertext=fake_hub.secrets.encrypt("hatch_sess=1", f"acct:{aid}".encode()), enabled=1)
            rid = db.create_room(conn, "GrupBergantian", "group", ["p1", "p2"], auto_mode="all")

        warm_res = await fake_hub.warm_room(rid)
        self.assertTrue(warm_res["ok"])
        self.assertEqual(warm_res["warmed"], 2)

        # v9.8.0: group turns run strictly sequentially so Dua reads Satu's actual reply
        await fake_hub._run_turn_locked(rid, "Halo tim!", None, None)
        self.assertEqual(order_log, ["start:Satu", "end:Satu", "start:Dua", "end:Dua"])
        self.assertIn("Halo dari Satu", prompts["Dua"])
        await fake_hub.aclose()
