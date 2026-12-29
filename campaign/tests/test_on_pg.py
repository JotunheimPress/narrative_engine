"""The whole campaign suite again, with its tenants on Postgres: NE_PG_LIVE=1."""
from __future__ import annotations

import unittest
from unittest import mock

from campaign import pg
from campaign.tests import (pgtest, test_acceptance, test_adventure, test_api, test_assist, test_cast, test_core_ai,
                            test_drafts, test_gm, test_hub_connect, test_hub_in, test_hub_out, test_imports, test_move, test_moves, test_narrator, test_packs,
                            test_projectfile)


MODULES = (test_acceptance, test_adventure, test_api, test_assist, test_cast, test_core_ai, test_drafts, test_gm, test_hub_connect, test_hub_in, test_hub_out,
           test_imports, test_move, test_moves, test_narrator, test_packs, test_projectfile)


def _on_postgres(module, cls):
    class OnPg(cls):
        def setUp(self):
            self._scratch = {}
            for m in MODULES:                         # a case may get its server from another module
                p = mock.patch.object(m, "open_tenant", self._open)
                p.start()
                self.addCleanup(p.stop)
            super().setUp()

        def _open(self, root, project_id="local", user_id=""):
            if str(root) not in self._scratch:
                s = self._scratch[str(root)] = pgtest.Scratch()
                self.addCleanup(s.close)
            return pg.open_pg_tenant(self._scratch[str(root)].db, project_id, user_id)
    OnPg.__name__ = OnPg.__qualname__ = f"{cls.__name__}OnPg"
    return pgtest.live(OnPg)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    if pgtest.LIVE:
        for m in MODULES:
            for cls in vars(m).values():
                if isinstance(cls, type) and issubclass(cls, unittest.TestCase) and cls.__module__ == m.__name__:
                    suite.addTests(loader.loadTestsFromTestCase(_on_postgres(m, cls)))
    return suite
