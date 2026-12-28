"""The campaign, adventure, packs and chat suites again, with every project's characters in npc_maker
(NPC_MAKER_TEMPLATES_PLAN.md S-6), the way `test_on_pg` reruns them on Postgres.

Each project opened is switched to npc_maker, with its own stand-in (`npcmaker_stub`) behind it. Every request
carries an owner's token, as a signed-in client's would, and the test's own thread holds one too, for the
calls a test makes on a tenant directly. Background jobs still run with none (D-12), and read the mirror.

    .venv/bin/python -m unittest campaign.tests.test_on_npcmaker
"""
from __future__ import annotations

import base64
import json
import tempfile
import unittest
from unittest import mock

import httpx
from bifrost.hub import Folder, Hub, Item, Manifest, Person, write

from campaign import auth_context, files, hub_in, narrator, npc_templates, service
from campaign.models import HubAddRequest, HubUpdateRequest, PlayerCharacter
from campaign.npcmaker import NpcMaker
from campaign.ports import StoreUnavailable
from campaign.tests import (test_acceptance, test_adventure, test_api, test_assist, test_cast, test_core_ai,
                            test_drafts, test_gm, test_hub_connect, test_hub_in, test_hub_out, test_imports, test_narrator, test_packs, test_projectfile)
from campaign.tests import minted
from campaign.tests.npcmaker_stub import FULL, NpcMakerStub
from campaign.tests.test_npc_templates import OWNER
from chat.tests import test_api as chat_api, test_fortuna, test_longterm, test_memory, test_projectfile as chat_projectfile
from chat.tests import test_recall, test_relationship, test_scene, test_turn

CAMPAIGN = (test_acceptance, test_adventure, test_api, test_assist, test_cast, test_core_ai, test_drafts, test_gm,
            test_hub_connect, test_hub_in, test_hub_out, test_imports, test_narrator, test_packs, test_projectfile)
CHAT = (chat_api, test_turn, test_scene, test_relationship, test_fortuna, test_memory, test_longterm, test_recall,
        chat_projectfile)
MODULES = CAMPAIGN + CHAT


def _on_npc_maker(cls):
    class OnNpcMaker(cls):
        def setUp(self):
            npc_templates.forget()
            self.npc_stubs = {}
            real_open, real_bearer = files.open_tenant, auth_context.bearer

            def open_on_npc_maker(root, project_id=files.DEFAULT_PROJECT, user_id=""):
                t = real_open(root, project_id, user_id)
                t.catalog.templates.npc_project = f"{project_id}@{abs(hash(str(root)))}"  # two roots, two projects
                if t.catalog.templates.sources.get(npc_templates.SOURCE_ID) is None:
                    t.catalog.templates.sources.save(npc_templates.TemplateSource(source=npc_templates.NPC_MAKER))
                self.npc_opened.append(t)
                return t

            def client(project_id, token):
                own = minted.token_for(project_id) if minted.on() else OWNER       # S-9: the check on
                stub = self.npc_stubs.setdefault(project_id, NpcMakerStub(tokens={OWNER: FULL, own: FULL},
                                                                          project=project_id))
                return NpcMaker(project_id, token, url="http://npc", transport=stub.transport())

            patches = [mock.patch.object(files, "open_tenant", open_on_npc_maker),
                       mock.patch.object(npc_templates, "make_client", client),
                       mock.patch.object(auth_context, "bearer", lambda h: real_bearer(h) or OWNER)]
            patches += [mock.patch.object(m, "open_tenant", open_on_npc_maker) for m in MODULES if hasattr(m, "open_tenant")]
            for p in patches:
                p.start()
                self.addCleanup(p.stop)
            self.npc_opened = []
            caller = auth_context.as_caller(OWNER)
            caller.__enter__()
            self.addCleanup(caller.__exit__)
            super().setUp()

        def tearDown(self):
            """Each character a test left behind went through npc_maker, or this rerun proves nothing. Before
            the test's own tearDown, which removes its folder."""
            try:
                self._all_linked()
            finally:
                super().tearDown()

        def _all_linked(self):
            for t in self.npc_opened:
                linked = {l.id for l in t.catalog.templates.links.list()}
                left = [m.name for m in t.catalog.templates.mirror.list() if m.id not in linked]
                self.assertEqual(left, [], "characters saved without npc_maker")
    OnNpcMaker.__name__ = OnNpcMaker.__qualname__ = f"{cls.__name__}OnNpcMaker"
    return OnNpcMaker


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(PacksOnNpcMaker))
    suite.addTests(loader.loadTestsFromTestCase(HubAddOnNpcMaker))
    suite.addTests(loader.loadTestsFromTestCase(ArrivesFromNpcMaker))
    for m in MODULES:
        for cls in vars(m).values():
            if isinstance(cls, type) and issubclass(cls, unittest.TestCase) and cls.__module__ == m.__name__:
                suite.addTests(loader.loadTestsFromTestCase(_on_npc_maker(cls)))
    return suite


