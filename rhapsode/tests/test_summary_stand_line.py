"""The rolling summary keeps its "Where things stand:" line when the cap cuts it.

The 400-token cap cut the closing stand line off, and the cut text was stored
as canon.
"""
import asyncio
import unittest

from models.schema import Message, Persona, StorySession
from services import memory


class FakeKobold:
    def __init__(self, fold, stand="Where things stand: Wren is at the ford with Tobin."):
        self.fold, self.stand, self.calls = fold, stand, []

    async def generate_answer_full(self, prompt, params):
        self.calls.append("fold")
        return self.fold

    async def generate_answer(self, prompt, params):
        self.calls.append("stand")
        return self.stand


def _summarize(kob, n=30):
    s = StorySession(persona=Persona(name="Wren"))
    for i in range(n):
        s.messages.append(Message(role="player" if i % 2 == 0 else "narrator", content=f"turn {i}"))
    asyncio.run(memory.summarize(kob, s))
    return s.memory


class StandLineTest(unittest.TestCase):
    def test_cut_off_summary_drops_the_half_line_and_gets_its_stand_line_back(self):
        kob = FakeKobold(("- Wren crossed the salt road.\n- Hesk lent 30 gold.\n- Unresolved: the bro", True))
        mem = _summarize(kob)
        self.assertEqual(mem.summary, "- Wren crossed the salt road.\n- Hesk lent 30 gold.\n"
                                      "Where things stand: Wren is at the ford with Tobin.")
        self.assertEqual(kob.calls, ["fold", "stand"])
        self.assertEqual(mem.last_summarized_index, 30 - memory.KEEP_RECENT)

    def test_complete_summary_keeps_one_stand_line_last_without_repair(self):
        kob = FakeKobold(("- Wren crossed the salt road.\nWhere things stand: camp at dusk.", False))
        mem = _summarize(kob)
        self.assertEqual(mem.summary, "- Wren crossed the salt road.\nWhere things stand: camp at dusk.")
        self.assertEqual(kob.calls, ["fold"])

    def test_failed_repair_still_stores_the_notes(self):
        kob = FakeKobold(("- Wren crossed the salt road.\n- Hesk lent", True), stand="")
        self.assertEqual(_summarize(kob).summary, "- Wren crossed the salt road.")


class OutputChecksTest(unittest.TestCase):
    """A planning preamble was being kept as canon."""

    def test_planning_preamble_is_not_stored(self):
        kob = FakeKobold(("The narrator has provided new events. I need to write these as compact "
                          "memory notes.\nI need to write these as compact notes:\n"
                          "- Wren crossed the salt road.\nWhere things stand: camp at dusk.", False))
        mem = _summarize(kob)
        self.assertEqual(mem.summary, "- Wren crossed the salt road.\nWhere things stand: camp at dusk.")

    def test_first_person_story_keeps_first_person_notes(self):
        from models.schema import Scenario
        kob = FakeKobold(("- I promised Hesk I would return by midwinter.\n"
                          "Where things stand: I am at the ford.", False))
        s = StorySession(persona=Persona(name="Wren"), scenario=Scenario())
        s.scenario.narrator.perspective = "first"
        for i in range(30):
            s.messages.append(Message(role="player" if i % 2 == 0 else "narrator", content=f"turn {i}"))
        asyncio.run(memory.summarize(kob, s))
        self.assertIn("- I promised Hesk I would return by midwinter.", s.memory.summary)


if __name__ == "__main__":
    unittest.main()
