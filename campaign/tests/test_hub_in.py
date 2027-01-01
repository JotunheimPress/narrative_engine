"""Adding from a content hub (jp-parent docs/spec-content-hub.md S-4): what was picked, and nothing else.

One project publishes into a folder, and another adds from it.

    .venv/bin/python -m unittest campaign.tests.test_hub_in
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from bifrost.hub import Folder, Item, Manifest, read, write

from campaign import hub_in, layers, narrator, service
from campaign.files import open_tenant
from campaign.tests.test_adventure import png
from campaign.tests.test_api import ApiBase
from campaign.tests.test_hub_out import ABOUT

HERS, HIS, THEIRS, EVENT = "HERS-7z1", "HIS-7z1", "THEIRS-7z1", "EVENT-7z1"      # secrets; "z" is in no id
RULE = "RULE-7z1"                                                                # the setting's


class HubInBase(ApiBase):
    """`self.ids`: name -> hub id. The hub has one setting, one era of it and its three characters."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.halo, self.public = (Folder(n, Path(tmp.name) / n) for n in ("Halo", "Public"))
        for f in (self.halo, self.public):
            f.path.mkdir()
        env = mock.patch.dict(os.environ, {"HUB_SOURCES": json.dumps(
            [{"name": f.name, "path": str(f.path)} for f in (self.halo, self.public)])})
        env.start()
        self.addCleanup(env.stop)
        super().setUp()
        self.author, self.base = self.base, "/api/v1/projects/other"
        self.publish()

    def at(self, base, method, path, status, body=None):
        r = self.c.request(method, base + path, json=body)
        self.assertEqual(r.status_code, status, r.text)
        return r

    def publish(self):
        def make(path, body):
            return self.at(self.author, "POST", path, 201, body).json()["id"]
        otto = make("/templates", {"name": "Ottoline Pike", "description": "A ferrywoman.", "image": png()})
        tam = make("/templates", {"name": "Tam"})
        wren = make("/templates", {"name": "Wren", "seed_id": "wren", "lore": [
            {"id": "own", "name": "Her map", "content": "It is wrong.", "visibility": "restricted", "access": [tam]}]})
        t = self.at(self.author, "GET", f"/templates/{otto}", 200).json()
        self.at(self.author, "PUT", f"/templates/{otto}", 200,
                {**t, "relationships": [{"character_id": "wren", "type": "aunt"}]})
        setting = make("/worlds", {"name": "Saltmarch", "kind": "setting", "rules": RULE})
        era = make("/worlds", {
            "name": "Harbour", "builds_on": setting, "starts": "1890-01-01", "cast": [otto, tam],
            "lore": [{"id": "l1", "name": "One", "content": HERS, "visibility": "restricted", "access": [otto], "constant": True},
                     {"id": "l2", "name": "Two", "content": HIS, "visibility": "restricted", "access": [tam], "constant": True},
                     {"id": "l3", "name": "Three", "content": THEIRS, "visibility": "restricted", "constant": True,
                      "access": [otto, wren]},
                     {"id": "l4", "name": "Four", "content": "The tide is late.", "constant": True}],
            "timeline": [{"id": "e1", "name": "The thaw", "on": "1890-01-05", "what": EVENT, "access": [tam, otto]}]})
        self.ids = {}
        for path, i in (("worlds", era), ("worlds", setting), ("templates", otto), ("templates", tam), ("templates", wren)):
            x = self.halo.add(self.at(self.author, "POST", f"/{path}/{i}/hub-item", 200, ABOUT).content)
            self.ids[x.manifest.name] = x.manifest.id

    def add(self, status=200, **body):
        return self.at(self.base, "POST", "/hub/add", status, body).json()

    def items(self, kind):
        return self.c.get(f"{self.base}/{kind}").json()["items"]

    def everything(self):
        return {k: self.items(k) for k in ("worlds", "templates", "players", "scenarios")}

    def era(self, **kw):
        return {"id": self.ids["Harbour"], **kw}

    def who(self, name, **kw):
        return {"id": self.ids[name], **kw}

    def world(self, name="Harbour"):
        return next(w for w in self.items("worlds") if w["name"] == name)


