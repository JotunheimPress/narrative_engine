"""Arc state-machine tests.

These are where the core invariant is actually enforced — the model does not
appear in any of them, because progression is not the model's to own.
"""

import unittest

from ..beats import ARC_LENGTH
from ..arc import (
    Advance,
    ArcError,
    apply_world_deltas,
    ensure_beat,
    record_outcome,
    replan,
    terminate,
    world_state_slice,
)
from ..models import (
    Arc,
    ArcStatus,
    Objective,
    Quest,
    QuestOutcome,
    SkeletonBeat,
    WorldDelta,
)
from ..harness.walk import load_fixtures, placeholder_skeleton


class FakeRelationship:
    """Duck-typed stand-in for models.schema.Relationship."""

    def __init__(self, **axes):
        self.affection = self.trust = self.attraction = self.tension = 0.0
        self.emotional_intimacy = self.physical_willingness = 0.0
        for k, v in axes.items():
            setattr(self, k, v)


_TARGET_FOR = {"kill": "cre.x", "fetch": "item.x", "talk": "npc.x",
               "escort": "npc.x", "travel": "loc.y"}


def quest_at(beat_index, deltas=(), objectives=None, title="Q"):
    """A structurally valid quest for `beat_index`.

    The verb has to come from the beat table: a `talk` objective is illegal at
    beats 3, 5, 6 and 7, and Quest rejects it — which is the point of the check,
    but makes a fixed default useless.
    """
    from ..beats import beat as beat_of
    verb = beat_of(beat_index).verb_values[0]
    return Quest(
        beat=beat_index, title=title, hook="Something I would rather not ask.",
        completion="Then it is done.", failure="No matter.",
        objectives=objectives or [Objective(verb=verb, target=_TARGET_FOR[verb],
                                            location="loc.y")],
        world_deltas=list(deltas),
    )


def arc_with(quests_by_beat, dossier):
    arc = Arc(npc_id=dossier.npc_id, seed=1, skeleton=placeholder_skeleton(dossier))
    for beat_index, quests in quests_by_beat.items():
        arc.quests[str(beat_index)] = quests
    return arc


class WorldDeltaTests(unittest.TestCase):
    def setUp(self):
        _, self.dossiers = load_fixtures()
        self.dossier = self.dossiers[0]

    def test_rel_deltas_move_the_relationship_and_clamp(self):
        rel = FakeRelationship(trust=98.0)
        quest = quest_at(1, [WorldDelta(key="rel.trust", op="add", value=10),
                             WorldDelta(key="rel.tension", op="add", value=-5)])
        arc = arc_with({1: [quest]}, self.dossier)
        moved = apply_world_deltas(arc, quest, rel)
        self.assertEqual(rel.trust, 100.0, "trust must clamp at 100")
        self.assertEqual(rel.tension, 0.0, "tension must clamp at 0")
        self.assertEqual(moved["trust"], 2.0)

    def test_set_op_replaces_rather_than_adds(self):
        rel = FakeRelationship(trust=40.0)
        quest = quest_at(1, [WorldDelta(key="rel.trust", op="set", value=12)])
        apply_world_deltas(arc_with({1: [quest]}, self.dossier), quest, rel)
        self.assertEqual(rel.trust, 12.0)

    def test_opaque_keys_accumulate_on_the_arc(self):
        quest = quest_at(1, [WorldDelta(key="fen.cleared", op="add", value=1)])
        arc = arc_with({1: [quest]}, self.dossier)
        apply_world_deltas(arc, quest, None)
        apply_world_deltas(arc, quest, None)
        self.assertEqual(arc.flags["fen.cleared"], 2.0)

    def test_unknown_rel_axis_is_kept_not_silently_dropped(self):
        quest = quest_at(1, [WorldDelta(key="rel.loyalty", op="add", value=3)])
        arc = arc_with({1: [quest]}, self.dossier)
        apply_world_deltas(arc, quest, FakeRelationship())
        self.assertEqual(arc.flags["rel.loyalty"], 3.0)

    def test_no_relationship_means_rel_deltas_are_a_no_op(self):
        quest = quest_at(1, [WorldDelta(key="rel.trust", op="add", value=5)])
        arc = arc_with({1: [quest]}, self.dossier)
        self.assertEqual(apply_world_deltas(arc, quest, None), {})
        self.assertNotIn("rel.trust", arc.flags)

    def test_world_state_slice_mentions_axes_and_flags(self):
        arc = arc_with({}, self.dossier)
        arc.flags["fen.cleared"] = 2.0
        text = world_state_slice(arc, FakeRelationship(trust=61.0))
        self.assertIn("trust 61", text)
        self.assertIn("fen.cleared", text)


