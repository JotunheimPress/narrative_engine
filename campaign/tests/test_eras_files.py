"""Settings, eras and timelines in the files that go in and out (WORLD_ERAS_PLAN.md S-7).

    .venv/bin/python -m unittest campaign.tests.test_eras_files
"""
from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from campaign import adventure, narrator, projectfile, seedpack, service, timeline
from campaign.files import open_tenant
from campaign.models import LoreEntry, PlayerCharacter, Scenario, Template, TimelineEvent, World
from campaign.tests.test_adventure import zip_of
from campaign.tests.test_api import ApiBase

NEW_WORLD = ("kind", "builds_on", "starts", "ends", "timeline")
NEW_SCENARIO = ("rules", "narrator_guidance", "leaves_out", "starts_on", "timeline")


def note(id, name, content, **kw):
    return LoreEntry(id=id, name=name, content=content, constant=True, **kw)


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.t = open_tenant(self.root / "a", "local")
        cat = self.t.catalog
        self.mara = cat.templates.save(Template(name="Mara Vell", description="Keeps the light."))
        self.tom = cat.templates.save(Template(name="Old Tom", description="Rows the ferry."))
        self.pc = cat.players.save(PlayerCharacter(name="Wren Hale", description="A surveyor."))
        self.setting = cat.worlds.save(World(kind="setting", name="The Coast", rules="Lamps burn blue near magic.",
            description="A cold coast.", narrator_guidance="Plain words.", lore=[
                note("tide", "Tides", "The tide runs twice a day."), note("law", "Harbour law", "SETTING-LAW."),
                note("inn", "The inn", "SETTING-INN."), note("mine", "The mine", "SETTING-MINE.")]))
        self.era = cat.worlds.save(World(name="The Coast, 1890", builds_on=self.setting.id, rules="No engines.",
            starts="1890-05-01", ends="1890-09-30", cast=[self.mara.id, self.tom.id],
            lore=[note("law90", "Harbour law", "ERA-LAW.")], timeline=[
                TimelineEvent(id="regatta", name="The regatta", on="1890-05-10", what="The boats race."),
                TimelineEvent(id="raid", name="The raid", on="1890-05-12", what="The excise men come.", access=[self.mara.id],
                              after="narrator", depends_on=["regatta"]),
                TimelineEvent(id="storm", name="The storm", on="1890-05-02", what="A roof was lost.")]))
        self.sc = cat.scenarios.save(Scenario(name="The survey", world_id=self.era.id, player_id=self.pc.id, cast=[self.mara.id],
            members=[self.mara.id, self.tom.id], starts_on="1890-05-04", start_location="The quay", rules="Nobody swims.",
            narrator_guidance="Let it rain.", leaves_out=["mine"], lore=[note("inn2", "The inn", "STORY-INN.")],
            timeline=[TimelineEvent(id="letter", name="A letter", on="1890-05-06", what="A letter comes for Wren.")]))

    def pack(self) -> dict:
        data, _ = adventure.export_scenario(self.t, self.sc.id, player=True)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return {n: json.loads(zf.read(n)) for n in zf.namelist()}

    def prompts(self, t, world, player, scenario):
        cid = service.start(t, world, player, scenario).campaign.id
        p = service.load(t, cid)
        scene = service.scene_for(p, t, "I look out at the boats.")
        mara = next(m for m in p.state.cast.values() if m.display_name == "Mara Vell")
        return [narrator.compile_turn(scene, 16384).messages, narrator.compile_core(scene, mara, 16384).messages]

    def test_a_pack_of_an_era_plays_the_same_in_an_empty_project(self):
        there = open_tenant(self.root / "b", "local")
        r = adventure.import_pack(there, adventure.read_pack(adventure.export_scenario(self.t, self.sc.id, player=True)[0]))
        self.assertEqual(len(there.catalog.worlds.list()), 1)
        world = there.catalog.worlds.get(r["world_id"])
        self.assertEqual((world.kind, world.builds_on, world.starts, world.ends), ("world", "", "1890-05-01", "1890-09-30"))
        mara = next(t.id for t in there.catalog.templates.list() if t.name == "Mara Vell")
        raid = next(e for e in world.timeline if e.id == "raid")
        self.assertEqual((raid.access, raid.after, raid.depends_on), ([mara], "narrator", ["regatta"]))
        mine = self.prompts(self.t, self.era.id, self.pc.id, self.sc.id)
        self.assertEqual(mine, self.prompts(there, r["world_id"], r["player_id"], r["scenario_id"]))
        text = json.dumps(mine)
        for x in ("Lamps burn blue", "ERA-LAW", "STORY-INN", "Nobody swims", "A letter comes", "The excise men", "A roof was lost"):
            self.assertIn(x, text)
        for x in ("SETTING-LAW", "SETTING-INN", "SETTING-MINE"):
            self.assertNotIn(x, text)

    def test_the_new_fields_are_beside_the_old_ones_and_only_when_set(self):
        files = self.pack()
        self.assertEqual(files["manifest.json"]["version"], 1)
        self.assertFalse({"kind", "builds_on"} & set(files["world.json"]))
        self.assertTrue({"starts", "ends", "timeline"} <= set(files["world.json"]))
        self.assertEqual({k for k in NEW_SCENARIO if k in files["scenario.json"]}, set(NEW_SCENARIO))
        plain = self.t.catalog.worlds.save(World(name="Plain", cast=[self.mara.id]))
        self.sc = self.t.catalog.scenarios.save(Scenario(name="Plain", world_id=plain.id, player_id=self.pc.id))
        files = self.pack()
        self.assertFalse(set(NEW_WORLD) & set(files["world.json"]))
        self.assertFalse(set(NEW_SCENARIO) & set(files["scenario.json"]))

    def test_a_pack_cannot_name_a_setting_or_bring_bad_days(self):
        files = self.pack()
        files["world.json"].update(kind="setting", builds_on=self.setting.id)
        r = adventure.import_pack(self.t, adventure.read_pack(zip_of(files)))
        w = self.t.catalog.worlds.get(r["world_id"])
        self.assertEqual((w.kind, w.builds_on), ("world", ""))
        for bad in ({"starts": ""}, {"ends": "1880-01-01"}, {"starts": "soon"}, {"timeline": [{"on": "x"}]}):
            with self.assertRaises(adventure.AdventureError):
                adventure.read_pack(zip_of({**files, "world.json": {**files["world.json"], **bad}}))

    def project(self) -> bytes:
        buf = io.BytesIO()
        projectfile.export_project(self.t, buf)
        return buf.getvalue()

    def test_a_project_file_keeps_the_layers_and_settings_come_first(self):
        there, saved = open_tenant(self.root / "b", "other"), []
        worlds = there.catalog.worlds
        save, there.catalog.worlds.save = worlds.save, lambda w: (saved.append(w.kind), save(w))[1]
        projectfile.import_file(there, projectfile.read_upload(self.project()))
        self.assertEqual(saved, ["setting", "world"])
        for mine in self.t.catalog.worlds.list():
            theirs = worlds.get(mine.id)
            self.assertEqual({k: getattr(mine, k) for k in (*NEW_WORLD, "lore")}, {k: getattr(theirs, k) for k in (*NEW_WORLD, "lore")})
        self.assertEqual(there.catalog.scenarios.get(self.sc.id).timeline, self.sc.timeline)

    def test_a_project_file_from_before_eras_still_imports(self):
        with zipfile.ZipFile(io.BytesIO(self.project())) as zf:
            files = {n: json.loads(zf.read(n)) for n in zf.namelist()}
        for n, d in files.items():
            for k in NEW_WORLD if n.startswith("worlds/") else NEW_SCENARIO if n.startswith("scenarios/") else ():
                del d[k]
        there = open_tenant(self.root / "b", "other")
        projectfile.import_file(there, projectfile.read_upload(zip_of(files)))
        w = there.catalog.worlds.get(self.era.id)
        self.assertEqual((w.kind, w.starts, w.timeline, w.rules), ("world", "", [], "No engines."))

    def test_a_players_export_leaves_out_what_is_coming_and_says_how_many(self):
        cid = service.start(self.t, self.era.id, self.pc.id, self.sc.id).campaign.id
        out = service.export(self.t, cid)
        self.assertEqual(([e["id"] for e in out["timeline"]["events"]], out["timeline"]["left_out"]), (["storm"], 3))
        text = json.dumps(out)
        for x in ("The boats race", "The excise men", "A letter comes", "regatta"):
            self.assertNotIn(x, text)
        full = service.export(self.t, cid, secrets=True)["timeline"]
        self.assertEqual(([e["id"] for e in full["events"]], full["left_out"]), (["storm", "letter", "regatta", "raid"], 0))
        plain = self.t.catalog.worlds.save(World(name="Plain", cast=[self.mara.id]))
        self.assertNotIn("timeline", service.export(self.t, service.start(self.t, plain.id, self.pc.id).campaign.id))

    def seed(self, folder: str, **world) -> Path:
        d = self.root / folder
        (d / "characters").mkdir(parents=True)
        (d / "scenarios").mkdir()
        (d / "world.json").write_text(json.dumps({"id": "coast", "name": "Coast", "starts": "1890-05-01", "timeline": [
            {"name": "The Regatta", "on": "1890-05-10", "what": "The boats race.", "access": ["mara", "nobody"]},
            {"name": "The regatta", "on": "1890-05-11"}, {"name": "Someday"}], **world}))
        (d / "characters" / "mara.json").write_text(json.dumps({"id": "mara", "name": "Mara"}))
        (d / "scenarios" / "s.json").write_text(json.dumps({"id": "s", "name": "S", "starts_on": "1890-05-04", "rules": ["No swimming"],
            "leaves_out": ["mara", "law"], "timeline": [{"id": "letter", "on": "1890-05-06", "what": "It comes."}]}))
        return d

    def test_a_seed_pack_carries_them_and_finds_them_again(self):
        t = open_tenant(self.root / "b", "local")
        pack = seedpack.read_pack(self.seed("p"))
        self.assertEqual(len(pack.skipped), 2)                              # a used id, and one without a day
        self.assertTrue(any("nobody" in w for w in pack.warnings))
        seedpack.import_pack(pack, t)
        w, mara, sc = t.catalog.worlds.list()[0], t.catalog.templates.list()[0], t.catalog.scenarios.list()[0]
        self.assertEqual([(e.id, e.access) for e in w.timeline], [("the_regatta", [mara.id])])
        self.assertEqual((sc.starts_on, sc.rules, sc.leaves_out, sc.timeline[0].id), ("1890-05-04", "- No swimming", [mara.id, "law"], "letter"))
        setting = t.catalog.worlds.save(World(kind="setting", name="All coasts"))
        t.catalog.worlds.save(w.model_copy(update={"builds_on": setting.id}))
        seedpack.import_pack(seedpack.read_pack(self.root / "p"), t, replace=True)
        w = t.catalog.worlds.get(w.id)
        self.assertEqual((w.builds_on, w.timeline[0].id), (setting.id, "the_regatta"))
        for n, bad in enumerate(({"starts": "soon"}, {"starts": ""}, {"ends": "1880-01-01"})):
            with self.assertRaises(seedpack.PackError):
                seedpack.read_pack(self.seed(f"bad{n}", **bad))

    def test_prompt_names_do_not_depend_on_ids(self):
        st = service.load(self.t, service.start(self.t, self.era.id, self.pc.id, self.sc.id).campaign.id).state
        e = TimelineEvent(on="1890-05-05", what="x", access=[self.tom.id, self.mara.id])
        self.assertIn("(Known to Mara Vell, Old Tom.)", timeline.shown([e], st, {}).coming[0])


