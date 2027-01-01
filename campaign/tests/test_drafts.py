"""Drafts (#34, MYTHWARDEN_GM_PLAN.md S-3): a turn the GM approves change by change, edits or
rejects, over the API on a scratch file store and a stub model.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import json
import unittest

from campaign.files import open_tenant
from campaign.models import Event
from campaign.tests.test_api import ApiBase, events

MARKER = "QUILLMARK"


class Drafts(ApiBase):
    def draft(self, cid, input_text="I wave.", status=200):
        r = self.post(f"/campaigns/{cid}/turn", {"input": input_text, "draft": True}, status)
        return events(r.text)[-1][1] if status == 200 else r

    def turn(self, cid, input_text="I wait."):
        return events(self.post(f"/campaigns/{cid}/turn", {"input": input_text}, 200).text)[-1][1]

    def view(self, cid):
        return self.c.get(f"{self.base}/campaigns/{cid}").json()

    def setup_turn(self, mara, tom):
        """A narration with a new voice, and an extraction that moves the scene and brings Tom."""
        self.model.tokens = ['[Mara Vell] "Late again." Old Tom shuffles in behind her.\n\n[Gull Keeper] "Mind the ropes."']
        self.model.here_answer = "here"
        self.model.extract = json.dumps({"place": "The lamp house", "arrived": ["Old Tom"],
                                         "feelings": [{"from": "Mara Vell", "to": "Wren", "note": "wary"}]})

    def test_a_draft_turn_commits_nothing_and_lists_its_changes(self):
        cid, mara, tom, *_ = self.start()
        self.setup_turn(mara, tom)
        before = self.view(cid)
        d = self.draft(cid, "I wave and head to the lamp house.")
        self.assertTrue(d["done"])
        self.assertEqual((d["base_revision"], d["stale"], d["input"]), (1, False, "I wave and head to the lamp house."))
        self.assertNotIn("generated", d)
        self.assertEqual([(c["id"], c["summary"], c["rejected"]) for c in d["changes"]], [
            ("ephemeral:0", "New in this scene: Gull Keeper", ""),
            ("place:0", "Place: The lamp house", ""),
            ("arrived:0", "Old Tom arrives", ""),
            ("feelings:0", "Mara Vell → Wren: wary", "")])
        after = self.view(cid)
        self.assertEqual(after["campaign"]["state_revision"], 1)
        self.assertEqual(after["events"], before["events"])
        listed = self.c.get(f"{self.base}/campaigns/{cid}/drafts").json()["items"]
        self.assertEqual([x["id"] for x in listed], [d["draft_id"]])
        got = self.c.get(f"{self.base}/campaigns/{cid}/drafts/{d['draft_id']}").json()
        self.assertEqual(got["changes"], d["changes"])
        calls = len(self.model.prompts)
        r = self.draft(cid, status=400)                                     # one open draft at a time
        self.assertEqual(r.json()["detail"], "Approve or reject the open draft first.")
        self.assertEqual(len(self.model.prompts), calls)                     # refused before the model ran
        self.assertEqual(self.c.get(f"{self.base}/campaigns/{cid}/drafts/nope").status_code, 404)

    def test_approve_commits_the_gms_edit_and_only_the_accepted_changes(self):
        cid, mara, tom, *_ = self.start()
        self.setup_turn(mara, tom)
        d = self.draft(cid)
        segs = [{"speaker": "Mara Vell", "member_id": mara["id"], "text": '"You came after all, Tom."'},
                {"speaker": "Gull Keeper", "member_id": "", "text": '"Mind the ropes."'}]
        done = self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/approve",
                         {"segments": segs, "accept": ["arrived:0"]}, 200).json()
        self.assertEqual((done["revision"], done["draft_id"]), (2, d["draft_id"]))
        self.assertEqual(done["changes"], ["Old Tom arrived"])
        v = self.view(cid)
        state = open_tenant(self.root, "local").campaigns.load_state(cid)
        self.assertEqual(state.location, "The pier")                         # the place change was refused
        self.assertIn(tom["id"], state.present())
        self.assertNotIn("Gull Keeper", [m.display_name for m in state.cast.values()])   # nor the new voice
        pid = next(m for m, x in state.cast.items() if x.role == "player")
        self.assertEqual(state.edge(mara["id"], pid).note, "")              # met, but the feeling was refused
        narration = [e for e in v["events"] if e["type"] == "narration"][-1]
        self.assertEqual(narration["text"], '[Mara Vell] "You came after all, Tom."\n\n[Gull Keeper] "Mind the ropes."')
        ev = [e for e in open_tenant(self.root, "local").campaigns.read_events(cid) if e.type == "narration"][-1]
        self.assertEqual((ev.provenance["draft"], ev.provenance["edited"], ev.provenance["refused"]),
                         (d["draft_id"], True, ["ephemeral:0", "place:0", "feelings:0"]))
        self.assertEqual(self.c.get(f"{self.base}/campaigns/{cid}/drafts").json()["items"], [])
        self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/approve", {}, 404)

    def test_approve_as_it_stands_takes_every_change_the_engine_would(self):
        cid, mara, tom, *_ = self.start()
        self.setup_turn(mara, tom)
        d = self.draft(cid, "I wave and head to the lamp house.")
        done = self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/approve", {}, 200).json()
        state = open_tenant(self.root, "local").campaigns.load_state(cid)
        self.assertEqual(state.location, "The lamp house")
        self.assertIn("Gull Keeper", [m.display_name for m in state.cast.values()])
        self.assertEqual([s["text"] for s in done["segments"]], ['"Late again." Old Tom shuffles in behind her.', '"Mind the ropes."'])
        ev = [e for e in open_tenant(self.root, "local").campaigns.read_events(cid) if e.type == "narration"][-1]
        self.assertEqual((ev.provenance["edited"], ev.provenance["refused"]), (False, []))

    def test_the_gm_sees_an_arrival_that_was_only_talk(self):
        cid, *_ = self.start()
        self.model.tokens = ['[Mara Vell] "Old Tom will know."']
        self.model.extract = json.dumps({"arrived": ["Old Tom"]})
        d = self.draft(cid)
        self.assertEqual([(c["id"], c["kind"], c["summary"], c["rejected"]) for c in d["changes"]],
                         [("arrived:0", "arrived", "Old Tom arrives", "the turn only talks about them")])

    def test_a_change_the_engine_refuses_cant_be_accepted(self):
        cid, mara, *_ = self.start()
        self.model.tokens = ['[Mara Vell] "Evening."']
        self.model.extract = json.dumps({"found_out": ["debt"], "arrived": ["Nobody Known"]})
        d = self.draft(cid)
        rejected = {c["id"]: c["rejected"] for c in d["changes"]}
        self.assertEqual(rejected, {"found_out:0": "not one of this turn's facts",
                                    "arrived:0": "'Nobody Known' isn't in the cast"})
        r = self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/approve", {"accept": ["found_out:0"]}, 400)
        self.assertIn("can't be accepted", r.json()["detail"])
        self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/approve", {"accept": ["promote:7"]}, 400)
        self.assertEqual(self.view(cid)["campaign"]["state_revision"], 1)
        self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/approve", {"accept": []}, 200)

    def test_a_turn_in_between_is_a_clash_but_a_memory_fold_is_not(self):
        cid, mara, *_ = self.start()
        self.model.tokens = ['[Mara Vell] "Evening."']
        d = self.draft(cid)
        store = open_tenant(self.root, "local").campaigns
        s = store.load_state(cid)
        store.commit(cid, [Event(type="memory_folded", source="model")], s, s.state_revision)   # a fold lands
        listed = self.c.get(f"{self.base}/campaigns/{cid}/drafts").json()["items"]
        self.assertFalse(listed[0]["stale"])
        done = self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/approve", {}, 200).json()
        self.assertEqual(done["revision"], 3)

        d = self.draft(cid)
        self.turn(cid)                                                      # a real turn in between
        self.assertTrue(self.c.get(f"{self.base}/campaigns/{cid}/drafts").json()["items"][0]["stale"])
        r = self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/approve", {}, 409)
        self.assertEqual(r.json()["detail"], "The campaign moved on since this draft: reject it and play the turn again.")
        self.assertEqual(self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/reject", {}, 200).json(), {"ok": True})

    def test_reject_leaves_nothing(self):
        cid, *_ = self.start()
        self.model.tokens = ["The fog thickens."]
        before = self.view(cid)
        d = self.draft(cid)
        self.assertEqual(self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/reject", {}, 200).json(), {"ok": True})
        self.assertEqual(self.view(cid), before)
        self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/reject", {}, 404)
        self.assertTrue(self.draft(cid)["done"])                            # a new draft is allowed again

    def test_the_gm_cant_write_the_players_words_and_edits_are_guarded(self):
        cid, mara, tom, world, player, sc = self.start()
        self.model.tokens = ['[Mara Vell] "Evening."']
        d = self.draft(cid)
        url = f"/campaigns/{cid}/drafts/{d['draft_id']}/approve"
        for seg in ({"speaker": "Wren", "text": "I'm here."}, {"member_id": "player", "text": "I'm here."},
                    {"speaker": "Mara Vell", "member_id": "nope", "text": "Hi."}):
            r = self.post(url, {"segments": [seg]}, 400)
        self.assertEqual(self.post(url, {"segments": [{"speaker": "Wren", "text": "x"}]}, 400).json()["detail"],
                         "The GM can't write the player's words.")
        self.post(url, {"segments": [{"text": "  "}]}, 400)
        self.model.guard_answer = "2 YES"
        done = self.post(url, {"segments": [{"text": "The lamps gutter. Wren nods and steps inside."}]}, 200).json()
        self.assertEqual(done["text"], "The lamps gutter.")
        self.assertTrue(done["tidied"])
        self.assertTrue(self.model.guard_prompts)
        self.assertIn("already decided:\n\nI wave.\n\n", self.model.guard_prompts[-1])   # what the draft answers

    def test_a_draft_never_reaches_the_player_or_a_later_prompt(self):
        cid, mara, *_ = self.start()
        self.model.tokens = [f'[Mara Vell] "{MARKER} is the word."']
        self.model.extract = json.dumps({"place": f"{MARKER} cellar"})
        d = self.draft(cid)
        self.assertIn(MARKER, json.dumps(d))                                # the GM sees it
        self.assertNotIn(MARKER, json.dumps(self.view(cid)))
        self.assertNotIn(MARKER, json.dumps(self.c.get(f"{self.base}/campaigns/{cid}/export").json()))
        self.post(f"/campaigns/{cid}/drafts/{d['draft_id']}/reject", {}, 200)
        self.model.tokens, self.model.extract = ["The fog thickens."], "{}"
        self.turn(cid)
        prompt = json.dumps(self.model.prompts[-1][0])
        self.assertNotIn(MARKER, prompt)
        self.assertNotIn(MARKER, json.dumps(self.view(cid)))


if __name__ == "__main__":
    unittest.main()