# ---- adventure packs, explicitly (the owner asked that they keep working, 2026-12-14) ----
from campaign import adventure as adv                                                  # noqa: E402
from campaign.tests.test_adventure import COMPANION_PACK, png                              # noqa: E402
from campaign.tests.test_npc_templates import NpcBase                                 # noqa: E402

ZIP = {"content-type": "application/zip"}


class PacksOnNpcMaker(NpcBase):
    """Project `local` is on npc_maker (the stand-in); project `other` is local, as projects are today."""

    def imp(self, project="local", body=None):
        r = self.c.post(f"/api/v1/projects/{project}/imports/adventure", content=body or COMPANION_PACK.read_bytes(),
                        headers={**ZIP, **self.h()})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def live(self):
        return [n for n in self.stub.npcs.values() if not n["archived"]]

    def test_an_import_makes_npcs_tagged_with_it(self):
        r = self.imp()
        self.assertEqual(sorted(n["name"] for n in self.live()), ["Late Joiner", "Mara", "Tom"])
        for n in self.live():
            tag = n["card"]["extensions"]["narrative_engine"]["template"]["extra"]["adventure_pack"]
            self.assertEqual(tag["import_id"], r["import_id"])
        self.later()
        packs = self.c.get(f"{self.base}/packs", headers=self.h()).json()
        self.assertIn(r["import_id"], json.dumps(packs))
        for tid in r["template_ids"]:                                     # still tagged after a refresh
            self.assertEqual(self.mirror(tid).extra["adventure_pack"]["import_id"], r["import_id"])

    def test_it_exports_from_npc_maker(self):
        r = self.imp()
        self.later()
        out = self.c.get(f"{self.base}/scenarios/{r['scenario_id']}/adventure?player=true", headers=self.h())
        self.assertEqual(out.status_code, 200, out.text)
        names = sorted(c["name"] for c in adv.read_pack(out.content).cards)
        self.assertEqual(names, ["Late Joiner", "Mara", "Tom"])
        self.assertNotIn("adventure_pack", out.content.decode("latin-1"))      # the tag never leaves (D-3)

    def test_deleting_the_import_archives_its_characters(self):
        r = self.imp()
        self.later()
        dry = self.c.delete(f"{self.base}/imports/adventure/{r['import_id']}?dry_run=true", headers=self.h())
        self.assertEqual(dry.status_code, 200, dry.text)
        self.assertEqual(len(self.live()), 3)
        gone = self.c.delete(f"{self.base}/imports/adventure/{r['import_id']}", headers=self.h())
        self.assertEqual(gone.status_code, 200, gone.text)
        self.assertEqual(self.live(), [])
        self.assertEqual(len(self.stub.npcs), 3)                          # archived, so restorable in npc_maker
        self.assertEqual(self.c.get(f"{self.base}/templates", headers=self.h()).json()["items"], [])
        self.assertEqual(self.c.get(f"{self.base}/packs", headers=self.h()).json().get("items", []), [])

    def test_a_pack_crosses_between_a_local_project_and_an_npc_maker_one(self):
        local = self.imp("other")                                          # local: npc_maker isn't asked
        self.assertEqual(self.stub.npcs, {})
        out = self.c.get(f"/api/v1/projects/other/scenarios/{local['scenario_id']}/adventure?player=true")
        there = self.imp("local", out.content)
        self.assertEqual(sorted(n["name"] for n in self.live()), ["Late Joiner", "Mara", "Tom"])
        self.later()
        back = self.c.get(f"{self.base}/scenarios/{there['scenario_id']}/adventure?player=true", headers=self.h())
        self.imp("other", back.content)
        names = sorted(t["name"] for t in self.c.get("/api/v1/projects/other/templates").json()["items"])
        self.assertEqual(names, ["Late Joiner", "Late Joiner", "Mara", "Mara", "Tom", "Tom"])

    def test_an_import_that_fails_partway_archives_what_it_made(self):
        posts = {"n": 0}

        def third_fails(request):
            if request.method == "POST" and request.url.path.endswith("/npcs"):
                posts["n"] += 1
                if posts["n"] == 3:
                    return httpx.Response(503, json={"detail": "busy"})
            return None
        self.stub.fail = third_fails
        r = self.c.post(f"{self.base}/imports/adventure", content=COMPANION_PACK.read_bytes(), headers={**ZIP, **self.h()})
        self.assertEqual(r.status_code, 503, r.text)
        self.assertEqual(len(self.stub.npcs), 2)
        self.assertEqual(self.live(), [])
        self.assertEqual(self.tenant.catalog.templates.mirror.list(), [])
        self.assertEqual(self.c.get(f"{self.base}/worlds", headers=self.h()).json()["items"], [])


