"""A project moves its characters to npc_maker (NPC_MAKER_TEMPLATES_PLAN.md S-5).

    .venv/bin/python -m unittest campaign.tests.test_npc_move
"""
from __future__ import annotations

import base64
import json
import unittest

import httpx

from campaign import npc_templates
from campaign.tests import minted
from campaign.tests.test_api import events
from campaign.tests.test_npc_templates import OWNER, PNG, TESTER_TOKEN, NpcBase


class MoveBase(NpcBase):
    def setUp(self):
        super().setUp()
        self.tenant.catalog.templates.sources.delete(npc_templates.SOURCE_ID)     # a project as every one is today

    def source(self):
        return self.c.get(f"{self.base}/templates/source", headers=self.h()).json()

    def move(self, dry_run=False, token=OWNER):
        return self.c.post(f"{self.base}/templates/move-to-npc-maker", params={"dry_run": dry_run},
                           headers=self.h(token))


class Move(MoveBase):
    def test_the_source_before_and_after(self):
        self.world()
        self.assertEqual(self.source(), {"source": "local", "moved": 0, "left": 2})
        self.assertEqual(self.move().status_code, 200)
        self.assertEqual(self.source(), {"source": "npc_maker", "moved": 2, "left": 0})

    def test_a_dry_run_changes_nothing(self):
        mara, tom, *_ = self.world()
        r = self.move(dry_run=True).json()
        self.assertEqual(sorted(m["name"] for m in r["moved"]), ["Mara Vell", "Old Tom"])
        self.assertEqual((r["failed"], r["switched"], r["source"]), ([], False, "local"))
        self.assertEqual(self.stub.npcs, {})
        self.assertEqual({q.method for q in self.stub.requests}, {"GET"})              # the token was checked
        self.assertEqual(self.tenant.catalog.templates.links.list(), [])

    def test_a_move_keeps_every_id_and_campaigns_play_on(self):
        cid, mara, tom, world, player, sc = self.start()
        r = self.move().json()
        self.assertEqual((r["failed"], r["switched"]), ([], True))
        self.assertEqual({m["template_id"] for m in r["moved"]}, {mara["id"], tom["id"]})
        by_name = {n["name"]: n for n in self.stub.npcs.values()}
        self.assertEqual(set(by_name), {"Mara Vell", "Old Tom"})
        self.assertEqual(by_name["Mara Vell"]["card"]["extensions"]["narrative_engine"]["template"]["secret_ids"],
                         ["debt"])
        items = self.c.get(f"{self.base}/templates", headers=self.h()).json()["items"]
        self.assertEqual({i["id"] for i in items}, {mara["id"], tom["id"]})           # ids kept, no duplicates
        self.assertEqual(len(self.stub.npcs), 2)
        # the campaign started before the move resolves its cast and plays a turn
        view = self.c.get(f"{self.base}/campaigns/{cid}", headers=self.h())
        self.assertEqual(view.status_code, 200, view.text)
        self.model.tokens = ['[Mara Vell] "Late again."']
        turn = self.c.post(f"{self.base}/campaigns/{cid}/turn", json={"input": "I wave."}, headers=self.h())
        done = events(turn.text)[-1][1]
        self.assertEqual([s["member_id"] for s in done["segments"]], [mara["id"]])
        self.assertIn("The lamplighter.", json.dumps(self.model.prompts[-1]))
        self.assertEqual(self.c.get(f"{self.base}/worlds/{world['id']}", headers=self.h()).json()["cast"],
                         [mara["id"], tom["id"]])

    def test_portraits_move_too(self):
        t = self.post("/templates", {"name": "Wren", "image": base64.b64encode(PNG).decode()}, 201).json()
        self.move()
        link = self.tenant.catalog.templates.links.get(t["id"])
        self.assertEqual(self.stub.portraits[link.npc_id][0], "image/png")

    def test_a_failure_partway_leaves_it_local_and_a_second_run_finishes(self):
        mara, tom, *_ = self.world()
        posts = {"n": 0}

        def flaky(request):
            if request.method == "POST" and request.url.path.endswith("/npcs"):
                posts["n"] += 1
                if posts["n"] == 2:
                    return httpx.Response(503, json={"detail": "busy"})
            return None
        self.stub.fail = flaky
        r = self.move().json()
        self.assertEqual((len(r["moved"]), len(r["failed"]), r["switched"], r["source"]), (1, 1, False, "local"))
        self.assertIn("busy", r["failed"][0]["reason"])
        self.assertEqual(self.source(), {"source": "local", "moved": 1, "left": 1})
        r = self.move().json()
        self.assertEqual((len(r["moved"]), r["failed"], r["switched"]), (1, [], True))
        self.assertEqual(len(self.stub.npcs), 2)
        self.assertEqual(self.move().json()["moved"], [])                              # nothing left: no copies

    @unittest.skipIf(minted.on(), "with the caller check on, narrative_engine refuses first (test_auth covers it)")
    def test_it_needs_an_owner_or_editor(self):
        self.world()
        self.assertEqual(self.move(token=None).status_code, 401)
        n = len(self.stub.requests)
        self.assertEqual(self.move(token=TESTER_TOKEN).status_code, 403)
        self.assertEqual(self.stub.requests[n:], [])                                   # refused before asking
        self.assertEqual((self.stub.npcs, self.source()["source"]), ({}, "local"))

    def test_npc_maker_down_moves_nothing(self):
        self.world()
        self.stub.fail = lambda request: httpx.Response(503, json={"detail": "down"})
        self.assertEqual(self.move().status_code, 503)
        self.assertEqual(self.source(), {"source": "local", "moved": 0, "left": 2})

    def test_refused_after_the_check_stops_the_move(self):
        self.world()
        self.stub.fail = lambda request: (httpx.Response(401, json={"detail": "expired"})
                                          if request.method == "POST" else None)
        self.assertEqual(self.move().status_code, 401)
        self.assertEqual(self.source()["source"], "local")


