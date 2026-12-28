"""Another take, reply length and campaign options (WHIMSY_PARITY_PLAN.md S-21, Whimsy #58): the last
turn written again from the state before it, in the same voice, undone and replaced in one commit; a
campaign's reply length in both voices' prompts and token caps; its guard switch.

    .venv/bin/python -m unittest campaign.tests.test_retake_options
"""
from __future__ import annotations

import asyncio
import json
import unittest

from campaign import narrator, service
from campaign.models import CampaignOptions, CampaignOptionsRequest, CastChange, Event, SceneChange
from campaign.ports import NotFound, Refused, RevisionClash
from campaign.tests.test_api import ApiBase, events
from campaign.tests.test_narrator import TurnsBase, run
from campaign.tests.test_state_memory import Hooked


def focus(prompt) -> str:
    return prompt[-1]["content"]


STORY_OFF = {"story": "off", "story_want": ""}


class Options(TurnsBase):
    def opts(self, **kw):
        return service.set_options(self.t, self.cid, CampaignOptionsRequest(**kw))

    def test_options_change_only_what_is_given(self):
        self.assertEqual(self.t.campaigns.load_campaign(self.cid).options, CampaignOptions())
        self.assertEqual(self.opts(reply_length="Short"), {"reply_length": "short", "guard": True, "addressed_voice": True, **STORY_OFF})
        self.assertEqual(self.opts(guard=False), {"reply_length": "short", "guard": False, "addressed_voice": True, **STORY_OFF})
        self.assertEqual(self.opts(reply_length="epic")["reply_length"], "")          # unknown: the default
        self.assertEqual(service.view(self.t, self.cid)["campaign"]["options"], {"reply_length": "", "guard": False, "addressed_voice": True, **STORY_OFF})
        with self.assertRaises(NotFound):
            service.set_options(self.t, "nope", CampaignOptionsRequest(guard=True))

    def test_reply_length_reaches_the_narrators_prompt_and_cap(self):
        self.model.tokens = ["Gulls cry."]
        self.turn("I wait.")
        prompt, params = self.model.prompts[-1]
        self.assertEqual(params.get("max_length", params.get("max_tokens")), 450)
        self.assertNotIn("This turn's length", focus(prompt))
        self.opts(reply_length="short")
        self.turn("I wait some more.")
        prompt, params = self.model.prompts[-1]
        self.assertEqual(params.get("max_length", params.get("max_tokens")), 110)
        self.assertIn("This turn's length: a few sentences (about 60 words).]", focus(prompt))

    def test_reply_length_reaches_the_core_ais_prompt_and_cap(self):
        service.change_cast(self.t, self.cid, self.mara.id, CastChange(action="promote", tier="core"))
        self.opts(reply_length="passage")
        self.model.tokens = ['[Mara Vell] "Well?"']
        self.turn("I nod to Mara.")
        prompt, params = self.model.prompts[-1]
        self.assertIn("Write Mara Vell's response", focus(prompt))
        self.assertIn("This turn's length: about 400 words.]", focus(prompt))
        self.assertEqual(params.get("max_length", params.get("max_tokens")), 600)

    def test_a_note_only_turn_gets_the_length_too(self):
        self.opts(reply_length="two")
        self.model.tokens = ["A bell rings."]
        self.turn("", direction="A bell rings out over the water.")
        self.assertIn("This turn's length: about 220 words.]", focus(self.model.prompts[-1][0]))

    def guarded(self):
        self.model.tokens = ["[Wren] \"I'll pay,\" Wren says.\n\n",
                             "Rain starts. Wren decides to run for the shed. The shed door bangs."]
        self.model.guard_answer = "2 YES"
        return self.turn("I stand.")[-1]

    def test_guard_off_skips_the_judging_call_but_not_the_players_tag(self):
        self.opts(guard=False)
        done = self.guarded()
        self.assertEqual(self.model.guard_prompts, [])
        self.assertTrue(done["tidied"])                                         # [Wren] still went
        self.assertEqual(done["text"], "Rain starts. Wren decides to run for the shed. The shed door bangs.")
        self.opts(guard=True)
        self.assertEqual(self.guarded()["text"], "Rain starts. The shed door bangs.")

    def test_guard_off_reaches_a_core_ais_turn(self):
        service.change_cast(self.t, self.cid, self.mara.id, CastChange(action="promote", tier="core"))
        self.opts(guard=False)
        self.model.tokens = ['[Mara Vell] "Well?" Wren decides to stay.']
        self.model.guard_answer = "2 YES"
        done = self.turn("I nod to Mara.")[-1]
        self.assertEqual(self.model.guard_prompts, [])
        self.assertIn("Wren decides", done["text"])

    def test_guard_off_reaches_a_gms_edit_of_a_draft(self):
        self.opts(guard=False)
        self.model.tokens = ["Rain starts."]
        d = [x for x in run(service.draft_turn(self.t, self.model, self.cid, "I stand.")) if "done" in x][-1]
        seg = {"speaker": "", "member_id": "", "text": "Rain starts. Wren decides to run for the shed."}
        self.model.guard_answer = "2 YES"
        done = asyncio.run(service.approve(self.t, self.model, self.cid, d["draft_id"], [seg]))
        self.assertEqual(self.model.guard_prompts, [])
        self.assertIn("Wren decides", done["text"])


