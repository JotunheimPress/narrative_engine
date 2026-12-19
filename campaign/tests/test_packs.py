"""Adventure packs as things of their own (ADVENTURE_PACKS_PLAN.md S-2, S-3): imports tagged and listed, and an
import deleted as one.

    .venv/bin/python -m unittest campaign.tests.test_packs
"""
from __future__ import annotations

import time
import unittest
from datetime import timedelta

from campaign import adventure as adv
from campaign import service
from chat import service as chat_service
from chat.models import ChatCreate
from campaign import packs
from campaign.files import open_tenant  # noqa: F401 - test_on_pg patches each module's
from campaign.models import Scenario, Template, World
from campaign.tests import test_adventure as ta
from campaign.tests import test_api

COMPANION_PACK = ta.COMPANION_PACK


class Packs(ta.Base):
    made_here = ta.Export.made_here
    unzip = ta.Export.unzip

    def shared(self, persona=True):
        """A pack made here, exported, as bytes."""
        *_, sc = self.made_here()
        adv.set_pack(self.t, sc.id, "The Lantern Run", "A night on the harbor.", persona=persona)
        return adv.export_scenario(self.t, sc.id)[0]

    def bring_in(self, data):
        return adv.import_pack(self.t, adv.read_pack(data))


class Tagged(Packs):
    def test_every_item_an_import_brings_names_it(self):
        r = self.bring_in(self.shared())
        items = [self.cat.worlds.get(r["world_id"]), self.cat.scenarios.get(r["scenario_id"]),
                 self.cat.players.get(r["player_id"]), *map(self.cat.templates.get, r["template_ids"])]
        self.assertEqual({packs.import_of(i) for i in items}, {r["import_id"]})
        world = packs.tag(items[0])
        self.assertEqual((world["name"], world["about"]), ("The Lantern Run", "A night on the harbor."))
        self.assertTrue(world["imported_at"])

    def test_the_tag_never_leaves_in_an_export(self):
        r = self.bring_in(self.shared())
        f = self.unzip(adv.export_scenario(self.t, r["scenario_id"], player=True)[0])
        self.assertNotIn(adv.KEY, str(f))

    def test_listed_made_and_imported(self):
        data = self.shared()
        one, two = self.bring_in(data), self.bring_in(data)
        made = packs.made(self.t)
        self.assertEqual([(m["pack"]["name"], m["world"], m["persona_name"]) for m in made],
                         [("The Lantern Run", "Lantern Harbor", "Wren Hale")])
        rows = packs.imported(self.t)
        self.assertEqual({r["import_id"] for r in rows}, {one["import_id"], two["import_id"]})   # two copies, two rows
        row = next(r for r in rows if r["import_id"] == one["import_id"])
        self.assertEqual((row["name"], row["about"], row["scenario_id"], row["player_id"], row["counts"]),
                         ("The Lantern Run", "A night on the harbor.", one["scenario_id"], one["player_id"],
                          {"characters": 3, "persona": 1}))
        self.assertEqual(row["pack_id"], made[0]["pack"]["pack_id"])

    def test_a_pack_without_its_persona_and_one_whose_persona_is_gone(self):
        r = self.bring_in(self.shared(persona=False))
        row = next(x for x in packs.imported(self.t) if x["import_id"] == r["import_id"])
        self.assertEqual((row["player_id"], row["counts"]["persona"]), ("", 0))
        wren = self.cat.players.list()[0]
        self.cat.players.delete(wren.id)
        sc = self.cat.scenarios.get(packs.made(self.t)[0]["scenario_id"])
        self.cat.scenarios.save(sc.model_copy(update={"pack": sc.pack.model_copy(update={"persona": True})}))
        self.assertEqual(packs.made(self.t)[0]["persona_name"], "")

    def test_an_import_from_before_the_tags_is_listed_by_its_world(self):
        r = adv.import_pack(self.t, adv.read_pack(COMPANION_PACK.read_bytes()))
        for kind, coll in (("scenario", self.cat.scenarios), ("player", self.cat.players)):
            item = coll.get(r[f"{kind}_id"])
            coll.save(item.model_copy(update={"extra": {k: v for k, v in item.extra.items() if k != adv.KEY}}))
        for tid in r["template_ids"]:
            t = self.cat.templates.get(tid)
            self.cat.templates.save(t.model_copy(update={"extra": {k: v for k, v in t.extra.items() if k != adv.KEY}}))
        w = self.cat.worlds.get(r["world_id"])
        self.cat.worlds.save(w.model_copy(update={"extra": {adv.KEY: {"pack_id": "old-style-pack"}}}))
        self.cat.worlds.save(World(name="Mine"))                              # not a pack
        [row] = packs.imported(self.t)
        self.assertEqual((row["import_id"], row["name"], row["scenario_id"], row["player_id"]),
                         ("w-" + w.id, "Harbor", r["scenario_id"], r["player_id"]))
        self.assertEqual(row["counts"], {"characters": 3, "persona": 1})


