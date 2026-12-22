"""A project on npc_maker reads and writes its characters there (NPC_MAKER_TEMPLATES_PLAN.md S-4).

Against the stand-in (`npcmaker_stub`), through the real `/templates` routes and the file store.

    .venv/bin/python -m unittest campaign.tests.test_npc_templates
"""
from __future__ import annotations

import base64
import time
import unittest
from unittest import mock

import httpx

from campaign import npc_templates
from campaign.files import open_tenant
from campaign.models import LoreEntry, Template
from campaign.npc_templates import TemplateSource
from campaign.npcmaker import NpcMaker
from campaign.tests.npcmaker_stub import FULL, TESTER, NpcMakerStub
from campaign.tests.test_api import ApiBase
from campaign.auth_context import as_caller
from campaign.tests.test_auth_context import jwt
from campaign.tests.test_npc_card import as_npc_maker_keeps

from campaign.tests import minted
# Signed when the suite runs with the caller check on (S-9), so narrative_engine lets them through to npc_maker.
OWNER = minted.token_for("local") if minted.on() else jwt({"sub": "u1", "project_id": "local", "role": "owner"})
TESTER_TOKEN = (minted.token_for("local", "tester", "u2") if minted.on()
                else jwt({"sub": "u2", "project_id": "local", "role": "tester"}))
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/5+hHgAHggJ/PchI7wAAAABJRU5ErkJggg==")
PNG2 = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class NpcBase(ApiBase):
    """The API on a file store whose project `local` is on npc_maker, the stand-in behind it."""

    def setUp(self):
        super().setUp()
        npc_templates.forget()
        self.stub = NpcMakerStub(tokens={OWNER: FULL, TESTER_TOKEN: TESTER}, project="local")
        transport = self.stub.transport()
        patcher = mock.patch.object(npc_templates, "make_client",
                                    lambda project_id, token: NpcMaker(project_id, token, url="http://npc",
                                                                       transport=transport))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = Clock()
        tp = mock.patch.object(npc_templates.time, "monotonic", self.clock)
        tp.start()
        self.addCleanup(tp.stop)
        self.tenant = open_tenant(self.root, "local")
        self.tenant.catalog.templates.sources.save(TemplateSource(source="npc_maker"))

    def h(self, token=OWNER):
        return {"Authorization": f"Bearer {token}"} if token else {}

    def later(self):
        self.clock.now += npc_templates.MIRROR_TTL + 0.01

    def make(self, **kw):
        body = {"name": "Wren Hale", "description": "A harbor pilot.", **kw}
        r = self.c.post(f"{self.base}/templates", json=body, headers=self.h())
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def mirror(self, tid):
        return self.tenant.catalog.templates.mirror.get(tid)


class Writes(NpcBase):
    def test_a_new_character_is_made_in_npc_maker(self):
        t = self.make(goals=["Keep the lamps lit"])
        (npc,) = self.stub.npcs.values()
        self.assertEqual(npc["card"]["name"], "Wren Hale")
        self.assertEqual(npc["card"]["extensions"]["narrative_engine"]["template"]["goals"], ["Keep the lamps lit"])
        link = self.tenant.catalog.templates.links.get(t["id"])
        self.assertEqual((link.npc_id, link.revision), (npc["id"], 1))
        self.assertEqual(self.mirror(t["id"]).name, "Wren Hale")
        self.assertNotEqual(t["id"], npc["id"])                     # our id stays ours (D-3)

    def test_an_edit_updates_the_npc(self):
        t = self.make()
        r = self.c.put(f"{self.base}/templates/{t['id']}", json={**t, "description": "Retired."}, headers=self.h())
        self.assertEqual(r.status_code, 200, r.text)
        (npc,) = self.stub.npcs.values()
        self.assertEqual((npc["card"]["description"], npc["revision"]), ("Retired.", 2))

    @unittest.skipIf(minted.on(), "with the caller check on, narrative_engine refuses first (test_auth covers it)")
    def test_a_write_without_a_token_is_refused(self):
        for call in (lambda: self.c.post(f"{self.base}/templates", json={"name": "W"}),):
            r = call()
            self.assertEqual(r.status_code, 401)
            self.assertIn("sign in to change characters", r.json()["detail"])
        t = self.make()
        self.assertEqual(self.c.delete(f"{self.base}/templates/{t['id']}").status_code, 401)
        self.assertEqual(len(self.stub.npcs), 1)

    @unittest.skipIf(minted.on(), "with the caller check on, narrative_engine refuses first (test_auth covers it)")
    def test_a_tester_cant_write(self):
        r = self.c.post(f"{self.base}/templates", json={"name": "W"}, headers=self.h(TESTER_TOKEN))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.stub.npcs, {})

    def test_a_revision_clash_is_a_409(self):
        """npc_maker changed it after this project's last refresh, within MIRROR_TTL (D-13)."""
        t = self.make()
        self.c.get(f"{self.base}/templates", headers=self.h())
        self.stub.edit(next(iter(self.stub.npcs)), description="Changed in npc_maker.")
        r = self.c.put(f"{self.base}/templates/{t['id']}", json={**t, "personality": "Mine."}, headers=self.h())
        self.assertEqual(r.status_code, 409)

    def test_delete_archives(self):
        t = self.make()
        r = self.c.delete(f"{self.base}/templates/{t['id']}", headers=self.h())
        self.assertIn(r.status_code, (200, 204), r.text)
        (npc,) = self.stub.npcs.values()
        self.assertTrue(npc["archived"])
        self.assertIsNone(self.mirror(t["id"]))
        self.assertIsNone(self.tenant.catalog.templates.links.get(t["id"]))

    def test_npc_maker_down_writes_503_reads_the_mirror(self):
        t = self.make()
        self.stub.fail = lambda request: (_ for _ in ()).throw(httpx.ConnectError("down"))
        self.later()
        r = self.c.get(f"{self.base}/templates/{t['id']}", headers=self.h())
        self.assertEqual((r.status_code, r.json()["name"]), (200, "Wren Hale"))
        r = self.c.put(f"{self.base}/templates/{t['id']}", json={**t, "name": "X"}, headers=self.h())
        self.assertEqual(r.status_code, 503)
        self.assertEqual(self.mirror(t["id"]).name, "Wren Hale")


