"""The caller's token reaches the npc_maker calls a request makes, and nothing else (NPC_MAKER_TEMPLATES_PLAN.md
S-3).

    .venv/bin/python -m unittest campaign.tests.test_auth_context
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import logging
import unittest

import httpx
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

from campaign import api
from campaign.auth_context import as_caller, bearer, caller_role, caller_token, detached, reads_secrets
from campaign.jobs import MemoryJobs

SECRET = "s3cret-token-value"


def jwt(claims: dict) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{enc({'alg': 'EdDSA'})}.{enc(claims)}.c2ln"


def app() -> FastAPI:
    a = FastAPI()
    api.install(a)
    @a.get("/seen")
    async def seen():
        return {"token": await asyncio.to_thread(caller_token)}       # as a Collection call sees it

    @a.get("/stream")
    async def stream():
        async def body():
            await asyncio.sleep(0)
            yield json.dumps({"token": await asyncio.to_thread(caller_token)})
        return StreamingResponse(body(), media_type="application/json")

    @a.get("/job")
    async def job():
        jobs = MemoryJobs()

        async def work(_model):
            return await asyncio.to_thread(caller_token)
        inside = await jobs.spawn_run("k", object(), work)
        return {"job": inside, "request": caller_token()}

    @a.get("/fails")
    async def fails():
        raise RuntimeError("boom")
    return a


async def call(path: str, token=None, header=None):
    headers = {"Authorization": header if header is not None else f"Bearer {token}"} if (token or header) else {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app(), raise_app_exceptions=False),
                                 base_url="http://ne") as c:
        r = await c.get(path, headers=headers)
        return r.json() if r.status_code == 200 else r.status_code


def run(coro):
    return asyncio.run(coro)


class Requests(unittest.TestCase):
    def test_a_route_sees_the_token_it_was_sent(self):
        self.assertEqual(run(call("/seen", "abc"))["token"], "abc")

    def test_none_without_one(self):
        self.assertIsNone(run(call("/seen"))["token"])
        self.assertIsNone(run(call("/seen", header="Basic abc"))["token"])
        self.assertIsNone(run(call("/seen", header="Bearer "))["token"])

    def test_the_streamed_body_sees_it(self):
        self.assertEqual(run(call("/stream", "abc"))["token"], "abc")

    def test_two_requests_at_once_keep_their_own(self):
        async def both():
            a = FastAPI()
            api.install(a)
            gate = {"n": 0, "both": asyncio.Event()}

            @a.get("/overlap")
            async def overlap():
                gate["n"] += 1
                if gate["n"] == 2:
                    gate["both"].set()
                await asyncio.wait_for(gate["both"].wait(), 2)
                return {"token": await asyncio.to_thread(caller_token)}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=a), base_url="http://ne") as c:
                r1, r2 = await asyncio.gather(c.get("/overlap", headers={"Authorization": "Bearer one"}),
                                              c.get("/overlap", headers={"Authorization": "Bearer two"}))
            return r1.json()["token"], r2.json()["token"], gate["n"]
        self.assertEqual(run(both()), ("one", "two", 2))

    def test_a_memory_job_runs_without_it(self):
        self.assertEqual(run(call("/job", "abc")), {"job": None, "request": "abc"})

    def test_the_fold_job_runs_without_it(self):
        class Jobs(MemoryJobs):
            async def fold(self, *a):
                return await asyncio.to_thread(caller_token)

        async def go():
            with as_caller("abc"):
                return await Jobs().spawn(None, None, "c1", 0), caller_token()
        self.assertEqual(run(go()), (None, "abc"))

    def test_the_middleware_puts_back_what_was_there(self):
        from campaign.auth_context import Caller

        async def go():
            seen = []

            async def inner(scope, receive, send):
                seen.append(caller_token())
            scope = {"type": "http", "headers": [(b"authorization", b"Bearer abc")]}
            await Caller(inner)(scope, None, None)
            return seen, caller_token()
        self.assertEqual(run(go()), (["abc"], None))

    def test_detached_leaves_the_callers_own(self):
        async def go():
            with as_caller("abc"):
                inner = await asyncio.create_task(detached(asyncio.to_thread(caller_token)))
                return inner, caller_token()
        self.assertEqual(run(go()), (None, "abc"))
        self.assertIsNone(caller_token())

    def test_the_token_is_in_no_log_line_or_output(self):
        records, out = [], io.StringIO()
        handler = logging.Handler(logging.DEBUG)
        handler.emit = records.append
        root = logging.getLogger()
        old = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                run(call("/seen", SECRET))
                run(call("/fails", SECRET))
                run(call("/job", SECRET))
        finally:
            root.removeHandler(handler)
            root.setLevel(old)
        self.assertTrue(records)                                      # something was logged, and
        for r in records:
            self.assertNotIn(SECRET, r.getMessage() + str(r.args) + str(r.exc_info))
        self.assertNotIn(SECRET, out.getvalue())


class Claims(unittest.TestCase):
    def test_the_role_unverified(self):
        for role, secrets in (("owner", True), ("editor", True), ("tester", False), ("viewer", False)):
            with self.subTest(role=role), as_caller(jwt({"sub": "u", "project_id": "p1", "role": role})):
                self.assertEqual((caller_role(), reads_secrets()), (role, secrets))

    def test_no_role_from_anything_else(self):
        for tok in (None, "opaque", "a.b.c", jwt({"sub": "u"}), jwt({"role": 3}), "x." + "!!" + ".y"):
            with self.subTest(tok=tok), as_caller(tok):
                self.assertIsNone(caller_role())
                self.assertFalse(reads_secrets())

    def test_bearer(self):
        self.assertEqual(bearer("Bearer abc"), "abc")
        self.assertEqual(bearer("bearer  abc "), "abc")
        for h in (None, "", "Bearer", "Basic abc", "Bearer a b"):
            self.assertIsNone(bearer(h))


if __name__ == "__main__":
    unittest.main()
