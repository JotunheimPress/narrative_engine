"""S-7 of WHIMSY_CHAT_PLAN.md: the emotion, intimacy and guard reads ask Fortuna first, the model when it can't
answer. Ported from companion's tests/test_emotion_fortuna.py, test_intimacy_fortuna.py and
test_guard_fortuna.py; then a chat turn with Fortuna answering, and with it stopped. An httpx.MockTransport
stands in for Fortuna and a fake for the model: no backend is touched."""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import httpx

from campaign import guard as campaign_guard
from campaign.models import PlayerCharacter, PlayerControl
from chat import emotion, fortuna, guard
from chat import relationship as R
from chat.tests.test_relationship import RelBase


def run(coro):
    return asyncio.run(coro)


class FakeModel:
    def __init__(self, answer="joy"):
        self.answer, self.prompts = answer, []

    async def generate_answer(self, prompt, params):
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def server(choice="anger", confidence=0.8, touch=0.9, tier="2", p_true=0.6, status=200, seen=None):
    """A MockTransport answering /v1/systemone: `choice` for an emotion question, `touch` and `tier` for the
    intimacy read, `p_true` (a number, or {qid: p}) for each guard question."""
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if seen is not None:
            seen.append((request, body))
        if status != 200:
            return httpx.Response(status, json={"error": "nope"})
        answers = {}
        for qid in body["questions"]:
            if qid == "q":
                answers[qid] = {"type": "choice", "choice": choice, "confidence": confidence,
                                "probabilities": {choice: confidence}}
            elif qid == "touch":
                answers[qid] = {"type": "noul", "noul": touch}
            elif qid == "tier":
                answers[qid] = {"type": "choice", "choice": tier, "confidence": 0.8}
            else:
                p = p_true[qid] if isinstance(p_true, dict) else p_true
                answers[qid] = {"type": "noul", "noul": p, "confidence": max(p, 1 - p)}
        return httpx.Response(200, json={"answers": answers})
    return httpx.MockTransport(handle)


class FortunaCase(unittest.TestCase):
    """Each test installs its own Fortuna client and engine settings; both are put back after."""
    ENGINES = ("EMOTION_ENGINE", "INTIMACY_ENGINE", "GUARD_ENGINE", "PANTHEON_DATA_DIR")

    def setUp(self):
        self._client = fortuna._client
        self._env = {k: os.environ.get(k) for k in self.ENGINES}
        for k in self.ENGINES:
            os.environ.pop(k, None)

    def tearDown(self):
        fortuna._client = self._client
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def use(self, transport, **kw):
        fortuna._client = fortuna.FortunaClient("http://fortuna:8009", transport=transport, **kw)
        return fortuna._client

    def diagnostics(self, name):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.environ["PANTHEON_DATA_DIR"] = tmp.name
        return Path(tmp.name) / "diagnostics" / f"{name}-compare.jsonl"


