"""S-6 of WHIMSY_CHAT_PLAN.md: the relationship grows from each reply, with mood, milestones and moments.
Ported from companion's tests/test_relationship_engine.py (its snapshot, unchanged), test_relationship_feel.py
and test_relationship_grounding.py, with the pairing routes and the `intimacy` switch (D-14);
chat/tests/test_on_pg.py runs the API ones again on Postgres."""
from __future__ import annotations

import asyncio
import json
import unittest

from muninn import episodic

from campaign.models import Template
from chat.tests import told
from chat import bond, emotion
from chat import relationship as R
from chat.models import ChatTurn, PairingContext, Relationship
from chat.tests import relationship_cases
from chat.tests.test_turn import Gate, HeldModel, TurnBase

REPLY = "Mira presses her hand to her heart. 'Nobody has ever done that for me.'"


class Engine(unittest.TestCase):
    def test_engine_matches_snapshot(self):
        want = json.loads(relationship_cases.DATA.read_text())
        got = relationship_cases.whimsy()
        for key in want:
            self.assertEqual(got[key], want[key], f"relationship engine changed: {key}")
        self.assertEqual(set(got), set(want))

    def test_chats_own_the_engine(self):
        # Chats use their own copy (D-2), never Muninn's, which has drifted.
        from chat import service
        self.assertIs(service.R, R)
        self.assertIs(bond.R, R)
        self.assertEqual(R.__name__, "chat.relationship")

    def test_the_off_descriptor_keeps_everything_but_the_physical_side(self):
        rel = Relationship(affection=60, trust=50, attraction=45, physical_willingness=40, tension=30)
        for spec in ("", "he/him", "they/them"):
            pr = R.Pronouns.parse(spec)
            on, boundary = bond.notes(rel, "Mira", "Eli", -50, 20, pr, True)
            off, none = bond.notes(rel, "Mira", "Eli", -50, 20, pr, False)
            self.assertTrue(boundary.startswith("[Boundary reminder]"))
            self.assertEqual(none, "")
            self.assertIn("Physical comfort right now", on)
            for gone in ("Physical", "physical", "consent", "kissing", "sensual"):
                self.assertNotIn(gone, off)
            self.assertIn(f"Emotional openness: {R.emotional_level(rel)}. This relationship carries social stigma", off)
            self.assertTrue(off.endswith("do not skip ahead of this level."))
            self.assertEqual(off, on.replace(". " + R._physical_clause(rel, "Mira", "Eli", pr) + bond._consent(pr), ".", 1))

    def test_the_card_gives_power_and_social_and_a_pairing_overrides_them(self):
        t = Template(name="Mira", extra={"card": {"unmapped": {"power_dynamic": 70, "social_acceptance": 20}}})
        self.assertEqual(bond.card_context(t), (70.0, 20.0))
        self.assertEqual(bond.card_context(Template(name="Mira")), (0.0, 50.0))
        wild = Template(name="Mira", extra={"card": {"unmapped": {"power_dynamic": "lots", "social_acceptance": 400}}})
        self.assertEqual(bond.card_context(wild), (0.0, 100.0))
        self.assertEqual(bond.context(Relationship(power_dynamic=-10, social_acceptance=None), t), (-10, 20.0))

    def test_mood_holds_on_neutral_and_moves_by_the_ema(self):
        from chat.models import MoodState
        mood = MoodState(valence=0.5, mood="joy")
        bond.move_mood(mood, "neutral")
        self.assertEqual((mood.valence, mood.mood), (0.5, "joy"))
        bond.move_mood(mood, "anger")
        self.assertEqual((mood.valence, mood.mood), (round(0.5 * 0.65 + emotion.valence_of("anger") * 0.35, 3), "anger"))
        for _ in range(30):
            bond.move_mood(mood, "anger")
        self.assertGreaterEqual(mood.valence, -1.0)


