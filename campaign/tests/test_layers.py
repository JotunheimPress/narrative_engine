"""Setting, world and story as one world (WORLD_ERAS_PLAN.md S-1, S-2).

    .venv/bin/python -m unittest campaign.tests.test_layers
"""
from __future__ import annotations

import json
import unittest

from campaign import layers, narrator, service
from campaign.models import LoreEntry, Scenario, Template, World
from campaign.ports import Refused
from campaign.tests.test_api import ApiBase
from campaign.tests.test_narrator import TurnsBase


def entry(name, content, **kw):
    return LoreEntry(name=name, content=content, constant=True, **kw)


class Compose(unittest.TestCase):
    def test_a_world_with_nothing_new_comes_back_as_it_is(self):
        w = World(rules="No magic.", lore=[entry("Fog", "Thick.")])
        same = Scenario(lore=[entry("fog", "Thin.")])            # the story's entry has the same name: both stay
        self.assertIs(layers.compose(w), w)
        self.assertIs(layers.compose(w, None, same), w)

    def test_texts_are_joined_setting_first(self):
        w = layers.compose(World(rules="Era.", description="Now.", narrator_guidance=""),
                           World(kind="setting", rules="Always.", description="", narrator_guidance="Slowly."),
                           Scenario(rules="Story.", narrator_guidance="Softly."))
        self.assertEqual((w.rules, w.description, w.narrator_guidance),
                         ("Always.\n\nEra.\n\nStory.", "Now.", "Slowly.\n\nSoftly."))

    def test_the_nearer_entry_wins_by_id_and_by_name(self):
        far = [entry("The Guild", "old", id="g"), entry("The  Bridge", "old", id="b1"), entry("Rain", "falls", id="r"),
               entry("", "nameless", id="n")]
        near = [entry("Renamed", "new", id="g"), entry("the bridge", "new", id="b2"), entry("", "another", id="n2")]
        w = layers.compose(World(lore=near), World(kind="setting", lore=far))
        self.assertEqual([(e.id, e.content) for e in w.lore],
                         [("r", "falls"), ("n", "nameless"), ("g", "new"), ("b2", "new"), ("n2", "another")])

    def test_the_storys_entry_wins_over_its_eras_and_settings(self):
        w = layers.compose(World(lore=[entry("Mayor", "Ada", id="a")]), World(kind="setting", lore=[entry("Rain", "falls")]),
                           Scenario(lore=[entry("mayor", "Bo"), entry("rain", "stopped", enabled=False)]))
        self.assertEqual(w.lore, [])                              # the scenario's own are added by all_lore

    def test_the_settings_people_are_not_taken(self):
        self.assertEqual(layers.compose(World(cast=["a"]), World(kind="setting", cast=["b"])).cast, ["a"])

    def test_unknown_kinds_and_bad_ids(self):
        self.assertEqual(World(kind="planet").kind, "world")
        self.assertEqual(Scenario(leaves_out=["a", "", "a", 3]).leaves_out, ["a", "3"])
        self.assertEqual(len(Scenario(leaves_out=[str(i) for i in range(300)]).leaves_out), 200)


