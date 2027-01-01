"""Who is in the scene follows what the turn says (WHIMSY_PARITY_PLAN.md S-16; Whimsy #125, #128).
Minor characters who stop taking part fade; an extracted arrival counts only if the turn names
them; a "First seen (met at X)" profile reaches the prompt only while the scene is at X.

    .venv/bin/python -m unittest campaign.tests.test_scene_presence
"""
from __future__ import annotations

import asyncio
import re
import unittest

from campaign import cast, narrator as cp, state as cs
from campaign.models import CastMember, PlayerCharacter, WorldState
from campaign.tests.test_narrator import scene
from campaign.tests.test_state_memory import WREN, _apply, _state

ELI = PlayerCharacter(id="p-eli", name="Eli")


def _fading():
    def m(mid, name, tier, **kw):
        return CastMember(id=mid, display_name=name, tier=tier, presence="present", **kw)
    return WorldState(cast={"p-eli": m("p-eli", "Eli", "core", role="player"),
                            "mara": m("mara", "Mara", "side"),
                            "wren": m("wren", "Wren", "associate"),
                            "elves": m("elves", "House Elves", "ephemeral")})


def _turn(st, text, speakers=(), proposal=None):
    return cs.apply(st, {} if proposal is None else proposal, persona=ELI, templates={}, candidates=[],
                    speakers=list(speakers), turn_text=text, event_id="ev")


def _extra(st, name, **kw):
    m = CastMember(id=name.lower().replace(" ", "-").replace('"', ""), display_name=name, tier="ephemeral",
                   presence="absent", **kw)
    st.cast[m.id] = m
    return m


class Fade(unittest.TestCase):
    def test_a_quiet_minor_character_steps_back_then_leaves(self):
        st = _fading()
        limit = cast.quiet_turns(3)                                         # three others: a fuller room
        for _ in range(limit - 1):
            _turn(st, "Eli: I read.\nNarrator: Pages turn.")
        self.assertEqual(st.cast["elves"].presence, "present")
        r = _turn(st, "Eli: I read.\nNarrator: Pages turn.")
        self.assertEqual(st.cast["elves"].presence, "nearby")
        self.assertIn("House Elves stepped back (nearby)", r.accepted)
        for _ in range(cast.QUIET_ABSENT - limit):                         # the room emptied: back to 3
            r = _turn(st, "Eli: I read.\nNarrator: Pages turn.")
        self.assertEqual(st.cast["elves"].presence, "absent")
        self.assertIn("House Elves left (quiet)", r.accepted)
        self.assertEqual(st.cast["elves"].status, "active")                 # still in the cast
        self.assertEqual(st.cast["wren"].presence, "absent")                # associates fade too
        self.assertEqual(st.cast["mara"].presence, "present")               # side characters never

    def test_speaking_or_being_named_keeps_them_and_speaking_brings_them_back(self):
        st = _fading()
        for i in range(cast.QUIET_ABSENT + 2):
            _turn(st, "Narrator: The house elves clear the plates." if i % 2 else "Narrator: Quiet.",
                  speakers=["wren"])
        self.assertEqual((st.cast["elves"].presence, st.cast["wren"].presence), ("present", "present"))
        for _ in range(cast.QUIET_ABSENT):
            _turn(st, "Narrator: Quiet.")
        self.assertEqual(st.cast["elves"].presence, "absent")
        self.assertTrue(cast.arrive(st, "elves"))
        self.assertEqual((st.cast["elves"].presence, st.cast["elves"].quiet), ("present", 0))

    def test_the_fade_runs_even_when_the_extraction_failed(self):
        st = _fading()
        for _ in range(cast.QUIET_NEARBY):
            cs.apply(st, None, persona=ELI, templates={}, candidates=[], speakers=[],
                     turn_text="Narrator: Quiet.", event_id="ev")
        self.assertEqual(st.cast["elves"].presence, "nearby")

    def test_a_new_scene_and_a_presence_change_reset_the_count(self):
        st = _fading()
        _turn(st, "Narrator: Quiet.")
        _turn(st, "Narrator: Quiet.")
        cast.change_scene(st, "The hall", None, ["elves"])
        self.assertEqual((st.cast["elves"].quiet, st.cast["elves"].presence), (0, "present"))
        _turn(st, "Narrator: Quiet.")
        cast.change(st, "elves", "presence", presence="present")
        self.assertEqual(st.cast["elves"].quiet, 0)

    def test_someone_nearby_keeps_fading_and_someone_absent_is_left_alone(self):
        st = _fading()
        st.cast["elves"].presence, st.cast["wren"].presence = "nearby", "absent"
        for _ in range(cast.QUIET_ABSENT):
            _turn(st, "Narrator: Quiet.")
        self.assertEqual((st.cast["elves"].presence, st.cast["wren"].quiet), ("absent", 0))