class Emotion(FortunaCase):
    def test_fortuna_label_is_used_and_the_model_is_not_asked(self):
        seen = []
        self.use(server("anger", seen=seen))
        model = FakeModel("joy")
        self.assertEqual(run(emotion.classify(model, "How dare you!")), "anger")
        self.assertEqual(model.prompts, [])
        request, body = seen[0]
        self.assertEqual(request.url.path, "/v1/systemone")
        q = body["questions"]["q"]
        self.assertEqual((q["type"], q["criteria"], body["state"]), ("choice", emotion.FULL_EMOTIONS, "How dare you!"))

    def test_a_failing_fortuna_falls_back_and_backs_off(self):
        seen = []
        client = self.use(server(status=503, seen=seen))
        model = FakeModel("joy")
        self.assertEqual(run(emotion.classify(model, "Hello again!")), "joy")
        self.assertFalse(client.available())
        self.assertEqual(run(emotion.classify(model, "And again!")), "joy")
        self.assertEqual((len(seen), len(model.prompts)), (1, 2))   # the second didn't wait on Fortuna

    def test_unreachable_fortuna_falls_back(self):
        def refuse(request):
            raise httpx.ConnectError("connection refused")
        self.use(httpx.MockTransport(refuse))
        self.assertEqual(run(emotion.classify(FakeModel("sadness"), "I miss her.")), "sadness")

    def test_a_choice_that_was_not_offered_is_not_used(self):
        self.use(server("happy"))                       # a core label, not one of the 28
        self.assertEqual(run(emotion.classify(FakeModel("joy"), "Yay!")), "joy")

    def test_answers_must_match_the_questions(self):
        self.use(httpx.MockTransport(lambda r: httpx.Response(200, json={"answers": {}})))
        self.assertEqual(run(emotion.classify(FakeModel("fear"), "Something's out there.")), "fear")

    def test_api_key_is_sent_as_a_bearer_header(self):
        seen = []
        self.use(server("joy", seen=seen), api_key="s3cret")
        run(emotion.classify(FakeModel(), "Wonderful!"))
        self.assertEqual(seen[0][0].headers["Authorization"], "Bearer s3cret")

    def test_kobold_engine_never_asks_fortuna(self):
        os.environ["EMOTION_ENGINE"] = "kobold"
        seen = []
        self.use(server("anger", seen=seen))
        self.assertEqual(run(emotion.classify(FakeModel("joy"), "Fine.")), "joy")
        self.assertEqual(seen, [])

    def test_unset_fortuna_url_means_the_model(self):
        fortuna._client = fortuna.FortunaClient("")
        model = FakeModel("relief")
        self.assertEqual(run(emotion.classify(model, "Phew.")), "relief")
        self.assertEqual(len(model.prompts), 1)

    def test_the_tests_run_with_fortuna_off(self):
        # chat/tests/__init__.py: no test may look up Fortuna's default address on the network.
        self.assertEqual(os.environ.get("FORTUNA_URL"), "")
        fortuna._client = None
        self.assertFalse(fortuna.client().enabled)

    def test_empty_reply_asks_nobody(self):
        seen = []
        self.use(server(seen=seen))
        model = FakeModel()
        self.assertEqual(run(emotion.classify(model, "   ")), "neutral")
        self.assertEqual((seen, model.prompts), ([], []))

    def test_compare_uses_fortuna_and_logs_both(self):
        os.environ["EMOTION_ENGINE"] = "compare"
        log = self.diagnostics("emotion")
        self.use(server("anger", confidence=0.71))
        model = FakeModel("annoyance")
        self.assertEqual(run(emotion.classify(model, "Get out of my shop.")), "anger")
        self.assertEqual(len(model.prompts), 1)
        row = json.loads(log.read_text())
        self.assertEqual((row["fortuna"], row["kobold"], row["fortuna_confidence"], row["agree"]),
                         ("anger", "annoyance", 0.71, False))
        self.assertEqual((row["reply"], row["fortuna_error"]), ("Get out of my shop.", None))

    def test_compare_falls_back_and_logs_the_error(self):
        os.environ["EMOTION_ENGINE"] = "compare"
        log = self.diagnostics("emotion")
        self.use(server(status=500))
        self.assertEqual(run(emotion.classify(FakeModel("grief"), "She's gone.")), "grief")
        row = json.loads(log.read_text())
        self.assertTrue(row["fortuna"] is None and "500" in row["fortuna_error"] and row["kobold"] == "grief")

    def test_unknown_engine_reads_as_fortuna(self):
        os.environ["EMOTION_ENGINE"] = "magic"
        self.assertEqual(emotion.engine(), "fortuna")

    def test_the_values_are_companions(self):
        self.assertEqual((fortuna.TIMEOUT_S, fortuna.BACKOFF_S, R.TOUCH_MIN_P, guard.MIN_P, guard.BATCH),
                         (12.0, 60.0, 0.5, 0.3, 32))


INTIMATE = "She pulls him close and kisses him, slow at first, then deeper."


