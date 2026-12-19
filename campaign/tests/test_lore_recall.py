"""Lore found by meaning (WHIMSY_PARITY_PLAN.md S-14, Whimsy #89): keyless lore entries switched on
when a turn is about them in other words. A stand-in embedder maps words to concepts, as Whimsy's
tests/test_lore_recall.py does.

    .venv/bin/python -m unittest campaign.tests.test_lore_recall
"""
from __future__ import annotations

import unittest
from unittest import mock

import numpy as np
from muninn import embeddings

from campaign import recall, service
from campaign.models import LoreEntry
from campaign.tests.test_narrator import TurnsBase

DIM = 384
CONCEPTS = {
    "airship": 1, "kestrel": 1, "dirigible": 1, "gondola": 1,
    "brother": 2, "tomas": 2, "sibling": 2,
    "prison": 3, "saltmarsh": 3, "jail": 3, "locked": 3,
    "compass": 4, "mother": 4,
}


def encode(texts, is_query=False):
    out = np.zeros((len(texts), DIM), dtype=np.float32)
    for i, t in enumerate(texts):
        for w in (t or "").lower().split():
            w = w.strip(".,!?:;'\"()*")
            if w in CONCEPTS:
                out[i, CONCEPTS[w]] += 1.0
            elif w.startswith("filler"):
                out[i, 100 + int(w[6:] or 0) % 200] += 1.0
        out[i, 0] += 0.3                                   # the floor every text shares
    return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)


KESTREL = LoreEntry(id="kestrel", content="The Kestrel is Mira's patched-up dirigible with a cracked gondola.")
TOMAS = LoreEntry(id="tomas", content="Tomas runs the harbour tavern.")
PRISON = LoreEntry(id="prison", content="Saltmarsh is the island prison.")
KEYED = LoreEntry(id="keyed", keys=["compass"], content="The compass was her mother's.")
ALWAYS = LoreEntry(id="always", constant=True, content="The airship never lands.")


class Store:
    """A campaign store's recall rows, in memory."""

    def __init__(self):
        self.rows, self.fail = {}, False

    def recall_rows(self, cid, kind):
        if self.fail:
            raise RuntimeError("down")
        return [{"key": k, **v} for k, v in sorted(self.rows.get((cid, kind), {}).items())]

    def recall_add(self, cid, kind, rows):
        self.rows.setdefault((cid, kind), {}).update({r["key"]: {"vector": r["vector"], "meta": r["meta"]} for r in rows})

    def recall_drop(self, cid, kind, keys):
        for k in keys:
            self.rows.get((cid, kind), {}).pop(k, None)


class Embedded(unittest.TestCase):
    def setUp(self):
        self.encoded = []

        def enc(texts, is_query=False):
            if not is_query:
                self.encoded += list(texts)
            return encode(texts, is_query)
        for p in (mock.patch.object(embeddings, "available", lambda: True),
                  mock.patch.object(embeddings, "encode", enc)):
            p.start()
            self.addCleanup(p.stop)


