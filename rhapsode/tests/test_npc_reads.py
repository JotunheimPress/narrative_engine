"""Per-NPC emotion reads: each NPC the reply is about gets their own read of how
they feel toward the player, and NPCs not in the reply don't move.

One read of the whole reply used to move every NPC in the scene the same way: an
ally comforting the player and a villain gloating could never diverge, and NPCs
named a few turns earlier moved with them.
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
    Character, GenerateRequest, Message, Persona, Relationship, Scenario, StoryMode, StorySession,
)
from services import emotions  # noqa: E402

REPLY = ("Lord Ashcombe laughs and leans forward. 'They hang at dawn, little hero.'\n\n"
         "Mira squeezes Wren's hand. 'I'm here. We'll find another way.'")


def _session(names, mode=StoryMode.ADVENTURE):
    chars = [Character(name=n) for n in names] + [Character(name="Wren", is_player=True)]
    s = StorySession(mode=mode, scenario=Scenario(characters=chars), persona=Persona(name="Wren"))
    for c in chars[:-1]:
        s.relationships[c.id] = Relationship(character_id=c.id, affection=30, trust=30, tension=20)
    return s, {c.name: c.id for c in chars}


class ReactingTest(unittest.TestCase):
    def test_only_npcs_named_in_the_reply_in_order_of_mention(self):
        s, ids = _session(["Mira", "Lord Ashcombe", "Oswin"])
        self.assertEqual(emotions.reacting_npcs(s, REPLY), [ids["Lord Ashcombe"], ids["Mira"]])

    def test_whole_words_and_titles(self):
        s, ids = _session(["Al", "Sir Gareth", "Ed"])
        self.assertEqual(emotions.reacting_npcs(s, "I also feel tired near the Alder."), [])
        self.assertEqual(emotions.reacting_npcs(s, "Gareth nods. Al grins."),
                         [ids["Sir Gareth"], ids["Al"]])

    def test_cap(self):
        s, ids = _session(["Ana", "Bram", "Cole", "Dain"])
        got = emotions.reacting_npcs(s, "Dain, Cole, Bram and Ana all turn.")
        self.assertEqual(got, [ids["Dain"], ids["Cole"], ids["Bram"]])

    def test_chat_mode_always_reads_the_chat_character(self):
        s, ids = _session(["Lyria", "Hesk"], mode=StoryMode.CHAT)
        self.assertEqual(emotions.reacting_npcs(s, "'Of course,' she says, smiling."), [ids["Lyria"]])

    def test_one_npc_scene_reads_that_npc_unnamed(self):
        s, ids = _session(["Lyria"])
        self.assertEqual(emotions.reacting_npcs(s, "She pulls away, frowning."), [ids["Lyria"]])
        s2, _ = _session(["Lyria", "Hesk"])
        self.assertEqual(emotions.reacting_npcs(s2, "She pulls away, frowning."), [])


class FakeKobold:
    """Answers each read by the NPC it asks about."""
    answers = {"Mira": "affection", "Lord Ashcombe": "contempt"}

    def __init__(self):
        self.asked = []

    async def generate_answer(self, prompt, params):
        npc = re.search(r"how (.+?) feels toward", prompt).group(1)
        self.asked.append(npc)
        return self.answers.get(npc, "neutral")


class ReadTest(unittest.TestCase):
    def test_each_npc_read_separately_and_synonyms_mapped(self):
        s, ids = _session(["Mira", "Lord Ashcombe", "Oswin"])
        kob = FakeKobold()
        reads = asyncio.run(emotions.read_npcs(kob, s, REPLY))
        self.assertEqual(reads, {ids["Lord Ashcombe"]: "disgust", ids["Mira"]: "caring"})
        self.assertEqual(kob.asked, ["Lord Ashcombe", "Mira"])        # Oswin isn't asked


class GenerateTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.kob = FakeKobold()
        for p in [
            mock.patch.object(main, "SESSIONS_DIR", Path(tmp.name)),
            mock.patch.object(main, "sessions", {}),
            mock.patch.object(main.kobold_client, "chat_generate_stream", self._stream),
            mock.patch.object(main.kobold_client, "generate_answer", self.kob.generate_answer),
            mock.patch.object(main.memory, "needs_summary", lambda s: False),
            mock.patch.object(main.kobold_client, "context_limit", self._context_limit),
        ]:
            p.start()
            self.addCleanup(p.stop)
        self.sess, self.ids = _session(["Mira", "Lord Ashcombe", "Oswin"])
        self.sess.messages = [Message(role="narrator", content="Oswin bars the door. Mira and "
                                      "Lord Ashcombe face each other across the hall.")]
        await main._save_session(self.sess)

    async def _context_limit(self):
        return 8192

    async def _stream(self, messages, params):
        yield REPLY

    async def test_ally_and_villain_diverge_and_the_absent_npc_stays(self):
        resp = await main.generate(GenerateRequest(session_id=self.sess.id, input_text="I demand the prisoners."))
        "".join([c if isinstance(c, str) else c.decode() async for c in resp.body_iterator])
        rels = main.sessions[self.sess.id].relationships
        mira, lord, oswin = (rels[self.ids[n]] for n in ("Mira", "Lord Ashcombe", "Oswin"))
        self.assertGreater(mira.affection, 30)
        self.assertGreater(mira.trust, 30)
        self.assertLess(lord.affection, 30)
        self.assertGreater(lord.tension, 20)
        self.assertEqual((oswin.affection, oswin.trust, oswin.tension), (30, 30, 20))


if __name__ == "__main__":
    unittest.main()