class RelBase(TurnBase):
    def setUp(self):
        super().setUp()
        self.model.tokens = [REPLY]

    def rel(self):
        return self.tenant().chats.pairing(self.mira["id"], self.eli["id"]).relationship

    def seed_rel(self, **axes):
        store = self.tenant().chats
        p = store.pairing(self.mira["id"], self.eli["id"])
        p.relationship = p.relationship.model_copy(update=axes)
        store.save_pairing(p, p.revision)

    def moments(self):
        return self.tenant().chats.pairing(self.mira["id"], self.eli["id"]).memory.moments

    def system(self, i=-1):
        return told(self.model.prompts[i][0])

    def intimacy(self, on=True):
        self.assertEqual(self.c.patch(f"{self.base}/chat-settings", json={"intimacy": on}).json()["intimacy"], on)


class Feel(RelBase):
    def test_a_reply_moves_mood_and_the_relationship(self):
        self.model.feel = "admiration"
        done = self.turn(text="hi")[-1][1]
        self.assertEqual(len(self.model.feel_prompts), 1)              # read from the full set
        self.assertTrue(all(e in self.model.feel_prompts[0] for e in emotion.FULL_EMOTIONS))
        rel = self.rel()
        self.assertTrue(rel.affection > 0 and rel.trust > 0 and rel.attraction > 0)
        self.assertEqual((rel.character_id, rel.persona_id), (self.mira["id"], self.eli["id"]))
        chat = self.saved()
        self.assertEqual((chat.mood.mood, chat.mood.valence), ("admiration", round(0.7 * 0.35, 3)))
        self.assertEqual((done["mood"], done["valence"]), ("admiration", chat.mood.valence))
        self.assertEqual(done["relationship"]["affection"], rel.affection)
        self.assertNotIn("milestones", done)

    def test_a_neutral_reply_moves_nothing(self):
        self.turn(text="hi")
        self.assertEqual((self.rel().affection, self.saved().mood.mood), (0.0, "neutral"))

    def test_a_failed_read_is_neutral(self):
        async def broken(*a, **k):
            raise RuntimeError("down")
        orig, emotion.classify = emotion.classify, broken
        try:
            self.assertEqual(self.turn(text="hi")[-1][0], "done")
        finally:
            emotion.classify = orig
        self.assertEqual(self.rel().affection, 0.0)

    def test_another_take_does_not_classify_or_move_anything(self):
        self.model.feel = "joy"
        self.turn(regenerate=True)
        self.assertEqual(self.model.feel_prompts, [])
        self.assertEqual((self.rel().affection, self.saved().mood.mood), (0.0, "neutral"))
        self.assertEqual(self.moments(), [])

    def test_the_stage_gates_lore_in_a_turn(self):
        self.mira = self.template(name="Mira", lore=[{"constant": True, "content": "CLOSE ONLY",
                                                      "extensions": {"min_stage": "Close"}}])
        self.id = self.chat(template_id=self.mira["id"], player_id=self.eli["id"])["id"]
        self.turn(text="hi")
        self.assertNotIn("CLOSE ONLY", self.system())
        self.seed_rel(affection=70, trust=70)
        self.turn(text="hi")
        self.assertIn("CLOSE ONLY", self.system())

    def test_the_relationship_is_in_the_prompt_and_moves_the_next_one(self):
        self.seed_rel(affection=70, trust=70)
        self.turn(text="hi")
        self.assertIn("Relationship between Mira and Eli: Close.", self.system())
        self.assertIn("openly fond, trusting, and emotionally close", self.system())


