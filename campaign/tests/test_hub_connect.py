"""Secrets connect when their character arrives, and newer versions are offered (jp-parent docs/spec-content-hub.md S-5).

    .venv/bin/python -m unittest campaign.tests.test_hub_connect
"""
from __future__ import annotations

import json
import unittest
from dataclasses import replace

from bifrost.hub import read, write

from campaign import hub_in, layers
from campaign.files import open_tenant
from campaign.tests.test_hub_in import HubInBase


def mark(owner):
    return {"key": "mythwarden", "value": {"owner": owner}}


class Connect(HubInBase):
    def access(self, name="Harbour"):
        w = self.world(name)
        return {e["id"]: e["access"] for e in [*w["lore"], *w["timeline"]]}

    def waiting(self, name="Harbour"):
        return self.world(name)["extra"]["hub"].get("waiting")

    def template(self, name):
        return next(t for t in self.items("templates") if t["name"] == name)

    def test_a_character_who_arrives_hears_their_secrets(self):
        self.add(era=self.era(), characters=[self.who("Ottoline Pike")])
        otto, before = self.template("Ottoline Pike")["id"], self.world()
        dry = self.add(characters=[self.who("Tam")], dry_run=True)
        self.assertEqual(dry["characters"][0]["wanted_by"], [{"world_id": before["id"], "name": "Harbour", "secrets": 2}])
        self.assertEqual(self.world(), before)
        self.add(characters=[self.who("Tam")])
        tam = self.template("Tam")["id"]
        self.assertEqual(self.access(), {"l1": [otto], "l2": [tam], "l3": [otto], "l4": [], "e1": [otto, tam]})
        self.assertEqual(self.waiting(), {"lore": {"l3": [self.ids["Wren"]]}})
        after = self.world()
        self.assertEqual(after["cast"], [otto])                               # joining is asked, hearing isn't
        self.assertGreater(after["updated_at"], before["updated_at"])         # so a page that looks sees it changed
        self.assertEqual(self.add(characters=[self.who("Tam")], dry_run=True)["characters"][0]["wanted_by"], [])
        self.add(characters=[self.who("Wren", into=[before["id"]])])
        wren = self.template("Wren")["id"]
        self.assertEqual((self.access()["l3"], self.world()["cast"], self.waiting()), ([otto, wren], [otto, wren], None))

    def test_a_character_s_own_lore_waits_too(self):
        self.add(characters=[self.who("Wren")])
        self.assertEqual(self.template("Wren")["lore"][0]["access"], [])
        self.add(characters=[self.who("Tam")])
        wren = self.template("Wren")
        self.assertEqual(wren["lore"][0]["access"], [self.template("Tam")["id"]])
        self.assertNotIn("waiting", wren["extra"]["hub"])

    def test_keeping_mine_connects_mine(self):
        mine = self.post("/templates", {"name": "Tam", "description": "Mine."}, 201).json()
        self.add(era=self.era())
        self.assertEqual(self.access()["l2"], [])                             # a name alone connects nobody
        self.add(characters=[self.who("Tam")])
        self.assertEqual(self.access()["l2"], [mine["id"]])
        self.assertEqual(self.world()["extra"]["hub"]["people"], {self.ids["Tam"]: mine["id"]})

    def test_an_entry_that_was_deleted_waits_no_more(self):
        self.add(era=self.era())
        w = self.world()
        self.at(self.base, "PUT", f"/worlds/{w['id']}", 200, {**w, "lore": [e for e in w["lore"] if e["id"] != "l2"]})
        self.add(characters=[self.who("Tam")])
        self.assertEqual(self.access()["e1"], [self.template("Tam")["id"]])
        self.assertNotIn(self.ids["Tam"], json.dumps(self.waiting()))

    def test_one_gm_s_character_leaves_the_other_s_era_waiting(self):
        self.add(era=self.era(), mark=mark("ann"))
        self.add(era=self.era(), mark=mark("bob"))
        self.add(characters=[self.who("Tam")], mark=mark("bob"))
        worlds = {w["extra"]["mythwarden"]["owner"]: w for w in self.items("worlds")}
        self.assertEqual(worlds["ann"]["lore"][1]["access"], [])
        self.assertIn("l2", worlds["ann"]["extra"]["hub"]["waiting"]["lore"])
        self.assertEqual(worlds["bob"]["lore"][1]["access"], [self.template("Tam")["id"]])
        t = open_tenant(self.root, "other")
        self.assertEqual(hub_in.connect(t), [])                               # nor when nobody in particular asks
        self.add(422, characters=[self.who("Wren")], mark={"key": "mythwarden", "value": {"world": "x"}})

    def test_an_add_that_fails_disconnects_again(self):
        from unittest import mock
        self.add(era=self.era())
        before, real = self.world(), hub_in._told
        calls = []

        def second_fails(item, ids, by_name):
            calls.append(item)
            if len(calls) == 2:
                raise hub_in.Refused("stop here")
            return real(item, ids, by_name)
        self.add(era=self.era())
        with mock.patch.object(hub_in, "_told", second_fails):
            self.add(400, characters=[self.who("Tam")])
        now = self.world()
        self.assertEqual({**now, "updated_at": ""}, {**before, "updated_at": ""})
        self.assertEqual(self.items("templates"), [])

    def test_marks_that_make_no_sense_are_left_alone(self):
        for bad in ("x", {"lore": "x"}, {"lore": {"a": "x"}}, {"lore": {"a": [1, None]}}, {"other": {"a": ["b"]}}):
            self.post("/worlds", {"name": "Odd", "extra": {"hub": {"waiting": bad, "people": 5}}}, 201)
        self.add(characters=[self.who("Tam")])
        self.assertEqual(self.at(self.base, "GET", "/hub/updates", 200).json(), {"items": []})


