"""The DRY sampler goes with every story generation: replies, Events, Write for me.

The narrator copied whole earlier replies near word for word when the player
repeated an action; rep_pen (single tokens) doesn't stop that, DRY does
(eval/story_memory --check repetition).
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
    Character, GenerateRequest, KoboldSettings, Message, Scenario, SceneRequest, StorySession,
)


class DryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.params = []
        for p in [mock.patch.object(main, "SESSIONS_DIR", Path(tmp.name)),
                  mock.patch.object(main, "sessions", {}),
                  mock.patch.object(main.kobold_client, "chat_generate_stream", self._stream),
                  mock.patch.object(main.kobold_client, "context_limit", self._ctx),
                  mock.patch.object(main.memory, "needs_summary", lambda s: False),
                  mock.patch.object(main.emotions, "classify", self._neutral)]:
            p.start()
            self.addCleanup(p.stop)
        sc = Scenario(characters=[Character(name="Lyria"), Character(name="Wren", is_player=True)])
        self.sess = StorySession(scenario=sc, messages=[Message(role="narrator", content="Fog.")])
        await main._save_session(self.sess)

    async def _ctx(self):
        return 8192

    async def _neutral(self, *a, **k):
        return "neutral"

    async def _stream(self, messages, params):
        self.params.append(params)
        yield "The fog thins."

    async def _drain(self, coro):
        resp = await coro
        "".join([c if isinstance(c, str) else c.decode() async for c in resp.body_iterator])

    async def test_reply_event_and_draft_all_send_dry(self):
        await self._drain(main.generate(GenerateRequest(session_id=self.sess.id, input_text="I wait.")))
        await self._drain(main.scene_event(SceneRequest(session_id=self.sess.id)))
        await self._drain(main.draft_input(SceneRequest(session_id=self.sess.id)))
        self.assertEqual(len(self.params), 3)
        for p in self.params:
            self.assertEqual((p["dry_multiplier"], p["dry_allowed_length"]), (0.8, 2))

    def test_settings_posted_without_dry_keep_it_on(self):
        self.assertEqual(KoboldSettings.model_validate({"base_url": "http://x", "max_context_length": 0})
                         .dry_multiplier, 0.8)


if __name__ == "__main__":
    unittest.main()
