"""When services/kobold resumes a reply the token cap ended, against a stand-in Oracle."""
import json
import unittest

import httpx

from services.kobold import KoboldClient


class Resume(unittest.IsolatedAsyncioTestCase):
    async def rounds(self, first):
        """(the text, the rounds asked for) when the cap ends the first round after `first`."""
        replies, seen = [(first, "length"), (" and more.", "stop")], []

        def oracle(request):
            if request.url.path != "/v1/chat/completions":
                return httpx.Response(404)
            text, why = replies[len(seen)]
            seen.append(json.loads(request.content))
            events = [{"choices": [{"delta": {"content": text}, "finish_reason": None}]},
                      {"choices": [{"delta": {}, "finish_reason": why}]}]
            return httpx.Response(200, text="".join(f"data: {json.dumps(e)}\n\n" for e in events))

        k = KoboldClient("http://oracle:5001")
        k._client = httpx.AsyncClient(transport=httpx.MockTransport(oracle))
        self.addAsyncCleanup(k.close)
        out = "".join([t async for t in k.chat_generate_stream([{"role": "user", "content": "Hi"}], {"max_tokens": 9})])
        return out, len(seen)

    async def test_a_cut_off_sentence_is_finished(self):
        self.assertEqual(await self.rounds("Tom nods"), ("Tom nods and more.", 2))
        self.assertEqual((await self.rounds("Tom nods.\n### The Great"))[1], 2)

    async def test_the_start_of_the_next_turn_is_not(self):
        for end in ("\n###", "\n\n## ", "\n### Instruction", "\n### Instruction:\n"):
            self.assertEqual(await self.rounds("Tom nods." + end), ("Tom nods." + end, 1))

    async def test_a_finished_reply_is_not_whatever_closes_its_last_sentence(self):
        for end in ('*She opens the door, leading the way out.*', '"Go."', "(He waits.)", "She trails off\u2026"):
            self.assertEqual(await self.rounds(end), (end, 1))

    async def test_a_round_that_adds_nothing_is_the_last(self):
        replies = iter([("Tom nods", "length"), ("", "length"), (" and more.", "stop")])
        asked = []

        def oracle(request):
            if request.url.path != "/v1/chat/completions":
                return httpx.Response(404)
            text, why = next(replies)
            asked.append(text)
            return httpx.Response(200, text="".join("data: " + json.dumps({"choices": [c]}) + "\n\n" for c in (
                {"delta": {"content": text}, "finish_reason": None}, {"delta": {}, "finish_reason": why})))

        k = KoboldClient("http://oracle:5001")
        k._client = httpx.AsyncClient(transport=httpx.MockTransport(oracle))
        self.addAsyncCleanup(k.close)
        out = [t async for t in k.chat_generate_stream([{"role": "user", "content": "Hi"}], {"max_tokens": 9})]
        self.assertEqual(("".join(out), len(asked)), ("Tom nods", 2))
