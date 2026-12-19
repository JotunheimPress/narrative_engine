"""services/kobold.KoboldClient on Oracle's own API (ORACLE_API_PLAN.md S-1, S-2), against a
stand-in Oracle on an httpx.MockTransport: never a running one."""
import json
import unittest
from unittest import mock

import httpx

from services import kobold as kobold_mod
from services.kobold import KoboldClient

LOCAL = {"engine": "koboldcpp", "where": "local", "model": "some-model", "context": 32768,
         "leaves_machine": False, "engine_up": True,
         "features": {"grammar": True, "json_schema": True, "seed": True, "dry": True, "xtc": True,
                      "prompt_cache": True, "raw_completions": True, "tokencount": "exact"}}


class FakeOracle:
    """Answers what Oracle answers, records every request. `down` refuses every call."""

    def __init__(self, caps=None):
        self.caps = dict(caps or LOCAL)
        self.down = False
        self.requests: list[httpx.Request] = []
        self.headers: dict = {}

    def paths(self):
        return [r.url.path for r in self.requests]

    def bodies(self, path):
        return [json.loads(r.content) for r in self.requests if r.url.path == path]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        path = request.url.path
        if path == "/oracle/v1/capabilities":
            return httpx.Response(200, json=self.caps)
        if path == "/health":
            return httpx.Response(200, json={"engine": self.caps["engine"], "route": "local",
                                             "engine_up": self.caps["engine_up"], "version": "0.1.0"})
        if path == "/oracle/v1/abort":
            return httpx.Response(200, json={"success": True})
        if path == "/v1/chat/completions":
            body = json.loads(request.content)
            if body.get("stream"):
                events = [{"choices": [{"delta": {"content": "Hello."}, "finish_reason": None}]},
                          {"choices": [{"delta": {}, "finish_reason": "stop"}]}]
                text = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
                return httpx.Response(200, text=text, headers={"content-type": "text/event-stream", **self.headers})
            return httpx.Response(200, headers=self.headers, json={
                "choices": [{"message": {"role": "assistant", "content": "Hello."}, "finish_reason": "stop"}],
                "usage": {"completion_tokens": 2}})
        return httpx.Response(404, json={"detail": f"no {path} on Oracle"})


def client(oracle: FakeOracle) -> KoboldClient:
    k = KoboldClient("http://oracle:5001")
    k._client = httpx.AsyncClient(transport=httpx.MockTransport(oracle))
    return k


