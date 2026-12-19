"""S-8 of WHIMSY_CHAT_PLAN.md: a chat keeps a rolling summary, and the memory editor can't overwrite a newer one.
Ported from companion's tests/test_summary_stand_line.py, the chat-summary parts of test_fold_drive.py and
test_memory_checks.py, the memory-step parts of test_chat_stream.py, test_memory_yields.py (the job's side)
and test_memory_modal.py (through the routes); chat/tests/test_on_pg.py runs the job and editor ones again
on Postgres."""
from __future__ import annotations

import asyncio
import re
import unittest

from muninn.episodic import Moment

from campaign.jobs import MAX_YIELDS, YieldingModel
from chat import memory, service
from chat.models import Chat, ChatMessage, ChatTurn, MemoryFact, SceneRequest
from chat.tests.test_api import reads, with_reads
from chat.tests.test_turn import TurnBase

STAND = "Where things stand: Mira and Eli are talking."


def run(coro):
    return asyncio.run(coro)


def _chat(*texts, roles=("user", "char")):
    return Chat(messages=[ChatMessage(role=roles[i % 2], content=t) for i, t in enumerate(texts)])


# ---- the summary (companion's services/memory.summarize) ----
class FoldModel:
    """Answers the summary pass with `fold` (text, cut); the stand-line repair with `stand`."""

    def __init__(self, fold, stand="Where things stand: Mira and Eli are on the sofa."):
        self.fold, self.stand, self.calls = fold, stand, []

    async def generate_answer_full(self, prompt, params):
        self.calls.append("fold")
        return self.fold

    async def generate_answer(self, prompt, params):
        self.calls.append("stand")
        return self.stand


def _summarize(model, n=30, summary=""):
    c = _chat(*[f"turn {i}" for i in range(n)])
    c.memory.summary = summary
    run(memory.summarize(model, c, "Mira", "Eli"))
    return c.memory


class StandLine(unittest.TestCase):
    def test_cut_off_summary_loses_the_half_line_and_gets_its_stand_line_back(self):
        m = FoldModel(("- Eli came home late.\n- They ate curry.\nWhere things stand: Eli and Mi", True))
        mem = _summarize(m)
        self.assertEqual(mem.summary, "- Eli came home late.\n- They ate curry.\n"
                                      "Where things stand: Mira and Eli are on the sofa.")
        self.assertEqual((m.calls, mem.last_summarized_index), (["fold", "stand"], 30 - memory.KEEP_RECENT))

    def test_complete_summary_needs_no_repair_and_keeps_one_stand_line_last(self):
        m = FoldModel(("Where things stand: at the door.\n- Eli came home.\nWhere things stand: Eli is asleep.", False))
        self.assertEqual(_summarize(m).summary, "- Eli came home.\nWhere things stand: Eli is asleep.")
        self.assertEqual(m.calls, ["fold"])

    def test_failed_repair_still_stores_the_notes(self):
        m = FoldModel(("- Eli came home.\n- They ate curry and talked about the Ork", True), stand="")
        self.assertEqual(_summarize(m).summary, "- Eli came home.")

    def test_a_fold_adds_notes_for_the_new_turns_and_keeps_the_old_ones(self):
        m = FoldModel(("- They ate curry.\nWhere things stand: on the sofa.", False))
        mem = _summarize(m, summary="- Eli came home late.\nWhere things stand: at the door.")
        self.assertEqual(mem.summary, "- Eli came home late.\n- They ate curry.\nWhere things stand: on the sofa.")

    def test_a_pass_that_reads_as_story_changes_nothing(self):
        m = FoldModel(("Mira: Welcome home!\nEli: Thanks, love.\nMira: Curry?", False))
        mem = _summarize(m, summary="- Eli came home late.\nWhere things stand: at the door.")
        self.assertEqual(mem.summary, "- Eli came home late.\nWhere things stand: at the door.")
        self.assertEqual(mem.last_summarized_index, 0)                       # the turns stay verbatim

    def test_rolling_summary_drops_meta_lines(self):
        m = FoldModel(("Here's my updated memory:\n- Eli came home late.\nWhere things stand: Eli is asleep.", False))
        self.assertEqual(_summarize(m).summary, "- Eli came home late.\nWhere things stand: Eli is asleep.")

    def test_below_the_threshold_nothing_is_asked(self):
        m = FoldModel(("- x.\n" + STAND, False))
        self.assertEqual(_summarize(m, n=memory.SUMMARIZE_AFTER - 1).summary, "")
        self.assertEqual(m.calls, [])

    def test_keep_recent_is_capped_below_the_threshold(self):
        c = _chat(*[f"turn {i}" for i in range(6)])
        run(memory.summarize(FoldModel(("- Eli spoke.\n" + STAND, False)), c, "Mira", "Eli", summarize_after=6,
                             keep_recent=50))
        self.assertEqual(c.memory.last_summarized_index, 1)                 # keep_recent became 5

    def test_the_narrator_is_folded_and_a_note_only_the_player_sees_is_not(self):
        prompts = []

        class Spy(FoldModel):
            async def generate_answer_full(self, prompt, params):
                prompts.append(prompt)
                return await super().generate_answer_full(prompt, params)
        c = _chat("hello", "hi", "x", "y")
        c.messages[1:1] = [ChatMessage(role="system", content="SECRET NOTE"), ChatMessage(role="narrator", content="Rain falls.")]
        run(memory.summarize(Spy(("- Eli spoke.\n" + STAND, False)), c, "Mira", "Eli", summarize_after=6, keep_recent=2))
        self.assertIn("Narrator: Rain falls.", prompts[-1])
        self.assertIn("Eli: hello", prompts[-1])
        self.assertNotIn("SECRET NOTE", prompts[-1])
        self.assertEqual(c.memory.last_summarized_index, 4)


