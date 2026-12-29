"""S-10 of WHIMSY_CHAT_PLAN.md: chats recall earlier moments and find lore by meaning. Ported from companion's
tests/test_story_memory.py, test_recall_store.py and test_lore_recall.py (their index files become the chat
store's recall rows), with recall in a turn's prompt; chat/tests/test_on_pg.py runs the store ones again on
Postgres. Stand-in embedders: a word hash (companion's story tests), named words (its recall-store tests) and
concepts (its lore tests)."""
from __future__ import annotations

import asyncio
import hashlib
import unittest
from unittest import mock

import numpy as np
from muninn import embeddings

from chat.tests import told
from chat import memory, recall, service
from chat.models import CharacterMemory, Chat, ChatMessage, MemoryFact, chat_owner, pair_owner
from chat.tests.test_longterm import PairModel
from chat.tests.test_memory import JobBase

DIM = 384


def run(coro):
    return asyncio.run(coro)


def hashed(texts, is_query=False):
    out = np.zeros((len(texts), DIM), dtype=np.float32)
    for i, t in enumerate(texts):
        for w in (t or "").lower().split():
            w = w.strip(".,!?:;'\"()")
            if w:
                out[i, int(hashlib.sha256(w.encode()).hexdigest()[:8], 16) % DIM] += 1.0
        out[i, 0] += 0.1
    return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)


WORDS = ["raven", "ferry", "lantern", "tide", "debt", "vault", "sister", "harbour"]


def worded(texts, is_query=False):
    def vec(t):
        v = np.array([1.0 if w in (t or "").lower() else 0.0 for w in WORDS] + [0.3], dtype=np.float32)
        return v / np.linalg.norm(v)
    return np.stack([vec(t) for t in texts])


CONCEPTS = {"airship": 1, "kestrel": 1, "dirigible": 1, "gondola": 1, "brother": 2, "tomas": 2, "sibling": 2,
            "prison": 3, "saltmarsh": 3, "jail": 3, "locked": 3, "compass": 4, "mother": 4}


def concepts(texts, is_query=False):
    out = np.zeros((len(texts), 64), dtype=np.float32)
    for i, t in enumerate(texts):
        for w in (t or "").lower().split():
            w = w.strip(".,!?:;'\"()*")
            if w in CONCEPTS:
                out[i, CONCEPTS[w]] += 1.0
            elif w.startswith("filler"):
                out[i, 10 + int(w[6:] or 0) % 50] += 1.0
        out[i, 0] += 0.3
    return out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)


class Embedder:
    """`with Embedder(encode) as e:` the embedder is there, and `e.n` counts the texts embedded as entries."""

    def __init__(self, encode):
        self.encode, self.n = encode, 0

    def _enc(self, texts, is_query=False):
        if not is_query:
            self.n += len(texts)
        return self.encode(texts, is_query)

    def __enter__(self):
        self._p = mock.patch.multiple(embeddings, available=lambda: True, encode=self._enc)
        self._p.start()
        return self

    def __exit__(self, *a):
        self._p.stop()


class Answers:
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    async def generate_answer(self, prompt, params):
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else "NONE"


def _msg(role, text):
    return ChatMessage(role=role, content=text)


