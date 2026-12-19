"""Port phase 5b (CAMPAIGN_PORT_PLAN.md): cards, persona files, World Info, seed packs and the
whimsy_cast import (narrative_engine#7). Ported from Whimsy's tests/test_rpg_data_layer.py
(seed packs), tests/test_worldinfo.py and tests/test_persona_character.py (import), plus the
cast round trip.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from campaign import adventure, castimport, convert, seedpack, service, worldinfo
from campaign.files import open_tenant
from campaign.models import CastChange, LoreEntry, Template, World
from campaign.ports import NotFound, Refused
from campaign.tests.test_api import ApiBase
from campaign.tests.test_narrator import StubModel, run

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16

CARD = {"spec": "chara_card_v2", "spec_version": "2.0", "data": {
    "name": "Mara Vell", "description": "The lamplighter.", "personality": "Dry.", "first_mes": "Late again.",
    "mes_example": "<START>\n{{char}}: Hm.", "scenario": "The pier at dusk.", "tags": ["harbor"],
    "alternate_greetings": ["Evening."], "creator": "me", "odd_key": 7,
    "character_book": {"entries": [
        {"keys": ["debt"], "content": "Mara owes the sea.", "name": "The debt", "priority": 50,
         "extensions": {"whimsy": {"id": "debt", "visibility": "narrator", "min_stage": "Friend"}, "depth": 4},
         "weird": True},
        {"keys": [], "content": "   "}]},
    "extensions": {"whimsy": {"speech_style": "Short sentences.", "goals": ["Keep the lights"],
                              "secret_ids": ["debt"], "aliases": ["The Lamplighter"], "groups": ["family"],
                              "agency": {"omniscient": True}, "relationships": [{"character_id": "wren", "type": "aunt"}]},
                   "pantheon": {"people": [{"name": "Jory Pike", "relation": "apprentice"}], "scene_beats": [1]},
                   "talkativeness": 0.5}}}


class Cards(unittest.TestCase):
    def test_a_v2_card_becomes_a_template_and_keeps_the_rest(self):
        t = convert.template_from_card(CARD)
        self.assertEqual((t.name, t.description, t.personality, t.first_line), ("Mara Vell", "The lamplighter.", "Dry.", "Late again."))
        self.assertEqual(t.example_dialogue, "<START>\n{{char}}: Hm.")
        self.assertEqual((t.speech_style, t.goals, t.secret_ids, t.aliases, t.groups),
                         ("Short sentences.", ["Keep the lights"], ["debt"], ["The Lamplighter"], ["family"]))
        self.assertTrue(t.agency.omniscient)
        self.assertTrue(t.agency.can_initiate_scenes)                          # defaults fill the rest
        self.assertEqual([(r.character_id, r.type) for r in t.relationships], [("wren", "aunt")])
        self.assertEqual([p.name for p in t.people], ["Jory Pike"])
        self.assertEqual([(e.id, e.visibility, e.priority) for e in t.lore], [("debt", "narrator", 50)])   # the empty entry went
        self.assertEqual(t.lore[0].extensions, {"depth": 4, "_card": {"weird": True}, "min_stage": "Friend"})
        card = t.extra["card"]
        self.assertEqual((card["scenario"], card["alternate_greetings"], card["unmapped"]), ("The pier at dusk.", ["Evening."], {"odd_key": 7}))
        self.assertEqual(card["extensions"], {"whimsy": {"scene_beats": [1]}, "talkativeness": 0.5})

    def test_whimsy_settings_beside_the_rpg_fields_are_read_and_written_back_there(self):
        ext = {"whimsy": {"speech_style": "Short sentences.", "seed_pack": "harbor", "starters": ["Hi"],
                          "people": [{"name": "Jory Pike", "relation": "apprentice"}]}}
        t = convert.template_from_card({"spec": "chara_card_v2", "data": {"name": "Mara", "extensions": ext}})
        self.assertEqual((t.speech_style, [p.name for p in t.people]), ("Short sentences.", ["Jory Pike"]))
        self.assertEqual(t.extra["card"]["extensions"], {"whimsy": {"starters": ["Hi"]}})
        out = adventure.template_out(t)["extensions"]
        self.assertEqual(set(out), {"whimsy"})
        self.assertEqual((out["whimsy"]["starters"], out["whimsy"]["speech_style"], out["whimsy"]["people"][0]["name"]),
                         (["Hi"], "Short sentences.", "Jory Pike"))

    def test_a_template_stored_with_the_older_key_goes_out_under_the_new_one(self):
        t = Template(name="Mara", extra={"card": {"extensions": {"pantheon": {"scene_beats": [1]}, "talkativeness": 0.5}}})
        out = adventure.template_out(t)["extensions"]
        self.assertNotIn("pantheon", out)
        self.assertEqual((out["whimsy"]["scene_beats"], out["talkativeness"]), ([1], 0.5))
        with self.assertRaises(ValueError):
            convert.template_from_card({"spec": "chara_card_v2", "data": {"description": "no name"}})

    def test_an_npc_seed_becomes_a_template(self):
        t = convert.template_from_seed({"id": "nimue", "name": "Nimue", "nature": "The Lady of the Lake.",
                                        "background": "Old.", "appearance": "Silver hair", "motivations": ["Watch"],
                                        "agency": {"can_disagree_with_player": False}, "magic": "water"}, "nimue")
        self.assertEqual((t.seed_id, t.goals), ("nimue", ["Watch"]))
        self.assertEqual(t.description, "The Lady of the Lake.\n\nOld.\n\nAppearance: Silver hair")
        self.assertFalse(t.agency.can_disagree_with_player)
        self.assertEqual(t.extra["seed"], {"magic": "water"})


class Players(unittest.TestCase):
    def test_the_three_persona_formats(self):
        own = convert.players_from({"spec": "whimsy_persona", "data": {"name": "Wren", "pronouns": "she/her",
                                                                      "secrets": [{"id": "sister", "text": "Drowned."}]}})
        self.assertEqual((own[0].name, own[0].secrets[0].text), ("Wren", "Drowned."))
        brief = convert.players_from({"id": "brian", "name": "Brian", "birth_year": 1977,
                                      "appearance": {"height": "6 ft", "eyes": "Vivid blue; Nimue's Gaze", "portrait": "b.png"},
                                      "magic": {"inheritance": "Halden", "potential": "High", "abilities": ["Sight"],
                                                "limitations": "Untrained"},
                                      "secrets": ["possible_pendragon_heir", "He dreams of water."],
                                      "control": {"ai_may_control_actions": True, "mode": "x"}, "world_id": "haldon"})[0]
        self.assertEqual(brief.age, "Born 1977")
        self.assertEqual(brief.appearance, "6 ft; Vivid blue eyes; Nimue's Gaze")
        self.assertEqual((brief.abilities, brief.limitations), ("Halden (high potential): Sight", "Untrained"))
        self.assertEqual([(s.id, s.text) for s in brief.secrets][0], ("possible_pendragon_heir", ""))
        self.assertEqual(brief.secrets[1].text, "He dreams of water.")
        self.assertTrue(brief.control.actions and not brief.control.dialogue)
        self.assertEqual(brief.extra, {"appearance": {"portrait": "b.png"}, "control": {"mode": "x"}, "world_id": "haldon"})
        st = convert.players_from({"personas": {"a.png": "Ana", "b.png": "Bo"},
                                   "persona_descriptions": {"a.png": {"description": "Tall.", "position": 0}}})
        self.assertEqual([(p.name, p.description) for p in st], [("Ana", "Tall."), ("Bo", "")])
        self.assertEqual(st[0].extra["sillytavern"], {"avatar": "a.png", "position": 0})
        with self.assertRaises(ValueError):
            convert.players_from({"title": "no name"})


class WorldInfo(unittest.TestCase):
    def test_a_world_goes_out_and_back_without_loss(self):
        mara = Template(id="t-mara", name="Mara Vell")
        world = World(name="Harbor", rules="Fog.", narrator_guidance="Quiet.", cast=["t-mara"],
                      lore=[LoreEntry(id="debt", name="The debt", keys=["debt"], content="Owed.", visibility="narrator",
                                      access=["t-mara"], priority=50, extensions={"depth": 4, "min_stage": "Friend"}),
                            LoreEntry(id="fog", name="Fog", constant=True, content="Never lifts.", position="after_char")])
        out = worldinfo.export_world(world, {"t-mara": mara})
        self.assertEqual(out["entries"]["0"]["depth"], 4)                      # SillyTavern's own setting
        self.assertEqual(out["entries"]["0"]["extensions"]["whimsy"]["access"], ["Mara Vell"])
        other = Template(id="t-other", name="Mara Vell")                       # another project's template
        back, warnings = worldinfo.parse(json.loads(json.dumps(out)), {"t-other": other})
        self.assertEqual(warnings, [])
        self.assertEqual((back.name, back.rules, back.cast), ("Harbor", "Fog.", ["t-other"]))
        a, b = back.lore
        self.assertEqual((a.id, a.visibility, a.access, a.priority), ("debt", "narrator", ["t-other"], 50))
        self.assertEqual(a.extensions, {"depth": 4, "min_stage": "Friend", "display_index": 0})
        self.assertEqual((b.constant, b.position), (True, "after_char"))

    def test_a_sillytavern_file_and_a_card_book(self):
        st = {"name": "Lore", "entries": {"1": {"uid": 1, "key": ["b"], "comment": "B", "content": "Bee.", "displayIndex": 1,
                                                "sticky": 2, "newThing": "x"},
                                          "0": {"uid": 0, "key": "a", "comment": "A", "content": "Ay.", "displayIndex": 0,
                                                "disable": True, "extensions": {"whimsy": {"access": ["Nobody"]}}},
                                          "2": {"uid": 2, "key": [], "content": " "}}}
        w, warnings = worldinfo.parse(st, {})
        self.assertEqual([e.name for e in w.lore], ["A", "B"])                # display order
        self.assertFalse(w.lore[0].enabled)
        self.assertEqual(w.lore[1].extensions["sticky"], 2)
        self.assertEqual(w.lore[1].extensions["_st"], {"newThing": "x"})
        self.assertIn("note A: no template called Nobody in this project", warnings)
        self.assertIn("1 empty note left out", warnings)
        card_world, _ = worldinfo.parse(CARD, {}, name="From a card")
        self.assertEqual((card_world.name, [e.id for e in card_world.lore]), ("From a card", ["debt"]))
        with self.assertRaises(ValueError):
            worldinfo.parse({"name": "x"}, {})


# --------------------------------------------------------------------------
# Seed packs
# --------------------------------------------------------------------------
def write_pack(root: Path) -> Path:
    pack = root / "harbor"
    for sub in ("characters", "personas", "lore", "scenarios", "assets/portraits"):
        (pack / sub).mkdir(parents=True)
    (pack / "world.json").write_text(json.dumps({"id": "harbor", "name": "Lantern Harbor", "rules": ["Fog never lifts."],
                                                "cast": ["mara", "tom", "ghost"], "theme": "noir"}))
    (pack / "narrator.md").write_text("Keep it quiet.")
    (pack / "characters" / "mara.json").write_text(json.dumps({"id": "mara", "name": "Mara Vell", "nature": "Lamplighter.",
                                                               "secret_ids": ["debt"], "relationships": [{"character_id": "wren", "type": "aunt"},
                                                                                                         {"character_id": "nobody", "type": "x"}]}))
    (pack / "characters" / "tom.json").write_text(json.dumps(CARD | {"data": {**CARD["data"], "name": "Old Tom",
                                                                              "extensions": {}}}))
    (pack / "characters" / "broken.json").write_text("{not json")
    (pack / "personas" / "wren.json").write_text(json.dumps({"id": "wren", "name": "Wren", "secrets": ["sister"]}))
    (pack / "lore" / "notes.json").write_text(json.dumps({"entries": [
        {"id": "debt", "title": "The debt", "keywords": ["debt"], "content": "Owed.", "visibility": "secret-ish",
         "access": ["mara", "nobody"]},
        {"id": "pier", "title": "The pier", "keywords": ["pier"], "content": "Old."}]}))
    (pack / "scenarios" / "arrival.json").write_text(json.dumps({
        "id": "arrival", "name": "Arrival", "premise": "Wren arrives.", "start_location": "The pier",
        "cast": ["mara"], "player_id": "wren", "opening": "The ferry docks.",
        "initial_state": {"world_id": "harbor", "undiscovered_secret_ids": ["vault"],
                          "relationships": {"tom": {"has_met": False}}}}))
    (pack / "assets" / "portraits" / "mara.png").write_bytes(PNG)
    os.symlink("/etc/passwd", pack / "characters" / "link.json")
    return pack


class SeedPacks(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.t = open_tenant(self.tmp / "store", "local")

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_pack_is_read_checked_and_imported(self):
        pack = seedpack.read_pack(write_pack(self.tmp))
        self.assertEqual(sorted(pack.templates), ["mara", "tom"])            # the symlink and broken file aren't
        self.assertEqual([x.split(":")[0] for x in pack.skipped], ["characters/broken.json"])   # never the link
        self.assertEqual(pack.world.narrator_guidance, "Keep it quiet.")
        self.assertEqual(pack.world.rules, "- Fog never lifts.")
        self.assertEqual(pack.world.extra, {"theme": "noir"})
        self.assertEqual(pack.world.lore[0].visibility, "narrator")           # unknown label: narrator-only
        for w in ("world cast: ghost has no character file", "lore debt: access names nobody, who isn't in the pack",
                  "persona wren: secret sister has no text yet", "character mara: relationship with nobody, who isn't in the pack"):
            self.assertIn(w, pack.warnings)
        report = seedpack.import_pack(pack, self.t)
        self.assertIn("scenario arrival: undiscovered_secret_ids names vault, which has no lore entry or secret", report["warnings"])
        cat = self.t.catalog
        mara = next(x for x in cat.templates.list() if x.seed_id == "mara")
        tom = next(x for x in cat.templates.list() if x.seed_id == "tom")
        wren = cat.players.list()[0]
        world = cat.worlds.get(report["world_id"])
        self.assertEqual(world.cast, [mara.id, tom.id])
        self.assertEqual(world.lore[0].access, [mara.id])
        self.assertEqual(mara.image, base64.b64encode(PNG).decode())
        sc = cat.scenarios.list()[0]
        self.assertEqual((sc.world_id, sc.cast, sc.player_id), (world.id, [mara.id], wren.id))
        self.assertEqual(sc.initial_state["relationships"], {tom.id: {"has_met": False}})
        self.assertEqual([o.text for o in sc.opening], ["The ferry docks."])
        # A campaign starts from it, and the seeded aunt knows Wren.
        p = service.start(self.t, world.id, wren.id, sc.id)
        self.assertEqual(p.state.edge(mara.id, wren.id).relation, "aunt")
        self.assertFalse(p.state.edge(tom.id, wren.id).has_met)

    def test_a_second_import_finds_what_the_first_made(self):
        pack_dir = write_pack(self.tmp)
        first = seedpack.import_pack(seedpack.read_pack(pack_dir), self.t)
        mara = next(x for x in self.t.catalog.templates.list() if x.seed_id == "mara")
        self.t.catalog.templates.save(mara.model_copy(update={"description": "Edited."}))
        again = seedpack.import_pack(seedpack.read_pack(pack_dir), self.t)
        self.assertEqual((again["created"], len(again["kept"])), ([], len(first["created"])))
        self.assertEqual(self.t.catalog.templates.get(mara.id).description, "Edited.")       # edits stay
        replaced = seedpack.import_pack(seedpack.read_pack(pack_dir), self.t, replace=True)
        self.assertEqual(len(replaced["updated"]), len(first["created"]))
        after = self.t.catalog.templates.get(mara.id)
        self.assertEqual((after.description, after.created_at), ("Lamplighter.", mara.created_at))   # same id
        self.assertEqual(len(self.t.catalog.templates.list()), 2)

    def test_a_dry_run_writes_nothing(self):
        report = seedpack.import_pack(seedpack.read_pack(write_pack(self.tmp)), self.t, dry_run=True)
        self.assertTrue(report["created"])
        self.assertEqual((self.t.catalog.templates.list(), self.t.catalog.worlds.list()), ([], []))

    def test_a_pack_without_a_world_or_with_a_bad_one_stops(self):
        with self.assertRaises(seedpack.PackError):
            seedpack.read_pack(self.tmp)
        (self.tmp / "world.json").write_text("[1]")
        with self.assertRaises(seedpack.PackError):
            seedpack.read_pack(self.tmp)

    def test_a_zip_is_unpacked_safely(self):
        pack_dir = write_pack(self.tmp)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for p in pack_dir.rglob("*"):
                if p.is_file() and not p.is_symlink():
                    z.write(p, "harbor/" + str(p.relative_to(pack_dir)))
        pack, folder = seedpack.read_zip(buf.getvalue())
        folder.cleanup()
        self.assertEqual(sorted(pack.templates), ["mara", "tom"])
        bad = io.BytesIO()
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("world.json", "{}")
            z.writestr("../escape.json", "{}")
        with self.assertRaises(seedpack.PackError) as e:
            seedpack.read_zip(bad.getvalue())
        self.assertIn("unsafe path", str(e.exception))
        with self.assertRaises(seedpack.PackError):
            seedpack.read_zip(b"not a zip")


# --------------------------------------------------------------------------
# whimsy_cast import (narrative_engine#7)
# --------------------------------------------------------------------------
class CastImport(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.src = open_tenant(self.tmp / "a", "local")
        self.dst = open_tenant(self.tmp / "b", "local")
        cat = self.src.catalog
        mara = cat.templates.save(Template(name="Mara Vell", secret_ids=["debt"], seed_id="mara",
                                           relationships=[{"character_id": "wren", "type": "aunt"}]))
        tom = cat.templates.save(Template(name="Old Tom"))
        world = cat.worlds.save(World(name="Lantern Harbor", cast=[mara.id, tom.id],
                                      lore=[LoreEntry(id="debt", name="The debt", keys=["debt"], content="Owed.",
                                                      visibility="narrator"),
                                            LoreEntry(id="pier", name="The pier", keys=["pier"], content="Old.")]))
        from campaign.models import PlayerCharacter
        wren = cat.players.save(PlayerCharacter(name="Wren", seed_id="wren"))
        self.cid = service.start(self.src, world.id, wren.id).campaign.id
        self.mara, self.tom, self.wren = mara, tom, wren
        model = StubModel()
        model.tokens = ['[Mara Vell] "The pier is old."\n\n[Clerk] "Next."']
        run(service.turn(self.src, model, self.cid, "I ask Mara about the pier."))
        service.change_cast(self.src, self.cid, tom.id, CastChange(action="notes", text="Owes Wren."))

    def tearDown(self):
        self._tmp.cleanup()

    def test_an_exported_campaign_comes_back_as_a_new_one(self):
        out = service.export(self.src, self.cid, secrets=True)
        r = castimport.import_cast(self.dst, json.loads(json.dumps(out)))
        v = service.view(self.dst, r["campaign_id"])
        st = self.dst.campaigns.load_state(r["campaign_id"])
        player = self.dst.catalog.players.get(r["player_id"])
        self.assertEqual(player.name, "Wren")
        self.assertEqual(st.player().id, player.id)                           # the player member took the new id
        clerk = next(m for m in st.cast.values() if m.display_name == "Clerk")
        self.assertEqual((clerk.tier, clerk.template_id), ("ephemeral", ""))
        mara = next(m for m in st.cast.values() if m.display_name == "Mara Vell")
        self.assertEqual(mara.id, self.mara.id)                               # member ids kept
        self.assertNotEqual(mara.template_id, self.mara.id)                   # a template of this project
        self.assertEqual(self.dst.catalog.templates.get(mara.template_id).name, "Mara Vell")
        self.assertEqual(st.cast[self.tom.id].notes, "Owes Wren.")
        e = st.edge(mara.id, player.id)
        self.assertTrue(e.has_met)
        self.assertEqual(e.relation, "aunt")
        self.assertIn((mara.id, "debt"), {(k.character_id, k.fact_id) for k in st.knowledge})
        src_events = self.src.campaigns.read_timeline(self.cid)
        got = self.dst.campaigns.read_events(r["campaign_id"])
        self.assertEqual([x.id for x in got[:-1]], [x.id for x in src_events])   # ids kept, in order
        self.assertEqual(got[-1].type, "campaign_imported")
        narration = next(x for x in got if x.type == "narration" and x.source == "model")
        self.assertIn(player.id, narration.payload["present"])
        world = self.dst.catalog.worlds.get(r["world_id"])
        self.assertEqual({x.id for x in world.lore}, {"debt", "pier"})
        self.assertIn(mara.template_id, world.cast)
        self.assertEqual(len(world.cast), 2)                                   # Mara and Tom, the side characters
        self.assertEqual(v["campaign"]["branched_from"]["campaign_id"], self.cid)
        # It plays on.
        model = StubModel()
        model.tokens = ["[Mum] Hello."]
        done = run(service.turn(self.dst, model, r["campaign_id"], "I wave."))[-1]
        self.assertTrue(done["done"])

    def test_a_second_import_uses_the_templates_the_first_made(self):
        out = service.export(self.src, self.cid)
        castimport.import_cast(self.dst, out)
        r = castimport.import_cast(self.dst, out, player_id=self.dst.catalog.players.list()[0].id)
        self.assertIn("template Mara Vell", r["used"])
        self.assertEqual(len(self.dst.catalog.templates.list()), 2)
        self.assertEqual(len(self.dst.catalog.players.list()), 1)
        self.assertIn("the file is the player's view: facts only the narrator knew aren't in it", r["warnings"])

    def test_an_existing_world_is_not_written_to(self):
        world = self.dst.catalog.worlds.save(World(name="Elsewhere", lore=[LoreEntry(id="pier", content="Old.")]))
        r = castimport.import_cast(self.dst, service.export(self.src, self.cid, secrets=True), world_id=world.id)
        self.assertEqual(r["world_id"], world.id)
        self.assertEqual([x.id for x in self.dst.catalog.worlds.get(world.id).lore], ["pier"])
        self.assertTrue(any("The debt isn't in Elsewhere's lore" in w for w in r["warnings"]))

    def test_bad_files_write_nothing(self):
        good = service.export(self.src, self.cid)
        for bad, why in ((["x"], "not a whimsy_cast"), ({"spec": "other"}, "not a whimsy_cast"),
                         ({**good, "spec_version": 2}, "newer"), ({**good, "spec_version": None}, "spec_version"),
                         ({**good, "members": [m for m in good["members"] if m["role"] != "player"]}, "no player"),
                         ({**good, "members": good["members"] + good["members"][:1]}, "twice"),
                         ({**good, "members": [{**good["members"][0], "tier": "god"}]}, "doesn't load"),
                         ({**good, "events": "lots"}, "must be a list")):
            with self.assertRaises(Refused, msg=why) as e:
                castimport.import_cast(self.dst, bad)
            self.assertIn(why, str(e.exception))
        with self.assertRaises(NotFound):
            castimport.import_cast(self.dst, good, world_id="nope")
        self.assertEqual((self.dst.catalog.templates.list(), self.dst.catalog.players.list(),
                          self.dst.campaigns.list_campaigns()), ([], [], []))

    def test_the_summary_points_at_the_same_turns(self):
        st = self.src.campaigns.load_state(self.cid)
        evs = self.src.campaigns.read_events(self.cid)
        # The summary ends after a state_update, which the player's view leaves out.
        last = next(x for x in evs if x.type == "cast_changed")
        self.assertTrue(any(x.type == "state_update" and x.seq < last.seq for x in evs))
        st.session_summary, st.summary_through = "- Wren asked about the pier.", last.seq
        self.src.campaigns.commit(self.cid, [], st, st.state_revision)
        out = service.export(self.src, self.cid)                              # the player's view skips some events
        r = castimport.import_cast(self.dst, out)
        new = self.dst.campaigns.read_events(r["campaign_id"])
        after = self.dst.campaigns.load_state(r["campaign_id"])
        self.assertEqual(after.session_summary, "- Wren asked about the pier.")
        self.assertEqual(new[after.summary_through - 1].id, last.id)            # the last folded event is the same


# --------------------------------------------------------------------------
# Through the API
# --------------------------------------------------------------------------
class ImportRoutes(ApiBase):
    def test_a_seed_pack_zip_world_info_cards_players_and_a_cast(self):
        pack_dir = write_pack(Path(self._tmp.name))
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for p in pack_dir.rglob("*"):
                if p.is_file() and not p.is_symlink():
                    z.write(p, str(p.relative_to(pack_dir)))
        r = self.c.post(f"{self.base}/imports/seed-pack?dry_run=true", content=buf.getvalue(),
                        headers={"content-type": "application/zip"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["dry_run"])
        self.assertEqual(self.c.get(f"{self.base}/worlds").json()["items"], [])
        report = self.c.post(f"{self.base}/imports/seed-pack", content=buf.getvalue()).json()
        wid = report["world_id"]
        wi = self.c.get(f"{self.base}/worlds/{wid}/world-info").json()
        self.assertEqual(wi["extensions"]["whimsy"]["cast"], ["Mara Vell", "Old Tom"])
        made = self.post("/imports/world-info?name=Copy", wi, 201).json()
        self.assertEqual((made["world"]["name"], len(made["world"]["lore"])), ("Copy", 2))
        self.assertEqual(len(made["world"]["cast"]), 2)                      # names matched to templates
        self.post("/imports/world-info", {"name": "x"}, 400)
        t = self.post("/imports/template", CARD, 201).json()
        self.assertEqual((t["name"], t["speech_style"]), ("Mara Vell", "Short sentences."))
        players = self.post("/imports/players", {"personas": {"a.png": "Ana"}}, 201).json()["items"]
        self.assertEqual([p["name"] for p in players], ["Ana"])
        self.post("/imports/players", {"nothing": 1}, 400)
        self.assertEqual(self.c.post(f"{self.base}/imports/seed-pack", content=b"nope").status_code, 400)
        cid, *_ = self.start()
        cast = self.c.get(f"{self.base}/campaigns/{cid}/export").json()
        imp = self.post("/imports/whimsy-cast?name=Again", cast, 201).json()
        self.assertEqual(self.c.get(f"{self.base}/campaigns/{imp['campaign_id']}").json()["campaign"]["name"], "Again")
        self.post("/imports/whimsy-cast", {"spec": "nope"}, 400)


if __name__ == "__main__":
    unittest.main()
