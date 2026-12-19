"""A prompt KoboldCPP can reuse (WHIMSY_PARITY_PLAN.md S-4), from Whimsy #122, #123, #155, #126 and
issue #164: what changes every turn goes after the turns, so consecutive turns share their prompt
up to the newest turn.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from campaign import narrator as cp
from campaign.models import Event, RelationshipEdge
from campaign.tests.test_api import ApiBase, events
from campaign.tests.test_narrator import scene


def _turn(sc, n, said, wrote):
    sc.events += [Event(type="player_action", seq=n, payload={"text": said}),
                  Event(type="narration", seq=n + 1, payload={"text": wrote, "present": ["mara"]})]


class NarratorPrompt(unittest.TestCase):
    def test_consecutive_turns_share_everything_up_to_the_newest_turn(self):
        sc = scene()
        _turn(sc, 50, "I wave.", "Gulls cry.")
        one = cp.compile_turn(sc, 8192).messages
        _turn(sc, 52, "I wave again.", "The fog thickens.")
        sc.player_input = "I wait."
        sc.state.location = "The sea wall"                                  # the scene moved
        two = cp.compile_turn(sc, 8192).messages
        self.assertEqual(two[:len(one) - 3], one[:-3])                       # system + every earlier turn
        self.assertEqual([m["role"] for m in two[-3:]], ["system", "user", "system"])
        self.assertIn("Place: The sea wall", two[-3]["content"])
        self.assertNotIn("Place:", two[0]["content"])

    def test_classic_stays_as_the_fallback(self):
        with mock.patch.dict(os.environ, {"CAMPAIGN_PROMPT_ORDER": "classic"}):
            msgs = cp.compile_turn(scene(), 8192).messages
        self.assertIn("=== THE SCENE NOW", msgs[0]["content"])
        self.assertEqual(sum(m["role"] == "system" for m in msgs), 2)       # the first and the focus
        with mock.patch.dict(os.environ, {"CAMPAIGN_PROMPT_ORDER": "sideways"}):
            self.assertEqual(cp.prompt_order(), "stable_first")

    def test_a_tie_shows_its_relation_and_the_feeling_as_passing(self):
        sc = scene()
        sc.state.edges = [e for e in sc.state.edges if not (e.source == "mara" and e.target == "wren")]
        sc.state.edges.append(RelationshipEdge(source="mara", target="wren", has_met=True,
                                               relation="his mother", note="worried"))
        text = cp.system_text(cp.compile_turn(sc, 8192).messages)
        self.assertIn("With Wren: has met Wren; relationship: his mother; just now: worried", text)


class CorePrompt(ApiBase):
    def store(self):
        from campaign.files import open_tenant
        return open_tenant(self.root, "local").campaigns

    def preview(self, cid):
        return self.post(f"/campaigns/{cid}/preview", {"input": "Hi.", "mode": "core"}, 200).json()["messages"]

    def test_their_feeling_changes_nothing_before_the_turns(self):
        cid, mara, tom, *_ = self.start()
        self.post(f"/campaigns/{cid}/cast/{mara['id']}", {"action": "promote", "tier": "core"}, 200)
        st = self.store().load_state(cid)
        pid = st.player().id
        st.edges = [e for e in st.edges if not (e.source == mara["id"] and e.target == pid)]
        st.edges.append(RelationshipEdge(source=mara["id"], target=pid, has_met=True,
                                         relation="old friend", note="pleased"))
        self.store().commit(cid, [Event(type="memory_folded", source="model")], st, st.state_revision)
        one = self.preview(cid)
        st = self.store().load_state(cid)
        st.edge(mara["id"], pid).note = "furious"
        self.store().commit(cid, [Event(type="memory_folded", source="model")], st, st.state_revision)
        two = self.preview(cid)
        self.assertEqual(one[0], two[0])                                     # the feeling isn't there
        self.assertIn("relationship: old friend", two[0]["content"])
        self.assertNotIn("furious", two[0]["content"])
        self.assertIn("=== MARA VELL NOW ===\nWith Wren just now: furious", two[-3]["content"])

    def test_only_their_own_lines_are_theirs(self):
        cid, mara, tom, *_ = self.start()
        self.post(f"/campaigns/{cid}/cast/{tom['id']}", {"action": "presence", "presence": "present"}, 200)
        self.model.tokens = ['The bell rings.\n\n[Old Tom] "Ferry\'s late."\n\n[Mara Vell] "Again."']
        events(self.post(f"/campaigns/{cid}/turn", {"input": "I wave.", "mode": "narrate"}, 200).text)
        self.post(f"/campaigns/{cid}/cast/{mara['id']}", {"action": "promote", "tier": "core"}, 200)
        msgs = self.preview(cid)
        mine = [m["content"] for m in msgs if m["role"] == "assistant"]
        self.assertEqual(mine, ['[Mara Vell] "Again."'])
        theirs = "\n".join(m["content"] for m in msgs if m["role"] == "user")
        self.assertIn('(Narrator) [Old Tom] "Ferry\'s late."', theirs)
        self.assertIn("(Narrator) The bell rings.", theirs)
        self.assertTrue(all("[Old Tom]" not in m for m in mine))

    def test_the_players_helpers_share_their_prompt_up_to_the_task(self):
        cid, *_ = self.start()
        prompts = []
        real = self.model.chat_generate_stream

        def keep(messages, params):
            prompts.append(messages[0]["content"])
            return real(messages, params)
        self.model.chat_generate_stream = keep
        self.model.tokens = ["Wave."]
        self.post(f"/campaigns/{cid}/assist", {"kind": "suggest"}, 200)
        from campaign.files import open_tenant
        from campaign.models import PlayerControl
        t = open_tenant(self.root, "local")
        p = t.catalog.players.list()[0]
        p.control = PlayerControl(actions=True)
        t.catalog.players.save(p)
        self.post(f"/campaigns/{cid}/assist", {"kind": "write"}, 200)
        write, suggest = prompts[1], prompts[0]
        shared = os.path.commonprefix([write, suggest])
        self.assertIn("The story so far", shared)
        self.assertTrue(shared.endswith("When asked, you "))                 # only the task differs


if __name__ == "__main__":
    unittest.main()
