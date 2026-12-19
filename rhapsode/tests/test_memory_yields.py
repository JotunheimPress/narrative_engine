"""Background memory work yields to a new generation (main._yield_memory_jobs).

KoboldCPP does one generation at a time and the summary pass runs right after `done`,
so a turn sent soon after waited behind it. A turn, an Event or Write for me now
cancels the running job by its genkey; the job stores nothing and runs again after a
later turn. A job that has already yielded MEMORY_MAX_YIELDS times in a row finishes.

    python3 -m unittest rhapsode.tests.test_memory_yields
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


class MemoryYieldTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.gate, self.aborted, self.stored = asyncio.Event(), [], []
        patches = [
            mock.patch.object(main, "SESSIONS_DIR", Path(self.tmp.name)),
            mock.patch.object(main, "sessions", {}),
            mock.patch.object(main.kobold_client, "chat_generate_stream", self._tokens),
            mock.patch.object(main.kobold_client, "context_limit", self._context_limit),
            mock.patch.object(main.kobold_client, "generate_answer_full", self._slow_answer),
            mock.patch.object(main.kobold_client, "abort", self._abort),
            mock.patch.object(main.memory, "summarize", self._summarize),
            mock.patch.object(main.memory, "needs_summary", lambda s: True),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        main._memory_yields.clear()
        self.sess = StorySession(name="Test")
        self.sess.messages = [Message(role="narrator", content=f"m{i}") for i in range(3)]
        await main._save_session(self.sess)

    async def _tokens(self, messages, params):
        yield "The door opens."

    async def _context_limit(self):
        return 8192

    async def _slow_answer(self, prompt, params):
        assert params.get("genkey", "").startswith("rhapsode-mem-")
        await self.gate.wait()
        return "S", False

    async def _abort(self, genkey):
        self.aborted.append(genkey)

    async def _summarize(self, kobold, session, context_tokens=None):
        try:                                   # best-effort, like the real one
            text, _ = await kobold.generate_answer_full("summarize", {"max_length": 400})
        except Exception:
            return
        session.memory.summary = text
        session.memory.last_summarized_index = len(session.messages) - 1
        self.stored.append(text)

    async def turn(self, text):
        resp = await main.generate(GenerateRequest(session_id=self.sess.id, input_text=text))
        out = await asyncio.wait_for(
            asyncio.ensure_future(self._read(resp)), 5)
        return out

    async def _read(self, resp):
        return "".join([c if isinstance(c, str) else c.decode() async for c in resp.body_iterator])

    async def jobs(self):
        while main._memory_tasks:
            await asyncio.gather(*list(main._memory_tasks))

    def on_disk(self) -> StorySession:
        return StorySession(**json.loads((main.SESSIONS_DIR / f"{self.sess.id}.json").read_text()))

    async def test_a_turn_cancels_the_running_memory_job(self):
        await self.turn("first")
        await asyncio.sleep(0.05)                  # the job is waiting on the model
        key = main._memory_running[self.sess.id].key
        await self.turn("second")                  # starts before the job finishes
        self.assertEqual(self.aborted, [key])
        self.gate.set()                            # the cancelled call returns its partial text
        await self.jobs()
        self.assertEqual(self.stored, ["S"])       # only the job after the second turn stored
        self.assertEqual(self.on_disk().memory.summary, "S")
        self.assertIsNone(main._memory_yields.get(self.sess.id))

    async def test_a_job_that_yielded_enough_is_left_to_finish(self):
        main._memory_yields[self.sess.id] = main.MEMORY_MAX_YIELDS
        await self.turn("first")
        await asyncio.sleep(0.05)
        await main._yield_memory_jobs()
        self.assertEqual(self.aborted, [])
        self.gate.set()
        await self.jobs()
        self.assertEqual(self.on_disk().memory.summary, "S")

    async def test_events_and_drafts_yield_too(self):
        for route in (main.scene_event, main.draft_input):
            k = main._YieldingKobold(main.kobold_client, "rhapsode-mem-x")
            main._memory_running[self.sess.id] = k
            main._memory_yields.pop(self.sess.id, None)
            await route(main.SceneRequest(session_id=self.sess.id))
            self.assertTrue(k.cancelled, route.__name__)
        main._memory_running.pop(self.sess.id, None)
        await self.jobs()

    async def test_a_cancelled_job_does_not_start_its_next_call(self):
        calls = []

        async def answer(prompt, params):
            calls.append(prompt)
            return "S"

        k = main._YieldingKobold(main.kobold_client, "rhapsode-mem-x")
        k.cancelled = True
        with mock.patch.object(main.kobold_client, "generate_answer", answer):
            with self.assertRaises(main._MemoryYielded):
                await k.generate_answer("p", {})
        self.assertEqual(calls, [])

    async def test_best_effort_code_cant_swallow_the_yield(self):
        carried_on = []

        async def maintain(sid, k):
            k.cancelled = True                     # a turn arrived
            try:
                await k.generate_answer("summarize", {})
            except Exception:                      # what memory.summarize does
                pass
            carried_on.append("notes")             # the next step must not run

        main._memory_yields[self.sess.id] = 1
        with mock.patch.object(main, "_maintain_memory", maintain):
            await main._memory_job(self.sess.id)
        self.assertEqual(carried_on, [])
        self.assertEqual(main._memory_yields[self.sess.id], 1)


if __name__ == "__main__":
    unittest.main()