class Arrivals(unittest.TestCase):
    def test_someone_the_turn_never_names_does_not_arrive(self):
        st, ts = _state()
        r = _apply(st, ts, {"arrived": ["Old Tom"]}, turn="Mara looks out to sea.")
        self.assertEqual((st.cast["tom"].presence, r.accepted), ("absent", []))
        self.assertEqual(r.rejected, [{"item": {"arrived": "Old Tom"}, "reason": "the turn doesn't name them"}])

    def test_someone_who_speaks_arrives_even_unnamed_in_the_text(self):
        st, ts = _state()
        r = _apply(st, ts, {"arrived": ["Old Tom"]}, turn='"Fare?"', speakers=["tom"])
        self.assertEqual((st.cast["tom"].presence, r.accepted), ("present", ["Old Tom arrived"]))

    def test_a_surname_or_nickname_is_naming_them(self):
        st, ts = _state()
        flit = _extra(st, "Filius Flitwick")
        ginny = _extra(st, 'Ginevra "Ginny" Weasley')
        _apply(st, ts, {"arrived": ["Filius Flitwick", ginny.display_name]},
               turn="Flitwick's chair scrapes back as Ginny sits.")
        self.assertEqual((flit.presence, ginny.presence), ("present", "present"))

    def test_part_of_a_longer_word_is_not_naming_them(self):
        st, _ = _state()
        self.assertFalse(cast.named_in(st, _extra(st, "Filius Flitwick").id, "A flitwickian gesture."))
        self.assertFalse(cast.named_in(st, "nobody", "Nobody comes."))

    def test_an_unnamed_arrival_does_not_follow_the_player_to_a_new_place(self):
        st, ts = _state()
        r = _apply(st, ts, {"arrived": ["Old Tom"], "place": "The lighthouse"}, turn="We climb the hill.")
        self.assertTrue(r.scene_changed)
        self.assertEqual(st.cast["tom"].presence, "absent")


class AwayNamed(unittest.TestCase):
    """#166: who the records have away but the narration names, outside the speech."""

    def test_a_feeling_alone_does_not_bring_anyone_in(self):
        # They may only be remembered ("Harry thought of Hermione, who would be furious").
        st, ts = _state()
        r = _apply(st, ts, {"feelings": [{"from": "Old Tom", "to": "Mara Vell", "note": "furious"}]},
                   turn="Narrator: Mara thinks of Old Tom, who would be furious.")
        self.assertEqual(st.cast["tom"].presence, "absent")
        self.assertEqual(r.rejected[-1]["reason"], "Old Tom wasn't in the scene")

    def test_a_colon_in_a_later_line_keeps_the_text_before_it(self):
        st, _ = _state()
        lines = ["Narrator: The hall was quiet.", "Old Tom ruffles his coat on the bench: a warning."]
        self.assertEqual(cs.away_named(st, WREN, lines), ["tom"])
        self.assertEqual(cs.away_named(st, WREN, ["Old Tom: Hello."]), [])          # a speaker's label
        self.assertEqual(cs.away_named(st, WREN, ["Wren: I wait.\nOld Tom will know."]), [])     # all the player's own

    def test_an_unclosed_quote_ends_with_its_line(self):
        st, _ = _state()
        lines = ['Mara Vell: "Wait...', 'Narrator: Old Tom hops onto the desk. "Jory Pike said so," Mara adds.']
        self.assertEqual(cs.away_named(st, WREN, lines), ["tom"])

    def test_the_prompt_asks_by_name_about_someone_away_whom_the_narration_names(self):
        st, _ = _state()
        p = cs.build_prompt(st, WREN, ["Wren: I wait for Jory.", 'Narrator: Old Tom nods. Mara says, "Jory Pike is late."'], [])
        self.assertIn("The records have Old Tom not in the scene, but the turn names them.", p)
        self.assertNotIn("Jory", p.split("The turn:")[0].split("Characters:")[0])
        self.assertNotIn("The records have", cs.build_prompt(st, WREN, ["Narrator: Mara nods."], []))


