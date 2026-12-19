"""A turn's changes after its `done` (WHIMSY_PARITY_PLAN.md S-8, Whimsy #126), opt-in with
`changes_after` (D-16): the turn commits, `done` comes at once, and the extraction commits as its
own revision with an `update` on the same stream. Without the flag, turns are as they were.

    .venv/bin/python -m unittest campaign.tests.test_changes_after
"""
from __future__ import annotations

import asyncio
import json
import unittest

from campaign import service
from campaign.models import SceneChange
from campaign.tests.test_api import ApiBase, events
from campaign.tests.test_narrator import StubModel, TurnsBase

FOLLOW = json.dumps({"place": "The lighthouse", "feelings": [{"from": "Mara Vell", "to": "Wren", "note": "wary"}]})


class Hooked(StubModel):
    """Runs `hook` (sync or async) when the extraction is asked, before it answers."""

    def __init__(self):
        super().__init__()
        self.hook = None

    async def generate_answer(self, prompt, params):
        if prompt.startswith("You keep the records") and self.hook is not None:
            r = self.hook()
            if asyncio.iscoroutine(r):
                await r
        return await super().generate_answer(prompt, params)


class Jobs:
    """Records when the memory fold would start, and the revision then."""

    def __init__(self, t, cid):
        self.t, self.cid, self.spawned = t, cid, []

    async def step_aside(self):
        pass

    def spawn(self, tenant, model, campaign_id, context_tokens):
        self.spawned.append(self.t.campaigns.load_state(self.cid).state_revision)


