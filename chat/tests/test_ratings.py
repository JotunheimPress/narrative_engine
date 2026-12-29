"""Content ratings in one-to-one chats (campaign/ratings.py): the physical ladder stops where the rating does."""
from __future__ import annotations

from campaign import minors, ratings
from chat import bond
from chat import relationship as R
from chat.tests.test_relationship import RelBase

HIGH = {"affection": 90.0, "trust": 90.0, "attraction": 90.0, "physical_willingness": 85.0,
        "milestones": ["friends", "close", "romantic", "intimate"]}


def extra(**settings):
    return {"card": {"extensions": {"whimsy": settings}}}


class Rated(RelBase):
    def rate(self, rating, **more):
        self.mira = self.template(name="Mira", extra=extra(content_rating=rating, **more))
        self.id = self.chat(template_id=self.mira["id"], player_id=self.eli["id"])["id"]
        self.seed_rel(**HIGH)
        self.intimacy()

    def test_each_ceiling_is_its_rung(self):
        rel = R.Relationship(physical_willingness=100.0)
        for r, tier in ratings.TIERS.items():
            with self.subTest(r):
                self.assertEqual(R.physical_tier(bond.capped(rel, r))[0], tier)
        self.assertEqual(rel.physical_willingness, 100.0)

    def test_the_prompt_the_view_and_the_milestones_stop_there(self):
        self.rate("g")
        self.model.feel = "joy"
        done = self.turn(text="hi")[-1][1]
        self.assertIn("This story is rated G,", self.tail().splitlines()[-1])
        self.assertIn("proximity & affectionate touch", self.system())
        self.assertNotIn("intercourse", self.system())
        self.assertEqual(done["relationship"]["physical_tier"], 1)
        self.assertNotIn("milestones", done)
        got = self.c.get(f"{self.base}/pairings/{self.mira['id']}/{self.eli['id']}").json()
        self.assertEqual(got["physical_tier"], 1)

    def test_what_is_stored_isnt_lowered_and_doesnt_grow(self):
        self.rate("pg")
        self.model.feel = "love"
        self.turn(text="hi")
        self.assertEqual(self.rel().physical_willingness, 85.0)
        self.seed_rel(physical_willingness=35.0)
        for _ in range(3):
            self.turn(text="hi")
        self.assertLessEqual(self.rel().physical_willingness, bond.ceiling("pg"))
        self.assertGreater(self.rel().physical_willingness, 35.0)

    def test_a_scenarios_counts_too(self):
        self.rate("r")
        sc = self.scenario()
        sc = self.c.put(f"{self.base}/scenarios/{sc['id']}", json={**sc, "content_rating": "pg13"}).json()
        self.assertEqual(sc["content_rating"], "pg13")
        self.id = self.chat(template_id=self.mira["id"], player_id=self.eli["id"], scenario_id=sc["id"])["id"]
        self.turn(text="hi")
        self.assertIn("This story is rated PG-13,", self.tail().splitlines()[-1])

    def test_r_on_a_minors_card_changes_nothing(self):
        self.rate("r", look={"age": "17"})
        self.turn(text="hi")
        self.assertIn(minors.RULE_START, self.tail().splitlines()[-1])
        self.assertNotIn("Sex may happen", self.tail())
        self.assertEqual(self.rel().physical_willingness, 0.0)
        self.turn(400, text="They have sex.")

    def test_the_narrator_and_the_draft_have_it(self):
        self.rate("pg")
        for what in ("narrate", "draft"):
            self.c.post(f"{self.base}/chats/{self.id}/{what}", json={})
            self.assertIn("This story is rated PG,", self.tail().splitlines()[-1])
