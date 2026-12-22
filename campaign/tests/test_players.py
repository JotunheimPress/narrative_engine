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


class PlayersBase(ApiBase):
    """What the tests below share; no tests of its own, so none runs twice."""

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

    def turn(self, cid, body, status=200):
        from campaign.tests.test_api import events
        r = self.post(f"/campaigns/{cid}/turn", body, status)
        return events(r.text) if status == 200 else r


class SeveralPlayers(PlayersBase):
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


class SeveralActions(PlayersBase):
    """A turn takes each player's action (S-2)."""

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

    def test_the_preview_takes_actions(self):
        cid, wren, (bo, cy), _ = self.started()
        got = self.post(f"/campaigns/{cid}/preview", {"actions": [{"player_id": bo, "text": "I keep watch."}]}, 200).json()
        self.assertEqual(got["messages"][-2]["content"], "Bo: I keep watch.\nWren waits.\nCy waits.")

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


class SeveralRemembered(PlayersBase):
    """The story's state and memory follow each player character (S-5)."""

    def mara(self, cid):
        st = self.tenant().campaigns.load_state(cid)
        return next(m for m, x in st.cast.items() if x.display_name == "Mara Vell")

    def away(self, cid, who):
        from campaign.models import Event
        store = self.tenant().campaigns
        state = store.load_state(cid)
        state.cast[who].presence = "absent"
        store.commit(cid, [Event(type="note", payload={"text": "away"})], state, state.state_revision)

    def test_an_npc_meets_who_is_there(self):
        cid, wren, (bo, cy), _ = self.started()
        self.away(cid, bo)
        self.model.tokens = ['[Mara Vell] "Welcome, both of you."']
        self.assertEqual(self.turn(cid, {"actions": [{"player_id": wren, "text": "I wave."}]})[-1][0], "done")
        st, mara = self.tenant().campaigns.load_state(cid), self.mara(cid)
        met = {pid: bool(st.edge(mara, pid) and st.edge(mara, pid).has_met) for pid in (wren, bo, cy)}
        self.assertEqual(met, {wren: True, bo: False, cy: True})

    def test_a_relation_toward_bo(self):
        cid, wren, (bo, cy), _ = self.started()
        mara = self.mara(cid)
        self.post(f"/campaigns/{cid}/cast/{mara}", {"action": "relation", "text": "owes him a favour", "toward": bo}, 200)
        st = self.tenant().campaigns.load_state(cid)
        self.assertEqual((st.edge(mara, bo).relation, st.edge(mara, bo).relation_by), ("owes him a favour", "player"))
        self.assertFalse(st.edge(mara, wren) and st.edge(mara, wren).relation)
        r = self.post(f"/campaigns/{cid}/cast/{mara}", {"action": "relation", "text": "x", "toward": mara}, 400)
        self.assertEqual(r.json()["detail"], "that player character isn't in this campaign")
        self.post(f"/campaigns/{cid}/cast/{mara}", {"action": "relation", "text": "an old friend"}, 200)
        self.assertEqual(self.tenant().campaigns.load_state(cid).edge(mara, wren).relation, "an old friend")

    def test_a_scene_change_leaves_a_departed_player_away(self):
        from campaign import cast
        cid, wren, (bo, cy), _ = self.started()
        self.c.delete(f"{self.base}/campaigns/{cid}/players/{cy}")
        st = self.tenant().campaigns.load_state(cid)
        cast.change_scene(st, "The lighthouse", None, [])
        self.assertEqual([st.cast[x].presence for x in (wren, bo, cy)], ["present", "present", "absent"])

    def test_the_memory_names_each_player(self):
        from campaign import memory
        from campaign.models import Event
        cid, wren, (bo, cy), _ = self.started()
        st = self.tenant().campaigns.load_state(cid)
        evs = [Event(type="player_action", seq=1, payload={"text": "I keep watch.", "actor": bo}, participants=[bo]),
               Event(type="player_action", seq=2, payload={"text": "I wave."})]
        self.assertEqual(memory.render(evs, st, "Wren"), "Bo: I keep watch.\nWren: I wave.")
        pc = self.tenant().catalog.players.get(wren)
        self.assertEqual(memory.party(st, pc), "Wren, Bo and Cy")

    def fold_with_two_players(self, removed=False):
        import asyncio
        from campaign.jobs import MemoryJobs
        from campaign.models import Event
        from campaign.tests.test_state_memory import Fake
        cid, wren, (bo, cy), _ = self.started()
        if removed:
            self.c.delete(f"{self.base}/campaigns/{cid}/players/{cy}")
            self.c.delete(f"{self.base}/players/{cy}")
            self.assertIsNone(self.tenant().catalog.players.get(cy))
        store, mara = self.tenant().campaigns, self.mara(cid)
        st = store.load_state(cid)
        evs = []
        for i in range(13):
            evs.append(Event(type="player_action", payload={"text": f"I do thing {i}.", "actor": bo},
                             participants=[bo]))
            evs.append(Event(type="narration", payload={"text": f"Mara Vell sees thing {i}.", "present": [mara]},
                             participants=[mara]))
        store.commit(cid, evs, st, st.state_revision)
        fake = Fake()
        ev = asyncio.run(MemoryJobs(abort_delays=()).fold(self.tenant(), fake, cid, 8192))
        return ev, fake, cid

    def test_a_fold_with_two_players_names_them(self):
        ev, fake, _ = self.fold_with_two_players()
        self.assertEqual(ev.type, "memory_folded")
        notes = [p for p in fake.prompts if "will remember about" in p]
        self.assertTrue(notes and "Bo: I do thing" in notes[0] and "Each note names which of them" in notes[0])
        self.assertIn("will remember about Wren, Bo and Cy", notes[0])

    def test_a_memory_job_with_a_removed_player_still_runs(self):
        ev, fake, _ = self.fold_with_two_players(removed=True)
        self.assertEqual(ev.type, "memory_folded")
        notes = [p for p in fake.prompts if "will remember about" in p]
        self.assertIn("will remember about Wren and Bo", notes[0])

    def test_a_memory_rebuild_with_two_players(self):
        _, _, cid = self.fold_with_two_players()
        from campaign.tests import test_state_memory
        self.model = test_state_memory.Fake()
        r = self.post(f"/campaigns/{cid}/memory/rebuild", {"force": True}, None)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(any("Bo: I do thing" in p for p in self.model.prompts))


