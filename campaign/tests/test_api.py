"""Port phase 5a (CAMPAIGN_PORT_PLAN.md): the /api/v1 campaign routes, on a scratch file
store and a stub model. Also checks the committed OpenAPI spec against the code.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from campaign import api
from campaign.files import open_tenant
from campaign.jobs import MemoryJobs, YieldingModel
from campaign.tests.test_narrator import StubModel

ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "openapi" / "v1.json"


def events(body: str) -> list:
    """SSE text -> [(event, data)], comments left out."""
    out = []
    for block in body.split("\n\n"):
        lines = [l for l in block.splitlines() if l and not l.startswith(":")]
        if lines:
            ev = next(l[7:] for l in lines if l.startswith("event: "))
            data = json.loads(next(l[6:] for l in lines if l.startswith("data: ")))
            out.append((ev, data))
    return out


class ApiBase(unittest.TestCase):
    """An app with the campaign router on a scratch store and a stub model. No tests of its own."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.model = StubModel()
        self.before = []
        self.jobs = MemoryJobs(abort_delays=())

        async def tokens() -> int:
            return 8192

        async def before() -> None:
            self.before.append(1)
        app = FastAPI()
        from campaign.tests import minted
        checked = minted.on()                  # NE_REQUIRE_CALLER=1: the suite again, with an owner's token (S-9)
        app.include_router(api.build_router(api.CampaignDeps(
            tenant=lambda project_id: open_tenant(self.root, project_id), model=lambda: self.model,
            context_tokens=tokens, jobs=self.jobs, before_turn=before,
            verify=minted.verifier if checked else None, require_caller=checked)))
        api.install(app)
        self.c = TestClient(app)
        if checked:
            self.c.auth = minted.ProjectToken()
        self.base = "/api/v1/projects/local"

    def tearDown(self):
        self.c.close()
        self._tmp.cleanup()

    def post(self, path, body, status=None):
        r = self.c.post(self.base + path, json=body)
        if status is not None:
            self.assertEqual(r.status_code, status, r.text)
        return r

    def world(self):
        mara = self.post("/templates", {"name": "Mara Vell", "description": "The lamplighter.", "secret_ids": ["debt"]}, 201).json()
        tom = self.post("/templates", {"name": "Old Tom", "description": "The ferryman."}, 201).json()
        world = self.post("/worlds", {"name": "Lantern Harbor", "cast": [mara["id"], tom["id"]],
                                      "lore": [{"id": "debt", "name": "The debt", "keys": ["debt"],
                                                "content": "Mara owes the sea.", "visibility": "narrator"},
                                               {"id": "pier", "name": "The pier", "keys": ["pier"],
                                                "content": "Old and creaking."}]}, 201).json()
        player = self.post("/players", {"name": "Wren"}, 201).json()
        sc = self.post("/scenarios", {"name": "Arrival", "world_id": world["id"], "start_location": "The pier",
                                      "cast": [mara["id"]],
                                      "opening": [{"kind": "narrator", "text": "The ferry docks."}]}, 201).json()
        return mara, tom, world, player, sc

    def start(self):
        mara, tom, world, player, sc = self.world()
        camp = self.post("/campaigns", {"world_id": world["id"], "player_id": player["id"], "scenario_id": sc["id"]}, 201).json()
        return camp["campaign"]["id"], mara, tom, world, player, sc