class Browse(HubInBase):
    def test_the_list_and_a_problem(self):
        bad = self.public.path / "items/era/x-00000000/1.zip"
        bad.parent.mkdir(parents=True)
        bad.write_bytes(b"x")
        got = self.at(self.base, "GET", "/hub/items", 200).json()
        self.assertEqual(sorted(x["name"] for x in got["items"]), ["Harbour", "Ottoline Pike", "Saltmarch", "Tam", "Wren"])
        self.assertEqual([p["source"] for p in got["problems"]], ["Public"])
        only = self.at(self.base, "GET", "/hub/items?kind=character", 200).json()["items"]
        self.assertEqual({x["kind"] for x in only}, {"character"})
        self.assertNotIn("7z1", json.dumps(got))

    def test_the_preview_tells_no_secrets(self):
        url = f"/hub/items/era/{self.ids['Harbour']}"
        got = self.at(self.base, "GET", url, 200).json()
        self.assertEqual(got["counts"], {"lore": 4, "secrets": 3, "events": 1, "characters": 3})
        text = json.dumps(got)
        for word in ("7z1", "The thaw", "Three", "tide is late"):
            self.assertNotIn(word, text)
        full = json.dumps(self.at(self.base, "GET", url + "?full=true", 200).json())
        for word in (HERS, HIS, THEIRS, EVENT):
            self.assertIn(word, full)
        otto = self.at(self.base, "GET", f"/hub/items/character/{self.ids['Ottoline Pike']}", 200).json()
        self.assertEqual((otto["picture"], otto["source"]), (True, "Halo"))
        self.at(self.base, "GET", "/hub/items/era/nope-00000000", 404)


