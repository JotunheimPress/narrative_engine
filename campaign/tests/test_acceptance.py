"""Port phase 6 (CAMPAIGN_PORT_PLAN.md): the RPG brief's acceptance criteria, end to end on the
example world (examples/worlds/lantern_harbor), through the HTTP API, with a scripted stand-in
for the model. Ported from Whimsy's tests/test_rpg_acceptance.py. The same world against a live
KoboldCPP is eval/campaign/run.py.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from campaign import api
from campaign import narrator as cp
from campaign.files import open_tenant
from campaign.jobs import MemoryJobs
from campaign.tests import minted
from campaign.tests.test_api import ApiBase, events

PACK = Path(__file__).resolve().parents[2] / "examples" / "worlds" / "lantern_harbor"


def pack_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in PACK.rglob("*"):
            if p.is_file():
                z.write(p, "lantern_harbor/" + str(p.relative_to(PACK)))
    return buf.getvalue()


class Acceptance(ApiBase):
    def turn(self, cid, text):
        r = self.post(f"/campaigns/{cid}/turn", {"input": text}, 200)
        return events(r.text)[-1][1]

    def test_the_example_world_plays_end_to_end(self):
        report = self.c.post(f"{self.base}/imports/seed-pack", content=pack_zip(),
                             headers={"content-type": "application/zip"}).json()
        self.assertEqual((report["warnings"], report["skipped"]), ([], []))
        templates = {t["seed_id"]: t for t in self.c.get(f"{self.base}/templates").json()["items"]}
        mara, tom, jory = templates["mara"]["id"], templates["old_tom"]["id"], templates["jory"]["id"]
        wren = self.c.get(f"{self.base}/players").json()["items"][0]
        scenario = self.c.get(f"{self.base}/scenarios").json()["items"][0]
        self.assertEqual(scenario["player_id"], wren["id"])

        # Pick the player character and start a campaign in the world.
        start = {"world_id": report["world_id"], "player_id": wren["id"], "scenario_id": scenario["id"]}
        view = self.post("/campaigns", start, 201).json()
        cid = view["campaign"]["id"]
        self.assertTrue([e for e in view["events"] if e["text"]][0]["text"].startswith("The ferry bumps the pier."))
        self.assertEqual({m["display_name"]: m["tier"] for m in view["state"]["cast"].values()}, {
            "Wren Hale": "core", "Mara Vell": "side", "Old Tom": "side", "Jory Pike": "side"})

        # Turn 1: Tom and Jory speak, a harbourmaster nobody wrote appears, and the model tries
        # to write Wren and to leak Mara's debt to Tom.
        self.model.tokens = ['[Old Tom] "Fare\'s paid. Mind the fog."\n\n'
                             '[Jory Pike] "You\'re new! Are you staying? Mara says—"\n\n'
                             '[Harbourmaster] "Ferry\'s done for the night."\n\n'
                             '[Wren Hale] "I\'ll stay," Wren says.']
        self.model.extract = json.dumps({"arrived": ["Jory Pike"], "told": [{"who": "Old Tom", "fact": "lantern_debt"}],
                                         "feelings": [{"from": "Jory Pike", "to": "Wren Hale", "note": "Excited by the newcomer"}]})
        done = self.turn(cid, "I ask Jory about the lanterns on the sea wall.")
        # The AI never writes Wren's words or decisions.
        self.assertTrue(all(s["member_id"] != "player" for s in done["segments"]))
        self.assertTrue(done["tidied"])
        # Separate voices: each tagged line is its own member.
        by = {s["speaker"]: s["member_id"] for s in done["segments"]}
        self.assertEqual((by["Old Tom"], by["Jory Pike"]), (tom, jory))
        # A new NPC needs no engine code: the harbourmaster is an ephemeral of the scene.
        harbour = next(m for m in done["cast"].values() if m["display_name"] == "Harbourmaster")
        self.assertEqual(harbour["tier"], "ephemeral")
        # Nobody in the scene knew the debt: it isn't passed to Tom.
        st = open_tenant(self.root, "local").campaigns.load_state(cid)
        self.assertFalse(any(k.fact_id == "lantern_debt" for k in st.knowledge))
        self.assertEqual(st.edge(jory, wren["id"]).note, "Excited by the newcomer")

        # Separate knowledge in the next prompt: the debt is Mara's alone and hidden, the sea
        # wall is common knowledge, Wren's secret reaches the narrator as a hint.
        prev = self.post(f"/campaigns/{cid}/preview", {"input": "I ask Mara Vell about the debt and the sea wall."}, 200).json()
        notes = {x["id"]: x["note"] for x in prev["lore"]}
        self.assertTrue(notes["lantern_debt"].startswith("Known to: Mara Vell. Wren Hale does not know it. Hidden truth"))
        self.assertEqual(notes["sea_wall"], "Common knowledge.")
        system = cp.system_text(prev["messages"])
        self.assertIn("Speaks: Short sentences. Answers questions with questions.", system)      # Mara, named
        self.assertIn("Speaks: Gruff, few words, sailor's slang.", system)                       # Tom, present
        self.assertIn("Hidden truths about Wren Hale", system)
        self.assertIn("drowned in this bay", system)

        # Retrieving a secret doesn't reveal it to the player.
        player = self.c.get(f"{self.base}/campaigns/{cid}").json()
        self.assertNotIn("lantern_debt", player["state"]["discovered_secret_ids"])
        self.assertNotIn("undiscovered_secret_ids", player["state"])
        self.assertFalse(any(k["fact_id"] == "lantern_debt" for k in player["state"]["knowledge"]))

        # Turn 2: Mara shows Wren the dark lantern; the player finds out the undiscovered fact.
        self.model.tokens = ['[Mara Vell] "That one\'s the forty-first lantern. Never lit." She looks away.']
        self.model.extract = json.dumps({"arrived": ["Mara Vell"], "found_out": ["forty_first"],
                                         "feelings": [{"from": "Mara Vell", "to": "Wren Hale",
                                                       "note": "Wary, but she showed her"}]})
        done = self.turn(cid, "I point at the dark lantern at the end of the wall.")
        self.assertIn("Wren Hale found out: The forty-first lantern", done["changes"])

        # Relationships and discoveries persist after a restart: a new app, reading disk only.
        async def tokens() -> int:
            return 8192
        app = FastAPI()
        app.include_router(api.build_router(api.CampaignDeps(
            tenant=lambda project_id: open_tenant(self.root, project_id), model=lambda: self.model,
            context_tokens=tokens, jobs=MemoryJobs(), **minted.app_kw())))
        api.install(app)
        with TestClient(app) as fresh:
            if minted.on():
                fresh.auth = minted.ProjectToken()
            again = fresh.get(f"{self.base}/campaigns/{cid}").json()
        self.assertIn("forty_first", again["state"]["discovered_secret_ids"])
        edges = {(e["source"], e["target"]): e for e in again["state"]["edges"]}
        self.assertEqual(edges[(mara, wren["id"])]["note"], "Wary, but she showed her")

        # A second campaign with the same player character shares no state with the first.
        other = self.post("/campaigns", start, 201).json()
        cid2 = other["campaign"]["id"]
        self.assertEqual(other["state"]["discovered_secret_ids"], [])
        self.assertFalse(any(m["tier"] == "ephemeral" for m in other["state"]["cast"].values()))
        seeded = {(e["source"], e["target"]): e for e in other["state"]["edges"]}[(mara, wren["id"])]
        self.assertEqual((seeded["note"], seeded["has_met"]), ("stranger; Wary", False))   # the seed, not campaign 1

        # Wren's identity is the same everywhere: the player character, never a campaign copy.
        p2 = self.post(f"/campaigns/{cid2}/preview", {"input": "I wait."}, 200).json()
        self.assertIn("About Wren Hale (pronouns: she/her)", p2["messages"][0]["content"])

        # And the campaign travels: its cast file comes back as a new campaign elsewhere.
        cast = self.c.get(f"{self.base}/campaigns/{cid}/export?secrets=true").json()
        moved = self.c.post("/api/v1/projects/elsewhere/imports/whimsy-cast", json=cast).json()
        there = self.c.get(f"/api/v1/projects/elsewhere/campaigns/{moved['campaign_id']}").json()
        self.assertIn("forty_first", there["state"]["discovered_secret_ids"])
        self.assertEqual({m["display_name"] for m in there["state"]["cast"].values()},
                         {"Wren Hale", "Mara Vell", "Old Tom", "Jory Pike", "Harbourmaster"})
