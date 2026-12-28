"""A player character made from a template plays that template: a campaign has one of them (PLAY_AS_CAST_PLAN.md S-1).

    .venv/bin/python -m unittest campaign.tests.test_play_as_cast
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from campaign import adventure, knowledge, layers, narrator, player_view, seedpack, service
from campaign.files import open_tenant
from campaign.models import (CastChange, CharacterKnowledge, Event, LoreEntry, MoveRequest, Person, PlayerCharacter, Scenario,
                             SeedRelationship, Template, TimelineEvent, World)
from campaign.ports import Refused
from campaign.tests.test_api import ApiBase

SECRET, SEEN, PLAIN = "PATTERN-7k2", "TRUMP-7k2", "THRONE-7k2"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.t = open_tenant(self.root)
        self.cat = self.t.catalog
        self.corwin = self.cat.templates.save(Template(
            name="Corwin", description="A prince.", seed_id="corwin", aliases=["Carl Corey"], secret_ids=["own"],
            relationships=[SeedRelationship(character_id="flora", type="sister")],
            people=[Person(name="Bill Roth", relation="lawyer", about="Practises upstate")]))
        self.random = self.cat.templates.save(Template(
            name="Random", description="A gambler.", seed_id="random",
            relationships=[SeedRelationship(character_id="corwin", type="brother", initial_attitude="Wary")]))
        self.flora = self.cat.templates.save(Template(name="Flora", description="A hostess.", seed_id="flora"))
        self.world = self.cat.worlds.save(World(
            name="Amber", cast=[self.corwin.id, self.random.id, self.flora.id], starts="1970-01-05",
            timeline=[TimelineEvent(id="crash", on="1970-01-01", what="CRASH-7k2", access=[self.corwin.id], after="restricted")],
            lore=[LoreEntry(id="own", name="Own", content=SECRET, visibility="narrator", constant=True),
                  LoreEntry(id="seen", name="Seen", content=SEEN, visibility="restricted", access=[self.corwin.id], constant=True),
                  LoreEntry(id="plain", name="Plain", content=PLAIN, visibility="restricted", access=[self.random.id],
                            constant=True)]))
        self.sc = self.cat.scenarios.save(Scenario(
            name="Greenwood", world_id=self.world.id, cast=[self.corwin.id, self.flora.id],
            initial_state={"core_ai_id": self.corwin.id}))
        self.pc = self.cat.players.save(PlayerCharacter(name="Corwin", description="Me.", template_id=self.corwin.id))
        self.plain = self.cat.players.save(PlayerCharacter(name="Wren", description="Someone else."))

    def start(self, *pcs, scenario=True):
        ids = [p.id for p in pcs or (self.pc,)]
        return service.start(self.t, self.world.id, ids[0], self.sc.id if scenario else "", player_ids=ids[1:])

    def names(self, state):
        return sorted(m.display_name for m in state.cast.values())

    def known(self, p, pc=None):
        pc = pc or p.player
        scene = service.scene_for(p, self.t, "I look around.")
        ts = narrator.member_templates(scene)
        return {e.id for e in narrator.all_lore(scene, whole_cast=True)
                if knowledge.knows(e, p.state, p.members[pc.id], ts, pc)}

    def assertOne(self, p):
        self.assertEqual(self.names(p.state), ["Bill Roth", "Corwin", "Flora", "Random"])
        self.assertEqual(p.state.cast[p.members[self.pc.id]].role, "player")


class Starts(Base):
    def test_there_is_one_of_them_and_the_others_know_them(self):
        p = self.start()
        self.assertOne(p)
        me, st = self.pc.id, p.state
        self.assertEqual([st.cast[m].display_name for m in st.present()], ["Corwin", "Flora"])
        brother = st.edge(self.random.id, me)
        self.assertEqual((brother.relation, brother.note, brother.has_met), ("brother", "brother; Wary", True))
        self.assertTrue(st.edge(self.flora.id, me).has_met)            # only his own card says they've met
        self.assertEqual(st.edge(self.flora.id, me).relation, "")
        bill = next(m for m in st.cast.values() if m.display_name == "Bill Roth")
        self.assertEqual((bill.profile, st.edge(bill.id, me).relation), ("lawyer of Corwin: Practises upstate", "lawyer"))
        self.assertIsNone(next((m for m in st.cast.values() if m.role == "primary_ai"), None))
        self.assertEqual(self.cat.worlds.get(self.world.id).cast, self.world.cast)       # nothing in the catalog changed
        self.assertEqual(self.cat.scenarios.get(self.sc.id).cast, self.sc.cast)

    def test_they_know_what_the_template_knew_and_no_more(self):
        p = self.start()
        self.assertEqual(self.known(p), {"own", "seen", "crash"})
        self.assertEqual(self.known(self.start(self.plain)), set())
        scene = service.scene_for(p, self.t, "I look around.")
        text = json.dumps(narrator.compile_turn(scene, 16384).messages)
        self.assertIn("Corwin knows it.", text)
        core = json.dumps(narrator.compile_core(scene, p.state.cast[self.flora.id], 16384).messages)
        self.assertNotIn(SECRET, core)
        self.assertNotIn(SEEN, core)

    def test_without_a_scenario_and_under_another_name(self):
        carl = self.cat.players.save(PlayerCharacter(name="Carl", template_id=self.corwin.id))
        self.cat.templates.save(self.random.model_copy(update={"people": [Person(name="Corwin", relation="brother")]}))
        p = self.start(carl, scenario=False)
        self.assertEqual(self.names(p.state), ["Bill Roth", "Carl", "Flora", "Random"])
        self.assertEqual(p.state.cast[carl.id].aliases, ["Corwin", "Carl Corey"])

    def test_what_the_scenario_says_they_know(self):
        sc = self.cat.scenarios.save(self.sc.model_copy(update={"initial_state": {"knowledge": [
            CharacterKnowledge(character_id=self.corwin.id, fact_id="plain").model_dump()]}}))
        self.assertIn("plain", self.known(service.start(self.t, self.world.id, self.pc.id, sc.id)))

    def test_a_story_that_leaves_them_out_still_knows_who_they_are(self):
        self.sc = self.cat.scenarios.save(Scenario(name="Without", world_id=self.world.id, leaves_out=[self.corwin.id]))
        p = self.start()
        self.assertOne(p)
        self.assertEqual(p.state.edge(self.random.id, self.pc.id).relation, "brother")

    def test_a_player_without_the_field_or_with_one_that_means_nothing_here(self):
        elsewhere = self.cat.templates.save(Template(name="Ganelon"))
        base = self.start(self.plain).state
        for tid in ("gone", elsewhere.id):
            pc = self.cat.players.save(self.plain.model_copy(update={"template_id": tid}))
            st = self.start(pc).state
            self.assertEqual(self.names(st), self.names(base))
            self.assertEqual(st.cast[pc.id], base.cast[pc.id])
        self.assertIn("Corwin", self.names(base))

    def test_two_players_cant_be_the_same_one(self):
        again = self.cat.players.save(PlayerCharacter(name="Carl", template_id=self.corwin.id))
        with self.assertRaisesRegex(Refused, "someone already plays them"):
            self.start(self.pc, again)
        self.assertEqual(self.t.campaigns.list_campaigns(), [])

    def test_the_second_player_can_be_one_too(self):
        p = self.start(self.plain, self.pc)
        self.assertEqual(self.names(p.state), ["Bill Roth", "Corwin", "Flora", "Random", "Wren"])
        self.assertEqual(p.state.edge(self.random.id, self.pc.id).relation, "brother")
        self.assertIsNone(p.state.edge(self.random.id, self.plain.id))
        self.assertEqual((self.known(p, self.pc), self.known(p, self.plain)), ({"own", "seen", "crash"}, set()))


class PlaysOn(Base):
    def turn(self, cid):
        st = service.load(self.t, cid).state
        return self.t.campaigns.commit(cid, [Event(type="narration", source="model", payload={"text": "Rain."})], st,
                                       st.state_revision)

    def test_a_later_turn_and_a_branch(self):
        cid = self.start().campaign.id
        rev = self.turn(cid).state_revision
        self.turn(cid)
        self.assertOne(service.load(self.t, cid))
        copy = self.cat.players.save(self.pc.model_copy(update={"id": "copy"}))
        for kw in ({}, {"player_id": copy.id}):
            b = service.branch(self.t, cid, rev, **kw)
            self.assertEqual(self.names(b.state), ["Bill Roth", "Corwin", "Flora", "Random"])
            self.assertEqual(self.known(b), {"own", "seen", "crash"})

    def test_a_move_and_back(self):
        far = self.cat.worlds.save(World(name="Shadow", cast=[self.flora.id], lore=self.world.lore))
        cid = self.start().campaign.id
        out = service.move(self.t, cid, MoveRequest(world_id=far.id, scenario_id="", force=True))
        self.assertEqual(out["cast_missing"], ["Random"])                      # not the player
        self.assertOne(service.load(self.t, cid))
        self.assertLessEqual({"own", "seen"}, self.known(service.load(self.t, cid)))
        service.move(self.t, cid, MoveRequest(world_id=self.world.id, scenario_id="", force=True))
        self.assertOne(service.load(self.t, cid))

    def test_the_template_is_deleted(self):
        cid = self.start().campaign.id
        service.delete_template(self.t, self.corwin.id)
        p = service.load(self.t, cid)
        self.assertOne(p)
        narrator.compile_turn(service.scene_for(p, self.t, "I look around."), 16384)

    def test_set_later_where_they_are_already_in_the_cast(self):
        cid = self.start(self.plain).campaign.id
        self.cat.players.save(self.plain.model_copy(update={"template_id": self.corwin.id}))
        p = service.load(self.t, cid)
        self.assertEqual((p.state.cast[self.plain.id].template_id, p.state.cast[self.corwin.id].display_name), ("", "Corwin"))
        self.assertIn(self.corwin.id, p.templates)
        self.assertEqual(self.known(p), set())

    def test_joining(self):
        cid = self.start(self.plain).campaign.id
        with self.assertRaisesRegex(Refused, "they are already in this story"):
            service.add_player(self.t, cid, self.pc.id)
        cid = self.start().campaign.id
        again = self.cat.players.save(PlayerCharacter(name="Carl", template_id=self.corwin.id))
        with self.assertRaisesRegex(Refused, "someone already plays them"):
            service.add_player(self.t, cid, again.id)
        self.assertNotIn(again.id, self.t.campaigns.load_campaign(cid).player_ids)

    def test_joining_as_someone_new_to_the_world(self):
        dara = self.cat.templates.save(Template(name="Dara", seed_id="dara"))
        cid = self.start().campaign.id
        self.cat.worlds.save(self.world.model_copy(update={"cast": [*self.world.cast, dara.id]}))
        self.cat.templates.save(self.random.model_copy(update={
            "relationships": [SeedRelationship(character_id="dara", type="uncle")]}))
        pc = self.cat.players.save(PlayerCharacter(name="Dara", template_id=dara.id))
        service.add_player(self.t, cid, pc.id)
        p = service.load(self.t, cid)
        self.assertEqual((p.state.cast[pc.id].template_id, p.state.edge(self.random.id, pc.id).relation), (dara.id, "uncle"))
        service.remove_player(self.t, cid, pc.id)
        other = self.cat.players.save(PlayerCharacter(name="Dara II", template_id=dara.id))
        service.add_player(self.t, cid, other.id)                              # the first one left
        p = service.load(self.t, cid)
        self.assertEqual((p.state.cast[pc.id].template_id, p.state.cast[other.id].template_id), ("", dara.id))
        with self.assertRaisesRegex(Refused, "someone already plays them"):
            service.add_player(self.t, cid, pc.id)

    def test_nobody_else_becomes_them(self):
        p = self.start()
        bill = next(m.id for m in p.state.cast.values() if m.display_name == "Bill Roth")
        with self.assertRaisesRegex(Refused, "someone already plays them"):
            service.change_cast(self.t, p.campaign.id, bill, CastChange(action="link", template_id=self.corwin.id))

    def test_the_other_players_see_their_own_picture_not_the_templates(self):
        p = self.start(self.plain, self.pc)
        ts = {**p.templates, self.corwin.id: self.corwin.model_copy(update={"image": "data:image/png;base64,AA=="})}
        seen = next(x for x in player_view.cast(p.state, ts, self.plain.id) if x["id"] == self.pc.id)
        self.assertFalse(seen["portrait"])


class Files(Base):
    def test_a_pack_brings_them_both_and_they_are_still_one(self):
        sc = self.cat.scenarios.save(self.sc.model_copy(update={"player_id": self.pc.id}))
        raw, _ = adventure.export_scenario(self.t, sc.id, player=True)
        there = open_tenant(self.root / "other")
        r = adventure.import_pack(there, adventure.read_pack(raw))
        pc = there.catalog.players.get(r["player_id"])
        self.assertNotEqual(pc.template_id, self.corwin.id)
        self.assertEqual(there.catalog.templates.get(pc.template_id).name, "Corwin")
        st = service.start(there, r["world_id"], pc.id, r["scenario_id"]).state
        self.assertEqual(self.names(st), ["Bill Roth", "Corwin", "Flora", "Random"])


    def test_a_seed_pack_names_them_by_its_own_id(self):
        from campaign.tests.test_imports import write_pack
        folder = write_pack(self.root)
        f = folder / "personas" / "wren.json"
        f.write_text(json.dumps({**json.loads(f.read_text()), "template_id": "mara"}))
        for replace in (False, True):                                          # the second finds what the first made
            seedpack.import_pack(seedpack.read_pack(folder), self.t, replace=replace)
            wren = next(p for p in self.cat.players.list() if p.seed_id == "wren")
            self.assertEqual(self.cat.templates.get(wren.template_id).seed_id, "mara")


class Api(ApiBase):
    def test_a_client_that_doesnt_know_the_field_keeps_it(self):
        made = self.c.post(self.base + "/players", json={"name": "Corwin", "template_id": "t1"}).json()
        self.assertEqual(made["template_id"], "t1")
        old = {k: v for k, v in made.items() if k != "template_id"}
        put = lambda body: self.c.put(f"{self.base}/players/{made['id']}", json=body).json()["template_id"]   # noqa: E731
        self.assertEqual((put(old), put({**made, "template_id": ""})), ("t1", ""))


class Layers(unittest.TestCase):
    def test_only_the_played_ones_go(self):
        w = World(cast=["a", "b"])
        self.assertIs(layers.without_played(w, [PlayerCharacter(), PlayerCharacter(template_id="z")]), w)
        self.assertEqual(layers.without_played(w, [PlayerCharacter(template_id="a")]).cast, ["b"])


if __name__ == "__main__":
    unittest.main()
