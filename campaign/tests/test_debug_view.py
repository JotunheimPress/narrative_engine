"""The GM's debug view (WHIMSY_PARITY_PLAN.md S-22, D-10): the raw state, members' notes, scene records,
the story summaries, and the last turn: its raw reply, lore and changes, and its prompt by layer, rebuilt
from the state before it.

    .venv/bin/python -m unittest campaign.tests.test_debug_view
"""
from __future__ import annotations

import asyncio
import json
import unittest

from campaign import service
from campaign.models import CastChange, Event, MemberNote, SceneChange, SceneRecord
from campaign.tests.test_api import ApiBase
from campaign.tests.test_narrator import TurnsBase


class Debug(TurnsBase):
    def debug(self):
        return service.debug(self.t, self.cid)

    def test_before_any_turn_there_is_no_last_turn(self):
        d = self.debug()
        self.assertEqual((d["last_turn"], d["prompt"], d["prompt_note"]), (None, None, "No turn yet."))
        self.assertEqual(d["state"]["state_revision"], 1)
        self.assertIn("vault", d["state"]["undiscovered_secret_ids"])                 # hidden ids: a GM's view

    def test_the_last_turns_prompt_is_the_one_it_sent(self):
        self.model.tokens = ["The fog thickens."]
        self.turn("I look around.")
        self.model.tokens = ['[Mara Vell] "The lantern is out," she says.']
        self.model.extract = json.dumps({"place": "The lighthouse", "arrived": ["Nobody Known"]})
        self.turn("I ask Mara about the lantern on the pier.", mode="narrate")
        sent = self.model.prompts[-1][0]
        d = self.debug()
        self.assertEqual(d["prompt"]["messages"], sent)
        self.assertEqual(d["prompt_note"], service.LAST_PROMPT_NOTE)
        self.assertEqual([x["id"] for x in d["prompt"]["lore"]], [x["id"] for x in d["last_turn"]["lore"]])
        self.assertIn({"id": "debt", "name": "The debt"}, d["last_turn"]["lore"])
        self.assertTrue(all("tokens" in layer for layer in d["prompt"]["layers"]))
        self.assertEqual(d["prompt"]["voice"], "")
        last = d["last_turn"]
        self.assertEqual(last["text"], '[Mara Vell] "The lantern is out," she says.')
        ch = last["changes"]
        self.assertEqual(ch["proposal"], {"place": "The lighthouse", "arrived": ["Nobody Known"]})
        self.assertEqual(ch["pending"], False)
        self.assertTrue(ch["rejected"])
        self.assertEqual(self.t.campaigns.load_state(self.cid).state_revision, d["state"]["state_revision"])

    def test_recall_is_rebuilt_too(self):
        def search(store, cid, state, events, voice, *queries):
            return [{"seq": 0, "text": f"RECALLED for {voice.id if voice else 'the narrator'}"}]
        old, service.recall_mod.search = service.recall_mod.search, search
        try:
            self.model.tokens = ["Gulls cry."]
            self.turn("I wait.")
            sent = self.model.prompts[-1][0]
            self.assertIn("RECALLED for the narrator", json.dumps(sent))
            self.assertEqual(self.debug()["prompt"]["messages"], sent)
        finally:
            service.recall_mod.search = old

    def test_the_changes_shown_are_the_last_turns_own(self):
        self.model.tokens = ["Gulls cry."]
        self.model.extract = json.dumps({"place": "The lighthouse"})
        self.turn("I walk to the lighthouse.")
        self.model.extract = json.dumps({"time": "Midnight"})
        asyncio.run(service.gm_narration(self.t, self.model, self.cid,
                                         [{"speaker": "", "member_id": "", "text": "Midnight comes."}], True))
        self.assertEqual(self.debug()["last_turn"]["changes"]["proposal"], {"place": "The lighthouse"})

    def test_a_note_isnt_kept_so_it_isnt_in_the_rebuilt_prompt(self):
        self.model.tokens = ["Gulls cry."]
        self.turn("I wait.\n((make it eerie))")
        self.assertIn("make it eerie", json.dumps(self.model.prompts[-1][0]))
        self.assertNotIn("make it eerie", json.dumps(self.debug()["prompt"]["messages"]))

    def test_a_core_ais_turn_is_rebuilt_in_their_voice(self):
        service.change_cast(self.t, self.cid, self.mara.id, CastChange(action="promote", tier="core"))
        self.model.tokens = ['[Mara Vell] "Well?"']
        self.turn("I nod to Mara.")
        d = self.debug()
        self.assertEqual(d["prompt"]["voice"], self.mara.id)
        self.assertEqual(d["prompt"]["messages"], self.model.prompts[-1][0])
        self.assertEqual(d["last_turn"]["voice"], self.mara.id)

    def test_changes_still_coming_are_marked_pending(self):
        self.model.tokens = ["Gulls cry."]
        self.turn("I wait.", changes_after=True)
        d = self.debug()
        self.assertEqual(d["last_turn"]["changes"]["pending"], False)                # the update came
        ev = [e for e in self.t.campaigns.read_timeline(self.cid) if e.type == "state_update"][-1]
        service.rollback(self.t, self.cid, ev.revision - 1)                          # undo just that update
        self.assertEqual(self.debug()["last_turn"]["changes"]["pending"], True)

    def test_a_turn_whose_base_isnt_kept_has_no_prompt(self):
        self.model.tokens = ["Gulls cry."]
        self.turn("I wait.")
        last = [e for e in self.t.campaigns.read_timeline(self.cid) if e.type == "narration"][-1]
        (self.t.campaigns._folder(self.cid) / "checkpoints" / f"{last.revision - 1}.json").unlink()
        d = self.debug()
        self.assertEqual((d["prompt"], d["prompt_note"]), (None, service.NOT_KEPT))
        self.assertEqual(d["last_turn"]["event_id"], last.id)

    def test_the_last_turn_is_shown_after_a_gms_change_too(self):
        self.model.tokens = ["Gulls cry."]
        self.turn("I wait.")
        sent = self.model.prompts[-1][0]
        service.change_scene(self.t, self.cid, SceneChange(date="Dusk"))
        d = self.debug()
        self.assertEqual(d["prompt"]["messages"], sent)
        self.assertEqual(d["state"]["date"], "Dusk")

    def test_notes_records_and_summaries(self):
        st = self.t.campaigns.load_state(self.cid)
        st.memories[self.mara.id] = [MemberNote(text="Wren paid with a story.")]
        st.scene_records = [SceneRecord(scene=0, location="The pier")]
        st.session_summary, st.summary_through = "Wren came by ferry.", 2
        self.t.campaigns.commit(self.cid, [Event(type="memory_folded", source="model")], st, st.state_revision)
        d = self.debug()
        self.assertEqual(d["notes"][self.mara.id]["name"], "Mara Vell")
        self.assertEqual([n["text"] for n in d["notes"][self.mara.id]["notes"]], ["Wren paid with a story."])
        self.assertEqual(d["scene_records"][0]["location"], "The pier")
        self.assertEqual((d["summary"]["text"], d["summary"]["through"], d["summary"]["history"]),
                         ("Wren came by ferry.", 2, []))


class Api(ApiBase):
    def test_the_debug_route(self):
        cid, *_ = self.start()
        self.model.tokens = ["Gulls cry."]
        self.post(f"/campaigns/{cid}/turn", {"input": "I wait."}, 200)
        d = self.c.get(f"{self.base}/campaigns/{cid}/debug").json()
        self.assertEqual(d["prompt"]["messages"], self.model.prompts[-1][0])
        self.assertEqual(self.c.get(f"{self.base}/campaigns/nope/debug").status_code, 404)


if __name__ == "__main__":
    unittest.main()
