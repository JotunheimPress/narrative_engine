"""/api/generate and the memory summary after it (main.generate, main._memory_job).

A turn saves and sends `done` as soon as the reply is complete; memory.summarize runs
afterwards in a background job. It can overlap the next turn, a clear or a delete — these
tests pin down that none of those loses data or resurrects a session. No model needed: the
token stream and the summary are stand-ins.

    python3 -m unittest rhapsode.tests.test_generate_memory

Never touches the real data/: sessions go to a temp dir, the arc store to :memory:.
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
from models.schema import GenerateRequest, Message, StorySession  # noqa: E402


class Gate:
    """Holds the fake summary open until the test releases it."""
    def __init__(self):
        self.started = asyncio.Event()
        self.release = asyncio.Event()


class GenerateMemoryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patches = [
            mock.patch.object(main, "SESSIONS_DIR", Path(self.tmp.name)),
            mock.patch.object(main, "sessions", {}),
            mock.patch.object(main.kobold_client, "chat_generate_stream", self._tokens),
            mock.patch.object(main.memory, "summarize", self._summarize),
            # No backend in tests: the context probe would wait on the network.
            mock.patch.object(main.kobold_client, "context_limit", self._context_limit),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.gate = None
        self.sess = StorySession(name="Test")
        self.sess.messages = [Message(role="narrator", content=f"m{i}") for i in range(3)]
        await main._save_session(self.sess)

    async def _tokens(self, messages, params):
        for t in ("The", " door", " opens."):
            yield t

    async def _context_limit(self):
        return 8192

    async def _summarize(self, kobold, session, context_tokens=None):
        if self.gate:
            self.gate.started.set()
            await self.gate.release.wait()
        session.memory.summary = "S"
        session.memory.last_summarized_index = len(session.messages) - 1

    async def turn(self, text="look"):
        async def read():
            resp = await main.generate(GenerateRequest(session_id=self.sess.id, input_text=text))
            return "".join([c if isinstance(c, str) else c.decode() async for c in resp.body_iterator])
        # Bounded: `done` must not wait on a held summary. If it does, fail, don't hang.
        out = await asyncio.wait_for(read(), 5)
        return [json.loads(line[6:]) for line in out.split("\n") if line.startswith("data: ")]

    async def jobs(self):
        while main._memory_tasks:
            await asyncio.gather(*list(main._memory_tasks))

    def on_disk(self) -> StorySession:
        path = main.SESSIONS_DIR / f"{self.sess.id}.json"
        return StorySession(**json.loads(path.read_text()))

    def needs_summary(self, value=True):
        p = mock.patch.object(main.memory, "needs_summary", lambda s: value)
        p.start()
        self.addCleanup(p.stop)

    async def test_done_arrives_before_the_summary_and_the_reply_is_saved(self):
        self.needs_summary()
        self.gate = Gate()
        evs = await self.turn()
        self.assertTrue(evs[-1].get("done"))
        saved = self.on_disk()
        self.assertEqual(saved.messages[-1].content, "The door opens.")
        self.assertEqual(saved.memory.summary, "")          # summary hasn't run yet
        await self.gate.started.wait()
        self.gate.release.set()
        await self.jobs()
        self.assertEqual(self.on_disk().memory.summary, "S")

    async def test_next_turn_during_the_summary_loses_nothing(self):
        self.needs_summary()
        self.gate = gate = Gate()
        await self.turn("first")
        await gate.started.wait()
        self.gate = None
        await self.turn("second")
        gate.release.set()
        await self.jobs()
        s = self.on_disk()
        self.assertEqual([m.content for m in s.messages if m.role == "player"], ["first", "second"])
        self.assertEqual(s.memory.summary, "S")

    async def test_clear_during_the_summary_drops_it(self):
        self.needs_summary()
        self.gate = Gate()
        await self.turn()
        await self.gate.started.wait()
        await main.clear_messages(self.sess.id)
        self.gate.release.set()
        await self.jobs()
        s = self.on_disk()
        self.assertEqual((s.messages, s.memory.summary, s.memory.last_summarized_index), ([], "", 0))

    async def test_delete_during_the_summary_does_not_resurrect_the_session(self):
        self.needs_summary()
        self.gate = Gate()
        await self.turn()
        await self.gate.started.wait()
        with mock.patch.object(main, "delete_session_arcs", lambda *a: None):
            await main.delete_session(self.sess.id)
        self.gate.release.set()
        await self.jobs()
        self.assertFalse((main.SESSIONS_DIR / f"{self.sess.id}.json").exists())

    async def test_clear_resets_the_summary(self):
        live = await main._load_session(self.sess.id)
        live.memory.summary, live.memory.last_summarized_index = "old story", 40
        await main.clear_messages(self.sess.id)
        s = self.on_disk()
        self.assertEqual((s.memory.summary, s.memory.last_summarized_index), ("", 0))


if __name__ == "__main__":
    unittest.main()