class Api(ApiBase):
    # --- the catalog -----------------------------------------------------------
    def test_the_catalog_creates_reads_replaces_and_deletes(self):
        t = self.post("/templates", {"id": "mine", "name": "Mara", "project_id": "elsewhere"}, 201).json()
        self.assertNotEqual(t["id"], "mine")                            # the server picks ids
        self.assertEqual(t["project_id"], "local")                      # and the path picks the project
        got = self.c.get(f"{self.base}/templates/{t['id']}").json()
        self.assertEqual(got["name"], "Mara")
        put = self.c.put(f"{self.base}/templates/{t['id']}", json={**got, "name": "Mara Vell", "id": "x"}).json()
        self.assertEqual((put["id"], put["name"], put["created_at"]), (t["id"], "Mara Vell", t["created_at"]))
        self.assertEqual(self.c.delete(f"{self.base}/templates/{t['id']}").json(), {"ok": True})
        r = self.c.get(f"{self.base}/templates/{t['id']}")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.headers["content-type"], "application/problem+json")
        self.assertEqual(r.json()["type"], "urn:narrative-engine:problem:not-found")

    def test_projects_are_separate(self):
        self.post("/players", {"name": "Wren"}, 201)
        self.assertEqual(self.c.get("/api/v1/projects/other/players").json()["items"], [])
        self.assertEqual(len(self.c.get(f"{self.base}/players").json()["items"]), 1)

    def test_lists_are_cursor_paged(self):
        ids = sorted(self.post("/players", {"name": f"P{i}"}, 201).json()["id"] for i in range(5))
        first = self.c.get(f"{self.base}/players?limit=2").json()
        self.assertEqual([x["id"] for x in first["items"]], ids[:2])
        second = self.c.get(f"{self.base}/players?limit=2&cursor={first['next_cursor']}").json()
        self.assertEqual([x["id"] for x in second["items"]], ids[2:4])
        last = self.c.get(f"{self.base}/players?limit=2&cursor={second['next_cursor']}").json()
        self.assertEqual(([x["id"] for x in last["items"]], last["next_cursor"]), (ids[4:], None))
        self.assertEqual(self.c.get(f"{self.base}/players?limit=0").status_code, 422)

    def test_a_bad_body_is_a_problem(self):
        r = self.post("/scenarios", {"opening": [{"kind": "shout", "text": "x"}]}, 422)
        self.assertEqual(r.headers["content-type"], "application/problem+json")
        body = r.json()
        self.assertEqual(body["type"], "urn:narrative-engine:problem:invalid-request")
        self.assertTrue(body["errors"])

    def test_deletes_leave_nothing_pointing_at_what_is_gone(self):
        mara, tom, world, player, sc = self.world()
        self.c.delete(f"{self.base}/templates/{tom['id']}")
        self.assertEqual(self.c.get(f"{self.base}/worlds/{world['id']}").json()["cast"], [mara["id"]])
        r = self.c.delete(f"{self.base}/worlds/{world['id']}")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Arrival", r.json()["detail"])                    # its scenario: delete it first
        self.c.delete(f"{self.base}/scenarios/{sc['id']}")
        self.assertEqual(self.c.delete(f"{self.base}/worlds/{world['id']}").json(), {"ok": True})

    # --- campaigns -------------------------------------------------------------
    def test_a_campaign_starts_and_is_shown_as_the_player_sees_it(self):
        cid, mara, *_ = self.start()
        view = self.c.get(f"{self.base}/campaigns/{cid}").json()
        self.assertEqual(view["campaign"]["state_revision"], 1)
        self.assertEqual([(e["type"], e["text"]) for e in view["events"]], [("campaign_created", ""), ("narration", "The ferry docks.")])
        self.assertNotIn("undiscovered_secret_ids", view["state"])
        self.assertEqual([x["id"] for x in self.c.get(f"{self.base}/campaigns").json()["items"]], [cid])
        r = self.post("/campaigns", {"world_id": "nope", "player_id": "nope"}, 404)
        self.assertEqual(r.json()["detail"], "world not found")

    def test_a_turn_streams_and_commits(self):
        cid, mara, tom, *_ = self.start()
        self.model.tokens = ["The fog thickens.\n\n", '[Mara Vell] "Late again."']
        r = self.post(f"/campaigns/{cid}/turn", {"input": "I wave.\n((make it foggy))"}, 200)
        self.assertTrue(r.headers["content-type"].startswith("text/event-stream"))
        evs = events(r.text)
        self.assertEqual([e for e, _ in evs], ["text", "text", "done"])
        self.assertEqual("".join(d["delta"] for e, d in evs if e == "text"), "".join(self.model.tokens))
        done = evs[-1][1]
        self.assertEqual((done["revision"], done["note"]), (2, "make it foggy"))
        self.assertEqual([s["member_id"] for s in done["segments"]], ["", mara["id"]])
        self.assertEqual(self.before, [1])                                # the app's other jobs stepped aside
        self.assertIn("make it foggy", self.model.prompts[0][0][-1]["content"])

    def test_a_copied_take_is_announced_then_written_again(self):
        cid, *_ = self.start()
        copy = "The ferry docks. Fog rolls off the water and the lanterns along the wall glow a pale steady green."
        self.model.tokens = [copy]
        self.post(f"/campaigns/{cid}/turn", {"input": "I wait."}, 200)
        self.model.takes = [[copy], ["Gulls cry."]]
        evs = events(self.post(f"/campaigns/{cid}/turn", {"input": "I wave."}, 200).text)
        self.assertEqual([e for e, _ in evs], ["text", "retry", "text", "done"])
        self.assertTrue(evs[1][1]["copied"].startswith("the ferry docks"))
        self.assertEqual(evs[-1][1]["text"], "Gulls cry.")

    def test_a_turn_is_refused_before_it_streams(self):
        cid, *_ = self.start()
        r = self.post(f"/campaigns/{cid}/turn", {"input": "   "}, 400)
        self.assertEqual(r.json()["type"], "urn:narrative-engine:problem:refused")
        self.assertEqual(self.post("/campaigns/nope/turn", {"input": "hi"}).status_code, 404)
        self.model.fail = RuntimeError("backend down")
        evs = events(self.post(f"/campaigns/{cid}/turn", {"input": "I wait."}, 200).text)
        self.assertEqual(evs, [("error", {"error": "backend down"})])
        self.assertEqual(self.before, [1])

    def test_preview_cast_scene_and_export(self):
        cid, mara, tom, *_ = self.start()
        prev = self.post(f"/campaigns/{cid}/preview", {"input": "the pier"}, 200).json()
        self.assertEqual(prev["layers"][0]["name"], "rules")
        self.assertIn("pier", [x["id"] for x in prev["lore"]])
        r = self.post(f"/campaigns/{cid}/cast/{tom['id']}", {"action": "demote", "tier": "associate"}, 200).json()
        self.assertEqual((r["member"]["tier"], r["revision"]), ("associate", 2))
        r = self.post(f"/campaigns/{cid}/cast/{tom['id']}", {"action": "archive", "revision": 1}, 409)
        self.assertEqual(r.json()["type"], "urn:narrative-engine:problem:revision-clash")
        self.post(f"/campaigns/{cid}/cast/{tom['id']}", {"action": "fly"}, 400)
        moved = self.post(f"/campaigns/{cid}/scene", {"location": "The vault", "present": [mara["id"]]}, 200).json()
        self.assertEqual(moved["scene"], 2)
        out = self.c.get(f"{self.base}/campaigns/{cid}/export").json()
        self.assertEqual((out["spec"], out["spec_version"], out["secrets_included"]), ("whimsy_cast", 1, False))
        self.assertEqual({f["id"] for f in out["facts"]}, {"pier"})               # the debt is the narrator's
        self.assertEqual({m["display_name"] for m in out["members"]}, {"Wren", "Mara Vell", "Old Tom"})
        self.assertEqual(next(m for m in out["members"] if m["id"] == mara["id"])["card"],
                         {"id": mara["id"], "name": "Mara Vell"})
        secret = self.c.get(f"{self.base}/campaigns/{cid}/export?secrets=true").json()
        debt = next(f for f in secret["facts"] if f["id"] == "debt")
        self.assertEqual(debt["known_by"], [mara["id"]])

    def test_a_rollback_stops_the_campaigns_running_fold(self):
        cid, *_ = self.start()
        self.model.tokens = ["Gulls cry."]
        self.post(f"/campaigns/{cid}/turn", {"input": "I wait."}, 200)
        k = YieldingModel(self.model, "campaign-mem-x")
        self.jobs.running[f"local:{cid}"], self.jobs.yields[f"local:{cid}"] = k, 2   # past what a turn stops
        other = YieldingModel(self.model, "campaign-mem-y")
        self.jobs.running["local:another"] = other
        self.post(f"/campaigns/{cid}/rollback", {"revision": 1}, 200)
        self.assertTrue(k.cancelled)
        self.assertFalse(other.cancelled)                                    # another campaign's fold goes on

    def test_saves_rollback_and_branch(self):
        cid, mara, tom, *_ = self.start()
        kept = self.post(f"/campaigns/{cid}/checkpoints", {"label": "Before the vault"}, 201).json()["revision"]
        self.post(f"/campaigns/{cid}/cast/{tom['id']}", {"action": "notes", "text": "Owes Wren."}, 200)
        saves = self.c.get(f"{self.base}/campaigns/{cid}/checkpoints").json()["items"]
        self.assertIn("Before the vault", [s["label"] for s in saves])
        back = self.post(f"/campaigns/{cid}/rollback", {"revision": kept}, 200).json()
        self.assertEqual(back["revision"], 3)
        self.assertEqual(back["state"]["cast"][tom["id"]]["notes"], "")
        self.post(f"/campaigns/{cid}/rollback", {"revision": 99}, 400)
        self.post(f"/campaigns/{cid}/rollback", {"revision": 1, "expected_revision": 1}, 409)
        new = self.post(f"/campaigns/{cid}/branch", {"revision": 1, "name": "What if"}, 201).json()
        self.assertEqual(new["campaign"]["name"], "What if")
        self.assertNotEqual(new["campaign"]["id"], cid)
        self.assertEqual(self.c.delete(f"{self.base}/campaigns/{new['campaign']['id']}").json(), {"ok": True})
        self.assertEqual(self.c.delete(f"{self.base}/campaigns/{new['campaign']['id']}").status_code, 404)


    def test_a_branch_reads_its_own_scenario_and_player_character(self):
        cid, mara, tom, world, player, sc = self.start()
        sc2 = self.post("/scenarios", {**{k: sc[k] for k in ("name", "world_id", "start_location", "cast")},
                                       "description": "COPYPREMISE"}, 201).json()
        pc2 = self.post("/players", {"name": "Wren", "description": "COPYPERSONA"}, 201).json()
        new = self.post(f"/campaigns/{cid}/branch", {"revision": 1, "scenario_id": sc2["id"],
                                                     "player_id": pc2["id"]}, 201).json()
        nid = new["campaign"]["id"]
        self.assertEqual((new["campaign"]["scenario_id"], new["campaign"]["player_id"]), (sc2["id"], pc2["id"]))
        system = self.post(f"/campaigns/{nid}/preview", {"input": "I wave."}, 200).json()["messages"][0]["content"]
        self.assertIn("COPYPREMISE", system)
        self.assertIn("COPYPERSONA", system)
        orig = self.post(f"/campaigns/{cid}/preview", {"input": "I wave."}, 200).json()["messages"][0]["content"]
        self.assertNotIn("COPYPREMISE", orig)
        self.assertNotIn("COPYPERSONA", orig)
        plain = self.post(f"/campaigns/{cid}/branch", {"revision": 1}, 201).json()["campaign"]
        self.assertEqual((plain["scenario_id"], plain["player_id"]), (sc["id"], player["id"]))
        self.post(f"/campaigns/{cid}/branch", {"revision": 1, "scenario_id": "nope"}, 404)
        self.post(f"/campaigns/{cid}/branch", {"revision": 1, "player_id": "nope"}, 404)
        other = self.post("/worlds", {"name": "Elsewhere"}, 201).json()
        far = self.post("/scenarios", {"name": "Far", "world_id": other["id"]}, 201).json()
        r = self.post(f"/campaigns/{cid}/branch", {"revision": 1, "scenario_id": far["id"]}, 400)
        self.assertEqual(r.json()["detail"], "that scenario is for another world")
        self.assertEqual(len(self.c.get(f"{self.base}/campaigns").json()["items"]), 3)

