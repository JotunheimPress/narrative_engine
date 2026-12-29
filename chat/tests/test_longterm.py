"""S-9 of WHIMSY_CHAT_PLAN.md: what the character remembers carries into the next chat. Ported from companion's
tests/test_longterm_consolidation.py, test_fold_merge.py, the long-term parts of test_memory_checks.py and
test_fold_drive.py (without the recall index, S-10), with the job, the sweep and the prompt;
chat/tests/test_on_pg.py runs the API ones again on Postgres."""
from __future__ import annotations

import asyncio
import re
import unittest

from campaign.jobs import MAX_YIELDS
from chat.tests import told
from chat import memory, service
from chat.models import CharacterMemory, Chat, ChatMessage, MemoryFact, PairingMemoryEdit
from chat.tests.test_memory import BUDGET, LONG, JobBase, JobModel, _between, _first_marker

STAND = "Where things stand: Mira and Priya are talking."


def run(coro):
    return asyncio.run(coro)


class Answers:
    """Answers model calls from a queue; records the prompts."""

    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    async def generate_answer(self, prompt, params):
        self.prompts.append(prompt)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def _chat(*lines):
    return Chat(messages=[ChatMessage(role="user" if i % 2 == 0 else "char", content=t) for i, t in enumerate(lines)])


def _fold(model, mem, c, **k):
    return run(memory.fold_into_longterm(model, mem, c, "Mira", "Priya", consolidate=k.pop("consolidate", True), **k))