class Add(HubInBase):
    # ---- one era, one of its characters ----
    def test_only_what_was_picked(self):
        out = self.add(era=self.era(), setting={"use": "none"}, characters=[self.who("Ottoline Pike")])
        self.assertEqual([t["name"] for t in self.items("templates")], ["Ottoline Pike"])
        self.assertEqual([w["name"] for w in self.items("worlds")], ["Harbour"])
        self.assertIsNone(out["setting"])
        w, otto = self.world(), self.items("templates")[0]
        self.assertEqual((w["cast"], w["builds_on"], w["kind"], w["starts"]), ([otto["id"]], "", "world", "1890-01-01"))
        self.assertEqual({e["id"]: e["access"] for e in w["lore"]},
                         {"l1": [otto["id"]], "l2": [], "l3": [otto["id"]], "l4": []})
        self.assertEqual(w["timeline"][0]["access"], [otto["id"]])
        tam, wren = self.ids["Tam"], self.ids["Wren"]
        hub = w["extra"]["hub"]
        self.assertEqual(hub["waiting"], {"lore": {"l2": [tam], "l3": [wren]}, "timeline": {"e1": [tam]}})
        self.assertEqual((hub["id"], hub["version"], hub["source"]), (self.ids["Harbour"], 1, "Halo"))
        self.assertEqual({x["name"]: x["secrets"] for x in out["waiting"]}, {"Tam": 2, "Wren": 1})
        self.assertTrue(otto["image"])
        self.assertEqual(otto["extra"]["hub"]["id"], self.ids["Ottoline Pike"])

    def test_waiting_secrets_reach_the_narrator_and_nobody_else(self):
        self.add(era=self.era(), setting={"use": "none"}, characters=[self.who("Ottoline Pike")])
        stranger = self.post("/templates", {"name": "Bo"}, 201).json()
        w = self.world()
        self.c.put(f"{self.base}/worlds/{w['id']}", json={**w, "cast": [*w["cast"], stranger["id"]]})
        player = self.post("/players", {"name": "Eli"}, 201).json()
        t = open_tenant(self.root, "other")
        cid = service.start(t, w["id"], player["id"]).campaign.id
        p = service.load(t, cid)
        scene = service.scene_for(p, t, "I look around.")

        def text(c):
            return "\n".join(m["content"] for m in c.messages)
        told = text(narrator.compile_turn(scene, 16384))
        for secret in (HERS, HIS, THEIRS):
            self.assertIn(secret, told)
        core = {m.display_name: text(narrator.compile_core(scene, m, 16384)) for m in p.state.cast.values() if m.template_id}
        self.assertEqual(set(core) & {"Ottoline Pike", "Bo"}, {"Ottoline Pike", "Bo"})
        self.assertIn(HERS, core["Ottoline Pike"])
        self.assertIn(THEIRS, core["Ottoline Pike"])
        self.assertNotIn(HIS, core["Ottoline Pike"])
        for secret in (HERS, HIS, THEIRS, EVENT):
            self.assertNotIn(secret, core["Bo"])
            view = self.c.get(f"{self.base}/campaigns/{cid}/player-view?player_id={player['id']}")
            self.assertEqual(view.status_code, 200, view.text)
            self.assertNotIn(secret, view.text)
        self.assertNotIn(RULE, told)                                    # the setting wasn't taken

    def test_it_still_waits_after_an_edit_in_a_page(self):
        self.add(era=self.era(), setting={"use": "none"})
        w = self.world()
        waiting = w["extra"]["hub"]["waiting"]
        self.assertEqual(len(waiting["lore"]), 3)
        body = {k: v for k, v in w.items() if k != "extra"}
        self.at(self.base, "PUT", f"/worlds/{w['id']}", 200, {**body, "rules": "Mine."})
        self.assertEqual(self.world()["extra"]["hub"]["waiting"], waiting)

    # ---- the setting ----
    def test_the_setting_is_a_choice(self):
        mine = self.post("/worlds", {"name": "My own", "kind": "setting"}, 201).json()
        self.assertIsNone(self.add(era=self.era())["setting"])                              # not named: none
        self.assertEqual(self.add(era=self.era(), setting={"use": "mine", "world_id": mine["id"]})["setting"]["how"], "mine")
        first = self.add(era=self.era(), setting={"use": "suggested"})["setting"]
        again = self.add(era=self.era(), setting={"use": "suggested"})["setting"]
        self.assertEqual((first["how"], again["how"]), ("added", "here"))
        self.assertEqual(first["world_id"], again["world_id"])
        builds = {w["name"]: w["builds_on"] for w in self.items("worlds") if w["kind"] == "world"}
        self.assertEqual(builds, {"Harbour": "", "Harbour (2)": mine["id"], "Harbour (3)": first["world_id"],
                                  "Harbour (4)": first["world_id"]})
        t = open_tenant(self.root, "other")
        whole = layers.composed(t, t.catalog.worlds.get(self.world("Harbour (3)")["id"]))
        self.assertIn(RULE, whole.rules)
        era = self.world()
        self.add(400, era=self.era(), setting={"use": "mine", "world_id": era["id"]})        # a world isn't one
        self.add(400, era=self.era(), setting={"use": "mine", "world_id": "nope"})

    def test_a_setting_or_characters_alone(self):
        out = self.add(setting={"use": "suggested", "id": self.ids["Saltmarch"]})
        self.assertEqual((out["era"], out["setting"]["how"], [w["kind"] for w in self.items("worlds")]),
                         (None, "added", ["setting"]))
        out = self.add(characters=[self.who("Tam"), self.who("Wren")])
        self.assertEqual([c["how"] for c in out["characters"]], ["added", "added"])
        self.assertEqual(len(self.items("worlds")), 1)
        wren = next(t for t in self.items("templates") if t["name"] == "Wren")
        tam = next(t for t in self.items("templates") if t["name"] == "Tam")
        self.assertEqual(wren["lore"][0]["access"], [tam["id"]])
        self.add(400)
        self.add(400, setting={"use": "none"})

    def test_a_suggestion_that_is_nowhere_does_not_block(self):
        (self.halo.path / f"items/setting/{self.ids['Saltmarch']}/1.zip").unlink()
        self.add(404, era=self.era(), setting={"use": "suggested"})
        self.assertEqual(self.items("worlds"), [])
        self.add(era=self.era(), setting={"use": "none"})

    # ---- casts ----
    def test_casts(self):
        quay = self.post("/worlds", {"name": "Quay"}, 201).json()
        out = self.add(era=self.era(), characters=[
            self.who("Tam", into=[quay["id"]]), self.who("Wren"), self.who("Ottoline Pike")])
        ids = {t["name"]: t["id"] for t in self.items("templates")}
        self.assertEqual(self.world()["cast"], [ids["Tam"], ids["Ottoline Pike"]])        # Wren only knows of it
        self.assertEqual(self.world("Quay")["cast"], [ids["Tam"]])
        self.assertEqual({c["name"]: c["in_era"] for c in out["characters"]},
                         {"Tam": True, "Wren": False, "Ottoline Pike": True})
        self.assertNotIn("waiting", self.world()["extra"]["hub"])
        self.add(era=self.era(), characters=[self.who("Wren", into=["era"])])
        self.assertEqual(self.world("Harbour (2)")["cast"], [ids["Wren"]])
        self.assertEqual(len(self.items("templates")), 3)                                 # kept, not twice
        self.add(400, characters=[self.who("Tam", into=["nope"])])
        self.add(400, characters=[self.who("Tam"), self.who("Tam")])

    def test_relationships_find_each_other(self):
        self.add(era=self.era(), characters=[self.who("Ottoline Pike"), self.who("Wren", into=["era"])])
        player = self.post("/players", {"name": "Eli"}, 201).json()
        t = open_tenant(self.root, "other")
        p = service.start(t, self.world()["id"], player["id"])
        by = {m.display_name: m.id for m in p.state.cast.values()}
        self.assertEqual(p.state.edge(by["Ottoline Pike"], by["Wren"]).relation, "aunt")

    # ---- a name that is taken ----
    def test_a_name_that_is_taken(self):
        mine = self.post("/templates", {"name": "ottoline  pike", "description": "Mine."}, 201).json()
        pick = self.who("Ottoline Pike")
        out = self.add(era=self.era(), characters=[pick])
        self.assertEqual((out["characters"][0]["how"], out["characters"][0]["here"]["by"]), ("kept", "name"))
        self.assertEqual([t["description"] for t in self.items("templates")], ["Mine."])
        self.assertEqual(self.world()["lore"][0]["access"], [mine["id"]])                  # hers are mine's now
        out = self.add(characters=[{**pick, "name_taken": "beside"}])
        self.assertEqual((out["characters"][0]["how"], len(self.items("templates"))), ("added", 2))

    def test_replace_keeps_the_id(self):
        mine = self.post("/templates", {"name": "Ottoline Pike", "description": "Mine.", "seed_id": "otto"}, 201).json()
        cast = self.post("/worlds", {"name": "Quay", "cast": [mine["id"]]}, 201).json()["cast"]
        out = self.add(characters=[self.who("Ottoline Pike", name_taken="replace")])
        self.assertEqual(out["characters"][0]["how"], "replaced")
        now = self.items("templates")
        self.assertEqual([(t["id"], t["description"], t["seed_id"]) for t in now], [(mine["id"], "A ferrywoman.", "otto")])
        self.assertEqual(self.world("Quay")["cast"], cast)
        self.assertEqual(now[0]["extra"]["hub"]["id"], self.ids["Ottoline Pike"])

    def test_who_is_here_already_by_hub_id_hears_an_era_s_secrets(self):
        self.add(characters=[self.who("Tam")])
        tam = self.items("templates")[0]
        out = self.add(era=self.era())
        self.assertEqual({x["name"] for x in out["waiting"]}, {"Ottoline Pike", "Wren"})
        w = self.world()
        self.assertEqual((w["cast"], w["lore"][1]["access"]), ([], [tam["id"]]))            # connected, not cast

    # ---- several people in one project ----
    def test_marks_keep_people_apart(self):
        def mark(owner):
            return {"key": "mythwarden", "value": {"owner": owner}}
        self.add(characters=[self.who("Tam")], mark=mark("ann"))
        out = self.add(era=self.era(), setting={"use": "suggested"}, characters=[self.who("Tam")], mark=mark("bob"))
        self.assertEqual((out["characters"][0]["how"], out["characters"][0]["here"]), ("added", None))
        self.assertEqual(out["era"]["name"], "Harbour")
        self.assertEqual({x["extra"]["mythwarden"]["owner"] for x in self.items("worlds")}, {"bob"})
        ann, bob = (next(t["id"] for t in self.items("templates") if t["extra"]["mythwarden"]["owner"] == o) for o in ("ann", "bob"))
        self.assertEqual(self.world()["lore"][1]["access"], [bob])
        self.assertNotEqual(ann, bob)
        self.assertEqual(self.add(characters=[self.who("Tam")], mark=mark("ann"))["characters"][0]["how"], "kept")
        self.assertEqual(self.add(characters=[self.who("Tam")], dry_run=True)["characters"][0]["here"], None)
        self.add(400, characters=[self.who("Wren", into=[self.world()["id"]])], mark=mark("ann"))
        self.add(422, characters=[self.who("Tam")], mark={"key": "hub", "value": {"id": "x"}})

    # ---- a dry run, and a failure ----
    def test_a_dry_run_writes_nothing_and_says_the_same(self):
        self.post("/templates", {"name": "Tam"}, 201)
        before = self.everything()
        body = dict(era=self.era(), setting={"use": "suggested"}, characters=[self.who("Tam"), self.who("Ottoline Pike")])
        dry = self.add(**body, dry_run=True)
        self.assertEqual(self.everything(), before)
        done = self.add(**body)

        def plain(d):
            d = json.loads(json.dumps(d))
            for x in (d, d["era"], d["setting"], *d["characters"]):
                x.pop("dry_run", None), x.pop("world_id", None), x.pop("template_id", None)
            return d
        self.assertEqual(plain(dry), plain(done))
        self.assertEqual([c["how"] for c in dry["characters"]], ["kept", "added"])

    def test_a_failure_takes_everything_back(self):
        self.post("/templates", {"name": "Tam", "description": "Mine."}, 201)
        quay = self.post("/worlds", {"name": "Quay"}, 201).json()

        def plain(d):
            return {k: [{a: b for a, b in x.items() if a != "updated_at"} for x in v] for k, v in d.items()}
        before = plain(self.everything())
        body = dict(era=self.era(), setting={"use": "suggested"}, characters=[
            self.who("Tam", name_taken="replace", into=[quay["id"]]), self.who("Ottoline Pike")])
        real = layers.check
        for fail_at in (1, 2):
            calls = []

            def check(tenant, world):
                calls.append(world)
                if len(calls) == fail_at:
                    raise hub_in.Refused("stop here")
                return real(tenant, world)
            with mock.patch.object(layers, "check", check):
                self.add(400, **body)
            self.assertEqual(plain(self.everything()), before)
        self.add(**body)

    # ---- what a file may not do ----
    def hand_made(self, kind, content, **kw):
        m = Manifest(kind=kind, id=f"made-{kind}-00000001", version=1, name="Made", by="x", basis="original", licence="x",
                     rating="teen", **kw)
        self.public.add(write(Item(m, content)))
        return {"id": m.id}

    def test_a_file_cannot_bring_marks_or_ids(self):
        pick = self.hand_made("character", {
            "name": "Made", "extra": {"hub": {"id": "x"}}, "seed_id": "wren", "created_at": "x", "note": "x",
            "extensions": {"narrative_engine": {"v": 1, "template": {"name": "Other"}}, "whimsy": {
                "seed_id": "wren", "import_source": "x", "role": "guard"}}})
        self.add(characters=[pick])
        t = self.items("templates")[0]
        self.assertEqual((t["name"], t["role"], t["seed_id"]), ("Made", "guard", pick["id"]))
        self.assertEqual(set(t["extra"]), {"hub"})
        self.assertEqual((t["extra"]["hub"]["id"], t["extra"]["hub"]["source"]), (pick["id"], "Public"))

    def test_a_file_that_is_not_a_world(self):
        for n, bad in enumerate(({"name": "x", "lore": [{"id": "a", "keys": 5}]}, {"name": "x", "timeline": [{"id": "a", "on": "soon"}]},
                                 {"name": ["x"]}, {"name": "x", "timeline": [{"id": "a", "on": "1890-01-01"}]},
                                 {"name": "x", "starts": "1890-01-01", "ends": "1880-01-01"})):
            m = Manifest(kind="era", id=f"bad-0000000{n}", version=1, name="Bad", by="x", basis="original", licence="x", rating="teen")
            self.public.add(write(Item(m, bad)))
            self.add(400, era={"id": m.id}, dry_run=True)                  # said before anything is chosen
            self.add(400, era={"id": m.id})
        self.assertEqual(self.items("worlds"), [])

    def test_an_unknown_visibility_is_the_narrator_s(self):
        self.add(era=self.hand_made("era", {"name": "x", "lore": [{"id": "a", "content": "c", "visibility": "all of them"}]}))
        self.assertEqual(self.items("worlds")[0]["lore"][0]["visibility"], "narrator")

    # ---- versions and sources ----
    def test_versions_and_sources(self):
        data = (self.halo.path / f"items/character/{self.ids['Tam']}/1.zip").read_bytes()
        item = read(data)
        self.halo.add(write(replace(item, manifest=replace(item.manifest, version=2, notes="Older"),
                                    content={**item.content, "description": "Second."})))
        self.public.add(write(replace(item, manifest=replace(item.manifest, version=9),
                                      content={**item.content, "description": "A stranger's."})))
        new = self.add(characters=[self.who("Tam")])["characters"][0]
        self.assertEqual((new["version"], new["source"]), (2, "Halo"))
        got = self.add(characters=[self.who("Tam", version=1, name_taken="beside")])["characters"][0]
        self.assertEqual(got["version"], 1)
        got = self.add(characters=[self.who("Tam", source="Public", name_taken="beside")])["characters"][0]
        self.assertEqual((got["version"], got["source"]), (9, "Public"))
        self.add(404, characters=[self.who("Tam", version=7)])
        # Beside an era, the era's own hub is looked in first, whatever another one calls newer.
        self.public.add((self.halo.path / f"items/era/{self.ids['Harbour']}/1.zip").read_bytes())
        for source, version in (("Halo", 2), ("Public", 9)):
            got = self.add(era=self.era(source=source), characters=[self.who("Tam", name_taken="beside")])["characters"][0]
            self.assertEqual((got["version"], got["source"]), (version, source))

    # ---- to tell later whether it was edited ----
    def test_the_fingerprint(self):
        self.add(era=self.era(), characters=[self.who("Wren")])
        cat = open_tenant(self.root, "other").catalog
        for coll, path in ((cat.worlds, "worlds"), (cat.templates, "templates")):
            x = coll.list()[0]
            kept = x.extra["hub"]["content"]
            self.assertEqual(hub_in.fingerprint(x), kept)
            d = self.c.get(f"{self.base}/{path}/{x.id}").json()
            self.at(self.base, "PUT", f"/{path}/{x.id}", 200, d)
            self.assertEqual(hub_in.fingerprint(coll.get(x.id)), kept)               # saved as it was
            self.at(self.base, "PUT", f"/{path}/{x.id}", 200, {**d, "description": "Mine now."})
            self.assertNotEqual(hub_in.fingerprint(coll.get(x.id)), kept)

    def test_it_can_go_out_again(self):
        self.add(era=self.era(), setting={"use": "suggested"}, characters=[self.who("Ottoline Pike"), self.who("Tam"), self.who("Wren")])
        first = self.halo.fetch(next(x for x in self.halo.list().items if x.manifest.kind == "era"))
        r = self.at(self.base, "POST", f"/worlds/{self.world()['id']}/hub-item", 200, ABOUT)
        again = read(r.content)
        self.assertEqual(again.content, first.content)
        self.assertEqual((again.manifest.characters, again.manifest.suggests), (first.manifest.characters, first.manifest.suggests))
        self.assertNotEqual(again.manifest.id, first.manifest.id)
        self.assertIn(first.manifest.id, again.manifest.notes)


if __name__ == "__main__":
    unittest.main()