if __name__ == "__main__":
    unittest.main()


class TemplateNpc(MoveBase):
    """`GET …/templates/{id}/npc`: the NPC a template is, for a client that calls npc_maker itself (Whimsy's
    portrait jobs). A moved template's NPC has another id, so the template id alone doesn't find it."""
    def npc(self, template_id, token=OWNER):
        return self.c.get(f"{self.base}/templates/{template_id}/npc", headers=self.h(token))

    def test_a_local_project_has_none(self):
        mara, *_ = self.world()
        self.assertEqual(self.npc(mara["id"]).json(), {"template_id": mara["id"], "npc_id": None})

    def test_a_move_that_failed_partway_still_has_none(self):
        mara, tom, *_ = self.world()
        posts = {"n": 0}

        def flaky(request):
            if request.method == "POST" and request.url.path.endswith("/npcs"):
                posts["n"] += 1
                if posts["n"] == 2:
                    return httpx.Response(503, json={"detail": "busy"})
            return None
        self.stub.fail = flaky
        self.assertEqual(self.move().json()["source"], "local")
        self.assertEqual(len(self.tenant.catalog.templates.links.list()), 1)          # one linked, still local
        self.assertEqual({self.npc(t["id"]).json()["npc_id"] for t in (mara, tom)}, {None})

    def test_a_moved_template_names_its_npc(self):
        mara, tom, *_ = self.world()
        self.move()
        for t in (mara, tom):
            got = self.npc(t["id"]).json()
            self.assertNotEqual(got["npc_id"], t["id"])
            self.assertIn(got["npc_id"], self.stub.npcs)
            self.assertEqual(self.stub.npcs[got["npc_id"]]["name"], t["name"])

    def test_one_made_in_npc_maker_is_its_own(self):
        self.move()
        npc = self.stub.add({"name": "Wren", "description": "Made in npc_maker."})
        self.tenant.catalog.templates.refresh(force=True)
        self.assertEqual(self.npc(npc["id"]).json(), {"template_id": npc["id"], "npc_id": npc["id"]})

    def test_a_template_saved_after_the_move_names_its_npc(self):
        self.move()
        t = self.c.post(f"{self.base}/templates", json={"name": "Brin"}, headers=self.h()).json()
        got = self.npc(t["id"]).json()["npc_id"]
        self.assertEqual(self.stub.npcs[got]["name"], "Brin")

    def test_an_unknown_template_is_404(self):
        self.move()
        self.assertEqual(self.npc("no-such-template").status_code, 404)

    def test_a_tester_can_read_it(self):
        mara, *_ = self.world()
        self.move()
        self.assertEqual(self.npc(mara["id"], token=TESTER_TOKEN).status_code, 200)