class Milestones(RelBase):
    def setUp(self):
        super().setUp()
        self.seed_rel(affection=40, trust=38)            # an Acquaintance, one warm reply from Friend
        self.model.feel = "joy"

    def test_a_milestone_toasts_then_its_beat_leads_the_next_reply_once(self):
        done = self.turn(text="hi")[-1][1]
        self.assertEqual(done["milestones"], ["Mira considers you a real friend now."])
        self.assertEqual(self.rel().milestones, ["friends"])
        beat = "Mira and Eli have just become genuine, comfortable friends — let that settled warmth show."
        self.assertEqual(self.saved().pending_milestone, beat)
        self.model.feel = "neutral"
        self.turn(regenerate=True)                         # Another take neither sends nor spends it
        self.assertNotIn("MILESTONE MOMENT", self.system())
        self.assertEqual(self.saved().pending_milestone, beat)
        done = self.turn(text="and now?")[-1][1]
        self.assertIn("MILESTONE MOMENT — " + beat, self.system())
        self.assertEqual(self.saved().pending_milestone, "")
        self.assertNotIn("milestones", done)              # never twice
        self.turn(text="again")
        self.assertNotIn("MILESTONE MOMENT", self.system())

    def test_a_milestone_is_a_moment_even_when_the_move_is_small(self):
        self.turn(text="hi")
        self.assertEqual([m.milestone for m in self.moments()], ["friends"])


class Grounding(RelBase):
    def test_a_strong_reply_is_a_moment_and_grounds_the_next_prompt(self):
        self.model.feel = "gratitude"
        self.turn(text="I paid off your debt to the guild.")
        moments = self.moments()
        self.assertEqual(len(moments), 1)
        self.assertEqual(moments[0].said, "I paid off your debt to the guild.")
        self.assertTrue(moments[0].shown.startswith("Mira presses her hand to her heart."))
        self.assertEqual((moments[0].emotion, moments[0].at), ("gratitude", 4))
        self.turn(text="How are you feeling?")
        self.assertIn('A moment Mira remembers: Eli: "I paid off your debt to the guild."', self.system())

    def test_a_neutral_reply_keeps_nothing(self):
        self.turn(text="Nice weather.")
        self.assertEqual(self.moments(), [])

    def test_continue_keeps_the_moment_without_a_line_of_the_players(self):
        self.model.feel = "gratitude"
        self.turn(continue_turn=True)
        self.assertEqual([m.said for m in self.moments()], [""])

    def test_scenario_chats_move_their_own_relationship_and_keep_no_moments(self):
        sc = self.scenario(trust=10)
        self.id = self.chat(template_id=self.mira["id"], player_id=self.eli["id"], scenario_id=sc["id"])["id"]
        self.model.feel = "gratitude"
        done = self.turn(text="I paid off your debt.")[-1][1]
        self.assertEqual(self.moments(), [])
        self.assertEqual(self.rel().affection, 0.0)                    # the pairing is untouched
        self.assertEqual(self.tenant().chats.pairing(self.mira["id"], self.eli["id"]).revision, 0)
        mine = self.saved().relationship
        self.assertGreater(mine.trust, 10)
        self.assertEqual(done["relationship"]["trust"], mine.trust)
        got = self.c.get(f"{self.base}/chats/{self.id}").json()
        self.assertEqual(got["relationship_summary"]["trust"], mine.trust)
        self.assertNotIn("physical_tier", got["relationship_summary"])  # intimacy off

    def test_a_moment_removed_while_a_reply_streams_stays_removed(self):
        from chat import service
        t = self.tenant()
        service.change_pairing(t, self.mira["id"], self.eli["id"],
                               lambda p: p.memory.moments.append(episodic.Moment(said="old")) or True)
        gate = Gate()
        self.model = HeldModel(gate, tokens=[REPLY])
        self.model.feel = "gratitude"

        async def go():
            run = asyncio.ensure_future(self._collect(
                service.turn(t, self.model, self.id, ChatTurn(text="I paid off your debt."), 8192)))
            await gate.started.wait()
            service.change_pairing(t, self.mira["id"], self.eli["id"],
                                   lambda p: setattr(p.memory, "moments", []) or True)
            service.change_pairing(t, self.mira["id"], self.eli["id"],       # another chat of the pairing
                                   lambda p: p.relationship.milestones.append("close") or True)
            service.set_pairing_context(t, self.mira["id"], self.eli["id"], PairingContext(social_acceptance=10))
            gate.release.set()
            return await run
        evs = asyncio.run(go())
        self.assertIn("message_id", evs[-1])
        self.assertEqual([x.said for x in self.moments()], ["I paid off your debt."])
        rel = self.rel()
        self.assertEqual(rel.social_acceptance, 10)                    # set mid-stream: kept
        self.assertEqual(rel.milestones, ["close"])                    # reached elsewhere meanwhile: kept
        self.assertGreater(rel.trust, 0)                               # and the turn's move landed

    @staticmethod
    async def _collect(gen):
        return [x async for x in gen]


