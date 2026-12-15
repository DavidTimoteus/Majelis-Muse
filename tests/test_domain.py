"""Context assembly contract: ordering, artifacts, and hard budget."""

import unittest

from app.domain import CONTEXT_BUDGET, ContextBudgetExceeded, build_context


class ContextTests(unittest.TestCase):
    def test_order_is_core_persona_memory_transcript_prompt(self):
        messages = build_context(
            core_memory="INTI",
            persona="PERSONA",
            room_memory=["CATATAN"],
            transcript=[{"role": "user", "content": "LAMA"}],
            user_text="BARU",
        )
        system = messages[0]["content"]
        self.assertLess(system.index("INTI"), system.index("PERSONA"))
        self.assertLess(system.index("PERSONA"), system.index("CATATAN"))
        self.assertEqual(messages[-1]["content"], "BARU")

    def test_artifacts_are_included(self):
        messages = build_context("", "P", [], [], "prompt", artifacts=["HASIL SATU"])
        self.assertIn("HASIL SATU", messages[0]["content"])

    def test_oldest_transcript_is_trimmed_first(self):
        transcript = [{"role": "assistant", "content": "X" * 9000} for _ in range(4)]
        messages = build_context("", "P", [], transcript, "prompt", budget=12_000)
        self.assertLessEqual(sum(len(m["content"]) for m in messages), 12_000)
        self.assertEqual(messages[-1]["content"], "prompt")

    def test_core_and_prompt_over_budget_raise_without_provider_call(self):
        with self.assertRaises(ContextBudgetExceeded):
            build_context("I" * 9000, "P", [], [], "X" * 12000, budget=1000)

    def test_default_budget_is_24000(self):
        self.assertEqual(CONTEXT_BUDGET, 24_000)


if __name__ == "__main__":
    unittest.main()