class Intimacy(FortunaCase):
    def test_fortuna_names_the_tier_and_the_model_is_not_asked(self):
        seen = []
        self.use(server(touch=0.95, tier="2", seen=seen))
        model = FakeModel("6")
        self.assertEqual(run(R.classify_activity(model, INTIMATE)), 2)
        self.assertEqual(model.prompts, [])
        q = seen[0][1]["questions"]
        self.assertEqual((q["touch"]["type"], q["tier"]["type"]), ("noul", "choice"))
        self.assertEqual(list(q["tier"]["criteria"]), [str(i) for i in range(1, 8)])     # rung 0 is the gate's

    def test_no_touch_is_tier_zero_whatever_rung_it_picked(self):
        self.use(server(touch=0.05, tier="3"))
        self.assertEqual(run(R.classify_activity(FakeModel("3"), "She pours the tea.")), 0)
        self.use(server(touch=R.TOUCH_MIN_P, tier="3"))
        self.assertEqual(run(R.classify_activity(FakeModel("0"), "She takes his hand.")), 3)

    def test_a_failing_fortuna_falls_back_and_backs_off(self):
        seen = []
        client = self.use(server(status=503, seen=seen))
        model = FakeModel("3")
        self.assertEqual(run(R.classify_activity(model, INTIMATE)), 3)
        self.assertFalse(client.available())
        self.assertEqual(run(R.classify_activity(model, INTIMATE)), 3)
        self.assertEqual((len(seen), len(model.prompts)), (1, 2))

    def test_a_malformed_answer_falls_back(self):
        for answers in ({"touch": {"noul": 0.9}},                              # a question missing
                        {"touch": {"noul": 0.9}, "tier": {"choice": "9"}},     # a rung that isn't one
                        {"touch": {"noul": "?"}, "tier": {"choice": "2"}}):
            with self.subTest(answers=answers):
                self.use(httpx.MockTransport(lambda r, a=answers: httpx.Response(200, json={"answers": a})))
                self.assertEqual(run(R.classify_activity(FakeModel("4"), INTIMATE)), 4)

    def test_kobold_engine_never_asks_fortuna(self):
        os.environ["INTIMACY_ENGINE"] = "kobold"
        seen = []
        self.use(server(seen=seen))
        self.assertEqual(run(R.classify_activity(FakeModel("5"), INTIMATE)), 5)
        self.assertEqual(seen, [])

    def test_empty_reply_asks_nobody(self):
        seen = []
        self.use(server(seen=seen))
        model = FakeModel()
        self.assertEqual(run(R.classify_activity(model, "  ")), 0)
        self.assertEqual((seen, model.prompts), ([], []))

    def test_compare_uses_fortuna_and_logs_no_reply_text(self):
        os.environ["INTIMACY_ENGINE"] = "compare"
        log = self.diagnostics("intimacy")
        self.use(server(touch=0.97, tier="2"))
        self.assertEqual(run(R.classify_activity(FakeModel("3"), INTIMATE)), 2)
        text = log.read_text()
        row = json.loads(text)
        self.assertEqual((row["fortuna"], row["kobold"], row["agree"], row["touch_p"], row["tier"]), (2, 3, False, 0.97, 2))
        self.assertNotIn("kisses", text)
        self.assertNotIn("reply", row)


HER = "Hermione"
BRIAN = PlayerCharacter(name="Brian")
REPLY = ('*Hermione slides the book over.* "Read this," she says. Brian reads it and '
         'nods slowly.\n\nShe waits, tapping the table.')        # sentence 3 is Brian's
ACTION = "*I pick up the book and read it.*"