class HubAddOnNpcMaker(NpcBase):
    """A character added from a content hub is an NPC, and one that fails half done isn't left behind."""

    def test_a_portrait_that_fails_archives_what_was_made(self):
        def item(name, picture=None):
            m = Manifest(kind="character", id=f"{name.lower()}-00000001", version=1, name=name, by="x", basis="original",
                         licence="x", rating="teen")
            return write(Item(m, {"name": name}, picture))

        def no_portraits(request):
            return httpx.Response(503, json={"detail": "busy"}) if request.url.path.endswith("/portrait") else None
        body = HubAddRequest(characters=[{"id": "tam-00000001"}, {"id": "wren-00000001"}])
        with tempfile.TemporaryDirectory() as tmp, auth_context.as_caller(OWNER):
            hub = Folder("Halo", tmp)
            hub.add(item("Tam"))
            hub.add(item("Wren", base64.b64decode(png())))
            self.stub.fail = no_portraits
            with self.assertRaises(StoreUnavailable):
                hub_in.add(self.tenant, Hub([hub]), body)
            self.assertEqual([bool(n["archived"]) for n in self.stub.npcs.values()], [True, True])
            self.assertEqual(self.tenant.catalog.templates.mirror.list(), [])
            self.stub.fail = None
            hub_in.add(self.tenant, Hub([hub]), body)
            self.assertEqual(sorted(n["name"] for n in self.stub.npcs.values() if not n["archived"]), ["Tam", "Wren"])


