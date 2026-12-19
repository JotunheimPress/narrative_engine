"""NPC memory (muninn.episodic): moments from turns, notes from the memory job,
and both in the NPC's relationship line.

Relationships were numbers only: an NPC "trusted" the player without remembering
anything that earned it, and nothing an NPC saw was kept once the turn left the
verbatim window, except as the narrator's summary.
"""
import asyncio
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("RHAPSODE_DB", ":memory:")

import main  # noqa: E402
from models.schema import (  # noqa: E402
    Character, GenerateRequest, Message, Persona, Relationship, Scenario, StorySession,
)
from muninn import episodic  # noqa: E402
from services import memory, prompt_builder  # noqa: E402

REPLY = ("Mira squeezes Wren's hand. 'I'm here, and I'm not leaving.'\n\n"
         "Oswin keeps polishing the same cup, saying nothing.")


def _session():
    mira, oswin = Character(name="Mira"), Character(name="Oswin")
    sc = Scenario(characters=[mira, oswin, Character(name="Wren", is_player=True)])
    s = StorySession(scenario=sc, persona=Persona(name="Wren"))
    for c in (mira, oswin):
        s.relationships[c.id] = Relationship(character_id=c.id, affection=30, trust=30, tension=20)
    s.messages = [Message(role="narrator", content="Mira and Oswin wait in the cold inn.")]
    return s, mira, oswin


class Reads:
    answers = {"Mira": "affection", "Oswin": "neutral"}

    async def generate_answer(self, prompt, params):
        return self.answers[re.search(r"how (.+?) feels toward", prompt).group(1)]


class MomentTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in [
            mock.patch.object(main, "SESSIONS_DIR", Path(tmp.name)),
            mock.patch.object(main, "sessions", {}),
            mock.patch.object(main.kobold_client, "chat_generate_stream", self._stream),
            mock.patch.object(main.kobold_client, "generate_answer", Reads().generate_answer),
            mock.patch.object(main.memory, "needs_summary", lambda s: False),
            mock.patch.object(main.kobold_client, "context_limit", self._ctx),
        ]:
            p.start()
            self.addCleanup(p.stop)
        self.sess, self.mira, self.oswin = _session()
        await main._save_session(self.sess)

    async def _ctx(self):
        return 8192

    async def _stream(self, messages, params):
        self.prompts = getattr(self, "prompts", []) + [messages]
        yield REPLY

    async def turn(self, text):
        resp = await main.generate(GenerateRequest(session_id=self.sess.id, input_text=text))
        "".join([c if isinstance(c, str) else c.decode() async for c in resp.body_iterator])

    async def test_a_strong_read_is_a_moment_and_the_next_prompt_recalls_it(self):
        await self.turn("I tell Mira I'm afraid of what comes next.")
        mem = main.sessions[self.sess.id].npc_memory
        self.assertEqual(len(mem[self.mira.id].moments), 1)
        m = mem[self.mira.id].moments[0]
        self.assertEqual(m.said, "I tell Mira I'm afraid of what comes next.")
        self.assertTrue(m.shown.startswith("Mira squeezes Wren's hand."))
        self.assertNotIn(self.oswin.id, mem)                      # neutral: nothing to keep
        await self.turn("I look around.")
        system = self.prompts[-1][0]["content"]
        self.assertIn('A moment Mira remembers: Wren: "I tell Mira I\'m afraid', system)
        self.assertNotIn("Oswin remembers", system)


class FakeNotes:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    async def generate_answer(self, prompt, params):
        npc = re.search(r"write what (.+?) will remember", prompt).group(1)
        self.asked.append(npc)
        return self.answers.get(npc, "NONE")


