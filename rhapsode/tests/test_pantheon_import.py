"""Pantheon -> Rhapsode import and update (services/pantheon.py, /api/pantheon*).

A fake Pantheon library in a temp dir stands in for the read-only mount; Rhapsode's
characters, scenarios and sessions go to temp dirs too. Never touches the real data/.

    python3 -m unittest rhapsode.tests.test_pantheon_import
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("RHAPSODE_DB", ":memory:")

import main  # noqa: E402
from models.schema import Character, Relationship, Scenario, StorySession  # noqa: E402
from services import pantheon  # noqa: E402

CARD = {
    "id": "card-h", "name": "Hermione Granger", "chat_mode": "roleplay",
    "description": "{{char}} is a Gryffindor prefect who tutors {{user}}.",
    "personality": "Brilliant, bossy, loyal.",
    "mes_example": "<START>\n{{char}}: It's Levi-O-sa.\n{{user}}: Right.",
    "appearance": "brown bushy hair, robes",
    "image": None, "expressions": {"neutral": "SPRITE"}, "portrait_source": "",
    "portrait_sprite": "neutral", "vrm_still": None,
    "power_dynamic": 0.0, "social_acceptance": 50.0, "pronouns": "she/her",
}
PERSONA = {"id": "per-1", "name": "Brian Starr", "title": "Ravenclaw student",
           "description": "A sixth-year.", "background": "Muggle-born.", "image": None}
PRESET = {"id": "pre-1", "name": "A New Student", "description": "First week",
          "character_id": "card-h", "persona_id": "per-1", "power_dynamic": -20.0,
          "social_acceptance": 80.0, "trust": 10.0, "scenario_note": ""}


class PantheonImportTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.pan = root / "pantheon"
        for sub in ("characters", "personas", "presets"):
            (self.pan / sub).mkdir(parents=True)
        dirs = {n: root / n for n in ("characters", "scenarios", "sessions")}
        for d in dirs.values():
            d.mkdir()
        for p in [
            mock.patch.object(pantheon, "PANTHEON_DIR", self.pan),
            mock.patch.object(main, "CHARACTERS_DIR", dirs["characters"]),
            mock.patch.object(main, "SCENARIOS_DIR", dirs["scenarios"]),
            mock.patch.object(main, "SESSIONS_DIR", dirs["sessions"]),
            mock.patch.object(main, "sessions", {}),
        ]:
            p.start()
            self.addCleanup(p.stop)
        self.put("characters", CARD)
        self.put("personas", PERSONA)
        self.put("presets", PRESET)

    def put(self, sub, data):
        (self.pan / sub / f"{data['id']}.json").write_text(json.dumps(data))

    def lib_char(self, cid) -> dict:
        return json.loads((main.CHARACTERS_DIR / f"{cid}.json").read_text())

    async def sync(self, items, targets=()):
        return await main.pantheon_sync({"items": items, "targets": list(targets)})

    async def listing(self) -> dict:
        d = await main.pantheon_library()
        return {f"{i['kind']}:{i['id']}": i for i in d["items"]}

    def scenario(self, chars=()):
        sc = Scenario(name="Hogwarts", characters=list(chars))
        (main.SCENARIOS_DIR / f"{sc.id}.json").write_text(sc.model_dump_json())
        return sc

    def load_sc(self, sc) -> Scenario:
        return Scenario(**json.loads((main.SCENARIOS_DIR / f"{sc.id}.json").read_text()))

    # ---- mapping -----------------------------------------------------------

    def test_card_mapping(self):
        f = pantheon.map_card(CARD, PRESET)
        self.assertEqual(f["description"],
                         "Hermione Granger is a Gryffindor prefect who tutors the player.\nPronouns: she/her")
        self.assertEqual(f["speaking_style"], "Hermione Granger: It's Levi-O-sa. / the player: Right.")
        self.assertEqual(f["image"], "SPRITE")               # no upload: falls back to the sprite
        self.assertEqual(f["seed_relationship"]["power_dynamic"], -20.0)
        self.assertNotIn("seed_relationship", pantheon.map_card(CARD, None))   # neutral card

    def test_persona_becomes_the_player(self):
        c = pantheon.new_character("persona", "per-1", "", pantheon.map_persona(PERSONA))
        c = Character(**c)
        self.assertTrue(c.is_player)
        self.assertEqual(c.description, "Title: Ravenclaw student\n\nA sixth-year.\n\nMuggle-born.")

    # ---- library -----------------------------------------------------------

    async def test_import_then_listing_is_current(self):
        before = await self.listing()
        self.assertIsNone(before["card:card-h"]["library"])
        rep = await self.sync([{"kind": "card", "id": "card-h", "preset_id": "pre-1"}])
        self.assertEqual(rep["library"][0]["action"], "imported")
        st = (await self.listing())["card:card-h"]["library"]
        self.assertEqual((st["current"], st["source_changed"], st["edited_here"]), (True, False, False))
        self.assertEqual(st["preset_id"], "pre-1")

    async def test_update_rewrites_pantheon_fields_and_keeps_rhapsode_ones(self):
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": ""}])
        c = self.lib_char("card-h")
        c.update(role="antagonist", is_quest_giver=True, want="top marks", location="library",
                 portrait_prompt="kept")
        (main.CHARACTERS_DIR / "card-h.json").write_text(json.dumps(c))
        self.put("characters", {**CARD, "personality": "Brilliant, kinder now."})

        st = (await self.listing())["card:card-h"]["library"]
        self.assertTrue(st["source_changed"])
        self.assertFalse(st["edited_here"])                  # Rhapsode-only fields aren't edits

        rep = await self.sync([{"kind": "card", "id": "card-h", "preset_id": ""}])
        self.assertEqual(rep["library"][0]["action"], "updated")
        c = self.lib_char("card-h")
        self.assertEqual(c["personality"], "Brilliant, kinder now.")
        self.assertEqual((c["role"], c["is_quest_giver"], c["want"], c["location"], c["portrait_prompt"]),
                         ("antagonist", True, "top marks", "library", "kept"))
        self.assertTrue((await self.listing())["card:card-h"]["library"]["current"])

    async def test_local_edit_is_flagged_and_an_update_overwrites_it(self):
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": ""}])
        c = self.lib_char("card-h")
        c["description"] = "rewritten here"
        (main.CHARACTERS_DIR / "card-h.json").write_text(json.dumps(c))
        st = (await self.listing())["card:card-h"]["library"]
        self.assertEqual((st["edited_here"], st["source_changed"], st["current"]), (True, False, False))
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": ""}])
        self.assertTrue(self.lib_char("card-h")["description"].startswith("Hermione Granger is"))

    async def test_a_field_emptied_in_pantheon_is_cleared(self):
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": "pre-1"}])
        self.put("characters", {**CARD, "mes_example": ""})
        self.assertFalse((await self.listing())["card:card-h"]["library"]["current"])
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": ""}])
        c = self.lib_char("card-h")
        self.assertEqual((c["speaking_style"], c["seed_relationship"]), ("", None))
        self.assertTrue((await self.listing())["card:card-h"]["library"]["current"])

    async def test_new_appearance_drops_the_visual_builder_state(self):
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": ""}])
        c = self.lib_char("card-h")
        c["visual"] = {"hair-color": "red"}
        (main.CHARACTERS_DIR / "card-h.json").write_text(json.dumps(c))
        self.put("characters", {**CARD, "appearance": "short hair"})
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": ""}])
        c = self.lib_char("card-h")
        self.assertEqual((c["appearance"], c["visual"]), ("short hair", None))

    # ---- scenarios and adventures -------------------------------------------

    async def test_chosen_scenarios_get_added_then_updated_others_untouched(self):
        chosen, other = self.scenario(), self.scenario()
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": "pre-1"}],
                        [{"type": "scenario", "id": chosen.id}])
        self.assertEqual([c.name for c in self.load_sc(chosen).characters], ["Hermione Granger"])
        self.assertEqual(self.load_sc(other).characters, [])

        self.put("characters", {**CARD, "personality": "changed"})
        listing = await self.listing()
        self.assertTrue(listing["card:card-h"]["copies"][f"scenario:{chosen.id}"]["source_changed"])
        rep = await self.sync([{"kind": "card", "id": "card-h", "preset_id": "pre-1"}],
                              [{"type": "scenario", "id": chosen.id}])
        self.assertEqual(rep["targets"][0]["changes"], [{"name": "Hermione Granger", "action": "updated"}])
        chars = self.load_sc(chosen).characters
        self.assertEqual((len(chars), chars[0].personality), (1, "changed"))   # updated, not duplicated

    async def test_persona_is_skipped_where_a_player_exists(self):
        sc = self.scenario([Character(name="Hero", is_player=True)])
        rep = await self.sync([{"kind": "persona", "id": "per-1", "preset_id": ""}],
                              [{"type": "scenario", "id": sc.id}])
        self.assertEqual(rep["skipped"][0]["why"], "already has a player")
        self.assertEqual([c.name for c in self.load_sc(sc).characters], ["Hero"])

    async def test_adventure_keeps_its_relationship_but_gets_the_new_description(self):
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": "pre-1"}])
        npc = Character(**self.lib_char("card-h"))
        sess = StorySession(name="Year Six", scenario=Scenario(name="Hogwarts", characters=[npc]))
        sess.relationships[npc.id] = Relationship(character_id=npc.id, trust=55.0)
        await main._save_session(sess)
        cached = main.sessions[sess.id]

        self.put("characters", {**CARD, "personality": "changed"})
        self.put("presets", {**PRESET, "trust": 99.0})
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": "pre-1"}],
                        [{"type": "session", "id": sess.id}])

        self.assertIs(main.sessions[sess.id], cached)         # the live object, not a copy
        c = cached.scenario.characters[0]
        self.assertEqual(c.personality, "changed")
        self.assertEqual(c.seed_relationship.trust, 10.0)     # seed left alone: relationship exists
        self.assertEqual(cached.relationships[npc.id].trust, 55.0)
        on_disk = json.loads((main.SESSIONS_DIR / f"{sess.id}.json").read_text())
        self.assertEqual(on_disk["scenario"]["characters"][0]["personality"], "changed")
        st = (await self.listing())["card:card-h"]["copies"][f"session:{sess.id}"]
        self.assertTrue(st["current"])                        # the seed doesn't count there

    async def test_editor_save_keeps_the_link(self):
        # The editor PUTs the whole character; the JS spreads the stored copy first.
        # Server-side, a PUT that carries the link keeps it through the model.
        await self.sync([{"kind": "card", "id": "card-h", "preset_id": ""}])
        c = self.lib_char("card-h")
        await main.update_character("card-h", Character(**c))
        self.assertEqual(self.lib_char("card-h")["pantheon"]["id"], "card-h")

    async def test_unknown_items_are_refused(self):
        with self.assertRaises(main.HTTPException):
            await self.sync([{"kind": "card", "id": "nope", "preset_id": ""}])
        with self.assertRaises(main.HTTPException):
            await self.sync([{"kind": "card", "id": "card-h", "preset_id": "nope"}])
        with self.assertRaises(main.HTTPException):
            await self.sync([{"kind": "preset", "id": "pre-1", "preset_id": ""}])


if __name__ == "__main__":
    unittest.main()