class Played(TurnsBase):
    def setUp(self):
        super().setUp()
        cat = self.t.catalog
        self.setting = cat.worlds.save(World(
            name="The Coast", kind="setting", rules="Salt keeps the drowned away.",
            lore=[entry("The tide", "It turns twice a day.", id="tide"), entry("The Lamp", "Older than the town.", id="lamp")]))

    def era(self, **kw):
        w = self.t.catalog.worlds.get(self.world.id).model_copy(update={"builds_on": self.setting.id, **kw})
        return self.t.catalog.worlds.save(w)

    def prompt(self, cid=None):
        p = service.load(self.t, cid or self.cid)
        return json.dumps(narrator.compile_turn(service.scene_for(p, self.t, "I look around."), 16384).messages)

    def test_both_layers_reach_the_prompt(self):
        before = self.prompt()
        self.assertNotIn("Salt keeps", before)
        self.era(rules="The war is on.")
        text = self.prompt()
        for x in ("Salt keeps the drowned away.", "The war is on.", "It turns twice a day."):
            self.assertIn(x, text)
        self.assertLess(text.index("Salt keeps"), text.index("The war is on."))

    def test_the_eras_entry_replaces_the_settings_and_a_switched_off_one_hides_it(self):
        lore = self.world.lore + [entry("the lamp", "It has gone out."), entry("The tide", "x", enabled=False)]
        self.era(lore=lore)
        text = self.prompt()
        self.assertIn("It has gone out.", text)
        self.assertNotIn("Older than the town.", text)
        self.assertNotIn("It turns twice a day.", text)

    def test_nothing_composed_is_stored(self):
        self.era()
        self.turn("I wait.")
        self.assertEqual(self.t.catalog.worlds.get(self.world.id).rules, self.world.rules)

    def test_a_missing_setting_is_logged_and_the_campaign_goes_on(self):
        self.era(builds_on="gone")
        with self.assertLogs("campaign.layers", "WARNING"):
            self.assertIn("I look around.", self.prompt())

    def test_a_setting_is_not_played_in(self):
        with self.assertRaisesRegex(Refused, "isn't played in"):
            service.start(self.t, self.setting.id, self.player.id)

    def test_a_storys_own_rules_follow_the_worlds(self):
        self.era(rules="The war is on.")
        self.t.catalog.scenarios.save(self.sc.model_copy(update={"rules": "Nobody dies here."}))
        text = self.prompt()
        self.assertLess(text.index("The war is on."), text.index("Nobody dies here."))

    def test_a_story_leaves_out_part_of_its_world(self):
        cat = self.t.catalog
        tom = cat.templates.save(self.tom.model_copy(update={"lore": [entry("Tom's debt", "TOM-OWES")]}))
        new = cat.templates.save(Template(name="Bette Finch"))
        self.era()
        sc = cat.scenarios.save(Scenario(name="Other", world_id=self.world.id, cast=[self.mara.id, new.id],
                                         leaves_out=[tom.id, "tide", "nothing-here"]))
        p = service.start(self.t, self.world.id, self.player.id, sc.id)
        self.assertNotIn(tom.id, p.state.cast)
        self.assertIn(new.id, p.state.cast)
        text = self.prompt(p.campaign.id)
        self.assertNotIn("TOM-OWES", text)
        self.assertNotIn("It turns twice a day.", text)
        other = service.start(self.t, self.world.id, self.player.id, self.sc.id)       # and only this story does
        self.assertIn(tom.id, other.state.cast)
        self.assertIn("It turns twice a day.", self.prompt(other.campaign.id))


class Routes(ApiBase):
    def put(self, path, body, status=200):
        r = self.c.put(self.base + path, json=body)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_a_world_builds_on_a_setting_and_only_one_level(self):
        s = self.post("/worlds", {"name": "The Coast", "kind": "setting"}, 201).json()
        w = self.post("/worlds", {"name": "Wartime", "builds_on": s["id"]}, 201).json()
        self.assertEqual((s["kind"], w["builds_on"]), ("setting", s["id"]))
        self.post("/worlds", {"name": "x", "builds_on": w["id"]}, 400)
        self.post("/worlds", {"name": "x", "builds_on": "nope"}, 400)
        self.post("/worlds", {"name": "x", "kind": "setting", "builds_on": s["id"]}, 400)
        self.put(f"/worlds/{s['id']}", {"name": "The Coast", "kind": "world"}, 400)
        r = self.c.delete(self.base + f"/worlds/{s['id']}")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Wartime", r.text)
        self.post("/scenarios", {"name": "Siege", "world_id": w["id"]}, 201)
        self.put(f"/worlds/{w['id']}", {"name": "Wartime", "kind": "setting", "builds_on": ""}, 400)

    def test_a_client_from_before_these_fields_does_not_drop_them(self):
        s = self.post("/worlds", {"name": "The Coast", "kind": "setting"}, 201).json()
        w = self.post("/worlds", {"name": "Wartime", "builds_on": s["id"]}, 201).json()
        self.assertEqual(self.put(f"/worlds/{s['id']}", {"name": "Coast"})["kind"], "setting")
        self.assertEqual(self.put(f"/worlds/{w['id']}", {"name": "War"})["builds_on"], s["id"])
        self.assertEqual(self.put(f"/worlds/{w['id']}", {"name": "War", "builds_on": ""})["builds_on"], "")
        sc = self.post("/scenarios", {"name": "Siege", "world_id": w["id"], "rules": "R", "narrator_guidance": "G",
                                      "leaves_out": ["a"], "story": {"want": "out"}}, 201).json()
        kept = self.put(f"/scenarios/{sc['id']}", {"name": "The Siege", "world_id": w["id"]})
        self.assertEqual((kept["rules"], kept["narrator_guidance"], kept["leaves_out"], kept["story"]["want"]),
                         ("R", "G", ["a"], "out"))
        self.assertEqual(self.put(f"/scenarios/{sc['id']}", {"name": "S", "world_id": w["id"], "leaves_out": []})["leaves_out"], [])


if __name__ == "__main__":
    unittest.main()