class ChangesAfter(TurnsBase):
    def setUp(self):
        super().setUp()
        self.model = Hooked()
        self.model.tokens = ['[Mara Vell] "Follow me."']
        self.model.extract = FOLLOW

    def test_done_comes_before_the_extraction_and_an_update_follows(self):
        seen_at_done = []

        async def play():
            out = []
            async for x in service.turn(self.t, self.model, self.cid, "I follow her.", changes_after=True):
                if "done" in x:
                    seen_at_done.append(len(self.model.extract_prompts))
                out.append(x)
            return out
        out = asyncio.run(play())
        done, update = out[-2], out[-1]
        self.assertEqual(seen_at_done, [0])                               # nothing extracted before `done`
        self.assertTrue(done["pending"])
        self.assertEqual((done["changes"], done["location"], done["revision"]), ([], "The pier", 2))
        self.assertTrue(update["update"])
        self.assertEqual((update["location"], update["scene"], update["revision"]), ("The lighthouse", 2, 3))
        self.assertIn("Mara Vell → Wren: wary", update["changes"])
        evs = self.t.campaigns.read_events(self.cid)
        self.assertEqual([(e.type, e.revision) for e in evs[-4:]],
                         [("player_action", 2), ("narration", 2), ("state_update", 3), ("scene_changed", 3)])
        self.assertEqual(evs[-2].payload["turn"], evs[-3].id)
        self.assertIn("Mara Vell (in the scene)", self.model.extract_prompts[0])

    def test_without_the_flag_a_turn_is_as_it_was(self):
        out = self.turn("I follow her.")
        self.assertFalse(any("update" in x for x in out))
        done = out[-1]
        self.assertFalse(done["pending"])
        self.assertEqual((done["location"], done["revision"]), ("The lighthouse", 2))
        self.assertEqual([e.revision for e in self.t.campaigns.read_events(self.cid)[-4:]], [2, 2, 2, 2])

    def test_a_turn_rolled_back_meanwhile_keeps_no_changes(self):
        self.model.hook = lambda: service.rollback(self.t, self.cid, 1)
        out = self.turn("I follow her.", changes_after=True)
        self.assertTrue(out[-1]["done"])                                  # no update
        state = self.t.campaigns.load_state(self.cid)
        self.assertEqual(state.location, "The pier")
        self.assertFalse(any(e.type == "state_update" for e in self.t.campaigns.read_timeline(self.cid)
                             if e.revision > 1))

    def test_a_gm_change_meanwhile_stays_and_the_changes_land_on_top(self):
        self.model.extract = json.dumps({"feelings": [{"from": "Mara Vell", "to": "Wren", "note": "wary"}]})
        self.model.hook = lambda: service.change_scene(self.t, self.cid, SceneChange(date="Dusk"))
        update = self.turn("I follow her.", changes_after=True)[-1]
        self.assertEqual((update["date"], update["revision"]), ("Dusk", 4))
        self.assertIn("Mara Vell → Wren: wary", update["changes"])

    def test_a_client_that_leaves_after_done_doesnt_stop_the_extraction(self):
        async def play():
            gen = service.turn(self.t, self.model, self.cid, "I follow her.", changes_after=True)
            async for x in gen:
                if "done" in x:
                    break
            await gen.aclose()
            await service.settle(self.t, self.cid)
        asyncio.run(play())
        self.assertEqual(self.t.campaigns.load_state(self.cid).location, "The lighthouse")

    def test_a_commit_that_clashes_is_tried_again_on_a_fresh_read(self):
        self.model.extract = json.dumps({"feelings": [{"from": "Mara Vell", "to": "Wren", "note": "wary"}]})
        real, calls, armed = self.t.campaigns.read_timeline, [], []

        def timeline(cid):                                               # a GM's change between read and commit
            if armed:
                calls.append(cid)
                if len(calls) == 1:
                    service.change_scene(self.t, self.cid, SceneChange(date="Dusk"))
            return real(cid)
        self.t.campaigns.read_timeline = timeline
        self.model.hook = lambda: armed.append(1)                       # from the late extraction on
        update = self.turn("I follow her.", changes_after=True)[-1]
        self.assertEqual(len(calls), 2)
        self.assertEqual((update["date"], update["revision"]), ("Dusk", 4))
        self.assertIn("Mara Vell → Wren: wary", update["changes"])

    def test_a_client_that_leaves_while_waiting_for_the_update_doesnt_stop_it(self):
        async def play():
            gate = asyncio.Event()
            self.model.hook = gate.wait
            gen = service.turn(self.t, self.model, self.cid, "I follow her.", changes_after=True)
            async for x in gen:
                if "done" in x:
                    break
            waiting = asyncio.ensure_future(gen.__anext__())             # now waiting for the update
            await asyncio.sleep(0.01)
            waiting.cancel()                                             # the client goes
            await asyncio.sleep(0.01)
            gate.set()
            await service.settle(self.t, self.cid)
            await asyncio.sleep(0.01)
        asyncio.run(play())
        self.assertEqual(self.t.campaigns.load_state(self.cid).location, "The lighthouse")

    def test_the_next_turn_waits_for_the_last_ones_changes_and_the_fold_comes_after(self):
        jobs = Jobs(self.t, self.cid)

        async def play():
            gate, calls = asyncio.Event(), []

            async def first_waits():                                     # only the first turn's extraction
                calls.append(1)
                if len(calls) == 1:
                    await gate.wait()
            self.model.hook = first_waits
            first = service.turn(self.t, self.model, self.cid, "I follow her.", changes_after=True, jobs=jobs)
            async for x in first:
                if "done" in x:
                    break
            self.model.tokens = ["The lamp gutters."]
            second = asyncio.ensure_future(self._all(service.turn(self.t, self.model, self.cid, "I look.")))
            await asyncio.sleep(0.05)
            self.assertEqual(len(self.model.prompts), 1)                  # the second turn hasn't started
            gate.set()
            await first.aclose()
            return await second
        out = asyncio.run(play())
        self.assertEqual(out[-1]["location"], "The lighthouse")           # it saw the first turn's changes
        self.assertIn("The lighthouse", "\n".join(m["content"] for m in self.model.prompts[1][0]))
        self.assertEqual(jobs.spawned[0], 3)                              # the fold after the changes, not before

    @staticmethod
    async def _all(gen):
        return [x async for x in gen]

    def test_a_failed_extraction_still_records_the_turn(self):
        async def fail():
            raise RuntimeError("kobold down")
        self.model.hook = fail
        out = self.turn("I follow her.", changes_after=True)
        self.assertTrue(out[-1]["update"])
        ev = self.t.campaigns.read_events(self.cid)[-1]
        self.assertEqual((ev.type, ev.payload["proposal"]), ("state_update", None))
        self.assertIn("kobold down", ev.provenance["raw"])


class ChangesAfterApi(ApiBase):
    def test_the_stream_sends_done_then_update(self):
        cid, *_ = self.start()
        self.model.tokens = ['[Mara Vell] "Follow me."']
        self.model.extract = FOLLOW
        evs = events(self.post(f"/campaigns/{cid}/turn", {"input": "I follow her.", "changes_after": True}, 200).text)
        self.assertEqual([e for e, _ in evs], ["text", "done", "update"])
        self.assertEqual((evs[1][1]["pending"], evs[2][1]["location"]), (True, "The lighthouse"))
        # A draft extracts before it is stored, as before (MYTHWARDEN D-4): the flag changes nothing.
        evs = events(self.post(f"/campaigns/{cid}/turn", {"input": "I wait.", "draft": True, "changes_after": True},
                               200).text)
        self.assertEqual([e for e, _ in evs], ["text", "done"])


if __name__ == "__main__":
    unittest.main()