class _Here:
    """A model for ask_here: answers per name, records the questions."""
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    async def generate_answer(self, prompt, params):
        name = re.search(r"At the end of this turn, is (.+?) in the scene with", prompt).group(1)
        self.asked.append(name)
        if self.answers.get(name) is None:
            raise RuntimeError("down")
        return self.answers[name]


class AskHere(unittest.TestCase):
    """#166: the extraction never listed Morrow, perched on the player's shoulder, even asked by name."""

    def ask(self, st, lines, proposal, answers):
        model = _Here(answers)
        found = asyncio.run(cs.ask_here(model, st, WREN, lines, proposal))
        return found, model.asked

    def test_someone_away_the_narration_names_is_asked_about_and_a_here_comes_in(self):
        st, ts = _state()
        jory = next(m for m in st.cast.values() if m.display_name == "Jory Pike")
        prop = {}
        found, asked = self.ask(st, ["Narrator: Old Tom shifts on his stool. Jory Pike is far out at sea."], prop,
                                {"Old Tom": " Here.", "Jory Pike": "mentioned"})
        self.assertEqual((found, asked, prop), (["Old Tom"], ["Old Tom", "Jory Pike"], {"arrived": ["Old Tom"]}))
        r = _apply(st, ts, prop, turn="Narrator: Old Tom shifts on his stool. Jory Pike is far out at sea.")
        self.assertEqual((st.cast["tom"].presence, jory.presence), ("present", "absent"))
        self.assertIn("Old Tom arrived", r.accepted)

    def test_who_is_not_asked_about(self):
        st, _ = _state()
        lines = ["Wren: I ask after Jory Pike.", 'Narrator: Mara says, "Old Tom sleeps." Mara nods.']
        self.assertEqual(self.ask(st, lines, {}, {}), ([], []))          # only in speech or the player's line
        self.assertEqual(self.ask(st, ['Old Tom: "Fare?"'], {}, {}), ([], []))   # a speaker's label
        st.cast["tom"].status = "archived"
        self.assertEqual(self.ask(st, ["Narrator: Old Tom waves."], {}, {}), ([], []))

    def test_someone_given_a_feeling_is_asked_about_first(self):
        st, _ = _state()
        for i in range(cs.MAX_HERE_ASKS + 1):
            _extra(st, f"Sailor{i}")
        last = f"Sailor{cs.MAX_HERE_ASKS}"                     # last in the cast: past the cap in cast order
        lines = ["Narrator: " + " ".join(f"Sailor{i} waves." for i in range(cs.MAX_HERE_ASKS + 1))]
        prop = {"feelings": [{"from": last, "to": "Wren", "note": "curious"}]}
        _, asked = self.ask(st, lines, prop, {})
        self.assertEqual(asked[0], last)
        self.assertEqual(len(asked), cs.MAX_HERE_ASKS)

    def test_a_failed_question_is_a_no_and_the_asks_are_capped(self):
        st, _ = _state()
        self.assertEqual(self.ask(st, ["Narrator: Old Tom waves."], {}, {"Old Tom": None}), ([], ["Old Tom"]))
        for i in range(cs.MAX_HERE_ASKS + 2):
            _extra(st, f"Sailor{i}")
        lines = ["Narrator: " + " ".join(f"Sailor{i} waves." for i in range(cs.MAX_HERE_ASKS + 2))]
        _, asked = self.ask(st, lines, {}, {f"Sailor{i}": "here" for i in range(9)})
        self.assertEqual(len(asked), cs.MAX_HERE_ASKS)

    def test_someone_only_talked_about_does_not_arrive(self):
        # #77: "Aunt Fiona will sense your power" put her in the scene.
        for lines in (["Wren: I nod.", 'Mara Vell: "Old Tom will sense your power."'],
                      ["Wren: I wait.\nOld Tom will sense it.", "Narrator: The fog thickens."],
                      ["Narrator: Mara thinks of Old Tom and shivers."]):
            st, ts = _state()
            prop = {"arrived": ["Old Tom"], "only_named": ["Mara Vell"]}        # the model can't write the second
            found, asked = self.ask(st, lines, prop, {"Old Tom": "mentioned"})
            self.assertEqual((found, asked, prop), ([], ["Old Tom"], {"arrived": [], "only_named": ["Old Tom"]}))
            r = _apply(st, ts, prop, turn="\n".join(lines))
            self.assertEqual((st.cast["tom"].presence, r.accepted), ("absent", []))
            self.assertEqual(r.rejected, [{"item": {"arrived": "Old Tom"}, "reason": "the turn only talks about them"}])

    def test_the_model_cant_say_who_was_only_named(self):
        st, _ = _state()
        prop = {"arrived": ["Old Tom"], "only_named": ["Old Tom"]}
        self.ask(st, ["Narrator: Old Tom comes in."], prop, {"Old Tom": None})      # named in the narration: enough
        self.assertEqual(prop, {"arrived": ["Old Tom"]})

    def test_someone_called_who_comes_without_a_name_or_a_word_arrives(self):
        st, ts = _state()
        lines = ["Wren: I take out Old Tom's Trump and call him.", "Narrator: The card grows cold, and he looks out at you."]
        prop = {"arrived": ["Old Tom"]}
        self.assertEqual(self.ask(st, lines, prop, {"Old Tom": "Here"}), ([], ["Old Tom"]))
        self.assertEqual(prop, {"arrived": ["Old Tom"]})
        _apply(st, ts, prop, turn="\n".join(lines))
        self.assertEqual(st.cast["tom"].presence, "present")

    def test_a_doubted_arrival_is_asked_about_first_and_a_failed_question_is_a_no(self):
        st, _ = _state()
        for i in range(cs.MAX_HERE_ASKS):
            _extra(st, f"Sailor{i}")
        lines = ["Narrator: " + " ".join(f"Sailor{i} waves." for i in range(cs.MAX_HERE_ASKS)), 'Mara Vell: "Old Tom knows."']
        prop = {"arrived": ["Tom", "Old Tom", "Nobody Known"]}
        _, asked = self.ask(st, lines, prop, {"Old Tom": None})
        self.assertEqual((asked[0], len(asked)), ("Old Tom", 1 + cs.MAX_HERE_ASKS))     # no question is lost to it
        self.assertEqual(prop, {"arrived": ["Nobody Known"], "only_named": ["Old Tom"]})

    def test_arrivals_past_the_cap_are_not_refused_unasked(self):
        st, _ = _state()
        names = [_extra(st, f"Sailor{i}").display_name for i in range(cs.MAX_HERE_ASKS + 1)]
        prop = {"arrived": list(names)}
        _, asked = self.ask(st, ["Wren: I call " + ", ".join(names) + ".", "Narrator: They all sit down."], prop,
                            {n: "here" for n in names})
        self.assertEqual((asked, prop), (names[:cs.MAX_HERE_ASKS], {"arrived": names}))