# ---- world lines and episodes (companion's test_story_memory.py) ----
class Story(unittest.TestCase):
    def test_world_lines_keep_narration_and_her_sentences_that_name_others(self):
        msgs = [_msg("narrator", "Rain hammers the shutters of the Gilded Gull."), _msg("narrator", "Thunder, Bess."),
                _msg("char", "*She leans in.* Old Bess runs this place. She owes Captain Imra a favour. I like the rain."),
                _msg("char", "Jonah, you look tired. Mira thinks so too."),
                _msg("user", "Tell me about Bess.")]
        self.assertEqual(recall.world_lines(msgs, "Mira Vale", "Jonah"),
                         ["Narrator: Rain hammers the shutters of the Gilded Gull.",
                          "Mira Vale: Old Bess runs this place.", "Mira Vale: She owes Captain Imra a favour."])

    def test_world_lines_read_the_take_shown_and_keep_the_newest(self):
        m = ChatMessage(role="char", content="x", swipes=["Then Pell sails at dawn.", "Then Corso sails at dusk."],
                        swipe_index=1)
        self.assertEqual(recall.world_lines([m], "Mira", "Jonah"), ["Mira: Then Corso sails at dusk."])
        many = [_msg("narrator", f"The bell of tower number {i} rings out.") for i in range(20)]
        lines = recall.world_lines(many, "Mira", "Jonah")
        self.assertEqual((len(lines), lines[-1]), (recall.WORLD_MAX_PER_PASS, "Narrator: The bell of tower number 19 rings out."))

    def test_a_possessive_name_still_counts(self):
        self.assertTrue(recall._names_other_than("The ship was Bess's pride.", {"mira", "jonah"}))
        self.assertFalse(recall._names_other_than("That was Mira's idea.", {"mira", "jonah"}))

    def test_a_contracted_pronoun_is_not_a_name(self):
        own = {"mira", "jonah"}
        self.assertFalse(recall._names_other_than("Then I'm learning proper knots this week.", own))
        self.assertFalse(recall._names_other_than("And we'll see. I'll pack the biscuits.", own))
        self.assertTrue(recall._names_other_than("Then I'm learning knots from Pell.", own))

    def test_episode_note_is_short_dated_and_none_means_nothing(self):
        note = run(recall.episode_note(Answers("Jonah and Mira hired Pell to sail them to Gull Rock under fog."),
                                       "Jonah: Can you take us?", "Mira Vale", "Jonah", when="Nov 6"))
        self.assertEqual(note, "Earlier (Nov 6): Jonah and Mira hired Pell to sail them to Gull Rock under fog.")
        self.assertEqual(run(recall.episode_note(Answers("NONE"), "x", "Mira", "Jonah")), "")
        self.assertEqual(run(recall.episode_note(Answers("No new events took place in this part of the story at all."),
                                                 "x", "Mira", "Jonah")), "")
        self.assertEqual(run(recall.episode_note(Answers("ok"), "x", "Mira", "Jonah")), "")

    def test_a_failed_episode_call_is_no_note(self):
        class Down:
            async def generate_answer(self, prompt, params):
                raise RuntimeError("down")
        self.assertEqual(run(recall.episode_note(Down(), "x", "Mira", "Jonah")), "")

    def test_an_episode_that_continues_the_story_is_dropped(self):
        for story in ('Mira: *orders two more ales* "If we\'re staying, we might as well enjoy it."',
                      '*She glances at the map again.*', 'Mira says, "Gull Rock isn\'t far."'):
            self.assertEqual(run(recall.episode_note(Answers(story), "x", "Mira", "Jonah")), "")
        mixed = "Jonah won Corso's map in a dice game at the Gilded Eel.\nMira: \"Nice roll.\""
        self.assertEqual(run(recall.episode_note(Answers(mixed), "x", "Mira", "Jonah")),
                         "Earlier: Jonah won Corso's map in a dice game at the Gilded Eel.")

    def test_an_episode_heading_is_not_part_of_the_note(self):
        note = run(recall.episode_note(Answers("The key events:\nJonah won the map from Corso at the Gilded Eel."),
                                       "x", "Mira", "Jonah"))
        self.assertEqual(note, "Earlier: Jonah won the map from Corso at the Gilded Eel.")

    def test_a_long_episode_ends_at_a_sentence(self):
        long = ("Jonah won the map from Corso in a dice game at the Gilded Eel. " * 3
                + "Then they hired Pell to row them out past the breakwater towards Gull Rock in the fog.")
        note = run(recall.episode_note(Answers(long), "x", "Mira", "Jonah"))
        self.assertTrue(note.endswith("."))
        self.assertLessEqual(len(note), recall.MAX_CHARS)

    def test_italics_around_a_whole_summary_are_unwrapped_and_fragments_dropped(self):
        self.assertEqual(run(recall.episode_note(Answers("*Mira and Jonah hired Pell to take them by ferry to Gull Rock.*"),
                                                 "x", "Mira", "Jonah")),
                         "Earlier: Mira and Jonah hired Pell to take them by ferry to Gull Rock.")
        self.assertEqual(run(recall.episode_note(Answers("Jonah won the map at the Gilded Eel. Corso lost the dice game "
                                                         "and handed over the map to"), "x", "Mira", "Jonah")),
                         "Earlier: Jonah won the map at the Gilded Eel.")
        self.assertEqual(run(recall.episode_note(Answers("Corso lost the dice game and handed over the map to"),
                                                 "x", "Mira", "Jonah")), "")


def _story_chat():
    return Chat(messages=[_msg("user", "Where can we find a boat at this hour?"),
                          _msg("char", "Pell keeps a skiff at the Tar Docks. He owes me."),
                          _msg("narrator", "A foghorn sounds somewhere past the breakwater."),
                          _msg("user", "Then let's go and wake Pell up right now.")])


class SceneStory(unittest.TestCase):
    def test_one_episode_note_per_turn_however_many_pieces(self):
        from chat.tests.test_memory import BUDGET, LONG
        keep, recall.fold_budget = recall.fold_budget, lambda _ctx: BUDGET
        c = Chat(messages=[_msg("user", "alpha"), _msg("char", LONG), _msg("user", "bravo")])
        m = Answers()
        try:
            run(recall.scene_story(m, c.messages, 0, 3, "Mira", "Jonah", lambda ms: memory._transcript(ms, "Mira", "Jonah"),
                                   memory._label("Mira", "Jonah")))
        finally:
            recall.fold_budget = keep
        self.assertEqual(len(m.prompts), 3)          # "alpha", LONG in four pieces, "bravo": one note each
        self.assertEqual(run(recall.scene_story(m, c.messages, 2, 2, "Mira", "Jonah", None, None)), [])