class NotesTest(unittest.TestCase):
    def test_named_npcs_get_clean_notes_without_repeats(self):
        s, mira, oswin = _session()
        kob = FakeNotes({"Mira": "Here is what Mira remembers:\n- Wren paid Mira's debt to the guild.\n"
                                 "- Wren promised to return before winter.\n*I'll keep it short.*"})
        turns = [Message(role="player", content="I paid your debt, Mira."),
                 Message(role="narrator", content="Mira stares at the receipt.")]
        asyncio.run(memory.remember_npcs(kob, s, turns, "Wren"))
        self.assertEqual([n.text for n in s.npc_memory[mira.id].notes],
                         ["Wren paid Mira's debt to the guild.", "Wren promised to return before winter."])
        self.assertEqual(kob.asked, ["Mira"])                       # Oswin isn't in it
        asyncio.run(memory.remember_npcs(kob, s, turns, "Wren"))
        self.assertEqual(len(s.npc_memory[mira.id].notes), 2)      # no duplicates

    def test_extraction_is_shown_what_is_known_and_drops_junk_lines(self):
        """With only a few notes per pass, the model is shown what the NPC already knows so it
        doesn't spend them on repeats. Repeats it writes anyway are dropped in code;
        reasoning, tags and dialogue written as notes are filtered."""
        s, mira, _ = _session()
        episodic.add_notes(s.npc_memory.setdefault(mira.id, episodic.PersonMemory()),
                           ["Wren paid Mira's debt to the guild."])
        prompts = []

        class Kob:
            async def generate_answer(self, prompt, params):
                prompts.append(prompt)
                return ("- Wren paid Mira's debt to the guild.\n- Wren's sister Tamsin arrives in spring.\n"
                        "- These are all new facts not previously in the memory.\n- </assinking>\n"
                        "- Wren: \"Find her a room?\"")

        asyncio.run(memory.remember_npcs(Kob(), s, [Message(role="player", content="Mira, my "
                                                            "sister Tamsin comes in spring.")], "Wren"))
        self.assertIn("Already remembered (don't repeat):\n- Wren paid Mira's debt", prompts[0])
        self.assertEqual([n.text for n in s.npc_memory[mira.id].notes],
                         ["Wren paid Mira's debt to the guild.", "Wren's sister Tamsin arrives in spring."])

    def test_none_and_failures_add_nothing(self):
        s, mira, _ = _session()
        asyncio.run(memory.remember_npcs(FakeNotes({}), s,
                                         [Message(role="narrator", content="Mira nods.")], "Wren"))
        self.assertEqual(s.npc_memory[mira.id].notes, [])

    def test_each_npc_only_sees_the_turns_they_were_part_of(self):
        s, mira, oswin = _session()
        turns = [Message(role="narrator", content="Mira loses her footing at the ford."),
                 Message(role="player", content="I haul her out of the river."),
                 Message(role="narrator", content="Mira coughs, shaking. She goes to check the horses."),
                 Message(role="player", content="I tell the stranger we take the north road."),
                 Message(role="narrator", content="Oswin nods slowly. 'North road, then.'")]
        prompts = {}

        class Kob:
            async def generate_answer(self, prompt, params):
                prompts[prompt.split(" will remember", 1)[0].rsplit(" ", 1)[-1]] = prompt
                return "NONE"

        asyncio.run(memory.remember_npcs(Kob(), s, turns, "Wren"))
        self.assertIn("haul her out of the river", prompts["Mira"])
        self.assertNotIn("north road", prompts["Mira"])          # she'd gone to the horses
        self.assertIn("north road", prompts["Oswin"])
        self.assertNotIn("river", prompts["Oswin"])              # he wasn't at the ford

    def test_prompt_carries_notes_only_when_there_are_some(self):
        s, mira, _ = _session()
        self.assertNotIn("remembers about", prompt_builder.relationship_block(s, s.scenario))
        episodic.add_notes(s.npc_memory.setdefault(mira.id, episodic.PersonMemory()),
                           ["Wren paid Mira's debt"])
        self.assertIn("Mira remembers about Wren: Wren paid Mira's debt.",
                      prompt_builder.relationship_block(s, s.scenario))


class SummarizeExtractsTest(unittest.TestCase):
    def test_the_fold_writes_notes_for_npcs_in_the_folded_turns(self):
        class Kob:
            async def generate_answer_full(self, prompt, params):
                return "- Wren paid the guild.\nWhere things stand: the inn.", False

            async def generate_answer(self, prompt, params):
                if "will remember" in prompt:
                    return "- Wren paid Mira's debt to the guild."
                return "Where things stand: the inn."

        s, mira, oswin = _session()
        s.messages = [Message(role="player" if i % 2 == 0 else "narrator",
                              content="I pay your debt, Mira." if i == 0 else f"turn {i}")
                      for i in range(30)]
        asyncio.run(memory.summarize(Kob(), s))
        self.assertEqual([n.text for n in s.npc_memory[mira.id].notes],
                         ["Wren paid Mira's debt to the guild."])
        self.assertNotIn(oswin.id, s.npc_memory)


class JobMergeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in [mock.patch.object(main, "SESSIONS_DIR", Path(tmp.name)),
                  mock.patch.object(main, "sessions", {}),
                  mock.patch.object(main.kobold_client, "context_limit", self._ctx)]:
            p.start()
            self.addCleanup(p.stop)
        self.sess, self.mira, _ = _session()
        self.sess.messages += [Message(role="narrator", content=f"m{i}") for i in range(30)]
        await main._save_session(self.sess)

    async def _ctx(self):
        return 8192

    async def test_job_notes_and_a_turns_moment_both_survive(self):
        sid, mira = self.sess.id, self.mira.id

        async def summarize(kobold, session, context_tokens=None):
            # A turn lands while the job waits on the model: it records a moment.
            live = main.sessions[sid]
            live.npc_memory.setdefault(mira, episodic.PersonMemory()).moments.append(
                episodic.Moment(said="meanwhile"))
            session.memory.summary, session.memory.last_summarized_index = "S", 10
            episodic.add_notes(session.npc_memory.setdefault(mira, episodic.PersonMemory()),
                               ["Wren paid the debt"])

        with mock.patch.object(main.memory, "summarize", summarize):
            await main._maintain_memory(sid)
        mem = main.sessions[sid].npc_memory[mira]
        self.assertEqual([n.text for n in mem.notes], ["Wren paid the debt"])
        self.assertEqual([m.said for m in mem.moments], ["meanwhile"])

    async def test_clearing_the_story_clears_npc_memory(self):
        self.sess.npc_memory[self.mira.id] = episodic.PersonMemory(notes=[episodic.Note(text="x")])
        await main._save_session(self.sess)
        await main.clear_messages(self.sess.id)
        self.assertEqual(main.sessions[self.sess.id].npc_memory, {})


if __name__ == "__main__":
    unittest.main()
