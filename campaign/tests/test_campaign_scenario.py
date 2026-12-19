"""A campaign keeps the scenario it started from (CAMPAIGN_SCENARIO_PLAN.md)."""
from __future__ import annotations

import unittest

from campaign import service
from campaign.models import Campaign, LoreEntry, Scenario, WorldState
from campaign.ports import NotFound
from campaign.tests.test_narrator import TurnsBase


def first(t, cid):
    return t.campaigns.read_timeline(cid)[0]


class Copy(TurnsBase):
    def test_a_campaign_keeps_its_scenario_and_its_cast_names(self):
        ev = first(self.t, self.cid)
        self.assertEqual(ev.type, "campaign_created")
        kept = ev.payload["scenario"]
        self.assertEqual(kept["copy"]["id"], self.sc.id)
        self.assertEqual([o["text"] for o in kept["copy"]["opening"]], ["The ferry docks.", "Tom saw the wreck."])
        self.assertEqual(kept["names"], {self.mara.id: "Mara Vell"})

    def test_none_without_a_scenario(self):
        cid = service.start(self.t, self.world.id, self.player.id).campaign.id
        self.assertNotIn("scenario", first(self.t, cid).payload)

    def test_a_later_edit_leaves_the_copy_and_turns_read_the_live_scenario(self):
        self.t.catalog.scenarios.save(self.sc.model_copy(update={"description": "Wren is a smuggler now."}))
        self.assertEqual(first(self.t, self.cid).payload["scenario"]["copy"]["description"], "")
        self.model.tokens = ["The fog thickens."]
        self.turn("I look around.")
        self.assertIn("Wren is a smuggler now.", self.model.prompts[0][0][0]["content"])      # D-2

    def test_a_branch_and_a_rollback_keep_it(self):
        self.model.tokens = ["The fog thickens."]
        self.turn("I look around.")
        b = service.branch(self.t, self.cid, 2).campaign.id
        self.assertEqual(first(self.t, b).payload["scenario"]["copy"]["id"], self.sc.id)
        service.rollback(self.t, self.cid, 1)
        self.assertEqual(first(self.t, self.cid).payload["scenario"]["copy"]["id"], self.sc.id)

    def test_a_big_scenario_still_starts_and_lists(self):
        big = self.t.catalog.scenarios.save(Scenario(
            name="Big", world_id=self.world.id, cast=[self.mara.id],
            lore=[LoreEntry(id=f"l{i}", name=f"Note {i}", keys=[f"k{i}"], content="x" * 400) for i in range(40)]))
        cid = service.start(self.t, self.world.id, self.player.id, big.id).campaign.id
        self.assertEqual(len(first(self.t, cid).payload["scenario"]["copy"]["lore"]), 40)
        self.assertIn(cid, [c.id for c in self.t.campaigns.list_campaigns()])
        self.assertEqual(service.load(self.t, cid).campaign.id, cid)



