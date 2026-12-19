"""Importing campaign files into Postgres, and the server's start (CAMPAIGN_POSTGRES_PLAN.md S-4, S-5).

    NE_PG_LIVE=1 .venv/bin/python -m unittest campaign.tests.test_importfiles
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from campaign import api, importfiles, pg, server, service
from campaign.files import open_tenant
from campaign.models import Campaign, CastMember, Event, PlayerCharacter, Template, World, WorldState
from campaign.ports import RevisionClash, StoreUnavailable
from campaign.tests import pgtest


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pg = pgtest.Scratch()
        self.addCleanup(self.pg.close)

    def play(self, project="local"):
        """A campaign with a pinned checkpoint, a rollback, and a branch."""
        t = open_tenant(self.root, project)
        t.catalog.templates.save(Template(id="mara", name="Mara\0"))
        t.catalog.worlds.save(World(id="w", name="Harbor", cast=["mara"]))
        t.catalog.players.save(PlayerCharacter(id="p", name="Brian"))
        camp = Campaign(name="C", project_id=project, world_id="w", player_id="p")
        cast = {i: CastMember(id=i, display_name=i, presence="present") for i in ("zz", "a", "m")}
        s = t.campaigns.create(camp, WorldState(location="hall", cast=cast))
        t.campaigns.checkpoint(camp.id, "Start")
        for n in range(35):
            s = t.campaigns.commit(camp.id, [Event(type="player_action", source="player"), Event(type="narration", payload={"n": n})],
                                   s.model_copy(update={"location": f"room {n}"}), s.state_revision)
        t.campaigns.rollback(camp.id, 30, s.state_revision)
        t.campaigns.branch(camp.id, 20, Campaign(name="B", project_id=project, world_id="w", player_id="p"))
        return t, camp

    def hashes(self):
        return {str(p): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
                for p in self.root.rglob("*") if p.is_file()}

    def db(self, project="local"):
        return pg.open_pg_tenant(self.pg.db, project)

    def count(self):
        with self.pg.engine.begin() as c:
            return [c.scalar(sa.text(f"select count(*) from {t}")) for t in ("campaigns", "records", "events", "imports")]


@pgtest.live
class Import(Case):
    def test_everything_is_equal_and_the_files_are_untouched(self):
        t, camp = self.play()
        self.play("other")
        before = self.hashes()
        self.assertEqual(importfiles.run(self.pg.engine, self.root, dry_run=True)["campaigns"], 4)
        self.assertEqual(self.count(), [0, 0, 0, 0])
        r = importfiles.run(self.pg.engine, self.root)
        self.assertEqual((r["campaigns"], r["worlds"], r["skipped"]), (4, 2, []))
        self.assertEqual(self.hashes(), before)
        d = self.db()
        self.assertEqual(sorted(c.id for c in d.campaigns.list_campaigns()), sorted(c.id for c in t.campaigns.list_campaigns()))
        for c in t.campaigns.list_campaigns():
            for call in ("load_campaign", "load_state", "read_events", "read_timeline", "checkpoint_list"):
                self.assertEqual(getattr(d.campaigns, call)(c.id), getattr(t.campaigns, call)(c.id), call)
        self.assertEqual(service.view(d, camp.id), service.view(t, camp.id))
        a, b = (service.export(x, camp.id, secrets=True) for x in (d, t))
        self.assertEqual({k: v for k, v in a.items() if "export" not in k}, {k: v for k, v in b.items() if "export" not in k})
        self.assertEqual(list(d.campaigns.load_state(camp.id).cast), ["zz", "a", "m"])
        s = d.campaigns.load_state(camp.id)                 # and it plays on
        d.campaigns.commit(camp.id, [Event(type="narration")], s, s.state_revision)
        d.campaigns.rollback(camp.id, 20, s.state_revision + 1)

    def test_a_second_import_does_nothing_and_brings_nothing_back(self):
        t, camp = self.play()
        importfiles.run(self.pg.engine, self.root)
        self.db().campaigns.delete(camp.id)
        self.db().catalog.worlds.save(World(id="w", name="Renamed"))
        r = importfiles.run(self.pg.engine, self.root)
        self.assertEqual((r["campaigns"], r["worlds"]), (0, 0))
        self.assertIsNone(self.db().campaigns.load_campaign(camp.id))
        self.assertEqual(self.db().catalog.worlds.get("w").name, "Renamed")
        self.assertEqual(self.count()[3], 1)

    def refused(self, *words):
        with self.assertRaises(importfiles.ImportRefused) as e:
            importfiles.run(self.pg.engine, self.root)
        for w in words:
            self.assertIn(w, str(e.exception))
        self.assertEqual(self.count(), [0, 0, 0, 0])

    def folder(self, camp):
        return self.root / "projects/local/campaigns" / camp.id

    def test_damage_is_refused_whole_and_named(self):
        _, camp = self.play()
        log = self.folder(camp) / "events.jsonl"
        good = log.read_text().splitlines(keepends=True)
        for name, lines in {"bad middle": good[:3] + ["garbage\n"] + good[4:], "gap": good[:3] + good[4:],
                            "lost tail": good[:-1], "bad tail": good[:-1] + ["garbage\n"], "empty": []}.items():
            log.write_text("".join(lines))
            with self.subTest(name):
                self.refused(camp.id)
        log.write_text("".join(good))
        (self.folder(camp) / "checkpoints" / "20.json").write_text("{")
        self.refused(camp.id)

    def test_a_damaged_record_is_refused_and_named(self):
        self.play()
        (self.root / "projects/local/worlds/w.json").write_text('{"id": "w", "lore": 3}')
        self.refused("w.json")

    def test_crash_leftovers_are_not_damage(self):
        _, camp = self.play()
        state = json.loads((self.folder(camp) / "state.json").read_text())
        with open(self.folder(camp) / "events.jsonl", "a") as f:
            f.write(Event(type="narration", seq=999, revision=state["state_revision"] + 1).model_dump_json() + '\n{"to')
        cj = json.loads((self.folder(camp) / "campaign.json").read_text())
        (self.folder(camp) / "campaign.json").write_text(json.dumps({**cj, "state_revision": cj["state_revision"] - 1}))
        unborn = self.folder(Campaign())
        unborn.mkdir()
        (unborn / "campaign.json").write_text(Campaign(id=unborn.name).model_dump_json())
        r = importfiles.run(self.pg.engine, self.root)
        self.assertEqual((r["campaigns"], len(r["skipped"])), (2, 1))
        self.assertEqual(self.db().campaigns.load_campaign(camp.id).state_revision, state["state_revision"])
        with self.pg.engine.begin() as c:
            self.assertEqual(importfiles.missing(c, self.root), [])

    def test_other_content_already_there_stops_it(self):
        _, camp = self.play()
        self.db().campaigns.create(camp, WorldState())
        with self.assertRaises(importfiles.ImportRefused):
            importfiles.run(self.pg.engine, self.root)
        self.assertEqual(self.count()[1:], [0, 1, 0])


@pgtest.live
class Server(Case):
    def stores(self, url=None):
        s = server.Stores(pgtest.url() if url is None else url, self.root, self.pg.schema)
        self.addCleanup(s.close)
        return s

    def client(self, stores):
        async def tokens():
            return 8192
        app = FastAPI()
        app.include_router(api.build_router(api.CampaignDeps(tenant=stores.tenant, model=lambda: None, context_tokens=tokens)))
        api.install(app)
        return TestClient(app)

    def test_it_refuses_to_start_without_a_database_or_with_files_never_imported(self):
        with self.assertRaisesRegex(server.CannotServe, "stack db add"):
            self.stores("").start()
        self.stores().start()
        self.play()
        with self.assertRaisesRegex(server.CannotServe, "--import-campaigns"):
            self.stores().start()
        importfiles.run(self.pg.engine, self.root)
        self.stores().start()

    def test_files_found_only_after_the_database_came_up_are_503(self):
        self.play()
        r = self.client(self.stores()).get("/api/v1/projects/local/campaigns")
        self.assertEqual((r.status_code, r.json()["type"]), (503, "urn:narrative-engine:problem:store-unavailable"))

    def test_started_before_the_database_it_answers_503_then_recovers(self):
        stores = self.stores()
        pgtest.stop()
        try:
            stores.start()
            c = self.client(stores)
            r = c.get("/api/v1/projects/local/worlds")
            self.assertEqual((r.status_code, r.headers["content-type"]), (503, "application/problem+json"))
            self.assertNotIn("postgres", r.text)
        finally:
            pgtest.start()
        self.assertEqual(c.get("/api/v1/projects/local/worlds").status_code, 200)
        w = c.post("/api/v1/projects/local/worlds", json={"name": "Harbor"}).json()
        self.assertEqual(c.get(f"/api/v1/projects/local/worlds/{w['id']}").json()["name"], "Harbor")

    def test_up_says_whether_the_database_answers(self):     # WHIMSY_FRONTEND_PLAN.md S-1
        self.assertFalse(self.stores("").up())
        self.assertFalse(self.stores(pgtest.url().replace(":t@", ":wrong@")).up())
        stores = self.stores()
        self.assertTrue(stores.up())
        pgtest.stop()
        try:
            self.assertFalse(stores.up())
        finally:
            pgtest.start()
        self.assertTrue(stores.up())

    def test_a_wrong_password_is_503(self):
        stores = self.stores(pgtest.url().replace(":t@", ":wrong@"))
        self.assertEqual(self.client(stores).get("/api/v1/projects/local/worlds").status_code, 503)

    def test_a_turn_rides_out_a_short_outage(self):
        camp = Campaign()
        t = self.db()
        s = t.campaigns.create(camp, WorldState())
        pgtest.stop()
        threading.Timer(2, pgtest.start).start()
        out = asyncio.run(service._store_turn(t, camp.id, [Event(type="narration")], s, 1))
        self.assertEqual(out.state_revision, 2)
        self.assertEqual(len(t.campaigns.read_events(camp.id)), 2)

    def test_a_long_outage_is_said_and_stores_nothing(self):
        camp = Campaign()
        t = self.db()
        s = t.campaigns.create(camp, WorldState())
        pgtest.stop()
        try:
            with mock.patch.object(service, "STORE_RETRY_S", 1), self.assertRaises(StoreUnavailable):
                asyncio.run(service._store_turn(t, camp.id, [Event(type="narration")], s, 1))
        finally:
            pgtest.start()
        self.assertEqual(len(t.campaigns.read_events(camp.id)), 1)


class Retry(unittest.TestCase):
    def test_a_clash_is_not_retried_and_the_loop_stays_free(self):
        calls = []

        class Slow:
            def commit(self, *a):
                calls.append(a)
                time.sleep(0.3)
                raise RevisionClash("x")

        async def go():
            ticks = 0
            task = asyncio.ensure_future(service._store_turn(mock.Mock(campaigns=Slow()), "c", [], None, 1))
            while not task.done():
                await asyncio.sleep(0.02)
                ticks += 1
            self.assertIsInstance(task.exception(), RevisionClash)
            self.assertGreater(ticks, 5)
        asyncio.run(go())
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
