"""Rhapsode on Muninn: the prompt fits the window, folds run in passes, NPCs keep
their pronouns in relationship text.

History used to be capped by message count only, so long replies could push a
prompt past the backend's window, and KoboldCPP cuts from the front: the world,
the characters, STORY SO FAR and the relationship block went first. A summary
backlog went to the model as one transcript, with the same risk to its
instructions.
"""
import asyncio
import unittest

from muninn import context, fold
from models.schema import Character, Message, Persona, Scenario, StorySession
from services import memory, pantheon, prompt_builder


def _session(n, words=300):
    sc = Scenario(characters=[Character(name="Hesk"), Character(name="Wren", is_player=True)])
    s = StorySession(scenario=sc, persona=Persona(name="Wren"))
    for i in range(n):
        s.messages.append(Message(role="player" if i % 2 == 0 else "narrator",
                                  content=f"turn {i} " + "word " * words))
    return s


class FitTest(unittest.TestCase):
    def test_long_history_is_trimmed_oldest_first_and_fits(self):
        s = _session(30)
        trimmed = []
        msgs = prompt_builder.build_messages(s, "", "continue", context_tokens=4096,
                                             reserve=context.reply_reserve(1400, 3), trimmed=trimmed)
        self.assertEqual(msgs[0]["role"], "system")
        self.assertIn("WORLD:", msgs[0]["content"])                    # system turn untouched
        self.assertGreater(trimmed[0], 0)
        used = sum(context.message_tokens(m) for m in msgs)
        self.assertLessEqual(used + context.reply_reserve(1400, 3), 4096)
        untrimmed = prompt_builder.build_messages(s, "", "continue")
        self.assertEqual(msgs[-1], untrimmed[-1])                      # newest turn kept

    def test_no_window_means_no_trimming(self):
        s = _session(30)
        self.assertEqual(prompt_builder.build_messages(s, "", "continue"),
                         prompt_builder.build_messages(s, "", "continue", context_tokens=0))


class FakeKobold:
    def __init__(self):
        self.prompts, self.stand_calls = [], 0

    async def generate_answer_full(self, prompt, params):
        self.prompts.append(prompt)
        return f"- pass {len(self.prompts)} notes.", False

    async def generate_answer(self, prompt, params):
        self.stand_calls += 1
        return "Where things stand: Wren is at the ford."


class FoldPassesTest(unittest.TestCase):
    def test_backlog_folds_in_several_passes_each_building_on_the_last(self):
        s = _session(60, words=400)
        kob = FakeKobold()
        window = 4096
        asyncio.run(memory.summarize(kob, s, context_tokens=window))
        self.assertGreater(len(kob.prompts), 1)
        budget = fold.fold_budget(window)
        for p in kob.prompts:
            transcript = p.split("New events to fold in:\n", 1)[1]
            self.assertLessEqual(len(transcript.rsplit("\n\nUpdated memory:", 1)[0]), budget)
        self.assertIn(f"- pass {len(kob.prompts) - 1} notes.", kob.prompts[-1])  # builds on the last
        self.assertEqual(kob.stand_calls, 1)                           # repair on the final pass only
        self.assertEqual(s.memory.last_summarized_index, 60 - memory.KEEP_RECENT)
        self.assertTrue(s.memory.summary.endswith("Where things stand: Wren is at the ford."))


class PronounTest(unittest.TestCase):
    def _block(self, **npc):
        hesk = Character(name="Hesk", **npc)
        sc = Scenario(characters=[hesk, Character(name="Wren", is_player=True)])
        s = StorySession(scenario=sc, persona=Persona(name="Wren"))
        from muninn.models import Relationship
        s.relationships = {hesk.id: Relationship(character_id=hesk.id, tension=10)}
        s.messages = [Message(role="narrator", content="Hesk waits by the fire.")]
        return prompt_builder.relationship_block(s, sc)

    def test_blank_pronouns_read_as_they_them(self):
        block = self._block()
        self.assertIn("they deflect, redirect, or turn it down in their own voice", block)
        self.assertNotIn(" she ", block)

    def test_npc_pronouns_are_used(self):
        self.assertIn("he deflects", self._block(pronouns="he/him"))

    def test_old_null_instruction_wording_is_gone(self):
        self.assertNotIn('willing up to "none"', self._block())

    def test_pantheon_import_fills_the_pronouns_field(self):
        out = pantheon.map_card({"name": "Rook", "pronouns": "he/him"}, None)
        self.assertEqual(out["pronouns"], "he/him")
        self.assertIn("Pronouns: he/him", out["description"])


if __name__ == "__main__":
    unittest.main()