class Consolidation(unittest.TestCase):
    def test_a_fold_appends_and_never_rewrites_what_is_there(self):
        mem = CharacterMemory(summary="- Priya is a marine biologist.\n- Gus is Priya's tortoise.")
        m = Answers("- Gus is Priya's tortoise.\n- Priya plays cello in a quartet.\n- </assthink>")
        self.assertTrue(_fold(m, mem, _chat("I play cello, second chair.", "Distinguished.")))
        self.assertEqual(mem.summary, "- Priya is a marine biologist.\n- Gus is Priya's tortoise.\n"
                                      "- Priya plays cello in a quartet.")
        self.assertNotIn("marine biologist", m.prompts[0])          # not shown the stored memory

    def test_none_is_a_successful_pass(self):
        mem = CharacterMemory(summary="- Priya is a marine biologist.")
        c = _chat("Nice weather.", "It is.")
        self.assertTrue(_fold(Answers("NONE"), mem, c))
        self.assertEqual((mem.summary, mem.swept_sessions[c.id]), ("- Priya is a marine biologist.", 2))

    def test_an_empty_or_junk_answer_is_a_failed_pass(self):
        mem = CharacterMemory(summary="- Priya is a marine biologist.")
        c = _chat("Nice weather.", "It is.")
        self.assertFalse(_fold(Answers("Here is the updated memory:"), mem, c))
        self.assertNotIn(c.id, mem.swept_sessions)

    def test_the_cap_evicts_the_oldest(self):
        keep, memory.LONGTERM_KEEP_BULLETS = memory.LONGTERM_KEEP_BULLETS, 2
        try:
            mem = CharacterMemory(summary="- one\n- two")
            _fold(Answers("- three"), mem, _chat("x", "y"))
        finally:
            memory.LONGTERM_KEEP_BULLETS = keep
        self.assertEqual(mem.summary, "- two\n- three")

    def test_a_fold_is_idempotent_and_starts_at_its_mark(self):
        mem = CharacterMemory()
        c = _chat("a", "b", "c", "d")
        self.assertTrue(_fold(Answers("- Priya said a."), mem, c, upto=2))
        self.assertFalse(_fold(Answers(), mem, c, upto=2))          # nothing new: no call
        m = Answers("- Priya said c.")
        self.assertTrue(_fold(m, mem, c))
        self.assertIn("Priya: c", m.prompts[0])
        self.assertNotIn("Priya: a", m.prompts[0])
        self.assertEqual(mem.swept_sessions[c.id], 4)

    def test_the_review_only_deletes_what_it_names(self):
        mem = CharacterMemory(summary="- Jonah owns the Kestrel.\n- Jonah plans to sail to Orkney.\n- The Orkney trip is off.")
        m = Answers("2 is the plan and 3 cancels it.\nDELETE: 2")
        self.assertTrue(run(memory.review_longterm(m, mem, "Mira", "Jonah")))
        self.assertEqual(mem.summary, "- Jonah owns the Kestrel.\n- The Orkney trip is off.")
        self.assertIn("3. The Orkney trip is off.", m.prompts[0])

    def test_a_greedy_or_failed_review_is_ignored(self):
        mem = CharacterMemory(summary="- a\n- b\n- c\n- d")
        self.assertFalse(run(memory.review_longterm(Answers("1, 2, 3"), mem, "Mira", "Priya")))
        self.assertFalse(run(memory.review_longterm(Answers(RuntimeError("down")), mem, "Mira", "Priya")))
        one = Answers("DELETE: 1")
        self.assertFalse(run(memory.review_longterm(one, CharacterMemory(summary="- one"), "Mira", "Priya")))
        self.assertEqual(one.prompts, [])                                # one bullet: nothing to review
        self.assertEqual(mem.summary, "- a\n- b\n- c\n- d")

    def test_the_block_drops_oldest_lines_first(self):
        mem = CharacterMemory(summary="\n".join(f"- bullet number {i:02d} about Priya" for i in range(40)))
        block = memory.longterm_block(mem, "Mira", "Priya", budget_chars=600)
        self.assertIn("bullet number 39", block)
        self.assertNotIn("bullet number 00", block)
        self.assertNotIn("…", block)

    def test_the_block_drops_the_oldest_facts_and_an_oversized_one_costs_only_itself(self):
        facts = [MemoryFact(text=f"fact {i}") for i in range(5)] + [MemoryFact(text="x" * 500), MemoryFact(text="newest")]
        block = memory.longterm_block(CharacterMemory(facts=facts), "Mira", "Priya", budget_chars=110)
        self.assertTrue(block.startswith("What Mira remembers about Priya from previous conversations:\n"))
        self.assertIn("- newest", block)
        self.assertNotIn("xxx", block)
        self.assertIn("- fact 4", block)
        self.assertNotIn("- fact 0", block)
        self.assertEqual(memory.longterm_block(CharacterMemory(), "Mira", "Priya"), "")
        self.assertEqual(memory.longterm_block(None, "Mira", "Priya"), "")
        one = memory.longterm_block(CharacterMemory(summary="word " * 400), "Mira", "Priya", budget_chars=300)
        self.assertTrue(one.endswith(" …"))
        self.assertLessEqual(len(one), 300)

    def test_consolidation_off_rewrites_the_whole_memory(self):
        mem = CharacterMemory(summary="- Priya is a marine biologist.")
        m = Answers("- Priya is a marine biologist.\n- Priya plays cello.")
        self.assertTrue(_fold(m, mem, _chat("I play cello.", "Lovely."), consolidate=False))
        self.assertEqual(mem.summary, "- Priya is a marine biologist.\n- Priya plays cello.")
        self.assertIn("Existing memory:\n- Priya is a marine biologist.", m.prompts[0])
        self.assertTrue(m.prompts[0].endswith("Updated memory:"))