class FoldStory(unittest.TestCase):
    def fold(self, m, **kw):
        pending: dict = {}
        ok = run(memory.fold_into_longterm(m, CharacterMemory(), _story_chat(), "Mira Vale", "Jonah", consolidate=True,
                                           pending=pending, **kw))
        return ok, pending

    def test_a_fold_gathers_episodes_and_world_lines_beside_the_turns(self):
        ok, pending = self.fold(Answers("- Jonah wants a boat.", "They went to the Tar Docks to find Pell and his skiff."),
                                story=True)
        self.assertTrue(ok)
        self.assertEqual(sorted(e["kind"] for e in pending["story"]), ["episode", "world", "world"])
        self.assertTrue(any(e["text"].startswith("Earlier (") and "Tar Docks" in e["text"] for e in pending["story"]))
        self.assertEqual([e["text"] for e in pending["turns"]],      # her lines stay out of it
                         ["Jonah: Where can we find a boat at this hour?", "Jonah: Then let's go and wake Pell up right now."])

    def test_a_failed_fold_gathers_nothing(self):
        ok, pending = self.fold(Answers("Here is the updated memory:"), story=True)
        self.assertEqual((ok, pending), (False, {}))

    def test_without_story_there_is_no_episode_call(self):
        m = Answers("- Jonah wants a boat.")
        ok, pending = self.fold(m)
        self.assertEqual((len(m.prompts), pending["story"]), (1, []))

    def test_only_facts_that_survive_the_cap_are_indexed_and_evicted_bullets_are(self):
        keep, memory.LONGTERM_KEEP_BULLETS = memory.LONGTERM_KEEP_BULLETS, 1
        mem = CharacterMemory(summary="- Jonah once sailed.",
                              facts=[MemoryFact(text=f"Jonah's fact {i}", origin="user") for i in range(memory.LONGTERM_MAX_FACTS)])
        pending: dict = {}
        try:
            run(memory.fold_into_longterm(Answers("- Jonah wants a boat.", "Jonah owns a red bicycle."), mem, _story_chat(),
                                          "Mira", "Jonah", consolidate=True, extract_facts=True, pending=pending))
        finally:
            memory.LONGTERM_KEEP_BULLETS = keep
        self.assertEqual(pending["evicted"], [{"text": "Jonah once sailed.", "kind": "memory"}])
        self.assertEqual(pending["facts"], [])          # the store was full of hand-written ones: it never landed


# ---- the index over the chat store's rows (companion's muninn.recall paths) ----
class Index(JobBase):
    def store(self):
        return self.tenant().chats

    def rows(self, owner, kind=recall.TURN_KIND):
        return self.store().recall_rows(owner, kind)

    def test_without_an_embedder_nothing_is_indexed_or_found(self):
        self.assertFalse(recall.index_add(self.store(), "o", recall.TURN_KIND, [{"text": "the raven again", "kind": "turn"}]))
        self.assertEqual((self.rows("o"), recall.search(self.store(), "o", recall.TURN_KIND, "tell me about the raven")), ([], []))
        self.assertEqual(recall.find_lore(self.store(), "o", [], [], 99), [])

    def test_nothing_to_add_writes_nothing(self):
        with Embedder(worded):
            self.assertFalse(recall.index_add(self.store(), "o", recall.TURN_KIND, [{"text": "  ", "kind": "turn"}]))

    def test_a_query_that_matches_everything_alike_finds_nothing(self):
        with Embedder(worded):
            recall.index_add(self.store(), "o", recall.TURN_KIND,
                             [{"text": f"Eli: the lantern and the {w}", "kind": "turn"} for w in WORDS if w != "lantern"])
            self.assertEqual(recall.search(self.store(), "o", recall.TURN_KIND, "tell me about the lantern"), [])

    def test_a_search_needs_three_words_three_entries_and_a_clear_winner(self):
        with Embedder(worded):
            add = [{"text": f"Eli talked about the {w} again", "kind": "turn"} for w in WORDS]
            recall.index_add(self.store(), "o", recall.TURN_KIND, add[:2])
            self.assertEqual(recall.search(self.store(), "o", recall.TURN_KIND, "tell me about the lantern"), [])
            recall.index_add(self.store(), "o", recall.TURN_KIND, add[2:])
            hits = recall.search(self.store(), "o", recall.TURN_KIND, "tell me about the lantern", 1)
            self.assertEqual([h["text"] for h in hits], ["Eli talked about the lantern again"])
            self.assertEqual(recall.search(self.store(), "o", recall.TURN_KIND, "the lantern"), [])
            self.assertEqual(recall.search(self.store(), "o", recall.TURN_KIND, "how are you today"), [])

    def test_rows_keep_their_order_and_a_long_text_is_cut(self):
        with Embedder(worded):
            for i in range(3):
                recall.index_add(self.store(), "o", recall.TURN_KIND, [{"text": f"turn {i} " + "x" * 400, "kind": "turn"}])
        texts = [r["meta"]["text"] for r in self.rows("o")]
        self.assertEqual([t[:6] for t in texts], ["turn 0", "turn 1", "turn 2"])
        self.assertEqual({len(t) for t in texts}, {recall.MAX_CHARS})

    def test_past_the_cap_the_oldest_turns_go_never_facts(self):
        with Embedder(worded):
            recall.index_add(self.store(), "o", recall.TURN_KIND, [{"text": "Eli has a sister", "kind": "fact"}])
            recall.index_add(self.store(), "o", recall.TURN_KIND,
                             [{"text": f"Eli: turn {i} about the tide", "kind": "turn"} for i in range(4)], max_vectors=3)
        self.assertEqual([r["meta"]["text"] for r in self.rows("o")],
                         ["Eli has a sister", "Eli: turn 2 about the tide", "Eli: turn 3 about the tide"])

    def test_facts_are_replaced_whole(self):
        with Embedder(worded):
            recall.index_add(self.store(), "o", recall.TURN_KIND, [{"text": "Eli: the raven again", "kind": "turn"},
                                                                   {"text": "Eli has a sister", "kind": "fact"}])
            recall.index_add(self.store(), "o", recall.TURN_KIND, [{"text": "Eli owes a debt", "kind": "fact"}],
                             replace_kind="fact")
        self.assertEqual([r["meta"]["text"] for r in self.rows("o")], ["Eli: the raven again", "Eli owes a debt"])

    def test_story_index_is_capped_world_lines_first(self):
        keep, recall.STORY_MAX_ENTRIES = recall.STORY_MAX_ENTRIES, 3
        try:
            with Embedder(hashed):
                recall.story_add(self.store(), "o", [{"text": "Earlier: an episode about the lighthouse", "kind": "episode"}])
                recall.story_add(self.store(), "o", [{"text": f"Mira: Pell sails the skiff number {i}", "kind": "world"}
                                                     for i in range(4)])
        finally:
            recall.STORY_MAX_ENTRIES = keep
        meta = [r["meta"] for r in self.rows("o", recall.STORY_KIND)]
        self.assertEqual((len(meta), meta[0]["kind"], meta[-1]["text"]),
                         (3, "episode", "Mira: Pell sails the skiff number 3"))
        self.assertFalse(recall.story_add(self.store(), "o", []))

    def test_story_search_has_its_own_gate(self):
        with Embedder(hashed):
            recall.story_add(self.store(), "o", [{"text": t, "kind": "world"} for t in (
                "Mira: Pell keeps a skiff at the Tar Docks", "Narrator: A foghorn sounds past the breakwater",
                "Mira: Old Bess runs the Gilded Gull inn", "Narrator: Snow settles on the chapel roof")])
            self.assertEqual(recall.search_story(self.store(), "o", "who keeps a skiff at the docks"), [])  # too small
            recall.story_add(self.store(), "o", [{"text": t, "kind": "world"} for t in (
                "Mira: The lighthouse keeper is called Aldous", "Narrator: Gulls wheel over the harbour wall",
                "Mira: Corso cheats at dice in the Gilded Eel", "Narrator: The tide turns early tonight")])
            hits = recall.search_story(self.store(), "o", "who keeps a skiff at the docks")
            self.assertTrue(hits and "skiff" in hits[0]["text"])
            keep, recall.STORY_MIN_SCORE = recall.STORY_MIN_SCORE, 0.99
            try:
                self.assertEqual(recall.search_story(self.store(), "o", "who keeps a skiff at the docks"), [])
            finally:
                recall.STORY_MIN_SCORE = keep

    def test_a_failing_store_finds_and_indexes_nothing(self):
        class Down:
            def recall_rows(self, *a):
                raise RuntimeError("down")
        with Embedder(worded):
            self.assertFalse(recall.index_add(Down(), "o", recall.TURN_KIND, [{"text": "the raven", "kind": "turn"}]))
            self.assertEqual(recall.search(Down(), "o", recall.TURN_KIND, "tell me about the raven"), [])
            self.assertEqual(recall.count(Down(), "o", recall.TURN_KIND), 0)