BUDGET = 120
LONG = " ".join(f"word{i}" for i in range(60))       # ~400 characters: four pieces at BUDGET


def _between(prompt: str, head: str, tail: str) -> str:
    return prompt.split(head, 1)[1].split(tail, 1)[0]


def _first_marker(text: str) -> str:
    return " and ".join(re.findall(r"\b(alpha|bravo|charlie|delta|echo|word\d+)\b", text)) or "nothing"


class SummaryModel:
    """Notes for each pass naming its marker words; refuses a piece that contains `refuse`."""

    def __init__(self, refuse: str = ""):
        self.refuse, self.transcripts = refuse, []

    async def generate_answer_full(self, prompt, params):
        t = _between(prompt, "New events:\n", "\n\nNotes for the new events:")
        self.transcripts.append(t)
        if self.refuse and self.refuse in t:
            return "", False
        return f"- Jonah mentioned {_first_marker(t)}.\nWhere things stand: Jonah is talking.", False

    async def generate_answer(self, prompt, params):
        return "Where things stand: Jonah is talking."


class FoldDrive(unittest.TestCase):
    def setUp(self):
        self._budget, memory.fold_budget = memory.fold_budget, lambda _ctx: BUDGET

    def tearDown(self):
        memory.fold_budget = self._budget

    def summarize(self, model, c):
        run(memory.summarize(model, c, "Mira Vale", "Jonah", summarize_after=4, keep_recent=1))

    def test_a_refused_mid_turn_piece_leaves_none_of_the_turn_in_the_summary(self):
        c = _chat("alpha", "bravo", LONG, "delta", "echo")
        m = SummaryModel(refuse="word30")               # the long turn's third piece
        self.summarize(m, c)
        self.assertIn("alpha", c.memory.summary)
        self.assertIn("bravo", c.memory.summary)
        self.assertNotIn("word", c.memory.summary)      # its first pieces landed, and were dropped
        self.assertEqual(c.memory.last_summarized_index, 2)
        self.assertTrue(any("word0" in t for t in m.transcripts))

    def test_a_split_turn_folds_whole_and_its_later_pieces_name_the_speaker(self):
        c = _chat("alpha", LONG, "charlie", "delta", "echo")
        m = SummaryModel()
        self.summarize(m, c)
        self.assertEqual(c.memory.last_summarized_index, 4)
        pieces = [t for t in m.transcripts if "word" in t]
        self.assertGreater(len(pieces), 2)
        self.assertTrue(pieces[0].startswith("Mira Vale: "))
        self.assertTrue(all(p.startswith("Mira Vale (continued): ") for p in pieces[1:]))
        self.assertTrue(all(len(t) <= BUDGET for t in m.transcripts))