class Checks(unittest.TestCase):
    def chat(self, n=30):
        return _chat(*[f"I work nights on the cardiac ward, turn {i}" for i in range(n)])

    def test_long_term_fold_stores_only_the_notes(self):
        mem = CharacterMemory()
        m = Answers("Here is the updated memory:\n\n- Jonah is a cardiac nurse.\n*I'll keep it terse.*\n"
                    "- Terse bullets, one line each. No preamble, no closing sentence, no headings.")
        self.assertTrue(run(memory.fold_into_longterm(m, mem, self.chat(), "Mira", "Jonah")))
        self.assertEqual(mem.summary, "- Jonah is a cardiac nurse.")

    def test_long_term_pass_of_nothing_but_reasoning_stores_nothing(self):
        mem = CharacterMemory(summary="- Jonah has a cat.")
        m = Answers("I need to condense this into a short, terse memory:\n*Mira's memory updates.*")
        self.assertFalse(run(memory.fold_into_longterm(m, mem, self.chat(), "Mira", "Jonah")))
        self.assertEqual((mem.summary, mem.swept_sessions), ("- Jonah has a cat.", {}))

    def test_junk_fact_lines_dont_take_a_real_facts_slot(self):
        m = Answers("No new durable facts.\nI'll list them as requested:\nJonah is allergic to shellfish.\n"
                    "Jonah has a sister named Nadia.")
        facts = run(memory.extract_auto_facts(m, CharacterMemory(), "Jonah: hi", "Mira", "Jonah", max_new=2))
        self.assertEqual(facts, ["Jonah is allergic to shellfish.", "Jonah has a sister named Nadia."])

    def test_facts_already_known_numbering_and_none_are_dropped(self):
        known = CharacterMemory(facts=[MemoryFact(text="Jonah is allergic to shellfish.")])
        m = Answers("1. Jonah is allergic to shellfish.\n2) Jonah has a sister named Nadia.\nNONE\nshort")
        facts = run(memory.extract_auto_facts(m, known, "Jonah: hi", "Mira", "Jonah", max_new=3))
        self.assertEqual(facts, ["Jonah has a sister named Nadia."])
        self.assertIn("Known facts:\n- Jonah is allergic to shellfish.", m.prompts[0])
        self.assertEqual(run(memory.extract_auto_facts(Answers(RuntimeError("x")), known, "J: hi", "Mira", "Jonah")), [])
        self.assertEqual(run(memory.extract_auto_facts(Answers(), known, "  ", "Mira", "Jonah")), [])

    def test_auto_facts_are_capped_and_the_oldest_auto_ones_go_first(self):
        user = [MemoryFact(text=f"Jonah's own fact {i}", origin="user") for i in range(5)]
        auto = [MemoryFact(text=f"Jonah's auto fact {i}", origin="auto") for i in range(memory.LONGTERM_MAX_FACTS - 5)]
        mem = CharacterMemory(facts=user + auto)
        m = Answers("- Jonah is a nurse.", "Jonah keeps bees on the roof.\nJonah rows on Sundays.")
        self.assertTrue(run(memory.fold_into_longterm(m, mem, _chat("hi", "hello"), "Mira", "Jonah",
                                                      extract_facts=True, consolidate=True)))
        texts = [f.text for f in mem.facts]
        self.assertEqual(len(texts), memory.LONGTERM_MAX_FACTS)
        self.assertTrue(all(f"Jonah's own fact {i}" in texts for i in range(5)))
        self.assertNotIn("Jonah's auto fact 0", texts)
        self.assertNotIn("Jonah's auto fact 1", texts)
        self.assertEqual(texts[-2:], ["Jonah keeps bees on the roof.", "Jonah rows on Sundays."])
        self.assertEqual(mem.facts[-1].origin, "auto")


class LongtermModel:
    """A memory bullet per pass, a fact per extraction; fails a piece that contains `fail`."""

    def __init__(self, fail: str = ""):
        self.fail, self.passes, self.extracts = fail, [], []

    async def generate_answer(self, prompt, params):
        if prompt.startswith("Extract durable facts"):
            t = _between(prompt, "Conversation:\n", "\n\nNew durable facts:")
            self.extracts.append((prompt, t))
            return f"Jonah keeps a notebook labelled {_first_marker(t)}."
        t = _between(prompt, "New events:\n", "\n\nUpdated memory:")
        self.passes.append(t)
        if self.fail and self.fail in t:
            raise RuntimeError("backend went away")
        return f"- Jonah mentioned {_first_marker(t)}."