# ---- the memory job writes them, and a turn reads them ----
LINES = ("Where can we find a boat at this hour?", "Pell keeps a skiff at the Tar Docks. He owes me.",
         "Then let's go and wake Pell up right now.", "Fine.",
         "Tell me about the raven over the harbour.", "It circles the old lighthouse.")


class RecallModel(PairModel):
    def __init__(self):
        super().__init__()
        self.episode, self.episode_prompts = "They went to the Tar Docks to find Pell and his skiff.", []

    async def generate_answer(self, prompt, params):
        if prompt.startswith("Below is part of an ongoing roleplay"):
            self.episode_prompts.append(prompt)
            return self.episode
        return await super().generate_answer(prompt, params)


class Turns(JobBase):
    def setUp(self):
        super().setUp()
        self.model = RecallModel()
        self.id = self.chat(template_id=self.mira["id"], player_id=self.eli["id"])["id"]
        self.seed(*LINES)
        self.pair = pair_owner(self.mira["id"], self.eli["id"])

    def rows(self, owner, kind=recall.TURN_KIND):
        return [r["meta"] for r in self.tenant().chats.recall_rows(owner, kind)]

    def system(self):
        return told(self.model.seen[-1])

    def play(self, text="hi"):
        async def go():
            await self.say(text)
            await self.settle()
        run(go())

    def test_the_job_indexes_the_players_turns_and_the_story_of_what_it_folded(self):
        with Embedder(hashed):
            self.play()
        self.assertEqual([m["text"] for m in self.rows(self.pair)], [f"Eli: {LINES[i]}" for i in (0, 2, 4)])
        story = self.rows(self.pair, recall.STORY_KIND)
        self.assertEqual([m["kind"] for m in story], ["world", "episode"])
        self.assertEqual(story[0]["text"], "Mira: Pell keeps a skiff at the Tar Docks.")
        self.assertEqual(self.rows(chat_owner(self.id)), [])

    def test_the_jobs_new_facts_and_evicted_bullets_are_indexed_and_a_later_fold_adds_only_new_turns(self):
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"],
                               lambda p: setattr(p.memory, "summary", "- Eli once sailed.") or True)
        self.model.facts = "Eli keeps bees on the roof."
        keep, memory.LONGTERM_KEEP_BULLETS = memory.LONGTERM_KEEP_BULLETS, 1
        try:
            with Embedder(hashed):
                self.play()
                self.seed("Then tell me about the lighthouse keeper.", "Aldous? He drinks.")
                self.play()
        finally:
            memory.LONGTERM_KEEP_BULLETS = keep
        texts = [m["text"] for m in self.rows(self.pair)]
        self.assertIn("Eli keeps bees on the roof.", texts)
        self.assertIn("Eli once sailed.", texts)
        turns = [x for x in texts if x.startswith("Eli: ")]
        self.assertEqual(len(turns), len(set(turns)))
        self.assertIn("Eli: Then tell me about the lighthouse keeper.", turns)

    def test_story_memory_off_or_no_embedder_makes_no_episode_call(self):
        self.play()
        self.assertEqual((self.model.episode_prompts, self.rows(self.pair)), ([], []))
        self.c.patch(f"{self.base}/chat-settings", json={"story_memory": False})
        self.seed(*LINES)
        with Embedder(hashed):
            self.play()
        self.assertEqual(self.model.episode_prompts, [])
        self.assertTrue(self.rows(self.pair))                       # the turns still go in
        self.assertEqual(self.rows(self.pair, recall.STORY_KIND), [])

    def test_a_job_that_yields_indexes_nothing(self):
        async def go():
            gate, started = asyncio.Event(), asyncio.Event()

            async def wait():
                started.set()
                await gate.wait()
            self.model.during = wait
            await self.say()
            await asyncio.wait_for(started.wait(), 5)
            await self.jobs.step_aside()
            gate.set()
            await self.settle()
        with Embedder(hashed):
            run(go())
        self.assertEqual((self.rows(self.pair), self.rows(self.pair, recall.STORY_KIND)), ([], []))

    def test_a_turn_recalls_what_its_pairing_indexed(self):
        with Embedder(worded):
            recall.index_add(self.tenant().chats, self.pair, recall.TURN_KIND,
                             [{"text": f"Eli: we spoke of the {w}", "kind": "turn"} for w in WORDS])
            run(self.say("what about the lantern then"))
        self.assertIn("Things from earlier that may be relevant:\n- Eli: we spoke of the lantern", self.system())
        self.c.patch(f"{self.base}/chat-settings", json={"recall_enabled": False})
        with Embedder(worded):
            run(self.say("what about the lantern then"))
        self.assertNotIn("Things from earlier", self.system())

    def test_the_pairings_story_is_recalled_only_with_story_memory(self):
        with Embedder(worded):
            recall.story_add(self.tenant().chats, self.pair,
                             [{"text": f"Narrator: the {w} was seen at dawn", "kind": "world"} for w in WORDS])
            run(self.say("what about the lantern then"))
            self.assertIn("- Narrator: the lantern was seen at dawn", self.system())
            self.c.patch(f"{self.base}/chat-settings", json={"story_memory": False})
            run(self.say("what about the lantern then"))
        self.assertNotIn("Things from earlier", self.system())

    def test_the_long_term_block_makes_room_only_when_recall_found_something(self):
        self.c.patch(f"{self.base}/chat-settings", json={"summarize_after": 24})   # no memory job between the turns
        facts = [MemoryFact(text=f"Eli's old fact number {i:02d}, written out at some length to fill the block")
                 for i in range(40)]
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"],
                               lambda p: setattr(p.memory, "facts", facts) or True)
        with Embedder(worded):
            recall.index_add(self.tenant().chats, self.pair, recall.TURN_KIND,
                             [{"text": f"Eli: we spoke of the {w}", "kind": "turn"} for w in WORDS])
            run(self.say("nothing much to say here"))
            full = self.system()
            run(self.say("what about the lantern then"))
            shared = self.system()
        self.assertIn("number 10,", full)
        self.assertNotIn("number 10,", shared)                      # its oldest facts made room
        self.assertIn("- Eli: we spoke of the lantern", shared)
        block = shared.split("What Mira remembers about Eli")[1]
        self.assertLessEqual(len(block), memory.LONGTERM_BUDGET_CHARS + 40)

    def test_a_hit_already_in_the_long_term_block_gives_the_room_back(self):
        self.c.patch(f"{self.base}/chat-settings", json={"summarize_after": 24})   # no memory job between the turns
        facts = [MemoryFact(text=f"Eli's old fact number {i:02d}, written out at some length to fill the block")
                 for i in range(39)] + [MemoryFact(text="Eli: we spoke of the lantern")]
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"],
                               lambda p: setattr(p.memory, "facts", facts) or True)
        with Embedder(worded):
            recall.index_add(self.tenant().chats, self.pair, recall.TURN_KIND,
                             [{"text": f"Eli: we spoke of the {w}", "kind": "turn"} for w in WORDS])
            run(self.say("nothing much to say here"))
            full = self.system()
            run(self.say("what about the lantern then"))
        self.assertNotIn("Things from earlier", self.system())
        self.assertEqual(self.system().split("What Mira remembers")[1], full.split("What Mira remembers")[1])

    LONG_HIT = "Eli: the lantern story, " + "told at length " * 14

    def long_hits(self, owner):
        recall.index_add(self.tenant().chats, owner, recall.TURN_KIND,
                         [{"text": f"{self.LONG_HIT}{i}", "kind": "turn"} for i in range(4)]
                         + [{"text": f"Eli: small talk number {i}", "kind": "turn"} for i in range(8)])

    def test_recall_gets_what_the_long_term_block_leaves(self):
        self.c.patch(f"{self.base}/chat-settings", json={"summarize_after": 24})
        facts = [MemoryFact(text=f"Eli's old fact number {i:02d}, written out at some length to fill the block")
                 for i in range(40)]
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"],
                               lambda p: setattr(p.memory, "facts", facts) or True)
        with Embedder(worded):
            self.long_hits(self.pair)
            run(self.say("what about the lantern then"))
        self.assertEqual(self.system().count("Eli: the lantern story"), 2)

    def test_editing_facts_re_indexes_them(self):
        with Embedder(worded):
            recall.index_add(self.tenant().chats, self.pair, recall.TURN_KIND,
                             [{"text": "Eli: the raven again", "kind": "turn"}, {"text": "Eli has a sister", "kind": "fact"}])
            self.c.put(f"{self.base}/pairings/{self.mira['id']}/{self.eli['id']}/memory",
                       json={"facts": [{"text": "Eli owes a debt"}]})
            self.assertEqual([m["text"] for m in self.rows(self.pair)], ["Eli: the raven again", "Eli owes a debt"])
            self.c.put(f"{self.base}/pairings/{self.mira['id']}/{self.eli['id']}/memory", json={"summary": "- new"})
        self.assertEqual([m["text"] for m in self.rows(self.pair)], ["Eli: the raven again", "Eli owes a debt"])


