"""The chat store contract on files, and with NE_PG_LIVE=1 on Postgres."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from campaign import files
from campaign.tests import pgtest
from campaign.ports import RevisionClash
from chat.models import Pairing
from chat.tests.store_contract import ChatStoreContract


class OnFiles(ChatStoreContract, unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        super().setUp()

    def tenant(self, project_id):
        return files.open_tenant(self.tmp, project_id)

    def test_a_chat_is_one_file_in_its_project(self):
        chat = self.new()
        self.assertTrue((self.tmp / "projects" / "local" / "chats" / f"{chat.id}.json").exists())


@pgtest.live
class OnPostgres(ChatStoreContract, unittest.TestCase):
    def setUp(self):
        self.pg = pgtest.Scratch()
        self.addCleanup(self.pg.close)
        super().setUp()

    def tenant(self, project_id):
        from campaign import pg
        return pg.open_pg_tenant(self.pg.db, project_id)

    def held(self, sql, call):
        """`call` while another transaction has run `sql` and not committed; it commits 0.5 s later."""
        import threading
        import time

        import sqlalchemy as sa
        out = []
        with self.pg.engine.connect() as other:
            other.begin()
            other.execute(sa.text(sql))
            t = threading.Thread(target=lambda: out.append(self._try(call)))
            t.start()
            time.sleep(0.5)
            other.commit()
            t.join()
        return out[0]

    @staticmethod
    def _try(call):
        try:
            return call()
        except Exception as exc:
            return exc

    def test_a_save_waits_for_one_in_flight_and_then_clashes(self):
        chat = self.new()
        got = self.held(f"update chats set revision = 2 where id = '{chat.id}'", lambda: self.store.save(chat, 1))
        self.assertIsInstance(got, RevisionClash)

    def test_a_first_pairing_save_that_loses_the_insert_clashes(self):
        got = self.held("insert into pairings values ('local', 't1', 'p1', 1, '{}')",
                        lambda: self.store.save_pairing(Pairing(template_id="t1", player_id="p1"), 0))
        self.assertIsInstance(got, RevisionClash)


if __name__ == "__main__":
    unittest.main()