class Deleted(Packs):
    """S-3: an import deleted as one (D-4, D-5, D-6)."""

    def setUp(self):
        super().setUp()
        self.r = self.bring_in(self.shared())
        self.made = {x.id for coll in (self.cat.worlds, self.cat.scenarios, self.cat.players, self.cat.templates)
                     for x in coll.list() if not packs.import_of(x)}           # the sharer's own, in the same project

    def names(self, rows):
        return sorted(x["name"] for x in rows)

    def left(self):
        return {x.id for coll in (self.cat.worlds, self.cat.scenarios, self.cat.players, self.cat.templates)
                for x in coll.list()} - self.made

    def test_a_dry_run_lists_everything_and_changes_nothing(self):
        camp = service.start(self.t, self.r["world_id"], self.r["player_id"], self.r["scenario_id"], "My run")
        before = self.left()
        got = packs.delete_import(self.t, self.r["import_id"], dry_run=True)
        d = got["delete"]
        self.assertEqual(([c["name"] for c in d["campaigns"]], d["world"]["name"], self.names(d["scenarios"]),
                          self.names(d["characters"]), self.names(d["personas"])),
                         (["My run"], "Lantern Harbor (2)", ["Arrival"], ["Jory Pike", "Mara Vell", "Old Tom"],
                          ["Wren Hale"]))
        self.assertEqual((got["keep"], got["done"], got["failed"]), ([], False, []))
        self.assertEqual(self.left(), before)
        self.assertIsNotNone(self.t.campaigns.load_campaign(camp.campaign.id))

    def test_it_goes_with_its_campaigns_and_nothing_else(self):
        camp = service.start(self.t, self.r["world_id"], self.r["player_id"], self.r["scenario_id"])
        got = packs.delete_import(self.t, self.r["import_id"])
        self.assertEqual((got["done"], got["failed"]), (True, []))
        self.assertEqual(self.left(), set())
        self.assertIsNone(self.t.campaigns.load_campaign(camp.campaign.id))
        self.assertEqual(len(self.cat.templates.list()), 3)                    # the sharer's own stay
        self.assertEqual(packs.imported(self.t), [])
        with self.assertRaises(packs.NotFound):
            packs.delete_import(self.t, self.r["import_id"])

    def test_what_is_used_outside_it_is_kept_with_the_reason(self):
        ids = {self.cat.templates.get(i).name: i for i in self.r["template_ids"]}
        mine = self.cat.worlds.save(World(name="My world", cast=[ids["Old Tom"]]))
        side = self.cat.scenarios.save(Scenario(name="Side story", world_id=mine.id, members=[ids["Jory Pike"]]))
        chat_service.create(self.t, ChatCreate(template_id=ids["Mara Vell"], player_id=self.r["player_id"]))
        got = packs.delete_import(self.t, self.r["import_id"])
        self.assertEqual(sorted((k["kind"], k["name"], k["reason"]) for k in got["keep"]),
                         [("character", "Jory Pike", "in your scenario Side story"),
                          ("character", "Mara Vell", "has chats"),
                          ("character", "Old Tom", "in another world's cast"),
                          ("persona", "Wren Hale", "has chats")])
        self.assertEqual(self.left(), {ids["Old Tom"], ids["Jory Pike"], ids["Mara Vell"], self.r["player_id"],
                                       mine.id, side.id})
        self.assertTrue(got["done"])
        kept = [self.cat.templates.get(ids["Old Tom"]), self.cat.players.get(self.r["player_id"])]
        self.assertEqual([packs.import_of(x) for x in kept], ["", ""])          # now simply the project's
        self.assertNotIn(adv.KEY, kept[0].extra)
        with self.assertRaises(packs.NotFound):                                # the pack is gone
            packs.delete_import(self.t, self.r["import_id"])

    def test_a_scenario_chat_keeps_its_scenario_and_world(self):
        jory = next(i for i in self.r["template_ids"] if self.cat.templates.get(i).name == "Jory Pike")
        chat_service.create(self.t, ChatCreate(template_id=jory, player_id=self.r["player_id"],
                                               scenario_id=self.r["scenario_id"]))
        got = packs.delete_import(self.t, self.r["import_id"])
        reasons = {(k["kind"], k["name"]): k["reason"] for k in got["keep"]}
        self.assertEqual(reasons[("scenario", "Arrival")], "has chats")
        self.assertEqual(reasons[("world", "Lantern Harbor (2)")], "has Arrival, which is kept")
        self.assertIsNotNone(self.cat.scenarios.get(self.r["scenario_id"]))
        self.assertTrue(got["done"])
        self.assertEqual(packs.imported(self.t), [])

    def test_a_campaign_of_your_own_keeps_a_character_it_uses(self):
        tom = next(i for i in self.r["template_ids"] if self.cat.templates.get(i).name == "Old Tom")
        mine = self.cat.worlds.save(World(name="My world", cast=[tom]))
        service.start(self.t, mine.id, self.r["player_id"], None, "Mine")
        self.assertIn(tom, {m.template_id for c in self.t.campaigns.list_campaigns()
                            for m in self.t.campaigns.load_state(c.id).cast.values()})
        got = packs.delete_import(self.t, self.r["import_id"], dry_run=True)
        self.assertEqual({k["name"]: k["reason"] for k in got["keep"]}["Old Tom"], "in your campaign Mine")

    def test_a_failure_leaves_what_is_kept_in_the_pack_until_it_finishes(self):
        ids = {self.cat.templates.get(i).name: i for i in self.r["template_ids"]}
        self.cat.worlds.save(World(name="My world", cast=[ids["Old Tom"]]))
        real, calls = self.cat.scenarios.delete, []
        self.cat.scenarios.delete = lambda i: calls.append(i) or (_ for _ in ()).throw(RuntimeError("busy"))
        got = packs.delete_import(self.t, self.r["import_id"])
        self.assertFalse(got["done"])
        self.assertEqual(packs.import_of(self.cat.templates.get(ids["Old Tom"])), self.r["import_id"])
        self.assertEqual([r["import_id"] for r in packs.imported(self.t)], [self.r["import_id"]])
        self.cat.scenarios.delete = real
        self.assertTrue(packs.delete_import(self.t, self.r["import_id"])["done"])
        self.assertEqual(packs.import_of(self.cat.templates.get(ids["Old Tom"])), "")

    def test_a_scenario_of_your_own_in_its_world_keeps_the_world_and_its_cast(self):
        own = self.cat.scenarios.save(Scenario(name="My sequel", world_id=self.r["world_id"]))
        before = {k["name"]: k["reason"] for k in packs.delete_import(self.t, self.r["import_id"], dry_run=True)["keep"]}
        self.assertEqual((before["Lantern Harbor (2)"], before["Old Tom"]),
                         ("in your scenario My sequel", "in Lantern Harbor (2), which is kept"))
        mine = service.start(self.t, self.r["world_id"], self.r["player_id"], own.id, "Sequel run")
        pack_run = service.start(self.t, self.r["world_id"], self.r["player_id"], self.r["scenario_id"], "Pack run")
        got = packs.delete_import(self.t, self.r["import_id"])
        reasons = {k["name"]: k["reason"] for k in got["keep"]}
        self.assertEqual(reasons["Lantern Harbor (2)"], "in your campaign Sequel run")
        self.assertEqual(reasons["Wren Hale"], "in your campaign Sequel run")
        self.assertEqual(reasons["Old Tom"], "in your campaign Sequel run")      # the more exact reason wins
        self.assertIsNone(self.t.campaigns.load_campaign(pack_run.campaign.id))
        self.assertIsNotNone(self.t.campaigns.load_campaign(mine.campaign.id))
        self.assertIsNone(self.cat.scenarios.get(self.r["scenario_id"]))
        self.assertIsNotNone(self.cat.worlds.get(self.r["world_id"]))
        self.assertEqual(packs.imported(self.t), [])                           # its world is yours now

    def test_a_failure_partway_is_reported_and_a_second_call_finishes(self):
        real = self.cat.templates.delete
        calls = []

        def flaky(item_id):
            calls.append(item_id)
            if len(calls) == 1:
                raise RuntimeError("database went away")
            return real(item_id)
        self.cat.templates.delete = flaky
        got = packs.delete_import(self.t, self.r["import_id"])
        self.assertEqual((got["done"], [f["kind"] for f in got["failed"]]), (False, ["character"]))
        self.assertEqual(got["failed"][0]["error"], "database went away")
        again = packs.delete_import(self.t, self.r["import_id"])
        self.assertEqual((again["done"], again["failed"]), (True, []))
        self.assertEqual(self.left(), set())

    def test_items_already_deleted_by_hand(self):
        service.delete_template(self.t, self.r["template_ids"][0])
        self.cat.scenarios.delete(self.r["scenario_id"])
        got = packs.delete_import(self.t, self.r["import_id"])
        self.assertTrue(got["done"])
        self.assertEqual((len(got["delete"]["characters"]), got["delete"]["scenarios"]), (2, []))
        self.assertEqual(self.left(), set())

    def test_an_import_from_before_the_tags(self):
        r = adv.import_pack(self.t, adv.read_pack(COMPANION_PACK.read_bytes()))
        for coll in (self.cat.scenarios, self.cat.players, self.cat.templates):
            for x in coll.list():
                if packs.import_of(x) == r["import_id"]:
                    coll.save(x.model_copy(update={"extra": {k: v for k, v in x.extra.items() if k != adv.KEY}}))
        w = self.cat.worlds.get(r["world_id"])
        self.cat.worlds.save(w.model_copy(update={"extra": {adv.KEY: {"pack_id": "old-style-pack"}}}))
        tomorrow = (packs._when(w.created_at) + timedelta(days=1)).isoformat()
        later = self.cat.scenarios.save(Scenario(name="Added later", world_id=w.id, created_at=tomorrow))
        mine = self.cat.templates.save(Template(name="My own", created_at=tomorrow))
        made = self.cat.scenarios.get(r["scenario_id"])
        self.cat.scenarios.save(made.model_copy(update={"cast": [*made.cast, mine.id]}))
        got = packs.delete_import(self.t, "w-" + w.id, dry_run=True)         # what the user added since is theirs
        self.assertEqual(self.names(got["delete"]["scenarios"]), ["Arrival"])
        self.assertIsNone(got["delete"]["world"])
        self.assertEqual({k["name"]: k["reason"] for k in got["keep"]}[w.name],
                         "in your scenario Added later")
        self.assertNotIn("My own", self.names(got["delete"]["characters"]) + [k["name"] for k in got["keep"]])
        self.cat.scenarios.delete(later.id)
        got = packs.delete_import(self.t, "w-" + w.id, dry_run=True)
        self.assertEqual((self.names(got["delete"]["characters"]), self.names(got["delete"]["personas"])),
                         (["Late Joiner", "Mara", "Tom"], ["Wren Hale"]))
        self.assertTrue(packs.delete_import(self.t, "w-" + w.id)["done"])
        self.assertIsNotNone(self.cat.templates.get(mine.id))
        self.assertIsNone(self.cat.worlds.get(w.id))
        self.assertIsNone(self.cat.players.get(r["player_id"]))
        for bad in ("w-" + w.id, "w-nope", "nope"):
            with self.assertRaises(packs.NotFound):
                packs.delete_import(self.t, bad)

    def test_a_large_library_is_quick(self):
        for n in range(100):
            w = self.cat.worlds.save(World(name=f"W{n}"))
            self.cat.scenarios.save(Scenario(name=f"S{n}", world_id=w.id))
            self.cat.templates.save(Template(name=f"T{n}"))
        start = time.monotonic()
        packs.delete_import(self.t, self.r["import_id"], dry_run=True)
        self.assertLess(time.monotonic() - start, 1.0)


