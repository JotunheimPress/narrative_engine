"""Member notes for everyone who was there (WHIMSY_PARITY_PLAN.md S-10; Whimsy #100, #115, #124):
in turns, by priority, cut at a sentence, condensed rather than evicted past the cap, not shown
what they remember, and read in capped calls. Ported from Whimsy's tests/test_member_notes.py.

    .venv/bin/python -m unittest campaign.tests.test_member_notes
"""
from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from campaign import memory as cm
from campaign.models import CastMember, Event, MemberNote
from campaign.tests.test_narrator import WREN
from campaign.tests.test_state_memory import _state


class Model:
    """Summary passes answer notes; member-note calls name who they were for; condense calls
    answer `condensed`."""

    def __init__(self, condensed="- Mara and Wren shared many evenings at the pier.", fail_for=()):
        self.condensed, self.fail_for, self.asked, self.prompts = condensed, fail_for, [], {}

    async def generate_answer_full(self, prompt, params):
        if prompt.startswith("These are the oldest notes"):
            self.asked.append("condense")
            return self.condensed, False
        return "- Things happened.\nWhere things stand: the pier.", False

    async def generate_answer(self, prompt, params):
        who = prompt.split(" will remember about ")[0].split("write what ")[-1]
        self.asked.append(who)
        self.prompts[who] = prompt
        if who in self.fail_for:
            raise RuntimeError("busy")
        return f"- {who} saw Wren on the pier."


def turns(n, present, start=0):
    evs = []
    for i in range(start, start + n):
        evs.append(Event(seq=2 * i + 1, type="player_action", payload={"text": f"I do thing {i}."}))
        evs.append(Event(seq=2 * i + 2, type="narration", payload={"text": f"Thing {i} happens.", "present": present}))
    return evs


def crowd():
    """Mara and Tom (side) plus a core AI, an associate and two ephemerals."""
    st, _ = _state()
    for mid, name, tier in (("c", "Cora", "core"), ("a", "Abe", "associate"),
                            ("e1", "Eel", "ephemeral"), ("e2", "Edda", "ephemeral")):
        st.cast[mid] = CastMember(id=mid, display_name=name, tier=tier, presence="present")
    return st


def full(n=12, user=()):
    return [MemberNote(text=f"Old note {i} about the pier and the lantern.", origin="user" if i in user else "auto")
            for i in range(n)]


def compute(model, st, evs, tokens=8192):
    return asyncio.run(cm.compute(model, st, evs, WREN, tokens))


