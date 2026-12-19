"""Guard my character sees the player's action (WHIMSY_PARITY_PLAN.md S-7). Ported from Whimsy's
tests/test_guard_candidates.py (#130) and the KoboldCPP half of tests/test_guard_fortuna.py (#127):
Fortuna stays out of campaign turns here (D-7).

    .venv/bin/python -m unittest campaign.tests.test_guard
"""
from __future__ import annotations

import asyncio
import unittest

from campaign import guard
from campaign.models import PlayerCharacter
from campaign.tests.test_narrator import TurnsBase

ELI = PlayerCharacter(name="Eli", pronouns="he/him")
BRIAN = PlayerCharacter(name="Brian Merlin Halden", pronouns="he/him")
SHE = "she/her"                                     # Mara writes: her "she" isn't Eli's "he"
REPLY = ('*Hermione slides the book over.* "Read this," she says. Brian reads it and '
         'nods slowly.\n\nShe waits, tapping the table.')
ACTION = "*I pick up the book and read it.*"


class Model:
    def __init__(self, answer="3 NO"):
        self.answer, self.prompts = answer, []

    async def generate_answer(self, prompt, params):
        self.prompts.append(prompt)
        return self.answer


class Candidates(unittest.TestCase):
    def test_sentences_where_the_player_is_made_to_act_are_still_judged(self):
        for text, want in (
                ("*Mara slides the map across the table.* Eli studies it and nods slowly.", [2]),
                ("Eli grabs the lantern and bolts for the door. Mara swears under her breath.", [1]),
                ("You decide to trust her, at least for now.", [1]),
                ("Mara brushes her fingers along Eli's arm. He shivers at the touch.", [2]),
                ('"Wait by the door," Mara tells Eli. Eli waits by the door, arms crossed.', [1, 2]),
                ("Eli feels a chill run down his spine as the candles gutter.", [1]),
                ("Eli can hear the rain hammering the roof.", [1]),
                ("The lock clicks open under Eli's touch. Mara grins.", [1]),
                ("You step back, startled, as the door bursts open. Mara draws her knife.", [1])):
            with self.subTest(text=text):
                self.assertEqual(guard.guard_candidates(text, ELI, SHE), want)

    def test_a_player_who_is_only_looked_at_or_mentioned_is_not_judged(self):
        for sentence in ("His green eyes flick toward where Hermione had disappeared moments ago, then back to Brian.",
                         "Ron's jaw tightens as he meets Brian's gaze.",
                         "But there's something in Brian's vulnerable admission that makes his posture relax.",
                         "The hall is silent except for the chirping of Brian's sparrow.",
                         "Hermione's eyes light up at Brian's words."):
            with self.subTest(sentence=sentence):
                self.assertEqual(guard.guard_candidates(sentence, BRIAN), [])

    def test_he_is_not_the_player_when_the_player_is_his_object(self):
        self.assertEqual(guard.guard_candidates("Harry nods at Brian. He glances toward the stairs, then back at Brian.",
                                                BRIAN), [])

    def test_he_still_carries_over_from_a_sentence_about_the_player(self):
        self.assertEqual(guard.guard_candidates("Mara takes Eli's arm. He flinches.", ELI, SHE), [2])

    def test_he_after_an_opening_phrase_still_carries_over(self):
        # #134: "As his carriage rattles across the lake, he can feel the weight of his mission" was never judged.
        for text, want in (("Mara takes Eli's arm. Behind her, he can hear the rain.", [2]),
                           ("Eli steps down. As the doors open, he feels the hall go quiet.", [1, 2]),
                           ("Mara takes Eli's arm. Old Tom laughs. As ever, he shakes his head.", []),
                           ('Mara takes Eli\'s arm. "Come, he said, come," she whispers.', [])):
            with self.subTest(text=text):
                self.assertEqual(guard.guard_candidates(text, ELI, SHE), want)

    def test_he_carries_over_one_sentence_about_no_one_and_one_paragraph_break(self):
        # #138: "He reaches the staff table" (after a sentence about the hall) and "he recognizes the famous
        # face" (after a paragraph break) were never judged.
        for text, want in (("Eli nods. The stones watch. He steps in.", [1, 3]),
                           ("Eli nods.\n\nHe steps in.", [1, 2]),
                           ("Eli nods. The stones watch.\n\nHe steps in.", [1, 3]),
                           ("Eli nods.\n\nHe sits. He waits.", [1, 2, 3])):
            with self.subTest(text=text):
                self.assertEqual(guard.guard_candidates(text, ELI, SHE), want)

    def test_he_does_not_carry_past_someone_else_or_further(self):
        for text, want in (("Eli nods. A guard yawns. He turns.", [1]),
                           ("Eli nods. Rain falls. Wind blows. He turns.", [1]),
                           ("Eli nods.\n\nThe stones watch. He steps in.", [1]),
                           ("Eli nods.\n\nRain.\n\nHe steps in.", [1])):
            with self.subTest(text=text):
                self.assertEqual(guard.guard_candidates(text, ELI, SHE), want)

    def test_a_sentence_about_someone_else_is_never_quiet(self):
        # The review of #138: a name opening it, a possessive, a person word not listed, a person-like ending,
        # a line that is only dialogue.
        for mid in ("Marcus frowns.", "The guard's eyes narrow.", "The bartender wipes a glass.",
                    "The lantern-keeper waits.", '"Stay right there."', "Fog presses in."):
            with self.subTest(mid=mid):
                self.assertEqual(guard.guard_candidates(f"Eli nods. {mid} He turns.", ELI, SHE), [1])

    def test_without_carry_it_is_the_rule_before_138(self):
        self.assertEqual(guard.guard_candidates("Eli nods. The stones watch. He steps in.", ELI, SHE, carry=False),
                         [1])
        self.assertEqual(guard.guard_candidates("Eli nods.\n\nHe steps in.", ELI, SHE, carry=False), [1])

    def test_retelling_the_players_action_is_not_judged(self):
        action = "*I shake my head at my mother and tap into the mana battery*"
        for s in ("Vivienne laughs as Brian shakes his head at his mother, smiling.",
                  "Hermione gasps as Brian taps into the mana battery she made."):
            with self.subTest(s=s):
                self.assertEqual(guard.guard_candidates(s, BRIAN, action=action), [])
                self.assertEqual(guard.guard_candidates(s, BRIAN), [1])

    def test_adding_to_the_players_action_is_still_judged(self):
        s = "Brian shakes his head and storms out, swearing revenge on everyone."
        self.assertEqual(guard.guard_candidates(s, BRIAN, action="*I shake my head*"), [1])

    def test_a_retold_action_never_reaches_the_judge(self):
        model = Model()
        got = asyncio.run(guard.guard_sentences(model, "Hermione gasps as Brian taps into the mana battery.", BRIAN,
                                                action="I tap into the mana battery"))
        self.assertEqual((got, model.prompts), (set(), []))


