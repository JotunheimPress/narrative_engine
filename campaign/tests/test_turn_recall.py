"""Earlier moments recalled (WHIMSY_PARITY_PLAN.md S-15; Whimsy #98, #133, #160): turns the summary
covers are indexed, and each prompt recalls the ones about what's happening now that its voice may
know of, marked as past. A stand-in embedder maps topic words to dimensions.

    .venv/bin/python -m unittest campaign.tests.test_turn_recall
"""
from __future__ import annotations

import asyncio
import unittest
from unittest import mock

import numpy as np
from muninn import embeddings

from campaign import cast, recall, service
from campaign.jobs import MemoryJobs
from campaign.models import Event, SceneChange, SceneRecord
from campaign.tests.test_lore_recall import Store
from campaign.tests.test_narrator import TurnsBase, scene
from campaign import narrator as cp

TOPICS = ["raven", "ferry", "lantern", "tide", "debt", "vault", "sister", "harbour", "rope", "bell"]


def vec(text):
    v = np.array([1.0 if t in (text or "").lower() else 0.0 for t in TOPICS] + [0.2], dtype=np.float32)
    return v / np.linalg.norm(v)


def ev(seq, type_, text, present=(), segments=None):
    payload = {"text": text, "present": list(present)}
    if segments:
        payload["segments"] = segments
    return Event(id=f"e{seq}", seq=seq, type=type_, payload=payload)


def story():
    """Ten turns, each about one topic; Tom was there for the first five, Mara for the rest."""
    evs = []
    for i, t in enumerate(TOPICS):
        who = "tom" if i < 5 else "mara"
        evs.append(ev(2 * i + 1, "player_action", f"I ask about the {t} again."))
        evs.append(ev(2 * i + 2, "narration", f"Everyone talks about the {t} for a while.", present=[who]))
    return evs


class Embedded(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(embeddings, "available", lambda: True),
                  mock.patch.object(embeddings, "encode",
                                    lambda texts, is_query=False: np.stack([vec(t) for t in texts]))):
            p.start()
            self.addCleanup(p.stop)


