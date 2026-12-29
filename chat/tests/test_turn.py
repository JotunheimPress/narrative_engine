"""S-4 of WHIMSY_CHAT_PLAN.md: a chat turn streams, and Another take and Continue work. Ported from companion's
tests/test_chat_stream.py, test_memory_yields.py (the turn's side: it makes a running job step aside) and the
guard parts of test_batch2.py; chat/tests/test_on_pg.py runs them again on Postgres."""
from __future__ import annotations

import asyncio
import unittest

from campaign import api
from campaign.jobs import YieldingModel
from campaign.tests.test_api import events
from chat.tests import told
from chat import prompt, service
from chat.models import ChatMessage, ChatTurn
from chat.tests.test_api import ChatApiBase, reads, with_reads

REPLY = "*Mira smiles.* \"There you are.\" Eli reads the letter and nods slowly. \"Good.\""


class Gate:
    def __init__(self):
        self.started, self.release = asyncio.Event(), asyncio.Event()


class HeldModel:
    """Tokens that wait until the test has changed the chat; guard answers from `guard_answer`."""

    def __init__(self, gate=None, tokens=("Late reply.",), delay=0.0):
        self.gate, self.tokens, self.delay = gate, tokens, delay
        self.guard_prompts, self.guard_answer = [], "1 NO"
        with_reads(self)

    async def chat_generate_stream(self, messages, params):
        if self.gate:
            self.gate.started.set()
            await self.gate.release.wait()
        await asyncio.sleep(self.delay)
        for t in self.tokens:
            yield t

    async def generate_answer(self, prompt, params):
        read = reads(self, prompt)
        if read is not None:
            return read
        self.guard_prompts.append(prompt)
        return self.guard_answer


class TurnBase(ChatApiBase):
    def setUp(self):
        super().setUp()
        self.mira, self.eli = self.template(), self.player()
        self.model.tokens = ["Hello", " there", "."]
        c = self.chat(template_id=self.mira["id"], player_id=self.eli["id"])
        self.id = c["id"]
        self.seed("m1", "m2")

    def seed(self, *lines):
        """Messages after the greeting, alternating user, char."""
        store = self.tenant().chats
        chat = store.load(self.id)
        chat.messages += [ChatMessage(role="user" if i % 2 == 0 else "char", content=x) for i, x in enumerate(lines)]
        store.save(chat, chat.revision)

    def turn(self, status=200, **body):
        r = self.c.post(f"{self.base}/chats/{self.id}/turn", json=body)
        self.assertEqual(r.status_code, status, r.text)
        return events(r.text) if status == 200 else r.json()

    def opt(self, **kw):
        self.c.patch(f"{self.base}/chats/{self.id}/options", json=kw)

    def saved(self):
        return self.stored(self.id)

    def tail(self, i=-1):
        """The trailing note of the i-th prompt."""
        return self.model.prompts[i][0][-1]["content"]


