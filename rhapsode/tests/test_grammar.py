"""Grammar and scoping tests.

The claim these defend is the one the whole design rests on: an objective that
references something outside the catalog, or pairs a verb with the wrong kind of
target, must be *unrepresentable* — not merely rejected later. The grammar's
target rules are closed enums of literals, so an ID that appears nowhere in the
grammar text is an ID the sampler cannot produce.

    python3 -m unittest discover rhapsode/tests -v
"""

import unittest

from ..beats import Verb, beat
from ..grammar import (
    VERB_TARGETS,
    GrammarError,
    build_grammar,
    cache_clear,
    legal_objectives,
    render,
)
from ..models import (
    CatalogCreature, CatalogItem, CatalogLocation, CatalogNPC, Dossier, WorldCatalog,
)
from ..scoping import TARGET_MAX_IDS, scope_for_beat
from ..harness.walk import load_fixtures


class GrammarTests(unittest.TestCase):
    def setUp(self):
        cache_clear()
        self.catalog, self.dossiers = load_fixtures()
        self.dossier = self.dossiers[0]

    def scope(self, beat_index):
        return scope_for_beat(self.catalog, self.dossier, beat_index)

    # -- unrepresentability -------------------------------------------------
    def test_out_of_scope_ids_appear_nowhere_in_the_grammar(self):
        """The core claim. No literal, no possible emission."""
        for beat_index in range(1, 9):
            grammar = build_grammar(beat_index, self.scope(beat_index))
            for absent in ("item.brass_key", "cre.dragon", "loc.atlantis", "npc.nobody"):
                self.assertNotIn(absent, grammar,
                                 f"beat {beat_index} grammar can emit {absent}")

    def test_every_target_literal_is_in_scope(self):
        for beat_index in range(1, 9):
            scope = self.scope(beat_index)
            legal = legal_objectives(beat_index, scope)
            in_scope = scope.catalog.ids()
            for verb, targets in legal.by_verb.items():
                for target in targets:
                    self.assertIn(target, in_scope,
                                  f"beat {beat_index} {verb.value} targets {target}, "
                                  f"which is not in scope")

    def test_creature_in_catalog_but_outside_scoped_locations_is_excluded(self):
        """Scoping, not just catalog membership, bounds the grammar."""
        scope = self.scope(1)                      # beat 1 is home-only: Ashford
        self.assertEqual(scope.catalog.creatures, [],
                         "no creature lives in Ashford, so none may be targeted")
        grammar_ids = {c.id for c in self.catalog.creatures}
        legal = legal_objectives(1, scope)
        for targets in legal.by_verb.values():
            self.assertFalse(set(targets) & grammar_ids)

    # -- verb/target pairing -------------------------------------------------
    def test_each_verb_targets_only_its_own_catalog_group(self):
        """`{"verb": "kill", "target": "item.rusted_seal"}` must not parse."""
        for beat_index in range(1, 9):
            scope = self.scope(beat_index)
            legal = legal_objectives(beat_index, scope)
            for verb, targets in legal.by_verb.items():
                expected = {e.id for e in getattr(scope.catalog, VERB_TARGETS[verb])}
                self.assertTrue(set(targets) <= expected,
                                f"beat {beat_index} {verb.value} may target "
                                f"{set(targets) - expected}")

    def test_kill_cannot_target_an_item(self):
        scope = self.scope(4)                      # beat 4 permits kill and fetch
        legal = legal_objectives(4, scope)
        self.assertTrue(legal.permits("kill", "cre.fen_lurker"))
        self.assertFalse(legal.permits("kill", "item.rusted_seal"))
        self.assertTrue(legal.permits("fetch", "item.rusted_seal"))
        self.assertFalse(legal.permits("fetch", "cre.fen_lurker"))

    # -- the beat table ------------------------------------------------------
    def test_grammar_offers_only_this_beat_s_verbs(self):
        for beat_index in range(1, 9):
            grammar = build_grammar(beat_index, self.scope(beat_index))
            allowed = beat(beat_index).verb_values
            for verb in Verb:
                rule = f"obj-{verb.value} ::="
                if verb.value in allowed:
                    continue
                self.assertNotIn(rule, grammar,
                                 f"beat {beat_index} ({beat(beat_index).name}) grammar "
                                 f"offers {verb.value}, which its verb budget forbids")

    def test_beat_two_can_only_talk(self):
        grammar = build_grammar(2, self.scope(2))
        self.assertIn('"\\"talk\\""', grammar)
        for forbidden in ("kill", "fetch", "escort", "travel"):
            self.assertNotIn(f'"\\"{forbidden}\\""', grammar)

    def test_singular_verbs_are_pinned_to_count_one(self):
        """You do not talk to someone four times."""
        grammar = build_grammar(2, self.scope(2))
        self.assertIn('"\\"count\\":" ws "1"', grammar)
        self.assertNotIn("ws count ws", grammar)

    # -- failure modes -------------------------------------------------------
    def test_scope_with_no_expressible_objective_raises(self):
        """A beat that can only `kill` in a scope with no creatures must fall back."""
        empty = WorldCatalog(
            catalog_id="bare",
            locations=[CatalogLocation(id="loc.void", name="Void")],
            npcs=[CatalogNPC(id="npc.solo", name="Solo", location="loc.void")],
        )
        dossier = Dossier(npc_id="npc.solo", name="Solo", want="a", need="b")
        scope = scope_for_beat(empty, dossier, 5)   # beat 5: kill | fetch
        with self.assertRaises(GrammarError):
            legal_objectives(5, scope)

    def test_hostile_id_cannot_inject_into_the_grammar(self):
        """A catalog is caller-supplied; an ID with a quote in it is an attack."""
        catalog = WorldCatalog(
            catalog_id="evil",
            locations=[CatalogLocation(id="loc.ok", name="Ok")],
            npcs=[CatalogNPC(id='npc."\\" | anything', name="X", location="loc.ok")],
        )
        dossier = Dossier(npc_id='npc."\\" | anything', name="X", want="a", need="b")
        scope = scope_for_beat(catalog, dossier, 2)
        with self.assertRaises(GrammarError):
            render(legal_objectives(2, scope))

    # -- caching -------------------------------------------------------------
    def test_cache_is_keyed_on_scope_contents_not_just_beat(self):
        scope_a = self.scope(4)
        first = build_grammar(4, scope_a)
        self.assertIs(build_grammar(4, scope_a), first, "identical scope should hit cache")

        other = scope_for_beat(self.catalog, self.dossiers[2], 4)
        self.assertNotEqual(scope_a.hash, other.hash)
        self.assertNotEqual(build_grammar(4, other), first,
                            "a different scope must not serve the cached grammar")