# ---- the job after a turn (companion's main._memory_job) ----
class JobModel:
    """A turn's model: replies with `tokens`, answers the summary pass with `summary` once `gate` (if set) is
    released, and records the genkey of each summary call and every abort."""

    def __init__(self):
        self.tokens, self.summary = ["Hello."], "- Eli said hello.\n" + STAND
        self.gate = self.started = None
        self.keys, self.aborted, self.guard_prompts, self.guard_answer = [], [], [], ""
        with_reads(self)

    async def chat_generate_stream(self, messages, params):
        for t in self.tokens:
            yield t

    async def generate_answer_full(self, prompt, params):
        self.keys.append(params.get("genkey"))
        if self.gate is not None:
            self.started.set()
            await self.gate.wait()
        return self.summary, False

    async def generate_answer(self, prompt, params):
        r = reads(self, prompt)
        if r is not None:
            return r
        self.guard_prompts.append(prompt)
        return self.guard_answer

    async def abort(self, key):
        self.aborted.append(key)


class JobBase(TurnBase):
    def setUp(self):
        super().setUp()
        self.c.patch(f"{self.base}/chat-settings", json={"summarize_after": 6, "keep_recent": 2})
        self.seed("a", "b", "c")                         # 6 messages; a turn makes 8: a fold of 6
        self.model = JobModel()

    def hold(self):
        """Hold the next summary call until `self.model.gate` is set; call inside the loop."""
        self.model.gate, self.model.started = asyncio.Event(), asyncio.Event()

    async def say(self, text="hi", **kw):
        return await self.say_on(self.tenant(), text, **kw)

    async def say_on(self, t, text="hi", **kw):
        return [e async for e in service.turn(t, self.model, self.id, ChatTurn(text=text, **kw), 8192, jobs=self.jobs)]

    async def started(self):
        """The job's summary call has begun (fails the test, rather than hanging it, when no job runs)."""
        await asyncio.wait_for(self.model.started.wait(), 5)

    async def settle(self):
        while self.jobs.tasks:
            await asyncio.gather(*list(self.jobs.tasks))
            await asyncio.sleep(0)

    def key(self):
        return memory.job_key(self.tenant(), self.id)


