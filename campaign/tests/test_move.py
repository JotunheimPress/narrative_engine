"""A playthrough moves to another world or story (WORLD_ERAS_PLAN.md S-8).

    .venv/bin/python -m unittest campaign.tests.test_move
"""
from __future__ import annotations

import json
import unittest

from campaign import narrator, service
from campaign.files import open_tenant
from campaign.models import (CharacterKnowledge, Event, LoreEntry, MemberNote, MoveRequest, PlayerCharacter, Scenario, SceneRecord,
                             Template, TimelineEvent, World)
from campaign.ports import NotFound, Refused, RevisionClash
from campaign.tests.test_api import ApiBase


def note(id, content, **kw):
    return LoreEntry(id=id, name=id.title(), content=content, constant=True, **kw)


class MoveBase(ApiBase):
    """An old, undated world that holds everything, and the same split into setting, era and story."""

    def setUp(self):
        super().setUp()
        self.t = open_tenant(self.root, "local")
        cat = self.t.catalog
        self.mara = cat.templates.save(Template(name="Mara Vell", description="Keeps the light."))
        self.tom = cat.templates.save(Template(name="Old Tom", description="Rows the ferry."))
        self.pc = cat.players.save(PlayerCharacter(name="Wren Hale", description="A surveyor."))
        lore = [note("tide", "The tide runs twice."), note("vault", "VAULT-7k2 is under the quay.", visibility="restricted"),
                note("plan", "PLAN-7k2.", visibility="narrator")]
        self.old = cat.worlds.save(World(name="Everything", rules="OLD-RULES.", lore=lore, cast=[self.mara.id, self.tom.id]))
        self.old_story = cat.scenarios.save(Scenario(name="Old story", world_id=self.old.id, cast=[self.mara.id], start_date="Dusk"))
        self.setting = cat.worlds.save(World(kind="setting", name="The Coast", rules="SETTING-RULES.", lore=lore[:1]))
        self.era = cat.worlds.save(World(name="1890", builds_on=self.setting.id, rules="ERA-RULES.", lore=lore[1:2], cast=[self.mara.id],
            starts="1890-05-01", ends="1890-09-30", timeline=[TimelineEvent(id="storm", on="1890-05-02", what="A roof was lost."),
                                                              TimelineEvent(id="raid", on="1890-05-20", what="They come.")]))
        self.story = cat.scenarios.save(Scenario(name="New story", world_id=self.era.id, rules="STORY-RULES.", starts_on="1890-05-04"))
        self.cid = service.start(self.t, self.old.id, self.pc.id, self.old_story.id).campaign.id
        st = self.state()
        st.knowledge.append(CharacterKnowledge(character_id=self.mara.id, fact_id="vault"))
        st.memories[self.mara.id] = [MemberNote(text="Wren kept her word.")]
        st.scene_records.append(SceneRecord(scene=1, through_seq=2, text="- They met."))
        self.rev = self.t.campaigns.commit(self.cid, [Event(type="narration", source="model", payload={
            "text": "Gulls cry.", "present": [self.mara.id]})], st, st.state_revision).state_revision

    def state(self):
        return self.t.campaigns.load_state(self.cid)

    def move(self, **kw):
        return service.move(self.t, self.cid, MoveRequest(**{"world_id": self.era.id, "scenario_id": self.story.id, **kw}))

    def prompt(self, cid=None):
        p = service.load(self.t, cid or self.cid)
        scene = service.scene_for(p, self.t, "I look around.")
        return json.dumps([narrator.compile_turn(scene, 16384).messages, narrator.compile_core(
            scene, p.state.cast[self.mara.id], 16384).messages])


