"""A core AI back after a long silence gets "since you last spoke" (WHIMSY_PARITY_PLAN.md S-12,
Whimsy #101), from only the turns they were there for, until they speak again. Ported from
Whimsy's tests/test_core_catch_up.py.

    .venv/bin/python -m unittest campaign.tests.test_core_catch_up
"""
from __future__ import annotations

import asyncio
import json
import unittest

from campaign import cast, memory as cm
from campaign.jobs import MemoryJobs
from campaign.models import CatchUp, Event
from campaign.tests import test_core_ai
from campaign.tests.test_api import ApiBase
from campaign.tests.test_narrator import WREN, TurnsBase
from campaign.tests.test_state_memory import _state


def said(seq, mid, text):
    return Event(seq=seq, type="narration", participants=[mid],
                 payload={"text": text, "present": [mid], "segments": [{"member_id": mid, "text": text}]})


def saw(seq, text, present):
    return Event(seq=seq, type="narration", payload={"text": text, "present": list(present)})


def story():
    """Mara speaks at 2, then watches (4, 6), is away (8), is only talked about (10)."""
    return [Event(seq=1, type="player_action", payload={"text": "I greet Mara."}),
            said(2, "mara", "Mara nods."),
            Event(seq=3, type="player_action", payload={"text": "I pay Tom the debt."}),
            saw(4, "Tom counts the coins.", ["mara", "tom"]),
            Event(seq=5, type="player_action", payload={"text": "I light the lantern."}),
            saw(6, "The lantern flares.", ["mara"]),
            saw(8, "At the vault, Tom waits.", ["tom"]),
            saw(10, "Wren tells Tom about Mara Vell.", ["tom"])]


class Notes:
    def __init__(self, answer="- Mara saw Wren pay Old Tom the debt.\n- Mara saw the lantern flare."):
        self.answer, self.prompts = answer, []

    async def generate_answer_full(self, prompt, params):
        self.prompts.append(prompt)
        return self.answer, False

    async def generate_answer(self, prompt, params):
        return "NONE"


class CatchUps(unittest.TestCase):
    def test_last_spoke_is_the_last_paragraph_in_their_voice(self):
        st, _ = _state()
        self.assertEqual(cm.last_spoke(story(), st, st.cast["mara"]), 2)
        self.assertEqual(cm.last_spoke(story(), st, st.cast["tom"]), 0)

    def test_a_catch_up_is_due_only_for_turns_they_saw_that_the_summary_covers(self):
        st, _ = _state()
        mara = st.cast["mara"]
        st.summary_through = 2
        self.assertIsNone(cm.catch_up_due(st, story(), mara))                # all since is verbatim
        st.summary_through = 10
        since, seen = cm.catch_up_due(st, story(), mara)
        self.assertEqual((since, [e.seq for e in seen]), (2, [3, 4, 5, 6]))  # not 8 (away) or 10 (named)
        st.catch_up["mara"] = CatchUp(from_seq=2, through_seq=10, text="- x")
        self.assertIsNone(cm.catch_up_due(st, story(), mara))                # written already
        st.summary_through = 12
        self.assertIsNotNone(cm.catch_up_due(st, story() + [saw(12, "The lantern dims.", ["mara"])], mara))

    def test_the_catch_up_is_notes_from_those_turns(self):
        st, _ = _state()
        st.summary_through = 10
        since, seen = cm.catch_up_due(st, story(), st.cast["mara"])
        fake = Notes()
        got = asyncio.run(cm.catch_up(fake, st, st.cast["mara"], since, seen, WREN, 8192))
        self.assertEqual((got.from_seq, got.through_seq), (2, 10))
        self.assertEqual(got.text, "- Mara saw Wren pay Old Tom the debt.\n- Mara saw the lantern flare.")
        self.assertIn("Tom counts the coins.", fake.prompts[0])
        self.assertNotIn("At the vault", fake.prompts[0])
        bad = Notes('[Mara Vell] Mara turns.\n[Mara Vell] "Wren."')
        self.assertIsNone(asyncio.run(cm.catch_up(bad, st, st.cast["mara"], since, seen, WREN, 8192)))


