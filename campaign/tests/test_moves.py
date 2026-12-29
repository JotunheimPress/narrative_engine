"""Three next moves for the GM (GM_MOVES_PLAN.md), over the API on a scratch file store and a stub model.

    .venv/bin/python -m unittest campaign.tests.test_moves
"""
from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from campaign import minors, moves, service
from campaign.files import open_tenant
from campaign.ports import DRAFT_OPEN
from campaign.tests.test_api import ApiBase, events

THREE = "1. Mara Vell bars the lamp house door.\n2. A bell rings out on the water.\n3. The harbour master sends for Mara."


class Moves(ApiBase):
    def offer(self, cid, said=THREE, status=200, **body):
        if said is not None:
            self.model.tokens = [said]
        return self.post(f"/campaigns/{cid}/moves", {"input": "I wave.", **body}, status).json()

    def store(self):
        return open_tenant(self.root, "local").campaigns

    def asked(self):
        return self.model.prompts[-1][0]

    def test_three_moves_and_nothing_stored(self):
        cid, *_ = self.start()
        before = (self.store().load_state(cid).model_dump(), len(self.store().read_events(cid)))
        got = self.offer(cid)
        self.assertEqual(got, {"checked": False, "revision": 1, "moves": [
            {"id": "m1", "text": "Mara Vell bars the lamp house door.", "refused": "", "doubt": ""},
            {"id": "m2", "text": "A bell rings out on the water.", "refused": "", "doubt": ""},
            {"id": "m3", "text": "The harbour master sends for Mara.", "refused": "", "doubt": ""}]})
        self.assertEqual((self.store().load_state(cid).model_dump(), len(self.store().read_events(cid))), before)
        self.assertEqual(self.before, [1])                       # the app's other jobs stepped aside
        self.assertEqual(self.model.prompts[-1][1]["max_tokens"], 200)

    def test_the_prompt_is_the_narrators_but_for_its_closing_note(self):
        cid, *_ = self.start()
        self.offer(cid, input="I ask about the pier.")
        mine = self.asked()
        self.model.tokens = ["Gulls cry."]
        self.post(f"/campaigns/{cid}/turn", {"input": "I ask about the pier.", "mode": "narrate"}, 200)
        turn = next(m for m, _ in reversed(self.model.prompts))
        self.assertEqual(mine[:-1], turn[:-1])
        self.assertNotEqual(mine[-1], turn[-1])
        self.assertIn("Never say what Wren does", mine[-1]["content"])

    def test_the_gms_direction_is_in_the_question(self):
        cid, *_ = self.start()
        self.offer(cid, direction="Something from the sea.")
        self.assertIn("wants this in all of them: Something from the sea.", self.asked()[-1]["content"])

    def test_a_move_for_the_players_character_is_refused(self):
        cid, *_ = self.start()
        got = self.offer(cid, "Wren opens the door and runs.\nYou hear a bell and follow it.\nWren's lantern goes out in the wind.")
        self.assertEqual([m["refused"] for m in got["moves"]], ["it moves Wren, who is the player's"] * 2 + [""])

    def test_a_move_for_a_held_npc_is_refused_and_they_are_left_out_of_the_question(self):
        cid, mara, *_ = self.start()
        self.post(f"/campaigns/{cid}/cast/{mara['id']}", {"action": "hold"}, 200)
        got = self.offer(cid)
        self.assertEqual([m["refused"] for m in got["moves"]],
                         ["you are voicing Mara Vell", "", "you are voicing Mara Vell"])
        self.assertIn("Leave out Mara Vell", self.asked()[-1]["content"])

    def test_the_same_move_twice_is_refused_once(self):
        cid, *_ = self.start()
        got = self.offer(cid, "A bell rings out on the water.\nOut on the water a bell rings.\nThe fog lifts from the pier.")
        self.assertEqual([m["refused"] for m in got["moves"]], ["", moves.SAME_AGAIN, ""])

    def test_a_line_that_crosses_with_a_minor_here_is_not_shown(self):
        cid, *_ = self.start()
        line = "The sailors have sex in the boathouse."
        with mock.patch.object(service.narrator, "minors_here", return_value=["Mara Vell"]):
            got = self.offer(cid, line + "\nA bell rings out on the water.")
            self.assertEqual([m["text"] for m in got["moves"]], ["A bell rings out on the water."])
            self.assertIn(minors.RULE_START, self.asked()[-1]["content"])
            asked = len(self.model.prompts)
            self.assertEqual(self.offer(cid, input="They have sex.", status=400)["detail"], minors.REFUSED)
            self.assertEqual(len(self.model.prompts), asked)
        self.assertEqual(len(self.offer(cid, line)["moves"]), 1)

    def test_fewer_are_given_as_they_are_and_none_is_tried_once_more(self):
        cid, *_ = self.start()
        self.assertEqual(len(self.offer(cid, "Here are three moves:\n- The fog lifts from the pier.")["moves"]), 1)
        story = "The fog rolls in over the pier and the lanterns gutter one by one. " * 8
        for useless in ("", story, "Sure!"):
            asked = len(self.model.prompts)
            self.assertEqual(self.offer(cid, useless, status=400)["detail"], service.NO_MOVES)
            self.assertEqual(len(self.model.prompts), asked + 2)
        self.model.takes = [[""], [THREE]]
        self.assertEqual(len(self.offer(cid, None)["moves"]), 3)

    def test_how_a_model_writes_its_lines(self):
        long = "The harbour bell rings " + "again and " * 18 + "stops."
        got = moves.parse(f"**Moves:**\n\n1) [Mara Vell] shuts the door.\n* [Narrator] The bell rings twice.\n{long}\nA fourth thing happens.")
        self.assertEqual(got[:2], ["Mara Vell shuts the door.", "The bell rings twice."])
        self.assertEqual(len(got), 3)
        self.assertLessEqual(len(got[2]), moves.MOVE_CHARS + 1)

    def test_refused_while_a_turn_is_written_or_a_draft_is_open(self):
        cid, *_ = self.start()
        with service._Writing(open_tenant(self.root, "local"), cid):
            self.assertEqual(self.offer(cid, status=400)["detail"], service.ASSIST_BUSY)
        self.assertEqual(self.model.prompts, [])
        self.model.tokens = ["Gulls cry."]
        self.post(f"/campaigns/{cid}/turn", {"input": "I wave.", "draft": True}, 200)
        self.assertEqual(self.offer(cid, status=400)["detail"], DRAFT_OPEN)
        self.post("/campaigns/nope/moves", {"input": "x"}, 404)

    def test_a_model_that_is_down_or_slow(self):
        cid, *_ = self.start()
        self.model.fail = RuntimeError("backend down at 10.0.0.1")
        self.assertEqual(self.offer(cid, status=400)["detail"], "the model couldn't be asked: try again")

        async def slow(messages, params):
            await asyncio.sleep(1)
            yield "late"
        self.model.chat_generate_stream = slow
        with mock.patch.object(service, "ASSIST_TIMEOUT_S", 0.05):
            self.assertEqual(self.offer(cid, status=400)["detail"], "the model didn't answer in time: try again")

    def test_a_picked_move_is_a_drafts_direction(self):
        cid, *_ = self.start()
        move = self.offer(cid)["moves"][1]["text"]
        self.model.tokens = ["A bell rings."]
        r = self.post(f"/campaigns/{cid}/turn", {"input": "I wave.", "direction": move, "draft": True}, 200)
        self.assertEqual(events(r.text)[-1][1]["direction"], move)
        self.assertIn(move, self.asked()[-1]["content"])


if __name__ == "__main__":
    unittest.main()
