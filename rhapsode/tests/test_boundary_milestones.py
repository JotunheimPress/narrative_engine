"""The boundary note and milestones (muninn.relationship), adapted to a cast.

The boundary note restates an NPC's physical limit after the history, where a
small model weighs it most (in Pantheon the limit was ignored until it moved
there). It is gated, so a reminder about kissing does not trail every battle:
only NPCs whose intimacy has begun, whose attraction is notable, or whom the
player's message reaches for get it. Milestones are one-time: a notice in the
`done` event and a beat added to that NPC's relationship line on their next
scene, recorded on the relationship so they never fire twice.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("RHAPSODE_DB", ":memory:")

import main  # noqa: E402
from models.schema import (  # noqa: E402
    Character, GenerateRequest, Message, Persona, Relationship, Scenario, StorySession,
)
from muninn import context  # noqa: E402
from services import prompt_builder as PB  # noqa: E402


def _scene(hesk_rel=None, ivo_rel=None, player_says="I look around the market."):
    hesk, ivo = Character(name="Hesk", pronouns="he/him"), Character(name="Ivo")
    sc = Scenario(characters=[hesk, ivo, Character(name="Wren", is_player=True)])
    s = StorySession(scenario=sc, persona=Persona(name="Wren"))
    s.relationships = {hesk.id: hesk_rel or Relationship(character_id=hesk.id, affection=30),
                       ivo.id: ivo_rel or Relationship(character_id=ivo.id, affection=30)}
    s.messages = [Message(role="narrator", content="Hesk and Ivo haggle over salt."),
                  Message(role="player", content=player_says)]
    return s, hesk, ivo


def _tail(s, player_says):
    msgs = PB.build_messages(s, player_says, "do")
    return msgs[-1]["content"] if msgs[-1]["role"] == "system" else ""


class BoundaryGateTest(unittest.TestCase):
    def test_no_note_in_an_ordinary_scene(self):
        s, *_ = _scene()
        self.assertEqual(_tail(s, "I look around the market."), "")

    def test_player_reaching_for_intimacy_gets_the_note(self):
        s, *_ = _scene(player_says="I lean in and kiss Hesk.")
        tail = _tail(s, "I lean in and kiss Hesk.")
        self.assertTrue(tail.startswith("[Boundary reminder] "))
        self.assertIn("Hesk is not physically intimate with Wren right now", tail)
        self.assertIn("he does NOT reciprocate", tail)
        self.assertEqual(tail.count("Turning something down"), 1)      # sanction said once

    def test_begun_intimacy_or_attraction_gets_the_note_unprompted(self):
        s, hesk, ivo = _scene(hesk_rel=Relationship(physical_willingness=30, trust=40),
                              ivo_rel=Relationship(attraction=55))
        tail = _tail(s, "I look around the market.")
        self.assertIn("Hesk's physical limit", tail)
        self.assertIn("Ivo is not physically intimate", tail)
        self.assertEqual(tail.count("Turning something down"), 1)

    def test_modes(self):
        s, *_ = _scene()
        with mock.patch.object(PB, "BOUNDARY_MODE", "always"):
            self.assertIn("Hesk", _tail(s, "I look around."))
        s2, *_ = _scene(player_says="I kiss Hesk.")
        with mock.patch.object(PB, "BOUNDARY_MODE", "off"):
            self.assertEqual(_tail(s2, "I kiss Hesk."), "")

    def test_note_survives_trimming_and_stays_last(self):
        s, *_ = _scene(player_says="I kiss Hesk.")
        s.messages = [Message(role="narrator" if i % 2 else "player", content="word " * 400)
                      for i in range(30)] + [Message(role="player", content="I kiss Hesk.")]
        trimmed = []
        msgs = PB.build_messages(s, "I kiss Hesk.", "do", context_tokens=4096,
                                 reserve=context.reply_reserve(1400, 3), trimmed=trimmed)
        self.assertGreater(trimmed[0], 0)
        self.assertTrue(msgs[-1]["content"].startswith("[Boundary reminder]"))
        self.assertLessEqual(sum(context.message_tokens(m) for m in msgs)
                             + context.reply_reserve(1400, 3), 4096)


class MilestoneTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prompts = []
        for p in [
            mock.patch.object(main, "SESSIONS_DIR", Path(tmp.name)),
            mock.patch.object(main, "sessions", {}),
            mock.patch.object(main.kobold_client, "chat_generate_stream", self._stream),
            mock.patch.object(main.memory, "needs_summary", lambda s: False),
            mock.patch.object(main.emotions, "classify", self._grateful),
            mock.patch.object(main.kobold_client, "context_limit", self._context_limit),
        ]:
            p.start()
            self.addCleanup(p.stop)
        self.hesk = Character(name="Hesk", pronouns="he/him")
        sc = Scenario(characters=[self.hesk, Character(name="Wren", is_player=True)])
        self.sess = StorySession(name="T", scenario=sc, persona=Persona(name="Wren"))
        # Just short of "Friend" (bond 40): one grateful reply crosses it.
        self.sess.relationships[self.hesk.id] = Relationship(
            character_id=self.hesk.id, affection=38.0, trust=38.0)
        self.sess.messages = [Message(role="narrator", content="Hesk mends the net.")]
        await main._save_session(self.sess)

    async def _context_limit(self):
        return 8192

    async def _grateful(self, *a, **k):
        return "gratitude"

    async def _stream(self, messages, params):
        self.prompts.append(messages)
        for t in ("Hesk", " smiles."):
            yield t

    async def turn(self, text):
        resp = await main.generate(GenerateRequest(session_id=self.sess.id, input_text=text))
        out = "".join([c if isinstance(c, str) else c.decode() async for c in resp.body_iterator])
        return [json.loads(l[6:]) for l in out.split("\n") if l.startswith("data: ")][-1]

    async def test_crossing_fires_once_and_the_beat_is_used_on_the_next_turn_only(self):
        done = await self.turn("I thank Hesk for the help.")
        self.assertEqual(done["milestones"], ["Hesk considers you a real friend now."])
        rel = main.sessions[self.sess.id].relationships[self.hesk.id]
        self.assertIn("friends", rel.milestones)

        done2 = await self.turn("I help Hesk with the net.")
        self.assertNotIn("milestones", done2)                       # never twice
        system2 = self.prompts[1][0]["content"]
        self.assertIn("MILESTONE MOMENT — Hesk and Wren have just become genuine, comfortable "
                      "friends", system2)

        await self.turn("We sit by the fire.")
        self.assertNotIn("MILESTONE MOMENT", self.prompts[2][0]["content"])   # used once
        self.assertEqual(main.sessions[self.sess.id].pending_milestones, {})


if __name__ == "__main__":
    unittest.main()
