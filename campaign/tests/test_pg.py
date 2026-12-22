"""The stores on Postgres (CAMPAIGN_POSTGRES_PLAN.md): the store contract, and what only a database can do.

    NE_PG_LIVE=1 .venv/bin/python -m unittest campaign.tests.test_pg
"""
from __future__ import annotations

import threading
import time
import unittest
from unittest import mock

import sqlalchemy as sa

from campaign import db, files, pg
from campaign.models import Campaign, CastMember, Event, LoreEntry, Template, World, WorldState
from campaign.ports import CampaignError, RevisionClash, StoreUnavailable
from campaign.tests import pgtest
from campaign.tests.store_contract import StoreContract


class PgCase(unittest.TestCase):
    new = StoreContract.new

    def setUp(self):
        self.pg = pgtest.Scratch()
        self.addCleanup(self.pg.close)
        self.store = self.tenant("local").campaigns

    def tenant(self, project_id):
        return pg.open_pg_tenant(self.pg.db, project_id)

    def rows(self, sql):
        with self.pg.engine.begin() as c:
            return c.execute(sa.text(sql)).all()


@pgtest.live
class Store(StoreContract, PgCase):
    module = pg

    def test_a_newer_schema_than_this_engine_is_refused_and_an_older_one_migrates(self):
        camp, s = self.new()
        with mock.patch.dict(files.SCHEMA_VERSIONS, {"campaign": 2}), \
                mock.patch.dict(files.MIGRATIONS, {"campaign": {1: lambda d: {**d, "name": "migrated"}}}):
            self.assertEqual(self.store.load_campaign(camp.id).name, "migrated")
            self.store.commit(camp.id, [Event(type="narration")], s, 1)
        with self.assertRaises(CampaignError):
            self.store.load_campaign(camp.id)               # written at schema 2, read by 1

    def test_twenty_commits_at_once_on_one_revision(self):
        camp, s = self.new()
        results, go = [], threading.Barrier(20)

        def one():
            go.wait()
            try:
                results.append(self.store.commit(camp.id, [Event(type="narration")], s, 1).state_revision)
            except (RevisionClash, StoreUnavailable) as exc:
                results.append(type(exc))
        ts = [threading.Thread(target=one) for _ in range(20)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual(results.count(2), 1, results)
        self.assertEqual(results.count(RevisionClash), 19, results)
        self.assertEqual([e.seq for e in self.store.read_events(camp.id)], [1, 2])

    def test_a_commit_waits_for_one_in_progress_then_clashes(self):
        camp, s = self.new()
        put, entered, results = pg.PgCampaignStore._put_events, threading.Event(), []

        def slow(store, c, cid, items):
            put(store, c, cid, items)
            if not entered.is_set():
                entered.set()
                time.sleep(0.5)                              # the first commit holds its transaction open

        def one():
            try:
                results.append(self.store.commit(camp.id, [Event(type="narration")], s, 1).state_revision)
            except Exception as exc:
                results.append(type(exc))
        with mock.patch.object(pg.PgCampaignStore, "_put_events", slow):
            a = threading.Thread(target=one)
            a.start()
            entered.wait(5)
            one()
            a.join()
        self.assertEqual(sorted(results, key=str), sorted([2, RevisionClash], key=str))

    def test_repeating_a_commit_that_succeeded_returns_it(self):
        camp, s = self.new()
        evs = [Event(type="player_action", source="player"), Event(type="narration")]
        after = s.model_copy(update={"location": "lake"})
        a = self.store.commit(camp.id, evs, after, 1)
        b = self.store.commit(camp.id, evs, after, 1)
        self.assertEqual((a, b.state_revision), (b, 2))
        self.assertEqual(len(self.store.read_events(camp.id)), 3)
        for other in (evs[:1], list(reversed(evs)), [Event(type="narration")], []):
            with self.assertRaises(RevisionClash):
                self.store.commit(camp.id, other, after, 1)
        self.store.commit(camp.id, [Event(type="narration")], b, 2)
        with self.assertRaises(RevisionClash):
            self.store.commit(camp.id, evs, after, 1)       # not the latest any more

    def test_order_and_odd_characters_survive(self):
        ids = ["zz", "a", "mmmm", "b", "A", "ü", "10", "9"]
        cast = {i: CastMember(id=i, display_name=i + "\0 😀", presence="present") for i in ids}
        camp, _ = self.new(cast=cast, location="nul:\0 'quoted' \\ %s %(x)s")
        s = self.store.load_state(camp.id)
        self.assertEqual(list(s.cast), ids)
        self.assertEqual(s.present(), ids)
        self.assertEqual((s.cast, s.location), (cast, "nul:\0 'quoted' \\ %s %(x)s"))
        self.store.checkpoint(camp.id, "a\0b")

    def test_another_projects_ids_find_nothing(self):
        camp, s = self.new()
        other = self.tenant("other").campaigns
        self.assertIsNone(other.load_campaign(camp.id))
        self.assertIsNone(other.load_state(camp.id))
        self.assertEqual((other.read_events(camp.id), other.checkpoints(camp.id), other.list_campaigns()), ([], [], []))
        self.assertIsNone(other.load_checkpoint(camp.id, 1))
        self.assertFalse(other.delete(camp.id))
        for call in (lambda: other.commit(camp.id, [Event(type="x")], s, 1), lambda: other.checkpoint(camp.id),
                     lambda: other.rollback(camp.id, 1, 1), lambda: other.branch(camp.id, 1, Campaign()),
                     lambda: other.save_campaign(camp)):
            with self.assertRaises(CampaignError):
                call()
        other.create(camp, WorldState(location="theirs"))          # the same id elsewhere is another campaign
        self.assertEqual(self.store.load_state(camp.id).location, "")
        self.assertTrue(other.delete(camp.id))
        self.assertEqual(len(self.store.read_events(camp.id)), 1)

    def test_deleting_takes_everything_and_a_failed_create_leaves_nothing(self):
        camp, _ = self.new()
        self.store.delete(camp.id)
        c2 = Campaign()
        with mock.patch.object(pg.PgCampaignStore, "_checkpoint", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.store.create(c2, WorldState())
        for t in ("campaigns", "events", "checkpoints"):
            self.assertEqual(self.rows(f"select * from {t}"), [], t)

    def test_a_very_large_world(self):
        w = World(name="Big", lore=[LoreEntry(id=str(i), content="x" * 10_000) for i in range(1000)])
        cat = self.tenant("local").catalog
        cat.worlds.save(w)
        self.assertEqual(len(cat.worlds.get(w.id).lore), 1000)

    def test_bad_ids(self):
        with self.assertRaises(CampaignError):
            self.store.load_state("a\0b")
        self.assertIsNone(self.tenant("local").catalog.templates.get("a\0b"))
        with self.assertRaises(CampaignError):
            self.tenant("local").catalog.templates.save(Template(id="a\0b"))
        with self.assertRaises(CampaignError):
            self.tenant("a\0b")


@pgtest.live
class Outage(PgCase):
    def test_killed_during_commits_every_revision_is_whole(self):
        camp, s = self.new()
        stop, said = threading.Event(), []

        def play():
            st = s
            while not stop.is_set():
                evs = [Event(type="a"), Event(type="b"), Event(type="c")]
                try:
                    st = self.store.commit(camp.id, evs, st, st.state_revision)
                    said.append(st.state_revision)
                except StoreUnavailable:
                    return
        t = threading.Thread(target=play)
        t.start()
        time.sleep(1)
        pgtest.kill()
        t.join(30)
        stop.set()
        pgtest.start()
        state, events = self.store.load_state(camp.id), self.store.read_events(camp.id)
        self.assertGreater(len(said), 5)
        self.assertIn(state.state_revision, (said[-1], said[-1] + 1))     # nothing it confirmed is lost
        self.assertEqual([e.seq for e in events], list(range(1, 3 * (state.state_revision - 1) + 2)))
        self.assertEqual(self.store.load_campaign(camp.id).state_revision, state.state_revision)
        self.assertEqual(self.store.checkpoints(camp.id)[-1], state.state_revision)
        self.assertEqual(self.store.commit(camp.id, [Event(type="x")], state, state.state_revision).state_revision,
                         state.state_revision + 1)

    def test_down_is_said_quickly_and_it_recovers(self):
        camp, _ = self.new()
        pgtest.stop()
        try:
            began = time.monotonic()
            for call in (lambda: self.store.load_state(camp.id), lambda: self.tenant("local").catalog.worlds.list()):
                with self.assertRaises(StoreUnavailable):
                    call()
            self.assertLess(time.monotonic() - began, 15)
        finally:
            pgtest.start()
        self.assertEqual(self.store.load_state(camp.id).state_revision, 1)


@pgtest.live
class Migrations(unittest.TestCase):
    def setUp(self):
        self.pg = pgtest.Scratch(migrated=False)
        self.addCleanup(self.pg.close)

    def test_twice_and_two_at_once(self):
        errors = []

        def one():
            try:
                db.migrate(self.pg.engine)
            except Exception as exc:
                errors.append(exc)
        ts = [threading.Thread(target=one) for _ in range(4)]
        [t.start() for t in ts], [t.join() for t in ts]
        self.assertEqual(errors, [])
        db.migrate(self.pg.engine)

    def test_the_migrations_make_the_tables_in_code(self):
        from alembic.autogenerate import compare_metadata
        from alembic.runtime.migration import MigrationContext
        db.migrate(self.pg.engine)
        with self.pg.engine.connect() as c:
            diff = compare_metadata(MigrationContext.configure(c, opts={"compare_type": True}), db.meta)
        self.assertEqual(diff, [])

    def test_a_database_at_0001_gains_drafts_and_keeps_its_campaigns(self):
        from alembic import command
        with self.pg.engine.begin() as c:
            command.upgrade(db._config(c), "0001")
            c.execute(sa.text("insert into campaigns values ('p', 'c', 1, 'now', '{}', '{}')"))
            self.assertIsNone(c.scalar(sa.text("select to_regclass('drafts')")))
        db.migrate(self.pg.engine)
        with self.pg.engine.begin() as c:
            self.assertEqual(c.scalar(sa.text("select version_num from alembic_version")), "0005")
            self.assertEqual(c.scalar(sa.text("select count(*) from campaigns")), 1)
            c.execute(sa.text("insert into drafts values ('p', 'c', 'd', '{}')"))
            c.execute(sa.text("delete from campaigns"))
            self.assertEqual(c.scalar(sa.text("select count(*) from drafts")), 0)
        with self.pg.engine.begin() as c:                                     # and back down
            command.downgrade(db._config(c), "0001")
            self.assertIsNone(c.scalar(sa.text("select to_regclass('drafts')")))

    def test_a_database_at_0002_gains_recall_and_keeps_its_campaigns(self):
        from alembic import command
        with self.pg.engine.begin() as c:
            command.upgrade(db._config(c), "0002")
            c.execute(sa.text("insert into campaigns values ('p', 'c', 1, 'now', '{}', '{}')"))
            self.assertIsNone(c.scalar(sa.text("select to_regclass('recall')")))
        db.migrate(self.pg.engine)
        with self.pg.engine.begin() as c:
            self.assertEqual(c.scalar(sa.text("select count(*) from campaigns")), 1)
            c.execute(sa.text("insert into recall values ('p', 'c', 'lore', 'k', '\\x00', '{}')"))
            c.execute(sa.text("delete from campaigns"))
            self.assertEqual(c.scalar(sa.text("select count(*) from recall")), 0)
        with self.pg.engine.begin() as c:
            command.downgrade(db._config(c), "0002")
            self.assertIsNone(c.scalar(sa.text("select to_regclass('recall')")))

    def test_a_database_at_0003_gains_chats_and_keeps_its_campaigns(self):
        from alembic import command
        with self.pg.engine.begin() as c:
            command.upgrade(db._config(c), "0003")
            c.execute(sa.text("insert into campaigns values ('p', 'c', 1, 'now', '{}', '{}')"))
            self.assertIsNone(c.scalar(sa.text("select to_regclass('chats')")))
        db.migrate(self.pg.engine)
        with self.pg.engine.begin() as c:
            self.assertEqual(c.scalar(sa.text("select count(*) from campaigns")), 1)
            c.execute(sa.text("insert into chats values ('p', 'x', 't', 'u', 1, 'now', '{}')"))
            c.execute(sa.text("insert into pairings values ('p', 't', 'u', 1, '{}')"))
            c.execute(sa.text("insert into chat_recall values ('p', 'chat-x', 'turn', 'k', '\\x00', '{}')"))
        with self.pg.engine.begin() as c:                                     # and back down
            command.downgrade(db._config(c), "0003")
            for table in ("chats", "pairings", "chat_recall"):
                self.assertIsNone(c.scalar(sa.text(f"select to_regclass('{table}')")))
            self.assertEqual(c.scalar(sa.text("select count(*) from campaigns")), 1)

    def test_a_database_at_0004_gains_members_and_keeps_its_campaigns(self):
        # S-10: only a new table; no campaign gets a row (D-49), and down again leaves the campaigns.
        from alembic import command
        with self.pg.engine.begin() as c:
            command.upgrade(db._config(c), "0004")
            c.execute(sa.text("insert into campaigns values ('p', 'c', 1, 'now', '{}', '{}')"))
            self.assertIsNone(c.scalar(sa.text("select to_regclass('campaign_members')")))
        db.migrate(self.pg.engine)
        with self.pg.engine.begin() as c:
            self.assertEqual(c.scalar(sa.text("select version_num from alembic_version")), "0005")
            self.assertEqual(c.scalar(sa.text("select count(*) from campaign_members")), 0)
            c.execute(sa.text("insert into campaign_members values ('p', 'c', 'a', 'gm', null, null, '{}')"))
            with self.assertRaises(sa.exc.IntegrityError), c.begin_nested():
                c.execute(sa.text("insert into campaign_members values ('p', 'c', 'b', 'admin', null, null, '{}')"))
        with self.pg.engine.begin() as c:
            command.downgrade(db._config(c), "0004")
            self.assertIsNone(c.scalar(sa.text("select to_regclass('campaign_members')")))
            self.assertEqual(c.scalar(sa.text("select count(*) from campaigns")), 1)

    def test_a_newer_database_is_refused(self):
        db.migrate(self.pg.engine)
        with self.pg.engine.begin() as c:
            c.execute(sa.text("update alembic_version set version_num = '9999'"))
        with self.assertRaises(db.SchemaTooNew):
            db.migrate(self.pg.engine)


if __name__ == "__main__":
    unittest.main()