class Finding(Embedded):
    def find(self, entries, *texts, store=None):
        return recall.find_lore(store or Store(), "c1", entries, list(texts))

    def test_only_keyless_entries_that_are_on_are_candidates(self):
        self.assertEqual([e.id for e in (KESTREL, KEYED, ALWAYS, LoreEntry(id="off", enabled=False, content="x"),
                                         LoreEntry(id="empty")) if recall.keyless(e)], ["kestrel"])

    def test_an_entry_is_found_by_meaning(self):
        self.assertEqual(self.find([KESTREL, TOMAS, PRISON], "We board the airship at dawn."), ["kestrel"])
        self.assertEqual(self.find([KESTREL, TOMAS, PRISON], "Is your sibling still in town?"), ["tomas"])

    def test_small_talk_finds_nothing(self):
        self.assertEqual(self.find([KESTREL, TOMAS, PRISON], "filler1 filler2 filler3 filler4"), [])
        self.assertEqual(self.find([KESTREL, TOMAS, PRISON], "airship"), [])          # too short to ask

    def test_each_text_is_its_own_query(self):
        found = self.find([KESTREL, TOMAS, PRISON], "We board the airship.", "", "They locked him in jail.")
        self.assertEqual(sorted(found), ["kestrel", "prison"])

    def test_keyed_and_always_on_entries_are_left_to_their_own_rules(self):
        self.assertEqual(self.find([KEYED, ALWAYS, KESTREL], "Her mother's old compass again."), [])

    def test_a_huge_lorebook_stays_within_budget(self):
        many = [LoreEntry(id=f"k{i}", content=f"airship log {i}: " + "x" * 400) for i in range(40)]
        found = self.find(many + [TOMAS], "The airship, the dirigible, the gondola: the airship again.",
                          "The airship once more, said other ways.", "The dirigible and its gondola.")
        self.assertLessEqual(len(found), recall.LORE_TOP_K)
        self.assertLessEqual(sum(len(e.content) for e in many if e.id in found), recall.LORE_BUDGET_CHARS)

    def test_a_turn_about_several_things_at_once_finds_none_of_them(self):
        mother = LoreEntry(id="mother", content="Her mother left long ago.")
        self.assertEqual(self.find([KESTREL, TOMAS, PRISON, mother], "The airship, my brother, the jail."), [])

    def test_at_most_three_and_within_the_budget(self):
        mother = LoreEntry(id="mother", content="Her mother left long ago.")
        qs = ["We board the airship now.", "Is your sibling here?", "They locked him in jail.", "Where is your mother now?"]
        self.assertEqual(len(self.find([KESTREL, TOMAS, PRISON, mother], *qs)), recall.LORE_TOP_K)
        big = [e.model_copy(update={"content": e.content + " " + "x" * 400}) for e in (KESTREL, TOMAS, PRISON, mother)]
        found = self.find(big, *qs)
        self.assertEqual(len(found), 2)                                               # 2 × ~440 chars of 900
        self.assertLessEqual(sum(len(e.content) for e in big if e.id in found), recall.LORE_BUDGET_CHARS)

    def test_vectors_are_cached_and_follow_edits(self):
        store = Store()
        self.find([KESTREL, TOMAS, PRISON], "We board the airship.", store=store)
        self.assertEqual(len(self.encoded), 3)
        self.find([KESTREL, TOMAS, PRISON], "We board the airship.", store=store)
        self.assertEqual(len(self.encoded), 3)                                       # cached
        edited = TOMAS.model_copy(update={"content": "Tomas, her brother, runs the tavern."})
        self.find([KESTREL, edited], "Is your sibling here?", store=store)
        self.assertEqual(len(self.encoded), 4)                                       # only the edited one
        self.assertEqual(len(store.rows[("c1", "lore")]), 2)                         # the old Tomas and the prison dropped

    def test_no_model_or_a_failure_finds_nothing(self):
        with mock.patch.object(embeddings, "available", lambda: False):
            self.assertEqual(self.find([KESTREL, TOMAS, PRISON], "We board the airship."), [])
        broken = Store()
        broken.fail = True
        self.assertEqual(self.find([KESTREL, TOMAS, PRISON], "We board the airship.", store=broken), [])


class Turns(Embedded, TurnsBase):
    def setUp(self):
        TurnsBase.setUp(self)
        Embedded.setUp(self)
        w = self.t.catalog.worlds.get(self.world.id)
        w.lore = w.lore + [KESTREL.model_copy(), TOMAS.model_copy(), PRISON.model_copy()]
        self.t.catalog.worlds.save(w)

    def test_a_campaign_turn_finds_world_lore_said_in_other_words(self):
        self.model.tokens = ["Gulls cry."]
        self.assertTrue(self.turn("I look up at the airship over the harbour.")[-1]["done"])
        system = "\n".join(m["content"] for m in self.model.prompts[-1][0])
        self.assertIn("patched-up dirigible", system)
        self.assertNotIn("island prison", system)
        self.assertTrue(self.t.campaigns.recall_rows(self.cid, "lore"))             # cached in the campaign

    def test_the_preview_shows_lore_found_by_meaning(self):
        lore = service.preview(self.t, self.cid, "I look up at the airship.")["lore"]
        self.assertIn("kestrel", [x["id"] for x in lore])
        self.assertNotIn("prison", [x["id"] for x in lore])

    def test_the_last_turns_are_asked_too(self):
        self.model.tokens = ["The great dirigible drifts over the harbour."]
        self.turn("I wait on the pier.")
        lore = service.preview(self.t, self.cid, "I keep waiting here quietly.")["lore"]
        self.assertIn("kestrel", [x["id"] for x in lore])

    def test_deleting_the_campaign_drops_its_lore_vectors(self):
        service.preview(self.t, self.cid, "I look up at the airship.")
        self.assertTrue(self.t.campaigns.recall_rows(self.cid, "lore"))
        self.t.campaigns.delete(self.cid)
        self.assertEqual(self.t.campaigns.recall_rows(self.cid, "lore"), [])


if __name__ == "__main__":
    unittest.main()
