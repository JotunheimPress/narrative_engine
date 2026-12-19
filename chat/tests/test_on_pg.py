"""The chat API, turn, scene, relationship, Fortuna, memory and project file suites again, with their tenants on Postgres: NE_PG_LIVE=1."""
from __future__ import annotations

import unittest

from campaign.tests import test_on_pg
from chat.tests import (test_api, test_fortuna, test_longterm, test_memory, test_projectfile, test_recall, test_relationship,
                        test_scene, test_turn)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    if test_on_pg.pgtest.LIVE:
        for module in (test_api, test_turn, test_scene, test_relationship, test_fortuna, test_memory, test_longterm, test_recall,
                       test_projectfile):
            for cls in vars(module).values():
                if isinstance(cls, type) and issubclass(cls, unittest.TestCase) and cls.__module__ == module.__name__:
                    suite.addTests(loader.loadTestsFromTestCase(test_on_pg._on_postgres(module, cls)))
    return suite