class Note(unittest.TestCase):
    def test_the_old_take_is_quoted_on_one_line_and_clipped(self):
        note = narrator.retake_note("Gulls cry.\n\n  The fog   thickens.", "the narrator", "Wren")
        self.assertIn('Wren set aside this one: "Gulls cry. The fog thickens." Write a clearly different reply', note)
        long = narrator.retake_note("word " * 100, "Mara Vell", "Wren")
        quoted = long.split('"')[1]
        self.assertTrue(quoted.endswith(" …") and len(quoted) <= narrator.RETAKE_CHARS + 2)
        self.assertEqual(narrator.retake_note("  ", "Mara Vell", "Wren"), "")


class Retake(TurnsBase):
    def two_turns(self):
        self.model.tokens = ["The fog thickens."]
        self.turn("I look around.")
        self.model.tokens = ['[Old Tom] "Fare?" he asks.']
        return self.turn("I wave at the ferryman.")[-1]

    def timeline(self, kind):
        return [e for e in self.t.campaigns.read_timeline(self.cid) if e.type == kind]

    def test_another_take_replaces_the_last_turn_in_one_commit(self):
        old = self.two_turns()
        self.assertIn(self.tom.id, old["present"])
        replaced = self.timeline("narration")[-1]
        self.assertEqual(service.view(self.t, self.cid)["retake_id"], replaced.id)
        self.model.tokens = ["Gulls cry."]
        done = self.turn("", retake=True)[-1]
        self.assertTrue(done["done"] and done["retake"])
        self.assertEqual(done["revision"], old["revision"] + 1)                      # one commit
        self.assertNotIn(self.tom.id, done["present"])                               # from the state before it
        self.assertEqual([e.payload["text"] for e in self.timeline("narration")][-2:], ["The fog thickens.", "Gulls cry."])
        self.assertEqual([e.payload["text"] for e in self.timeline("player_action")],
                         ["I look around.", "I wave at the ferryman."])             # its action again
        undo = [e for e in self.t.campaigns.read_events(self.cid) if e.type == "rolled_back"][-1]
        self.assertEqual((undo.revision, undo.payload["to_revision"], undo.payload["from_revision"],
                          undo.payload["retake"], undo.payload["replaces"]),
                         (done["revision"], replaced.revision - 1, old["revision"], True, replaced.id))
        self.assertIn(replaced.id, [e.id for e in self.t.campaigns.read_events(self.cid)])   # undone, not deleted
        prompt = self.model.prompts[-1][0]
        self.assertEqual(prompt[-2]["content"], "I wave at the ferryman.")
        self.assertIn('another take on the narrator\'s reply; Wren set aside this one: "[Old Tom] "Fare?" he asks."',
                      focus(prompt))
        self.assertNotIn("Fare?", json.dumps(prompt[:-1]))                           # the old take isn't history
        self.assertEqual(service.view(self.t, self.cid)["retake_id"], self.timeline("narration")[-1].id)

    def test_a_rewrite_takes_a_new_action_and_note(self):
        self.two_turns()
        self.model.tokens = ["Tom laughs."]
        self.turn("I shout at the ferryman.\n((make it funny))", retake=True)
        self.assertEqual(self.timeline("player_action")[-1].payload["text"], "I shout at the ferryman.")
        lines = focus(self.model.prompts[-1][0]).split("\n")
        self.assertEqual(lines[0], "[The player's note for this turn, out of character: make it funny]")   # outermost
        self.assertTrue(lines[1].startswith("[This is another take on the narrator's reply") and
                        lines[1].endswith("not a rephrasing of it.]"))

    def test_a_core_ais_rewrite_keeps_the_note_apart_from_the_quote(self):
        service.change_cast(self.t, self.cid, self.mara.id, CastChange(action="promote", tier="core"))
        self.model.tokens = ['[Mara Vell] "Well?"']
        self.turn("I nod to Mara.")
        self.turn("((Mara answers with a riddle))", retake=True)
        lines = focus(self.model.prompts[-1][0]).split("\n")
        self.assertEqual(lines[0], "[The player's note for this turn, out of character: Mara answers with a riddle]")
        self.assertTrue(lines[1].startswith("[This is another take on Mara Vell's reply"))

    def test_the_scene_limits_read_only_the_players_own_note(self):
        self.two_turns()
        p = service.load(self.t, self.cid)
        again = service.retake_base(self.t, self.cid, p)
        again.note = "Tomorrow morning at the Harbour Master's Office."            # a note that reads as a shift
        p.state = again.base
        scene = service.scene_for(p, self.t, "", "", again)
        self.assertFalse(scene.limits.expects_time)
        self.assertEqual((scene.direction, scene.retake), ("", again.note))

    def test_a_core_ais_turn_is_taken_again_by_them_and_the_narrators_by_the_narrator(self):
        service.change_cast(self.t, self.cid, self.mara.id, CastChange(action="promote", tier="core"))
        self.model.tokens = ['[Mara Vell] "Well?"']
        self.turn("I nod to Mara.")
        self.model.tokens = ['[Mara Vell] "Speak up."']
        done = self.turn("", retake=True)[-1]
        self.assertEqual(done["voice"], self.mara.id)
        self.assertIn("Write Mara Vell's response", focus(self.model.prompts[-1][0]))
        self.assertIn("another take on Mara Vell's reply", focus(self.model.prompts[-1][0]))
        self.model.tokens = ["Fog rolls in."]
        self.turn("", mode="narrate")
        self.model.tokens = ["The lanterns gutter."]
        done = self.turn("", retake=True)[-1]
        self.assertEqual(done["voice"], "")
        self.assertNotIn("Write Mara Vell's response", focus(self.model.prompts[-1][0]))

    def test_only_the_last_thing_that_happened_can_be_taken_again(self):
        with self.assertRaises(Refused):
            service.retake_base(self.t, self.cid)                                    # no turn yet
        self.assertEqual(service.view(self.t, self.cid)["retake_id"], "")
        self.two_turns()
        st = self.t.campaigns.load_state(self.cid)                                   # a fold after it is fine
        self.t.campaigns.commit(self.cid, [Event(type="memory_folded", source="model")], st, st.state_revision)
        service.retake_base(self.t, self.cid)
        service.change_scene(self.t, self.cid, SceneChange(date="Dusk"))             # anything else isn't
        with self.assertRaises(RevisionClash):
            service.retake_base(self.t, self.cid)
        self.assertEqual(service.view(self.t, self.cid)["retake_id"], "")

    def test_a_turns_own_late_changes_are_part_of_it(self):
        self.model.tokens = ["The fog thickens."]
        self.model.extract = json.dumps({"place": "The lighthouse"})
        self.turn("I walk to the lighthouse.", changes_after=True)
        self.assertEqual(self.timeline("state_update")[-1].revision, self.timeline("narration")[-1].revision + 1)
        self.model.tokens = ["Gulls cry."]
        self.model.extract = "{}"
        done = self.turn("", retake=True)[-1]
        self.assertTrue(done["retake"])
        self.assertEqual(self.t.campaigns.load_state(self.cid).location, "The pier")

    def test_a_failed_take_stores_nothing(self):
        old = self.two_turns()
        self.model.fail = RuntimeError("the model went away")
        out = self.turn("", retake=True)
        self.assertIn("error", out[-1])
        self.assertEqual(self.t.campaigns.load_state(self.cid).state_revision, old["revision"])
        self.assertEqual(self.timeline("narration")[-1].payload["text"], '[Old Tom] "Fare?" he asks.')

    def test_a_take_whose_base_isnt_kept_is_refused(self):
        self.two_turns()
        last = self.timeline("narration")[-1]
        (self.t.campaigns._folder(self.cid) / "checkpoints" / f"{last.revision - 1}.json").unlink()
        with self.assertRaises(Refused):
            service.retake_base(self.t, self.cid)

    def test_a_fold_committed_meanwhile_is_undone_with_the_old_take(self):
        old = self.two_turns()

        def fold():
            st = self.t.campaigns.load_state(self.cid)
            st.session_summary = "Wren came by ferry."
            self.t.campaigns.commit(self.cid, [Event(type="memory_folded", source="model")], st, st.state_revision)
        self.model = Hooked(fold)
        self.model.tokens = ["Gulls cry."]
        done = self.turn("", retake=True)[-1]
        self.assertTrue(done["retake"])
        self.assertEqual(done["revision"], old["revision"] + 2)
        undo = [e for e in self.t.campaigns.read_events(self.cid) if e.type == "rolled_back"][-1]
        self.assertEqual(undo.payload["from_revision"], old["revision"] + 1)
        self.assertNotIn("memory_folded", [e.type for e in self.t.campaigns.read_timeline(self.cid)])
        self.assertNotIn(self.tom.id, done["present"])

    def test_a_running_fold_is_stopped_for_a_retake(self):
        self.two_turns()
        calls = []

        class Jobs:
            async def stop(self, tenant, campaign_id):
                calls.append("stop")

            async def step_aside(self):
                calls.append("aside")

            def spawn(self, *a):
                calls.append("spawn")
        self.model.tokens = ["Gulls cry."]
        self.turn("", retake=True, jobs=Jobs())
        self.assertEqual(calls, ["stop", "aside", "spawn"])
        calls.clear()
        self.turn("I sit.", jobs=Jobs())
        self.assertEqual(calls, ["aside", "spawn"])


