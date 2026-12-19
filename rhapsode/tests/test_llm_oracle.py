"""rhapsode/llm.KoboldLLM on Oracle's raw completions (ORACLE_API_PLAN.md S-3, D-5, D-6), against a
stand-in Oracle on an httpx.MockTransport: never a running one."""
import json
import unittest

import httpx

from rhapsode.llm import KoboldLLM, LLMError

FEATURES = {"grammar": True, "json_schema": True, "seed": True, "dry": True, "xtc": True,
            "prompt_cache": True, "raw_completions": True, "tokencount": "exact"}


class FakeOracle:
    def __init__(self):
        self.caps = {"engine": "koboldcpp", "where": "local", "model": "m", "context": 32768,
                     "leaves_machine": False, "engine_up": True, "features": dict(FEATURES)}
        self.finish = "stop"
        self.requests: list[httpx.Request] = []

    def completions(self):
        return [json.loads(r.content) for r in self.requests if r.url.path == "/v1/completions"]

    def __call__(self, request):
        self.requests.append(request)
        if request.url.path == "/oracle/v1/capabilities":
            return httpx.Response(200, json=self.caps)
        if request.url.path == "/health":
            return httpx.Response(200, json={"version": "0.1.0"})
        if request.url.path == "/v1/completions":
            return httpx.Response(200, json={"choices": [{"text": '<think>x</think>{"ok": true}',
                                                         "finish_reason": self.finish}]})
        return httpx.Response(404)


class OracleCompletions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.oracle = FakeOracle()
        self.llm = KoboldLLM("http://oracle:5001")
        self.llm._client = httpx.AsyncClient(transport=httpx.MockTransport(self.oracle))
        self.addAsyncCleanup(self.llm.aclose)

    async def test_the_body_uses_oracles_names(self):
        gen = await self.llm.complete("Plan it.", max_length=300, seed=11, grammar='root ::= "x"', stop=["END"],
                                      max_context_length=8192)
        body = self.oracle.completions()[0]
        self.assertTrue(body["prompt"].startswith("<|im_start|>user\nPlan it.<|im_end|>"))
        self.assertEqual(body["max_tokens"], 300)
        self.assertEqual(body["stop"], ["<|im_end|>", "END"])
        self.assertEqual((body["seed"], body["grammar"]), (11, 'root ::= "x"'))
        for old in ("max_length", "sampler_seed", "trim_stop", "max_context_length", "stop_sequence"):
            self.assertNotIn(old, body)
        self.assertEqual(gen.text, '{"ok": true}')                 # choices[0].text, think block gone
        self.assertEqual(gen.seed, 11)
        self.assertFalse(gen.truncated)
        self.assertFalse([r.url.path for r in self.oracle.requests if r.url.path.startswith("/api/")])

    async def test_length_is_truncated(self):
        self.oracle.finish = "length"
        self.assertTrue((await self.llm.complete("Plan it.")).truncated)
        with self.assertRaises(LLMError):
            await self.llm.complete_json("Plan it.")

    async def test_no_grammar_support_is_refused_before_sending(self):
        self.oracle.caps["features"]["grammar"] = False
        with self.assertRaisesRegex(LLMError, "no grammar support"):
            await self.llm.complete("Plan it.", grammar='root ::= "x"')
        self.assertEqual(self.oracle.completions(), [])
        await self.llm.complete("Plan it.")                        # without a grammar it still runs

    async def test_no_raw_completions_is_refused(self):
        self.oracle.caps["features"]["raw_completions"] = False
        with self.assertRaisesRegex(LLMError, "no raw completions"):
            await self.llm.complete("Plan it.")
        self.assertEqual(self.oracle.completions(), [])

    async def test_a_seed_the_engine_cant_honour_is_not_recorded(self):
        self.oracle.caps["features"]["seed"] = False
        gen = await self.llm.complete("Plan it.", seed=11)
        self.assertEqual(self.oracle.completions()[0]["seed"], 11)    # still sent
        self.assertIsNone(gen.seed)                                    # but not claimed

    async def test_status_reads_capabilities(self):
        self.assertEqual(await self.llm.status(), {"online": True, "version": "0.1.0", "model": "m",
                                                   "engine": "koboldcpp", "where": "local",
                                                   "leaves_machine": False})
        self.oracle.caps["engine_up"] = False
        self.assertFalse((await self.llm.status())["online"])


if __name__ == "__main__":
    unittest.main()
