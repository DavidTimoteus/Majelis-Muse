"""Orchestration tests: routing, exact step order, failure propagation."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import database as db
from app.orchestration import RoomOrchestrator
from app.providers import ProviderResult


class FakeClient:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.calls: list[list[dict]] = []

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        if self.responses:
            return self.responses.pop(0)
        return ProviderResult.success("artefak-asli")

    async def list_models(self):
        return ProviderResult(ok=True, models=("model-a",))


class OrchestrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "orch.db"
        self.patcher = patch.object(db, "DB_FILE", self.db_path)
        self.patcher.start()
        db.init_db()

    def tearDown(self):
        self.patcher.stop()
        self.tmp.cleanup()

    def _task(self, text):
        with db.get_db() as conn:
            return db.create_task(conn, "#umum", text, "auto")

    async def _process(self, task_id, providers):
        with db.get_db() as conn:
            worker = RoomOrchestrator(conn, providers)
            return await worker.process_task(task_id), db.get_task(conn, task_id), db.get_task_steps(conn, task_id)

    async def test_direct_mention_calls_only_that_seat(self):
        muse, gemini = FakeClient(), FakeClient()
        task_id = self._task("@Arya tolong susun rencana")
        mode, task, steps = await self._process(task_id, {"muse": muse, "gemini": gemini})
        self.assertEqual(mode, "seat")
        self.assertEqual([step["seat_id"] for step in steps], ["arya"])
        self.assertEqual(task["status"], "completed")
        self.assertEqual(len(muse.calls), 1)
        self.assertNotIn("Klasifikasi pesan ini", muse.calls[0][-1]["content"])

    async def test_group_call_triggered_by_token_only(self):
        muse = FakeClient([ProviderResult.failure("gagal pada muse")])
        gemini = FakeClient()
        task_id = self._task("@semua diskusi")
        mode, task, steps = await self._process(task_id, {"muse": muse, "gemini": gemini})
        self.assertEqual(mode, "group_call")
        self.assertEqual(len(steps), 8)
        self.assertEqual(steps[0]["status"], "failed")
        self.assertEqual(steps[-1]["status"], "completed")
        self.assertEqual(task["status"], "completed")

    async def test_natural_phrase_is_not_group_call(self):
        muse = FakeClient([ProviderResult.success('{"mode":"casual"}'), ProviderResult.success("balasan")])
        task_id = self._task("panggil semua anggota")
        mode, _, steps = await self._process(task_id, {"muse": muse})
        self.assertEqual(mode, "casual")
        self.assertEqual(steps, [])

    async def test_exact_work_pipeline_order(self):
        muse = FakeClient([
            ProviderResult.success('{"mode":"work","visual":false}'),
            *[ProviderResult.success(f"artefak-{i}") for i in range(8)],
        ])
        gemini = FakeClient([ProviderResult.success("second-opinion")])
        task_id = self._task("selesaikan analisis dan bukti")
        mode, task, steps = await self._process(task_id, {"muse": muse, "gemini": gemini})
        self.assertEqual(mode, "work")
        self.assertEqual(
            [step["seat_id"] for step in steps],
            ["arya", "bayu", "darma", "bayu", "danu", "baskara", "gemini", "darma", "muse"],
        )
        self.assertEqual(task["status"], "completed")
        self.assertTrue(all(step["status"] == "completed" for step in steps))

    async def test_visual_flag_places_nara_after_danu(self):
        muse = FakeClient([
            ProviderResult.success('{"mode":"work","visual":true}'),
            *[ProviderResult.success(f"artefak-{i}") for i in range(9)],
        ])
        gemini = FakeClient()
        task_id = self._task("buat gambar dan desain visual")
        _, task, steps = await self._process(task_id, {"muse": muse, "gemini": gemini})
        order = [step["seat_id"] for step in steps]
        self.assertEqual(order.index("nara"), order.index("danu") + 1)
        self.assertLess(order.index("nara"), order.index("baskara"))
        self.assertEqual(task["status"], "completed")

    async def test_prior_artifact_enters_next_step_context(self):
        muse = FakeClient([
            ProviderResult.success('{"mode":"work","visual":false}'),
            *[ProviderResult.success(f"artefak-{i}") for i in range(8)],
        ])
        task_id = self._task("selesaikan tugas")
        _, _, steps = await self._process(task_id, {"muse": muse})
        last_call = muse.calls[-1][0]["content"]
        self.assertIn("ARTEFAK DARI LANGKAH SEBELUMNYA", last_call)
        self.assertIn("artefak-", last_call)

    async def test_required_failure_marks_task_failed(self):
        muse = FakeClient([
            ProviderResult.success('{"mode":"work","visual":false}'),
            ProviderResult.failure("muse-error-rahasia"),
        ])
        task_id = self._task("selesaikan tugas penting")
        _, task, steps = await self._process(task_id, {"muse": muse})
        self.assertEqual(task["status"], "failed")
        self.assertEqual(steps[-1]["status"], "failed")
        self.assertEqual(len(steps), 1)

    async def test_casual_creates_no_work_steps(self):
        muse = FakeClient([
            ProviderResult.success('{"mode":"casual","visual":false}'),
            ProviderResult.success("obrolan santai nyata"),
        ])
        task_id = self._task("halo semua, apa kabar")
        mode, task, steps = await self._process(task_id, {"muse": muse})
        self.assertEqual(mode, "casual")
        self.assertEqual(steps, [])
        self.assertEqual(task["status"], "completed")

    async def test_bad_classification_is_recorded_and_routes_casual(self):
        muse = FakeClient([
            ProviderResult.success("bukan json"),
            ProviderResult.success("balasan casual"),
        ])
        task_id = self._task("apakah ini kerjaan?")
        mode, task, _ = await self._process(task_id, {"muse": muse})
        self.assertEqual(mode, "casual")
        self.assertEqual(task["classification_failed"], 1)
        with db.get_db() as conn:
            messages = db.get_room_messages(conn, "#umum")
        self.assertTrue(any(m["kind"] == "system" for m in messages))

    async def test_disabled_gemini_is_visible_without_fallback(self):
        task_id = self._task("@Gemini pendapat kedua")
        mode, task, steps = await self._process(task_id, {"muse": FakeClient()})
        self.assertEqual(mode, "seat")
        self.assertEqual(task["status"], "completed")
        self.assertEqual(steps, [])
        with db.get_db() as conn:
            messages = db.get_room_messages(conn, "#umum")
        self.assertTrue(any("Gemini tidak aktif" in m["content"] for m in messages))
        self.assertFalse(any("placeholder" in m["content"] for m in messages))

    async def test_classification_provider_failure_is_not_fabricated(self):
        muse = FakeClient([ProviderResult.failure("network-down")])
        task_id = self._task("apakah ini kerjaan?")
        mode, task, steps = await self._process(task_id, {"muse": muse})
        self.assertEqual(mode, "failed")
        self.assertEqual(task["status"], "failed")
        self.assertEqual(steps, [])


if __name__ == "__main__":
    unittest.main()