class FoldDrive(unittest.TestCase):
    def setUp(self):
        self._budget, memory.fold_budget = memory.fold_budget, lambda _ctx: BUDGET

    def tearDown(self):
        memory.fold_budget = self._budget

    def fold(self, m, mem, c, **kw):
        return run(memory.fold_into_longterm(m, mem, c, "Mira Vale", "Jonah", extract_facts=True, **kw))

    def test_a_split_first_turn_that_fails_part_way_writes_nothing(self):
        c = _chat(LONG, "bravo", "charlie")
        mem = CharacterMemory()
        m = LongtermModel(fail="word30")
        self.assertFalse(self.fold(m, mem, c))
        self.assertEqual((mem.summary, mem.facts, mem.swept_sessions), ("", [], {}))
        self.assertEqual(m.extracts, [])                 # facts are read once the turn has landed

    def test_a_fold_that_stops_keeps_only_the_turns_it_committed(self):
        c = _chat("alpha", "bravo", LONG, "delta")
        mem = CharacterMemory()
        self.assertTrue(self.fold(LongtermModel(fail="word30"), mem, c))
        self.assertEqual(mem.swept_sessions[c.id], 2)
        self.assertNotIn("word", mem.summary)
        self.assertFalse(any("word" in f.text for f in mem.facts))

    def test_extraction_reads_a_long_turn_in_passes_that_leave_room_for_known_facts(self):
        c = _chat(LONG, "bravo")
        mem = CharacterMemory(facts=[MemoryFact(text="Jonah lives by the sea.", origin="user")])
        keep, memory.EXTRACT_MIN_CHARS = memory.EXTRACT_MIN_CHARS, 40
        try:
            m = LongtermModel()
            self.assertTrue(self.fold(m, mem, c, max_new_facts=20))
        finally:
            memory.EXTRACT_MIN_CHARS = keep
        long_turn = [t for p, t in m.extracts if "word" in t]
        self.assertGreater(len(long_turn), 1)
        for prompt, t in m.extracts[:len(long_turn)]:
            known = prompt.split("Known facts:\n", 1)[1].split("\n\nConversation:", 1)[0] + "\n\n"
            self.assertLessEqual(len(t), BUDGET - len("Known facts:\n" + known))
        self.assertTrue(all(t.startswith("Jonah (continued): ") for t in long_turn[1:]))
        said = [t for _, t in m.extracts]
        self.assertEqual(len(said), len(set(said)))      # each piece read once: after the turn, not per piece

    def test_a_fold_keeps_one_copy_of_a_fact_and_at_most_its_cap(self):
        class Same(LongtermModel):
            async def generate_answer(self, prompt, params):
                if prompt.startswith("Extract durable facts"):
                    self.extracts.append((prompt, ""))
                    return "Jonah keeps a notebook by the bed."
                return await super().generate_answer(prompt, params)
        mem = CharacterMemory()
        keep, memory.EXTRACT_MIN_CHARS = memory.EXTRACT_MIN_CHARS, 40
        try:
            m = Same()
            self.assertTrue(self.fold(m, mem, _chat(LONG, "bravo"), max_new_facts=5))
        finally:
            memory.EXTRACT_MIN_CHARS = keep
        self.assertGreater(len(m.extracts), 1)
        self.assertEqual([f.text for f in mem.facts], ["Jonah keeps a notebook by the bed."])
        mem = CharacterMemory()
        turns = [f"{w} " + " ".join(f"x{i}" for i in range(14)) for w in ("alpha", "bravo", "charlie", "delta")]  # a pass each
        self.assertTrue(self.fold(LongtermModel(), mem, _chat(*turns), max_new_facts=2))
        self.assertEqual(len(mem.facts), 2)              # the cap is per fold, not per turn


