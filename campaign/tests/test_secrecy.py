"""No route a player can reach returns what only the GM may see (#26, #35; PLAYER_VIEW_PLAN.md S-3, S-4).

A fixture campaign carries a marker, `SECRET-<place>-7f3a`, in every GM-only place. Each player route is called
as the player, its whole answer read (streams to the end), and no marker may be in it. A self-test first finds
every marker in what the GM can read, so each one is planted where the test thinks it is.

    .venv/bin/python -m unittest campaign.tests.test_secrecy -v
"""
from __future__ import annotations

import json
import re

from campaign import access, api
from campaign.files import open_tenant
from campaign.models import (CatchUp, CharacterKnowledge, Event, MemberNote, PromotionSuggestion, RelationshipEdge,
                             SceneRecord, SummaryVersion)
from campaign.tests.test_api import ApiBase

MARK = re.compile(r"SECRET-[a-z]+-7f3a")
PLACES = ("tplsecret", "tpllore", "narrator", "undiscovered", "notes", "profile", "memory", "person", "absent",
          "setup", "edge", "knowledge", "summary", "history", "scene", "catchup", "flag", "suggestion", "proposal",
          "direction", "button", "draft", "mine")
SAFE = "The fog thickens over the harbour.\n\n[Mara Vell] \"Lantern's out again.\""


def m(place: str) -> str:
    return f"SECRET-{place}-7f3a"