class Moves(MoveBase):
    def test_the_next_prompt_has_the_new_layers_and_the_same_people(self):
        was = self.state()
        out = self.move()
        self.assertEqual(out, {"moved": True, "on": "1890-05-04", "revision": self.rev + 1, "lore_missing": [],
                               "cast_missing": ["Old Tom"]})
        text = self.prompt()
        for x in ("SETTING-RULES", "ERA-RULES", "STORY-RULES", "A roof was lost", "VAULT-7k2", "Gulls cry", "Mara Vell", "Old Tom"):
            self.assertIn(x, text)
        self.assertNotIn("OLD-RULES", text)
        now = self.state()
        for k in ("cast", "edges", "memories", "knowledge", "circles", "session_summary", "scene_records", "location"):
            self.assertEqual(getattr(now, k), getattr(was, k), k)
        self.assertEqual((now.on, now.date, now.timeline_through), ("1890-05-04", "Dusk", 2))
        self.assertEqual({k: m.status for k, m in now.timeline.items()}, {"storm": "happened"})
        camp = self.t.campaigns.load_campaign(self.cid)
        self.assertEqual((camp.world_id, camp.scenario_id, camp.state_revision), (self.era.id, self.story.id, self.rev + 1))
        self.assertEqual(self.t.campaigns.read_timeline(self.cid)[-1].type, "campaign_moved")
        self.assertEqual(service.scenario_view(self.t, self.cid)["started_from"]["name"], "New story")
        self.assertFalse(service.scenario_view(self.t, self.cid)["changed"])

    def test_a_dry_run_writes_nothing_and_says_what_is_missing(self):
        self.t.catalog.worlds.save(self.era.model_copy(update={"lore": []}))
        files = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        out = self.move(dry_run=True)
        self.assertEqual((out["moved"], out["lore_missing"], out["revision"]), (False, ["Vault"], self.rev))   # not the narrator's
        self.assertEqual(files, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_something_known_that_is_not_there_needs_force(self):
        self.t.catalog.worlds.save(self.era.model_copy(update={"lore": []}))
        with self.assertRaisesRegex(Refused, "Vault"):
            self.move()
        self.assertEqual(self.state().state_revision, self.rev)
        self.assertTrue(self.move(force=True)["moved"])

    def test_the_day(self):
        self.assertEqual(self.move(on="1890-06-01", dry_run=True)["on"], "1890-06-01")
        self.move(on="1890-06-01")
        later = self.t.catalog.worlds.save(self.era.model_copy(update={"id": "later", "starts": "1920-01-01", "ends": ""}))
        near = self.t.catalog.scenarios.save(Scenario(name="Near", world_id=self.era.id, starts_on="1890-05-04"))
        self.assertEqual(self.move(scenario_id=near.id, dry_run=True)["on"], "1890-06-01")               # that world has the day
        self.assertEqual(self.move(world_id=later.id, scenario_id="", dry_run=True)["on"], "1920-01-01")   # that one doesn't
        with self.assertRaises(Refused):
            self.move(scenario_id=near.id, on="soon")

    def test_what_is_refused(self):
        for kw, err in (({"world_id": "nope"}, NotFound), ({"scenario_id": "nope"}, NotFound), ({"world_id": self.setting.id}, Refused),
                        ({"scenario_id": self.old_story.id}, Refused), ({"revision": 1}, RevisionClash),
                        ({"world_id": self.old.id, "scenario_id": self.old_story.id}, Refused)):
            with self.assertRaises(err, msg=str(kw)):
                self.move(**kw)
        with service._Writing(self.t, self.cid), self.assertRaisesRegex(Refused, "being written"):
            self.move()
        self.assertEqual(self.state().state_revision, self.rev)

    def test_back_to_before_it_is_refused_but_a_branch_plays_there(self):
        self.move()
        after = self.move(world_id=self.old.id, scenario_id="", force=True)["revision"]
        with self.assertRaisesRegex(Refused, "moved to another world"):
            service.rollback(self.t, self.cid, self.rev)
        with self.assertRaises(RevisionClash):
            service.retake_base(self.t, self.cid)
        places = {}
        for rev in (self.rev, self.rev + 1, after):
            c = service.branch(self.t, self.cid, rev).campaign
            places[rev] = (c.world_id, c.scenario_id)
        self.assertEqual(places, {self.rev: (self.old.id, self.old_story.id), self.rev + 1: (self.era.id, self.story.id),
                                  after: (self.old.id, "")})
        st = self.state()
        self.t.campaigns.commit(self.cid, [Event(type="note")], st, st.state_revision)
        service.rollback(self.t, self.cid, after)                          # after it is as always
        self.assertEqual(self.t.campaigns.load_campaign(self.cid).world_id, self.old.id)

    def test_the_route(self):
        body = {"world_id": self.era.id, "scenario_id": self.story.id}
        out = self.post(f"/campaigns/{self.cid}/move", {**body, "dry_run": True}, 200).json()
        self.assertFalse(out["moved"])
        self.assertTrue(self.post(f"/campaigns/{self.cid}/move", body, 200).json()["moved"])
        self.post(f"/campaigns/{self.cid}/move", body, 400)
        player = self.c.get(f"{self.base}/campaigns/{self.cid}/export").text
        self.assertNotIn("campaign_moved", player)
        self.model.tokens = ["The lamp burns blue."]
        self.post(f"/campaigns/{self.cid}/turn", {"input": "I light it."}, 200)
        self.assertIn("ERA-RULES", json.dumps(self.model.prompts, default=str))


if __name__ == "__main__":
    unittest.main()