class Intimacy(RelBase):
    def setUp(self):
        super().setUp()
        self.seed_rel(affection=60, trust=60, attraction=60, physical_willingness=25)   # tier 2
        self.model.feel = "love"

    def expected(self, act: int) -> Relationship:
        rel = self.rel()
        R.update(rel, "love", 0.0, 50.0)
        R.escalate(rel, act, 50.0)
        return rel

    def test_off_by_default_the_physical_side_is_never_sent_read_or_moved(self):
        self.assertFalse(self.c.get(f"{self.base}/chat-settings").json()["intimacy"])
        done = self.turn(text="Come here.")[-1][1]
        system, tail = self.system(), self.tail()
        self.assertNotIn("Physical", system)
        self.assertNotIn("consent", system)
        self.assertNotIn("[Boundary reminder]", tail)
        self.assertEqual(self.model.act_prompts, [])
        rel = self.rel()
        self.assertEqual(rel.physical_willingness, 25)
        self.assertGreater(rel.affection, 60)                          # the rest moves
        for k in bond.PHYSICAL_KEYS:
            self.assertNotIn(k, done["relationship"])
        self.assertNotIn("first_kiss", rel.milestones)                 # tier 2 already: never fires off
        self.assertNotIn("first_kiss", " ".join(done.get("milestones", [])))

    def test_off_a_bad_reply_does_not_lower_willingness_either(self):
        self.model.feel = "anger"
        self.turn(text="Go away.")
        self.assertEqual(self.rel().physical_willingness, 25)

    def test_on_it_is_companions_ladder(self):
        self.intimacy()
        self.model.act = "3"
        want = self.expected(3)
        done = self.turn(text="Come here.")[-1][1]
        self.assertIn('Physical comfort right now: Mira is willing up to and including "kissing & making out"',
                      self.system())
        self.assertIn("[Boundary reminder] Mira's physical limit right now", self.tail())
        self.assertEqual(len(self.model.act_prompts), 1)
        rel = self.rel()
        self.assertEqual(rel.physical_willingness, want.physical_willingness)
        self.assertGreater(rel.physical_willingness, 25)
        self.assertEqual(done["relationship"]["physical_tier"], 2)
        self.assertIn("Mira is ready for a first kiss.", done["milestones"])

    def test_on_no_read_below_tier_one_or_on_a_cold_reply(self):
        self.intimacy()
        self.seed_rel(physical_willingness=0)
        self.turn(text="hi")
        self.seed_rel(physical_willingness=25)
        self.model.feel = "anger"
        self.turn(text="hi")
        self.assertEqual(self.model.act_prompts, [])

    def test_a_read_that_raises_is_no_act(self):
        self.intimacy()
        want = self.expected(0)

        async def broken(*a, **k):
            raise RuntimeError("down")
        orig, R.classify_activity = R.classify_activity, broken
        try:
            self.assertEqual(self.turn(text="hi")[-1][0], "done")
        finally:
            R.classify_activity = orig
        self.assertEqual(self.rel().physical_willingness, want.physical_willingness)

    def test_a_failed_read_is_no_act(self):
        self.intimacy()
        self.model.act = "nothing"
        want = self.expected(0)
        self.turn(text="hi")
        self.assertEqual(self.rel().physical_willingness, want.physical_willingness)