class Stream(unittest.TestCase):
    def test_a_quiet_stream_sends_keepalives_and_ends_on_done(self):
        async def slow():
            await asyncio.sleep(0.05)
            yield {"token": "Fog."}
            yield {"done": True, "text": "Fog."}

        async def collect():
            return [x async for x in api.turn_stream(slow(), keepalive=0.01)]
        out = asyncio.run(collect())
        self.assertTrue(out[0].startswith(": keep-alive"))
        self.assertEqual(events("".join(out)), [("text", {"delta": "Fog."}), ("done", {"done": True, "text": "Fog."})])


class Spec(unittest.TestCase):
    def test_the_committed_spec_matches_the_code(self):
        want = json.loads(json.dumps(api.spec_app().openapi(), sort_keys=True))
        self.assertTrue(SPEC.exists(), "openapi/v1.json is missing: python -m campaign.api > openapi/v1.json")
        self.assertEqual(json.loads(SPEC.read_text()), want,
                         "openapi/v1.json drifted from the code: python -m campaign.api > openapi/v1.json")

    def test_every_route_is_under_api_v1_with_its_project(self):
        paths = api.spec_app().openapi()["paths"]
        self.assertEqual(len(paths), 84)                  # 41, 17 for chats (WHIMSY_CHAT_PLAN.md), health, write (WHIMSY_FRONTEND_PLAN.md), pack, packs, an import (ADVENTURE_PACKS_PLAN.md), the templates' source, move and npc (NPC_MAKER_TEMPLATES_PLAN.md), a campaign's scenario (CAMPAIGN_SCENARIO_PLAN.md), its player view (PLAYER_VIEW_PLAN.md), its players and one of them, its members and one of them (SEVERAL_PLAYERS_PLAN.md), what its storyteller has revealed (STORY_CIRCLE_PLAN.md), its timeline, one event and a move (WORLD_ERAS_PLAN.md), a world and a template as hub items, the hubs' items, one of them, adding, the updates and updating (jp-parent spec-content-hub.md), the moves offered to the GM (GM_MOVES_PLAN.md)
        app_wide = {"/api/v1/health"}                     # WHIMSY_FRONTEND_PLAN.md S-1
        self.assertTrue(all(p.startswith("/api/v1/projects/{project_id}/") for p in set(paths) - app_wide))
        self.assertTrue(app_wide <= set(paths))


