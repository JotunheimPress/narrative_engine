"""Worn lines and replayed moments. A turn that repeats a sentence of an earlier one loses that sentence and
stands; only one that plays an earlier moment again is written once more. Someone in the scene who has become
scenery (the raven who tilts its head every turn) is left out of the next turn.

    .venv/bin/python -m unittest campaign.tests.test_copied_lines
"""
from __future__ import annotations

import unittest

from campaign import narrator as cp, scene_habits as sh, state as cs
from campaign.models import CastMember, Event, PlayerCharacter, WorldState
from campaign.scene_limits import TurnLimits
from campaign.tests.test_narrator import TurnsBase

RAVEN = "The raven on Brian's shoulder\u2014Soot\u2014ruffles its wings slowly, those black eyes following the whole discussion without a sound."
NEW = ("Rain starts against the tall windows and the candles gutter. Someone at the far table laughs too loudly. "
       "Plates of toast arrive, and the smell of coffee follows them down the hall. A first-year drops a goblet and "
       "goes scarlet. Two owls quarrel over a crust above the teachers, scattering feathers into the porridge. "
       "The doors bang open on a gust of wet air.")


def seg(speaker, mid, text):
    return {"speaker": speaker, "member_id": mid, "text": text}


def state():
    st = WorldState(location="Great Hall")
    for mid, name, role in (("p", "Brian Halden", "player"), ("c", "Soot", "npc"), ("h", "Tomas Reed", "npc"),
                            ("g", "Greta Lowe", "npc")):
        st.cast[mid] = CastMember(id=mid, display_name=name, tier="side", role=role, presence="present")
    return st


def told(*segments):
    return Event(type="narration", source="model", payload={"text": "", "segments": list(segments)})


class CutCopies(unittest.TestCase):
    def cut(self, segments, *earlier):
        return cp.cut_copies(segments, list(earlier), state())

    def test_a_worn_line_goes_and_the_rest_stands(self):
        got = self.cut([seg("", "", f"{NEW} {RAVEN}")], f"Something else. {RAVEN}")
        self.assertEqual((got.segments[0]["text"], got.sentences, got.replay), (NEW, [RAVEN], False))

    def test_a_paragraph_that_is_only_the_worn_line_goes_whole(self):
        got = self.cut([seg("", "", NEW), seg("Soot", "c", RAVEN)], f"[Soot] {RAVEN}")
        self.assertEqual([s["text"] for s in got.segments], [NEW])

    def test_a_mostly_new_sentence_stays(self):
        old = "Tomas looks from Brian to Greta and back with his fork held in the air."
        new = ("Tomas looks from Brian to Greta and back with his fork held loosely, then grins, puts it down and "
               "asks whether anybody has finished the history essay that is due before lunch today.")
        got = self.cut([seg("Tomas", "h", new)], old)
        self.assertEqual((got.segments[0]["text"], got.sentences, got.replay), (new, [], False))

    def test_a_spoken_line_is_never_cut_in_half(self):
        quote = ('"I am not cross-examining him at all, Edmund, I am being thorough in a scholarly way. '
                 'You would see how far apart those are if you listened. Now finish your soup."')
        old = "I am not cross-examining him at all, Edmund, I am being thorough in a scholarly way."
        for earlier in (old, quote):
            text = self.cut([seg("Greta", "g", f"{NEW} {quote} She turns a page.")], earlier).segments[0]["text"]
            self.assertEqual(text.count('"') % 2, 0, earlier)
            self.assertNotIn("cross-examining", text)
            self.assertIn("She turns a page.", text)

    def test_much_of_the_reply_copied_is_a_replay(self):
        self.assertTrue(self.cut([seg("", "", f"Gulls cry. {RAVEN}")], RAVEN).replay)

    def test_a_fifth_of_a_long_reply_copied_is_a_replay(self):
        old = NEW.replace("Rain", "Hail")
        more = " ".join(f"Page {i} of the old ledger lists another drowned ship." for i in range(25))
        self.assertTrue(self.cut([seg("", "", f"{more} {old}")], old).replay)
        more = " ".join(f"Page {i} of the old ledger lists another drowned ship." for i in range(60))
        self.assertFalse(self.cut([seg("", "", f"{more} {old}")], old).replay)

    def test_much_of_what_is_said_copied_is_a_replay(self):
        said = '"But that cannot be true, because Aldous is only a story that they read to us in the first winter, and he was never real."'
        filler = " ".join([NEW, NEW.replace("Rain", "Hail")])
        got = self.cut([seg("", "", filler), seg("Tomas", "h", said)], said)
        self.assertLess(len(said.split()), 0.2 * len(f"{filler} {said}".split()))
        self.assertTrue(got.replay)

    def test_a_heading_is_never_cut(self):
        head = "# The Great Hall of Ravensgate Castle \u2014 Early Morning, the Third of May 1820"
        got = self.cut([seg("", "", head), seg("", "", NEW)], head)
        self.assertEqual((got.segments[0]["text"], got.sentences), (head, []))

    def test_a_name_only_the_cut_sentence_gave_is_kept(self):
        old = "Greta Lowe closes the heavy book with both hands and looks along the table at them all."
        got = self.cut([seg("", "", f"{old} Her eyes are bright. {NEW}")], old)
        self.assertTrue(got.segments[0]["text"].startswith("Greta Lowe's eyes are bright."))