class Api(ApiBase):
    def turn(self, cid, body, status=200):
        r = self.post(f"/campaigns/{cid}/turn", body, status)
        return events(r.text)[-1][1] if status == 200 else r

    def test_options_and_another_take_over_http(self):
        cid, *_ = self.start()
        r = self.c.patch(f"{self.base}/campaigns/{cid}/options", json={"reply_length": "paragraph"})
        self.assertEqual(r.json(), {"reply_length": "paragraph", "guard": True, "addressed_voice": True, **STORY_OFF})
        self.assertEqual(self.c.patch(f"{self.base}/campaigns/nope/options", json={}).status_code, 404)
        r = self.turn(cid, {"retake": True}, 400)
        self.assertEqual(r.json()["detail"], service.NO_RETAKE)
        self.model.tokens = ["Gulls cry."]
        self.turn(cid, {"input": "I wait."})
        self.assertEqual(self.turn(cid, {"retake": True, "draft": True}, 400).status_code, 400)
        self.model.tokens = ["Fog."]
        done = self.turn(cid, {"retake": True})
        self.assertTrue(done["retake"])
        self.assertEqual(self.model.prompts[-1][1].get("max_length", self.model.prompts[-1][1].get("max_tokens")), 200)
        self.post(f"/campaigns/{cid}/scene", {"date": "Dusk"}, 200)
        r = self.turn(cid, {"retake": True}, 409)
        self.assertEqual(r.json()["detail"], service.RETAKE_MOVED_ON)


if __name__ == "__main__":
    unittest.main()