class FirstSeen(unittest.TestCase):
    def system(self, sc):
        return cp.system_text(cp.compile_turn(sc, 8192).messages)

    def test_a_first_meeting_elsewhere_is_left_out_of_the_scene(self):
        sc = scene()
        sc.state.location = "Great Hall"
        m = _extra(sc.state, "Filius Flitwick", profile="First seen (met at Common Room Entrance): He peers up.")
        m.presence = "present"
        system = self.system(sc)
        self.assertIn("- [Filius Flitwick]", system)
        self.assertNotIn("Common Room Entrance", system)
        self.assertNotIn("He peers up", system)

    def test_a_first_meeting_here_stays(self):
        sc = scene()
        sc.state.location = "Great Hall"
        m = _extra(sc.state, "House Elves", profile="First seen (met at The Great Hall): They bow.")
        m.presence = "present"
        self.assertIn("- [House Elves]: First seen (met at The Great Hall): They bow.", self.system(sc))

    def test_the_roster_reads_it_the_same_way(self):
        sc = scene()
        sc.state.location = "Great Hall"
        m = _extra(sc.state, "Filius Flitwick", profile="First seen (met at Common Room Entrance): He peers up.")
        m.tier = "side"
        self.assertIn("- Filius Flitwick", self.system(sc))                    # elsewhere in the world
        self.assertNotIn("He peers up", self.system(sc))

    def test_other_profiles_are_untouched(self):
        m = CastMember(id="j", display_name="Jory", profile="apprentice of Mara Vell")
        self.assertEqual(cast.current_profile(m, "Anywhere"), "apprentice of Mara Vell")
        seen = CastMember(id="s", display_name="S", profile="First seen: a stranger.")
        self.assertEqual(cast.current_profile(seen, "Anywhere"), "First seen: a stranger.")
        away = CastMember(id="a", display_name="A", profile="First seen (met at The pier): Hello.")
        self.assertEqual(cast.current_profile(away, ""), away.profile)
        self.assertEqual(cast.current_profile(away, "the pier at night"), away.profile)     # a longer name for it


if __name__ == "__main__":
    unittest.main()