class Index(Embedded):
    def setUp(self):
        super().setUp()
        self.sc = scene()
        self.st, self.store, self.evs = self.sc.state, Store(), story()

    def seqs(self):
        return {r["meta"]["seq"] for r in self.store.recall_rows("c1", recall.TURN_KIND)}

    def find(self, viewer, q):
        return recall.search(self.store, "c1", self.st, self.evs, viewer, q)

    def test_turns_are_indexed_in_labelled_pieces(self):
        names = {"mara": "Mara Vell"}
        self.assertEqual(recall.chunks(ev(1, "player_action", "I  wave."), names, "Wren"), ["Wren: I wave."])
        segs = [{"member_id": "mara", "text": "She nods."}, {"speaker": "Guard", "text": "x" * 700}]
        pieces = recall.chunks(ev(2, "narration", "", segments=segs), names, "Wren")
        self.assertTrue(pieces[0].startswith("[Mara Vell] She nods."))
        self.assertTrue(all(len(p) <= recall.CHUNK_CHARS for p in pieces))
        self.assertIn("[Guard] xxx", "".join(pieces))

    def test_short_pieces_share_a_chunk_up_to_its_size(self):
        segs = [{"speaker": "A", "text": "y" * 350}, {"speaker": "B", "text": "z" * 350}, {"speaker": "C", "text": "w"}]
        pieces = recall.chunks(ev(2, "narration", "", segments=segs), {}, "Wren")
        self.assertEqual(len(pieces), 2)
        self.assertTrue(pieces[1].startswith("[B] zzz") and pieces[1].endswith("[C] w"))

    def test_sync_indexes_what_the_summary_covers_once(self):
        self.st.summary_through = 10
        self.assertEqual(recall.sync(self.store, "c1", self.st, self.evs, "Wren"), 10)
        self.assertEqual(recall.sync(self.store, "c1", self.st, self.evs, "Wren"), 0)       # nothing new
        self.st.summary_through = 20
        self.assertEqual(recall.sync(self.store, "c1", self.st, self.evs, "Wren"), 10)
        recall.sync(self.store, "c1", self.st, self.evs[:-4], "Wren")                       # two turns rolled back
        self.assertEqual(self.seqs(), set(range(1, 17)))

    def test_scene_records_are_indexed_with_who_was_there(self):
        self.st.summary_through = 20
        self.evs.append(Event(id="sc1", seq=21, type="scene_changed", payload={"location": "The lighthouse"}))
        self.st.scene_records = [SceneRecord(scene=1, location="The pier", from_seq=1, through_seq=10,
                                             present=["tom"], text="- Tom told of the raven.", event_id="sc1")]
        recall.sync(self.store, "c1", self.st, self.evs, "Wren")
        rec = [r["meta"] for r in self.store.recall_rows("c1", recall.TURN_KIND) if r["meta"]["kind"] == "scene"]
        self.assertEqual([(m["text"], m["present"]) for m in rec], [("Scene 1 (The pier): Tom told of the raven.", ["tom"])])
        mara = self.st.cast["mara"]
        self.assertNotIn("sc1", recall.allowed_ids(self.st, self.evs, mara))
        self.assertIn("sc1", recall.allowed_ids(self.st, self.evs, self.st.cast["tom"]))

    def test_the_narrator_recalls_any_turn_a_core_ai_only_what_they_saw(self):
        self.st.summary_through = 20
        recall.sync(self.store, "c1", self.st, self.evs, "Wren")
        self.assertTrue(any("raven" in h["text"] for h in self.find(None, "Tell me about the raven again please")))
        mara = self.st.cast["mara"]
        self.assertFalse(any("raven" in h["text"] for h in self.find(mara, "Tell me about the raven again please")))
        self.assertTrue(any("sister" in h["text"] for h in self.find(mara, "Tell me about the sister again please")))

    def test_a_core_ai_doesnt_recall_a_turn_they_were_only_talked_about_in(self):
        self.evs[1] = ev(2, "narration", "Everyone talks about Mara Vell and the raven.", present=["tom"])
        self.st.summary_through = 20
        recall.sync(self.store, "c1", self.st, self.evs, "Wren")
        hits = self.find(self.st.cast["mara"], "Tell me about the raven again please")
        self.assertFalse(any("raven" in h["text"] for h in hits))

    def test_turns_after_the_summary_or_off_the_timeline_are_not_recalled(self):
        self.st.summary_through = 20
        recall.sync(self.store, "c1", self.st, self.evs, "Wren")
        self.st.summary_through = 8
        self.assertTrue(all(h["seq"] <= 8 for h in self.find(None, "Tell me about the sister again please")))
        self.st.summary_through = 20
        self.evs = self.evs[:12]                                         # rolled back, not yet synced
        self.assertTrue(all(h["seq"] <= 12 for h in self.find(None, "Tell me about the sister again please")))

    def test_a_recalled_action_brings_its_answer(self):
        self.st.summary_through = 20
        recall.sync(self.store, "c1", self.st, self.evs, "Wren")
        hits = self.find(None, "I ask about the bell again now")
        self.assertEqual([h["seq"] for h in hits if "bell" in h["text"]], [19, 20])

    def test_a_recalled_action_brings_an_answer_that_doesnt_match(self):
        self.evs[19] = ev(20, "narration", "The rope creaks; nobody answers.", present=["mara"])
        self.st.summary_through = 20
        recall.sync(self.store, "c1", self.st, self.evs, "Wren")
        self.evs += [ev(21, "player_action", "I hum a tune quietly."), ev(22, "narration", "Gulls cry overhead.")]
        hits = self.find(None, "I ask about the bell again now")
        self.assertIn("The rope creaks; nobody answers.", [h["text"] for h in hits])

    def test_small_talk_and_short_queries_find_nothing(self):
        self.st.summary_through = 20
        recall.sync(self.store, "c1", self.st, self.evs, "Wren")
        self.evs += [ev(21, "player_action", "I hum a tune quietly."), ev(22, "narration", "Gulls cry overhead.")]
        self.assertEqual(self.find(None, "Nice weather we have today"), [])               # about nothing indexed
        self.assertEqual(self.find(None, "raven?"), [])                                   # too short to ask
        self.st.summary_through = 2
        self.evs[1] = ev(2, "narration", "Everyone talks about the ferry.", present=["tom"])
        self.store = Store()
        recall.sync(self.store, "c1", self.st, self.evs, "Wren")
        self.assertEqual(self.find(None, "Tell me about the raven again please"), [])     # too few to judge

    def test_a_query_that_matches_everything_alike_finds_nothing(self):
        meta = [{"text": f"t{i}"} for i in range(5)]
        same = np.stack([vec("the raven")] * 5)
        self.assertEqual(recall.gate(same, meta, "about the raven again", 3, recall.MIN_MARGIN), [])
        one = np.stack([vec("the raven")] + [vec("the ferry")] * 4)
        self.assertEqual([h["text"] for h in recall.gate(one, meta, "about the raven again", 3, recall.MIN_MARGIN)],
                         ["t0"])

    def test_no_summary_no_model_or_a_failure_finds_nothing(self):
        self.st.summary_through = 20
        recall.sync(self.store, "c1", self.st, self.evs, "Wren")
        self.st.summary_through = 0                                                       # e.g. after a rollback
        self.assertEqual(self.find(None, "Tell me about the raven again please"), [])
        self.st.summary_through = 20
        with mock.patch.object(embeddings, "available", lambda: False):
            self.assertEqual(recall.sync(self.store, "c1", self.st, self.evs, "Wren"), 0)
        self.store.fail = True
        self.assertEqual(recall.sync(self.store, "c1", self.st, self.evs, "Wren"), 0)
        self.assertEqual(self.find(None, "Tell me about the raven again please"), [])


