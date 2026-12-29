"""Content ratings for adults (campaign/ratings.py): whose counts, what a prompt is told, and who it never loosens."""
from __future__ import annotations

import asyncio
import unittest

from campaign import adventure, minors, ratings, service, story
from campaign.models import Scenario, Template
from campaign.tests.test_minors import look
from campaign.tests.test_narrator import TurnsBase


def rated(rating, **kw):
    return Template(name="X", extra={"card": {"extensions": {"whimsy": {"content_rating": rating}}}}, **kw)


class Rating(unittest.TestCase):
    def test_the_strictest_counts_and_none_is_no_limit(self):
        self.assertEqual(ratings.strictest("", "r", "pg13"), "pg13")
        self.assertEqual(ratings.strictest("PG-13", "g"), "g")
        self.assertEqual((ratings.strictest(), ratings.strictest("", "")), ("", ""))
        self.assertEqual(ratings.rule(""), "")

    def test_an_unknown_one_is_none(self):
        self.assertEqual((ratings.clean("x18"), ratings.of(rated("x18")), Scenario(content_rating="x18").content_rating),
                         ("", "", ""))
        self.assertEqual(Scenario(content_rating="PG-13").content_rating, "pg13")

    def test_a_card_has_its_own(self):
        self.assertEqual((ratings.of(rated("pg")), ratings.of(Template(name="X"))), ("pg", ""))

    def test_with_a_minor_there_any_rating_is_g(self):
        for r in ("g", "pg", "pg13", "r"):
            self.assertEqual(ratings.rule(r, minors=True), ratings.rule("g"))

    def test_it_travels_in_an_adventure_pack(self):
        out = adventure.scenario_out(Scenario(content_rating="pg"), [], [], "", "")
        self.assertEqual((out["content_rating"], adventure.scenario_in(out).content_rating), ("pg", "pg"))


class InATurn(TurnsBase):
    def rate(self, rating):
        self.sc.content_rating = rating
        self.t.catalog.scenarios.save(self.sc)

    def rate_card(self, t, rating):
        t.extra = rated(rating).extra
        self.t.catalog.templates.save(t)

    def last(self):
        self.turn("I look at the lantern.")
        return self.model.prompts[-1][0][-1]["content"].splitlines()

    def test_without_one_nothing_is_said(self):
        self.assertNotIn("This story is rated", "\n".join(self.last()))

    def test_the_campaigns_is_last(self):
        self.rate("pg13")
        self.assertIn("This story is rated PG-13", self.last()[-1])

    def test_a_character_in_view_makes_it_stricter(self):
        self.rate("r")
        self.rate_card(self.mara, "pg")
        self.assertIn("This story is rated PG,", self.last()[-1])

    def test_a_minor_in_view_keeps_their_rule_last_and_the_rating_is_g(self):
        self.rate("r")
        self.mara.extra = look("16").extra
        self.t.catalog.templates.save(self.mara)
        lines = self.last()
        self.assertIn(minors.RULE_START, lines[-1])
        self.assertIn("This story is rated G,", lines[-2])

    def test_a_minors_own_card_cant_loosen_their_rule(self):
        self.mara.extra = {"card": {"extensions": {"whimsy": {"look": {"age": "17"}, "content_rating": "r"}}}}
        self.t.catalog.templates.save(self.mara)
        lines = self.last()
        self.assertIn(minors.RULE_START, lines[-1])
        self.assertNotIn("Sex may happen", "\n".join(lines))
        self.model.tokens = ["They have sex."]
        self.assertEqual(self.turn("I wait.")[-1]["error"], minors.REFUSED)

    def test_help_and_story_planning_have_it(self):
        self.rate("g")
        asyncio.run(service.assist(self.t, self.model, self.cid, "suggest"))
        self.assertIn("This story is rated G,", str(self.model.prompts[-1][0][-1]["content"]).splitlines()[-1])
        self.assertIn("This story is rated G,", story._minors(service.load(self.t, self.cid)))


if __name__ == "__main__":
    unittest.main()