class Portraits(NpcBase):
    def test_a_portrait_goes_to_npc_maker_and_back(self):
        t = self.make(image=base64.b64encode(PNG).decode())
        npc_id = next(iter(self.stub.npcs))
        self.assertEqual(self.stub.portraits[npc_id][1][:8], PNG[:8])
        self.assertNotIn("image", self.stub.npcs[npc_id]["card"])
        self.stub.repaint(npc_id, PNG2)                             # changed in npc_maker's app
        self.later()
        got = self.c.get(f"{self.base}/templates/{t['id']}", headers=self.h()).json()
        self.assertEqual(base64.b64decode(got["image"]), PNG2)
        self.stub.repaint(npc_id, None)
        self.later()
        self.assertIsNone(self.c.get(f"{self.base}/templates/{t['id']}", headers=self.h()).json()["image"])

    def test_removing_it_here_removes_it_there(self):
        t = self.make(image=base64.b64encode(PNG).decode())
        self.c.put(f"{self.base}/templates/{t['id']}", json={**t, "image": None}, headers=self.h())
        self.assertEqual(self.stub.portraits, {})

    def test_an_unchanged_portrait_isnt_sent_again(self):
        t = self.make(image=base64.b64encode(PNG).decode())
        self.c.get(f"{self.base}/templates", headers=self.h())          # refreshed: the PUT won't list
        n = len(self.stub.requests)
        self.c.put(f"{self.base}/templates/{t['id']}", json={**t, "description": "x"}, headers=self.h())
        self.assertEqual([r.method for r in self.stub.requests[n:]], ["PUT"])