class Turn(TurnBase):
    def test_a_turn_streams_then_saves_the_message_and_the_reply(self):
        evs = self.turn(text="hi")
        self.assertEqual([e for e, _ in evs], ["text", "text", "text", "done"])
        self.assertEqual("".join(d["delta"] for e, d in evs if e == "text"), "Hello there.")
        done = evs[-1][1]
        chat = self.saved()
        self.assertEqual([(m.role, m.content) for m in chat.messages][-2:], [("user", "hi"), ("char", "Hello there.")])
        self.assertEqual((done["message_id"], done["revision"], done["mood"]), (chat.messages[-1].id, chat.revision, "neutral"))
        self.assertIn("stage", done["relationship"])
        self.assertEqual(chat.messages[-1].swipes, ["Hello there."])
        self.assertEqual(self.before, [1])                               # the app's other jobs stepped aside
        self.assertNotIn("tidied", done)

    def test_the_prompt_answers_the_message_and_stops_at_the_players_turn(self):
        self.turn(text="Tea?")
        messages, params = self.model.prompts[0]
        self.assertEqual(messages[-2], {"role": "user", "content": "Tea?"})
        self.assertTrue(self.tail().endswith(prompt.focus_note("Tea?", "Mira", "Eli", sized=prompt.CHAT_WORDS)))
        self.assertEqual(params["stop"], ["\nEli:", "\nEli —"])
        self.assertEqual((params["max_tokens"], params["dry_multiplier"], params["rep_pen"]), (220, 0.8, 1.0))
        self.assertTrue({"Eli", "Mira"} <= set(params["dry_sequence_breakers"]))

    def test_an_empty_message_is_refused_and_an_unknown_chat_is_404(self):
        self.turn(400, text="   ")
        self.assertEqual(self.c.post(f"{self.base}/chats/nope/turn", json={"text": "hi"}).status_code, 404)
        self.assertEqual(self.model.prompts, [])
        self.assertEqual(len(self.saved().messages), 3)

    def test_a_failed_model_saves_nothing(self):
        self.model.fail = RuntimeError("backend down")
        evs = self.turn(text="hi")
        self.assertEqual(evs, [("error", {"error": "backend down"})])
        self.assertEqual([m.content for m in self.saved().messages], ["You're late, Eli.", "m1", "m2"])
        self.model.fail, self.model.tokens = None, ["  "]
        self.assertEqual(self.turn(text="hi")[-1][0], "error")             # nothing written: nothing saved
        self.assertEqual(len(self.saved().messages), 3)

    def test_a_scenario_chat_reads_its_scenarios_lore(self):
        sc = self.post("/scenarios", {"name": "Heist", "lore": [{"keys": ["dock"], "content": "SCEN: the dock is watched."}]},
                       201).json()
        self.id = self.chat(template_id=self.mira["id"], player_id=self.eli["id"], scenario_id=sc["id"])["id"]
        self.turn(text="Meet me at the dock.")
        self.assertIn("SCEN: the dock is watched.", told(self.model.prompts[0][0]))


class Notes(TurnBase):
    """companion tests/test_batch3.py #18: a (( note )) steers the reply and is never saved."""

    def test_a_note_steers_the_reply_and_is_never_saved(self):
        evs = self.turn(text="Let's go.\n(( she hesitates first ))")
        self.assertIn("For Mira's next reply: she hesitates first", self.tail())
        self.assertEqual(evs[-1][1]["note"], "she hesitates first")
        self.assertEqual(self.saved().messages[-2].content, "Let's go.")
        self.assertNotIn("hesitates", str(self.saved().model_dump()))

    def test_a_note_joins_the_direction(self):
        self.turn(text="Hi.\n((smile))", direction="keep it short")
        self.assertIn("For Mira's next reply: keep it short smile", self.tail())

    def test_a_message_that_is_only_a_note_is_a_continue(self):
        self.turn(text="(( a storm rolls in ))")
        chat = self.saved()
        self.assertEqual([m.role for m in chat.messages], ["char", "user", "char", "char"])
        self.assertIn("Eli has not spoken yet", self.tail())

    def test_a_message_without_a_note_is_unchanged(self):
        evs = self.turn(text="Brackets (( inside )) stay.")
        self.assertEqual(self.saved().messages[-2].content, "Brackets (( inside )) stay.")
        self.assertNotIn("note", evs[-1][1])
        self.assertNotIn("[Direction", self.tail())


class TakesAndContinue(TurnBase):
    def test_another_take_quotes_the_take_it_replaces_and_keeps_it_as_a_swipe(self):
        self.model.takes = [["*Mira laughs and pours the tea.*"], ["*Mira nods.*"]]
        self.turn(text="Tea?")
        self.turn(regenerate=True)
        first, retake = self.tail(0), self.tail(1)
        self.assertNotIn("another take", first)
        self.assertIn("another take", retake)
        self.assertIn("Mira laughs and pours the tea.", retake)
        self.assertTrue(retake.endswith(prompt.focus_note("Tea?", "Mira", "Eli", sized=prompt.CHAT_WORDS)))
        self.assertNotIn("Mira laughs", str(self.model.prompts[1][0][:-1]))   # the old take left the history
        last = self.saved().messages[-1]
        self.assertEqual((last.content, last.swipes, last.swipe_index),
                         ("*Mira nods.*", ["*Mira laughs and pours the tea.*", "*Mira nods.*"], 1))
        self.assertEqual(len(self.saved().messages), 5)

    def test_another_take_with_a_direction_is_a_rewrite(self):
        self.turn(regenerate=True, direction="angrier")
        self.assertIn("For Mira's rewritten reply: angrier", self.tail())
        self.assertEqual(self.saved().messages[-1].swipes, ["m2", "Hello there."])

    def test_continue_adds_no_message_and_carries_the_scene_on(self):
        self.turn(continue_turn=True)
        chat = self.saved()
        self.assertEqual([m.content for m in chat.messages], ["You're late, Eli.", "m1", "m2", "Hello there."])
        self.assertIn("Eli has not spoken yet — Mira carries the scene on", self.tail())

    def test_after_a_narration_she_reacts_to_it(self):
        store = self.tenant().chats
        chat = store.load(self.id)
        chat.messages.append(ChatMessage(role="narrator", content="The door bangs open."))
        store.save(chat, chat.revision)
        self.turn(continue_turn=True)
        self.assertIn("Something just happened in the scene", self.tail())