class SeveralCopied(PlayersBase):
    """Branch, export and cast import with several players (S-6)."""

    def test_a_branch_replacing_one_player(self):
        cid, wren, (bo, cy), _ = self.started()
        (bo2,) = self.players("Bo the Second")
        r = self.post(f"/campaigns/{cid}/branch", {"revision": 1, "players": {bo: bo2}}, None)
        self.assertIn(r.status_code, (200, 201), r.text)
        new = r.json()["campaign"]["id"]
        camp = self.tenant().campaigns.load_campaign(new)
        self.assertEqual((camp.player_ids, camp.played_by), ([wren, bo2, cy], {bo: bo2}))
        self.model.tokens = ["The bell rings."]
        evs = self.turn(new, {"actions": [{"player_id": bo2, "text": "I ring the bell."}]})
        self.assertEqual(evs[-1][0], "done", evs[-1])
        acted = [e for e in self.tenant().campaigns.read_events(new) if e.type == "player_action"][-1]
        self.assertEqual(acted.payload["actor"], bo)                        # the member Bo played
        st = self.tenant().campaigns.load_state(new)
        self.assertEqual(st.cast[bo].display_name, "Bo the Second")
        self.assertIn("Bo the Second: I ring the bell.", "\n".join(m["content"] for m in self.model.prompts[-1][0]))
        self.assertEqual(self.tenant().campaigns.load_campaign(cid).player_ids, [wren, bo, cy])   # untouched
        # Bo the Second leaves the branch and comes back as the same member.
        self.c.delete(f"{self.base}/campaigns/{new}/players/{bo2}")
        self.assertEqual(self.post(f"/campaigns/{new}/players", {"player_id": bo2}, 200).json()["member"]["id"], bo)
        # What is refused.
        r = self.post(f"/campaigns/{cid}/branch", {"revision": 1, "players": {bo: cy}}, 400)
        self.assertEqual(r.json()["detail"], "a player character can play only one part in a campaign")
        self.post(f"/campaigns/{cid}/branch", {"revision": 1, "players": {"nobody": bo2}}, 404)
        self.post(f"/campaigns/{cid}/branch", {"revision": 1, "players": {bo: "nobody"}}, 404)

    def test_the_export_lists_every_persona_and_comes_back(self):
        cid, wren, (bo, cy), _ = self.started()
        out = self.c.get(f"{self.base}/campaigns/{cid}/export", params={"secrets": True}).json()
        self.assertEqual(out["campaign"]["persona"], {"id": wren, "name": "Wren"})
        self.assertEqual(out["campaign"]["personas"], [{"id": wren, "name": "Wren"}, {"id": bo, "name": "Bo"},
                                                       {"id": cy, "name": "Cy"}])
        got = self.post("/imports/whimsy-cast", out, 201).json()
        camp = self.tenant().campaigns.load_campaign(got["campaign_id"])
        self.assertEqual(len(camp.player_ids), 3)
        self.assertNotIn(bo, camp.player_ids)
        st = self.tenant().campaigns.load_state(camp.id)
        names = [st.cast[x].display_name for x in camp.player_ids]
        self.assertEqual(names, ["Wren", "Bo", "Cy"])
        self.assertEqual([self.tenant().catalog.players.get(x).name for x in camp.player_ids[1:]], ["Bo", "Cy"])
        self.assertTrue(all(st.cast[x].role == "player" and st.cast[x].player_id == x for x in camp.player_ids))

    def test_a_one_player_export_is_as_before(self):
        mara, tom, world, wren, sc = self.world()
        cid = self.post("/campaigns", {"world_id": world["id"], "player_id": wren["id"], "scenario_id": sc["id"]},
                        201).json()["campaign"]["id"]
        out = self.c.get(f"{self.base}/campaigns/{cid}/export").json()
        self.assertEqual(sorted(out["campaign"]), ["branched_from", "id", "name", "persona", "scenario",
                                                   "state_revision", "world"])


