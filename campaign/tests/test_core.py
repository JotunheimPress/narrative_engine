"""Port phase 1 (CAMPAIGN_PORT_PLAN.md): models, the file store and knowledge visibility.
Ported from Whimsy's tests/test_rpg_data_layer.py and the store parts of
test_campaign_state_memory.py.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydantic import ValidationError

from campaign import files, knowledge
from campaign.files import FileCampaignStore, open_tenant
from campaign.models import (CastMember, CharacterKnowledge, Event, LoreEntry, PlayerCharacter,
                             Scenario, Template, WorldState)
from campaign.ports import CampaignError
from campaign.start import initial_state
from campaign.tests.store_contract import StoreContract


class TmpCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = FileCampaignStore(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def tenant(self, project_id):
        return open_tenant(self.tmp, project_id)


class Models(unittest.TestCase):
    def test_lore_visibility_defaults_public_and_an_unknown_label_never_widens_access(self):
        self.assertEqual(LoreEntry().visibility, "public")
        self.assertEqual(LoreEntry(visibility="Family").visibility, "family")
        self.assertEqual(LoreEntry(visibility="secret").visibility, "narrator")
        self.assertNotEqual(LoreEntry().id, LoreEntry().id)

    def test_template_fields_are_cleaned(self):
        t = Template(name="Nimue", speech_style="  Elegant,   measured ",
                     goals=["Protect the lineage", "", "Protect the lineage"],
                     secret_ids=["Covenants True Purpose"], groups=["Family", "family"],
                     relationships=[{"character_id": "Brian Halden", "type": "ward"}, {"type": "no id"}])
        self.assertEqual(t.speech_style, "Elegant, measured")
        self.assertEqual(t.goals, ["Protect the lineage"])
        self.assertEqual(t.secret_ids, ["covenants_true_purpose"])
        self.assertEqual(t.groups, ["family"])
        self.assertEqual([r.character_id for r in t.relationships], ["brian_halden"])
        self.assertFalse(Template().agency.omniscient)

    def test_cast_member_fields_must_be_known(self):
        with self.assertRaises(ValidationError):
            CastMember(id="x", display_name="X", tier="villain")
        self.assertEqual(CastMember(id="x", display_name="X", presence="Nearby").presence, "nearby")

    def test_event_source_must_be_known(self):
        with self.assertRaises(ValidationError):
            Event(type="x", source="model output")


class AtomicWrites(TmpCase):
    def test_atomic_write_replaces_whole_and_a_failed_write_keeps_the_old_file(self):
        f = self.tmp / "a.json"
        files.write_text(f, "old")
        files.write_text(f, "new")
        self.assertEqual(f.read_text(), "new")

        def boom(*a):
            raise OSError("disk full")
        with mock.patch.object(os, "replace", boom):
            with self.assertRaises(OSError):
                files.write_text(f, "half")
        self.assertEqual(f.read_text(), "new")
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["a.json"])      # no temp file left


class Store(StoreContract, TmpCase):
    module = files

    def test_a_commit_that_crashed_before_its_state_is_ignored_then_cut(self):
        camp, s1 = self.new()
        log = self.tmp / camp.id / "events.jsonl"
        orphan = Event(type="narration", campaign_id=camp.id, seq=2, revision=2)
        with open(log, "a") as f:                       # events written, state.json never was
            f.write(orphan.model_dump_json() + "\n")
            f.write('{"type": "narr')                    # and a torn line after it
        self.assertEqual([e.seq for e in self.store.read_events(camp.id)], [1])
        s2 = self.store.commit(camp.id, [Event(type="player_action", source="player")], s1, 1)
        events = self.store.read_events(camp.id)
        self.assertEqual([(e.seq, e.type) for e in events], [(1, "campaign_created"), (2, "player_action")])
        self.assertEqual(s2.state_revision, 2)
        self.assertEqual(len(log.read_text().splitlines()), 2)

    def test_a_damaged_line_before_committed_events_is_never_cut(self):
        camp, s1 = self.new()
        s2 = self.store.commit(camp.id, [Event(type="narration")], s1, 1)
        log = self.tmp / camp.id / "events.jsonl"
        lines = log.read_text().splitlines()
        log.write_text("garbage\n" + lines[1] + "\n")
        with self.assertRaises(CampaignError):
            self.store.commit(camp.id, [Event(type="narration")], s2, 2)
        self.assertTrue(log.read_text().startswith("garbage"))

    def test_an_old_schema_is_backed_up_then_migrated(self):
        camp, _ = self.new()
        f = self.tmp / camp.id / "campaign.json"
        old = json.loads(f.read_text())
        old["title"] = old.pop("name")                    # pretend v1 called it "title"
        f.write_text(json.dumps(old))
        with mock.patch.dict(files.SCHEMA_VERSIONS, {"campaign": 2}), \
                mock.patch.dict(files.MIGRATIONS, {"campaign": {1: lambda d: {**d, "name": d.pop("title")}}}):
            c = self.store.load_campaign(camp.id)
            self.assertEqual((c.schema_version, c.name), (2, "Test"))
            self.assertTrue((self.tmp / camp.id / "backups" / "campaign.json.v1").exists())
            self.assertEqual(json.loads(f.read_text())["schema_version"], 2)

    def test_a_newer_schema_than_this_engine_is_refused(self):
        camp, _ = self.new()
        f = self.tmp / camp.id / "state.json"
        f.write_text(json.dumps({**json.loads(f.read_text()), "schema_version": 9}))
        with self.assertRaises(CampaignError):
            self.store.load_state(camp.id)


class StartingState(unittest.TestCase):
    def test_initial_state_comes_from_the_scenario(self):
        sc = Scenario(start_date="1995-10-14", start_location="Caer Wenallt", cast=["a", "b"],
                      initial_state={"active_npc_ids": ["a"], "player_id": "brian", "weather": "rain",
                                     "state_revision": 7, "relationships": {"a": {"has_met": True}}})
        s, start = initial_state(sc)
        self.assertEqual((s.date, s.location, s.state_revision), ("1995-10-14", "Caer Wenallt", 0))
        self.assertEqual(start["present"], ["a"])
        self.assertTrue(start["notes"]["a"]["has_met"])
        self.assertEqual(s.flags, {"weather": "rain"})
        self.assertEqual(initial_state(Scenario(cast=["x"]))[1]["present"], ["x"])
        for bad in ({"active_npc_ids": "not a list"}, {"relationships": ["x"]}, {"relationships": {"a": 3}}):
            with self.assertRaises(ValidationError):
                initial_state(Scenario(initial_state=bad))


class Knowledge(unittest.TestCase):
    def setUp(self):
        self.player = PlayerCharacter(id="brian", name="Brian", groups=["family"])
        self.nimue = Template(id="nimue", name="Nimue", secret_ids=["covenant"], groups=["family"])
        self.alistair = Template(id="alistair", name="Alistair")
        self.templates = {"nimue": self.nimue, "alistair": self.alistair}
        self.names = {"nimue": "Nimue", "alistair": "Alistair", "brian": "Brian"}

    def test_who_knows_follows_records_not_labels(self):
        st = WorldState()
        house = LoreEntry(id="house", visibility="family")
        heir = LoreEntry(id="heir", visibility="restricted", access=["alistair"])
        covenant = LoreEntry(id="covenant", visibility="narrator")
        self.assertEqual(knowledge.knowers(LoreEntry(), st, self.templates), {knowledge.EVERYONE})
        self.assertEqual(knowledge.knowers(house, st, self.templates, self.player), {"nimue", "brian"})
        self.assertEqual(knowledge.knowers(heir, st, self.templates, self.player), {"alistair"})
        self.assertEqual(knowledge.knowers(covenant, st, self.templates, self.player), {"nimue"})
        st.knowledge.append(CharacterKnowledge(character_id="alistair", fact_id="covenant"))
        self.assertEqual(knowledge.knowers(covenant, st, self.templates, self.player), {"nimue", "alistair"})

    def test_the_player_sees_only_what_they_know(self):
        st = WorldState(undiscovered_secret_ids=["lake"])
        entries = [LoreEntry(id="town"), LoreEntry(id="house", visibility="family"),
                   LoreEntry(id="covenant", visibility="narrator"), LoreEntry(id="lake"),
                   LoreEntry(id="ruin", visibility="undiscovered")]
        seen = [e.id for e in knowledge.visible_lore(entries, st, self.player, self.templates)]
        self.assertEqual(seen, ["town", "house"])
        st.discovered_secret_ids.append("ruin")
        st.knowledge.append(CharacterKnowledge(character_id="brian", fact_id="lake"))
        seen = [e.id for e in knowledge.visible_lore(entries, st, self.player, self.templates)]
        self.assertEqual(seen, ["town", "house", "lake", "ruin"])

    def test_the_player_view_hides_others_knowledge_and_undiscovered_ids(self):
        st = WorldState(undiscovered_secret_ids=["lake"], knowledge=[
            CharacterKnowledge(character_id="nimue", fact_id="covenant"),
            CharacterKnowledge(character_id="brian", fact_id="house"),
            CharacterKnowledge(character_id="alistair", fact_id="heir", revealed_to_player=True)])
        view = knowledge.player_view(st, self.player)
        self.assertNotIn("undiscovered_secret_ids", view)
        self.assertEqual([k["fact_id"] for k in view["knowledge"]], ["house", "heir"])

    def test_the_narrator_is_told_who_knows_and_what_not_to_say(self):
        st = WorldState()
        ann = knowledge.annotation(LoreEntry(id="covenant", visibility="narrator"), st, self.templates,
                                   self.player, self.names)
        self.assertEqual(ann, "Known to: Nimue. Brian does not know it. Hidden truth for you alone: "
                              "let it shape the world, never state it.")
        self.assertEqual(knowledge.annotation(LoreEntry(id="town"), st, self.templates, self.player, self.names),
                         "Common knowledge.")
        # #132: a secret the player shares, or one only others know, stays out of the narration.
        family = LoreEntry(id="covenant", visibility="family", access=[self.player.id])
        ann = knowledge.annotation(family, st, self.templates, self.player, self.names)
        self.assertIn("Brian knows it. Not common knowledge: keep it out of the narration", ann)
        ann = knowledge.annotation(LoreEntry(id="covenant", visibility="restricted"), st, self.templates,
                                   self.player, self.names)
        self.assertIn("Brian does not know it. Only those listed may speak of it", ann)
        self.assertIn("Keep it out of the narration.", ann)
        ann = knowledge.annotation(LoreEntry(id="ruin", visibility="undiscovered"), st, self.templates,
                                   self.player, self.names)
        self.assertIn("Undiscovered: never reveal it", ann)


if __name__ == "__main__":
    unittest.main()