class CleanReply(TurnBase):
    """D-31: a chat reply gets a campaign turn's clean-up and its one retry."""
    LONG = "The lantern swings once over the black water and nobody on the pier says a word about it."

    def kept(self):
        return self.saved().messages[-1].content

    def names(self, evs):
        return [e for e, _ in evs if e != "text"]

    def test_a_turn_the_model_writes_for_the_player_is_cut(self):
        self.model.tokens = ["Mira: *Mira nods.*", "\n### Instruction:\nI smile back."]
        done = self.turn(text="hi")[-1][1]
        self.assertEqual((self.kept(), done["content"]), ("*Mira nods.*", "*Mira nods.*"))
        self.assertNotIn("tidied", done)                       # nothing written for the player was judged

    def test_only_a_reply_near_its_cap_is_ended_at_a_sentence(self):
        self.model.tokens = ["See you~ "]
        self.turn(text="hi")
        self.assertEqual(self.kept(), "See you~")
        self.opt(reply_length="short")
        self.model.tokens = ["She talks on and on about the sea. " * 12 + "And then the"]
        self.turn(text="go on")
        self.assertTrue(self.kept().endswith("about the sea."))
        self.model.tokens = ["The gulls wheel over the harbour wall again. " * 11 + '"Our family has a history of attracting...']
        self.turn(text="and then?")
        self.assertTrue(self.kept().endswith('a history of attracting..."'))

    def test_an_empty_reply_is_written_once_more(self):
        self.model.takes = [[" "], ["Here."]]
        self.assertEqual(self.names(self.turn(text="hi")), ["retry", "done"])
        self.assertEqual(self.kept(), "Here.")
        self.model.takes = [[" "], [" "], ["never asked"]]
        self.assertEqual(self.names(self.turn(text="again")), ["retry", "error"])
        self.assertEqual(self.kept(), "Here.")

    def test_a_replayed_reply_is_written_once_more_and_told_why(self):
        self.seed("Look.", self.LONG)
        self.model.takes = [[self.LONG], ["She lowers the lantern."]]
        self.assertEqual(self.names(self.turn(text="And now?")), ["retry", "done"])
        self.assertEqual(self.kept(), "She lowers the lantern.")
        self.assertIn("Your last reply repeated an earlier turn", self.tail())
        self.assertEqual(self.model.prompts[-1][0][:-1], self.model.prompts[-2][0][:-1])   # the prompt before is reused

    def test_a_second_copy_is_kept_not_looped(self):
        self.seed("Look.", self.LONG)
        self.model.takes = [[self.LONG], [self.LONG], ["never asked"]]
        self.assertEqual(self.names(self.turn(text="And now?")), ["retry", "done"])
        self.assertEqual(self.kept(), self.LONG)

    def test_a_worn_line_is_cut_without_a_retry(self):
        self.seed("Look.", self.LONG)
        new = " ".join(f"Then she names boat number {i}, its owner, and what {i} crates of salt cost him." for i in range(9))
        self.model.tokens = [self.LONG + " " + new]
        evs = self.turn(text="And now?")
        self.assertEqual(self.names(evs), ["done"])
        self.assertEqual((self.kept(), evs[-1][1]["content"]), (new, new))

    def test_quoting_the_message_being_answered_is_not_copying(self):
        self.model.tokens = [f'"{self.LONG}" she repeats.']
        self.assertEqual(self.names(self.turn(text=self.LONG)), ["done"])