class Guard(FortunaCase):
    def test_fortuna_judges_and_the_model_is_not_asked(self):
        seen = []
        self.use(server(p_true=0.6, seen=seen))
        model = FakeModel("3 YES")
        self.assertEqual(run(guard.judge(model, REPLY, HER, BRIAN, [3])), {3})
        self.assertEqual(model.prompts, [])
        body = seen[0][1]
        self.assertIn("[3] Brian reads it and nods slowly.", body["state"])
        self.assertEqual(list(body["questions"]), ["s3"])
        q = body["questions"]["s3"]
        self.assertTrue(q["type"] == "noul" and "sentence [3]" in q["instructions"])
        self.assertIn("nodding", q["criteria"]["true"])
        self.assertIn("watched", q["criteria"]["false"])

    def test_the_threshold_keeps_low_probabilities(self):
        self.use(server(p_true={"s1": guard.MIN_P - 0.01, "s3": guard.MIN_P}))
        self.assertEqual(run(guard.judge(FakeModel(), REPLY, HER, BRIAN, [1, 3])), {3})

    def test_all_candidates_go_in_one_request_up_to_the_batch(self):
        seen = []
        self.use(server(p_true=0.1, seen=seen))
        text = " ".join(f"Brian steps {i}." for i in range(40))
        self.assertEqual(run(guard.judge(FakeModel(), text, HER, BRIAN, list(range(1, 41)))), set())
        self.assertEqual([len(b["questions"]) for _, b in seen], [guard.BATCH, 40 - guard.BATCH])

    def test_allowed_control_is_never_a_yes_in_the_question(self):
        seen = []
        self.use(server(p_true=0.1, seen=seen))
        p = PlayerCharacter(name="Brian", control=PlayerControl(actions=True))
        run(guard.judge(FakeModel(), REPLY, HER, p, [3]))
        crit = seen[0][1]["questions"]["s3"]["criteria"]
        self.assertIn("small actions", crit["false"])
        self.assertNotIn("nodding", crit["true"])
        self.assertEqual(crit["true"], "In sentence [3], Brian says, thinks or feels or decides something in it.")

    def test_a_failing_fortuna_falls_back_to_the_model_and_backs_off(self):
        seen = []
        client = self.use(server(status=503, seen=seen))
        model = FakeModel("3 YES")
        self.assertEqual(run(guard.judge(model, REPLY, HER, BRIAN, [3])), {3})
        self.assertFalse(client.available())
        self.assertEqual(len(model.prompts), 1)
        self.assertEqual(run(guard.judge(model, REPLY, HER, BRIAN, [3])), {3})
        self.assertEqual(len(seen), 1)                                   # skipped while backing off

    def test_a_malformed_answer_falls_back(self):
        self.use(httpx.MockTransport(lambda r: httpx.Response(200, json={"answers": {"s3": {"type": "noul"}}})))
        self.assertEqual(run(guard.judge(FakeModel("3 NO"), REPLY, HER, BRIAN, [3])), set())

    def test_a_model_that_fails_keeps_the_reply(self):
        fortuna._client = fortuna.FortunaClient("")
        self.assertEqual(run(guard.judge(FakeModel(RuntimeError("down")), REPLY, HER, BRIAN, [3])), set())

    def test_no_candidates_asks_nobody(self):
        seen = []
        self.use(server(seen=seen))
        model = FakeModel()
        self.assertEqual(run(guard.judge(model, REPLY, HER, BRIAN, [])), set())
        self.assertEqual((seen, model.prompts), ([], []))

    def test_kobold_engine_never_asks_fortuna(self):
        os.environ["GUARD_ENGINE"] = "kobold"
        seen = []
        self.use(server(p_true=0.9, seen=seen))
        self.assertEqual(run(guard.judge(FakeModel("3 NO"), REPLY, HER, BRIAN, [3])), set())
        self.assertEqual(seen, [])

    def test_compare_is_not_ported_and_reads_as_fortuna(self):
        os.environ["GUARD_ENGINE"] = "compare"
        self.use(server(p_true=0.7))
        model = FakeModel("3 NO")
        self.assertEqual(run(guard.judge(model, REPLY, HER, BRIAN, [3])), {3})
        self.assertEqual(model.prompts, [])

    def test_fortuna_is_told_the_action_and_that_retelling_it_is_allowed(self):
        seen = []
        self.use(server(p_true=0.1, seen=seen))
        self.assertEqual(run(guard.judge(FakeModel(), REPLY, HER, BRIAN, [3], action=ACTION)), set())
        body = seen[0][1]
        self.assertLess(body["state"].index(ACTION), body["state"].index("[3] Brian reads it"))
        criteria = body["questions"]["s3"]["criteria"]
        self.assertIn("beyond what Brian's player already wrote", criteria["true"])
        self.assertIn("only retells what Brian's player already wrote", criteria["false"])

    def test_the_model_is_told_the_action_too(self):
        os.environ["GUARD_ENGINE"] = "kobold"
        model = FakeModel("3 NO")
        run(guard.judge(model, REPLY, HER, BRIAN, [3], action=ACTION))
        p = model.prompts[0]
        self.assertLess(p.index(ACTION), p.index("[3] Brian reads it"))
        self.assertIn("beyond what Brian's player already wrote", p)
        self.assertIn("plays Hermione and everyone else", p)

    def test_the_model_gets_the_action_when_fortuna_fails(self):
        self.use(server(status=500))
        model = FakeModel("3 NO")
        run(guard.judge(model, REPLY, HER, BRIAN, [3], action=ACTION))
        self.assertIn(ACTION, model.prompts[0])

    def test_no_action_leaves_the_request_as_it_was(self):
        # The 0.3 threshold was measured on these exact prompts.
        for blank in ("", "  \n "):
            self.assertEqual(guard.fortuna_request(REPLY, HER, BRIAN, [3], blank), guard.fortuna_request(REPLY, HER, BRIAN, [3]))
            state, questions = guard.fortuna_request(REPLY, HER, BRIAN, [3], blank)
            _, criteria = questions["s3"]
            self.assertNotIn("already", state + criteria["true"] + criteria["false"])

    def test_the_pronouns_go_in_the_state(self):
        state, _ = guard.fortuna_request(REPLY, HER, PlayerCharacter(name="Brian", pronouns="he/him"), [3])
        self.assertIn('a human plays Brian (pronouns: he/him), sometimes called "you"', state)

    def test_campaigns_keep_judging_with_the_model_only(self):
        # Parity D-7: Fortuna is for chats.
        seen = []
        self.use(server(p_true=0.9, seen=seen))
        model = FakeModel("3 NO")
        self.assertEqual(run(campaign_guard.guard_sentences(model, REPLY, BRIAN, writer=HER, writer_pronouns="she/her")),
                         set())
        self.assertEqual(seen, [])