class Notes(unittest.TestCase):
    def test_notes_are_cut_at_a_sentence_or_word(self):
        self.assertEqual(cm.trim_note("Short."), "Short.")
        out = cm.trim_note("Mara told Wren about the debt. " * 9 + "Then she clearly intrigued everyone at the table")
        self.assertTrue(len(out) <= cm.NOTE_CHARS and out.endswith("debt."))
        out = cm.trim_note(("word " * 80).strip())
        self.assertTrue(out.endswith("word…") and len(out) <= cm.NOTE_CHARS + 1)

    def test_the_core_ai_goes_first_then_by_tier_and_the_rest_catch_up_later(self):
        st = crowd()
        ids = ["c", "mara", "tom", "a", "e1", "e2"]
        evs = turns(12, ids)
        model = Model()
        fold = compute(model, st, evs)
        self.assertEqual(model.asked, ["Cora", "Mara Vell", "Old Tom", "Abe"])
        self.assertEqual(set(fold.covered), {"c", "mara", "tom", "a"})
        self.assertEqual(fold.backlog, {"e1": 0, "e2": 0})
        self.assertTrue(cm.apply_fold(st, fold, evs))
        self.assertEqual((st.notes_through["c"], st.notes_through["e1"]), (fold.through, 0))

        more = evs + turns(12, ids, start=12)                              # twelve more turns
        model = Model()
        compute(model, st, more)
        self.assertEqual(model.asked[:2], ["Cora", "Mara Vell"])          # still by tier...
        st.cast["c"].tier = "side"                                         # ...so with fewer ahead of them,
        st.cast["mara"].status = st.cast["tom"].status = "archived"
        model = Model()
        fold3 = compute(model, st, more)
        self.assertIn("Eel", model.asked)                                  # the ephemerals catch up,
        self.assertEqual(fold3.covered["e1"], fold3.through)               # from where they were left
        self.assertIn("Thing 0 happens.", model.prompts["Eel"])

    def test_a_member_present_for_fewer_turns_still_gets_notes(self):
        # The plan's check: three others more involved, and she is still noted (it used to be the top 3).
        st = crowd()
        for mid in ("c", "a", "e1", "e2"):
            st.cast[mid].status = "archived"
        st.cast["jory"] = CastMember(id="jory", display_name="Jory Pike", tier="side")
        st.cast["nell"] = CastMember(id="nell", display_name="Nell", tier="side")
        evs = turns(12, ["mara", "tom", "jory"])
        for e in evs[:10]:                                                 # 5 of the 6 turns folded
            if e.type == "narration":
                e.payload["present"] = e.payload["present"] + ["nell"]
        fold = compute(Model(), st, evs)
        self.assertIn("nell", fold.covered)

    def test_a_failed_call_leaves_the_member_to_catch_up(self):
        st = crowd()
        evs = turns(12, ["mara", "tom"])
        fold = compute(Model(fail_for=("Old Tom",)), st, evs)
        self.assertIn("mara", fold.covered)
        self.assertNotIn("tom", fold.covered)
        self.assertEqual(fold.backlog["tom"], 0)

    def test_a_long_backlog_is_noted_oldest_part_first(self):
        st = crowd()
        evs = turns(12, ["mara"])
        with mock.patch.object(cm, "fold_budget", lambda tokens: 120):
            fold = compute(Model(), st, evs)
        self.assertTrue(0 < fold.covered["mara"] < fold.through)

    def test_past_the_cap_the_oldest_auto_notes_are_condensed(self):
        st = crowd()
        st.memories["mara"] = full(user=(1,))
        evs = turns(12, ["mara"])
        model = Model()
        fold = compute(model, st, evs)
        self.assertIn("condense", model.asked)
        self.assertTrue(cm.apply_fold(st, fold, evs))
        texts = [n.text for n in st.memories["mara"]]
        self.assertEqual(texts[0], "Old note 1 about the pier and the lantern.")   # hand-written: kept
        self.assertEqual(texts[1], "Mara and Wren shared many evenings at the pier.")
        self.assertEqual(texts[-1], "Mara Vell saw Wren on the pier.")
        self.assertEqual(len(texts), 1 + 1 + cm.CONDENSE_KEEP)

    def test_a_bad_condense_falls_back_to_eviction(self):
        st = crowd()
        st.memories["mara"] = full()
        evs = turns(12, ["mara"])
        fold = compute(Model(condensed='[Mara Vell] Mara goes on.\n[Mara Vell] "Yes."'), st, evs)
        self.assertNotIn("mara", fold.condensed)
        cm.apply_fold(st, fold, evs)
        self.assertEqual(len(st.memories["mara"]), cm.NOTES_CAP)

    def test_a_condense_that_isnt_shorter_is_refused(self):
        old = full(8)                                                       # two to condense
        line = "- Mara and Wren walked the whole length of the pier together, talking of lanterns, debts and the sea."
        out = asyncio.run(cm.condense_notes(Model(condensed=line), old, "Mara Vell", "Wren"))
        self.assertIsNone(out)
        out = asyncio.run(cm.condense_notes(Model(condensed="- Mara and Wren talked."), old, "Mara Vell", "Wren"))
        self.assertEqual([n.text for n in out][0], "Mara and Wren talked.")

    def test_notes_edited_meanwhile_are_not_overwritten_by_a_condense(self):
        st = crowd()
        st.memories["mara"] = full()
        evs = turns(12, ["mara"])
        fold = compute(Model(), st, evs)
        st.memories["mara"] = st.memories["mara"][:5]                      # the player deleted some
        cm.apply_fold(st, fold, evs)
        self.assertEqual([n.text for n in st.memories["mara"]][-1], "Mara Vell saw Wren on the pier.")
        self.assertEqual(len(st.memories["mara"]), 6)

    def test_someone_only_talked_about_gets_no_notes(self):
        st = crowd()
        evs = turns(12, ["mara"])
        for e in evs:
            if e.type == "narration":
                e.payload["text"] += " Wren mentions Old Tom, far away."
        fold = compute(Model(), st, evs)
        self.assertIn("mara", fold.covered)
        self.assertNotIn("tom", fold.covered)
        self.assertNotIn("tom", fold.backlog)

    def test_the_notes_pass_isnt_shown_what_they_remember_and_repeats_are_dropped_in_code(self):
        from muninn import embeddings
        st, _ = _state()
        st.memories["mara"] = [MemberNote(text="Wren paid Mara's debt.")]

        class Repeats(Model):
            async def generate_answer(self, prompt, params):
                self.asked.append(prompt)
                return "- Wren paid Mara's debt.\n- Wren promised to come back.\n- Wren promised to come back."
        model = Repeats()
        with mock.patch.object(embeddings, "available", lambda: False):   # exact repeats only, here
            fold = compute(model, st, turns(12, ["mara"]))
        self.assertNotIn("Wren paid Mara's debt", model.asked[0])
        self.assertEqual([n.text for n in fold.notes["mara"]], ["Wren promised to come back."])

    def test_the_transcript_comes_first_so_members_who_saw_the_same_turns_share_it(self):
        st = crowd()
        model = Model()
        compute(model, st, turns(12, ["mara", "tom"]))
        mara, tom = model.prompts["Mara Vell"], model.prompts["Old Tom"]
        self.assertTrue(mara.startswith("Events:\n") and tom.startswith("Events:\n"))
        head = mara.split("\n\nFrom the events above")[0]
        self.assertTrue(tom.startswith(head))
        self.assertTrue(mara.rstrip().endswith("What Mara Vell remembers:"))

    def test_one_notes_call_reads_at_most_notes_call_chars(self):
        st = crowd()
        with mock.patch.object(cm, "NOTES_CALL_CHARS", 120):              # the fold budget stays large
            fold = compute(Model(), st, turns(12, ["mara"]), 32768)
        self.assertTrue(0 < fold.covered["mara"] < fold.through)           # a side character: oldest first

    def test_a_minor_characters_long_backlog_keeps_only_the_newest_part(self):
        st = crowd()
        for mid in ("mara", "tom", "c", "a"):
            st.cast[mid].status = "archived"
        model = Model()
        with mock.patch.object(cm, "NOTES_CALL_CHARS", 120):
            fold = compute(model, st, turns(12, ["e1"]))
        self.assertEqual(fold.covered["e1"], fold.through)                 # the rest is skipped, not owed
        self.assertIn("Thing 5 happens.", model.prompts["Eel"])
        self.assertNotIn("Thing 0 happens.", model.prompts["Eel"])

    def test_a_state_saved_before_notes_through_loads(self):
        from campaign.models import WorldState
        st = WorldState.model_validate({"location": "The pier"})
        self.assertEqual(st.notes_through, {})


if __name__ == "__main__":
    unittest.main()
