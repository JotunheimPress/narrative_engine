"""A turn's samplers (WHIMSY_PARITY_PLAN.md S-3), ported from Whimsy's tests/test_campaign_samplers.py
(#113, #129) and tests/test_dry_breakers.py (#93): no token penalty, DRY only on longer repeats in
recent story, the cast's name words as DRY breakers, and group words that aren't anyone's name.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import unittest

from muninn import context

from campaign import cast, narrator as cp, service
from campaign.tests.test_api import ApiBase, events
from campaign.tests.test_state_memory import _state


def _msg(role, tokens):
    return {"role": role, "content": "x" * (tokens * 4)}


class DryWindow(unittest.TestCase):
    def test_dry_reaches_past_the_scene_into_the_newest_turns(self):
        msgs = [_msg("system", 3000), _msg("user", 40), _msg("assistant", 600), _msg("user", 40),
                _msg("assistant", 600), _msg("system", 4000), _msg("user", 10)]
        tail = sum(context.message_tokens(m) for m in msgs[5:])
        self.assertEqual(cp.dry_window(msgs), tail + cp.TURN_DRY_LAST_N)

    def test_dry_reach_doesnt_grow_with_the_story_behind_it(self):
        recent = [_msg("assistant", 600), _msg("system", 4000), _msg("user", 10)]
        self.assertEqual(cp.dry_window([_msg("user", 9000)] + recent), cp.dry_window(recent))

    def test_a_prompt_with_no_narration_yet_keeps_the_plain_window(self):
        self.assertEqual(cp.dry_window([_msg("system", 5000), _msg("user", 10)]), cp.TURN_DRY_LAST_N)

    def test_the_breakers_are_the_standard_ones_the_brackets_and_name_words(self):
        got = cp.dry_breakers(["Hermione Jean Granger", 'Ginevra Molly "Ginny" Weasley', "", "Hermione"])
        self.assertEqual(got[:6], ["\n", ":", "\"", "*", "[", "]"])
        self.assertEqual(got[6:], ["Hermione", "Jean", "Granger", "Ginevra", "Molly", "Ginny", "Weasley"])
        many = ["".join(chr(97 + (i // 26 ** k) % 26) for k in range(3)).title() for i in range(300)]
        self.assertEqual(len(cp.dry_breakers(many)), 128)                  # KoboldCPP keeps 128


class GroupWords(unittest.TestCase):
    def test_house_isnt_a_name(self):
        st, _ = _state()
        elves = cast.add_ephemeral(st, "House Elves", "They bow.")
        for text in ("the house-elf rights campaign", "House Halden rises", "Gryffindor house cheers"):
            self.assertNotIn(elves.id, cast.mentioned(st, text), text)
        self.assertIn(elves.id, cast.mentioned(st, "The House Elves bow again."))
        self.assertIn("mara", cast.mentioned(st, "Mara waves."))         # first names still count


class TurnParams(ApiBase):
    def test_a_turn_sends_no_token_penalty_recent_dry_and_the_cast_names(self):
        cid, *_ = self.start()
        self.model.tokens = ['[Mara Vell] "Again?"']
        for text in ("I knock.", "I knock again."):
            events(self.post(f"/campaigns/{cid}/turn", {"input": text}, 200).text)
        messages, p = self.model.prompts[-1]
        self.assertEqual(p["rep_pen"], 1.0)
        self.assertEqual((p["dry_penalty_last_n"], p["dry_allowed_length"]), (cp.dry_window(messages), 3))
        self.assertGreater(p["dry_multiplier"], 0)                       # DRY still on, for re-used lines
        last = max(i for i, m in enumerate(messages) if m["role"] == "assistant")
        self.assertGreaterEqual(p["dry_penalty_last_n"], sum(context.message_tokens(m) for m in messages[last:]))
        br = p["dry_sequence_breakers"]
        self.assertEqual(br[:6], cp.DRY_BREAKERS)
        self.assertLessEqual({"Mara", "Vell", "Old", "Tom", "Wren"}, set(br))
        self.assertEqual(br[6], "Wren")                                   # the player's first

    def test_the_players_helpers_have_no_token_penalty_and_no_dry(self):
        cid, *_ = self.start()
        self.model.tokens = ["Wave.\nWait.\nLeave."]
        self.post(f"/campaigns/{cid}/assist", {"kind": "suggest"}, 200)
        _, p = self.model.prompts[-1]
        self.assertEqual(p["rep_pen"], 1.0)
        self.assertNotIn("dry_multiplier", p)
        self.assertEqual(p, {**service.ASSIST_PARAMS, "max_tokens": 160})


if __name__ == "__main__":
    unittest.main()