class Update(HubInBase):
    def version(self, name, kind, folder=None, version=2, notes="", **content):
        item = read((self.halo.path / f"items/{kind}/{self.ids[name]}/1.zip").read_bytes())
        (folder or self.halo).add(write(replace(item, manifest=replace(item.manifest, version=version, notes=notes),
                                                content={**item.content, **content})))
        return item.content

    def updates(self, query=""):
        return self.at(self.base, "GET", "/hub/updates" + query, 200).json()["items"]

    def update(self, x, status=200, **kw):
        return self.at(self.base, "POST", "/hub/update", status, {"kind": x["kind"], "id": x["id"], **kw}).json()

    def test_an_era(self):
        self.add(era=self.era(), setting={"use": "suggested"}, characters=[self.who("Ottoline Pike")])
        self.assertEqual(self.updates(), [])
        friend = self.post("/templates", {"name": "Bo"}, 201).json()["id"]
        w = self.world()
        w["lore"][1]["access"].append(friend)                                 # by hand: not an edit of the text
        w = self.at(self.base, "PUT", f"/worlds/{w['id']}", 200, {**w, "cast": [*w["cast"], friend]}).json()
        old = self.version("Harbour", "era", notes="More ice")
        lore = [{**old["lore"][0], "content": "She sold it."}, *old["lore"][1:],
                {**old["lore"][1], "id": "l9", "name": "Nine", "content": "New."}]
        self.halo.path.joinpath(f"items/era/{self.ids['Harbour']}/2.zip").unlink()
        self.version("Harbour", "era", notes="More ice", lore=lore, rules="Ice breaks.")
        found = self.updates()
        self.assertEqual([(x["kind"], x["id"], x["have"], x["newest"], x["notes"], x["edited"]) for x in found],
                         [("era", w["id"], 1, 2, "More ice", False)])
        out = self.update(found[0])
        self.assertEqual((out["version"], out["waiting"]), (2, [{"id": self.ids["Tam"], "name": "Tam", "secrets": 3},
                                                                {"id": self.ids["Wren"], "name": "Wren", "secrets": 1}]))
        now = self.world()
        same = ("id", "name", "created_at", "cast", "builds_on", "kind")
        self.assertEqual({k: now[k] for k in same}, {k: w[k] for k in same})
        self.assertEqual((now["rules"], now["lore"][0]["content"]), ("Ice breaks.", "She sold it."))
        self.assertEqual([e["id"] for e in now["lore"]], ["l1", "l2", "l3", "l4", "l9"])
        self.assertEqual(now["lore"][1]["access"], [friend])
        self.assertEqual(now["extra"]["hub"]["waiting"]["lore"]["l9"], [self.ids["Tam"]])
        self.assertEqual(self.updates(), [])
        self.update(found[0], 400)                                            # the newest already
        t = open_tenant(self.root, "other")
        layers.check(t, t.catalog.worlds.get(now["id"]))

    def test_an_edited_copy_is_not_updated(self):
        self.add(era=self.era())
        self.version("Harbour", "era", rules="Ice breaks.")
        w = self.world()
        self.at(self.base, "PUT", f"/worlds/{w['id']}", 200, {**w, "rules": "Mine."})
        found = self.updates()
        self.assertTrue(found[0]["edited"])
        self.assertIn("beside", self.update(found[0], 400)["detail"])
        self.assertEqual(self.world()["rules"], "Mine.")
        self.add(era=self.era())                                              # beside it, as said
        self.assertEqual(self.world("Harbour (2)")["rules"], "Ice breaks.")

    def test_only_the_hub_it_came_from(self):
        self.add(era=self.era())
        self.version("Harbour", "era", folder=self.public, version=9, rules="A stranger's.")
        self.assertEqual(self.updates(), [])

    def test_a_character(self):
        self.add(characters=[self.who("Ottoline Pike"), self.who("Wren")])
        otto = next(t for t in self.items("templates") if t["name"] == "Ottoline Pike")
        self.version("Ottoline Pike", "character", description="Older now.")
        out = self.update(self.updates()[0])
        now = next(t for t in self.items("templates") if t["name"] == "Ottoline Pike")
        self.assertEqual((out["id"], now["description"]), (otto["id"], "Older now."))
        for k in ("id", "image", "seed_id", "relationships", "created_at"):
            self.assertEqual(now[k], otto[k], k)
        self.at(self.base, "PUT", f"/templates/{now['id']}", 200,
                {**now, "relationships": [{**now["relationships"][0], "type": "sister"}]})
        self.version("Ottoline Pike", "character", version=3)
        self.assertTrue(self.updates()[0]["edited"])                          # a relationship is their text too

    def test_a_character_kept_as_mine_is_still_connected_after_an_update(self):
        mine = self.post("/templates", {"name": "Tam"}, 201).json()["id"]
        self.add(era=self.era(), characters=[self.who("Tam")])
        old = self.version("Harbour", "era")
        self.version("Harbour", "era", version=3, lore=[*old["lore"], {**old["lore"][1], "id": "l9", "name": "Nine"}])
        self.update(self.updates()[0])
        w = self.world()
        self.assertEqual([e["access"] for e in w["lore"] if e["id"] in ("l2", "l9")], [[mine], [mine]])
        self.assertNotIn(self.ids["Tam"], json.dumps(w["extra"]["hub"].get("waiting")))

    def test_marks(self):
        self.add(characters=[self.who("Tam")], mark=mark("ann"))
        self.version("Tam", "character", description="Older now.")
        self.assertEqual((self.updates(), self.updates("?owner=bob")), ([], []))
        x = self.updates("?owner=ann")[0]
        self.update(x, 404)
        self.update(x, 404, mark=mark("bob"))
        self.update(x, mark=mark("ann"))
        t = self.items("templates")[0]
        self.assertEqual((t["description"], t["extra"]["mythwarden"]), ("Older now.", {"owner": "ann"}))

    def test_what_is_published_from_a_copy_stays_so(self):
        self.add(characters=[self.who("Tam")])
        tam = self.items("templates")[0]["id"]
        from campaign.tests.test_hub_out import ABOUT
        mine = read(self.at(self.base, "POST", f"/templates/{tam}/hub-item", 200, ABOUT).content).manifest.id
        self.version("Tam", "character", description="Older now.")
        self.update(self.updates()[0])
        again = read(self.at(self.base, "POST", f"/templates/{tam}/hub-item", 200, ABOUT).content).manifest
        self.assertEqual((again.id, again.version), (mine, 2))


if __name__ == "__main__":
    unittest.main()
