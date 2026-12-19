"""Adventure packs (WHIMSY_PARITY_PLAN.md S-23, Whimsy #135): companion's `whimsy_adventure` v1 fresh-start
packs in and out. `fixtures/companion-fresh.whimsy-adventure.zip` was made by companion's own exporter
(services/adventure_io.export_pack on its test library, fresh, with the persona and their secrets).

    .venv/bin/python -m unittest campaign.tests.test_adventure
"""
from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
import warnings
import zipfile
import zlib
from pathlib import Path

from campaign import adventure as adv
from campaign import service
from campaign.files import open_tenant
from campaign.models import (LoreEntry, OpeningLine, Person, PlayerCharacter, PlayerSecret, Scenario,
                             SeedRelationship, Template, World)
from campaign.tests.test_api import ApiBase

COMPANION_PACK = Path(__file__).parent / "fixtures" / "companion-fresh.whimsy-adventure.zip"


def _chunk(kind: bytes, data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + kind + data + zlib.crc32(kind + data).to_bytes(4, "big")


def png(text: bytes = b"workflow /home/someone/secret") -> str:
    raw = (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", b"\0\0\0\1\0\0\0\1\x08\0\0\0\0")
           + _chunk(b"tEXt", b"prompt\0" + text) + _chunk(b"IDAT", zlib.compress(b"\0\0"))
           + _chunk(b"IEND", b"") + b"TRAILING " + text)
    return base64.b64encode(raw).decode()


def jpeg() -> str:
    seg = lambda m, body: b"\xff" + bytes([m]) + (len(body) + 2).to_bytes(2, "big") + body   # noqa: E731
    raw = (b"\xff\xd8" + seg(0xE0, b"JFIF\0\1\1\0\0\1\0\1\0\0") + seg(0xE1, b"Exif\0\0GPS-SECRET")
           + seg(0xFE, b"COMMENT-SECRET") + seg(0xDB, b"\0" + b"\1" * 64)
           + seg(0xDA, b"\0\1\1\0\0\x3f\0") + b"\x12\x34\xff\x00\x56" + b"\xff\xd9" + b"AFTER-SECRET")
    return base64.b64encode(raw).decode()


def zip_of(files: dict, infos: dict = None) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, body in files.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            for k, v in (infos or {}).get(name, {}).items():
                setattr(info, k, v)
            zf.writestr(info, body if isinstance(body, (bytes, str)) else json.dumps(body))
    return buf.getvalue()


def companion_files() -> dict:
    with zipfile.ZipFile(COMPANION_PACK) as zf:
        return {n: json.loads(zf.read(n)) for n in zf.namelist()}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = open_tenant(Path(self._tmp.name), "local")
        self.cat = self.t.catalog

    def tearDown(self):
        self._tmp.cleanup()

    def companion(self):
        return adv.import_pack(self.t, adv.read_pack(COMPANION_PACK.read_bytes()))

    def refused(self, data: bytes, says: str):
        with self.assertRaises(adv.AdventureError) as cm:
            adv.read_pack(data)
        self.assertIn(says, str(cm.exception))


class FromCompanion(Base):
    def test_companions_pack_imports_with_new_ids_and_its_references_kept(self):
        pack_ids = {d["id"] for n, d in companion_files().items() if n != "manifest.json"}
        r = self.companion()
        self.assertEqual((r["mode"], r["world"], r["counts"]), ("fresh", "Harbor", {"characters": 3, "lore": 2, "persona": 1}))
        world, sc = self.cat.worlds.get(r["world_id"]), self.cat.scenarios.get(r["scenario_id"])
        player = self.cat.players.get(r["player_id"])
        new = {world.id, sc.id, player.id, *r["template_ids"]}
        self.assertFalse(new & pack_ids)                                          # every id is new
        self.assertEqual((sc.world_id, sc.player_id), (world.id, player.id))
        names = {i: self.cat.templates.get(i).name for i in r["template_ids"]}
        self.assertEqual(sorted(names.values()), ["Late Joiner", "Mara", "Tom"])
        self.assertEqual([names[c] for c in sc.cast], ["Mara"])
        self.assertEqual(sorted(names[c] for c in sc.members), ["Late Joiner", "Mara"])
        self.assertEqual(set(world.cast), set(r["template_ids"]))                # members joined the world
        tom = next(i for i, n in names.items() if n == "Tom")
        self.assertEqual(sc.initial_state["relationships"], {tom: {"has_met": True, "note": "Wary"}})
        vault = next(e for e in world.lore if e.visibility == "restricted")
        self.assertEqual(set(vault.access), {tom, player.id})
        self.assertEqual(sc.initial_state["knowledge"][0], {"character_id": player.id, "fact_id": vault.id})
        self.assertEqual(world.extra[adv.KEY]["pack_id"], companion_files()["manifest.json"]["pack_id"])
        self.assertEqual(sc.extra["preset"]["social_acceptance"], 50.0)          # kept for the way back
        self.assertEqual([p.about for p in sc.people], ["PEOPLE-WREN", "Loud."])

    def test_the_characters_and_persona_come_through(self):
        r = self.companion()
        mara = next(t for t in map(self.cat.templates.get, r["template_ids"]) if t.name == "Mara")
        player = self.cat.players.get(r["player_id"])
        self.assertEqual(mara.description, "Wren's oldest friend.")
        self.assertEqual(len(mara.secret_ids), 2)
        self.assertEqual((mara.relationships[0].character_id, mara.relationships[0].type), (player.seed_id, "friend"))
        self.assertEqual(mara.people[0].relation, "friend")
        self.assertEqual(mara.extra["card"]["unmapped"]["social_acceptance"], 50.0)
        self.assertEqual(([s.text for s in player.secrets], player.name), (["WREN-SECRET"], "Wren Hale"))
        for image in (mara.image, player.image):                                 # cleaned on the way in too
            raw = base64.b64decode(image)
            self.assertTrue(raw.startswith(b"\x89PNG") and b"secret" not in raw and raw.endswith(_chunk(b"IEND", b"")))

    def test_a_campaign_starts_from_it(self):
        r = self.companion()
        p = service.start(self.t, r["world_id"], r["player_id"], r["scenario_id"])
        self.assertEqual(p.state.location, "Wren's cabin")
        self.assertEqual(sorted(p.state.cast[m].display_name for m in p.state.present()), ["Mara", "Tom", "Wren Hale"])

    def test_the_same_pack_again_is_a_second_copy(self):
        first = self.companion()
        pack = adv.read_pack(COMPANION_PACK.read_bytes())
        self.assertTrue(adv.describe(self.t, pack)["seen_before"])
        again = adv.import_pack(self.t, pack)
        self.assertTrue(again["seen_before"])
        self.assertEqual(again["world"], "Harbor (2)")
        self.assertNotEqual(again["world_id"], first["world_id"])
        self.assertEqual(len(self.cat.templates.list()), 6)

    def test_a_failed_import_removes_what_it_saved(self):
        save = self.cat.scenarios.save

        def boom(item):
            raise OSError("disk full")
        self.cat.scenarios.save = boom
        try:
            with self.assertRaises(OSError):
                self.companion()
        finally:
            self.cat.scenarios.save = save
        self.assertEqual((self.cat.templates.list(), self.cat.players.list(), self.cat.worlds.list()), ([], [], []))

    def test_a_persona_left_behind_leaves_the_player_to_the_importer(self):
        files = companion_files()
        files.pop("persona.json")
        r = adv.import_pack(self.t, adv.read_pack(zip_of(files)))
        self.assertEqual((r["player_id"], self.cat.scenarios.get(r["scenario_id"]).player_id), ("", ""))
        self.assertEqual(self.cat.players.list(), [])


    def test_hand_made_ids_and_dirty_portraits(self):
        """A pack written by hand: ids that are also words, a member the world's cast leaves out,
        lore ids missing or repeated, portraits carrying text."""
        f = companion_files()
        mara = next(n for n, d in f.items() if d.get("name") == "Mara")
        late = next(d["id"] for d in f.values() if d.get("name") == "Late Joiner")
        old_tom = next(n for n, d in f.items() if d.get("name") == "Tom")
        f[old_tom] = {**f[old_tom], "id": "Tom", "description": "Tom"}           # an id that is also text
        f["world.json"]["cast"] = [("Tom" if c == companion_files()[old_tom]["id"] else c)
                                   for c in f["world.json"]["cast"] if c != late]
        f["world.json"]["lore"] = [{**e, "id": i} for e, i in zip(f["world.json"]["lore"], ["", "same"])] + [
            {"id": "same", "name": "Again", "content": "x"}]
        f[mara] = {**f[mara], "image": png()}
        f["persona.json"] = {**f["persona.json"], "image": jpeg()}
        r = adv.import_pack(self.t, adv.read_pack(zip_of(f)))
        world = self.cat.worlds.get(r["world_id"])
        tom = next(t for t in map(self.cat.templates.get, r["template_ids"]) if t.name == "Tom")
        self.assertNotEqual(tom.id, "Tom")
        self.assertEqual(tom.description, "Tom")                               # text isn't an id
        self.assertEqual(len(world.cast), 3)                                    # Late Joiner, a member, is in
        ids = [e.id for e in world.lore]
        self.assertTrue(all(ids) and len(set(ids)) == 3, ids)
        m = next(t for t in map(self.cat.templates.get, r["template_ids"]) if t.name == "Mara")
        self.assertNotIn(b"secret", base64.b64decode(m.image))
        self.assertNotIn(b"SECRET", base64.b64decode(self.cat.players.get(r["player_id"]).image))


class Refusals(Base):
    def files(self, **change):
        f = companion_files()
        for k, v in change.items():
            f[k.replace("__", "/").replace("_json", ".json")] = v
        return f

    def test_what_isnt_a_fresh_pack(self):
        self.refused(b"not a zip", "not a readable zip file")
        self.refused(zip_of({"world.json": {}}), "no manifest.json")
        m = companion_files()["manifest.json"]
        self.refused(zip_of(self.files(manifest_json={**m, "format": "other"})), "not an adventure pack")
        self.refused(zip_of(self.files(manifest_json={**m, "version": 2})), "newer version")
        self.refused(zip_of(self.files(manifest_json={**m, "version": True})), "no valid version")
        self.refused(zip_of(self.files(manifest_json={**m, "pack_id": "short"})), "damaged")
        self.refused(zip_of(self.files(manifest_json={**m, "mode": "odd"})), "damaged")
        self.refused(zip_of(self.files(manifest_json={**m, "mode": "continue"})), adv.CONTINUE_REFUSED)
        self.refused(zip_of({**companion_files(), "notes.txt": "hi"}), "notes.txt: not part of an adventure pack")
        f = companion_files()
        f.pop("scenario.json")
        self.refused(zip_of(f), "scenario.json is missing")

    def test_damaged_ids_and_references(self):
        f = companion_files()
        self.refused(zip_of({**f, "world.json": {**f["world.json"], "id": f["scenario.json"]["id"]}}), "ids are damaged")
        self.refused(zip_of({**f, "world.json": {**f["world.json"], "id": 7}}), "ids are damaged")
        self.refused(zip_of({**f, "world.json": {**f["world.json"], "id": "../x"}}), "ids are damaged")
        self.refused(zip_of({**f, "scenario.json": {**f["scenario.json"], "world_id": "elsewhere"}}),
                     "its scenario belongs to another world")
        self.refused(zip_of({**f, "scenario.json": {**f["scenario.json"], "initial_state": {"active_npc_ids": "x"}}}),
                     "active_npc_ids")
        self.refused(zip_of({**f, "world.json": [1]}), "world.json isn't an object")

    def test_archives_that_could_do_harm(self):
        f = {n: json.dumps(d) for n, d in companion_files().items()}
        self.refused(zip_of({**f, **{f"characters/{i:03d}.json": "{}" for i in range(4, 520)}}), "too many files")
        link = {"characters/001.json": {"external_attr": (0o120777 << 16)}}
        self.refused(zip_of(f, link), "links aren't allowed")
        bomb = {**f, "characters/009.json": " " * (2 * 1024 ** 2)}
        self.refused(zip_of(bomb), "compressed too tightly")
        dup = io.BytesIO()
        with zipfile.ZipFile(dup, "w") as zf:
            for n, b in f.items():
                zf.writestr(n, b)
            with warnings.catch_warnings():                                # the duplicate is the point
                warnings.simplefilter("ignore", UserWarning)
                zf.writestr("world.json", f["world.json"])
        self.refused(dup.getvalue(), "world.json: not part of an adventure pack")
        old = adv.MAX_FILE
        adv.MAX_FILE = 100
        try:
            self.refused(zip_of(f), "is too large")
        finally:
            adv.MAX_FILE = old
        old = adv.MAX_TOTAL
        adv.MAX_TOTAL = 2000
        try:
            self.refused(zip_of(f), "too large")
        finally:
            adv.MAX_TOTAL = old


class Export(Base):
    def made_here(self):
        cat = self.cat
        wren = cat.players.save(PlayerCharacter(name="Wren Hale", seed_id="wren", groups=["harbor"], image=png(),
                                                secrets=[PlayerSecret(id="sister", text="WREN-SECRET")]))
        mara = cat.templates.save(Template(
            name="Mara Vell", pronouns="she/her", description="The lamplighter.", personality="Dry.",
            example_dialogue="<START>Mara: Hm.", first_line="The lantern's out.", speech_style="Clipped.",
            goals=["Keep the lights"], secret_ids=["debt"], aliases=["The Lamplighter"], role="keeper",
            relationships=[SeedRelationship(character_id="wren", type="friend", initial_attitude="warm")],
            people=[Person(name="Jory", relation="apprentice", about="Eager.")], image=jpeg(),
            lore=[LoreEntry(id="vow", name="The vow", keys=["vow"], content="She swore.", visibility="narrator",
                            extensions={"min_stage": "friend", "other_app": 1})],
            extra={"card": {"tags": ["harbor"], "unmapped": {"appearance": "Grey coat."}}}))
        tom = cat.templates.save(Template(name="Old Tom"))
        jory = cat.templates.save(Template(name="Jory Pike"))
        gone = "00000000-dead-dead-dead-000000000000"
        world = cat.worlds.save(World(name="Lantern Harbor", seed_id="lh", cast=[mara.id, tom.id, gone],
                                      extra={"elsewhere": 1}, lore=[
            LoreEntry(id="debt", name="The debt", keys=["debt"], content="Mara owes the sea.", visibility="narrator"),
            LoreEntry(id="vault", name="Vault", content="Under the light.", visibility="restricted",
                      access=[tom.id, wren.id])]))
        sc = cat.scenarios.save(Scenario(
            name="Arrival", world_id=world.id, player_id=wren.id, description="Wren maps the bay.",
            start_location="The pier", start_date="Dusk", cast=[mara.id], members=[jory.id, gone],
            people=[Person(name="Wren Hale", about="PEOPLE-WREN"), Person(name="Bosun", about="Loud.")],
            opening=[OpeningLine(kind="narrator", text="The ferry docks.")],
            initial_state={"active_npc_ids": [mara.id, tom.id], "player_id": wren.id,
                           "relationships": {tom.id: {"has_met": True, "note": "Wary"}}},
            scene_beats=[{"label": "Fog", "direction": "Fog rolls in.", "to": "narrator", "send": "now"}],
            extra={"preset": {"social_acceptance": 70.0, "scenario_note": "Rain.", "bogus": 1}}))
        return wren, mara, tom, jory, world, sc

    def unzip(self, data):
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return {n: json.loads(zf.read(n)) for n in zf.namelist()}

    def test_a_scenario_goes_out_in_companions_shapes(self):
        wren, mara, tom, jory, world, sc = self.made_here()
        data, manifest = adv.export_scenario(self.t, sc.id)
        f = self.unzip(data)
        self.assertEqual(sorted(f), ["characters/001.json", "characters/002.json", "characters/003.json",
                                     "manifest.json", "scenario.json", "world.json"])          # no persona
        self.assertEqual((manifest["mode"], manifest["name"], manifest["counts"]),
                         ("fresh", "Arrival", {"characters": 3, "lore": 2, "persona": 0, "turns": 0}))
        self.assertEqual(f["manifest.json"], manifest)
        w, s = f["world.json"], f["scenario.json"]
        self.assertEqual((w["cast"], w["seed_id"], w["extra"]), ([mara.id, tom.id], "", {}))     # the deleted one goes
        self.assertNotIn("project_id", w)
        self.assertEqual((s["persona_id"], s["members"], s["cast"]), ("", [jory.id, mara.id], [mara.id]))
        self.assertNotIn("player_id", s["initial_state"])
        self.assertEqual([p["name"] for p in s["people"]], ["Bosun"])            # the player stays behind
        self.assertEqual((s["social_acceptance"], s["scenario_note"]), (70.0, "Rain."))
        self.assertNotIn("bogus", s)
        card = next(c for c in f.values() if c.get("name") == "Mara Vell")
        self.assertEqual((card["mes_example"], card["first_mes"], card["pronouns"], card["tags"], card["appearance"]),
                         ("<START>Mara: Hm.", "The lantern's out.", "she/her", ["harbor"], "Grey coat."))
        ours = card["extensions"]["whimsy"]
        self.assertEqual((ours["goals"], ours["aliases"], ours["role"], ours["speech_style"], ours["secret_ids"]),
                         (["Keep the lights"], ["The Lamplighter"], "keeper", "Clipped.", ["debt"]))
        self.assertEqual(ours["relationships"], [{"character_id": "wren", "type": "friend", "initial_attitude": "warm"}])
        self.assertEqual(card["extensions"]["whimsy"]["people"], [{"name": "Jory", "relation": "apprentice", "about": "Eager."}])
        entry = card["character_book"]["entries"][0]
        self.assertEqual((entry["id"], entry["visibility"], entry["min_stage"], entry["extensions"]),
                         ("vow", "narrator", "friend", {}))
        raw = base64.b64decode(card["image"])
        self.assertTrue(raw.startswith(b"\xff\xd8") and raw.endswith(b"\xff\xd9"))
        self.assertNotIn(b"SECRET", raw)
        self.assertEqual(adv.filename(manifest), "Arrival.whimsy-adventure.zip")

    def test_the_player_goes_with_or_without_their_secrets(self):
        wren, *_, sc = self.made_here()
        f = self.unzip(adv.export_scenario(self.t, sc.id, player=True)[0])
        p = f["persona.json"]
        self.assertEqual((p["id"], f["scenario.json"]["persona_id"], p["is_default"]), (wren.id, wren.id, False))
        self.assertEqual((p["secrets"], p["extra"]), ([{"id": "sister", "text": "WREN-SECRET"}],
                                                       {"seed_id": "wren", "groups": ["harbor"]}))
        self.assertEqual([x["name"] for x in f["scenario.json"]["people"]], ["Wren Hale", "Bosun"])
        self.assertNotIn(b"secret", base64.b64decode(p["image"]))
        self.assertEqual(base64.b64decode(p["image"]), base64.b64decode(adv.clean_image(png())))
        self.assertEqual(self.unzip(adv.export_scenario(self.t, sc.id, player=True, player_secrets=False)[0])
                         ["persona.json"]["secrets"], [])

    def test_a_template_no_pack_can_hold_is_refused_on_the_way_out(self):
        *_, world, sc = self.made_here()
        odd = self.cat.templates.save(Template(id="has a space", name="Odd"))
        self.cat.worlds.save(world.model_copy(update={"cast": world.cast + [odd.id]}))
        with self.assertRaises(adv.AdventureError) as cm:
            adv.export_scenario(self.t, sc.id)
        self.assertIn("can't go in a pack", str(cm.exception))

    def test_what_cant_be_exported(self):
        *_, world, sc = self.made_here()
        with self.assertRaises(adv.AdventureError):
            adv.export_scenario(self.t, "nope")
        bare = self.cat.scenarios.save(Scenario(name="Bare", world_id=world.id))
        with self.assertRaises(adv.AdventureError):
            adv.export_scenario(self.t, bare.id, player=True)                    # no player character
        self.cat.worlds.delete(world.id)
        with self.assertRaises(adv.AdventureError):
            adv.export_scenario(self.t, sc.id)

    def test_out_and_back_in_is_the_same_adventure(self):
        wren, mara, tom, jory, world, sc = self.made_here()
        other = open_tenant(Path(self._tmp.name) / "other", "elsewhere")
        r = adv.import_pack(other, adv.read_pack(adv.export_scenario(self.t, sc.id, player=True)[0]))
        cat = other.catalog
        w2, s2, p2 = cat.worlds.get(r["world_id"]), cat.scenarios.get(r["scenario_id"]), cat.players.get(r["player_id"])
        m2 = next(t for t in cat.templates.list() if t.name == "Mara Vell")
        self.assertEqual(w2.project_id, "elsewhere")
        self.assertEqual([(e.id, e.content, e.visibility) for e in w2.lore], [(e.id, e.content, e.visibility) for e in world.lore])
        for k in ("description", "start_location", "start_date", "scene_beats"):
            self.assertEqual(getattr(s2, k), getattr(sc, k), k)
        self.assertEqual(s2.extra["preset"], {"social_acceptance": 70.0, "scenario_note": "Rain."})
        for k in ("pronouns", "description", "personality", "example_dialogue", "first_line", "speech_style", "goals",
                  "secret_ids", "aliases", "role", "relationships", "people", "agency"):
            self.assertEqual(getattr(m2, k), getattr(mara, k), k)
        self.assertEqual((m2.lore[0].extensions, m2.extra["card"]["tags"]), ({"min_stage": "friend"}, ["harbor"]))
        self.assertEqual((p2.seed_id, p2.groups, [s.text for s in p2.secrets]), ("wren", ["harbor"], ["WREN-SECRET"]))
        p = service.start(other, r["world_id"], r["player_id"], r["scenario_id"])
        self.assertEqual(sorted(p.state.cast[m].display_name for m in p.state.present()), ["Mara Vell", "Old Tom", "Wren Hale"])


class MadeIntoAPack(Export):
    """ADVENTURE_PACKS_PLAN.md S-1: a scenario made into a pack, live."""

    def test_every_export_of_a_pack_shares_its_id_name_and_about(self):
        *_, sc = self.made_here()
        offer = adv.set_pack(self.t, sc.id, "  The   Lantern  Run ", "A night on the harbor.", persona=True)
        one, m1 = adv.export_scenario(self.t, sc.id)
        two, m2 = adv.export_scenario(self.t, sc.id)
        self.assertEqual((m1["pack_id"], m2["pack_id"]), (offer.pack_id, offer.pack_id))
        self.assertEqual((m1["name"], m1["about"]), ("The Lantern Run", "A night on the harbor."))
        f = self.unzip(one)
        self.assertEqual(f["persona.json"]["name"], "Wren Hale")              # as the pack says
        self.assertEqual(f["persona.json"]["secrets"], [])                    # secrets weren't asked for
        self.assertEqual(adv.filename(m1), "The-Lantern-Run.whimsy-adventure.zip")
        self.assertEqual(adv.read_pack(two).manifest["about"], "A night on the harbor.")

    def test_explicit_arguments_still_win(self):
        *_, sc = self.made_here()
        adv.set_pack(self.t, sc.id, "Run", persona=True, persona_secrets=True)
        _, m = adv.export_scenario(self.t, sc.id, player=False)
        self.assertEqual(m["counts"]["persona"], 0)
        f = self.unzip(adv.export_scenario(self.t, sc.id)[0])
        self.assertEqual([s["text"] for s in f["persona.json"]["secrets"]], ["WREN-SECRET"])
        _, plain = adv.export_scenario(self.t, self.cat.scenarios.save(Scenario(name="Other", world_id=sc.world_id)).id)
        self.assertNotIn("about", plain)                                     # not a pack: as before

    def test_a_pack_whose_persona_was_deleted_still_exports_and_player_alone_keeps_its_secrets(self):
        *_, sc = self.made_here()
        adv.set_pack(self.t, sc.id, "Run", persona=True, persona_secrets=False)
        f = self.unzip(adv.export_scenario(self.t, sc.id, player=True)[0])
        self.assertEqual(f["persona.json"]["secrets"], [])                    # the pack's choice, not True
        service.delete_player(self.t, sc.player_id)
        _, m = adv.export_scenario(self.t, sc.id)
        self.assertEqual(m["counts"]["persona"], 0)

    def test_an_edit_after_making_it_is_in_the_next_export(self):
        *_, sc = self.made_here()
        adv.set_pack(self.t, sc.id, "Run")
        self.cat.scenarios.save(self.cat.scenarios.get(sc.id).model_copy(update={"start_location": "The lighthouse"}))
        f = self.unzip(adv.export_scenario(self.t, sc.id)[0])
        self.assertEqual(f["scenario.json"]["start_location"], "The lighthouse")

    def test_changing_it_keeps_its_id_and_unmarking_keeps_the_scenario(self):
        *_, sc = self.made_here()
        first = adv.set_pack(self.t, sc.id, "Run")
        again = adv.set_pack(self.t, sc.id, "Run, revised", "Now with fog.")
        self.assertEqual((again.pack_id, again.created_at), (first.pack_id, first.created_at))
        self.assertEqual(self.cat.scenarios.get(sc.id).pack.name, "Run, revised")
        self.assertTrue(adv.unmark_pack(self.t, sc.id))
        self.assertIsNone(self.cat.scenarios.get(sc.id).pack)
        self.assertEqual(self.cat.scenarios.get(sc.id).name, "Arrival")
        self.assertFalse(adv.unmark_pack(self.t, sc.id))
        self.assertNotEqual(adv.set_pack(self.t, sc.id, "Run").pack_id, first.pack_id)     # a new pack

    def test_what_cant_be_a_pack(self):
        wren, *_, sc = self.made_here()
        plain = self.cat.scenarios.save(Scenario(name="No world"))
        for args, says in (((plain.id, "X"), "a scenario needs a world"), ((sc.id, "  "), "give the pack a name"),
                           ((sc.id, "x" * 81), "longer than 80"), ((sc.id, "X", "y" * 601), "longer than 600")):
            with self.assertRaises(adv.Refused) as cm:
                adv.set_pack(self.t, *args)
            self.assertIn(says, str(cm.exception))
        with self.assertRaises(adv.NotFound):
            adv.set_pack(self.t, "nope", "X")
        self.cat.scenarios.save(self.cat.scenarios.get(sc.id).model_copy(update={"player_id": ""}))
        with self.assertRaises(adv.Refused) as cm:
            adv.set_pack(self.t, sc.id, "X", persona=True)
        self.assertIn("no persona to include", str(cm.exception))
        self.assertFalse(adv.set_pack(self.t, sc.id, "X", persona=False, persona_secrets=True).persona_secrets)

    def test_an_imported_copy_is_not_a_pack_of_the_importer(self):
        *_, sc = self.made_here()
        adv.set_pack(self.t, sc.id, "Run", "About.", persona=True)
        data, _ = adv.export_scenario(self.t, sc.id)
        f = self.unzip(data)
        f["scenario.json"]["pack"] = {"pack_id": "hand-made-123", "name": "Sneaky"}     # even when added by hand
        r = adv.import_pack(self.t, adv.read_pack(zip_of(f)))
        self.assertIsNone(self.cat.scenarios.get(r["scenario_id"]).pack)


class Images(unittest.TestCase):
    def test_only_what_draws_the_picture_is_kept(self):
        raw = base64.b64decode(adv.clean_image(png()))
        self.assertTrue(raw.startswith(b"\x89PNG") and raw.endswith(_chunk(b"IEND", b"")))
        self.assertNotIn(b"secret", raw)
        self.assertEqual(adv.clean_image("data:image/png;base64," + png()), adv.clean_image(png()))
        raw = base64.b64decode(adv.clean_image(jpeg()))
        self.assertIn(b"JFIF", raw)
        for gone in (b"GPS-SECRET", b"COMMENT-SECRET", b"AFTER-SECRET"):
            self.assertNotIn(gone, raw)
        self.assertIn(b"\x12\x34\xff\x00\x56", raw)                              # the scan data stays
        for bad in (None, "", 7, "%%%", base64.b64encode(b"GIF89a").decode(),
                    base64.b64encode(b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", b"x")[:-3]).decode()):
            self.assertIsNone(adv.clean_image(bad))


class Api(ApiBase):
    def test_import_and_export_over_http(self):
        body = COMPANION_PACK.read_bytes()
        r = self.c.post(f"{self.base}/imports/adventure?dry_run=true", content=body,
                        headers={"content-type": "application/zip"})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual((r.json()["characters"], r.json()["persona"]), (["Mara", "Tom", "Late Joiner"], "Wren Hale"))
        self.assertEqual(self.c.get(f"{self.base}/worlds").json()["items"], [])     # nothing written
        r = self.c.post(f"{self.base}/imports/adventure", content=body, headers={"content-type": "application/zip"})
        self.assertEqual(r.status_code, 201, r.text)
        sid = r.json()["scenario_id"]
        out = self.c.get(f"{self.base}/scenarios/{sid}/adventure?player=true")
        self.assertEqual((out.status_code, out.headers["content-type"]), (200, "application/zip"))
        self.assertEqual(out.headers["content-disposition"], 'attachment; filename="Arrival.whimsy-adventure.zip"')
        self.assertEqual(adv.read_pack(out.content).persona["name"], "Wren Hale")
        self.assertEqual(self.c.get(f"{self.base}/scenarios/nope/adventure").status_code, 404)
        bad = self.c.post(f"{self.base}/imports/adventure", content=b"nope", headers={"content-type": "application/zip"})
        self.assertEqual(bad.status_code, 400)
        old = adv.MAX_UPLOAD
        adv.MAX_UPLOAD = 10
        try:
            r = self.c.post(f"{self.base}/imports/adventure", content=body, headers={"content-type": "application/zip"})
            self.assertEqual((r.status_code, r.json()["detail"]), (400, "the file is too large"))
        finally:
            adv.MAX_UPLOAD = old

    def test_a_pack_over_http_and_a_put_that_doesnt_know_it(self):
        world = self.post("/worlds", {"name": "Harbor"}, 201).json()
        player = self.post("/players", {"name": "Wren"}, 201).json()
        sc = self.post("/scenarios", {"name": "Arrival", "world_id": world["id"], "player_id": player["id"]}, 201).json()
        url = f"{self.base}/scenarios/{sc['id']}"
        r = self.c.put(url + "/pack", json={"name": "Run", "about": "Fog.", "persona": True})
        self.assertEqual(r.status_code, 200, r.text)
        pack_id = r.json()["pack_id"]
        stored = self.c.get(url).json()
        del stored["pack"]                                                   # a frontend that doesn't know it
        self.assertEqual(self.c.put(url, json={**stored, "name": "Arrival 2"}).status_code, 200)
        self.assertEqual(self.c.get(url).json()["pack"]["pack_id"], pack_id)
        forged = {"pack_id": "x", "name": "", "created_at": "", "updated_at": ""}
        self.assertEqual(self.c.put(url, json={**stored, "name": "Arrival 2", "pack": forged}).status_code, 200)
        self.assertEqual(self.c.get(url).json()["pack"]["pack_id"], pack_id)  # only …/pack changes it
        other = self.post("/scenarios", {"name": "B", "world_id": world["id"], "pack": forged}, 201).json()
        self.assertIsNone(other["pack"])
        out = self.c.get(url + "/adventure")
        self.assertEqual(out.headers["content-disposition"], 'attachment; filename="Run.whimsy-adventure.zip"')
        self.assertEqual(adv.read_pack(out.content).persona["name"], "Wren")
        bad = self.c.put(f"{self.base}/scenarios/nope/pack", json={"name": "X"})
        self.assertEqual(bad.status_code, 404)
        self.assertEqual(self.c.put(url + "/pack", json={"name": ""}).status_code, 400)
        self.assertEqual(self.c.delete(url + "/pack").json(), {"ok": True})
        self.assertIsNone(self.c.get(url).json()["pack"])
        self.assertEqual(self.c.get(url).json()["name"], "Arrival 2")


if __name__ == "__main__":
    unittest.main()