# ---- the fold's merge (companion's _store_fold) ----
class Merge(unittest.TestCase):
    def test_only_what_the_fold_changed_lands(self):
        tea, cat = MemoryFact(text="Eli likes tea", origin="auto"), MemoryFact(text="Eli has a cat", origin="auto")
        before = CharacterMemory(facts=[tea, cat], summary="- old history", reviewed_summary="r0")
        after = before.model_copy(deep=True)
        after.facts = [cat, MemoryFact(text="Eli plays bass", origin="auto")]       # evicts tea, adds one
        after.summary, after.swept_sessions = "- old history\n- new evening", {"c1": 3}
        fresh = before.model_copy(deep=True)
        fresh.facts = [tea, cat.model_copy(update={"text": "Eli has two cats"}), MemoryFact(text="Eli is allergic")]
        fresh.swept_sessions = {"c1": 5, "c2": 1}
        memory.merge_fold(fresh, before, after)
        self.assertEqual([f.text for f in fresh.facts], ["Eli has two cats", "Eli is allergic", "Eli plays bass"])
        self.assertEqual((fresh.summary, fresh.swept_sessions, fresh.reviewed_summary),
                         ("- old history\n- new evening", {"c1": 5, "c2": 1}, "r0"))
        edited = before.model_copy(deep=True)
        edited.summary = "- corrected by hand"
        after.reviewed_summary = "r1"
        memory.merge_fold(edited, before, after)
        self.assertEqual((edited.summary, edited.reviewed_summary), ("- corrected by hand", "r1"))


# ---- the job, the sweep and the prompt ----
class PairModel(JobModel):
    """JobModel, answering the long-term pass, the fact extraction and the review too."""

    def __init__(self):
        super().__init__()
        self.summary = "- Eli said hello.\nWhere things stand: Mira and Eli are talking."
        self.bullets, self.facts, self.review = "- Eli is a sailor.", "NONE", "DELETE: NONE"
        self.longterm_prompts, self.during = [], None
        self.seen = []

    async def chat_generate_stream(self, messages, params):
        self.seen.append(messages)
        async for t in super().chat_generate_stream(messages, params):
            yield t

    async def generate_answer(self, prompt, params):
        if prompt.startswith(("List what this conversation tells", "You maintain")):
            self.longterm_prompts.append(prompt)
            if self.during is not None:
                await self.during()
            return self.bullets
        if prompt.startswith("Extract durable facts"):
            return self.facts
        if "numbered memory of" in prompt:
            self.longterm_prompts.append(prompt)
            return self.review
        return await super().generate_answer(prompt, params)