class Capabilities(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.oracle = FakeOracle()
        self.k = client(self.oracle)
        self.addAsyncCleanup(self.k.close)

    async def test_status_comes_from_capabilities(self):
        status = await self.k.check_status()
        self.assertEqual(status, {"online": True, "version": "0.1.0", "model": "some-model", "engine": "koboldcpp",
                                  "where": "local", "leaves_machine": False})
        self.assertEqual(sorted(self.oracle.paths()), ["/health", "/oracle/v1/capabilities"])

    async def test_context_comes_from_capabilities_and_is_cached(self):
        self.assertEqual(await self.k.context_limit(), 32768)
        self.assertEqual(await self.k.context_limit(), 32768)
        self.assertEqual(self.oracle.paths(), ["/oracle/v1/capabilities"])

    async def test_the_engine_down_reads_offline(self):
        self.oracle.caps["engine_up"] = False
        status = await self.k.check_status()
        self.assertFalse(status["online"])
        self.assertEqual(status["engine"], "koboldcpp")

    async def test_oracle_down_reads_offline_and_never_seen_is_none(self):
        self.oracle.down = True
        self.assertFalse((await self.k.check_status())["online"])
        self.assertIsNone(await self.k.context_limit())
        self.assertIsNone(await self.k.capabilities())

    async def test_a_failed_probe_keeps_the_last_good_answer(self):
        self.assertEqual(await self.k.context_limit(), 32768)
        self.oracle.down = True
        real = kobold_mod.time.monotonic
        with mock.patch.object(kobold_mod.time, "monotonic", lambda: real() + KoboldClient.CONTEXT_TTL_S):
            self.assertEqual(await self.k.context_limit(), 32768)
            self.assertEqual((await self.k.capabilities())["model"], "some-model")
        self.assertFalse((await self.k.check_status())["online"])     # but the status says it's down

    async def test_overlapping_checks_each_go_by_their_own_probe(self):
        """A failed probe must not read a good one's answer (None.get), nor a good one a failure."""
        import asyncio
        calls = {"caps": 0, "health": 0}

        async def flaky(request):
            if request.url.path == "/oracle/v1/capabilities":
                calls["caps"] += 1
                if calls["caps"] == 1:               # the first check's probe fails at once …
                    raise httpx.ConnectError("refused", request=request)
            if request.url.path == "/health":
                calls["health"] += 1
                if calls["health"] == 1:             # … and it waits on /health while the second succeeds
                    await asyncio.sleep(0.05)
            return self.oracle(request)
        await self.k.close()
        self.k._client = httpx.AsyncClient(transport=httpx.MockTransport(flaky))
        async def later():
            await asyncio.sleep(0.01)
            return await self.k.check_status()
        first, second = await asyncio.gather(self.k.check_status(), later())
        self.assertFalse(first["online"])
        self.assertTrue(second["online"])

    async def test_text_that_leaves_the_machine_is_reported(self):
        self.oracle.caps.update(engine="openrouter", where="openrouter", leaves_machine=True)
        status = await self.k.check_status()
        self.assertEqual((status["engine"], status["where"], status["leaves_machine"]),
                         ("openrouter", "openrouter", True))


def turn_params() -> dict:
    """A real turn's samplers, from campaign.service (DRY included)."""
    from campaign import service
    from campaign.models import WorldState
    messages = [{"role": "system", "content": "Rules."}, {"role": "user", "content": "I look around."}]
    return service.turn_params(messages, WorldState(), "Rowan", 400)


class Calls(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.oracle = FakeOracle()
        self.k = client(self.oracle)
        self.addAsyncCleanup(self.k.close)
        self.messages = [{"role": "system", "content": "Rules."}, {"role": "user", "content": "I look around."}]

    async def stream(self, params):
        return "".join([t async for t in self.k.chat_generate_stream(self.messages, params)])

    async def test_with_every_feature_the_stream_body_is_todays(self):
        params = turn_params()
        self.assertEqual(await self.stream(params), "Hello.")
        sent = self.oracle.bodies("/v1/chat/completions")
        self.assertEqual(len(sent), 1)
        today = {"messages": self.messages, "stream": True, **params}
        self.assertEqual(list(sent[0].items()), list(today.items()))      # same fields, same order

    async def test_with_every_feature_the_answer_body_is_todays(self):
        params = {"max_length": 300, "temperature": 0.3, "top_p": 0.9, "rep_pen": 1.05, "genkey": "k1",
                  "stop_sequence": ["\n\n"]}
        self.assertEqual(await self.k.generate_answer("Sum it up.", params), "Hello.")
        sent = self.oracle.bodies("/v1/chat/completions")[0]
        today = {"messages": [{"role": "user", "content": "Sum it up."}], "stream": False, "temperature": 0.3,
                 "top_p": 0.9, "rep_pen": 1.05, "genkey": "k1", "max_tokens": 300, "stop": ["\n\n"]}
        self.assertEqual(list(sent.items()), list(today.items()))

    async def test_without_dry_no_dry_field_is_sent(self):
        self.oracle.caps["features"] = {**LOCAL["features"], "dry": False}
        params = turn_params()
        self.assertTrue(any(k.startswith("dry_") for k in params))
        await self.stream(params)
        await self.k.generate_answer("Sum it up.", {"max_length": 10, "dry_multiplier": 0.8})
        for body in self.oracle.bodies("/v1/chat/completions"):
            self.assertFalse([k for k in body if k.startswith("dry_")], body)
        self.assertEqual(self.oracle.bodies("/v1/chat/completions")[0]["min_p"], 0.05)   # the rest still go

    async def test_without_xtc_no_xtc_field_is_sent(self):
        self.oracle.caps["features"] = {**LOCAL["features"], "xtc": False}
        await self.stream({"max_tokens": 10, "xtc_probability": 0.5, "xtc_threshold": 0.1, "dry_multiplier": 0.8})
        body = self.oracle.bodies("/v1/chat/completions")[0]
        self.assertNotIn("xtc_probability", body)
        self.assertEqual(body["dry_multiplier"], 0.8)

    async def test_oracle_unreadable_sends_the_fields_as_they_are(self):
        self.oracle.caps = {"engine": "koboldcpp", "engine_up": True}           # no features
        await self.stream({"max_tokens": 10, "dry_multiplier": 0.8})
        self.assertEqual(self.oracle.bodies("/v1/chat/completions")[0]["dry_multiplier"], 0.8)

    async def test_a_dropped_field_is_logged_once(self):
        self.oracle.headers = {"X-Oracle-Dropped": "rep_pen_range, min_p"}
        with self.assertLogs("services.kobold", "WARNING") as logs:
            await self.k.generate_answer("One.", {"max_length": 5})
            await self.stream({"max_tokens": 5})
        self.assertEqual(len(logs.records), 2)                                 # one per field, not per call
        self.assertIn("rep_pen_range", logs.output[0])

    async def test_abort_goes_to_oracle(self):
        # rhapsode/tests/__init__.py makes abort a no-op for its suites; this one checks the real call.
        await getattr(KoboldClient, "_real_abort", KoboldClient.abort)(self.k, "story-1")
        self.assertEqual(self.oracle.bodies("/oracle/v1/abort"), [{"genkey": "story-1"}])

    async def test_no_kobold_path_is_called(self):
        await self.k.check_status()
        await self.k.context_limit()
        await self.stream(turn_params())
        await self.k.generate_answer("One.", {"max_length": 5})
        await self.k.abort("k")
        self.assertFalse([p for p in self.oracle.paths() if p.startswith("/api/")])

    def test_the_raw_calls_are_gone(self):
        for name in ("generate", "generate_full", "generate_stream", "text_to_image"):
            self.assertFalse(hasattr(KoboldClient, name), name)


if __name__ == "__main__":
    unittest.main()