class Pairings(RelBase):
    def url(self, t=None, p=None):
        return f"{self.base}/pairings/{t or self.mira['id']}/{p or self.eli['id']}"

    def test_a_new_pairing_reads_the_cards_context(self):
        card = self.template(name="Vex", extra={"card": {"unmapped": {"power_dynamic": 60, "social_acceptance": 30}}})
        got = self.c.get(self.url(card["id"])).json()
        self.assertEqual((got["power_dynamic"], got["social_acceptance"], got["context_overridden"]), (60.0, 30.0, False))
        self.assertEqual((got["stage"], got["revision"], got["milestones"]), ("Stranger", 0, []))
        self.assertEqual(got["memory"]["moments"], [])
        self.assertNotIn("physical_tier", got)
        self.intimacy()
        self.assertEqual(self.c.get(self.url(card["id"])).json()["physical_tier"], 0)

    def test_an_override_is_used_by_the_turn_and_null_goes_back_to_the_card(self):
        r = self.c.put(self.url(), json={"social_acceptance": 10})
        self.assertEqual(r.status_code, 200, r.text)
        got = r.json()
        self.assertEqual((got["power_dynamic"], got["social_acceptance"], got["context_overridden"]), (0.0, 10.0, True))
        self.c.put(self.url(), json={"power_dynamic": -60})            # leaves social alone
        self.turn(text="hi")
        self.assertIn("This relationship carries social stigma", self.system())
        self.assertIn("Eli holds real power or authority over Mira", self.system())
        got = self.c.put(self.url(), json={"social_acceptance": None}).json()
        self.assertEqual((got["power_dynamic"], got["social_acceptance"]), (-60.0, 50.0))

    def test_unknown_ids_are_404_and_out_of_range_is_422(self):
        self.assertEqual(self.c.get(self.url("nope")).status_code, 404)
        self.assertEqual(self.c.get(self.url(None, "nope")).status_code, 404)
        self.assertEqual(self.c.put(self.url(None, "nope"), json={}).status_code, 404)
        self.assertEqual(self.c.put(self.url(), json={"power_dynamic": 101}).status_code, 422)
        self.assertEqual(self.c.put(self.url(), json={"social_acceptance": -1}).status_code, 422)



