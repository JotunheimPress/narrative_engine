"""A core AI for the scene (#32, MYTHWARDEN_GM_PLAN.md S-6), ported from Whimsy's phase 9a with its
fixes #111, #114 and #148: the GM makes one present side character the scene's core AI, voiced from
their own prompt, while the narrator runs everyone else.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import json
import unittest

from campaign import cast as cast_mod
from campaign.narrator import system_text
from campaign.files import open_tenant
from campaign.models import Event, MemberNote
from campaign.tests.test_api import ApiBase, events


class CoreAi(ApiBase):
    def cast(self, cid, member, body, status=200):
        if isinstance(body, str):
            body = {"action": body}
        return self.post(f"/campaigns/{cid}/cast/{member}", body, status)

    def core(self, cid, member, status=200):
        return self.cast(cid, member, {"action": "promote", "tier": "core"}, status)

    def store(self):
        return open_tenant(self.root, "local").campaigns

    def state(self, cid):
        return self.store().load_state(cid)

    def turn(self, cid, body):
        return events(self.post(f"/campaigns/{cid}/turn", body, 200).text)[-1][1]

    # ---- the cast rules ----
    def test_one_at_a_time_for_the_scene_they_are_in(self):
        cid, mara, tom, *_ = self.start()
        r = self.core(cid, tom["id"], 400)                                  # not in the scene
        self.assertEqual(r.json()["detail"], "Old Tom has to be in the scene to be its core AI")
        self.cast(cid, tom["id"], {"action": "presence", "presence": "present"})
        m = self.core(cid, mara["id"]).json()["member"]
        self.assertEqual((m["tier"], m["role"], m["history"][-1]["reason"]), ("core", "primary_ai", "core AI for this scene"))
        self.core(cid, tom["id"])                                           # another: Mara goes back to side
        st = self.state(cid)
        self.assertEqual(cast_mod.core_ai(st).id, tom["id"])
        self.assertEqual((st.cast[mara["id"]].tier, st.cast[mara["id"]].role), ("side", "npc"))
        self.assertEqual(st.cast[mara["id"]].history[-1].reason, "Old Tom became the core AI")

        self.post(f"/campaigns/{cid}/scene", {"location": "The vault", "present": [tom["id"]]}, 200)
        st = self.state(cid)
        self.assertIsNone(cast_mod.core_ai(st))                             # a new scene starts with none
        self.assertEqual(st.cast[tom["id"]].history[-1].reason, "the scene ended")
        kept = st.state_revision
        self.core(cid, tom["id"])
        self.cast(cid, tom["id"], {"action": "presence", "presence": "nearby"})
        self.assertIsNone(cast_mod.core_ai(self.state(cid)))               # leaving ends it
        self.cast(cid, tom["id"], {"action": "presence", "presence": "present"})
        self.core(cid, tom["id"])
        self.cast(cid, tom["id"], "archive")
        self.assertIsNone(cast_mod.core_ai(self.state(cid)))               # so does archiving
        self.cast(cid, tom["id"], "restore")
        self.cast(cid, tom["id"], {"action": "presence", "presence": "present"})
        rev = self.core(cid, tom["id"]).json()["revision"]
        self.cast(cid, tom["id"], {"action": "demote", "tier": "associate"}, 400)
        self.cast(cid, tom["id"], {"action": "demote"})                    # back to side
        self.assertEqual(self.state(cid).cast[tom["id"]].tier, "side")
        self.post(f"/campaigns/{cid}/rollback", {"revision": rev}, 200)    # rollback brings it back
        self.assertEqual(cast_mod.core_ai(self.state(cid)).id, tom["id"])
        self.post(f"/campaigns/{cid}/rollback", {"revision": kept}, 200)
        self.assertIsNone(cast_mod.core_ai(self.state(cid)))

    def test_who_cant_be_the_core_ai(self):
        cid, mara, tom, *_ = self.start()
        pid = self.state(cid).player().id
        self.core(cid, pid, 400)
        self.cast(cid, mara["id"], "hold")
        r = self.core(cid, mara["id"], 400)
        self.assertEqual(r.json()["detail"], "Mara Vell is held by the GM: release them first")
        self.cast(cid, mara["id"], "release")
        self.core(cid, mara["id"])
        r = self.cast(cid, mara["id"], "hold", 400)
        self.assertEqual(r.json()["detail"], "Mara Vell is the core AI: send them back to side first")
        self.cast(cid, mara["id"], "pin", 400)
        self.cast(cid, tom["id"], {"action": "presence", "presence": "present"})
        self.cast(cid, tom["id"], {"action": "demote", "tier": "associate"})
        r = self.core(cid, tom["id"], 400)
        self.assertEqual(r.json()["detail"], "only a side character can be the core AI: promote them to side first")
        st = self.state(cid)                                                # no template: only possible by hand
        st.cast[tom["id"]].tier, st.cast[tom["id"]].template_id = "side", ""
        with self.assertRaisesRegex(cast_mod.CastError, "the core AI needs a template"):
            cast_mod.change(st, tom["id"], "promote", tier="core")

    def test_the_model_never_makes_or_suggests_a_core_ai(self):
        cid, mara, *_ = self.start()
        self.model.tokens = ['[Mara Vell] "Evening."']
        self.model.extract = json.dumps({"promote": [{"name": "Mara Vell", "why": "she matters"}]})
        self.turn(cid, {"input": "I wave."})
        st = self.state(cid)
        self.assertIsNone(cast_mod.core_ai(st))
        self.assertEqual([s for s in st.suggestions if s.member_id == mara["id"]], [])

    # ---- the core AI's own prompt ----
    def _knowing_world(self):
        mara = self.post("/templates", {"name": "Mara Vell", "description": "The lamplighter. MARADESC",
                                        "secret_ids": ["debt"]}, 201).json()
        tom = self.post("/templates", {"name": "Old Tom", "description": "The ferryman.",
                                       "secret_ids": ["toll"]}, 201).json()
        lore = [{"id": "debt", "name": "The debt", "keys": ["debt"], "content": "OWNSECRET Mara owes the sea.",
                 "visibility": "narrator"},
                {"id": "toll", "name": "The toll", "keys": ["ferry"], "content": "TOMSECRET Tom skims the toll.",
                 "visibility": "narrator"},
                {"id": "storm", "name": "The storm", "keys": ["storm"], "content": "NARRATORONLY a storm comes.",
                 "visibility": "narrator"},
                {"id": "pier", "name": "The pier", "keys": ["pier"], "content": "PUBLICLORE Old and creaking."}]
        world = self.post("/worlds", {"name": "Lantern Harbor", "cast": [mara["id"], tom["id"]], "lore": lore}, 201).json()
        player = self.post("/players", {"name": "Wren"}, 201).json()
        sc = self.post("/scenarios", {"name": "Arrival", "world_id": world["id"], "start_location": "The pier",
                                      "cast": [mara["id"], tom["id"]]}, 201).json()
        cid = self.post("/campaigns", {"world_id": world["id"], "player_id": player["id"],
                                       "scenario_id": sc["id"]}, 201).json()["campaign"]["id"]
        return cid, mara, tom

    def test_their_prompt_holds_only_what_they_know_and_saw(self):
        cid, mara, tom = self._knowing_world()
        self.cast(cid, mara["id"], {"action": "presence", "presence": "absent"})
        self.model.tokens = ['[Old Tom] "Mara Vell owes money, you know. ABSENTTURN"']
        self.turn(cid, {"input": "I ask Tom about the lamplighter."})     # named, but not there
        self.cast(cid, mara["id"], {"action": "presence", "presence": "present"})
        self.core(cid, mara["id"])
        prev = self.post(f"/campaigns/{cid}/preview", {"input": "The storm, the ferry, the pier and the debt?",
                                                       "mode": "core"}, 200).json()
        self.assertEqual(prev["voice"], mara["id"])
        prompt = json.dumps(prev["messages"])
        self.assertTrue(prev["messages"][0]["content"].startswith("You are Mara Vell"))
        for there in ("MARADESC", "OWNSECRET", "PUBLICLORE"):
            self.assertIn(there, prompt)
        for gone in ("TOMSECRET", "NARRATORONLY", "ABSENTTURN"):
            self.assertNotIn(gone, prompt)
        narr = self.post(f"/campaigns/{cid}/preview", {"input": "The storm?", "mode": "narrate"}, 200).json()
        self.assertEqual(narr["voice"], "")
        self.assertIn("Mara Vell is this scene's core character, played by another writer",
                      system_text(narr["messages"]))
        self.assertIn("NARRATORONLY", json.dumps(narr["messages"]))         # the narrator still knows

    def test_they_see_all_their_notes_and_side_characters_three(self):
        """Whimsy #95: with three, a core AI back in the scene saw only the latest notes."""
        cid, mara, *_ = self.start()
        st = self.state(cid)
        st.memories[mara["id"]] = [MemberNote(text=f"note {i}") for i in range(6)]
        self.store().commit(cid, [Event(type="memory_folded", source="model")], st, st.state_revision)
        side = system_text(self.post(f"/campaigns/{cid}/preview", {"input": "Hi."}, 200).json()["messages"])
        self.assertIn("Remembers about Wren: note 3; note 4; note 5", side)
        self.assertNotIn("note 2", side)
        self.core(cid, mara["id"])
        core = self.post(f"/campaigns/{cid}/preview", {"input": "Hi.", "mode": "core"}, 200).json()["messages"][0]["content"]
        self.assertIn("Remembers about Wren: note 0; note 1; note 2; note 3; note 4; note 5", core)

    def test_a_member_keeps_up_to_twelve_notes(self):
        from campaign import memory
        notes = memory.add_notes([], [MemberNote(text=f"n{i}") for i in range(14)])
        self.assertEqual((len(notes), memory.NOTES_CAP, notes[0].text), (12, 12, "n2"))

    def _fold(self, cid):
        st = self.state(cid)
        last = self.store().read_events(cid)[-1].seq
        self.store().commit(cid, [Event(type="memory_folded", source="model")],
                            st.model_copy(update={"session_summary": "SUMMARYMARK", "summary_through": last}),
                            st.state_revision)

    def test_a_summary_is_theirs_only_if_they_saw_everything(self):
        cid, mara, tom = self._knowing_world()
        self.model.tokens = ['[Mara Vell] "Evening."']
        self.turn(cid, {"input": "I wave."})
        self._fold(cid)
        self.core(cid, mara["id"])
        prev = self.post(f"/campaigns/{cid}/preview", {"input": "Hm?", "mode": "core"}, 200).json()
        self.assertIn("SUMMARYMARK", prev["messages"][0]["content"])

        cid, mara, tom = self._knowing_world()
        self.cast(cid, mara["id"], {"action": "presence", "presence": "absent"})
        self.model.tokens = ['[Old Tom] "Evening."']
        self.turn(cid, {"input": "I wave."})                                 # she wasn't there
        self._fold(cid)
        self.cast(cid, mara["id"], {"action": "presence", "presence": "present"})
        self.core(cid, mara["id"])
        prev = self.post(f"/campaigns/{cid}/preview", {"input": "Hm?", "mode": "core"}, 200).json()
        self.assertNotIn("SUMMARYMARK", json.dumps(prev["messages"]))

    def test_a_core_ai_who_missed_part_of_the_story_gets_only_the_scenes_they_were_in(self):
        from campaign.models import SceneRecord
        cid, mara, tom = self._knowing_world()
        self.cast(cid, mara["id"], {"action": "presence", "presence": "absent"})
        self.model.tokens = ['[Old Tom] "Evening."']
        self.turn(cid, {"input": "I wave."})                                 # she wasn't there
        self._fold(cid)
        self.cast(cid, mara["id"], {"action": "presence", "presence": "present"})
        on = self.store().read_events(cid)[-1].id                            # an event on the timeline
        st = self.state(cid)
        st = st.model_copy(update={"scene_records": [
            SceneRecord(scene=1, location="The pier", present=[mara["id"], tom["id"]], text="- HERSCENE", event_id=on),
            SceneRecord(scene=2, present=[tom["id"]], text="- TOMSCENE", event_id=on),
            SceneRecord(scene=3, present=[mara["id"]], text="- UNDONESCENE", event_id="rolled-back")]})
        self.store().commit(cid, [Event(type="scene_recorded", source="model")], st, st.state_revision)
        self.core(cid, mara["id"])
        prev = json.dumps(self.post(f"/campaigns/{cid}/preview", {"input": "Hm?", "mode": "core"}, 200).json()["messages"])
        self.assertIn("Scene 1 (The pier), which you were in:\\n- HERSCENE", prev)
        self.assertNotIn("TOMSCENE", prev)
        self.assertNotIn("UNDONESCENE", prev)
        self.assertNotIn("SUMMARYMARK", prev)

    # ---- who answers a turn ----
    def test_a_turn_goes_to_the_core_ai_unless_narrate_or_a_call(self):
        cid, mara, tom, *_ = self.start()
        self.cast(cid, tom["id"], {"action": "presence", "presence": "present"})
        self.core(cid, mara["id"])
        self.model.tokens = ['[Mara Vell] "Late again." She smiles.\n\nShe sets the lamp down.\n\nMeanwhile:\n\n'
                             '[Old Tom] "Evening."']
        done = self.turn(cid, {"input": "I wave."})
        self.assertEqual(done["voice"], mara["id"])
        self.assertTrue(self.model.prompts[-1][0][0]["content"].startswith("You are Mara Vell"))
        self.assertEqual(self.model.prompts[-1][1]["max_tokens"], 350)
        self.assertEqual([(s["member_id"], s["text"]) for s in done["segments"]], [
            (mara["id"], '"Late again." She smiles.'), (mara["id"], "She sets the lamp down."),
            ("", "Meanwhile:"), (tom["id"], '"Evening."')])                 # others' lines stay (#111)
        ev = [e for e in self.store().read_events(cid) if e.type == "narration"][-1]
        self.assertEqual(ev.provenance["voice"], mara["id"])

        self.model.tokens = ['[Mara Vell] "Hi."\n\nThe fog thickens.']
        done = self.turn(cid, {"input": "", "mode": "narrate"})            # no action needed
        self.assertEqual(done["voice"], "")
        self.assertEqual([s["text"] for s in done["segments"]], ["The fog thickens."])   # never writes her
        self.assertTrue(done["tidied"])

        self.model.tokens = ["A small figure hurries over."]
        done = self.turn(cid, {"input": "I call for Tippy."})              # a call goes to the narrator
        self.assertEqual(done["voice"], "")
        self.model.tokens = ['[Mara Vell] "Hm."']
        self.assertEqual(self.turn(cid, {"input": "", "mode": "core"})["voice"], mara["id"])

    def test_modes_are_checked_before_the_stream(self):
        cid, mara, *_ = self.start()
        r = self.post(f"/campaigns/{cid}/turn", {"input": "", "mode": "core"}, 400)
        self.assertEqual(r.json()["detail"],
                         "nobody is the core AI in this scene: the GM makes a side character who is here the core AI")
        self.post(f"/campaigns/{cid}/turn", {"input": "hi", "mode": "fly"}, 400)
        self.post(f"/campaigns/{cid}/preview", {"input": "hi", "mode": "core"}, 400)
        self.assertEqual(self.model.prompts, [])
        self.model.tokens = ["The fog thickens."]
        self.assertEqual(self.turn(cid, {"input": "I wave."})["voice"], "")  # no core AI: the narrator

    def test_an_opening_about_someone_else_goes_to_them(self):
        cid, mara, tom, *_ = self.start()
        self.cast(cid, tom["id"], {"action": "presence", "presence": "present"})
        self.core(cid, mara["id"])
        self.model.tokens = ['[Mara Vell] Old Tom raises an eyebrow. "Late," he says.\n\n[Mara Vell] "Always."']
        done = self.turn(cid, {"input": "I wave."})
        self.assertEqual([s["member_id"] for s in done["segments"]], [tom["id"], mara["id"]])

    def test_a_misspelt_tag_on_their_turn_is_theirs_not_a_new_person(self):
        """The live check (S-8): the core AI tagged itself "[Mara Vells]", which made a new member."""
        cid, mara, *_ = self.start()
        self.core(cid, mara["id"])
        self.model.tokens = ['[Mara Vells] Her hand stops.\n\n[Mara Vell\'s] "Not paid for."\n\n'
                             '[Harbourmaster Quill] "Evening."']
        done = self.turn(cid, {"input": "I point at the dark lantern."})
        self.assertEqual([s["member_id"] for s in done["segments"]][:2], [mara["id"], mara["id"]])
        names = [m.display_name for m in self.state(cid).cast.values()]
        self.assertNotIn("Mara Vells", names)
        self.assertNotIn("Mara Vell's", names)
        self.assertIn("Harbourmaster Quill", names)                 # someone else stays someone else
        from campaign.narrator import near_name
        self.assertFalse(near_name("Mara", "Mara Vell"))
        self.assertFalse(near_name("Tom", "Tim"))                   # too short to guess

    def test_leaving_in_a_turn_ends_it(self):
        cid, mara, *_ = self.start()
        self.core(cid, mara["id"])
        self.model.tokens = ["Mara Vell slips out into the fog."]
        self.model.extract = json.dumps({"left": ["Mara Vell"]})
        done = self.turn(cid, {"input": "", "mode": "narrate"})
        self.assertIn("Mara Vell is no longer the core AI (left the scene)", done["changes"])
        self.assertIsNone(cast_mod.core_ai(self.state(cid)))

    def test_a_scenario_can_start_with_a_core_ai_in_its_opening_scene(self):
        mara, tom, world, player, sc = self.world()
        for who, core in ((mara, True), (tom, False)):
            s2 = self.post("/scenarios", {**{k: sc[k] for k in ("name", "world_id", "start_location", "cast")},
                                          "initial_state": {"core_ai_id": who["id"]}}, 201).json()
            camp = self.post("/campaigns", {"world_id": world["id"], "player_id": player["id"],
                                            "scenario_id": s2["id"]}, 201).json()
            cid = camp["campaign"]["id"]
            got = cast_mod.core_ai(self.state(cid))
            first = self.store().read_events(cid)[0]
            if core:
                self.assertEqual(got.id, mara["id"])
                self.assertNotIn("core_ai_note", first.payload)
            else:
                self.assertIsNone(got)
                self.assertEqual(first.payload["core_ai_note"],
                                 "Old Tom can only be the core AI if they're in the opening scene: left out.")

    def test_a_draft_keeps_its_mode(self):
        cid, mara, *_ = self.start()
        self.core(cid, mara["id"])
        self.model.tokens = ['[Mara Vell] "Evening."']
        d = events(self.post(f"/campaigns/{cid}/turn", {"input": "I wave.", "draft": True}, 200).text)[-1][1]
        self.assertEqual((d["mode"], d["voice"]), ("", mara["id"]))
        done = self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/approve", {}, 200).json()
        self.assertEqual(done["voice"], mara["id"])


if __name__ == "__main__":
    unittest.main()