class SeveralKnowing(PlayersBase):
    """Knowledge belongs to characters (S-7)."""

    def three(self):
        from campaign.models import CastMember
        from campaign.tests.test_state_memory import WREN, _state
        st, templates = _state()
        for pid, name, where in ((WREN.id, "Wren", "present"), ("ana", "Ana", "present"), ("bo", "Bo", "absent")):
            st.cast[pid] = CastMember(id=pid, display_name=name, player_id=pid, tier="core", role="player",
                                      presence=where)
        st.knowledge_version = 1
        return st, templates

    def test_a_secret_found_out_is_theirs_who_are_there(self):
        from campaign import knowledge
        from campaign.tests.test_state_memory import LORE, _apply
        st, ts = self.three()
        r = _apply(st, ts, {"found_out": ["vault"]}, turn="Tom points at the vault door, deep under the lighthouse.")
        self.assertEqual(r.accepted, ["Wren and Ana found out: The vault"])
        vault = next(e for e in LORE if e.id == "vault")
        self.assertEqual([knowledge.knows(vault, st, x) for x in ("wren", "ana", "bo")], [True, True, False])
        self.assertIn("vault", st.discovered_secret_ids)                   # the narrator's record
        self.assertEqual([k["fact_id"] for k in knowledge.view_for(st, "bo")["knowledge"]], [])
        # The narrator's note says who of them knows it.
        names = {m: x.display_name for m, x in st.cast.items()}
        from campaign.models import PlayerCharacter
        pcs = [PlayerCharacter(id=x, name=n) for x, n in (("wren", "Wren"), ("ana", "Ana"), ("bo", "Bo"))]
        note = knowledge.annotation(vault, st, {}, pcs[0], names, pcs)
        self.assertIn("Wren and Ana know it. Bo does not.", note)
        self.assertIn("Not common knowledge", note)
        self.assertIn("Bo can only find it out through play", note)
        again = _apply(st, ts, {"found_out": ["vault"]}, turn="Tom points at the vault door, deep under the lighthouse.")
        self.assertEqual(again.rejected[0]["reason"], "the player already knows it")

    def test_the_gm_tells_bo(self):
        cid, wren, (bo, cy), _ = self.started()
        st = self.tenant().campaigns.load_state(cid)
        secret = "debt"
        r = self.post(f"/campaigns/{cid}/cast/{bo}", {"action": "tell", "fact_id": secret}, 200).json()
        self.assertEqual(r["member"]["id"], bo)
        st = self.tenant().campaigns.load_state(cid)
        from campaign import knowledge
        mine = [k.fact_id for k in st.knowledge if k.character_id == bo]
        self.assertEqual(mine, [secret])
        self.assertEqual(st.knowledge_version, 1)
        self.assertEqual(self.post(f"/campaigns/{cid}/cast/{bo}", {"action": "tell", "fact_id": secret}, 400)
                         .json()["detail"], "Bo already knows it")
        self.post(f"/campaigns/{cid}/cast/{bo}", {"action": "tell", "fact_id": "nothing"}, 404)
        mara = next(m for m, x in st.cast.items() if x.display_name == "Mara Vell")
        self.post(f"/campaigns/{cid}/cast/{mara}", {"action": "tell", "fact_id": secret}, 400)
        self.assertFalse(knowledge.knows(next(e for e in self.tenant().catalog.worlds.list()[0].lore if e.id == secret),
                                         st, cy))

    def test_an_old_state_gives_its_discoveries_to_its_one_player(self):
        from campaign import knowledge
        from campaign.models import WorldState
        from campaign.tests.test_state_memory import LORE
        old = WorldState.model_validate({
            "cast": {"wren": {"id": "wren", "display_name": "Wren", "role": "player", "tier": "core"},
                     "tom": {"id": "tom", "display_name": "Old Tom"}},
            "discovered_secret_ids": ["vault"],
            "knowledge": [{"character_id": "tom", "fact_id": "debt", "revealed_to_player": True}]})
        vault = next(e for e in LORE if e.id == "vault")
        self.assertTrue(knowledge.knows(vault, old, "wren"))                  # read as before, unsaved
        self.assertEqual([k["fact_id"] for k in knowledge.view_for(old, "wren")["knowledge"]], ["debt"])
        knowledge.upgrade(old)
        self.assertEqual(old.knowledge_version, 1)
        self.assertEqual([(k.character_id, k.fact_id, k.revealed_to) for k in old.knowledge],
                         [("tom", "debt", ["wren"]), ("wren", "vault", [])])
        self.assertTrue(knowledge.knows(vault, old, "wren"))
        self.assertEqual([k["fact_id"] for k in knowledge.view_for(old, "wren")["knowledge"]], ["debt", "vault"])
        self.assertNotIn("revealed_to_player", old.model_dump()["knowledge"][0])
        knowledge.upgrade(old)                                               # once only
        self.assertEqual(len(old.knowledge), 2)