class View(TurnsBase):
    def setUp(self):
        super().setUp()
        self.sc = self.t.catalog.scenarios.save(self.sc.model_copy(update={"lore": [
            LoreEntry(id="harbor", name="The harbor", content="Busy at dawn."),
            LoreEntry(id="wreck", name="The wreck", content="Tom sank it.", visibility="narrator")]}))
        self.cid = service.start(self.t, self.world.id, self.player.id, self.sc.id).campaign.id

    def test_the_players_view_leaves_out_setup_hidden_lore_and_the_starting_state(self):
        v = service.scenario_view(self.t, self.cid)
        got = v["started_from"]
        self.assertEqual([o["text"] for o in got["opening"]], ["The ferry docks."])
        self.assertEqual([e["name"] for e in got["lore"]], ["The harbor"])
        self.assertEqual((got["setup_hidden"], got["lore_hidden"]), (1, 1))
        self.assertNotIn("initial_state", got)
        self.assertNotIn("Tom saw the wreck", str(v))
        self.assertNotIn("Tom sank it", str(v))
        self.assertEqual(got["names"], {self.mara.id: "Mara Vell"})
        self.assertEqual(v["current"]["id"], self.sc.id)
        self.assertEqual((v["changed"], v["deleted"], v["secrets_included"]), (False, False, False))

    def test_secrets_keep_everything(self):
        got = service.scenario_view(self.t, self.cid, secrets=True)["started_from"]
        self.assertEqual(len(got["opening"]), 2)
        self.assertEqual(len(got["lore"]), 2)
        self.assertIn("initial_state", got)

    def test_changed_is_content_not_a_resave(self):
        self.t.catalog.scenarios.save(self.sc.model_copy(update={"updated_at": "2030-01-01T00:00:00"}))
        self.assertFalse(service.scenario_view(self.t, self.cid)["changed"])
        self.t.catalog.scenarios.save(self.sc.model_copy(update={"description": "Now it's winter."}))
        self.assertTrue(service.scenario_view(self.t, self.cid)["changed"])

    def test_a_deleted_scenario_still_has_its_copy(self):
        self.t.catalog.scenarios.delete(self.sc.id)
        v = service.scenario_view(self.t, self.cid)
        self.assertTrue(v["deleted"])
        self.assertIsNone(v["current"])
        self.assertFalse(v["changed"])
        self.assertEqual(v["started_from"]["name"], "Arrival")

    def test_a_campaign_from_before_has_no_copy_but_names_the_scenario(self):
        old = Campaign(name="Old", world_id=self.world.id, scenario_id=self.sc.id, player_id=self.player.id)
        self.t.campaigns.create(old, WorldState())
        v = service.scenario_view(self.t, old.id)
        self.assertIsNone(v["started_from"])
        self.assertEqual(v["current"]["name"], "Arrival")
        self.assertEqual((v["changed"], v["deleted"]), (False, False))

    def test_no_scenario_and_no_campaign(self):
        cid = service.start(self.t, self.world.id, self.player.id).campaign.id
        v = service.scenario_view(self.t, cid)
        self.assertEqual((v["started_from"], v["current"], v["changed"], v["deleted"]), (None, None, False, False))
        with self.assertRaises(NotFound):
            service.scenario_view(self.t, "nope")


    def test_the_players_export_carries_none_of_the_copys_secrets(self):
        import json
        player = json.dumps(service.export(self.t, self.cid))
        self.assertNotIn("Tom saw the wreck", player)
        self.assertNotIn("Tom sank it", player)
        self.assertIn("Busy at dawn.", player)                                    # public lore stays
        full = json.dumps(service.export(self.t, self.cid, secrets=True))
        self.assertIn("Tom saw the wreck", full)
        self.assertIn("Tom sank it", full)


    def test_the_player_sees_an_allowlist_of_the_copy(self):
        # #145: a player who isn't the author sees neither the absent storyline nor a person's note, extra,
        # scene buttons or the starting state; the pitch, place, date and opening cast stay.
        import json
        from campaign.models import Person
        sc = self.t.catalog.scenarios.save(self.sc.model_copy(update={
            "description": "A ferry, a debt.", "premise": "Wren owes Mara.", "members": [self.mara.id, self.tom.id],
            "people": [Person(name="Ada", relation="the ferryman's wife", about="She sank the Grey Gull.")],
            "extra": {"author": "Tom is Wren's father."},
            "scene_beats": [{"label": "Storm", "direction": "A storm rolls in."}],
            "initial_state": {"core_ai_id": self.tom.id},
            "lore": [LoreEntry(id="harbor", name="The harbor", content="Busy at dawn.", access=[self.tom.id],
                               comment="Tom owns the harbor.", extensions={"author": "Wren's father"})]}))
        cid = service.start(self.t, self.world.id, self.player.id, sc.id).campaign.id
        got = service.scenario_view(self.t, cid)["started_from"]
        for k in ("description", "premise", "start_date", "start_location", "name"):
            self.assertEqual(got[k], sc.model_dump()[k], k)
        self.assertEqual((got["cast"], got["members"]), ([self.mara.id], [self.mara.id]))
        self.assertEqual(got["names"], {self.mara.id: "Mara Vell"})
        self.assertEqual(got["people"], [{"name": "Ada", "relation": "the ferryman's wife"}])
        for k in ("extra", "scene_beats", "initial_state", "pack", "seed_id", "player_id"):
            self.assertNotIn(k, got)
        # The export's campaign_created event only: its cast list is the campaign's, not the scenario's.
        player = json.dumps(next(e for e in service.export(self.t, cid)["events"] if e["type"] == "campaign_created"))
        self.assertEqual(got["lore"], [{"id": "harbor", "name": "The harbor", "content": "Busy at dawn.",
                                        "visibility": "public"}])
        for secret in ("Old Tom", self.tom.id, "Grey Gull", "Wren's father", "A storm rolls in", "core AI",
                       "owns the harbor"):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, json.dumps(got))
                self.assertNotIn(secret, player)
        created = next(e for e in service.export(self.t, cid, secrets=True)["events"]
                       if e["type"] == "campaign_created")
        self.assertIn("core AI", created["payload"]["core_ai_note"])
        self.assertIn(self.tom.id, created["payload"]["scenario"]["copy"]["members"])
        full = service.scenario_view(self.t, cid, secrets=True)["started_from"]
        self.assertEqual(full["people"][0]["about"], "She sank the Grey Gull.")
        self.assertEqual(full["names"][self.tom.id], "Old Tom")

    def test_an_edited_import_neither_breaks_the_export_nor_the_view(self):
        from campaign import castimport
        for bad, has_copy in (("x", False), ({"copy": [1]}, False), ({"copy": {"name": "Odd"}, "names": ["a"]}, True)):
            data = service.export(self.t, self.cid)
            created = next(e for e in data["events"] if e["type"] == "campaign_created")
            created["payload"]["scenario"] = bad
            cid = castimport.import_cast(self.t, data)["campaign_id"]
            out = next(e for e in service.export(self.t, cid)["events"] if e["type"] == "campaign_created")
            v = service.scenario_view(self.t, cid)
            self.assertEqual("scenario" in out["payload"], has_copy, bad)
            self.assertEqual(v["started_from"] is not None, has_copy, bad)
            if has_copy:
                self.assertEqual(v["started_from"]["names"], {})

    def test_a_field_added_to_scenarios_since_the_copy_isnt_a_change(self):
        now = self.sc.model_dump(mode="json")
        old = {k: v for k, v in now.items() if k not in ("extra", "scene_beats", "people")}
        old["schema_version"] = 0
        content = lambda d: {k: v for k, v in service._as_now(d).items() if k not in service._NOT_CONTENT}  # noqa: E731
        self.assertEqual(content(old), content(now))
        self.assertNotEqual(content({**old, "description": "Winter."}), content(now))

    def test_a_campaign_file_imported_keeps_the_players_copy(self):
        from campaign import castimport
        data = service.export(self.t, self.cid)
        r = castimport.import_cast(self.t, data)
        v = service.scenario_view(self.t, r["campaign_id"], secrets=True)
        self.assertEqual([o["text"] for o in v["started_from"]["opening"]], ["The ferry docks."])
        self.assertNotIn("Tom saw the wreck", str(v))


if __name__ == "__main__":
    unittest.main()