class Guard(TurnBase):
    """companion tests/test_batch2.py #13: Guard my character."""

    def setUp(self):
        super().setUp()
        self.model.tokens = [REPLY]

    def test_guard_off_makes_no_call(self):
        done = self.turn(text="Hi.")[-1][1]
        self.assertEqual(self.model.guard_prompts, [])
        self.assertNotIn("tidied", done)
        self.assertEqual(self.saved().messages[-1].content, REPLY)

    def test_guard_removes_the_players_sentence_and_says_so(self):
        self.opt(guard_user=True)
        self.model.guard_answer = "3 YES"
        done = self.turn(text="Hi.")[-1][1]
        saved = self.saved().messages[-1]
        self.assertNotIn("Eli reads", saved.content)
        self.assertEqual(saved.swipes, [saved.content])
        self.assertEqual((done["tidied"], done["content"]), (True, saved.content))
        self.assertIn("[3] Eli reads the letter and nods slowly.", self.model.guard_prompts[0])
        self.assertIn("the writer plays Mira", self.model.guard_prompts[0])

    def test_guard_sees_the_message_the_reply_answers(self):
        self.opt(guard_user=True)
        self.model.guard_answer = "3 NO"
        self.turn(text="Hi.")
        self.assertIn("already decided:\n\nHi.\n\n", self.model.guard_prompts[0])
        self.turn(regenerate=True)
        self.assertIn("already decided:\n\nHi.\n\n", self.model.guard_prompts[1])    # Another take answers it too
        self.turn(continue_turn=True)
        self.assertNotIn("already decided", self.model.guard_prompts[2])           # Continue answers nothing

    def test_guard_keeps_the_reply_when_it_finds_nothing_or_would_empty_it(self):
        self.opt(guard_user=True)
        for answer in ("3 NO", "garbled"):
            with self.subTest(answer=answer):
                self.model.guard_answer = answer
                done = self.turn(text="Hi.")[-1][1]
                self.assertEqual(self.saved().messages[-1].content, REPLY)
                self.assertNotIn("tidied", done)
        self.model.tokens, self.model.guard_answer = ["Eli nods."], "1 YES"
        self.turn(text="Hi.")
        self.assertEqual(self.saved().messages[-1].content, "Eli nods.")      # nothing left: kept whole


class Yields(TurnBase):
    """companion tests/test_memory_yields.py, the turn's side: a turn makes a running memory job step aside."""

    def test_a_turn_cancels_the_running_memory_job_unless_it_yielded_enough(self):
        k = YieldingModel(self.model, "chat-mem-test")
        self.jobs.running["chat:x"] = k
        self.turn(text="hi")
        self.assertTrue(k.cancelled)
        self.assertEqual(self.jobs.yields["chat:x"], 1)
        tired = YieldingModel(self.model, "chat-mem-2")
        self.jobs.running["chat:y"], self.jobs.yields["chat:y"] = tired, 2
        self.turn(text="again")
        self.assertFalse(tired.cancelled)


