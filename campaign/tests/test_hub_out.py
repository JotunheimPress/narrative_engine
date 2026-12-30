"""Settings, eras and characters as content hub items (jp-parent docs/spec-content-hub.md S-3).

    .venv/bin/python -m unittest campaign.tests.test_hub_out
"""
from __future__ import annotations

import base64
import io
import unittest
import zipfile

from bifrost.hub import read

from campaign.files import open_tenant
from campaign.models import Template
from campaign.tests.test_adventure import png
from campaign.tests.test_api import ApiBase

ABOUT = {"by": "Someone", "basis": "fan work", "rating": "teen"}
SECRETS = ("OTHERAPP", "IMPORTSOURCE", "seedmark", "LOREEXT", "UNMAPPED", "PLAYERNAME", "secret")   # never in a file


def inside(data: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return b"\n".join(zf.read(n) for n in zf.namelist())


class HubOut(ApiBase):
    def setUp(self):
        super().setUp()
        self.player = self.post("/players", {"name": "PLAYERNAME", "seed_id": "seedmark-player"}, 201).json()
        self.wren = self.post("/templates", {"name": "Wren", "seed_id": "seedmark-wren"}, 201).json()
        self.tam = self.post("/templates", {"name": "Tam", "secret_ids": ["l-tide"]}, 201).json()
        self.otto = self.post("/templates", {
            "name": "Ottoline Pike", "description": "A ferrywoman.", "image": png(), "people": [{"name": "Old Bo"}],
            "relationships": [{"character_id": "seedmark-wren", "type": "aunt"},
                              {"character_id": "seedmark-player", "type": "friend"}],
            "lore": [{"id": "own", "name": "Her boat", "content": "It leaks.", "visibility": "restricted",
                      "extensions": {"min_stage": "close", "x": "LOREEXT"}}],
            "extra": {"book": "OTHERAPP", "card": {
                "tags": ["ferry"], "unmapped": {"appearance": "Grey braid.", "power_dynamic": 0.5, "note": "UNMAPPED"},
                "extensions": {"other": {"x": "OTHERAPP"}, "whimsy": {"look": {"hair": "grey"}, "starters": ["Hello."],
                                                                     "import_source": {"text": "IMPORTSOURCE"}}}}}},
            201).json()
        self.setting = self.post("/worlds", {"name": "Saltmarch", "kind": "setting", "rules": "Tides answer."}, 201).json()
        self.era = self.post("/worlds", {
            "name": "Harbour", "builds_on": self.setting["id"], "starts": "1890-01-01", "ends": "1890-12-31",
            "rules": "Ice holds.", "narrator_guidance": "Slowly.", "extra": {"x": "OTHERAPP"},
            "cast": [self.otto["id"], self.tam["id"]],
            "lore": [{"id": "l-ledger", "name": "The ledger", "content": "She burned it.", "visibility": "restricted",
                      "access": [self.otto["id"], self.wren["id"], self.player["id"]], "extensions": {"y": "LOREEXT"}},
                     {"id": "l-tide", "name": "The tide", "content": "It is late.", "visibility": "restricted"}],
            "timeline": [{"id": "e-thaw", "name": "The thaw", "on": "1890-03-01", "access": [self.wren["id"]]}]},
            201).json()

    def item(self, path, item_id, status=200, **body):
        r = self.c.post(f"{self.base}/{path}/{item_id}/hub-item", json={**ABOUT, **body})
        self.assertEqual(r.status_code, status, r.text)
        return r.content if status == 200 else r.json()

    def preview(self, path, item_id, **body):
        r = self.c.post(f"{self.base}/{path}/{item_id}/hub-item?preview=true", json={**ABOUT, **body})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def extra(self, path, item_id):
        return self.c.get(f"{self.base}/{path}/{item_id}").json()["extra"]

    def local_ids(self):
        return [x["id"] for x in (self.player, self.wren, self.tam, self.otto, self.setting, self.era)]

    def clean(self, data):
        raw = data + inside(data)
        for word in (*SECRETS, *self.local_ids(), "narrative_engine", "project_id", "seed_id", "created_at"):
            self.assertNotIn(word.encode(), raw, word)

    # ---- an era ----
    def test_an_era_goes_out_with_hub_ids_only(self):
        data = self.item("worlds", self.era["id"], about="Winter.")
        self.clean(data)
        got = read(data)
        m, c = got.manifest, got.content
        self.assertEqual((m.kind, m.version, m.name, m.by, m.about), ("era", 1, "Harbour", "Someone", "Winter."))
        ids = {p.name: p.id for p in m.characters}
        self.assertEqual({p.name: p.in_cast for p in m.characters}, {"Ottoline Pike": True, "Tam": True, "Wren": False})
        lore = {e["id"]: e for e in c["lore"]}
        self.assertEqual(lore["l-ledger"]["access"], [ids["Ottoline Pike"], ids["Wren"]])
        self.assertEqual(lore["l-tide"]["access"], [ids["Tam"]])              # he knew it by his own secret_ids
        self.assertEqual(c["timeline"][0]["access"], [ids["Wren"]])
        self.assertEqual((c["starts"], c["ends"], c["rules"], c["narrator_guidance"]),
                         ("1890-01-01", "1890-12-31", "Ice holds.", "Slowly."))
        self.assertEqual([(s.kind, s.name) for s in m.suggests], [("setting", "Saltmarch")])
        self.assertNotIn(b"Tides answer", inside(data))                       # suggested, not carried along
        for t in (self.otto, self.tam, self.wren):
            self.assertEqual(self.extra("templates", t["id"])["hub"]["published"],
                             {"id": ids[t["name"]], "version": 0, "of": t["id"]})

    def test_ids_stay_and_versions_count(self):
        first = read(self.item("worlds", self.era["id"])).manifest
        otto = read(self.item("templates", self.otto["id"])).manifest
        again = read(self.item("worlds", self.era["id"], notes="More ice")).manifest
        setting = read(self.item("worlds", self.setting["id"])).manifest
        self.assertEqual((again.id, again.version, again.notes), (first.id, 2, "More ice"))
        self.assertEqual(again.characters, first.characters)
        self.assertEqual((otto.id, otto.version), (next(p.id for p in first.characters if p.name == "Ottoline Pike"), 1))
        self.assertEqual((setting.kind, setting.id), ("setting", first.suggests[0].id))

    def test_a_put_keeps_the_mark_and_a_duplicate_does_not_take_it(self):
        first = read(self.item("worlds", self.era["id"])).manifest
        stored = self.c.get(f"{self.base}/worlds/{self.era['id']}").json()
        for extra in ({}, {"hub": {"published": {"id": "forged-00000000", "version": 9, "of": self.era["id"]}}}):
            r = self.c.put(f"{self.base}/worlds/{self.era['id']}", json={**stored, "extra": extra})
            self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(read(self.item("worlds", self.era["id"])).manifest.id, first.id)
        copy = self.post("/worlds", {**stored, "name": "Harbour 2"}, 201).json()
        twin = read(self.item("worlds", copy["id"])).manifest
        self.assertNotEqual(twin.id, first.id)
        self.assertEqual(twin.version, 1)

    def test_nothing_else_about_the_author_s_copies_changes(self):
        before = {k: self.c.get(f"{self.base}/{k}").json()["items"] for k in ("worlds", "templates", "players")}
        self.item("worlds", self.era["id"])
        for k, old in before.items():
            for a, b in zip(old, self.c.get(f"{self.base}/{k}").json()["items"]):
                b["extra"].pop("hub", None)
                self.assertEqual({**a, "updated_at": ""}, {**b, "updated_at": ""})

    # ---- a character ----
    def test_a_character(self):
        data = self.item("templates", self.otto["id"])
        self.clean(data)
        got = read(data)
        c = got.content
        self.assertTrue(got.picture.startswith(b"\x89PNG"))
        self.assertEqual((got.manifest.kind, c["name"], c["appearance"], c["power_dynamic"], c["tags"]),
                         ("character", "Ottoline Pike", "Grey braid.", 0.5, ["ferry"]))
        w = c["extensions"]["whimsy"]
        self.assertEqual((w["look"], w["starters"], w["people"][0]["name"]), ({"hair": "grey"}, ["Hello."], "Old Bo"))
        wren = self.extra("templates", self.wren["id"])["hub"]["published"]["id"]
        self.assertEqual([(r["character_id"], r["type"]) for r in w["relationships"]], [(wren, "aunt")])
        entry = c["character_book"]["entries"][0]
        self.assertEqual((entry["content"], entry["visibility"], entry["min_stage"]), ("It leaks.", "restricted", "close"))

    def test_a_portrait_that_is_not_a_picture_stays(self):
        t = self.post("/templates", {"name": "Bo", "image": base64.b64encode(b"RIFFxxxxWEBP").decode()}, 201).json()
        self.assertIsNone(read(self.item("templates", t["id"])).picture)
        self.assertIn("portrait: it isn't a PNG or JPEG", self.preview("templates", t["id"])["left_out"])

    # ---- the preview ----
    def test_the_preview_shows_every_text_and_saves_nothing(self):
        for path, i in (("worlds", self.era["id"]), ("templates", self.otto["id"])):
            p = self.preview(path, i, about="Winter.", notes="First")
            self.assertFalse([x for k in ("worlds", "templates") for x in self.c.get(f"{self.base}/{k}").json()["items"]
                              if "hub" in x["extra"]])
            shown = {t["text"] for t in p["texts"]}
            sent = read(self.item(path, i, about="Winter.", notes="First"))

            def strings(v):
                return [v] if isinstance(v, str) else [s for x in (v.values() if isinstance(v, dict) else v)
                                                       for s in strings(x)] if isinstance(v, (dict, list)) else []
            hub_ids = {sent.manifest.id, *(q.id for q in sent.manifest.characters), *(s.id for s in sent.manifest.suggests)}
            hub_ids |= {r["character_id"] for r in sent.content.get("extensions", {}).get("whimsy", {}).get("relationships", [])}
            missing = {s for s in strings(sent.content) if s.strip()} - shown - hub_ids
            self.assertEqual(missing, set())
            self.assertLessEqual({"Winter.", "First", "Someone"}, shown)
            for x in (self.otto, self.tam, self.wren, self.era, self.setting):         # as if never published
                self._unmark(x["id"])
        self.assertEqual(p["picture"], True)

    def _unmark(self, i):
        cat = open_tenant(self.root, "local").catalog
        for coll in (cat.worlds, cat.templates):
            x = coll.get(i)
            if x is not None:
                coll.save(x.model_copy(update={"extra": {k: v for k, v in x.extra.items() if k != "hub"}}))

    def test_the_preview_says_what_stays(self):
        left = self.preview("worlds", self.era["id"])["left_out"]
        self.assertEqual(left, ["lore, The ledger: another app's settings",
                                "lore, The ledger: someone who isn't one of the project's characters"])
        left = self.preview("templates", self.otto["id"])["left_out"]
        self.assertEqual(set(left), {"card: note", "card: other's settings", "card: import_source",
                                     "own lore, Her boat: another app's settings",
                                     "relationships: friend (to someone who isn't one of the project's characters)"})
        where = [t["where"] for t in self.preview("worlds", self.era["id"])["texts"] if t["text"] == "She burned it."]
        self.assertEqual(where, ["lore › The ledger › content"])

    # ---- copies of others' items, and suggestions ----
    def test_a_copy_of_someone_else_s_item(self):
        t = self.post("/templates", {"name": "Bo", "extra": {"hub": {"id": "bo-0a1b2c3d", "version": 4}}}, 201).json()
        w = self.post("/worlds", {"name": "Quay", "cast": [t["id"]]}, 201).json()
        self.assertEqual(read(self.item("worlds", w["id"])).manifest.characters[0].id, "bo-0a1b2c3d")   # theirs, still
        m = read(self.item("templates", t["id"], notes="Older now.")).manifest
        self.assertNotEqual(m.id, "bo-0a1b2c3d")
        self.assertEqual((m.version, m.notes), (1, "Older now.\nMade from bo-0a1b2c3d."))
        self.assertEqual(self.extra("templates", t["id"])["hub"]["id"], "bo-0a1b2c3d")

    def test_suggestions(self):
        m = read(self.item("worlds", self.era["id"], suggests=[
            {"kind": "setting", "id": self.setting["id"], "why": "How tides work"},
            {"kind": "style", "id": "oils-0a1b2c3d", "name": "Oils"}])).manifest
        self.assertEqual([(s.kind, s.name, s.why) for s in m.suggests],
                         [("setting", "Saltmarch", "How tides work"), ("style", "Oils", "")])
        for bad in ({"kind": "style", "id": "nope"}, {"kind": "era", "id": self.setting["id"]}):
            self.item("worlds", self.era["id"], 400, suggests=[bad])

    # ---- refused ----
    def test_what_is_refused(self):
        self.item("worlds", "nope", 404)
        self.item("templates", "nope", 404)
        self.item("worlds", self.era["id"], 422, basis="mine")
        self.item("worlds", self.era["id"], 400, by=" ")
        self.item("worlds", self.era["id"], 400, about="x" * 601)
        self.assertNotIn("hub", self.extra("worlds", self.era["id"]))          # and no version is used up

    def test_every_field_is_decided(self):
        """A new field fails here until someone says whether it may go out."""
        from campaign.models import LoreEntry, TimelineEvent, World
        self.assertEqual(set(World.model_fields), {
            "name", "description", "rules", "narrator_guidance", "relationship_mode", "lore", "starts", "ends", "timeline",
            "writing_style",
            "writing_style_off", "kind", "schema_version", "id", "project_id", "seed_id", "builds_on", "cast", "extra", "created_at", "updated_at"})
        self.assertEqual(set(Template.model_fields), {
            "name", "pronouns", "description", "personality", "speech_style", "example_dialogue", "goals", "secret_ids",
            "groups", "aliases", "role", "agency", "relationships", "people", "lore", "first_line", "image",
            "schema_version", "id", "project_id", "seed_id", "extra", "created_at", "updated_at"})
        self.assertEqual(set(LoreEntry.model_fields), {
            "id", "name", "keys", "secondary_keys", "selective", "constant", "content", "enabled", "case_sensitive",
            "insertion_order", "priority", "position", "comment", "tags", "visibility", "access", "extensions",
            "guarded", "cover"})
        self.assertEqual(set(TimelineEvent.model_fields), {
            "id", "name", "on", "until", "what", "access", "after", "depends_on", "enabled"})


if __name__ == "__main__":
    unittest.main()
