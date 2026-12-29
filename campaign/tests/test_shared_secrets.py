"""Secrets some characters share (SHARED_SECRETS_PLAN.md S-1): recorded with who knows them and what they say instead."""
from __future__ import annotations

import json
import unittest

from campaign import adventure, convert, knowledge, narrator, service, worldinfo
from campaign.models import COVER_MAX, CastChange, CharacterKnowledge, LoreEntry, PlayerCharacter
from campaign.ports import NotFound, Refused
from campaign.tests.test_narrator import TurnsBase, scene


def shared(**kw):
    return LoreEntry(**{"id": "origin", "name": "Where she is from", "keys": ["lantern"], "content": "Mara came from the lantern.",
                        "guarded": True, "cover": "She is a cousin from up the coast.", "access": ["mara"], **kw})


class Entry(unittest.TestCase):
    def test_it_is_always_restricted_and_its_cover_is_kept_short(self):
        for v in ("public", "family", "narrator", "undiscovered"):
            self.assertEqual(shared(visibility=v).visibility, "restricted")
        self.assertEqual(len(shared(cover="x" * 900).cover), COVER_MAX)

    def test_an_entry_from_before_loads_unchanged(self):
        e = LoreEntry.model_validate({"id": "a", "content": "x", "visibility": "family"})
        self.assertEqual((e.guarded, e.cover, e.visibility), (False, "", "family"))

    def test_it_survives_each_file_format(self):
        e = shared()
        got = {"world info": worldinfo.entry_from_st(json.loads(json.dumps(worldinfo.entry_to_st(e, 0, {})))),
               "adventure": adventure._lore_in(json.loads(json.dumps(adventure._lore_out([e]))))[0],
               "seed": convert.lore_from_seed({"id": "origin", "content": e.content, "guarded": True, "cover": e.cover}, "x"),
               "card": convert.lore_from_card_entry({"content": e.content, "extensions": {"whimsy": {
                   "guarded": True, "cover": e.cover, "visibility": "restricted"}}})}
        for name, back in got.items():
            with self.subTest(name):
                self.assertEqual((back.guarded, back.cover, back.visibility), (True, e.cover, "restricted"))

    def test_a_file_without_one_is_as_it_was(self):
        plain = LoreEntry(id="a", content="x")
        for out in (worldinfo.entry_to_st(plain, 0, {}), adventure._lore_out([plain])[0]):
            self.assertNotIn("guarded", json.dumps(out))
            self.assertNotIn("cover", json.dumps(out))


class InForce(unittest.TestCase):
    """Mara and the player's character Wren share it; Old Tom doesn't know."""

    def setUp(self):
        self.sc = scene(old_tom="present")
        self.st = self.sc.state
        self.pid = self.st.player().id
        self.tell(self.pid)

    def tell(self, who):
        self.st.knowledge.append(CharacterKnowledge(character_id=who, fact_id="origin"))

    def found(self, present=None, entry=None):
        return knowledge.guarded_from([entry or shared()], self.st, narrator.member_templates(self.sc), self.sc.player,
                                      self.st.present() if present is None else present)

    def test_someone_who_does_not_know_puts_it_in_force(self):
        [g] = self.found()
        self.assertEqual((set(g.knows), g.unaware), ({"mara", self.pid}, ["tom"]))

    def test_not_when_all_there_know(self):
        self.assertEqual(self.found([self.pid, "mara"]), [])
        self.tell("tom")
        self.assertEqual(self.found(), [])

    def test_the_players_character_counts_wherever_they_are(self):
        [g] = self.found(["tom"])
        self.assertEqual((g.knows, g.unaware), ([], ["tom"]))

    def test_the_players_character_may_be_the_one_who_does_not_know(self):
        self.st.knowledge.clear()
        [g] = self.found([self.pid, "mara"])
        self.assertEqual((g.knows, g.unaware), (["mara"], [self.pid]))

    def test_not_when_nobody_there_knows(self):
        self.st.knowledge.clear()
        self.assertEqual(self.found([self.pid, "tom"]), [])

    def test_not_an_ordinary_secret_nor_one_switched_off(self):
        self.assertEqual(self.found(entry=shared(guarded=False, visibility="restricted")), [])
        self.assertEqual(self.found(entry=shared(enabled=False)), [])

    def test_its_words_need_not_come_up(self):
        self.assertEqual(len(self.found(entry=shared(keys=[]))), 1)

    def test_each_of_several_players_is_judged_alone(self):
        from campaign.models import CastMember
        bo = PlayerCharacter(id="bo", name="Bo")
        self.st.cast["bo"] = CastMember(id="bo", display_name="Bo", role="player", tier="core", presence="present")
        [g] = knowledge.guarded_from([shared()], self.st, narrator.member_templates(self.sc), self.sc.player,
                                     [self.pid, "bo", "mara"], [self.sc.player, bo])
        self.assertEqual((set(g.knows), g.unaware), ({self.pid, "mara"}, ["bo"]))


class LetIn(TurnsBase):
    def setUp(self):
        super().setUp()
        w = self.t.catalog.worlds.get(self.world.id)
        w.lore.append(shared(access=[self.mara.id]))
        self.t.catalog.worlds.save(w)

    def tell(self, who, fact="origin"):
        return service.change_cast(self.t, self.cid, who, CastChange(action="tell", fact_id=fact))

    def known_by(self):
        return {k.character_id for k in self.t.campaigns.load_state(self.cid).knowledge if k.fact_id == "origin"}

    def test_anyone_can_be_let_in_on_a_shared_secret(self):
        self.tell(self.tom.id)
        self.assertEqual(self.known_by(), {self.tom.id})
        with self.assertRaisesRegex(Refused, "already knows it"):
            self.tell(self.tom.id)

    def test_not_one_who_knows_it_from_the_start(self):
        with self.assertRaisesRegex(Refused, "already knows it"):
            self.tell(self.mara.id)

    def test_other_facts_are_still_only_for_players(self):
        for fact in ("debt", "nothing"):
            with self.assertRaisesRegex(Refused, "only a player character"):
                self.tell(self.tom.id, fact)
        with self.assertRaises(NotFound):
            self.tell(self.t.campaigns.load_state(self.cid).player().id, "nothing")

    def test_the_export_carries_the_cover_only_with_the_secret(self):
        self.assertIn("cousin from up the coast", json.dumps(service.export(self.t, self.cid, secrets=True)))
        self.assertNotIn("cousin from up the coast", json.dumps(service.export(self.t, self.cid, secrets=False)))


if __name__ == "__main__":
    unittest.main()
