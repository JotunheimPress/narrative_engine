"""What the app reports to GET /api/v1/health (WHIMSY_FRONTEND_PLAN.md S-1, D-3): the store and the
text model, each given at most HEALTH_PROBE_S, never raising."""
import asyncio
import os
import unittest
from unittest import mock

os.environ.setdefault("RHAPSODE_DB", ":memory:")

import main  # noqa: E402


class HealthReport(unittest.IsolatedAsyncioTestCase):
    def patch(self, *, up=True, status=None, ctx=16384):
        def store_up():
            if up == "hang":
                import time
                time.sleep(1)
            return up is True

        async def check_status():
            if status == "hang":
                await asyncio.sleep(60)
            return status or {"online": True, "version": "1.0", "model": "koboldcpp/Some-Model",
                              "engine": "koboldcpp", "where": "local", "leaves_machine": False}

        async def context_limit():
            return ctx
        for p in (mock.patch.object(main.campaign_stores, "up", store_up),
                  mock.patch.object(main.kobold_client, "check_status", check_status),
                  mock.patch.object(main.kobold_client, "context_limit", context_limit),
                  mock.patch.object(main, "HEALTH_PROBE_S", 0.2)):
            p.start()
            self.addCleanup(p.stop)

    async def test_everything_up(self):
        self.patch()
        self.assertEqual(await main._health(), {"store": {"up": True},
                                                "model": {"online": True, "model": "koboldcpp/Some-Model",
                                                          "context": 16384, "engine": "koboldcpp",
                                                          "where": "local", "leaves_machine": False}})

    async def test_the_model_off(self):
        self.patch(status={"online": False, "error": "refused"})
        self.assertEqual((await main._health())["model"], {"online": False, "model": "", "context": None,
                                                           "engine": "", "where": "", "leaves_machine": False})

    async def test_a_model_that_hangs_is_off_and_the_store_still_counts(self):
        self.patch(status="hang")
        found = await main._health()
        self.assertEqual(found["model"]["online"], False)
        self.assertEqual(found["store"], {"up": True})

    async def test_a_store_that_hangs_is_down(self):
        self.patch(up="hang")
        found = await main._health()
        self.assertEqual(found["store"], {"up": False})
        self.assertTrue(found["model"]["online"])

    async def test_the_store_down(self):
        self.patch(up=False)
        found = await main._health()
        self.assertEqual(found["store"], {"up": False})
        self.assertTrue(found["model"]["online"])


if __name__ == "__main__":
    unittest.main()