class Pairing(JobBase):
    def setUp(self):
        super().setUp()
        self.model = PairModel()

    def mem(self):
        return self.tenant().chats.pairing(self.mira["id"], self.eli["id"]).memory

    def sweep(self, status=200):
        r = self.c.post(f"{self.base}/chats/{self.id}/sweep")
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_the_job_folds_what_the_summary_took_out_of_the_prompt(self):
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"], lambda p: setattr(
            p.memory, "summary", "- Eli plans to sail.\n- The trip is off.") or True)

        async def go():
            await self.say()
            await self.settle()
        run(go())
        mem = self.mem()
        self.assertEqual((mem.summary, mem.swept_sessions),
                         ("- Eli plans to sail.\n- The trip is off.\n- Eli is a sailor.", {self.id: 6}))
        self.assertEqual(len(self.model.longterm_prompts), 1)            # no review after a turn: the sweep's
        self.assertEqual((mem.character_id, mem.persona_id), (self.mira["id"], self.eli["id"]))
        self.assertIn("Eli: a", self.model.longterm_prompts[0])
        self.assertNotIn("Hello.", self.model.longterm_prompts[0])      # still verbatim: not folded yet

    def test_the_next_chat_remembers(self):
        async def go():
            await self.say()
            await self.settle()
        run(go())
        self.id = self.chat(template_id=self.mira["id"], player_id=self.eli["id"])["id"]
        run(self.say("Do you remember me?"))
        self.assertIn("What Mira remembers about Eli from previous conversations:\nEarlier history:\n- Eli is a sailor.",
                      self.last_system())

    def last_system(self):
        return told(self.model.seen[-1])

    def test_a_scenario_chat_neither_folds_nor_remembers(self):
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"],
                               lambda p: setattr(p.memory, "summary", "- Eli is a sailor.") or True)
        sc = self.scenario(trust=10)
        self.id = self.chat(template_id=self.mira["id"], player_id=self.eli["id"], scenario_id=sc["id"])["id"]
        self.seed("a", "b", "c", "d", "e")

        async def go():
            await self.say()
            await self.settle()
        run(go())
        self.assertNotIn("remembers about Eli", self.last_system())
        self.assertEqual(self.model.longterm_prompts, [])
        self.assertTrue(self.saved().memory.summary)                     # its own summary still rolls
        self.assertEqual(self.sweep()["reason"], "scenario chat")

    def test_the_sweep_folds_the_whole_chat_and_reviews_once_per_memory_state(self):
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"], lambda p: setattr(
            p.memory, "summary", "- Eli plans to sail to Orkney.\n- The Orkney trip is off.") or True)
        self.model.review = "DELETE: 1"
        r = self.sweep()
        self.assertEqual((r["swept"], r["reviewed"]), (True, True))
        mem = self.mem()
        self.assertEqual(mem.summary, "- The Orkney trip is off.\n- Eli is a sailor.")
        self.assertEqual((mem.swept_sessions[self.id], mem.reviewed_summary), (len(self.saved().messages), mem.summary))
        calls = len(self.model.longterm_prompts)
        r = self.sweep()                                                 # idle again, nothing new
        self.assertEqual((r["swept"], r["reviewed"], len(self.model.longterm_prompts)), (False, False, calls))

    def test_a_review_alone_is_stored(self):
        n = len(self.saved().messages)
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"], lambda p: setattr(
            p.memory, "summary", "- Eli plans to sail.\n- The trip is off.") or p.memory.swept_sessions.update(
            {self.id: n}) or True)
        r = self.sweep()
        self.assertEqual((r["swept"], r["reviewed"]), (False, False))   # DELETE: NONE, nothing to fold
        self.assertEqual(self.mem().reviewed_summary, "- Eli plans to sail.\n- The trip is off.")

    def test_consolidation_off_rewrites_and_never_reviews(self):
        self.c.patch(f"{self.base}/chat-settings", json={"longterm_consolidate": False})
        r = self.sweep()
        self.assertEqual((r["swept"], r["reviewed"]), (True, False))
        self.assertTrue(all(p.startswith("You maintain") for p in self.model.longterm_prompts))

    def test_auto_facts_follow_the_settings(self):
        self.model.facts = "Eli keeps bees on the roof.\nEli rows on Sundays.\nEli fears deep water."
        self.c.patch(f"{self.base}/chat-settings", json={"auto_facts_max_new": 2})
        self.sweep()
        self.assertEqual([(f.text, f.origin) for f in self.mem().facts],
                         [("Eli keeps bees on the roof.", "auto"), ("Eli rows on Sundays.", "auto")])
        self.c.patch(f"{self.base}/chat-settings", json={"auto_facts_enabled": False})
        self.model.facts = "Eli sings in a choir."
        self.seed("more", "talk")
        self.sweep()
        self.assertEqual(len(self.mem().facts), 2)

    def test_an_unknown_chat_is_404(self):
        self.assertEqual(self.c.post(f"{self.base}/chats/nope/sweep").status_code, 404)

    def test_a_fold_keeps_an_edit_made_while_it_ran(self):
        old = MemoryFact(text="Eli likes tea", origin="auto")
        cat = MemoryFact(text="Eli has a cat", origin="auto")
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"], lambda p: setattr(
            p.memory, "facts", [old, cat]) or setattr(p.memory, "summary", "- old history") or True)
        self.model.facts = "Eli plays bass guitar."

        async def edit():                       # the editor saves while the model works
            self.model.during = None
            service.set_pairing_memory(self.tenant(), self.mira["id"], self.eli["id"], PairingMemoryEdit(
                facts=[{"id": cat.id, "text": "Eli has two cats"}, {"text": "Eli is allergic to shellfish"},
                       {"id": old.id, "text": "Eli likes tea"}], summary="- old history"))
        self.model.during = edit
        r = self.sweep()
        self.assertTrue(r["swept"])
        mem = self.mem()
        texts = [f.text for f in mem.facts]
        for t in ("Eli has two cats", "Eli is allergic to shellfish", "Eli plays bass guitar.", "Eli likes tea"):
            self.assertIn(t, texts)
        self.assertEqual(mem.summary, "- old history\n- Eli is a sailor.")   # not edited: the fold's wins
        self.assertEqual(mem.swept_sessions[self.id], len(self.saved().messages))

    def test_an_edited_history_beats_the_folds(self):
        async def edit():
            self.model.during = None
            service.set_pairing_memory(self.tenant(), self.mira["id"], self.eli["id"],
                                       PairingMemoryEdit(summary="- corrected by hand"))
        self.model.during = edit
        self.sweep()
        self.assertEqual(self.mem().summary, "- corrected by hand")

    def test_a_turn_stops_the_sweep_and_it_stores_nothing(self):
        async def go():
            gate, started = asyncio.Event(), asyncio.Event()

            async def wait():
                started.set()
                await gate.wait()
            self.model.during = wait
            sweep = asyncio.ensure_future(service.sweep(self.tenant(), self.model, self.id, 8192, self.jobs))
            await asyncio.wait_for(started.wait(), 5)
            key = self.jobs.running[self.key()].key
            await self.jobs.step_aside()                                  # a reply is about to generate
            gate.set()
            out = await sweep
            self.assertEqual(self.model.aborted, [key])
            return out
        r = run(go())
        self.assertEqual((r["swept"], r["reason"]), (False, "yielded to a turn"))
        mem = self.mem()
        self.assertEqual((mem.summary, mem.swept_sessions), ("", {}))
        self.assertNotIn(self.key(), self.jobs.running)
        self.assertEqual(self.jobs.yields[self.key()], 1)

    def test_the_sweep_waits_for_the_chats_memory_job(self):
        async def go():
            lock = self.jobs.locks.setdefault(self.key(), asyncio.Lock())
            await lock.acquire()                                         # a memory job is running
            sweep = asyncio.ensure_future(service.sweep(self.tenant(), self.model, self.id, 8192, self.jobs))
            await asyncio.sleep(0.05)
            self.assertEqual(self.model.longterm_prompts, [])
            lock.release()
            await sweep
            self.assertTrue(self.model.longterm_prompts)
        run(go())

    def test_two_chats_of_one_pairing_fold_one_at_a_time(self):
        other = self.chat(template_id=self.mira["id"], player_id=self.eli["id"])["id"]

        async def go():
            lock = memory.pair_lock(self.tenant(), self.mira["id"], self.eli["id"])
            await lock.acquire()                                         # the other chat's fold is running
            sweep = asyncio.ensure_future(service.sweep(self.tenant(), self.model, self.id, 8192, self.jobs))
            await asyncio.sleep(0.05)
            self.assertEqual(self.model.longterm_prompts, [])
            lock.release()
            await sweep
        run(go())
        self.assertIsNot(memory.pair_lock(self.tenant(), self.mira["id"], self.eli["id"]),
                         memory.pair_lock(self.tenant(), self.mira["id"], other))

    def test_a_failed_sweep_says_so(self):
        orig = memory.fold_pairing

        async def failing(*a, **k):
            raise RuntimeError("store down")
        memory.fold_pairing = failing
        try:
            r = self.sweep()
        finally:
            memory.fold_pairing = orig
        self.assertEqual((r["ok"], r["swept"]), (False, False))


if __name__ == "__main__":
    unittest.main()