class Job(TurnsBase):
    def setup_silence(self, promote=True):
        st, m = self.t.campaigns.load_state(self.cid), self.mara.id
        evs = [Event(type="player_action", payload={"text": "I greet Mara."}),
               Event(type="narration", participants=[m],
                     payload={"text": "Mara nods.", "present": [m],
                              "segments": [{"member_id": m, "text": "Mara nods."}]}),
               Event(type="player_action", payload={"text": "I pay Tom."}),
               Event(type="narration", payload={"text": "Old Tom counts.", "present": [m, self.tom.id]})]
        st = self.t.campaigns.commit(self.cid, evs, st, st.state_revision)
        st.summary_through = self.t.campaigns.read_events(self.cid)[-1].seq    # all folded
        if promote:
            cast.change(st, m, "promote", tier="core")
        return self.t.campaigns.commit(self.cid, [], st, st.state_revision)

    def test_the_memory_job_writes_it_for_the_core_ai(self):
        self.setup_silence()
        asyncio.run(MemoryJobs().fold(self.t, Notes(), self.cid, 8192))
        after = self.t.campaigns.load_state(self.cid)
        self.assertTrue(after.catch_up[self.mara.id].text.startswith("- Mara saw Wren pay Old Tom the debt."))
        last = self.t.campaigns.read_events(self.cid)[-1]
        self.assertEqual((last.type, last.payload["member_id"]), ("caught_up", self.mara.id))
        asyncio.run(MemoryJobs().fold(self.t, Notes(), self.cid, 8192))      # not written twice
        self.assertEqual([e.type for e in self.t.campaigns.read_events(self.cid)].count("caught_up"), 1)

    def test_nobody_but_a_core_ai_is_caught_up(self):
        self.setup_silence(promote=False)
        asyncio.run(MemoryJobs().fold(self.t, Notes(), self.cid, 8192))
        self.assertEqual(self.t.campaigns.load_state(self.cid).catch_up, {})

    def test_not_stored_if_they_spoke_meanwhile(self):
        self.setup_silence()

        class Speaks(Notes):
            async def generate_answer_full(inner, prompt, params):
                s = self.t.campaigns.load_state(self.cid)
                self.t.campaigns.commit(self.cid, [said(0, self.mara.id, "Mara laughs.")], s, s.state_revision)
                return await Notes.generate_answer_full(inner, prompt, params)
        asyncio.run(MemoryJobs().fold(self.t, Speaks(), self.cid, 8192))
        self.assertEqual(self.t.campaigns.load_state(self.cid).catch_up, {})


    def test_a_turn_survives_a_catch_up_saved_while_it_was_written(self):
        from campaign.tests.test_state_memory import Hooked
        st = self.setup_silence()

        def caught():
            s = self.t.campaigns.load_state(self.cid)
            s.catch_up = {self.mara.id: CatchUp(from_seq=1, text="- x")}
            self.t.campaigns.commit(self.cid, [Event(type="caught_up", source="model")], s, s.state_revision)
        self.model = Hooked(caught)
        self.model.tokens = ["Gulls cry."]
        done = self.turn("I wait.")[-1]
        self.assertEqual(done["revision"], st.state_revision + 2)
        self.assertIn(self.mara.id, self.t.campaigns.load_state(self.cid).catch_up)


class Prompt(ApiBase):
    # CoreAi's helpers, not its tests.
    cast, core, store, state, turn, _knowing_world = (getattr(test_core_ai.CoreAi, n) for n in (
        "cast", "core", "store", "state", "turn", "_knowing_world"))

    def test_the_core_ai_sees_it_until_they_speak_again(self):
        cid, mara, tom = self._knowing_world()
        self.model.tokens = ['[Mara Vell] "Evening."']
        self.turn(cid, {"input": "I wave."})                                 # she speaks
        self.core(cid, mara["id"])
        spoke = cm.last_spoke(self.store().read_events(cid), self.state(cid), self.state(cid).cast[mara["id"]])
        st = self.state(cid)
        st = st.model_copy(update={"catch_up": {mara["id"]: CatchUp(from_seq=spoke, text="- CAUGHTUP")}})
        self.store().commit(cid, [Event(type="caught_up", source="model")], st, st.state_revision)
        prev = json.dumps(self.post(f"/campaigns/{cid}/preview", {"input": "Hm?", "mode": "core"}, 200).json()["messages"])
        self.assertIn("Since Mara Vell last spoke, Mara Vell saw:\\n- CAUGHTUP", prev)
        self.model.tokens = ['[Mara Vell] "Again."']
        self.turn(cid, {"input": "I wave again."})                           # she speaks again
        prev = json.dumps(self.post(f"/campaigns/{cid}/preview", {"input": "Hm?", "mode": "core"}, 200).json()["messages"])
        self.assertNotIn("CAUGHTUP", prev)

    def test_promoting_to_core_starts_the_memory_job(self):
        cid, mara, tom = self._knowing_world()
        spawned = []
        self.jobs.spawn = lambda *a: spawned.append(a[2])
        self.cast(cid, tom["id"], {"action": "presence", "presence": "present"})
        self.assertEqual(spawned, [])
        self.core(cid, mara["id"])
        self.assertEqual(spawned, [cid])
        self.cast(cid, mara["id"], {"action": "notes", "text": "Tired."})      # core already: no new job
        self.assertEqual(spawned, [cid])


if __name__ == "__main__":
    unittest.main()
