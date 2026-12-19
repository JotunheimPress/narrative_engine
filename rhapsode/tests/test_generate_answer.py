"""generate_answer returns only the answer, whatever the model answers in, and asks in the
model's own chat template (Whimsy #95, WHIMSY_PARITY_PLAN.md S-2).

The rolling summary, the emotion read and the activity read all go through it. Models that
ignore an instruction not to think wrote reasoning plus a stray closing tag (or
`</assistant>`), and it was stored as "established canon". A hand-written ChatML turn made
Cydonia carry on the story instead of answering (Whimsy #94).
"""
import asyncio
import unittest

from services.kobold import KoboldClient


class _Resp:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self.data


class _Client:
    is_closed = False

    def __init__(self, content, used=5):
        self.content, self.used, self.sent = content, used, {}

    async def post(self, url, json):
        self.sent = {"url": url, "json": json}
        return _Resp({"choices": [{"message": {"role": "assistant", "content": self.content},
                                   "finish_reason": "length"}],
                      "usage": {"completion_tokens": self.used}})


def _ask(raw: str, params=None, used=5):
    k = KoboldClient("http://unused")
    k._client = fake = _Client(raw, used)
    out = asyncio.run(k.generate_answer_full("Summarize.", params or {"max_length": 50}))
    return out, fake.sent


def _answer(raw: str) -> str:
    return _ask(raw)[0][0]


class GenerateAnswerTest(unittest.TestCase):
    def test_reasoning_before_a_stray_close_tag_is_not_returned(self):
        raw = ("The narrator has provided new events. I need to write these as compact "
               "memory notes.\n</think>\n- The party crossed the salt road")
        self.assertEqual(_answer(raw), "- The party crossed the salt road")

    def test_stray_end_of_turn_tag_is_removed(self):
        self.assertEqual(_answer("- Tobin died at the ford\n\n</assistant>"),
                         "- Tobin died at the ford")

    def test_plain_answer_unchanged(self):
        self.assertEqual(_answer("caring"), "caring")

    def test_asks_through_the_chat_endpoint_in_the_models_template(self):
        _, sent = _ask("ok", {"max_length": 40, "temperature": 0.3, "stop_sequence": ["\n\n"],
                              "genkey": "ne-mem-x"})
        self.assertTrue(sent["url"].endswith("/v1/chat/completions"))
        body = sent["json"]
        self.assertEqual(body["messages"], [{"role": "user", "content": "Summarize."}])
        self.assertNotIn("<|im_start|>", str(body))
        self.assertNotIn("<think>", str(body))
        self.assertEqual((body["max_tokens"], body["stop"]), (40, ["\n\n"]))
        self.assertNotIn("max_length", body)
        self.assertNotIn("stop_sequence", body)
        self.assertEqual((body["genkey"], body["temperature"], body["stream"]), ("ne-mem-x", 0.3, False))

    def test_truncated_comes_from_tokens_used_not_finish_reason(self):
        # KoboldCPP says "length" even when a stop ended the reply early.
        self.assertFalse(_ask("short", {"max_length": 50}, used=5)[0][1])
        self.assertTrue(_ask("long", {"max_length": 50}, used=50)[0][1])


if __name__ == "__main__":
    unittest.main()