class Job(JobBase):
    def test_done_arrives_before_the_memory_step_and_the_summary_lands_after(self):
        async def go():
            self.hold()
            evs = await self.say()
            self.assertIn("message_id", evs[-1])
            saved = self.saved()
            self.assertEqual((saved.messages[-1].content, saved.memory.summary), ("Hello.", ""))
            await self.started()
            self.model.gate.set()
            await self.settle()
        run(go())
        mem = self.saved().memory
        self.assertEqual((mem.summary, mem.last_summarized_index), ("- Eli said hello.\n" + STAND, 6))
        self.assertTrue(self.model.keys[0].startswith("mem-"))       # the job's calls carry its genkey

    def test_a_reply_stops_the_running_job_and_the_next_one_stores(self):
        async def go():
            self.hold()
            await self.say("first")
            await self.started()                          # the job waits on the model
            key = self.jobs.running[self.key()].key
            self.model.gate.set()                                    # (the cancelled call returns late)
            self.model.gate = None
            await self.say("second")                                 # starts before the job stores
            self.assertEqual(self.model.aborted, [key])
            await self.settle()
        run(go())
        s = self.saved()
        self.assertEqual([m.content for m in s.messages if m.role == "user"][-2:], ["first", "second"])
        self.assertEqual((s.memory.summary, s.memory.last_summarized_index), ("- Eli said hello.\n" + STAND, 8))
        self.assertEqual(len(self.model.keys), 2)
        self.assertIsNone(self.jobs.yields.get(self.key()))         # reset by the job that finished

    def test_a_job_that_yielded_enough_is_left_to_finish(self):
        async def go():
            self.hold()
            await self.say()
            await self.started()
            self.jobs.yields[self.key()] = MAX_YIELDS
            await self.jobs.step_aside()
            self.assertEqual(self.model.aborted, [])
            self.assertFalse(self.jobs.running[self.key()].cancelled)
            self.model.gate.set()
            await self.settle()
        run(go())
        self.assertTrue(self.saved().memory.summary)

    def test_editing_a_folded_turn_meanwhile_drops_the_stale_summary(self):
        async def go():
            self.hold()
            await self.say()
            await self.started()
            service.edit_message(self.tenant(), self.id, self.saved().messages[1].id, "changed")
            self.model.gate.set()
            await self.settle()
        run(go())
        s = self.saved()
        self.assertEqual((s.messages[1].content, s.memory.summary, s.memory.last_summarized_index), ("changed", "", 0))

    def test_a_summary_edited_meanwhile_wins(self):
        async def go():
            self.hold()
            await self.say()
            await self.started()
            self.c.put(f"{self.base}/chats/{self.id}/memory", json={"summary": "Edited by hand."})
            self.model.gate.set()
            await self.settle()
        run(go())
        self.assertEqual(self.saved().memory.summary, "Edited by hand.")

    def test_a_turn_added_meanwhile_doesnt_stop_it(self):
        async def go():
            self.hold()
            await self.say()
            await self.started()
            self.seed("late")                                        # a save after what it folded
            self.model.gate.set()
            await self.settle()
        run(go())
        s = self.saved()
        self.assertEqual((s.memory.last_summarized_index, s.messages[-1].content), (6, "late"))

    def test_a_chat_deleted_meanwhile_stores_nothing_and_fails_quietly(self):
        import contextlib
        import io
        out = io.StringIO()

        async def go():
            self.hold()
            await self.say()
            await self.started()
            service.delete(self.tenant(), self.id)
            self.model.gate.set()
            with contextlib.redirect_stdout(out):
                await self.settle()
        run(go())
        self.assertIsNone(self.tenant().chats.load(self.id))
        self.assertNotIn("failed", out.getvalue())

    def test_a_turn_saved_while_the_job_writes_makes_it_read_again(self):
        from campaign.ports import RevisionClash
        t = self.tenant()
        orig, clashes = t.chats.save, []

        def flaky(chat, expected):
            if not clashes:                          # someone saved between its read and its write
                clashes.append(1)
                raise RevisionClash("moved on")
            return orig(chat, expected)

        async def go():
            self.hold()
            await self.say_on(t)
            await self.started()
            t.chats.save = flaky
            self.model.gate.set()
            await self.settle()
        run(go())
        self.assertEqual(clashes, [1])
        self.assertEqual(self.saved().memory.last_summarized_index, 6)

    def test_best_effort_code_cant_swallow_the_yield(self):
        carried_on = []

        async def work(k):
            k.cancelled = True                       # a reply arrived
            try:
                await k.generate_answer("summarize", {})
            except Exception:                        # what the memory steps do
                pass
            carried_on.append("fold")                # the next step must not run
        self.jobs.yields["k"] = 1
        run(self.jobs.run("k", self.model, work))
        self.assertEqual((carried_on, self.jobs.yields["k"]), ([], 1))

    def test_a_cancelled_job_does_not_start_its_next_call(self):
        k = YieldingModel(self.model, "mem-test")
        k.cancelled = True
        from campaign.jobs import Yielded
        with self.assertRaises(Yielded):
            run(k.generate_answer_full("p", {}))
        self.assertEqual(self.model.keys, [])

    def test_a_narration_starts_the_job_and_write_for_me_makes_it_step_aside(self):
        async def go():
            self.hold()
            evs = [e async for e in service.narrate(self.tenant(), self.model, self.id, SceneRequest(), jobs=self.jobs,
                                                    context_tokens=8192)]
            self.assertIn("message_id", evs[-1])
            await self.started()
            key = self.jobs.running[self.key()].key
            [e async for e in service.draft(self.tenant(), self.model, self.id, SceneRequest(), jobs=self.jobs)]
            self.assertEqual(self.model.aborted, [key])
            self.model.gate.set()
            await self.settle()
        run(go())

    def test_one_chats_job_doesnt_hold_up_anothers(self):
        other = self.chat(template_id=self.mira["id"], player_id=self.eli["id"])["id"]
        tenant = self.tenant()
        self.assertNotEqual(memory.job_key(tenant, other), self.key())
        self.assertIsNot(self.jobs.locks.setdefault(memory.job_key(tenant, other), asyncio.Lock()),
                         self.jobs.locks.setdefault(self.key(), asyncio.Lock()))

    def test_the_settings_choose_when_and_how_much(self):
        self.c.patch(f"{self.base}/chat-settings", json={"summarize_after": 20})

        async def go():
            await self.say()
            await self.settle()
        rev = self.saved().revision
        run(go())
        self.assertEqual((self.model.keys, self.saved().memory.summary), ([], ""))
        self.assertEqual(self.saved().revision, rev + 1)            # the turn's save only: nothing to store