class Health(unittest.TestCase):
    """GET /api/v1/health (WHIMSY_FRONTEND_PLAN.md S-1, D-3), on a fake of what the app reports."""

    def setUp(self):
        self.calls = 0
        self.found = {"store": {"up": True}, "model": {"online": True, "model": "koboldcpp/Some-Model", "context": 16384,
                                                       "engine": "koboldcpp", "where": "local", "leaves_machine": False}}

        async def health() -> dict:
            self.calls += 1
            return self.found

        async def tokens() -> int:
            return 8192
        deps = api.CampaignDeps(tenant=lambda p: None, model=lambda: None, context_tokens=tokens, health=health)
        app = FastAPI()
        app.include_router(api.health_router(deps))
        self.c = TestClient(app)

    def tearDown(self):
        self.c.close()

    def get(self, status):
        r = self.c.get("/api/v1/health")
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def test_all_up(self):
        self.assertEqual(self.get(200), {"ok": True, "store": {"up": True},
                                         "model": {"online": True, "model": "koboldcpp/Some-Model", "context": 16384,
                                                   "engine": "koboldcpp", "where": "local", "leaves_machine": False}})

    def test_text_that_leaves_the_machine_is_reported(self):
        self.found = {"store": {"up": True}, "model": {"online": True, "model": "m", "context": 8192,
                                                       "engine": "openrouter", "where": "openrouter",
                                                       "leaves_machine": True}}
        self.assertTrue(self.get(200)["model"]["leaves_machine"])

    def test_an_older_report_gets_the_new_fields(self):
        self.found = {"store": {"up": True}, "model": {"online": True, "model": "m", "context": 8192}}
        model = self.get(200)["model"]
        self.assertEqual((model["engine"], model["where"], model["leaves_machine"]), ("", "", False))

    def test_the_model_down_still_serves_reads(self):
        self.found = {"store": {"up": True}, "model": {"online": False, "model": "", "context": None}}
        body = self.get(200)
        self.assertFalse(body["ok"])
        self.assertTrue(body["store"]["up"])
        self.assertFalse(body["model"]["online"])

    def test_the_store_down_is_a_503(self):
        self.found = {"store": {"up": False}, "model": {"online": True, "model": "m", "context": 8192}}
        body = self.get(503)
        self.assertFalse(body["ok"])
        self.assertFalse(body["store"]["up"])

    def test_answers_are_kept_for_five_seconds(self):
        self.get(200)
        self.found = {"store": {"up": False}, "model": {"online": False, "model": "", "context": None}}
        self.assertTrue(self.get(200)["ok"])               # the kept answer, no new probe
        self.assertEqual(self.calls, 1)
        real = api.time.monotonic
        api.time.monotonic = lambda: real() + api.HEALTH_CACHE_S
        try:
            self.assertFalse(self.get(503)["ok"])
        finally:
            api.time.monotonic = real
        self.assertEqual(self.calls, 2)

    def test_without_a_report_nothing_is_up(self):
        async def tokens() -> int:
            return 8192
        app = FastAPI()
        app.include_router(api.health_router(api.CampaignDeps(tenant=lambda p: None, model=lambda: None,
                                                              context_tokens=tokens)))
        with TestClient(app) as c:
            r = c.get("/api/v1/health")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["model"], {"online": False, "model": "", "context": None, "engine": "", "where": "",
                                             "leaves_machine": False})


if __name__ == "__main__":
    unittest.main()
