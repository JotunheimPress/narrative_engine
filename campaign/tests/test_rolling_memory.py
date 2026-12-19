"""The rolling story summary (WHIMSY_PARITY_PLAN.md S-1), ported from Whimsy's
tests/test_campaign_summary_story.py (#94, #97), tests/test_fold_drive.py (#138) and
tests/test_grounded_notes.py (#104):

- a pass that carries on the story instead of summarising folds nothing;
- new notes roll onto the old, and a refused later pass keeps what earlier ones folded;
- a turn too long for one pass folds whole or not at all;
- notes naming someone the story never mentioned are dropped.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import asyncio
import re
import unittest
from unittest import mock

from campaign import memory as cm
from campaign.tests.test_narrator import WREN
from campaign.tests.test_state_memory import _campaign_turns, _ev, _state

BUDGET = 120
LONG = " ".join(f"word{i}" for i in range(60))       # ~400 characters: four pieces at BUDGET


def _between(prompt: str, head: str, tail: str) -> str:
    return prompt.split(head, 1)[1].split(tail, 1)[0]


def _markers(text: str) -> str:
    return " and ".join(re.findall(r"\b(word\d+)\b", text)) or "nothing"


class _Continues:
    """The broken model: answers the summary ask by carrying on the story."""
    async def generate_answer_full(self, prompt, params):
        return ("Narration: [Mara Vell] Mara turns toward the harbour.\n\n"
                "[Mara Vell] \"The tide is turning,\" she says.\n\n"
                "Wren: I follow her."), False

    async def generate_answer(self, prompt, params):
        return "- Wren asked about the lantern."


class _Rolling:
    """Notes for whichever turns the pass was given; records the prompts."""
    def __init__(self, refuse_after=None):
        self.seen, self.refuse_after = [], refuse_after

    async def generate_answer_full(self, prompt, params):
        self.seen.append((prompt, params))
        if self.refuse_after is not None and len(self.seen) > self.refuse_after:
            return "Narration: [Mara Vell] Mara goes on talking.\nWren: I listen.", False
        n = len(self.seen)
        return f"- Pass {n} happened.\nWhere things stand: after pass {n}.", False

    async def generate_answer(self, prompt, params):
        return "NONE"


class _Split:
    def __init__(self, refuse: str = ""):
        self.refuse, self.transcripts = refuse, []

    async def generate_answer_full(self, prompt, params):
        t = _between(prompt, "New events:\n", "\n\nNotes for the new events:")
        self.transcripts.append(t)
        if self.refuse and self.refuse in t:
            return "", False
        return f"- Wren saw {_markers(t)}.\nWhere things stand: Wren is on the pier.", False

    async def generate_answer(self, prompt, params):
        return "NONE"


class _Strangers:
    async def generate_answer_full(self, prompt, params):
        return ("- Wren met Draco Malfoy at the pier.\n- Wren paid Mara Vell the debt.\n"
                "Where things stand: the pier."), False

    async def generate_answer(self, prompt, params):
        return ""


def _long_campaign(first: str):
    evs = []
    for i in range(12):
        evs.append(_ev(2 * i + 1, "player_action", first if i == 0 else f"I do thing {i}."))
        evs.append(_ev(2 * i + 2, "narration", f"Thing {i} happens.", present=("mara",)))
    return evs


def fold(model, evs, st=None, persona=WREN):
    st = st or _state()[0]
    return asyncio.run(cm.compute(model, st, evs, persona, 8192))


class RollingSummary(unittest.TestCase):
    def test_story_shaped_passes_are_told_from_notes(self):
        broken = ("*Narration:* The Great Hall returns to its usual dinner atmosphere.\n\n"
                  "[Draconia Lucinda Malfoy] Draconia remains standing at the Slytherin table.\n\n"
                  "[Draconia Lucinda Malfoy] \"Haldon,\" she murmurs.\n\n"
                  "[Wren] I stand and walk over.\nWhere things stand: Wren is in the Great Hall.")
        self.assertTrue(cm.reads_as_story(broken, "Wren"))
        self.assertTrue(cm.reads_as_story("Wren: *I smile* Competition?\nNarration: [Mara] Mara nods.", "Wren"))
        notes = ("- Wren arrived by ferry\n- Mara warned Wren the boat leaves at midnight\n"
                 "- Draconia said \"Haldon\" under her breath\nWhere things stand: Wren is on the pier.")
        self.assertFalse(cm.reads_as_story(notes, "Wren"))
        self.assertFalse(cm.reads_as_story("", "Wren"))

    def test_a_pass_that_carries_on_the_story_folds_nothing(self):
        st, _ = _state()
        st.session_summary, st.summary_through = "- Wren arrived by ferry.", 0
        self.assertIsNone(fold(_Continues(), _campaign_turns(12), st))
        self.assertEqual((st.session_summary, st.summary_through), ("- Wren arrived by ferry.", 0))

    def test_the_summary_rolls_new_notes_onto_the_old(self):
        st, _ = _state()
        st.session_summary = "- Wren arrived by ferry.\nWhere things stand: the ferry."
        fake = _Rolling()
        out = fold(fake, _campaign_turns(12), st)
        prompt, params = fake.seen[0]
        self.assertIn("Write notes for the NEW events only", prompt)
        self.assertIn("Notes so far:\n- Wren arrived by ferry.\n\nNew events:", prompt)
        self.assertEqual(params["max_length"], cm.SUMMARY_MAX_TOKENS)
        self.assertEqual(out.summary, "- Wren arrived by ferry.\n- Pass 1 happened.\nWhere things stand: after pass 1.")

    def test_a_refused_later_pass_keeps_what_the_earlier_ones_folded(self):
        evs = _campaign_turns(12)
        fake = _Rolling(refuse_after=1)
        with mock.patch.object(cm, "fold_budget", lambda tokens: 100):        # several passes
            out = fold(fake, evs)
        self.assertEqual(len(fake.seen), 2)                                    # the second was story: stop
        self.assertEqual(out.summary.splitlines(), ["- Pass 1 happened.", "Where things stand: after pass 1."])
        self.assertTrue(0 < out.through < 12)
        self.assertEqual(set(out.event_ids), {e.id for e in evs if e.seq <= out.through})

    def test_the_summary_budget_is_a_share_of_the_window(self):
        self.assertEqual(cm.summary_budget(4096), cm.SUMMARY_MIN_TOKENS)
        self.assertEqual(cm.summary_budget(32768), int(32768 * cm.SUMMARY_SHARE))


class WholeTurns(unittest.TestCase):
    def test_a_split_first_turn_refused_part_way_is_not_marked_folded(self):
        model = _Split(refuse="word30")
        with mock.patch.object(cm, "fold_budget", lambda _ctx: BUDGET):
            self.assertIsNone(fold(model, _long_campaign(LONG)))
        self.assertTrue(any("word0" in t for t in model.transcripts))

    def test_a_split_first_turn_folds_whole(self):
        model = _Split()
        with mock.patch.object(cm, "fold_budget", lambda _ctx: BUDGET):
            out = fold(model, _long_campaign(LONG))
        self.assertEqual(out.through, 12)
        pieces = [t for t in model.transcripts if "word" in t]
        self.assertGreater(len(pieces), 2)
        self.assertTrue(all(p.startswith("Wren (continued): ") for p in pieces[1:]))
        self.assertTrue(all(len(t) <= BUDGET for t in model.transcripts))

    def test_a_turn_refused_after_others_landed_marks_only_those(self):
        evs = _long_campaign("I do thing 0.")
        evs[6] = _ev(7, "player_action", LONG)                                 # the fourth turn
        with mock.patch.object(cm, "fold_budget", lambda _ctx: BUDGET):
            out = fold(_Split(refuse="word30"), evs)
        self.assertEqual(out.through, 6)
        self.assertNotIn("word", out.summary)


class Grounded(unittest.TestCase):
    def test_strangers_are_dropped_from_the_summary(self):
        out = fold(_Strangers(), _campaign_turns(12, present=("mara",)))
        self.assertNotIn("Draco", out.summary)
        self.assertIn("- Wren paid Mara Vell the debt.", out.summary)

    def test_the_players_own_text_may_name_people(self):
        st, _ = _state()
        persona = WREN.model_copy(update={"description": "Raised by her aunt Nimue on the coast."})
        self.assertIn("Nimue", " ".join(cm.known_names(st, persona)))

        class Aunt(_Strangers):
            async def generate_answer_full(self, prompt, params):
                return "- Wren wrote to her aunt Nimue.\nWhere things stand: the pier.", False
        self.assertIn("Nimue", fold(Aunt(), _campaign_turns(12), st, persona).summary)
        self.assertNotIn("Nimue", fold(Aunt(), _campaign_turns(12), _state()[0], WREN).summary)


class Condensing(unittest.TestCase):
    def test_a_summary_past_its_budget_condenses_its_oldest_notes(self):
        st, _ = _state()
        st.session_summary = "\n".join(f"- Old note number {i} about the harbour and its lanterns."
                                        for i in range(200)) + "\nWhere things stand: the pier."
        asked = []

        class Model(_Rolling):
            async def generate_answer_full(self, prompt, params):
                asked.append(prompt)
                if prompt.startswith("These are the oldest notes"):
                    return "- The harbour's lanterns were old news.", False
                return await super().generate_answer_full(prompt, params)
        out = fold(Model(), _campaign_turns(12), st)
        self.assertTrue(any(p.startswith("These are the oldest notes") for p in asked))
        self.assertIn("- The harbour's lanterns were old news.", out.summary)
        self.assertLess(len(out.summary), len(st.session_summary))


if __name__ == "__main__":
    unittest.main()