class InATurn(FortunaCase, RelBase):
    """The reads of a chat turn, with Fortuna answering, and with it stopped."""
    def setUp(self):
        RelBase.setUp(self)
        FortunaCase.setUp(self)

    def tearDown(self):
        FortunaCase.tearDown(self)
        RelBase.tearDown(self)

    def test_fortuna_reads_the_feeling_and_the_model_only_writes(self):
        seen = []
        self.use(server("gratitude", seen=seen))
        done = self.turn(text="I paid off your debt.")[-1][1]
        self.assertEqual(done["mood"], "gratitude")
        self.assertEqual(self.model.feel_prompts, [])
        self.assertEqual([list(b["questions"]) for _, b in seen], [["q"]])   # intimacy off: no intimacy read

    def test_with_intimacy_on_fortuna_reads_the_act_too(self):
        self.intimacy()
        self.seed_rel(affection=60, trust=60, attraction=60, physical_willingness=25)
        seen = []
        self.use(server("love", touch=0.9, tier="3", seen=seen))
        self.turn(text="Come here.")
        self.assertEqual([sorted(b["questions"]) for _, b in seen], [["q"], ["tier", "touch"]])
        self.assertEqual(self.model.act_prompts, [])

    def test_the_guard_asks_fortuna(self):
        self.opt(guard_user=True)
        self.model.tokens = ['*Mira slides the book over.* "Read this." Eli reads it and nods slowly.']
        seen = []
        self.use(server("neutral", p_true=0.8, seen=seen))
        done = self.turn(text="hi")[-1][1]
        self.assertEqual(done["content"], '*Mira slides the book over.* "Read this."')
        self.assertEqual(self.model.guard_prompts, [])
        self.assertTrue(any(k.startswith("s") for _, b in seen for k in b["questions"]))

    def test_with_fortuna_stopped_a_turn_finishes_and_says_so(self):
        def refuse(request):
            raise httpx.ConnectError("connection refused")
        self.opt(guard_user=True)
        self.model.feel = "joy"
        self.model.tokens = ['"Read this." Eli reads it and nods slowly.']
        self.use(httpx.MockTransport(refuse))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            evs = self.turn(text="hi")
        self.assertEqual(evs[-1][0], "done")
        self.assertEqual(evs[-1][1]["mood"], "joy")                    # the model's read
        # The guard comes first, meets Fortuna stopped and says so; the emotion read then doesn't wait on it.
        self.assertEqual(out.getvalue().count("Fortuna unavailable"), 1)
        self.assertIn("[guard] Fortuna unavailable, using KoboldCPP: Fortuna unreachable", out.getvalue())
        self.assertEqual((len(self.model.guard_prompts), len(self.model.feel_prompts)), (1, 1))
        self.assertEqual(self.saved().messages[-1].content, '"Read this." Eli reads it and nods slowly.')

    def test_with_fortuna_stopped_and_no_guard_the_emotion_read_says_so(self):
        def refuse(request):
            raise httpx.ConnectError("connection refused")
        self.model.feel = "joy"
        self.use(httpx.MockTransport(refuse))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            evs = self.turn(text="hi")
        self.assertEqual(evs[-1][1]["mood"], "joy")
        self.assertIn("[emotion] Fortuna unavailable, using KoboldCPP: Fortuna unreachable", out.getvalue())


if __name__ == "__main__":
    unittest.main()