class Prompt(unittest.TestCase):
    def test_recall_goes_in_the_memory_layer_for_both_voices_marked_as_past(self):
        sc = scene()
        sc.recalled = [{"text": "[Mara Vell] Mara owes the sea.", "seq": 3, "score": 0.8}]
        narr = cp.system_text(cp.compile_turn(sc, 8192).messages)
        self.assertIn("Earlier in the story (these happened before, not just now: never answer them as if they had "
                      "just been said; answer Wren's newest words):\n- (earlier, in an earlier scene) "
                      "[Mara Vell] Mara owes the sea.", narr)
        cast.change(sc.state, "mara", "promote", tier="core")
        core = cp.system_text(cp.compile_core(sc, sc.state.cast["mara"], 8192).messages)
        self.assertIn("- (earlier, in an earlier scene) [Mara Vell] Mara owes the sea.", core)

    def test_recall_is_in_the_part_that_changes_each_turn(self):
        sc = scene()
        sc.recalled = [{"text": "[Mara Vell] Mara owes the sea.", "seq": 3, "score": 0.8}]
        msgs = cp.compile_turn(sc, 8192).messages
        self.assertNotIn("owes the sea", msgs[0]["content"])
        self.assertIn("=== RECALLED ===", "\n".join(m["content"] for m in msgs[1:] if m["role"] == "system"))

    def test_a_recalled_moment_says_where_it_happened(self):
        evs = [Event(seq=2, type="scene_changed", payload={"location": "Forbidden Forest Edge", "date": "Late Evening"}),
               Event(seq=5, type="scene_changed", payload={"location": "Great Hall", "date": "Morning"})]
        hits = [{"text": "Rowan: well, I sensed these dark forces", "seq": 3}, {"text": "[Hermione] Toast.", "seq": 6}]
        text = recall.block(hits, evs, "Rowan")
        self.assertIn("answer Rowan's newest words", text)
        self.assertIn("- (earlier, at Forbidden Forest Edge, Late Evening) Rowan: well, I sensed these dark forces", text)
        self.assertIn("- (earlier, at Great Hall, Morning) [Hermione] Toast.", text)
        self.assertEqual(recall.block([], evs, "Rowan"), "")

    def test_the_block_keeps_to_its_budget(self):
        hits = [{"text": "x" * 500, "seq": i} for i in range(10)]
        self.assertLessEqual(len(recall.block(hits)), recall.BLOCK_CHARS + 200)


class Job(Embedded, TurnsBase):
    def setUp(self):
        TurnsBase.setUp(self)
        Embedded.setUp(self)

    def play(self, n):
        self.model.fold_answer = "- Wren asked about the raven.\nWhere things stand: Wren is on the pier."
        self.model.extract = "{}"

        async def go():
            jobs = MemoryJobs(abort_delays=())
            for i in range(n):
                self.model.tokens = [f'[Mara Vell] "The {TOPICS[i % 10]} again, turn {i}."']
                [x async for x in service.turn(self.t, self.model, self.cid, f"I ask about the {TOPICS[i % 10]}.",
                                               jobs=jobs)]
                await asyncio.gather(*jobs.tasks)
        asyncio.run(go())
        return self.t.campaigns.load_state(self.cid)

    def rows(self):
        return self.t.campaigns.recall_rows(self.cid, recall.TURN_KIND)

    def test_the_memory_job_indexes_what_the_summary_covers(self):
        st = self.play(12)
        seqs = {r["meta"]["seq"] for r in self.rows()}
        self.assertTrue(st.summary_through > 0 and seqs)
        self.assertLessEqual(max(seqs), st.summary_through)
        on = {e.id for e in self.t.campaigns.read_timeline(self.cid)}
        self.assertTrue(all(r["meta"]["event_id"] in on for r in self.rows()))

    def test_the_next_turn_recalls_an_earlier_one(self):
        self.play(12)
        lay = service.preview(self.t, self.cid, "Tell me about the raven once more please.")
        text = "\n".join(m["content"] for m in lay["messages"])
        self.assertIn("Earlier in the story", text)
        self.assertIn("raven", text.split("Earlier in the story", 1)[1])

    def test_a_turn_recalls_an_earlier_one_in_its_prompt(self):
        self.play(12)
        self.model.tokens = ["Gulls cry."]
        self.turn("Tell me about the raven once more please.")
        text = "\n".join(m["content"] for m in self.model.prompts[-1][0])
        self.assertIn("Earlier in the story", text)

    def test_a_rollback_drops_undone_turns_at_the_next_job(self):
        st = self.play(12)
        service.rollback(self.t, self.cid, 2)
        self.play(1)
        on = {e.id for e in self.t.campaigns.read_timeline(self.cid)}
        self.assertTrue(all(r["meta"]["event_id"] in on for r in self.rows()))
        self.assertLess(len(self.rows()), 1 + st.summary_through)


if __name__ == "__main__":
    unittest.main()