class Reads(NpcBase):
    def test_an_edit_in_npc_maker_shows_after_the_ttl(self):
        t = self.make()
        self.c.get(f"{self.base}/templates", headers=self.h())
        self.stub.edit(next(iter(self.stub.npcs)), description="Edited there.")
        self.assertEqual(self.c.get(f"{self.base}/templates/{t['id']}", headers=self.h()).json()["description"],
                         "A harbor pilot.")
        self.later()
        self.assertEqual(self.c.get(f"{self.base}/templates/{t['id']}", headers=self.h()).json()["description"],
                         "Edited there.")

    def test_an_npc_made_in_npc_maker_appears_with_its_own_id(self):
        n = self.stub.add({"name": "Mara Vell", "description": "A smuggler."})
        self.later()
        items = self.c.get(f"{self.base}/templates", headers=self.h()).json()["items"]
        self.assertEqual([(i["id"], i["name"]) for i in items], [(n["id"], "Mara Vell")])

    def test_archived_in_npc_maker_is_gone_here(self):
        t = self.make()
        self.stub.npcs[next(iter(self.stub.npcs))]["archived"] = "2026-12-14"
        self.later()
        self.assertEqual(self.c.get(f"{self.base}/templates/{t['id']}", headers=self.h()).status_code, 404)

    def test_a_testers_read_doesnt_refresh_and_secrets_stay(self):
        secret = LoreEntry(name="Debt", keys=["debt"], content="She owes the harbormaster.", visibility="secret")
        t = self.make(lore=[secret.model_dump()])
        self.stub.edit(next(iter(self.stub.npcs)), description="Edited there.")
        self.later()
        n = len(self.stub.requests)
        got = self.c.get(f"{self.base}/templates/{t['id']}", headers=self.h(TESTER_TOKEN)).json()
        self.assertEqual(len(self.stub.requests), n)                  # nothing asked of npc_maker
        self.assertEqual(got["description"], "A harbor pilot.")
        self.assertEqual([e.content for e in self.mirror(t["id"]).lore], ["She owes the harbormaster."])
        self.assertNotEqual(t["lore"][0]["visibility"], "public")

    def test_an_owners_refresh_keeps_the_secrets_too(self):
        self.stub.keep = as_npc_maker_keeps          # npc_maker drops lore visibility, as its model does
        secret = LoreEntry(name="Debt", keys=["debt"], content="She owes the harbormaster.", visibility="secret")
        t = self.make(lore=[secret.model_dump()])
        self.stub.edit(next(iter(self.stub.npcs)), description="Edited there.")
        self.later()
        self.c.get(f"{self.base}/templates", headers=self.h())
        m = self.mirror(t["id"])
        self.assertEqual((m.description, [(e.content, e.visibility) for e in m.lore]),
                         ("Edited there.", [("She owes the harbormaster.", t["lore"][0]["visibility"])]))

    @unittest.skipIf(minted.on(), "with the caller check on, narrative_engine refuses first (test_auth covers it)")
    def test_no_token_reads_the_mirror_and_asks_nothing(self):
        t = self.make()
        self.later()
        n = len(self.stub.requests)
        self.assertEqual(self.c.get(f"{self.base}/templates/{t['id']}").json()["name"], "Wren Hale")
        self.assertEqual(self.tenant.catalog.templates.get(t["id"]).name, "Wren Hale")   # as a memory job reads
        self.assertEqual(len(self.stub.requests), n)

    def test_one_refresh_per_ttl(self):
        self.make()
        self.later()
        n = len(self.stub.requests)
        for _ in range(5):
            self.c.get(f"{self.base}/templates", headers=self.h())
        self.assertEqual(len(self.stub.requests) - n, 1)

    def test_500_unchanged_npcs_refresh_in_under_a_second(self):
        cat = self.tenant.catalog.templates
        with as_caller(OWNER):
            for i in range(500):
                self.stub.add({"name": f"NPC {i}"})
            cat.refresh(force=True)                                   # the first copy
            self.assertEqual(len(cat.mirror.list()), 500)
            saves = []
            real = cat.mirror.save
            cat.mirror.save = lambda t: saves.append(t.id) or real(t)
            start = time.perf_counter()
            self.assertTrue(cat.refresh(force=True))
            took = time.perf_counter() - start
        self.assertEqual(saves, [])                                   # nothing changed, nothing written
        self.assertLess(took, 1.0, f"{took:.2f}s")


class StaysLocal(ApiBase):
    def test_a_local_project_never_calls_npc_maker(self):
        with mock.patch.object(npc_templates, "make_client", side_effect=AssertionError("called")):
            r = self.c.post(f"{self.base}/templates", json={"name": "W"}, headers={"Authorization": f"Bearer {OWNER}"})
            self.assertEqual(r.status_code, 201)
            self.assertEqual(self.c.get(f"{self.base}/templates", headers={"Authorization": f"Bearer {OWNER}"})
                             .json()["items"][0]["name"], "W")
            r = self.c.post(f"{self.base}/templates", json={"name": "No token"})
            self.assertEqual(r.status_code, 201)


if __name__ == "__main__":
    unittest.main()


WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8L\x0d\x00\x00\x00/\x00\x00\x00\x10\x07\x10\x11\x11\x88\x88\xfe\x07\x00"