class Prompt(unittest.TestCase):
    def test_the_judge_is_told_the_action_and_that_retelling_it_is_allowed(self):
        model = Model()
        asyncio.run(guard.guard_sentences(model, REPLY, BRIAN, action=ACTION))
        p = model.prompts[0]
        self.assertLess(p.index(ACTION), p.index("[3] Brian reads it"))
        self.assertIn("beyond what Brian Merlin Halden's player already wrote", p)
        self.assertIn("or it only retells what Brian Merlin Halden's player already wrote", p)

    def test_no_action_leaves_the_prompt_as_it_was(self):
        for blank in ("", "  \n "):
            self.assertEqual(guard.build_guard_prompt(REPLY, BRIAN, [3], action=blank),
                             guard.build_guard_prompt(REPLY, BRIAN, [3]))
            self.assertNotIn("already", guard.build_guard_prompt(REPLY, BRIAN, [3], action=blank))

    def test_going_further_than_the_action_is_named_a_yes(self):
        # #138: "I walk forward" was taken to cover "He reaches the staff table".
        p = guard.build_guard_prompt(REPLY, BRIAN, [3], action=ACTION)
        self.assertIn("taking Brian Merlin Halden further than that is a YES", p)
        self.assertLess(p.index("further than that"), p.index("or NO if"))
        self.assertNotIn("further than that", guard.build_guard_prompt(REPLY, BRIAN, [3]))

    def test_going_further_is_not_named_when_small_actions_are_allowed(self):
        free = PlayerCharacter(name="Eli", pronouns="he/him", control={"actions": True})
        prompt = guard.build_guard_prompt("Eli sits down.", free, [1], action="I walk forward")
        self.assertNotIn("goes further", prompt)
        self.assertIn("beyond what Eli's player already wrote", prompt)

    def test_fortunas_criteria_keep_the_wording_they_were_measured_on(self):
        from chat import guard as chat_guard
        _, _, yes, _ = chat_guard._rules("the narrator", ELI, "I walk forward")
        self.assertNotIn("goes further", yes)

    def test_knowing_is_a_yes_and_only_seeing_a_no_unless_thoughts_are_allowed(self):
        # #138: "he recognizes the famous face" was kept; seeing what is there must stay NO.
        p = guard.build_guard_prompt(REPLY, BRIAN, [3])
        yes, no = p.split("or NO if")
        self.assertIn("recognises or realises something (who someone is", yes)
        self.assertIn("only sees, hears or notices what is around them", no)
        free = BRIAN.model_copy(update={"control": BRIAN.control.model_copy(update={"thoughts": True})})
        p = guard.build_guard_prompt(REPLY, free, [3])
        self.assertNotIn("recognises", p)
        self.assertNotIn("only sees, hears", p)

    def test_a_long_action_is_capped_and_put_on_one_line(self):
        block, _, _ = guard.guard_action_terms("a\n\nb " + "x" * 5000, "Brian")
        said = block.split("already decided:\n\n")[1].rstrip("\n")
        self.assertTrue(said.startswith("a b x"))
        self.assertEqual(len(said), guard.GUARD_ACTION_CHARS)

    def test_the_campaigns_switch_decides_not_the_player_characters(self):
        # #134: the player character's guard (Whimsy: "in new chats") turned a campaign's guard off.
        seg = [{"member_id": "", "speaker": "", "text": "Brian decides to leave."}]
        lax = BRIAN.model_copy(update={"guard": False})
        out, tidied = asyncio.run(guard.guard_segments(Model("1 YES"), seg, lax))
        self.assertTrue(tidied)
        self.assertEqual(out, seg)                                                 # nothing left: kept
        seg2 = [{"member_id": "", "speaker": "", "text": "Rain falls. Brian decides to leave."}]
        out, _ = asyncio.run(guard.guard_segments(Model("2 YES"), seg2, lax))
        self.assertEqual(out[0]["text"], "Rain falls.")
        model = Model("2 YES")
        out, tidied = asyncio.run(guard.guard_segments(model, seg2, lax, judge=False))
        self.assertEqual((out, tidied, model.prompts), (seg2, False, []))       # the campaign's switch off

    def test_guard_segments_passes_the_action_on(self):
        model = Model("1 NO")
        seg = [{"member_id": "m", "speaker": "Hermione", "text": "Brian reads it and nods slowly."}]
        asyncio.run(guard.guard_segments(model, seg, BRIAN, action=ACTION))
        self.assertIn(ACTION, model.prompts[0])


class Turns(TurnsBase):
    def test_a_turn_gives_the_guard_the_players_action(self):
        # Retelling alone would never reach the judge; this sentence adds the run for the shed.
        self.model.tokens = ["Rain starts. Wren pulls her hood up and runs for the shed."]
        self.model.guard_answer = "2 NO"
        self.turn("I pull my hood up and knock again.\n((make it cold))")
        self.assertIn("already decided:\n\nI pull my hood up and knock again.\n\n", self.model.guard_prompts[0])
        self.assertNotIn("make it cold", self.model.guard_prompts[0])     # the note isn't the action


if __name__ == "__main__":
    unittest.main()