class Api(test_api.ApiBase):
    def test_the_list_over_http(self):
        r = self.c.post(f"{self.base}/imports/adventure", content=COMPANION_PACK.read_bytes(),
                        headers={"content-type": "application/zip"})
        self.assertTrue(r.json()["import_id"])
        got = self.c.get(f"{self.base}/packs").json()
        self.assertEqual((got["made"], [x["import_id"] for x in got["imported"]]), ([], [r.json()["import_id"]]))
        url = f"{self.base}/imports/adventure/{r.json()['import_id']}"
        dry = self.c.delete(url + "?dry_run=true").json()
        self.assertEqual((dry["delete"]["world"]["name"], dry["done"]), ("Harbor", False))
        self.assertTrue(self.c.delete(url).json()["done"])
        self.assertEqual(self.c.delete(url).status_code, 404)
        self.assertEqual(self.c.get(f"{self.base}/packs").json()["imported"], [])

    def test_an_edit_that_doesnt_send_extra_keeps_an_item_in_its_pack(self):
        r = self.c.post(f"{self.base}/imports/adventure", content=COMPANION_PACK.read_bytes(),
                        headers={"content-type": "application/zip"}).json()
        url = f"{self.base}/worlds/{r['world_id']}"
        w = self.c.get(url).json()
        body = {**w, "name": "Renamed", "extra": {"note": "mine"}}
        self.assertEqual(self.c.put(url, json=body).status_code, 200)
        got = self.c.get(url).json()
        self.assertEqual((got["name"], got["extra"]["note"]), ("Renamed", "mine"))
        self.assertEqual([x["import_id"] for x in self.c.get(f"{self.base}/packs").json()["imported"]],
                         [r["import_id"]])


if __name__ == "__main__":
    unittest.main()
