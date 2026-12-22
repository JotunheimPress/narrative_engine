"""Several player characters in one campaign (#6, SEVERAL_PLAYERS_PLAN.md S-1), over the API on a scratch file
store and a stub model.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import json
import unittest

from campaign.files import open_tenant
from campaign.models import Campaign
from campaign.tests.test_api import ApiBase


class SeveralPlayers(ApiBase):
    def tenant(self):
        return open_tenant(self.root, "local")

    def players(self, *names):
        return [self.post("/players", {"name": n}, 201).json()["id"] for n in names]

    def started(self, extra=("Bo", "Cy")):
        mara, tom, world, wren, sc = self.world()
        more = self.players(*extra)
        camp = self.post("/campaigns", {"world_id": world["id"], "player_id": wren["id"], "player_ids": more,
                                        "scenario_id": sc["id"]}, 201).json()
        return camp["campaign"]["id"], wren["id"], more, sc

    def test_a_campaign_starts_with_several_players_present(self):
        cid, wren, (bo, cy), _ = self.started()
        camp = self.tenant().campaigns.load_campaign(cid)
        self.assertEqual((camp.player_id, camp.player_ids), (wren, [wren, bo, cy]))
        state = self.tenant().campaigns.load_state(cid)
        self.assertEqual([m.id for m in state.players()], [wren, bo, cy])
        self.assertEqual({(m.tier, m.presence) for m in state.players()}, {("core", "present")})
        self.assertEqual(state.player().id, wren)
        created = self.tenant().campaigns.read_events(cid)[0]
        self.assertEqual(created.payload["player_ids"], [wren, bo, cy])

    def test_player_ids_alone_start_a_campaign_and_the_opening_names_everyone(self):
        mara, tom, world, wren, _ = self.world()
        bo, = self.players("Bo")
        sc = self.post("/scenarios", {"name": "Two", "world_id": world["id"],
                                      "opening": [{"kind": "narrator", "text": "{{user}} step off the ferry."}]},
                       201).json()
        camp = self.post("/campaigns", {"world_id": world["id"], "player_ids": [wren["id"], bo],
                                        "scenario_id": sc["id"]}, 201).json()
        cid = camp["campaign"]["id"]
        self.assertEqual(camp["campaign"]["player_id"], wren["id"])
        text = [e.payload.get("text") for e in self.tenant().campaigns.read_events(cid) if e.type == "narration"]
        self.assertEqual(text, ["Wren and Bo step off the ferry."])

    def test_a_campaign_with_one_player_is_as_before(self):
        cid, *_ = self.start()
        created = self.tenant().campaigns.read_events(cid)[0]
        self.assertNotIn("player_ids", created.payload)
        camp = self.tenant().campaigns.load_campaign(cid)
        self.assertEqual(camp.player_ids, [camp.player_id])

    def test_players_join_and_leave(self):
        cid, wren, (bo, cy), _ = self.started()
        dee, = self.players("Dee")
        got = self.post(f"/campaigns/{cid}/players", {"player_id": dee}, 200).json()
        self.assertEqual(got["player_ids"], [wren, bo, cy, dee])
        self.assertEqual((got["member"]["presence"], got["member"]["role"]), ("present", "player"))
        r = self.c.delete(f"{self.base}/campaigns/{cid}/players/{bo}")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["player_ids"], [wren, cy, dee])
        state = self.tenant().campaigns.load_state(cid)
        self.assertEqual((state.cast[bo].status, state.cast[bo].presence), ("left", "absent"))
        self.assertEqual([m.id for m in state.players()], [wren, cy, dee])
        self.assertNotIn(bo, state.present())
        # Bo comes back as the member he was.
        got = self.post(f"/campaigns/{cid}/players", {"player_id": bo}, 200).json()
        self.assertEqual(got["player_ids"], [wren, cy, dee, bo])
        self.assertEqual(self.tenant().campaigns.load_state(cid).cast[bo].status, "active")
        kinds = [e.payload.get("action") for e in self.tenant().campaigns.read_events(cid) if e.type == "cast_changed"]
        self.assertEqual(kinds, ["join", "leave", "join"])
        # The campaign still plays, and its view loads.
        self.assertEqual(self.c.get(f"{self.base}/campaigns/{cid}").status_code, 200)

    def test_what_is_refused(self):
        cid, wren, (bo, cy), _ = self.started()
        r = self.post(f"/campaigns/{cid}/players", {"player_id": bo}, 400)
        self.assertEqual(r.json()["detail"], "Bo already plays in this campaign")
        r = self.c.delete(f"{self.base}/campaigns/{cid}/players/{wren}")
        self.assertEqual((r.status_code, r.json()["detail"]), (400, "the first player can't leave"))
        self.assertEqual(self.c.delete(f"{self.base}/campaigns/{cid}/players/nobody").status_code, 404)
        self.post(f"/campaigns/{cid}/players", {"player_id": "nobody"}, 404)
        for pid in self.players("D", "E", "F", "G", "H"):
            self.post(f"/campaigns/{cid}/players", {"player_id": pid}, 200)
        ninth, = self.players("I")
        r = self.post(f"/campaigns/{cid}/players", {"player_id": ninth}, 400)
        self.assertEqual(r.json()["detail"], "a campaign has at most 8 players")
        mara, tom, world, *_ = self.world()
        many = self.players(*"JKLMNOPQR")
        r = self.post("/campaigns", {"world_id": world["id"], "player_ids": many}, 400)
        self.assertEqual(r.json()["detail"], "a campaign has at most 8 players")
        r = self.post("/campaigns", {"world_id": world["id"]}, 400)
        self.assertEqual(r.json()["detail"], "say which player character plays")
        # A player character in any campaign isn't deleted, the second one too.
        r = self.c.delete(f"{self.base}/players/{cy}")
        self.assertEqual(r.status_code, 400, r.text)

    def test_a_campaign_stored_before_several_players_loads(self):
        old = {"id": "c1", "world_id": "w", "player_id": "p1", "name": "Old"}
        camp = Campaign.model_validate(old)
        self.assertEqual((camp.player_id, camp.player_ids), ("p1", ["p1"]))
        again = Campaign.model_validate(json.loads(camp.model_dump_json()))
        self.assertEqual(again.player_ids, ["p1"])
        moved = Campaign.model_validate({**old, "player_ids": ["p2", "p1"]})
        self.assertEqual(moved.player_ids, ["p1", "p2"])         # `player_id` is always first
        self.assertEqual(Campaign.model_validate({"player_ids": ["p2"]}).player_id, "p2")

    def test_a_branch_keeps_every_player(self):
        cid, wren, (bo, cy), _ = self.started()
        r = self.post(f"/campaigns/{cid}/branch", {"revision": 1}, None)
        self.assertIn(r.status_code, (200, 201), r.text)
        new = r.json()["campaign"]["id"]
        self.assertEqual(self.tenant().campaigns.load_campaign(new).player_ids, [wren, bo, cy])


class SeveralActions(SeveralPlayers):
    """A turn takes each player's action (S-2)."""

    def turn(self, cid, body, status=200):
        from campaign.tests.test_api import events
        r = self.post(f"/campaigns/{cid}/turn", body, status)
        return events(r.text) if status == 200 else r

    def test_a_turn_with_two_actions_stores_each_then_the_narration(self):
        cid, wren, (bo, cy), _ = self.started()
        self.model.tokens = ["The door creaks open."]
        evs = self.turn(cid, {"actions": [{"player_id": wren, "text": "I open the door."},
                                          {"player_id": bo, "text": "I keep watch.\n(( make it tense ))"}]})
        self.assertEqual(evs[-1][0], "done", evs[-1])
        log = [e for e in self.tenant().campaigns.read_events(cid) if e.type in ("player_action", "narration")]
        self.assertEqual([(e.type, e.payload.get("actor"), e.participants) for e in log[-3:]],
                         [("player_action", wren, [wren]), ("player_action", bo, [bo]), ("narration", None, log[-1].participants)])
        self.assertEqual([e.payload["text"] for e in log[-3:-1]], ["I open the door.", "I keep watch."])
        prompt = "\n".join(m["content"] for m in self.model.prompts[-1][0])
        self.assertIn("Wren: I open the door.\nBo: I keep watch.", prompt)
        self.assertIn("make it tense", prompt)                       # the last action's note steers the turn
        self.assertNotIn("(( make it tense ))", log[-2].payload["text"])
        # The next turn's history names each actor, in one message.
        self.model.tokens = ["Silence."]
        self.turn(cid, {"actions": [{"player_id": cy, "text": "I listen."}]})
        users = [m["content"] for m in self.model.prompts[-1][0] if m["role"] == "user"]
        self.assertIn("Wren: I open the door.\nBo: I keep watch.", users)

    def test_memory_recall_and_recap_name_each_actor(self):
        from campaign import assist, memory, recall
        from campaign.models import Event
        cid, wren, (bo, cy), _ = self.started()
        state = self.tenant().campaigns.load_state(cid)
        evs = [Event(type="player_action", payload={"text": "I open the door.", "actor": wren}, participants=[wren]),
               Event(type="player_action", payload={"text": "I keep watch.", "actor": bo}, participants=[bo]),
               Event(type="narration", payload={"text": "Mara Vell nods.", "present": ["m"]}, participants=["m"])]
        self.assertEqual(memory.witnessed(evs, "m", "Mara Vell"), [0, 1, 2])
        names = {mid: m.display_name for mid, m in state.cast.items()}
        self.assertEqual(recall.chunks(evs[1], names, "Wren"), ["Bo: I keep watch."])
        pc = self.tenant().catalog.players.get(wren)
        self.assertEqual(assist.story_lines(evs, pc, state)[:2], ["Wren: I open the door.", "Bo: I keep watch."])

    def test_what_a_turns_actions_may_not_be(self):
        cid, wren, (bo, cy), _ = self.started()
        r = self.turn(cid, {"input": "I wave.", "actions": [{"player_id": bo, "text": "Hi."}]}, 400)
        self.assertEqual(r.json()["detail"], "send input or actions, not both")
        r = self.turn(cid, {"actions": [{"player_id": bo, "text": "A."}, {"player_id": bo, "text": "B."}]}, 400)
        self.assertEqual(r.json()["detail"], "Bo has already acted this turn")
        r = self.turn(cid, {"actions": [{"player_id": "nobody", "text": "A."}]}, 404)
        self.assertEqual(r.json()["detail"], "nobody doesn't play in this campaign")
        self.c.delete(f"{self.base}/campaigns/{cid}/players/{cy}")
        self.turn(cid, {"actions": [{"player_id": cy, "text": "A."}]}, 404)          # left
        from campaign.models import Event
        store = self.tenant().campaigns
        state = store.load_state(cid)
        state.cast[bo].presence = "absent"                   # Bo went elsewhere
        store.commit(cid, [Event(type="note", payload={"text": "Bo goes."})], state, state.state_revision)
        r = self.turn(cid, {"actions": [{"player_id": bo, "text": "A."}]}, 400)
        self.assertEqual(r.json()["detail"], "Bo isn't in the scene")

    def test_another_take_keeps_every_players_action(self):
        cid, wren, (bo, cy), _ = self.started()
        self.model.tokens = ["The door creaks open."]
        self.turn(cid, {"actions": [{"player_id": wren, "text": "I open the door."},
                                    {"player_id": bo, "text": "I keep watch."}]})
        self.model.tokens = ["The door sticks."]
        evs = self.turn(cid, {"retake": True})
        self.assertEqual(evs[-1][0], "done", evs[-1])
        acts = [e for e in self.tenant().campaigns.read_timeline(cid) if e.type == "player_action"]
        self.assertEqual([(e.payload["actor"], e.payload["text"]) for e in acts],
                         [(wren, "I open the door."), (bo, "I keep watch.")])
        prompt = "\n".join(m["content"] for m in self.model.prompts[-1][0])
        self.assertIn("Wren: I open the door.\nBo: I keep watch.", prompt)

    def test_a_draft_keeps_the_actions_until_the_gm_approves_it(self):
        cid, wren, (bo, cy), _ = self.started()
        self.model.tokens = ["The door creaks open."]
        done = self.turn(cid, {"actions": [{"player_id": wren, "text": "I open the door."},
                                           {"player_id": bo, "text": "I keep watch."}], "draft": True})[-1][1]
        store = self.tenant().campaigns
        self.assertEqual([e for e in store.read_events(cid) if e.type == "player_action"], [])
        self.post(f"/campaigns/{cid}/drafts/{done['draft_id']}/approve", {}, 200)
        acts = [e for e in store.read_events(cid) if e.type == "player_action"]
        self.assertEqual([(e.payload["actor"], e.payload["text"]) for e in acts],
                         [(wren, "I open the door."), (bo, "I keep watch.")])

    def test_input_on_a_one_player_campaign_stores_exactly_todays_event(self):
        cid, *_ = self.start()
        self.model.tokens = ["Fog."]
        self.turn(cid, {"input": "I wave."})
        act = [e for e in self.tenant().campaigns.read_events(cid) if e.type == "player_action"][-1]
        self.assertEqual(act.payload, {"text": "I wave."})


if __name__ == "__main__":
    unittest.main()