class ScopingTests(unittest.TestCase):
    def setUp(self):
        self.catalog, self.dossiers = load_fixtures()
        self.dossier = self.dossiers[0]

    def test_scopes_stay_inside_the_size_band(self):
        for beat_index in range(1, 9):
            scope = scope_for_beat(self.catalog, self.dossier, beat_index)
            self.assertLessEqual(scope.size, TARGET_MAX_IDS,
                                 f"beat {beat_index} scope is {scope.size} ids")

    def test_questgiver_is_always_in_scope(self):
        for beat_index in range(1, 9):
            scope = scope_for_beat(self.catalog, self.dossier, beat_index)
            self.assertIn(self.dossier.npc_id, scope.catalog.ids())

    def test_only_quest_tagged_items_are_offered(self):
        scope = scope_for_beat(self.catalog, self.dossier, 4)
        for item in scope.catalog.items:
            self.assertIn("quest", item.tags, f"{item.id} is not quest-tagged")
        self.assertNotIn("item.warden_token", scope.catalog.ids(),
                         "a reward item is not a fetch target")

    def test_beat_three_onward_always_has_somewhere_to_go(self):
        """A scope holding only home cannot express `travel`."""
        for beat_index in range(3, 8):
            scope = scope_for_beat(self.catalog, self.dossier, beat_index)
            self.assertGreaterEqual(len(scope.catalog.locations), 2,
                                    f"beat {beat_index} has nowhere to cross to")

    def test_skeleton_named_location_enters_scope(self):
        from ..models import SkeletonBeat
        skeleton = [SkeletonBeat(beat=4, name="Search",
                                 intent="Mira searches the Salt Market for word of Orin.")]
        scope = scope_for_beat(self.catalog, self.dossier, 4, skeleton=skeleton)
        self.assertIn("loc.saltmarket", scope.catalog.location_ids())

    def test_trim_never_drops_the_questgiver(self):
        big = WorldCatalog(
            catalog_id="big",
            locations=[CatalogLocation(id="loc.a", name="A", tags=["dangerous"])],
            npcs=[CatalogNPC(id="npc.giver", name="Giver", location="loc.a", faction="f.a")]
                 + [CatalogNPC(id=f"npc.n{i}", name=f"N{i}", location="loc.a", faction="f.a")
                    for i in range(40)],
            items=[CatalogItem(id=f"item.i{i}", name=f"I{i}", tags=["quest"])
                   for i in range(40)],
        )
        dossier = Dossier(npc_id="npc.giver", name="Giver", want="a", need="b", faction="f.a")
        scope = scope_for_beat(big, dossier, 4)
        self.assertLessEqual(scope.size, TARGET_MAX_IDS)
        self.assertIn("npc.giver", scope.catalog.ids())