class ScenarioChat(Turns):
    def setUp(self):
        super().setUp()
        sc = self.scenario(trust=10)
        self.id = self.chat(template_id=self.mira["id"], player_id=self.eli["id"], scenario_id=sc["id"])["id"]
        self.seed(*LINES)
        self.own = chat_owner(self.id)

    def test_the_job_indexes_the_players_turns_and_the_story_of_what_it_folded(self):
        with Embedder(hashed):
            self.play()
        self.assertEqual([m["text"] for m in self.rows(self.own)], [f"Eli: {LINES[i]}" for i in (0, 2, 4)])
        self.assertEqual([m["kind"] for m in self.rows(self.own, recall.STORY_KIND)], ["world", "episode"])
        self.assertEqual((self.rows(self.pair), self.model.longterm_prompts), ([], []))

    def test_story_memory_off_or_no_embedder_makes_no_episode_call(self):
        self.play()
        self.assertEqual((self.model.episode_prompts, self.rows(self.own)), ([], []))
        self.c.patch(f"{self.base}/chat-settings", json={"story_memory": False})
        self.seed(*LINES)
        with Embedder(hashed):
            self.play()
        self.assertEqual((self.model.episode_prompts, self.rows(self.own)), ([], []))

    def test_a_job_that_yields_indexes_nothing(self):
        async def go():
            await self.say()
            await self.started()
            await self.jobs.step_aside()
            self.model.gate.set()
            await self.settle()
        self.hold()
        with Embedder(hashed):
            run(go())
        self.assertEqual(self.rows(self.own), [])

    def hold(self):
        self.model.gate, self.model.started = asyncio.Event(), asyncio.Event()

    def test_a_summary_dropped_meanwhile_indexes_nothing(self):
        async def go():
            await self.say()
            await self.started()
            service.clear(self.tenant(), self.id)                 # moves the summary's basis
            self.model.gate.set()
            await self.settle()
        self.hold()
        with Embedder(hashed):
            run(go())
        self.assertEqual((self.rows(self.own), self.model.episode_prompts), ([], []))

    def test_a_turn_recalls_what_its_pairing_indexed(self):
        with Embedder(worded):
            recall.index_add(self.tenant().chats, self.own, recall.TURN_KIND,
                             [{"text": f"Eli: we spoke of the {w}", "kind": "turn"} for w in WORDS])
            recall.index_add(self.tenant().chats, self.pair, recall.TURN_KIND,
                             [{"text": f"Eli: pairing talk of the {w}", "kind": "turn"} for w in WORDS])
            run(self.say("what about the lantern then"))
        self.assertIn("Things from earlier that may be relevant:\n- Eli: we spoke of the lantern", self.system())
        self.assertNotIn("pairing talk", self.system())
        self.assertNotIn("What Mira remembers", self.system())
        self.c.patch(f"{self.base}/chat-settings", json={"story_memory": False})
        with Embedder(worded):
            run(self.say("what about the lantern then"))
        self.assertNotIn("Things from earlier", self.system())

    def test_the_pairings_story_is_recalled_only_with_story_memory(self):
        with Embedder(worded):
            recall.story_add(self.tenant().chats, self.own,
                             [{"text": f"Narrator: the {w} was seen at dawn", "kind": "world"} for w in WORDS])
            run(self.say("what about the lantern then"))
        self.assertIn("- Narrator: the lantern was seen at dawn", self.system())
        block = self.system().split("Things from earlier")[1]
        self.assertLessEqual(len(block), recall.SCENE_RECALL_CHARS)

    def test_the_long_term_block_makes_room_only_when_recall_found_something(self):
        pass                                                      # a scenario chat has no long-term block

    def test_a_hit_already_in_the_long_term_block_gives_the_room_back(self):
        pass

    def test_editing_facts_re_indexes_them(self):
        pass

    def test_the_jobs_new_facts_and_evicted_bullets_are_indexed_and_a_later_fold_adds_only_new_turns(self):
        pass                                                      # no pairing memory: test_a_second_fold_adds_only_the_new_turns

    def test_recall_gets_what_the_long_term_block_leaves(self):
        with Embedder(worded):
            self.long_hits(self.own)
            run(self.say("what about the lantern then"))
        self.assertEqual(self.system().count("Eli: the lantern story"), 3)     # SCENE_RECALL_CHARS

    def test_a_second_fold_adds_only_the_new_turns(self):
        with Embedder(hashed):
            self.play()
            self.seed("Then tell me about the lighthouse keeper.", "Aldous? He drinks.")
            self.play()
        turns = [m["text"] for m in self.rows(self.own)]
        self.assertEqual(len(turns), len(set(turns)))
        self.assertIn("Eli: Then tell me about the lighthouse keeper.", turns)

    def test_clearing_or_cutting_into_the_summary_forgets_its_own_past_but_not_its_lore(self):
        t = self.tenant().chats
        with Embedder(worded):
            for kind in (recall.TURN_KIND, recall.STORY_KIND, recall.LORE_KIND):
                recall.index_add(t, self.own, kind, [{"text": "the raven", "kind": "turn"}])
        service.clear(self.tenant(), self.id)
        self.assertEqual([len(self.rows(self.own, k)) for k in (recall.TURN_KIND, recall.STORY_KIND, recall.LORE_KIND)],
                         [0, 0, 1])

    def test_deleting_the_chat_deletes_its_rows(self):
        with Embedder(worded):
            recall.index_add(self.tenant().chats, self.own, recall.TURN_KIND, [{"text": "the raven", "kind": "turn"}])
        service.delete(self.tenant(), self.id)
        self.assertEqual(self.rows(self.own), [])