class ArrivesFromNpcMaker(NpcBase):
    """npc_maker adds a character from a content hub by itself (S-6): the card's `extensions.hub` says so."""
    TAM = "tam-00000001"
    HUB = {"id": TAM, "version": 1, "source": "Halo"}

    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Folder("Halo", tmp.name)
        self.hub = Hub([self.folder])
        self.folder.add(self.era())
        self.folder.add(self.tam(1, "A deckhand."))

    def item(self, kind, hub_id, version, content, **kw):
        return write(Item(Manifest(kind=kind, id=hub_id, version=version, name=content["name"], by="x", basis="original",
                                   licence="x", rating="teen", **kw), content))

    def era(self):
        return self.item("era", "harbour-00000001", 1, {"name": "Harbour", "lore": [
            {"id": "l1", "name": "One", "content": "SECRET-5c2", "visibility": "restricted", "access": [self.TAM],
             "constant": True}]}, characters=(Person(self.TAM, "Tam"),))

    def tam(self, version, description):
        return self.item("character", self.TAM, version, {"name": "Tam", "description": description})

    def worlds(self):
        return self.tenant.catalog.worlds.list()

    def read_later(self):
        self.later()
        return self.c.get(f"{self.base}/templates", headers=self.h()).json()["items"]

    def test_a_new_playthrough_tells_them_and_the_first_is_unchanged(self):
        with auth_context.as_caller(OWNER):
            hub_in.add(self.tenant, self.hub, HubAddRequest(era={"id": "harbour-00000001"}))
        w = self.worlds()[0]
        player = self.tenant.catalog.players.save(PlayerCharacter(name="Eli", project_id="local"))
        first = service.start(self.tenant, w.id, player.id).campaign.id
        url = f"{self.base}/campaigns/{first}/player-view?player_id={player.id}"
        view = self.c.get(url, headers=self.h()).json()
        self.stub.add({"name": "Tam", "description": "A deckhand.", "extensions": {"hub": self.HUB}})
        tam = self.read_later()[0]
        self.assertEqual((tam["extra"]["hub"], tam["seed_id"]), (self.HUB, self.TAM))
        w = self.worlds()[0]
        self.assertEqual((w.lore[0].access, w.extra["hub"].get("waiting")), ([tam["id"]], None))
        self.assertEqual(self.c.get(url, headers=self.h()).json(), view)
        self.tenant.catalog.worlds.save(w.model_copy(update={"cast": [tam["id"]]}))
        p = service.start(self.tenant, w.id, player.id)
        scene = service.scene_for(p, self.tenant, "I look around.")
        member = next(m for m in p.state.cast.values() if m.template_id)
        self.assertIn("SECRET-5c2", json.dumps(narrator.compile_core(scene, member, 16384).messages))
        self.assertEqual(self.c.get(url, headers=self.h()).json(), view)

    def test_their_own_lore_waits_for_who_it_names(self):
        wren = "wren-00000002"
        self.stub.add({"name": "Tam", "extensions": {"hub": self.HUB}, "character_book": {"entries": [
            {"id": "own1", "content": "SECRET-a1", "visibility": "restricted", "access": [wren, "someone-here"]}]}})
        tam = self.read_later()[0]
        self.assertEqual((tam["lore"][0]["access"], tam["extra"]["hub"]["waiting"]),
                         (["someone-here"], {"lore": {"own1": [wren]}}))
        self.assertEqual(self.read_later()[0], tam)
        self.stub.add({"name": "Wren", "extensions": {"hub": {"id": wren, "version": 1, "source": "Halo"}}})
        now = {t["name"]: t for t in self.read_later()}
        now = {t["name"]: t for t in self.read_later()}
        self.assertEqual(now["Tam"]["lore"][0]["access"], ["someone-here", now["Wren"]["id"]])
        self.assertNotIn("waiting", now["Tam"]["extra"]["hub"])

    def test_connecting_that_fails_is_tried_again_and_stops_no_read(self):
        with auth_context.as_caller(OWNER):
            hub_in.add(self.tenant, self.hub, HubAddRequest(era={"id": "harbour-00000001"}))
        self.stub.add({"name": "Tam", "extensions": {"hub": self.HUB}})
        with mock.patch.object(hub_in, "_connect", side_effect=RuntimeError("down")), self.assertLogs(level="ERROR"):
            self.assertEqual([t["name"] for t in self.read_later()], ["Tam"])
        self.assertEqual(self.worlds()[0].lore[0].access, [])
        self.read_later()
        self.assertEqual(len(self.worlds()[0].lore[0].access), 1)

    def test_an_update_of_one_npc_maker_added(self):
        # As npc_maker stores a card: every field it has, with its own dates.
        self.stub.keep = lambda card: {"appearance": "", "power_dynamic": 0.0, "social_acceptance": 50.0, "scenario": "",
                                       "tags": [], "alternate_greetings": [], "character_book": None,
                                       "created_at": "2026-12-28T00:00:00", "updated_at": "2026-12-28T00:00:01", **card}
        npc = self.stub.add({"name": "Tam", "description": "A deckhand.", "extensions": {"hub": self.HUB}})
        tam = self.read_later()[0]
        self.folder.add(self.tam(2, "Older now."))
        with auth_context.as_caller(OWNER):
            found = hub_in.updates(self.tenant, self.hub)
            self.assertEqual([(x["id"], x["newest"], x["edited"]) for x in found], [(tam["id"], 2, False)])
            hub_in.update(self.tenant, self.hub, HubUpdateRequest(kind="character", id=tam["id"]))
            self.assertEqual(hub_in.updates(self.tenant, self.hub), [])
        self.assertEqual(self.stub.npcs[npc["id"]]["card"]["description"], "Older now.")
        after = self.read_later()[0]
        self.assertEqual((after["description"], after["extra"]["hub"]["version"]), ("Older now.", 2))

    def test_one_edited_in_npc_maker_is_not_updated(self):
        npc = self.stub.add({"name": "Tam", "description": "A deckhand.", "extensions": {"hub": self.HUB}})
        self.read_later()
        self.folder.add(self.tam(2, "Older now."))
        for change in ({"description": "Mine."}, {"description": "A deckhand.", "appearance": "tall"}):
            self.stub.edit(npc["id"], **change)
            self.read_later()
            with auth_context.as_caller(OWNER):
                self.assertTrue(hub_in.updates(self.tenant, self.hub)[0]["edited"], change)