class Defaults(RelBase):
    """Where a pairing's relationship starts (S-11, D-30): family starts close, strangers at zero."""
    FAMILY = {"affection": 70, "trust": 80, "social_acceptance": 90}
    url = Pairings.url

    def setUp(self):
        super().setUp()
        self.mum = self.template(name="Lady Halden")

    def test_a_default_starts_a_pairing_with_no_history_there(self):
        r = self.c.put(self.url(self.mum["id"]) + "/default", json=self.FAMILY)
        self.assertEqual(r.status_code, 200, r.text)
        got = r.json()
        self.assertEqual((got["affection"], got["trust"], got["social_acceptance"], got["attraction"]),
                         (70.0, 80.0, 90.0, 0.0))
        self.assertEqual(got["default"], {**{k: 0.0 for k in ("affection", "trust", "attraction", "tension",
                                                               "emotional_intimacy", "physical_willingness")},
                                          "power_dynamic": None, **{k: float(v) for k, v in self.FAMILY.items()}})
        rel = self.tenant().chats.pairing(self.mum["id"], self.eli["id"]).relationship
        self.assertEqual((rel.character_id, rel.persona_id, rel.milestones), (self.mum["id"], self.eli["id"], ["friends", "close"]))
        chat = self.chat(template_id=self.mum["id"], player_id=self.eli["id"])
        self.id = chat["id"]
        self.turn(text="Hello, Mother.")
        self.assertIn("Lady Halden", self.system())
        rel = self.tenant().chats.pairing(self.mum["id"], self.eli["id"]).relationship
        self.assertGreaterEqual(rel.trust, 70.0)                            # the turn went on from the default
        self.assertEqual(rel.social_acceptance, 90.0)

    COUPLE = {"affection": 90, "trust": 95, "attraction": 75, "emotional_intimacy": 90, "physical_willingness": 85}

    def test_what_a_start_is_already_past_is_never_announced(self):
        self.model.feel = "joy"
        self.c.put(self.url(self.mum["id"]) + "/default", json=self.COUPLE)
        self.id = self.chat(template_id=self.mum["id"], player_id=self.eli["id"])["id"]
        self.assertNotIn("milestones", self.turn(text="Good morning, love.")[-1][1])
        self.assertEqual(self.saved().pending_milestone, "")

    def test_what_a_start_is_not_past_still_comes(self):
        self.model.feel = "joy"
        self.c.put(self.url(self.mum["id"]) + "/default", json={"affection": 63, "trust": 63})      # a Friend, nearly Close
        self.id = self.chat(template_id=self.mum["id"], player_id=self.eli["id"])["id"]
        self.assertEqual(self.turn(text="hi")[-1][1]["milestones"], ["You and Lady Halden have grown close."])

    def test_a_scenario_chat_starts_past_them_too(self):
        self.model.feel = "joy"
        sc = self.scenario(**self.COUPLE)
        self.id = self.chat(template_id=self.mum["id"], player_id=self.eli["id"], scenario_id=sc["id"])["id"]
        self.assertNotIn("milestones", self.turn(text="Good morning, love.")[-1][1])

    def test_a_scenario_chat_is_no_history_of_the_pairing(self):
        sc = self.scenario(trust=10)
        self.chat(template_id=self.mum["id"], player_id=self.eli["id"], scenario_id=sc["id"])
        self.assertEqual(self.c.put(self.url(self.mum["id"]) + "/default", json=self.FAMILY).json()["trust"], 80.0)

    def test_after_a_chat_the_default_is_kept_and_the_relationship_stays(self):
        self.seed_rel(trust=5.0)                                  # Mira and Eli have a chat (TurnBase)
        got = self.c.put(self.url() + "/default", json=self.FAMILY).json()
        self.assertEqual((got["trust"], got["default"]["trust"]), (5.0, 80.0))
        got = self.c.delete(self.url() + "/default").json()
        self.assertEqual((got["trust"], got["default"]), (5.0, None))

    def test_something_remembered_is_history_too(self):
        store = self.tenant().chats
        for field, value in (("summary", "They met."), ("facts", [{"text": "Eli hates trains."}]),
                             ("moments", [{"user_line": "a", "char_line": "b"}])):
            t = self.template(name=f"Card {field}")
            p = store.pairing(t["id"], self.eli["id"])
            p.memory = p.memory.model_validate({field: value})
            store.save_pairing(p, 0)
            got = self.c.put(self.url(t["id"]) + "/default", json=self.FAMILY).json()
            self.assertEqual((got["trust"], got["default"]["trust"]), (0.0, 80.0), field)

    def test_clearing_it_starts_an_untouched_pairing_at_zero_again(self):
        self.c.put(self.url(self.mum["id"]) + "/default", json=self.FAMILY)
        got = self.c.delete(self.url(self.mum["id"]) + "/default").json()
        self.assertEqual((got["trust"], got["social_acceptance"], got["default"]), (0.0, 50.0, None))

    def test_unknown_ids_are_404_and_out_of_range_is_422(self):
        self.assertEqual(self.c.put(self.url("nope") + "/default", json={}).status_code, 404)
        self.assertEqual(self.c.delete(self.url(None, "nope") + "/default").status_code, 404)
        self.assertEqual([p.template_id for p in self.tenant().chats.pairings()], [])  # nothing saved for them
        for bad in ({"trust": 101}, {"affection": -1}, {"power_dynamic": -101}, {"social_acceptance": 101}):
            self.assertEqual(self.c.put(self.url() + "/default", json=bad).status_code, 422, bad)


if __name__ == "__main__":
    unittest.main()