class AdvancementTests(unittest.TestCase):
    def setUp(self):
        _, self.dossiers = load_fixtures()
        self.dossier = self.dossiers[0]

    def test_completing_a_single_quest_beat_advances(self):
        quest = quest_at(1)
        arc = arc_with({1: [quest]}, self.dossier)
        result = record_outcome(arc, quest.quest_id, QuestOutcome.COMPLETED)
        self.assertTrue(result.advanced)
        self.assertEqual(arc.current_beat, 2)

    def test_a_failed_quest_still_advances_the_arc(self):
        """§10: the skeleton stays; the ledger carries the loss forward."""
        quest = quest_at(1)
        arc = arc_with({1: [quest]}, self.dossier)
        result = record_outcome(arc, quest.quest_id, QuestOutcome.FAILED)
        self.assertTrue(result.advanced)
        self.assertEqual(arc.current_beat, 2)
        self.assertEqual(arc.ledger[0].outcome, QuestOutcome.FAILED)

    def test_a_failed_quest_applies_no_world_deltas(self):
        rel = FakeRelationship(trust=10.0)
        quest = quest_at(1, [WorldDelta(key="rel.trust", op="add", value=20)])
        arc = arc_with({1: [quest]}, self.dossier)
        record_outcome(arc, quest.quest_id, QuestOutcome.FAILED, relationship=rel)
        self.assertEqual(rel.trust, 10.0)

    def test_fan_out_beat_needs_two_completions(self):
        a, b = quest_at(4, title="A"), quest_at(4, title="B")
        arc = arc_with({4: [a, b]}, self.dossier)
        arc.current_beat = 4
        first = record_outcome(arc, a.quest_id, QuestOutcome.COMPLETED)
        self.assertFalse(first.advanced, "one of two siblings must not advance beat 4")
        second = record_outcome(arc, b.quest_id, QuestOutcome.COMPLETED)
        self.assertTrue(second.advanced)
        self.assertEqual(arc.current_beat, 5)

    def test_fan_out_advances_once_every_sibling_is_resolved(self):
        """Two failures resolve the beat even though neither completed it."""
        a, b = quest_at(4, title="A"), quest_at(4, title="B")
        arc = arc_with({4: [a, b]}, self.dossier)
        arc.current_beat = 4
        record_outcome(arc, a.quest_id, QuestOutcome.FAILED)
        result = record_outcome(arc, b.quest_id, QuestOutcome.ABANDONED)
        self.assertTrue(result.advanced)

    def test_completing_beat_eight_completes_the_arc(self):
        quest = quest_at(8)
        arc = arc_with({8: [quest]}, self.dossier)
        arc.current_beat = ARC_LENGTH
        result = record_outcome(arc, quest.quest_id, QuestOutcome.COMPLETED)
        self.assertTrue(result.completed_arc)
        self.assertIs(arc.status, ArcStatus.COMPLETE)

    def test_recording_the_same_quest_twice_is_refused(self):
        quest = quest_at(1)
        arc = arc_with({1: [quest]}, self.dossier)
        record_outcome(arc, quest.quest_id, QuestOutcome.COMPLETED)
        with self.assertRaises(ArcError):
            record_outcome(arc, quest.quest_id, QuestOutcome.COMPLETED)

    def test_a_foreign_quest_id_is_refused(self):
        arc = arc_with({1: [quest_at(1)]}, self.dossier)
        with self.assertRaises(ArcError):
            record_outcome(arc, "not-a-quest-of-this-arc", QuestOutcome.COMPLETED)