class SeveralInThePrompt(unittest.TestCase):
    """The narrator is told about every player character (S-3)."""

    def scene(self, actors=("wren", "bo")):
        from campaign import cast, narrator
        from campaign.models import CastMember, PlayerCharacter, PlayerSecret
        from campaign.tests.test_narrator import scene
        sc = scene(player_input="Wren: I open the door.\nBo: I keep watch.")
        bo = PlayerCharacter(id="bo", name="Bo", pronouns="he/him", description="A sailor.",
                             secrets=[PlayerSecret(id="s", text="Bo stole the bell.")])
        cy = PlayerCharacter(id="cy", name="Cy", description="A scholar.")
        for pc in (bo, cy):
            sc.state.cast[pc.id] = CastMember(id=pc.id, display_name=pc.name, player_id=pc.id, tier="core",
                                              role="player", presence="present")
        sc.players, sc.actors = [sc.player, bo, cy], list(actors)
        return sc, narrator

    def test_the_rules_and_closing_note_name_everyone(self):
        sc, narrator = self.scene()
        msgs = narrator.compile_turn(sc, 8192).messages
        system = narrator.system_text(msgs)
        self.assertIn("Humans play Wren, Bo and Cy, one each.", system)
        self.assertIn("Never write what Wren, Bo or Cy says", system)
        self.assertNotIn("A human plays", system)
        self.assertEqual(msgs[-2]["content"], "Wren: I open the door.\nBo: I keep watch.\nCy waits.")
        self.assertIn("[Continue the story from the actions above: Wren's and Bo's.", msgs[-1]["content"])
        self.assertIn("feelings of Wren, Bo and Cy to their players.", msgs[-1]["content"])
        self.assertIn("With Bo: has not met Bo yet", system + msgs[-3]["content"])

    def test_one_layer_each_within_the_player_budget_with_their_own_secrets(self):
        sc, narrator = self.scene(actors=("cy",))
        c = narrator.compile_turn(sc, 8192)
        layers = [l for l in c.layers if l["name"] == "player"]
        self.assertEqual(len(layers), 3)
        self.assertLessEqual(sum(l["cap"] for l in layers), int(c.budget * narrator.SHARES["player"]))
        system = narrator.system_text(c.messages)
        heads = [system.index(f"=== {n} (PLAYED BY A HUMAN) ===") for n in ("Cy", "Wren", "Bo")]
        self.assertEqual(heads, sorted(heads))                       # who acted comes first
        self.assertIn("Hidden truths about Bo, for you alone", system)
        self.assertIn("Hidden truths about Wren, for you alone", system)
        core = narrator.compile_core(sc, sc.state.cast["mara"], 8192)
        csys = narrator.system_text(core.messages)
        self.assertNotIn("Bo stole the bell", csys)                  # a core AI never gets them
        self.assertIn("Humans play Wren, Bo and Cy;", csys)
        self.assertIn("nothing Wren, Bo or Cy says, does or decides", core.messages[-1]["content"])

    def test_nobody_acted(self):
        sc, narrator = self.scene(actors=())
        sc.player_input = ""
        msgs = narrator.compile_turn(sc, 8192).messages
        self.assertEqual(msgs[-2]["content"], "(Wren, Bo and Cy wait to see what happens.)")