class FromTheReview(NpcBase):
    """What the branch review found (2026-12-14)."""

    @unittest.skipIf(minted.on(), "with the caller check on, narrative_engine refuses first (test_auth covers it)")
    def test_a_refused_delete_touches_nothing_else(self):
        mara, tom, world, player, sc = self.world()     # made through the API with the owner's token below
        r = self.c.delete(f"{self.base}/templates/{mara['id']}", headers=self.h(TESTER_TOKEN))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.c.get(f"{self.base}/worlds/{world['id']}", headers=self.h()).json()["cast"],
                         [mara["id"], tom["id"]])
        self.assertEqual(self.c.get(f"{self.base}/scenarios/{sc['id']}", headers=self.h()).json()["members"],
                         sc["members"])

    def post(self, path, body, status=None):                  # ApiBase.world, signed in
        r = self.c.post(self.base + path, json=body, headers=self.h())
        if status is not None:
            self.assertEqual(r.status_code, status, r.text)
        return r

    def test_a_portrait_that_fails_leaves_no_orphan_and_goes_on_the_next_move(self):
        self.tenant.catalog.templates.sources.delete(npc_templates.SOURCE_ID)
        t = super().post("/templates", {"name": "Wren", "image": base64.b64encode(PNG).decode()}, 201).json()
        self.stub.fail = lambda q: httpx.Response(503, json={"detail": "busy"}) if q.url.path.endswith("/portrait") else None
        move = lambda: self.c.post(f"{self.base}/templates/move-to-npc-maker", headers=self.h()).json()
        r = move()
        self.assertEqual((len(r["failed"]), r["switched"]), (1, False))
        self.assertEqual(self.tenant.catalog.templates.links.get(t["id"]).npc_id, next(iter(self.stub.npcs)))
        self.stub.fail = None
        r = move()
        self.assertEqual((r["failed"], r["switched"]), ([], True))
        self.assertEqual(len(self.stub.npcs), 1)                                  # no second NPC
        self.assertIn(next(iter(self.stub.npcs)), self.stub.portraits)

    def test_webp_portraits_both_ways(self):
        t = self.make(image=base64.b64encode(WEBP).decode())
        npc_id = next(iter(self.stub.npcs))
        self.assertEqual(self.stub.portraits[npc_id], ("image/webp", WEBP))
        self.stub.repaint(npc_id, WEBP + b"\0", "image/webp")
        self.later()
        got = self.c.get(f"{self.base}/templates/{t['id']}", headers=self.h()).json()
        self.assertEqual(base64.b64decode(got["image"]), WEBP + b"\0")

    def test_an_image_that_isnt_a_picture_leaves_npc_makers_alone(self):
        t = self.make(image=base64.b64encode(PNG).decode())
        npc_id = next(iter(self.stub.npcs))
        self.c.put(f"{self.base}/templates/{t['id']}", json={**t, "image": base64.b64encode(b"junk").decode()},
                   headers=self.h())
        self.assertIn(npc_id, self.stub.portraits)

    def test_npc_maker_down_is_asked_once_per_ttl_not_per_read(self):
        t = self.make()
        self.stub.fail = lambda request: (_ for _ in ()).throw(httpx.ConnectError("down"))
        self.later()
        n = len(self.stub.requests)
        for _ in range(6):
            self.assertEqual(self.c.get(f"{self.base}/templates/{t['id']}", headers=self.h()).status_code, 200)
        self.assertEqual(len(self.stub.requests) - n, 1)

    def test_odd_answers_read_the_mirror_and_delete_nothing(self):
        t = self.make()
        cases = [httpx.Response(404, json={"detail": "no such project"}), httpx.Response(422, json={}),
                 httpx.Response(200, content=b"not json"), httpx.Response(200, json={"items": []}),
                 httpx.Response(200, json=[{"id": next(iter(self.stub.npcs)), "revision": 9, "card": None}])]
        for answer in cases:
            with self.subTest(answer=answer.content[:30]):
                self.stub.fail = lambda request, a=answer: a if request.method == "GET" else None
                self.later()
                r = self.c.get(f"{self.base}/templates/{t['id']}", headers=self.h())
                self.assertEqual((r.status_code, r.json()["name"]), (200, "Wren Hale"))
                self.assertIsNotNone(self.tenant.catalog.templates.links.get(t["id"]))

    def test_an_npc_made_in_npc_maker_is_in_this_project(self):
        stub = NpcMakerStub(tokens={OWNER: FULL}, project="mythwarden")
        stub.add({"name": "Mara Vell"})
        t = open_tenant(self.root, "mythwarden")
        t.catalog.templates.sources.save(TemplateSource(source="npc_maker"))
        with mock.patch.object(npc_templates, "make_client",
                               lambda p, tok: NpcMaker(p, tok, url="http://npc", transport=stub.transport())):
            (item,) = self.c.get("/api/v1/projects/mythwarden/templates", headers=self.h()).json()["items"]
        self.assertEqual(item["project_id"], "mythwarden")
