"""Character circles' acceptance tests that had none (#8): the auctioneer who is made up for one scene,
leaves with it, is promoted and is recognised on a later visit with what she remembers; and a long campaign
that comes back the same after a restart, with its prompt cut to the window.

    .venv/bin/python -m unittest campaign.tests.test_circles_acceptance
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from muninn import context

from campaign import narrator as cp
from campaign import service
from campaign.files import open_tenant
from campaign.jobs import MemoryJobs
from campaign.models import CastChange, SceneChange
from campaign.tests.test_narrator import StubModel, TurnsBase, run


class Remembers(StubModel):
    """StubModel, with a member-notes call answered for whoever it is about."""

    def __init__(self):
        super().__init__()
        self.fold_answer = "- Wren bid at the auction.\nWhere things stand: Wren is in the town."

    async def generate_answer(self, prompt, params):
        if " will remember about " in prompt:
            who = prompt.split(" will remember about ")[0].split("write what ")[-1]
            return f"- {who} saw Wren bid on the brass lantern."
        return await super().generate_answer(prompt, params)


class Auctioneer(TurnsBase):
    def setUp(self):
        super().setUp()
        self.model = Remembers()

    def say(self, text, narration):
        self.model.tokens = [narration]
        return self.turn(text)[-1]

    def test_made_up_for_one_scene_then_promoted_and_recognised_later(self):
        # The narrator makes her up: an ephemeral of the scene, no template.
        done = self.say("I go to the auction.", '[Auctioneer] "Lot nine, the brass lantern!"')
        st = self.t.campaigns.load_state(self.cid)
        aid = next(m.id for m in st.cast.values() if m.display_name == "Auctioneer")
        self.assertEqual((st.cast[aid].tier, st.cast[aid].template_id), ("ephemeral", ""))
        self.assertEqual(next(s["member_id"] for s in done["segments"] if s["speaker"] == "Auctioneer"), aid)
        first_turn = max(e.seq for e in self.t.campaigns.read_timeline(self.cid) if e.type == "narration")

        # The scene ends without her: she leaves the prompt but keeps her history.
        service.change_scene(self.t, self.cid, SceneChange(location="The vault", present=[self.mara.id]))
        st = self.t.campaigns.load_state(self.cid)
        self.assertEqual(st.cast[aid].status, "disposable")
        for i in range(24):
            self.say(f"I look at crate {i}.", "The fog thickens.")
        self.assertNotIn("Auctioneer", cp.system_text(self.model.prompts[-1][0]))

        # Promoted while away, with a template made for her: the same id, and the events she was in keep theirs.
        r = service.change_cast(self.t, self.cid, aid, CastChange(action="promote", tier="side",
                                                                   create_template=True, reason="She knows the vault"))
        self.assertEqual((r["member"]["id"], r["member"]["tier"]), (aid, "side"))
        self.assertTrue(r["template_id"])
        timeline = self.t.campaigns.read_timeline(self.cid)
        self.assertTrue(any(e.seq == first_turn and e.type == "narration" for e in timeline))

        # The memory job folds the old turns: she remembers only the one she was in.
        asyncio.run(MemoryJobs(abort_delays=()).fold(self.t, self.model, self.cid, 8192))
        st = self.t.campaigns.load_state(self.cid)
        self.assertEqual([n.text for n in st.memories.get(aid, [])], ["Auctioneer saw Wren bid on the brass lantern."])

        # A later visit: she is named again and is the same person, with what she remembers in the prompt.
        service.change_scene(self.t, self.cid, SceneChange(location="The auction house", present=[aid]))
        done = self.say("I go back to the auction house.", '[Auctioneer] "You again. The lantern buyer."')
        st = self.t.campaigns.load_state(self.cid)
        self.assertEqual([m.id for m in st.cast.values() if m.display_name == "Auctioneer"], [aid])
        self.assertEqual(next(s["member_id"] for s in done["segments"] if s["speaker"] == "Auctioneer"), aid)
        self.assertEqual((st.cast[aid].status, st.cast[aid].presence, st.cast[aid].tier), ("active", "present", "side"))
        self.assertEqual([h.to_tier for h in st.cast[aid].history if h.action == "promote"], ["side"])
        self.assertIn("saw Wren bid on the brass lantern", cp.system_text(self.model.prompts[-1][0]))


class LongCampaign(TurnsBase):
    WINDOW = 2048

    def setUp(self):
        super().setUp()
        self.model = Remembers()

    def play(self, t, i):
        # Long, and different every turn: a turn that copied an earlier one would be taken again (copied_run).
        parts = ("wick", "brass", "glass", "oil", "rope", "hook", "salt", "tide", "gull",
                 "mast", "pier", "stone", "flame", "ash", "net", "sail", "keel", "fog")
        words = " ".join(f"{w}{i}x{j}" for j in range(4) for w in parts)
        self.model.tokens = [f"Mara Vell trims lantern {i} along the sea wall, naming its parts: {words}."]
        calls = len(self.model.prompts)
        out = run(service.turn(t, self.model, self.cid, f"I help Mara with lantern {i}.", context_tokens=self.WINDOW,
                                   mode="narrate"))
        self.assertTrue(out[-1].get("done"), out[-1])
        self.assertEqual(len(self.model.prompts), calls + 1)                    # one narration call, no retry

    def snapshot(self, t):
        return (t.campaigns.load_state(self.cid).model_dump(mode="json"),
                [(e.id, e.seq, e.type) for e in t.campaigns.read_timeline(self.cid)],
                service.view(t, self.cid))

    def test_it_comes_back_the_same_after_a_restart_with_its_prompt_cut_to_the_window(self):
        for i in range(30):
            self.play(self.t, i)
        asyncio.run(MemoryJobs(abort_delays=()).fold(self.t, self.model, self.cid, self.WINDOW))
        before = self.snapshot(self.t)
        st = self.t.campaigns.load_state(self.cid)
        self.assertTrue(st.session_summary and st.summary_through)              # the old turns were folded
        self.assertTrue(st.memories.get(self.mara.id))

        # A restart: a new tenant over the same files sees exactly what was there.
        fresh = open_tenant(Path(self._tmp.name))
        self.assertEqual(self.snapshot(fresh), before)

        # Turns the summary doesn't cover are still more than the window holds, so the prompt must cut some.
        prev = service.preview(fresh, self.cid, "I help Mara with lantern 30.", context_tokens=self.WINDOW)
        turns_layer = next(l for l in prev["layers"] if l["name"] == "turns")
        self.assertTrue(turns_layer["dropped"])
        unfolded = [e for e in fresh.campaigns.read_timeline(self.cid)
                    if e.type == "player_action" and e.seq > st.summary_through]
        self.assertGreater(len(unfolded), 1)
        oldest_kept_out = unfolded[0].payload["text"]

        # The next turn, after the restart, fits the window: the oldest turns are cut, never the newest
        # or the summary, and it commits as one more revision on top of what was there.
        self.play(fresh, 30)
        messages = self.model.prompts[-1][0]
        text = "\n".join(m["content"] for m in messages)
        self.assertLessEqual(sum(context.message_tokens(m) for m in messages), self.WINDOW)
        self.assertNotIn(oldest_kept_out, text)                                 # unfolded, but cut
        self.assertIn("I help Mara with lantern 29.", text)
        self.assertIn("Wren bid at the auction.", cp.system_text(messages))
        after = fresh.campaigns.load_state(self.cid)
        self.assertEqual(after.state_revision, before[0]["state_revision"] + 1)
        self.assertEqual((after.session_summary, after.summary_through), (st.session_summary, st.summary_through))
        self.assertEqual(after.memories, st.memories)
        added = [e.type for e in fresh.campaigns.read_timeline(self.cid)][len(before[1]):]
        self.assertEqual(added, ["player_action", "narration", "state_update"])     # one turn, nothing twice