# ---- lore found by meaning (companion's test_lore_recall.py) ----
KESTREL = {"content": "The Kestrel is Mira's patched-up dirigible with a cracked gondola."}
TOMAS = {"content": "Tomas runs the harbour tavern."}
PRISON = {"content": "Saltmarsh is the island prison.", "extensions": {"min_stage": "Close"}}
COMPASS = {"content": "Mira keeps her mother's compass."}
KEYED = {"keys": ["lantern"], "content": "KEYED: the Lantern Market."}
ALWAYS = {"constant": True, "content": "ALWAYS: it is autumn."}


def _entries(*raw):
    from campaign.models import LoreEntry
    return [LoreEntry(**r) for r in raw]


def _msgs(*lines):
    return [ChatMessage(role="user" if i % 2 else "char", content=t) for i, t in enumerate(lines)]


class Lore(JobBase):
    def setUp(self):
        super().setUp()
        self.model = RecallModel()
        self.store = self.tenant().chats

    def find(self, entries, msgs, stage=99, extra=""):
        return recall.find_lore(self.store, "o", entries, msgs, stage, extra)

    def test_only_keyless_entries_open_to_this_stage_are_candidates(self):
        e = _entries(KESTREL, KEYED, ALWAYS, PRISON, {"content": " "}, {"content": "off", "enabled": False})
        self.assertEqual(recall.lore_candidates(e, 0), [e[0]])
        self.assertEqual(recall.lore_candidates(e, 3), [e[0], e[3]])

    def test_an_entry_is_found_by_meaning(self):
        e = _entries(KESTREL, TOMAS, COMPASS, {"content": "filler1 filler2."}, {"content": "filler3 nothing."})
        with Embedder(concepts):
            self.assertEqual(self.find(e, _msgs("Well, here we are.", "Can the old airship even get off the ground tonight?")),
                             [e[0].id])
            self.assertEqual(self.find(e, _msgs("Okay, sounds good to me.", "Let's just rest a while.")), [])

    def test_the_newest_messages_each_count_and_extra_is_a_query(self):
        msgs = _msgs("Your sibling owes money.", "Hmm.", "And the airship needs work.")
        msgs[2] = ChatMessage(role="char", content="An older take of it.", swipes=["An older take of it.",
                              "And the airship needs work."], swipe_index=1)
        qs = recall.queries(msgs + [ChatMessage(role="system", content="a system line here")], extra="Bring in the prison")
        self.assertEqual(qs, ["Bring in the prison", "And the airship needs work.", "Your sibling owes money."])

    def test_stage_gating_holds(self):
        e = _entries(PRISON, TOMAS, KESTREL, COMPASS)
        msgs = _msgs("Hello.", "If they catch us we'll rot in that jail on the island.")
        with Embedder(concepts):
            self.assertEqual(self.find(e, msgs, 0), [])
            self.assertEqual(self.find(e, msgs, 3), [e[0].id])

    def test_a_huge_lorebook_stays_within_budget(self):
        e = _entries(*[{"content": (f"Kestrel airship note {i}: " if i % 12 == 0 else f"filler{i} filler{i + 1} note: ")
                        + "word " * 80} for i in range(500)])
        with Embedder(concepts):
            found = self.find(e, _msgs("Hi.", "Tell me about the airship and the Kestrel."))
        by_id = {x.id: x for x in e}
        self.assertTrue(0 < len(found) <= 3)
        self.assertLessEqual(sum(len(by_id[i].content) for i in found), 900)

    def test_vectors_are_cached_per_chat_and_follow_edits(self):
        e = _entries(KESTREL, TOMAS, COMPASS)
        msgs = _msgs("Hi.", "The airship again?")
        with Embedder(concepts) as emb:
            self.find(e, msgs)
            self.assertEqual(emb.n, 3)
            self.find(e, msgs)
            self.assertEqual(emb.n, 3)                              # nothing re-embedded
            e[1].content = "Tomas sold the tavern."
            self.find(e, msgs)
            self.assertEqual(emb.n, 4)                              # only the edited one
            e.pop(2)
            self.find(e, msgs)
        self.assertEqual(len(self.store.recall_rows("o", recall.LORE_KIND)), 2)

    def test_no_model_or_a_failure_finds_nothing(self):
        e = _entries(KESTREL)
        self.assertEqual(self.find(e, _msgs("Hi.", "The airship again?")), [])

        def boom(*a, **k):
            raise RuntimeError("onnx")
        with Embedder(boom):
            self.assertEqual(self.find(e, _msgs("Hi.", "The airship again?")), [])

    def system(self, i=-1):
        return told(self.model.seen[i])

    def test_found_lore_reaches_her_prompt_and_the_narrators_and_is_never_saved(self):
        mira = self.template(name="Mira", lore=[KESTREL, TOMAS, COMPASS, KEYED, ALWAYS])
        self.id = self.chat(template_id=mira["id"], player_id=self.eli["id"])["id"]
        with Embedder(concepts):
            run(self.say("Will the airship hold together?"))
            her = self.system()
            self.assertIn("patched-up dirigible", her)
            self.assertIn("ALWAYS", her)
            for x in ("Tomas", "compass", "KEYED"):
                self.assertNotIn(x, her)
            run(self.narrate("Her brother walks in"))
        self.assertIn("Tomas runs the harbour tavern.", self.everything())
        self.assertFalse(any(e.constant for e in self.tenant().catalog.templates.get(mira["id"]).lore[:3]))
        self.assertEqual(len(self.store.recall_rows(chat_owner(self.id), recall.LORE_KIND)), 3)
        service.delete(self.tenant(), self.id)
        self.assertEqual(self.store.recall_rows(chat_owner(self.id), recall.LORE_KIND), [])

    def test_a_turn_finds_only_lore_open_at_its_stage(self):
        mira = self.template(name="Mira", lore=[PRISON, TOMAS, KESTREL, COMPASS])
        self.id = self.chat(template_id=mira["id"], player_id=self.eli["id"])["id"]
        with Embedder(concepts):
            run(self.say("If they catch us we'll rot in that jail on the island."))
        self.assertNotIn("Saltmarsh", self.everything())

    def test_a_gated_entry_never_takes_an_open_ones_room(self):
        big = {"content": "Saltmarsh prison jail, locked. " + "x" * 850, "extensions": {"min_stage": "Close"}}
        mira = self.template(name="Mira", lore=[big, KESTREL, TOMAS, COMPASS])
        self.id = self.chat(template_id=mira["id"], player_id=self.eli["id"])["id"]
        self.seed_last("The airship filler1 creaks.")
        with Embedder(concepts):
            run(self.say("The jail, the prison, locked up for good."))
        self.assertIn("patched-up dirigible", self.everything())

    def test_the_draft_and_the_suggestions_find_it_too(self):
        mira = self.template(name="Mira", lore=[KESTREL, TOMAS, COMPASS])
        self.id = self.chat(template_id=mira["id"], player_id=self.eli["id"])["id"]
        self.c.patch(f"{self.base}/chats/{self.id}/options", json={"suggest_actions": True})
        seen = []

        async def answer(prompt, params):
            seen.append(prompt)
            return "1. Look around"
        self.model.generate_answer = answer
        with Embedder(concepts):
            run(self.drafted("ask about her brother Tomas"))
            self.assertIn("Tomas runs the harbour tavern.", self.everything())
            self.seed_last("The airship creaks above the gondola.")
            run(service.suggest(self.tenant(), self.model, self.id))
        self.assertIn("patched-up dirigible", seen[-1])

    def everything(self):
        return "\n".join(m["content"] for m in self.model.seen[-1])

    def seed_last(self, text):
        store = self.tenant().chats
        chat = store.load(self.id)
        chat.messages.append(ChatMessage(role="char", content=text))
        store.save(chat, chat.revision)

    async def narrate(self, direction):
        from chat.models import SceneRequest
        return [e async for e in service.narrate(self.tenant(), self.model, self.id, SceneRequest(direction=direction))]

    async def drafted(self, direction):
        from chat.models import SceneRequest
        return [e async for e in service.draft(self.tenant(), self.model, self.id, SceneRequest(direction=direction))]


if __name__ == "__main__":
    unittest.main()
