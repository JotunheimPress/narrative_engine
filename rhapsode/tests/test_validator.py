"""Stage C tests — the checks a grammar cannot make.

These are deterministic and need no model: they build the payload a bad
generation would produce and assert the validator catches it. That matters
because most of these failures are rare enough that waiting to observe one from
the model is not a test strategy.
"""

import unittest

from ..models import Dossier, WorldCatalog
from ..scoping import scope_for_beat
from ..validator import check_constraints, parse_constraints, validate
from ..harness.walk import load_fixtures


def payload(objectives, **over):
    base = {
        "title": "A Quest With A Name",
        "hook": "I would rather not ask you this, but the ledger will not close itself.",
        "completion": "Then it is done, and I can write it down properly at last.",
        "failure": "No matter. I will find another way to account for it.",
        "objectives": objectives,
    }
    base.update(over)
    return base


class ConstraintParsingTests(unittest.TestCase):
    def setUp(self):
        self.catalog, self.dossiers = load_fixtures()

    def test_confined_and_avoids_are_not_confused(self):
        """"will not be seen LEAVING X" means they stay in X.

        Read as "avoids X" it is exactly backwards, and would reject the one
        place the character may actually be escorted to.
        """
        aldis = self.dossiers[2]
        checks, _ = parse_constraints(aldis, self.catalog)
        kinds = {(c.kind, c.entity_id) for c in checks}
        self.assertIn(("confined_to", "loc.reeve_hall"), kinds)
        self.assertNotIn(("avoids", "loc.reeve_hall"), kinds)

        cotter = self.dossiers[1]
        checks, _ = parse_constraints(cotter, self.catalog)
        self.assertIn(("avoids", "loc.reeve_hall"),
                      {(c.kind, c.entity_id) for c in checks})

    def test_unparseable_constraints_are_reported_not_dropped(self):
        """A constraint nobody checks is worse than one nobody wrote."""
        cotter = self.dossiers[1]
        _, unenforced = parse_constraints(cotter, self.catalog)
        self.assertIn("refuses to guide anyone in after dark", unenforced)


class ConstraintEnforcementTests(unittest.TestCase):
    def setUp(self):
        self.catalog, self.dossiers = load_fixtures()

    def _validate(self, dossier, beat_index, objectives, **over):
        scope = scope_for_beat(self.catalog, dossier, beat_index)
        return validate(payload(objectives, **over), beat_index, scope,
                        dossier, self.catalog)

    def test_escorting_a_confined_questgiver_away_is_rejected(self):
        mira = self.dossiers[0]          # cannot leave Ashford
        _, errors, _ = self._validate(mira, 7, [
            {"verb": "escort", "target": mira.npc_id, "count": 1,
             "location": "loc.grey_fen"}])
        self.assertTrue(any("cannot leave Ashford" in e for e in errors), errors)

    def test_escorting_a_confined_questgiver_home_is_allowed(self):
        mira = self.dossiers[0]
        quest, errors, _ = self._validate(mira, 7, [
            {"verb": "escort", "target": mira.npc_id, "count": 1,
             "location": "loc.ashford"}])
        self.assertIsNotNone(quest, errors)

    def test_the_player_may_go_where_the_questgiver_may_not(self):
        """Constraints bind the questgiver, not the person doing the quest."""
        cotter = self.dossiers[1]        # will not enter Reeve Hall
        quest, errors, _ = self._validate(cotter, 4, [
            {"verb": "kill", "target": "cre.reeve_bravo", "count": 2,
             "location": "loc.reeve_hall"}])
        self.assertIsNotNone(quest, errors)

    def test_protects_faction_blocks_killing_its_creatures(self):
        aldis = self.dossiers[2]
        aldis = aldis.model_copy(update={
            "constraints": ["will not harm the Reeve Guild"]})
        _, errors, _ = self._validate(aldis, 6, [
            {"verb": "kill", "target": "cre.reeve_bravo", "count": 1,
             "location": "loc.reeve_hall"}])
        self.assertTrue(any("Reeve Guild" in e for e in errors), errors)


class SemanticCheckTests(unittest.TestCase):
    def setUp(self):
        self.catalog, self.dossiers = load_fixtures()
        self.dossier = self.dossiers[0]

    def _validate(self, beat_index, objectives, **over):
        scope = scope_for_beat(self.catalog, self.dossier, beat_index)
        return validate(payload(objectives, **over), beat_index, scope,
                        self.dossier, self.catalog)

    def test_creature_hunted_where_it_does_not_live_is_rejected(self):
        """The one thing GBNF provably cannot express: cross-field agreement."""
        _, errors, _ = self._validate(4, [
            {"verb": "kill", "target": "cre.fen_lurker", "count": 2,
             "location": "loc.ashford"}])
        self.assertTrue(any("live" in e for e in errors), errors)

    def test_repeated_objective_is_rejected(self):
        _, errors, _ = self._validate(4, [
            {"verb": "kill", "target": "cre.fen_lurker", "count": 1,
             "location": "loc.grey_fen"},
            {"verb": "kill", "target": "cre.fen_lurker", "count": 1,
             "location": "loc.grey_fen"}])
        self.assertTrue(any("repeats" in e for e in errors), errors)

    def test_absurd_count_is_rejected(self):
        _, errors, _ = self._validate(4, [
            {"verb": "kill", "target": "cre.fen_lurker", "count": 40,
             "location": "loc.grey_fen"}])
        self.assertTrue(any("at most" in e for e in errors), errors)

    def test_leaked_id_in_prose_is_rejected(self):
        _, errors, _ = self._validate(4, [
            {"verb": "kill", "target": "cre.fen_lurker", "count": 1,
             "location": "loc.grey_fen"}],
            hook="Go to loc.grey_fen and deal with it, would you.")
        self.assertTrue(any("raw id" in e for e in errors), errors)

    def test_stub_prose_is_rejected(self):
        """The step-4 failure where `completion` came back as "handin"."""
        _, errors, _ = self._validate(4, [
            {"verb": "kill", "target": "cre.fen_lurker", "count": 1,
             "location": "loc.grey_fen"}],
            completion="handin")
        self.assertTrue(any("not dialogue" in e for e in errors), errors)

    def test_objective_free_quest_is_rejected(self):
        _, errors, _ = self._validate(4, [])
        self.assertTrue(any("no objectives" in e for e in errors), errors)

    def test_a_clean_quest_passes(self):
        quest, errors, _ = self._validate(4, [
            {"verb": "kill", "target": "cre.fen_lurker", "count": 3,
             "location": "loc.grey_fen"}])
        self.assertIsNotNone(quest, errors)
        self.assertEqual(quest.beat, 4)
        self.assertEqual(quest.objectives[0].count, 3)


if __name__ == "__main__":
    unittest.main()