class WhileStreaming(TurnBase):
    """companion tests/test_chat_stream.py: what happens to the chat while a reply streams survives the
    turn's save (#76, #85), and a client that leaves cancels the turn unsaved."""

    def play(self, model, change, **req):
        t = self.tenant()

        async def go():
            r, note = service.prepare(t, self.id, ChatTurn(**req))
            task = asyncio.create_task(self.collect(service.turn(t, model, self.id, r, 8192, note=note)))
            await model.gate.started.wait()
            change(t)
            model.gate.release.set()
            return await task
        return asyncio.run(go())

    @staticmethod
    async def collect(gen):
        return [x async for x in gen]

    def edit(self, t, i, text):
        chat = t.chats.load(self.id)
        service.edit_message(t, self.id, chat.messages[i].id, text)

    def survives(self, change, want):
        out = self.play(HeldModel(Gate()), change, text="hi")
        self.assertIn("message_id", out[-1])
        got = [(m.role, m.content) for m in self.saved().messages]
        self.assertEqual(got, want + [("user", "hi"), ("char", "Late reply.")])

    def test_an_edit_made_while_a_reply_streams_survives(self):
        self.survives(lambda t: self.edit(t, 1, "edited"),
                      [("char", "You're late, Eli."), ("user", "edited"), ("char", "m2")])

    def test_a_delete_made_while_a_reply_streams_survives(self):
        self.survives(lambda t: service.delete_message(t, self.id, t.chats.load(self.id).messages[2].id),
                      [("char", "You're late, Eli."), ("user", "m1")])

    def test_a_truncate_made_while_a_reply_streams_survives(self):
        self.survives(lambda t: service.truncate(t, self.id, t.chats.load(self.id).messages[0].id),
                      [("char", "You're late, Eli.")])

    def test_a_reroll_replaces_its_reply_and_keeps_an_edit_made_meanwhile(self):
        self.play(HeldModel(Gate()), lambda t: self.edit(t, 1, "edited"), regenerate=True)
        chat = self.saved()
        self.assertEqual([m.content for m in chat.messages], ["You're late, Eli.", "edited", "Late reply."])
        self.assertEqual(chat.messages[-1].swipes, ["m2", "Late reply."])

    def test_memory_and_options_changed_while_a_reply_streams_are_kept(self):
        def change(t):
            def fn(c):
                c.memory.pinned, c.memory.summary, c.memory.last_summarized_index = ["Afraid of deep water"], "Edited.", 1
            service.change(t, self.id, fn)
            service.set_options(t, self.id, service.ChatOptionsPatch(style="story", suggest_actions=True))
        self.play(HeldModel(Gate()), change, text="hi")
        chat = self.saved()
        self.assertEqual((chat.memory.pinned, chat.memory.summary, chat.memory.last_summarized_index),
                         (["Afraid of deep water"], "Edited.", 1))
        self.assertEqual((chat.options.style, chat.options.suggest_actions), ("story", True))
        self.assertEqual(chat.messages[-1].content, "Late reply.")

    def test_guard_ticked_while_a_reply_streams_counts(self):
        model = HeldModel(Gate(), tokens=(REPLY,))
        model.guard_answer = "3 YES"
        out = self.play(model, lambda t: service.set_options(t, self.id, service.ChatOptionsPatch(guard_user=True)),
                        text="Hi.")
        self.assertTrue(out[-1]["tidied"])
        self.assertNotIn("Eli reads", self.saved().messages[-1].content)

    def test_a_chat_deleted_while_a_reply_streams_is_not_made_again(self):
        out = self.play(HeldModel(Gate()), lambda t: service.delete(t, self.id), text="hi")
        self.assertIn("error", out[-1])
        self.assertIsNone(self.tenant().chats.load(self.id))

    def test_a_chat_deleted_while_the_guard_judges_is_not_made_again(self):
        t, model = self.tenant(), HeldModel(tokens=(REPLY,))
        service.set_options(t, self.id, service.ChatOptionsPatch(guard_user=True))

        async def judge(prompt, params):
            service.delete(t, self.id)
            return "3 YES"
        model.generate_answer = judge

        async def go():
            r, _ = service.prepare(t, self.id, ChatTurn(text="Hi."))
            return await self.collect(service.turn(t, model, self.id, r, 8192))
        self.assertIn("error", asyncio.run(go())[-1])
        self.assertIsNone(t.chats.load(self.id))

    def test_silence_before_the_first_token_sends_keepalives(self):
        t = self.tenant()

        async def go():
            r, _ = service.prepare(t, self.id, ChatTurn(text="hi"))
            gen = service.turn(t, HeldModel(delay=0.1), self.id, r, 8192)
            return [x async for x in api.turn_stream(gen, keepalive=0.02)]
        out = asyncio.run(go())
        first = next(i for i, x in enumerate(out) if x.startswith("event: text"))
        self.assertTrue(any(x.startswith(": keep-alive") for x in out[:first]))
        self.assertTrue(out[-1].startswith("event: done"))

    def test_a_client_leaving_mid_stream_saves_nothing(self):
        t = self.tenant()

        async def go():
            r, _ = service.prepare(t, self.id, ChatTurn(text="hi"))
            body = api.turn_stream(service.turn(t, HeldModel(delay=0.3), self.id, r, 8192), keepalive=0.02)
            async for chunk in body:
                if chunk.startswith(": keep-alive"):
                    break                              # leave before the reply exists
            await body.aclose()
            await asyncio.sleep(0.4)
        asyncio.run(go())
        self.assertEqual([m.content for m in self.saved().messages], ["You're late, Eli.", "m1", "m2"])


if __name__ == "__main__":
    unittest.main()