class TerminationTests(unittest.TestCase):
    def setUp(self):
        _, self.dossiers = load_fixtures()
        self.dossier = self.dossiers[0]

    def test_a_terminated_arc_accepts_no_more_outcomes(self):
        quest = quest_at(1)
        arc = arc_with({1: [quest]}, self.dossier)
        terminate(arc)
        self.assertIs(arc.status, ArcStatus.TERMINATED)
        with self.assertRaises(ArcError):
            record_outcome(arc, quest.quest_id, QuestOutcome.COMPLETED)

    def test_termination_keeps_the_ledger(self):
        """A dead questgiver's history is still true, and other arcs may use it."""
        quest = quest_at(1)
        arc = arc_with({1: [quest]}, self.dossier)
        record_outcome(arc, quest.quest_id, QuestOutcome.COMPLETED)
        terminate(arc)
        self.assertEqual(len(arc.ledger), 1)


class ExpansionCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_expanded_beat_is_never_regenerated(self):
        """`GET /next` is idempotent — a client restart must not change the text.

        `llm=None` proves it: a cache hit cannot touch the model.
        """
        catalog, dossiers = load_fixtures()
        dossier = dossiers[0]
        quest = quest_at(1, title="Already Written")
        arc = arc_with({1: [quest]}, dossier)
        quests, result = await ensure_beat(None, arc, dossier, catalog, 1)
        self.assertIsNone(result)
        self.assertEqual(quests[0].title, "Already Written")

    async def test_a_terminated_arc_expands_no_further(self):
        catalog, dossiers = load_fixtures()
        arc = arc_with({}, dossiers[0])
        terminate(arc)
        with self.assertRaises(ArcError):
            await ensure_beat(None, arc, dossiers[0], catalog, 1)


class ReplanTests(unittest.IsolatedAsyncioTestCase):
    async def test_replanning_from_beat_one_is_refused(self):
        catalog, dossiers = load_fixtures()
        arc = arc_with({}, dossiers[0])
        with self.assertRaises(ArcError):
            await replan(None, arc, dossiers[0], catalog, 1)

    async def test_replanning_a_terminated_arc_is_refused(self):
        catalog, dossiers = load_fixtures()
        arc = arc_with({}, dossiers[0])
        terminate(arc)
        with self.assertRaises(ArcError):
            await replan(None, arc, dossiers[0], catalog, 4)


if __name__ == "__main__":
    unittest.main()


class BeatDeltaTests(unittest.TestCase):
    """Progression is the engine's. These pin the emotional shape of an arc."""

    def test_every_beat_moves_something(self):
        from ..beats import BEATS
        for b in BEATS:
            self.assertTrue(b.deltas, f"beat {b.index} moves nothing")

    def test_tension_climbs_to_the_cost_and_then_releases(self):
        """Beat 6 is where it is paid for; 7 and 8 are where it comes down."""
        from ..beats import beat as beat_of

        def tension(i):
            return dict(beat_of(i).deltas).get("tension", 0.0)

        self.assertGreater(tension(6), 0)
        self.assertLess(tension(7), 0)
        self.assertLess(tension(8), 0)
        self.assertLess(sum(tension(i) for i in range(1, 9)), 5,
                        "an arc should not end more tense than it started")

    def test_expander_assigns_the_beat_s_deltas_not_the_model_s(self):
        from ..expander import assign_deltas
        quest = quest_at(6)
        quest.world_deltas = [WorldDelta(key="rel.trust", op="set", value=100)]
        assign_deltas(quest)
        keys = {d.key: d.value for d in quest.world_deltas}
        self.assertEqual(keys, {"rel.tension": 8.0, "rel.trust": 4.0},
                         "a model-proposed delta must not survive")

    def test_playing_a_whole_arc_moves_the_relationship(self):
        """The regression behind this: generated quests carried no deltas at all,
        so the relationship bridge had a contract and no producer."""
        from ..expander import assign_deltas
        _, dossiers = load_fixtures()
        rel = FakeRelationship()
        arc = arc_with({}, dossiers[0])
        for index in range(1, ARC_LENGTH + 1):
            quest = assign_deltas(quest_at(index))
            arc.quests[str(index)] = [quest]
            apply_world_deltas(arc, quest, rel)
        self.assertGreater(rel.trust, 0)
        self.assertGreater(rel.affection, 0)
