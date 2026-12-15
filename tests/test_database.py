"""SQLite schema, persistence, and restart recovery tests."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import database as db
from app.crypto import SecretStore


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "majelis.db"
        self.patcher = patch.object(db, "DB_FILE", self.db_path)
        self.patcher.start()
        db.init_db()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def test_schema_seeds_seats_and_rooms(self):
        with db.get_db() as conn:
            seats = conn.execute("SELECT COUNT(*) FROM seats").fetchone()[0]
            rooms = db.get_all_rooms(conn)
            members = db.get_room_members(conn, "#umum")
            core = db.get_core_memory(conn)
        self.assertEqual(seats, 8)
        self.assertTrue(any(room["name"] == "#umum" for room in rooms))
        self.assertEqual(len(members), 8)
        self.assertEqual(core, "")

    def test_core_memory_update(self):
        with db.get_db() as conn:
            db.update_core_memory(conn, "Ini konteks pemilik.")
            self.assertEqual(db.get_core_memory(conn), "Ini konteks pemilik.")

    def test_room_memory_crud(self):
        with db.get_db() as conn:
            db.add_room_memory(conn, "#umum", "Catatan satu")
            notes = db.get_room_memory(conn, "#umum")
            self.assertEqual(len(notes), 1)
            self.assertTrue(db.delete_room_memory(conn, "#umum", notes[0]["id"]))
            self.assertEqual(db.get_room_memory(conn, "#umum"), [])

    def test_system_room_cannot_be_deleted(self):
        with db.get_db() as conn:
            self.assertFalse(db.delete_room(conn, "#umum"))
            db.create_room(conn, "Ruang Uji", ["muse", "gemini"])
            self.assertTrue(db.delete_room(conn, "Ruang Uji"))

    def test_messages_are_returned_in_chronological_order(self):
        with db.get_db() as conn:
            for text in ("satu", "dua", "tiga"):
                db.add_message(conn, "#umum", "owner", "Owner", text, "user")
            texts = [m["content"] for m in db.get_room_messages(conn, "#umum")]
        self.assertEqual(texts, ["satu", "dua", "tiga"])

    def test_provider_setting_stores_ciphertext_not_plaintext(self):
        secret = SecretStore(Path(self.tmp.name) / "secret.key")
        ciphertext = secret.encrypt("super-secret-key", b"muse")
        with db.get_db() as conn:
            db.set_provider_setting(conn, "muse", "http://127.0.0.1:18610/v1", "model-a", ciphertext, "••••", True)
            row = db.get_provider_setting(conn, "muse")
            listed = db.get_provider_settings(conn)
        self.assertNotIn("super-secret-key", bytes(row["encrypted_credential"]).decode("latin-1", "ignore"))
        self.assertEqual(secret.decrypt(bytes(row["encrypted_credential"]), b"muse"), "super-secret-key")
        self.assertNotIn("encrypted_credential", listed[0])

    def test_restart_marks_tasks_interrupted_without_replay(self):
        with db.get_db() as conn:
            task_id = db.create_task(conn, "#umum", "kerjaan berbayar", "auto")
            db.update_task_status(conn, task_id, "running")
            step_id = db.create_task_step(conn, task_id, "arya", "Arya")
            marked = db.mark_running_tasks_failed(conn)
            self.assertEqual(marked, 1)
            task = db.get_task(conn, task_id)
            steps = db.get_task_steps(conn, task_id)
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["error_message"], "interrupted_by_restart")
        self.assertEqual(steps[0]["status"], "failed")
        self.assertEqual(step_id, steps[0]["id"])

    def test_task_steps_are_ordered_and_unique(self):
        with db.get_db() as conn:
            task_id = db.create_task(conn, "#umum", "tes", "work")
            ids = [db.create_task_step(conn, task_id, "arya", "Arya") for _ in range(3)]
            steps = db.get_task_steps(conn, task_id)
        self.assertEqual([s["step_order"] for s in steps], [1, 2, 3])
        self.assertEqual(len(set(ids)), 3)

    def test_step_order_is_unique_per_task_not_globally(self):
        with db.get_db() as conn:
            first = db.create_task(conn, "#umum", "satu", "work")
            second = db.create_task(conn, "#umum", "dua", "work")
            db.create_task_step(conn, first, "arya", "Arya")
            db.create_task_step(conn, second, "arya", "Arya")
            self.assertEqual([s["step_order"] for s in db.get_task_steps(conn, second)], [1])

    def test_schema_version_and_session_columns(self):
        with db.get_db() as conn:
            version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
            session_cols = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)")}
            task_cols = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
        self.assertEqual(version, db.SCHEMA_VERSION)
        self.assertIn("expires_at", session_cols)
        self.assertIn("last_seen_at", session_cols)
        self.assertIn("deadline_at", task_cols)
        self.assertIn("classification_failed", task_cols)

    def test_wrong_aad_cannot_decrypt(self):
        secret = SecretStore(Path(self.tmp.name) / "secret.key")
        ciphertext = secret.encrypt("kunci", b"gemini")
        with self.assertRaises(Exception):
            secret.decrypt(ciphertext, b"muse")

    def test_delete_room_cleans_tasks_and_tool_requests(self):
        with db.get_db() as conn:
            db.create_room(conn, "Sementara", ["muse"])
            task_id = db.create_task(conn, "Sementara", "kerja", "auto")
            db.update_task_status(conn, task_id, "running")
            request_id = db.create_tool_request(
                conn, "Sementara", task_id, "Muse", "read", "proj", "a.txt"
            )
            self.assertTrue(db.delete_room(conn, "Sementara"))
            tasks = conn.execute("SELECT status, error_message FROM tasks WHERE id = ?", (task_id,)).fetchall()
            tools = conn.execute("SELECT id FROM tool_requests WHERE id = ?", (request_id,)).fetchall()
        self.assertEqual(tasks, [])
        self.assertEqual(tools, [])

    def test_duplicate_room_name_is_rejected(self):
        with db.get_db() as conn:
            db.create_room(conn, "Unik", ["muse"])
            with self.assertRaises(Exception):
                db.create_room(conn, "Unik", ["muse"])

    def test_cancel_task_preserves_old_artifacts(self):
        with db.get_db() as conn:
            task_id = db.create_task(conn, "#umum", "tes", "work")
            step_id = db.create_task_step(conn, task_id, "arya", "Arya")
            db.update_task_step(conn, step_id, status="completed", artifact="artefak-lama")
            self.assertTrue(db.cancel_task(conn, task_id))
            task = db.get_task(conn, task_id)
            step = db.get_task_steps(conn, task_id)[0]
        self.assertEqual(task["status"], "cancelled")
        self.assertEqual(step["artifact"], "artefak-lama")


if __name__ == "__main__":
    unittest.main()
