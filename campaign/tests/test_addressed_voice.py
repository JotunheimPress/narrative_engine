"""The character the player speaks to answers the turn (ADDRESSED_VOICE_PLAN.md S-1). No model needed."""
from __future__ import annotations

import json

from campaign import cast, scene_limits, service
from campaign.models import CampaignOptionsRequest, CastChange, SceneChange
from campaign.tests.test_narrator import TurnsBase


class Addressed(TurnsBase):
    def setUp(self):
        super().setUp()
        self.both()
        self.model.tokens = ['[Mara Vell] "Aye."']

    def both(self):
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id, self.tom.id]))

    def who(self, text, **kw):
        """Who answered: a member id, or "" for the narrator."""
        return self.turn(text, **kw)[-1]["voice"]

    def state(self):
        return self.t.campaigns.load_state(self.cid)

    def test_the_one_character_named_is_the_one_addressed(self):
        st, tpls = self.state(), service.load(self.t, self.cid).templates
        named = lambda text: getattr(cast.addressed(st, text, tpls), "id", None)   # noqa: E731
        self.assertEqual(named("I ask Mara about the lantern."), self.mara.id)
        self.assertEqual(named("Tom, what did you see?"), self.tom.id)
        self.assertIsNone(named("I look around the pier."))                      # nobody
        self.assertIsNone(named("I ask Mara and Old Tom about the lantern."))    # two
        self.assertIsNone(named("I glance at Mara's lantern."))                  # hers, not her
        self.assertIsNone(named("I glance at Old Tom\u2019s boat."))
        self.assertEqual(named("I glance at Tom's boat and turn to Mara."), self.mara.id)
        self.assertIsNone(named("Wren here. Anyone about?"))                     # the player's own name
        self.assertEqual(named("Mara, it's me, Wren."), self.mara.id)
        for to_her in ("Thank you, Mara.", "I'm good, Mara... thanks.", "And Mara\u2026 that is astute!",
                       "You're fine, Miss Vell *I say politely*", "*smiles at Mara* The fish is good.",
                       "It's cold. I turn to Mara.", "Mara, is Old Tom always like this?"):
            self.assertEqual(named(to_her), self.mara.id, to_her)
        for to_her in ('"Mara, what did you see?"', "\u201cMara, hello\u201d", 'I nod. "Mara, show me."',
                       "I ask Mara what's wrong.", "I tell Mara it's fine.", "Hey Mara, pass the salt", "Hello Mara",
                       "Good morning Mara.", "Mara can you help me?", "I turn to Mrs. Vell and ask."):
            self.assertEqual(named(to_her), self.mara.id, to_her)
        self.assertIsNone(named("Mara, they are friends. *I smile at Tom*"))      # to both
        for about_her in ("Mara keeps the lantern, they say.","My sister and Mara have the same enthusiasm.", "I'm sure Mara knows the way.",
                          "Everyone says Mara keeps the lantern."):
            self.assertIsNone(named(about_her), about_her)                       # about her, not to her
        self.assertIsNone(cast.addressed(st, "I ask Mara.", {self.tom.id: tpls[self.tom.id]}))   # nothing to write her from
        st.cast[self.mara.id].held = True                                        # the GM voices her
        self.assertIsNone(named("I ask Mara about the lantern."))
        st.cast[self.mara.id].held = False
        st.cast[self.mara.id].presence = "absent"
        self.assertIsNone(named("I ask Mara about the lantern."))
        self.assertEqual(named("Tom, where has Mara gone?"), self.tom.id)        # someone away doesn't count

    def test_they_answer_alone_and_stay_who_they_were(self):
        done = self.turn("I ask Mara about the lantern.")[-1]
        self.assertEqual(done["voice"], self.mara.id)
        prompt = self.model.prompts[0][0]
        self.assertTrue(prompt[0]["content"].startswith("You are Mara Vell in a long-running"))
        self.assertIn("Write Mara Vell's response", prompt[-1]["content"])
        self.assertEqual([s["member_id"] for s in done["segments"]], [self.mara.id])
        m = self.state().cast[self.mara.id]
        self.assertEqual((m.tier, m.role), ("side", "npc"))                      # not made the core AI
        self.assertIsNone(cast.core_ai(self.state()))
        narration = [e for e in self.t.campaigns.read_events(self.cid) if e.type == "narration"][-1]
        self.assertEqual(narration.provenance["voice"], self.mara.id)
        self.assertEqual(service.preview(self.t, self.cid, "Tom, what did you see?")["voice"], self.tom.id)

    def test_other_turns_are_the_narrators(self):
        for text, kw in (("I look around the pier.", {}),
                         ("I ask Mara and Old Tom about the lantern.", {}),
                         ("I ask Mara about the lantern.", {"mode": "narrate"}),
                         ("Goodbye, Mara. I walk to the lighthouse.", {}),       # the player's character goes
                         ("Mara, wake me then.", {"direction": scene_limits._BEATS["time"]}),   # Time skip
                         ("Mara, look at this.", {"direction": "Raise the stakes."}),           # any button
                         ("Mara, look at this.\n((have Old Tom interrupt))", {}),               # a note
                         ("Mara, I call for Tippy.", {}),                        # someone is called in
                         ("", {"direction": "Mara hums."})):                     # no action of the player's
            self.assertEqual(self.who(text, **kw), "", text or kw)
            self.both()

    def test_words_about_places_times_and_people_away_are_still_theirs(self):
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id]))
        for text in ("Mara, did you go to the lighthouse yesterday?", "Mara, where has Old Tom gone?"):
            self.assertEqual(self.who(text), self.mara.id, text)

    def test_talk_about_another_time_doesnt_move_the_clock(self):
        before = self.state().date
        self.model.extract = json.dumps({})
        self.assertEqual(self.who("Mara, tomorrow after supper, then?"), self.mara.id)
        self.assertNotIn("moves on", self.model.prompts[-1][0][-1]["content"])    # no heading asked of her writer
        self.assertEqual(self.state().date, before)
        self.who("Tomorrow after supper, then?")                                 # the narrator's turn may
        self.assertIn("moves on", self.model.prompts[-1][0][-1]["content"])

    def test_the_others_dont_fade_while_one_is_spoken_to(self):
        st = self.state()
        st.cast[self.tom.id].tier = "associate"
        self.t.campaigns.commit(self.cid, [], st, st.state_revision)
        self.model.extract = "{}"
        for _ in range(8):
            self.who("Mara, go on.")
        tom = self.state().cast[self.tom.id]
        self.assertEqual((tom.presence, tom.quiet), ("present", 0))
        for _ in range(8):
            self.who("Mara, go on.", mode="narrate")                             # the narrator left him out
        self.assertNotEqual(self.state().cast[self.tom.id].presence, "present")

    def test_a_campaign_can_turn_it_off(self):
        service.set_options(self.t, self.cid, CampaignOptionsRequest(addressed_voice=False))
        self.assertEqual(self.who("I ask Mara about the lantern."), "")
        service.set_options(self.t, self.cid, CampaignOptionsRequest(addressed_voice=True))
        self.assertEqual(self.who("I ask Mara about the lantern."), self.mara.id)

    def test_a_core_ai_in_the_scene_still_answers(self):
        service.change_cast(self.t, self.cid, self.tom.id, CastChange(action="promote", tier="core"))
        self.model.tokens = ['[Old Tom] "Hm."']
        self.assertEqual(self.who("I ask Mara about the lantern."), self.tom.id)
        service.change_cast(self.t, self.cid, self.tom.id, CastChange(action="presence", presence="absent"))
        self.model.tokens = ['[Mara Vell] "Aye."']
        self.assertEqual(self.who("I ask Mara about the lantern."), self.mara.id)   # the core AI is away

    def test_another_take_is_theirs_unless_asked_otherwise(self):
        self.turn("I ask Mara about the lantern.")
        self.assertEqual(self.who("", retake=True), self.mara.id)
        self.assertIn("Write Mara Vell's response", self.model.prompts[-1][0][-1]["content"])
        self.assertIsNone(service._replay_voice(self.state(), ""))                  # the narrator's take
        self.assertIsNone(service._replay_voice(self.state(), "nobody"))
        self.model.tokens = ['[Old Tom] "Hm."']
        self.assertEqual(self.who("Tom, what about you?", retake=True), self.tom.id)   # a new action: chosen again
        self.model.tokens = ["Fog rolls in."]
        self.assertEqual(self.who("", retake=True, mode="narrate"), "")             # the way out
        self.assertEqual(self.who("", retake=True), "")                             # and the narrator's stays theirs
