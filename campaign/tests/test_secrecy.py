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
from campaign.models import (EventMark, CatchUp, CharacterKnowledge, Event, MemberNote, PromotionSuggestion, RelationshipEdge,
                             SceneRecord, StoryBeat, StoryCircle, SummaryVersion)
from campaign.tests.test_api import ApiBase

MARK = re.compile(r"SECRET-[a-z]+-7f3a")
PLACES = ("tplsecret", "tpllore", "narrator", "undiscovered", "notes", "profile", "memory", "person", "absent",
          "setup", "edge", "knowledge", "summary", "history", "scene", "catchup", "flag", "suggestion", "proposal",
          "direction", "button", "draft", "mine", "circle", "beat", "need", "coming", "passed", "mark")
SHARED = ("shared", "cover")            # with a secret some share, in force every turn
SAFE = "The fog thickens over the harbour.\n\n[Mara Vell] \"Lantern's out again.\""


def m(place: str) -> str:
    return f"SECRET-{place}-7f3a"


class Fixture(ApiBase):
    """The campaign with every marker in place, and an open draft."""
    shared = False                       # a secret Mara shares, which the player's character doesn't know
    viewer = ""                          # whose player routes these are: "" = the one player, as before (#6)

    def setUp(self):
        super().setUp()
        self.model.tokens = [SAFE]
        mara = self.post("/templates", {
            "name": "Mara Vell", "description": "The lamplighter.", "secret_ids": ["debt"],
            "lore": [{"id": "own", "name": "Her own", "keys": ["lantern"], "content": m("tpllore"),
                      "visibility": "narrator"}]}, 201).json()
        tom = self.post("/templates", {"name": f"Old Tom {m('absent')}", "description": "The ferryman."}, 201).json()
        world = self.post("/worlds", {"name": "Lantern Harbor", "starts": "1994-10-04", "timeline": [
            {"id": "coming", "name": m("coming"), "on": "1994-10-08", "what": m("coming")},
            {"id": "passed", "name": m("passed"), "on": "1994-10-01", "what": m("passed"), "after": "narrator"}], "cast": [mara["id"], tom["id"]], "lore": [
            {"id": "debt", "name": "The debt", "keys": ["debt"], "content": m("tplsecret"), "visibility": "restricted"},
            {"id": "deep", "name": "The deep", "keys": ["deep"], "content": m("narrator"), "visibility": "narrator"},
            {"id": "vault", "name": "The vault", "keys": ["vault"], "content": m("undiscovered"),
             "visibility": "undiscovered"},
            *([{"id": "shared", "name": "Between them", "keys": ["wreck"], "content": m("shared"), "guarded": True,
                "cover": m("cover"), "access": [mara["id"]]}] if self.shared else []),
            {"id": "pier", "name": "The pier", "keys": ["pier"], "content": "Old and creaking."}]}, 201).json()
        player = self.post("/players", {"name": "Wren", "secrets": [{"id": "s", "text": m("mine")}],
                                        "control": {"actions": True, "words": True, "thoughts": True}}, 201).json()
        sc = self.post("/scenarios", {
            "name": "Arrival", "world_id": world["id"], "start_location": "The pier", "cast": [mara["id"]],
            "members": [mara["id"], tom["id"]],
            "people": [{"name": "Ada Pike", "relation": "the ferryman's wife", "about": m("person")}],
            "opening": [{"kind": "narrator", "text": "The ferry docks."}, {"kind": "note_ai", "text": m("setup")}],
            "story": {"want": "a bed", "need": m("need")},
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
        st.timeline["coming"] = EventMark(status="changed", note=m("mark"), by="story")
        st.flags = {m("flag"): True}
        st.suggestions = [PromotionSuggestion(member_id=self.mara, to_tier="core", why=m("suggestion"))]
        st.circles = [StoryCircle(title=m("circle"), want=m("circle"), need=m("circle"), current=2, beats=[
            StoryBeat(n=n, intent=m("beat"), status="landed" if n == 1 else "now" if n == 2 else "ahead",
                      told="The ferry docked." if n == 1 else "", evidence_seq=2 if n == 1 else 0, revealed=n == 1)
            for n in range(1, 9)])]
        self.store().commit(self.cid, [Event(type="memory_folded", source="model")], st, st.state_revision)

    # --- reading ------------------------------------------------------------------
    def call(self, op: str, path: str, body: dict | None = None) -> str:
        """A player route, called as campaign/access.PLAYER says a player's call must be."""
        args = {k: (self.viewer if v == access.VIEWER else v) for k, v in access.PLAYER[op]["args"].items()
                if v != access.VIEWER or self.viewer}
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
            self.get("/story", secrets="true"), self.get("/timeline", secrets="true"),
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
            "campaign_story": self.call("campaign_story", "/story"),
            "campaign_timeline": self.call("campaign_timeline", "/timeline"),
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

    def test_a_hidden_plan_is_in_nothing_but_the_story_with_secrets(self):
        """Whimsy's player is the campaign's author, and calls the GM's routes (STORY_CIRCLE_PLAN.md D-10)."""
        r = self.c.patch(f"{self.base}/campaigns/{self.cid}/options", json={"story": "hidden"})
        self.assertEqual(r.status_code, 200, r.text)
        self.send("/turn", {"input": "I look at the lantern."})
        self.assertIn(m("beat"), json.dumps(self.model.prompts, default=str))       # the narrator did get it
        for path, params in (("", {}), ("/debug", {}), ("/export", {"secrets": "true"}), ("/export", {}), ("/story", {}),
                             ("/scenario", {"secrets": "true"}), ("/checkpoints", {}), ("/summaries", {})):
            text = self.get(path, **params)
            self.assertNotIn(m("beat"), text, path)
            self.assertNotIn(m("circle"), text, path)
        self.assertNotIn(m("beat"), self.send("/preview", {"input": "I look up."}))
        self.assertIn("The ferry docked.", self.get("/story"))

    def test_no_player_route_returns_a_marker(self):
        reads = self.player_reads()
        leaks = {op: sorted(set(MARK.findall(text))) for op, text in reads.items() if MARK.search(text)}
        self.assertEqual(leaks, {})
        self.assertIn("The fog thickens", reads["play_turn"])           # the turns did play
        self.assertIn('"error"', reads["play_turn"])                    # and the forced failure reached the player



class SharedSecret(Fixture):
    """The same with a secret Mara shares and the player's character doesn't know: every turn is guarded."""
    shared = True

    def test_the_markers_are_planted(self):
        found = set(MARK.findall(self.gm_reads()))
        self.assertEqual({p for p in SHARED if m(p) not in found}, set())

    def test_no_player_route_returns_a_marker(self):
        self.model.hint_answers = ["1"] * 40
        reads = self.player_reads()
        leaks = {op: sorted(set(MARK.findall(text))) for op, text in reads.items() if MARK.search(text)}
        self.assertEqual(leaks, {})
        for op, text in reads.items():
            for word in ('"hints"', '"guarded"', '"voices"', '"learned"'):
                self.assertNotIn(word, text, op)


class TwoPlayers(Fixture):
    """S-8: with Ana and Bo playing too, what only Ana may see never reaches Bo, on every player route; her own
    answers have it. GM-only markers reach neither."""
    ANA = ("anafact", "anaevent")

    def setUp(self):
        super().setUp()
        full = {"actions": True, "dialogue": True, "thoughts": True}
        self.ana = self.post("/players", {"name": "Ana", "secrets": [{"id": "s", "text": m("anasecret")}],
                                          "control": {"actions": False, "dialogue": False, "thoughts": False}},
                             201).json()["id"]
        self.bo = self.post("/players", {"name": "Bo", "control": full}, 201).json()["id"]
        for pid in (self.ana, self.bo):
            self.post(f"/campaigns/{self.cid}/players", {"player_id": pid}, 200)
        # A fact only Ana is told.
        world = json.loads(self.c.get(f"{self.base}/worlds").text)["items"][0]
        world["lore"].append({"id": "anafact", "name": "Ana's find", "keys": ["find"], "content": m("anafact"),
                              "visibility": "undiscovered"})
        r = self.c.put(f"{self.base}/worlds/{world['id']}", json=world)
        self.assertEqual(r.status_code, 200, r.text)
        self.post(f"/campaigns/{self.cid}/cast/{self.ana}", {"action": "tell", "fact_id": "anafact"}, 200)
        # A turn only Ana sees: Bo is elsewhere for it.
        self.away(self.bo, "absent")
        self.model.tokens = [f"The tide turns. {m('anaevent')} glints in the water."]
        self.post(f"/campaigns/{self.cid}/turn", {"actions": [{"player_id": self.ana, "text": "I look down."}]}, 200)
        self.away(self.bo, "present")
        self.model.tokens = [SAFE]

    def away(self, who, presence):
        st = self.store().load_state(self.cid)
        st.cast[who].presence = presence
        self.store().commit(self.cid, [Event(type="note", payload={"text": "moved"})], st, st.state_revision)

    def test_bo_never_reads_what_is_anas(self):
        self.viewer = self.bo
        reads = self.player_reads()
        leaks = {op: sorted(set(MARK.findall(text))) for op, text in reads.items() if MARK.search(text)}
        self.assertEqual(leaks, {})
        self.assertIn("The fog thickens", reads["play_turn"])

    def test_ana_reads_her_own(self):
        self.viewer = self.ana
        view = self.call("campaign_player_view", "/player-view")
        self.assertEqual(sorted(set(MARK.findall(view))), sorted(m(x) for x in self.ANA))
        self.assertIn('"name":"Bo"', view.replace(" ", "").replace('"display_name"', '"name"'))
        before = len(self.model.guard_prompts)               # the stand-in model keeps a recap's prompt there
        self.call("recap_campaign", "/recap")
        self.assertIn(m("anaevent"), json.dumps(self.model.guard_prompts[before:]))
        self.viewer = self.bo
        before = len(self.model.guard_prompts)
        self.call("recap_campaign", "/recap")
        self.assertNotIn(m("anaevent"), json.dumps(self.model.guard_prompts[before:]))
        self.assertNotIn("The ferry docks", json.dumps(self.model.guard_prompts[before:]))   # before Bo joined (D-11)
        # Her own control: Write for me is off for Ana, and on for Bo.
        r = self.c.post(f"{self.base}/campaigns/{self.cid}/assist", json={"kind": "write", "player_id": self.ana})
        self.assertEqual(r.status_code, 400, r.text)
        r = self.c.post(f"{self.base}/campaigns/{self.cid}/assist", json={"kind": "write", "player_id": self.bo})
        self.assertEqual(r.status_code, 200, r.text)

    def test_which_view_must_be_said(self):
        r = self.c.get(f"{self.base}/campaigns/{self.cid}/player-view")
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "say which player's view"))
        self.assertEqual(self.c.get(f"{self.base}/campaigns/{self.cid}/player-view",
                                    params={"player_id": "nobody"}).status_code, 404)
        r = self.c.post(f"{self.base}/campaigns/{self.cid}/turn",
                        json={"view": "player", "player_id": self.bo,
                              "actions": [{"player_id": self.ana, "text": "I wave."}]})
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "a player acts only for their own character"))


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
        self.assertEqual(access.problems(operation_ids(app)), ["peek_campaign: not placed in campaign/access.py",
                                                              "peek_campaign: no rule in campaign/access.py"])
        self.assertEqual(access.problems(["play_turn", "play_turn"]), [])
        self.assertTrue(access.problems(["nope"]))

    def test_the_marker_test_calls_every_player_route(self):
        self.assertEqual(set(self.player_reads()), set(access.PLAYER))
        self.assertTrue(set(access.PLAYER) <= set(operation_ids(api.spec_app())))


if __name__ == "__main__":
    import unittest
    unittest.main()