class Resting(unittest.TestCase):
    def raven(self, n, **last):
        lines = ["The raven on Brian's shoulder tilts its head slightly.", "The raven on Brian's shoulder shifts its weight.",
                 "The raven on Brian's shoulder tilts its head, dark eyes bright."]
        return [told(seg("Tomas", "h", f'Tomas says "Thing {i}."'), seg("Soot", "c", lines[i % 3])) for i in range(n)]

    def rest(self, events, asked="I ask about the feast.", st=None, keep=""):
        return sh.to_rest(events, st or state(), asked, keep)

    def test_someone_who_is_only_scenery_is_rested(self):
        self.assertEqual(self.rest(self.raven(4)), ["c"])
        self.assertEqual(self.rest(self.raven(1)), [])                        # once is not a habit

    def test_not_when_the_player_involves_them(self):
        for asked in ("I feed Soot a crust.", "I stroke the raven.", "I look at everyone."):
            self.assertEqual(self.rest(self.raven(4), asked), [], asked)

    def test_not_someone_in_the_conversation(self):
        events = self.raven(4)
        events.append(told(seg("Soot", "c", 'The raven tilts its head. "Nevermore," it says.')))
        self.assertEqual(self.rest(events), [])

    def test_they_may_come_back_after_a_few_turns(self):
        quiet = [told(seg("Tomas", "h", f'Tomas says "Well {i}."')) for i in range(3)]
        self.assertEqual(self.rest(self.raven(4) + quiet[:2]), ["c"])
        self.assertEqual(self.rest(self.raven(4) + quiet), [])

    def test_untagged_narration_about_them_counts(self):
        events = [told(seg("", "", f"Rain falls. {RAVEN}"), seg("Tomas", "h", '"Hm."')) for _ in range(3)]
        self.assertEqual(self.rest(events), ["c"])

    def test_someone_is_always_left_to_answer(self):
        st = state()
        st.cast["g"].presence = st.cast["h"].presence = "absent"
        self.assertEqual(self.rest(self.raven(4), st=st), [])
        st.cast["h"].presence = "present"
        self.assertEqual(self.rest(self.raven(4), st=st, keep="h"), [])       # Tomas has his own writer

    def test_held_and_pinned_members_are_left_alone(self):
        for field in ("held", "pinned"):
            st = state()
            setattr(st.cast["c"], field, True)
            self.assertEqual(self.rest(self.raven(4), st=st), [], field)

    def test_the_note_names_them_and_not_their_phrases(self):
        events = self.raven(4)
        self.assertIn("tilts its head", sh.prompt_line(events, state()))
        line = sh.prompt_line(events, state(), resting={"c"})
        self.assertIn("Leave Soot out of this turn", line)
        self.assertNotIn("tilts its head", line)

    def test_a_rested_member_does_not_fade(self):
        for limits, quiet in ((TurnLimits(), 1), (TurnLimits(rested={"c"}), 0)):
            st = state()
            st.cast["c"].tier = "associate"
            cs.apply(st, None, persona=PlayerCharacter(name="Brian Halden"), templates={}, candidates=[],
                     speakers=["h"], turn_text="Tomas nods.", event_id="e", limits=limits)
            self.assertEqual(st.cast["c"].quiet, quiet)


class Turns(TurnsBase):
    OLD = "Fog rolls off the water and the lanterns along the sea wall glow a pale and steady green."

    def last(self):
        return [e for e in self.t.campaigns.read_events(self.cid) if e.type == "narration"][-1]

    def test_a_turn_with_one_worn_line_is_not_written_again(self):
        self.model.tokens = [self.OLD]
        self.turn("I wait.")
        calls = len(self.model.prompts)
        self.model.tokens = [f"{NEW}\n\n{self.OLD}"]
        out = self.turn("I wave.")
        self.assertFalse([x for x in out if "retry" in x])
        self.assertEqual(len(self.model.prompts), calls + 1)
        self.assertEqual(out[-1]["text"], NEW)
        self.assertFalse(out[-1]["tidied"])                                   # that says the player was written
        got = self.last().provenance
        self.assertEqual((got["cut"], got["raw"]), ([self.OLD], f"{NEW}\n\n{self.OLD}"))

    def test_a_second_take_loses_its_worn_line_too(self):
        self.model.tokens = [self.OLD]
        self.turn("I wait.")
        self.model.takes = [[self.OLD], [f"{NEW} {self.OLD}"]]
        out = self.turn("I wave.")
        self.assertEqual((sum("retry" in x for x in out), out[-1]["text"]), (1, NEW))

    def test_a_rested_member_is_in_the_prompt_and_the_record(self):
        for line in ("Mara Vell tilts her head slightly by the lamp.", "Mara Vell tilts her head slightly at the rail."):
            self.model.tokens = [f'[Old Tom] "Aye."\n\n[Mara Vell] {line}']
            self.turn("I wait.")
        self.model.tokens = ['[Old Tom] "Fog again."']
        self.turn("I watch the sea.")
        self.assertIn("Leave Mara Vell out of this turn", self.model.prompts[-1][0][-1]["content"])
        self.assertEqual(self.last().provenance["rested"], [self.mara.id])


if __name__ == "__main__":
    unittest.main()
