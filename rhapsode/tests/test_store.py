"""Persistence tests. Everything runs against an in-memory database."""

import unittest

from ..llm import Generation
from ..models import (
    Arc,
    ArcStatus,
    LedgerEntry,
    Objective,
    Quest,
    QuestOutcome,
    WorldDelta,
)
from ..store import Store
from ..harness.walk import load_fixtures, placeholder_skeleton


def sample_arc(dossier, catalog, session_id="sess-1"):
    arc = Arc(npc_id=dossier.npc_id, character_id="char-7", session_id=session_id,
              catalog_id=catalog.catalog_id, seed=918273,
              skeleton=placeholder_skeleton(dossier), current_beat=4)
    arc.quests["1"] = [Quest(
        arc_id=arc.arc_id, beat=1, title="A Day in Ashford",
        hook="Walk with me a while and you will see how it keeps itself.",
        completion="That is the whole of it.", failure="Never mind.",
        objectives=[Objective(verb="talk", target="npc.hale_brenner", count=1,
                              location="loc.saltmarket")],
        world_deltas=[WorldDelta(key="rel.trust", op="add", value=2)],
        generated_by="llm", prompt_version="expand.v1")]
    arc.quests["4"] = [
        Quest(arc_id=arc.arc_id, beat=4, title="First", hook="One thing.",
              completion="Done.", failure="No.", min_completions=2,
              objectives=[Objective(verb="kill", target="cre.fen_lurker", count=3,
                                    location="loc.grey_fen")]),
        Quest(arc_id=arc.arc_id, beat=4, title="Second", hook="Another thing.",
              completion="Done.", failure="No.", min_completions=2,
              objectives=[Objective(verb="fetch", target="item.rusted_seal", count=1,
                                    location="loc.grey_fen")]),
    ]
    arc.ledger.append(LedgerEntry(beat=1, quest_id=arc.quests["1"][0].quest_id,
                                  outcome=QuestOutcome.COMPLETED,
                                  summary="A Day in Ashford"))
    arc.flags["fen.cleared"] = 2.0
    return arc


class RoundTripTests(unittest.TestCase):
    def setUp(self):
        self.catalog, self.dossiers = load_fixtures()
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_arc_survives_a_round_trip_intact(self):
        arc = sample_arc(self.dossiers[0], self.catalog)
        self.store.save_arc(arc)
        loaded = self.store.load_arc(arc.arc_id)

        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.npc_id, arc.npc_id)
        self.assertEqual(loaded.seed, arc.seed)
        self.assertEqual(loaded.current_beat, 4)
        self.assertEqual(len(loaded.skeleton), 8)
        self.assertEqual(loaded.flags, {"fen.cleared": 2.0})
        self.assertEqual(len(loaded.ledger), 1)
        self.assertIs(loaded.ledger[0].outcome, QuestOutcome.COMPLETED)

    def test_sibling_order_is_preserved(self):
        """Beat 4's siblings are a group; their order is part of the arc."""
        arc = sample_arc(self.dossiers[0], self.catalog)
        self.store.save_arc(arc)
        loaded = self.store.load_arc(arc.arc_id)
        self.assertEqual([q.title for q in loaded.quests_at(4)], ["First", "Second"])

    def test_quest_detail_survives(self):
        arc = sample_arc(self.dossiers[0], self.catalog)
        self.store.save_arc(arc)
        quest = self.store.load_arc(arc.arc_id).quests_at(1)[0]
        self.assertEqual(quest.objectives[0].target, "npc.hale_brenner")
        self.assertEqual(quest.world_deltas[0].axis, "trust")
        self.assertEqual(quest.prompt_version, "expand.v1")

    def test_saving_twice_does_not_duplicate_children(self):
        arc = sample_arc(self.dossiers[0], self.catalog)
        self.store.save_arc(arc)
        arc.current_beat = 5
        self.store.save_arc(arc)
        loaded = self.store.load_arc(arc.arc_id)
        self.assertEqual(loaded.current_beat, 5)
        self.assertEqual(len(loaded.quests_at(4)), 2)
        self.assertEqual(len(loaded.ledger), 1)

    def test_missing_arc_loads_as_none(self):
        self.assertIsNone(self.store.load_arc("nope"))


class ListingAndDeletionTests(unittest.TestCase):
    def setUp(self):
        self.catalog, self.dossiers = load_fixtures()
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_arcs_filter_by_session_and_npc(self):
        mine = sample_arc(self.dossiers[0], self.catalog, session_id="sess-1")
        theirs = sample_arc(self.dossiers[1], self.catalog, session_id="sess-2")
        self.store.save_arc(mine)
        self.store.save_arc(theirs)
        self.assertEqual(len(self.store.list_arcs(session_id="sess-1")), 1)
        self.assertEqual(len(self.store.list_arcs(npc_id=self.dossiers[1].npc_id)), 1)
        self.assertEqual(len(self.store.list_arcs()), 2)

    def test_deleting_an_arc_cascades_to_quests_and_ledger(self):
        arc = sample_arc(self.dossiers[0], self.catalog)
        self.store.save_arc(arc)
        self.assertTrue(self.store.delete_arc(arc.arc_id))
        self.assertIsNone(self.store.load_arc(arc.arc_id))
        for table in ("quests", "ledger_entries"):
            left = self.store.conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE arc_id = ?", (arc.arc_id,)
            ).fetchone()[0]
            self.assertEqual(left, 0, f"{table} rows outlived the arc")

    def test_deleting_an_arc_keeps_its_generations(self):
        """The tuning record must outlive the thing it explains."""
        arc = sample_arc(self.dossiers[0], self.catalog)
        self.store.save_arc(arc)
        self.store.record_generation(
            Generation(text="{}", prompt="p", params={}, latency_ms=10, stage="plan"),
            arc_id=arc.arc_id, beat=1)
        self.store.delete_arc(arc.arc_id)
        left = self.store.conn.execute(
            "SELECT COUNT(*) FROM generations WHERE arc_id = ?", (arc.arc_id,)
        ).fetchone()[0]
        self.assertEqual(left, 1)


class CatalogAndGenerationTests(unittest.TestCase):
    def setUp(self):
        self.catalog, self.dossiers = load_fixtures()
        self.store = Store(":memory:")

    def tearDown(self):
        self.store.close()

    def test_catalog_round_trip(self):
        self.store.save_catalog(self.catalog)
        loaded = self.store.load_catalog(self.catalog.catalog_id)
        self.assertEqual(loaded.ids(), self.catalog.ids())
        self.assertEqual(self.store.list_catalogs(), [self.catalog.catalog_id])

    def test_saving_a_catalog_twice_updates_rather_than_duplicates(self):
        self.store.save_catalog(self.catalog)
        self.store.save_catalog(self.catalog)
        self.assertEqual(len(self.store.list_catalogs()), 1)

    def test_generation_stats_report_repairs_and_truncation(self):
        for attempt, truncated in ((0, False), (1, False), (0, True)):
            self.store.record_generation(Generation(
                text="x", prompt="p", params={}, latency_ms=100 * (attempt + 1),
                stage="expand", attempt=attempt, truncated=truncated))
        stats = self.store.generation_stats()["expand"]
        self.assertEqual(stats["calls"], 3)
        self.assertEqual(stats["repairs"], 1)
        self.assertEqual(stats["truncated"], 1)


if __name__ == "__main__":
    unittest.main()