if __name__ == "__main__":
    unittest.main()


class TemplateAgreementTests(unittest.TestCase):
    """The fallback path and the grammar path must permit the same things.

    A template that emits what the grammar forbids is a fallback that produces
    quests the engine would have rejected from the model — the arc does not
    stall, it goes subtly wrong instead, which is worse.
    """

    def setUp(self):
        self.catalog, self.dossiers = load_fixtures()

    def test_no_template_quest_talks_to_its_own_questgiver(self):
        from ..fallbacks.templates import template_quest
        for dossier in self.dossiers:
            for beat_index in range(1, 9):
                for sibling in range(beat(beat_index).min_quests):
                    quest = template_quest(beat_index, dossier, self.catalog,
                                           seed=99, sibling=sibling)
                    for obj in quest.objectives:
                        if obj.verb is Verb.TALK:
                            self.assertNotEqual(
                                obj.target, dossier.npc_id,
                                f"beat {beat_index} template sends the player to talk "
                                f"to {dossier.name}, who is giving the quest")

    def test_template_quests_respect_the_objective_budget(self):
        from ..fallbacks.templates import template_quest
        for dossier in self.dossiers:
            for beat_index in range(1, 9):
                quest = template_quest(beat_index, dossier, self.catalog, seed=99)
                self.assertLessEqual(len(quest.objectives),
                                     beat(beat_index).max_objectives)

    def test_template_targets_exist_in_the_catalog(self):
        from ..fallbacks.templates import template_quest
        ids = self.catalog.ids()
        for dossier in self.dossiers:
            for beat_index in range(1, 9):
                quest = template_quest(beat_index, dossier, self.catalog, seed=99)
                for obj in quest.objectives:
                    self.assertIn(obj.target, ids)
                    self.assertIn(obj.location, self.catalog.location_ids())


class FactionlessWorldTests(unittest.TestCase):
    """A scenario need not have factions, and most authored ones will not.

    The regression: NPC scoping keyed only on faction, so a questgiver with no
    faction saw no other NPCs at all, and beat 2 — which permits only `talk` —
    had no expressible objective in any such world.
    """

    def setUp(self):
        self.catalog = WorldCatalog(
            catalog_id="factionless",
            locations=[CatalogLocation(id="loc.town", name="Town", tags=["town"]),
                       CatalogLocation(id="loc.wild", name="Wild", tags=["dangerous"])],
            npcs=[CatalogNPC(id="npc.giver", name="Giver", location="loc.town"),
                  CatalogNPC(id="npc.other", name="Other", location="loc.town")],
            items=[CatalogItem(id="item.thing", name="thing", tags=["quest"])],
        )
        self.dossier = Dossier(npc_id="npc.giver", name="Giver",
                               want="a thing", need="another thing")

    def test_other_npcs_are_in_scope_without_any_faction(self):
        scope = scope_for_beat(self.catalog, self.dossier, 2)
        self.assertIn("npc.other", scope.catalog.ids())

    def test_beat_two_can_build_a_grammar_in_a_factionless_world(self):
        scope = scope_for_beat(self.catalog, self.dossier, 2)
        legal = legal_objectives(2, scope)
        self.assertTrue(legal.permits("talk", "npc.other"))
        self.assertFalse(legal.permits("talk", "npc.giver"))

    def test_every_beat_is_expressible_in_a_modest_world(self):
        """What a furnished scenario actually looks like: two places, two people."""
        catalog = self.catalog.model_copy(deep=True)
        catalog.creatures = [CatalogCreature(id="cre.beast", name="beast",
                                             location="loc.wild")]
        for beat_index in range(1, 9):
            scope = scope_for_beat(catalog, self.dossier, beat_index)
            try:
                legal_objectives(beat_index, scope)
            except GrammarError as e:
                self.fail(f"beat {beat_index} cannot be expressed: {e}")