class SeveralGuarded(unittest.TestCase):
    """The guard and the parser keep every player character the players' (S-4)."""

    def setUp(self):
        from campaign.models import CastMember, PlayerCharacter
        from campaign.tests.test_narrator import scene
        self.sc = scene()
        self.ana, self.bo = (PlayerCharacter(id="ana", name="Ana", pronouns="she/her"),
                             PlayerCharacter(id="bo", name="Bo", pronouns="she/her"))
        for pc in (self.ana, self.bo):
            self.sc.state.cast[pc.id] = CastMember(id=pc.id, display_name=pc.name, player_id=pc.id, tier="core",
                                                   role="player", presence="present")
        self.pcs = [self.sc.player, self.ana, self.bo]

    def judge(self, answers):
        class Judge:
            def __init__(self):
                self.prompts = []

            async def generate_answer(self, prompt, params):
                self.prompts.append(prompt)
                return answers.pop(0) if answers else ""
        return Judge()

    def run_guard(self, segments, model, **kw):
        import asyncio
        from campaign import guard
        return asyncio.run(guard.guard_segments(model, segments, self.pcs, state=self.sc.state, **kw))

    def test_a_tag_carries_the_player_member_id(self):
        from campaign import narrator
        segs = narrator.parse_segments('[Bo] "We should go," she says.\n\n[Mara Vell] "Not yet."',
                                       self.sc.state, self.sc.player)
        self.assertEqual([s["member_id"] for s in segs], ["bo", "mara"])
        self.assertEqual(narrator.segment_player(segs[0], self.sc.state), "bo")
        self.assertEqual(narrator.segment_player(segs[1], self.sc.state), "")
        one = narrator.parse_segments('[Wren] "Hi."', self.sc.state.model_copy(update={"cast": {
            k: v for k, v in self.sc.state.cast.items() if k not in ("ana", "bo")}}), self.sc.player)
        self.assertEqual(one[0]["member_id"], "player")          # one player: as before (D-5)

    def test_bo_s_words_go_while_ana_acts(self):
        segs = [{"speaker": "Bo", "member_id": "bo", "text": '"I will hold the door," Bo says.'},
                {"speaker": "Mara Vell", "member_id": "mara", "text": '"Hurry," Mara says.'}]
        out, tidied = self.run_guard(segs, self.judge([]), actions={"ana": "I run for the boat."})
        self.assertTrue(tidied)
        self.assertEqual([s["member_id"] for s in out], ["mara"])

    def test_bo_s_control_keeps_her_lines(self):
        from campaign.models import PlayerControl
        self.bo.control = PlayerControl(actions=True, dialogue=True)
        segs = [{"speaker": "Bo", "member_id": "bo", "text": '"I will hold the door," Bo says.'},
                {"speaker": "Ana", "member_id": "ana", "text": '"Go," Ana says.'}]
        out, _ = self.run_guard(segs, self.judge([]), judge=False)
        self.assertEqual([s["member_id"] for s in out], ["bo"])

    def test_a_shared_pronoun_is_judged_for_both(self):
        from campaign import guard
        text = "Mara Vell waves at Ana and Bo. She nods and steps aboard."
        self.assertIn(2, guard.guard_candidates(text, self.ana))
        self.assertIn(2, guard.guard_candidates(text, self.bo))
        model = self.judge(["1 no", "2 yes", "2 no"])
        out, tidied = self.run_guard([{"speaker": "", "member_id": "", "text": text}], model,
                                     actions={"ana": "I wave back."})
        self.assertGreaterEqual(len(model.prompts), 2)              # one judge for each who could be in it
        self.assertTrue(tidied)
        self.assertNotIn("She nods", out[0]["text"])

    def test_each_one_s_own_action_counts_only_for_them(self):
        text = "Ana runs for the boat. Bo runs for the boat too."
        model = self.judge(["2 yes"])
        out, _ = self.run_guard([{"speaker": "", "member_id": "", "text": text}], model,
                                actions={"ana": "I run for the boat."})
        self.assertEqual(len(model.prompts), 1)                     # Ana's retelling isn't judged; Bo's line is
        self.assertEqual(out[0]["text"], "Ana runs for the boat.")

if __name__ == "__main__":
    unittest.main()