# ---- the memory editor (companion #75, test_memory_modal.py) ----
class Editor(TurnBase):
    def setUp(self):
        super().setUp()
        t = self.tenant()
        service.change(t, self.id, lambda c: setattr(c.memory, "pinned", ["Lives on the Meridian"])
                       or setattr(c.memory, "summary", "They met."))

        def fn(p):
            p.memory.facts = [MemoryFact(text="Has a sister, Nadia", origin="auto"), MemoryFact(text="Likes rain", origin="user")]
            p.memory.moments = [Moment(shown="smiled")]
            p.memory.summary = "Old history."
            return True
        service.change_pairing(t, self.mira["id"], self.eli["id"], fn)
        self.mem_url = f"{self.base}/chats/{self.id}/memory"
        self.long_url = f"{self.base}/pairings/{self.mira['id']}/{self.eli['id']}/memory"

    def open(self):
        return self.c.get(self.mem_url).json(), self.c.get(f"{self.base}/pairings/{self.mira['id']}/{self.eli['id']}").json()["memory"]

    @staticmethod
    def long_form(long, **change):
        out = {"facts": [{"id": f["id"], "text": f["text"]} for f in long["facts"]],
               "summary": long["summary"], "moments": [m["id"] for m in long["moments"]]}
        out.update(change)
        return out

    def stored(self):
        t = self.tenant()
        return t.chats.load(self.id).memory, t.chats.pairing(self.mira["id"], self.eli["id"]).memory

    def test_facts_moments_and_pins_added_while_open_survive_a_save(self):
        d, long = self.open()

        def fold(p):                                    # a fold lands meanwhile
            p.memory.facts.append(MemoryFact(text="Fears deep water", origin="auto"))
            p.memory.moments.append(Moment(shown="laughed"))
            return True
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"], fold)
        service.change(self.tenant(), self.id, lambda c: c.memory.pinned.append("Owes Mira a favour"))

        facts = long["facts"]
        form = self.long_form(long, facts=[{"id": facts[0]["id"], "text": "Has a sister, Nadia Petrova"},
                                           {"id": "", "text": "Plays the cello"}])      # edit, remove, add
        r = self.c.put(self.long_url, json={**form, "base": self.long_form(long)})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.c.put(self.mem_url, json={"pinned": ["Lives on the Meridian", "Hates mornings"], "summary": d["summary"],
                                           "base": {"pinned": d["pinned"], "summary": d["summary"]}})
        self.assertEqual(r.status_code, 200, r.text)

        sess, mem = self.stored()
        self.assertEqual([(f.text, f.origin) for f in mem.facts],
                         [("Has a sister, Nadia Petrova", "auto"), ("Fears deep water", "auto"), ("Plays the cello", "user")])
        self.assertEqual([x.shown for x in mem.moments], ["smiled", "laughed"])
        self.assertEqual(sess.pinned, ["Lives on the Meridian", "Owes Mira a favour", "Hates mornings"])

    def test_a_removed_moment_goes_and_an_untouched_summary_keeps_the_newer_one(self):
        d, long = self.open()

        def job(c):
            c.memory.summary, c.memory.last_summarized_index = "They met, then argued.", 1
        service.change(self.tenant(), self.id, job)
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"],
                               lambda p: setattr(p.memory, "summary", "New history.") or True)
        self.c.put(self.mem_url, json={"pinned": d["pinned"], "summary": d["summary"],
                                       "base": {"pinned": d["pinned"], "summary": d["summary"]}})
        self.c.put(self.long_url, json={**self.long_form(long, moments=[]), "base": self.long_form(long)})
        sess, mem = self.stored()
        self.assertEqual((sess.summary, sess.last_summarized_index), ("They met, then argued.", 1))
        self.assertEqual((mem.summary, mem.moments), ("New history.", []))

    def test_an_edited_summary_over_a_newer_one_saves_nothing_until_saved_again(self):
        for which in ("session", "long"):
            with self.subTest(which=which):
                d, long = self.open()
                if which == "session":
                    service.change(self.tenant(), self.id, lambda c: setattr(c.memory, "summary", "Written by the memory job."))
                    url, body = self.mem_url, {"pinned": [], "summary": "My story.",
                                               "base": {"pinned": d["pinned"], "summary": d["summary"]}}
                else:
                    service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"],
                                           lambda p: setattr(p.memory, "summary", "Written by a fold.") or True)
                    url, body = self.long_url, {**self.long_form(long, summary="My history.", facts=[]),
                                                "base": self.long_form(long)}
                before = self.stored()
                r = self.c.put(url, json=body)
                self.assertEqual(r.status_code, 409, r.text)
                problem = r.json()
                self.assertEqual(problem["type"], "urn:narrative-engine:problem:summary-moved")
                self.assertIn("Save again", problem["detail"])
                self.assertEqual(self.stored(), before)                  # nothing written

                # The editor takes the stored summary as its new base; Save again wins.
                d2, long2 = self.open()
                body["base"]["summary"] = d2["summary"] if which == "session" else long2["summary"]
                self.assertEqual(self.c.put(url, json=body).status_code, 200)
                sess, mem = self.stored()
                if which == "session":
                    self.assertEqual((sess.summary, sess.pinned), ("My story.", []))
                else:
                    self.assertEqual((mem.summary, mem.facts), ("My history.", []))

    def test_without_a_base_a_save_still_replaces(self):
        self.c.put(self.long_url, json={"facts": ["Only this"], "summary": "x"})
        self.c.put(self.mem_url, json={"pinned": ["  Only pin  ", " "]})
        sess, mem = self.stored()
        self.assertEqual(([f.text for f in mem.facts], mem.summary, mem.moments[0].shown), (["Only this"], "x", "smiled"))
        self.assertEqual((sess.pinned, sess.summary), (["Only pin"], "They met."))
        self.c.put(self.long_url, json={"facts": [{"id": mem.facts[0].id, "text": "Only this, edited"}]})
        self.assertEqual([(f.text, f.origin) for f in self.stored()[1].facts], [("Only this, edited", "user")])
        auto = MemoryFact(text="Has a cat", origin="auto")
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"],
                               lambda p: setattr(p.memory, "facts", [auto]) or True)
        self.c.put(self.long_url, json={"facts": [{"id": auto.id, "text": "Has two cats"}]})
        self.assertEqual([(f.text, f.origin, f.id) for f in self.stored()[1].facts], [("Has two cats", "auto", auto.id)])
        self.c.put(self.long_url, json={"moments": []})
        self.assertEqual(self.stored()[1].moments, [])

    def test_facts_are_clamped_and_capped_newest_first(self):
        long = [{"text": "x" * 500}] + [{"text": f"fact {i}"} for i in range(memory.LONGTERM_MAX_FACTS + 5)]
        r = self.c.put(self.long_url, json={"facts": long})
        self.assertEqual(r.status_code, 200, r.text)
        facts = self.stored()[1].facts
        self.assertEqual(len(facts), memory.LONGTERM_MAX_FACTS)
        self.assertEqual(facts[-1].text, f"fact {memory.LONGTERM_MAX_FACTS + 4}")
        self.c.put(self.long_url, json={"facts": ["y" * 500]})
        self.assertEqual(len(self.stored()[1].facts[0].text), memory.LONGTERM_FACT_MAX_CHARS)

    def test_a_fact_evicted_while_open_stays_gone_unless_edited(self):
        _, long = self.open()
        ids = [f["id"] for f in long["facts"]]
        service.change_pairing(self.tenant(), self.mira["id"], self.eli["id"],
                               lambda p: setattr(p.memory, "facts", []) or True)
        form = self.long_form(long, facts=[{"id": ids[0], "text": "Has a sister, Nadia"},     # untouched
                                           {"id": ids[1], "text": "Loves rain"}])             # edited
        self.c.put(self.long_url, json={**form, "base": self.long_form(long)})
        self.assertEqual([(f.text, f.origin) for f in self.stored()[1].facts], [("Loves rain", "user")])

    def test_the_chat_memory_reads_back_and_unknown_ids_are_404(self):
        got = self.c.get(self.mem_url).json()
        self.assertEqual((got["pinned"], got["summary"], got["last_summarized_index"]), (["Lives on the Meridian"], "They met.", 0))
        self.assertEqual(self.c.get(f"{self.base}/chats/nope/memory").status_code, 404)
        self.assertEqual(self.c.put(f"{self.base}/chats/nope/memory", json={}).status_code, 404)
        self.assertEqual(self.c.put(f"{self.base}/pairings/nope/{self.eli['id']}/memory", json={}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