class WorldInfoRoute(ApiBase):
    def test_an_era_goes_out_with_its_setting_and_comes_back_as_one_world(self):
        t = open_tenant(self.root, "local")
        mara = t.catalog.templates.save(Template(name="Mara Vell"))
        s = t.catalog.worlds.save(World(kind="setting", name="The Coast", rules="Blue lamps.", lore=[note("tide", "Tides", "Twice a day.")]))
        era = t.catalog.worlds.save(World(name="1890", builds_on=s.id, starts="1890-05-01", timeline=[
            TimelineEvent(id="raid", on="1890-05-12", what="They come.", access=[mara.id])]))
        out = self.c.get(f"{self.base}/worlds/{era.id}/world-info").json()
        self.assertEqual(out["extensions"]["whimsy"]["timeline"][0]["access"], ["Mara Vell"])
        made = self.post("/imports/world-info?name=Copy", out, 201).json()["world"]
        self.assertEqual((made["builds_on"], made["rules"], [e["id"] for e in made["lore"]]), ("", "Blue lamps.", ["tide"]))
        self.assertEqual((made["starts"], made["timeline"][0]["id"], made["timeline"][0]["access"]), ("1890-05-01", "raid", [mara.id]))
        out["extensions"]["whimsy"]["starts"] = ""
        self.post("/imports/world-info", out, 400)
        setting = self.c.get(f"{self.base}/worlds/{s.id}/world-info").json()
        self.assertEqual(self.post("/imports/world-info", setting, 201).json()["world"]["kind"], "setting")


if __name__ == "__main__":
    unittest.main()