class Fixture(ApiBase):
    """The campaign with every marker in place, and an open draft."""

    def setUp(self):
        super().setUp()
        self.model.tokens = [SAFE]
        mara = self.post("/templates", {
            "name": "Mara Vell", "description": "The lamplighter.", "secret_ids": ["debt"],
            "lore": [{"id": "own", "name": "Her own", "keys": ["lantern"], "content": m("tpllore"),
                      "visibility": "narrator"}]}, 201).json()
        tom = self.post("/templates", {"name": f"Old Tom {m('absent')}", "description": "The ferryman."}, 201).json()
        world = self.post("/worlds", {"name": "Lantern Harbor", "cast": [mara["id"], tom["id"]], "lore": [
            {"id": "debt", "name": "The debt", "keys": ["debt"], "content": m("tplsecret"), "visibility": "restricted"},
            {"id": "deep", "name": "The deep", "keys": ["deep"], "content": m("narrator"), "visibility": "narrator"},
            {"id": "vault", "name": "The vault", "keys": ["vault"], "content": m("undiscovered"),
             "visibility": "undiscovered"},
            {"id": "pier", "name": "The pier", "keys": ["pier"], "content": "Old and creaking."}]}, 201).json()
        player = self.post("/players", {"name": "Wren", "secrets": [{"id": "s", "text": m("mine")}],
                                        "control": {"actions": True, "words": True, "thoughts": True}}, 201).json()
        sc = self.post("/scenarios", {
            "name": "Arrival", "world_id": world["id"], "start_location": "The pier", "cast": [mara["id"]],
            "members": [mara["id"], tom["id"]],
            "people": [{"name": "Ada Pike", "relation": "the ferryman's wife", "about": m("person")}],
            "opening": [{"kind": "narrator", "text": "The ferry docks."}, {"kind": "note_ai", "text": m("setup")}],
            "scene_beats": [{"label": "The wreck", "direction": m("button")}]}, 201).json()
        self.cid = self.post("/campaigns", {"world_id": world["id"], "player_id": player["id"],
                                            "scenario_id": sc["id"]}, 201).json()["campaign"]["id"]
        self.mara = mara["id"]
        # A GM's turn: a direction, and an extraction proposal the turn's words don't support (logged, not kept).
        self.model.extract = json.dumps({"location": m("proposal")})
        self.post(f"/campaigns/{self.cid}/turn", {"input": "I wait on the pier.", "direction": m("direction")}, 200)
        self.model.extract = "{}"
        self.plant()
        self.model.tokens = [f"Gulls cry over the water. A bell rings out {m('draft')} twice."]
        self.post(f"/campaigns/{self.cid}/turn", {"input": "I wave.", "draft": True}, 200)
        self.model.tokens = [SAFE]

    def store(self):
        return open_tenant(self.root, "local").campaigns

    def plant(self):
        st = self.store().load_state(self.cid)
        mem = st.cast[self.mara]
        st.cast[self.mara] = mem.model_copy(update={"notes": m("notes"), "profile": m("profile")})
        st.memories[self.mara] = [MemberNote(text=m("memory"))]
        st.edges.append(RelationshipEdge(source=self.mara, target="x", note=m("edge")))
        st.knowledge.append(CharacterKnowledge(character_id=self.mara, fact_id=m("knowledge")))
        st.session_summary = m("summary")
        st.summary_history = [SummaryVersion(summary=m("history"))]
        st.scene_records = [SceneRecord(scene=0, text=m("scene"))]
        st.catch_up = {self.mara: CatchUp(text=m("catchup"))}
        st.flags = {m("flag"): True}
        st.suggestions = [PromotionSuggestion(member_id=self.mara, to_tier="core", why=m("suggestion"))]
        self.store().commit(self.cid, [Event(type="memory_folded", source="model")], st, st.state_revision)

    # --- reading ------------------------------------------------------------------
    def call(self, op: str, path: str, body: dict | None = None) -> str:
        """A player route, called as campaign/access.PLAYER says a player's call must be."""
        args = access.PLAYER[op]["args"]
        if body is None:
            return self.get(path, **{k: str(v).lower() for k, v in args.items()})
        return self.send(path, {**body, **args})

    def get(self, path, **params):
        r = self.c.get(f"{self.base}/campaigns/{self.cid}{path}", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.text

    def send(self, path, body):
        r = self.c.post(f"{self.base}/campaigns/{self.cid}{path}", json=body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.text

    def gm_reads(self) -> str:
        """Everything the GM can read of the campaign, and what the model was shown."""
        drafts = json.loads(self.get("/drafts"))["items"]
        return "\n".join([
            self.get(""), self.get("/debug"), self.get("/export", secrets="true"), self.get("/scenario", secrets="true"),
            self.get("/drafts/" + drafts[0]["id"]) if drafts else "",
            self.c.get(f"{self.base}/templates").text, self.c.get(f"{self.base}/worlds").text,
            self.c.get(f"{self.base}/players").text,
            json.dumps([e.model_dump() for e in self.store().read_timeline(self.cid)]),
            json.dumps(self.model.prompts, default=str),
        ])

    def player_reads(self) -> dict:
        """Every player route (campaign/access.PLAYER), by operation id, with what each answered."""
        out = {
            "campaign_player_view": self.call("campaign_player_view", "/player-view"),
            "campaign_scenario": self.call("campaign_scenario", "/scenario"),
            "recap_campaign": self.call("recap_campaign", "/recap"),
            "assist_player": (self.call("assist_player", "/assist", {"kind": "suggest"})
                              + self.call("assist_player", "/assist", {"kind": "write"})),
            "write_for_me": self.call("write_for_me", "/write", {"input": ""}),
        }
        turns = [self.call("play_turn", "/turn", {"input": "I look at the lantern."}),
                 self.call("play_turn", "/turn", {"input": "I look at the sea.", "changes_after": True})]
        self.model.fail = RuntimeError(m("narrator"))
        turns.append(self.call("play_turn", "/turn", {"input": "I look at the pier."}))
        out["write_for_me"] += self.call("write_for_me", "/write", {"input": ""})       # #156
        self.model.fail = None
        # The narrator writes for someone the GM voices: the line is cut from the turn, and from the player's stream.
        self.post(f"/campaigns/{self.cid}/cast/{self.mara}", {"action": "hold"}, 200)
        self.model.tokens = [f"The bell rings.\n\n[Mara Vell] \"{m('held')} is what I'm hiding.\""]
        turns.append(self.call("play_turn", "/turn", {"input": "I ask Mara what she hides."}))
        self.model.tokens = [SAFE]
        out["play_turn"] = "\n".join(turns)
        return out


class Secrecy(Fixture):
    def test_every_marker_is_planted_where_the_gm_can_read_it(self):
        found = set(MARK.findall(self.gm_reads()))
        self.assertEqual({p for p in PLACES if m(p) not in found}, set())

    def test_a_held_members_line_is_written_and_cut(self):
        reads = self.player_reads()
        self.assertNotIn(m("held"), reads["play_turn"])
        self.model.tokens = [f"The bell rings.\n\n[Mara Vell] \"{m('held')} is what I'm hiding.\""]
        gm = self.send("/turn", {"input": "I ask Mara again."})
        self.assertIn(m("held"), gm)                                    # the raw text streams to the GM
        self.assertNotIn(m("held"), json.dumps([e.payload for e in self.store().read_timeline(self.cid)
                                                if e.type == "narration"]))   # and is cut from the turn's text

    def test_no_player_route_returns_a_marker(self):
        reads = self.player_reads()
        leaks = {op: sorted(set(MARK.findall(text))) for op, text in reads.items() if MARK.search(text)}
        self.assertEqual(leaks, {})
        self.assertIn("The fog thickens", reads["play_turn"])           # the turns did play
        self.assertIn('"error"', reads["play_turn"])                    # and the forced failure reached the player



def operation_ids(app) -> list:
    return [op["operationId"] for path in app.openapi()["paths"].values() for op in path.values()]


class RouteWalk(Fixture):
    """S-4: every served /api/v1 route is placed in campaign/access.py, and each player route is called above."""

    def test_every_route_is_placed_once(self):
        ops = operation_ids(api.spec_app())
        self.assertGreater(len(ops), 80)
        self.assertEqual(access.problems(ops), [])

    def test_a_new_route_fails_until_it_is_placed(self):
        app = api.spec_app()

        @app.get("/api/v1/projects/{project_id}/campaigns/{campaign_id}/peek", operation_id="peek_campaign")
        async def peek(project_id: str, campaign_id: str):
            return {}
        self.assertEqual(access.problems(operation_ids(app)), ["peek_campaign: not placed in campaign/access.py"])
        self.assertEqual(access.problems(["play_turn", "play_turn"]), [])
        self.assertTrue(access.problems(["nope"]))

    def test_the_marker_test_calls_every_player_route(self):
        self.assertEqual(set(self.player_reads()), set(access.PLAYER))
        self.assertTrue(set(access.PLAYER) <= set(operation_ids(api.spec_app())))


if __name__ == "__main__":
    import unittest
    unittest.main()
