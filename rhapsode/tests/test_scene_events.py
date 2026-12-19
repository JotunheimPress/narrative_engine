"""Events and "Write for me" (main.scene_event, main.draft_input, prompt_builder).

An Event is a neutral scene event saved as role "event"; the next turn reacts to it. A
draft is the player's next input for the box and is never saved. No model needed: the
token stream is a stand-in. Never touches the real data/.

    python3 -m unittest rhapsode.tests.test_scene_events
"""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("RHAPSODE_DB", ":memory:")

import main  # noqa: E402
from models.schema import (  # noqa: E402
    Character, GenerateRequest, Message, Relationship, Scenario, SceneRequest, StoryMode,
    StorySession,
)
from services import memory, prompt_builder  # noqa: E402


class SceneEventTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tokens = ["A", " bell", " rings."]
        self.prompts = []
        self.hold = None
        for p in [
            mock.patch.object(main, "SESSIONS_DIR", Path(tmp.name)),
            mock.patch.object(main, "sessions", {}),
            mock.patch.object(main.kobold_client, "chat_generate_stream", self._stream),
            mock.patch.object(main.memory, "needs_summary", lambda s: False),
            mock.patch.object(main.emotions, "classify", self._neutral),
            # No backend in tests: the context probe would wait on the network.
            mock.patch.object(main.kobold_client, "context_limit", self._context_limit),
        ]:
            p.start()
            self.addCleanup(p.stop)
        hero = Character(name="Brian", is_player=True)
        npc = Character(name="Aria")
        self.sess = StorySession(name="T", scenario=Scenario(name="S", characters=[hero, npc]))
        self.sess.messages = [Message(role="narrator", content="The inn is quiet."),
                              Message(role="player", content="I order a drink.")]
        self.sess.relationships[npc.id] = Relationship(character_id=npc.id, trust=40.0)
        await main._save_session(self.sess)

    async def _context_limit(self):
        return 8192

    async def _neutral(self, *a, **k):
        return "neutral"

    async def _stream(self, messages, params):
        self.prompts.append(messages)
        if self.hold:
            await self.hold.wait()
        for t in self.tokens:
            yield t

    async def run_sse(self, coro) -> list[dict]:
        resp = await coro
        out = "".join([c if isinstance(c, str) else c.decode() async for c in resp.body_iterator])
        return [json.loads(line[6:]) for line in out.split("\n") if line.startswith("data: ")]

    def on_disk(self) -> StorySession:
        return StorySession(**json.loads((main.SESSIONS_DIR / f"{self.sess.id}.json").read_text()))

    async def event(self, direction=""):
        return await self.run_sse(main.scene_event(SceneRequest(session_id=self.sess.id,
                                                                direction=direction)))

    # ---- events ---------------------------------------------------------------

    async def test_event_is_saved_and_leaves_relationships_alone(self):
        evs = await self.event("a bell")
        self.assertTrue(evs[-1].get("done"))
        s = self.on_disk()
        self.assertEqual((s.messages[-1].role, s.messages[-1].content), ("event", "A bell rings."))
        self.assertEqual(s.relationships, self.sess.relationships)
        self.assertIn("a bell", self.prompts[0][1]["content"])

    async def test_an_empty_event_is_an_error_not_a_blank_message(self):
        self.tokens = ["Event:", "  "]
        evs = await self.event()
        self.assertIn("error", evs[-1])
        self.assertEqual(len(self.on_disk().messages), 2)

    async def test_deleting_during_an_event_does_not_resurrect_the_session(self):
        self.hold = asyncio.Event()
        task = asyncio.create_task(self.event())
        await asyncio.sleep(0.05)
        with mock.patch.object(main, "delete_session_arcs", lambda *a: None):
            await main.delete_session(self.sess.id)
        self.hold.set()
        evs = await task
        self.assertIn("error", evs[-1])
        self.assertFalse((main.SESSIONS_DIR / f"{self.sess.id}.json").exists())

    async def test_the_next_turn_reacts_to_the_event(self):
        await self.event()
        self.tokens = ["Aria", " looks", " up."]
        await self.run_sse(main.generate(GenerateRequest(session_id=self.sess.id)))
        last = self.prompts[-1][-1]
        self.assertEqual(last["role"], "user")
        self.assertIn('Something just happened in the scene: "A bell rings."', last["content"])
        self.assertEqual([m.role for m in self.on_disk().messages][-2:], ["event", "narrator"])

    async def test_chat_mode_sees_the_event_too(self):
        self.sess.mode = StoryMode.CHAT
        self.sess.messages.append(Message(role="event", content="Thunder."))
        msgs = prompt_builder.build_messages(self.sess, "", "say")
        self.assertTrue(any(m["role"] == "assistant" and "Thunder." in m["content"] for m in msgs))
        self.assertIn("Something just happened", msgs[-1]["content"])

    async def test_a_player_turn_after_the_event_is_not_overridden(self):
        self.sess.messages += [Message(role="event", content="Thunder."),
                               Message(role="player", content="I duck.")]
        msgs = prompt_builder.build_messages(self.sess, "I duck.", "do")
        self.assertEqual(msgs[-1], {"role": "user", "content": "I duck."})

    # ---- write for me -----------------------------------------------------------

    async def test_draft_returns_the_input_and_saves_nothing(self):
        self.tokens = ["Brian", ": I", " wave", " at Aria."]
        before = self.on_disk().model_dump()
        evs = await self.run_sse(main.draft_input(SceneRequest(session_id=self.sess.id)))
        self.assertEqual(evs[-1], {"done": True, "text": "I wave at Aria."})
        self.assertEqual(self.on_disk().model_dump(), before)
        self.assertIn("Brian's next input", self.prompts[0][1]["content"])

    # ---- labels -------------------------------------------------------------------

    def test_labels(self):
        self.assertEqual(memory._speaker("event", "Brian"), "Event")
        self.assertEqual(memory._speaker("narrator", "Brian"), "Narrator")
        self.assertEqual(prompt_builder.clean_piece("*Event: Rain.*", ["Event"]), "*Rain.*")
        self.assertEqual(prompt_builder.clean_piece('"Sure."', ["Brian"]), "Sure.")
        self.assertEqual(prompt_builder.clean_piece("I write: The horse bolts.", ["Event"]),
                         "The horse bolts.")


if __name__ == "__main__":
    unittest.main()
