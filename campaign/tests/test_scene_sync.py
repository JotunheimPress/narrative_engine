"""Scene and time shifts stick, with drift warnings (WHIMSY_PARITY_PLAN.md S-18; Whimsy #147, and #160's
`own_move`). A turn the player moves on moves the scene: from the narrator's heading, a short
where-and-when call, or the extraction, in that order. When the story and the scene disagree, the turn's
`state_update` carries a `drift` warning that the campaign view shows until it is accepted, fixed or
dismissed. Also #147's clean-ups: a note-only turn, echoed prompt lines, a name the guard took away, and
who speaks after someone walks in.

    .venv/bin/python -m unittest campaign.tests.test_scene_sync
"""
from __future__ import annotations

import asyncio
import json
import unittest

from campaign import guard, narrator as cp, scene_limits as sl, service
from campaign.models import CastMember, DriftRequest, PlayerCharacter, WorldState
from campaign.tests.test_api import ApiBase
from campaign.tests.test_narrator import StubModel, TurnsBase, scene
from campaign.tests.test_scene_limits import BEAT, _room, _seg

DINNER = '[Hermione Jean Granger] "Let\'s meet at the Great Hall for dinner, then," she says, gathering her books.'
RAVENCLAW = ("Our mother is British by birth. Dad fell for her hard when he was young. Frankly, she's thrilled we "
             "are here in Hogwarts. She was a Ravenclaw when she went. Like Catherine.")


class WhereWhen(StubModel):
    """Answers the where-and-when call with `ww`, keeping its prompts."""

    def __init__(self):
        super().__init__()
        self.ww, self.ww_prompts = "{}", []

    async def generate_answer(self, prompt, params):
        if prompt.startswith("You track where and when"):
            self.ww_prompts.append(prompt)
            return self.ww
        return await super().generate_answer(prompt, params)


# --- what the player's words expect ---------------------------------------------------------------------
class Expects(unittest.TestCase):
    def test_the_turn_knows_when_the_player_expects_a_shift(self):
        for text, note, last, move, time, agrees in [
                ("I did.. thanks. *I get dressed and head to the Great Hall for breakfast*", "", "", True, True, False),
                ("", BEAT["time"], "", True, True, False),
                ("", BEAT["move"], "", True, False, False),
                ("Later, when they meet...", "", DINNER, True, True, True),
                ("Sounds good. See you there.", "", DINNER, True, True, True),
                ("I remember the Great Hall at Christmas last year.", "", "", False, False, False),
                ("Gentlemen... get thee to your hearts. *I chuckle*", "", "", False, False, False),
                ("I'll tell you later.", "", "", False, False, False),
                ("Later, when they meet...", "", "The fire crackles in the hearth.", False, True, False),
                ("I yawn and go to bed.", "", "", True, True, False)]:
            with self.subTest(text=text or note[:20]):
                lim = sl.turn_limits(_room(), text, note, last)
                self.assertEqual((lim.expects_move, lim.expects_time, lim.agrees), (move, time, agrees))
                self.assertEqual(lim.expects_shift, move or time)

    def test_an_agreed_plan_carries_its_place_and_who_made_it(self):
        lim = sl.turn_limits(_room(), "Later, when they meet...", "", DINNER, ["h"])
        self.assertEqual((lim.plan_place, lim.plan_by), ("Great Hall", {"h"}))
        self.assertTrue(sl.place_allowed(lim, "The Great Hall"))
        lim = sl.turn_limits(_room(), "I sit down.", "", DINNER, ["h"])
        self.assertEqual((lim.plan_place, lim.plan_by), ("", set()))

    def test_only_the_players_own_move_is_announced(self):
        for text, own in [(RAVENCLAW, False), ("Catherine smiles as she enters.", False), ("I head out.", True),
                          ("We walk to the lake together.", True), ("Let's go.", True),
                          ("Eli climbs the stairs.", True), ("*walks to the window*", True),
                          ("I go to the Great Hall.", True), ("I call Tippy.", False)]:
            with self.subTest(text=text[:30]):
                st = _room()
                lim = sl.turn_limits(st, text)
                self.assertIs(lim.expects_move, own)
                self.assertIs("Begin with one heading line" in sl.prompt_line(lim, st, "Eli", core=True), own)

    def test_a_move_word_about_someone_else_still_lets_the_scene_move(self):
        lim = sl.turn_limits(_room(), RAVENCLAW)
        self.assertTrue(lim.may_move)
        self.assertFalse(lim.expects_shift)
        self.assertNotIn("stays in", sl.prompt_line(lim, _room(), "Eli", core=True))

    def test_an_expected_shift_asks_for_the_heading_and_none_forbids_a_jump(self):
        moving = sl.prompt_line(sl.turn_limits(_room(), "I head to the Great Hall for breakfast"), _room(), "Eli")
        self.assertIn("Begin with one heading line: '# <place> — <time of day>'", moving)
        self.assertIn("in time and to a new place", moving)
        self.assertNotIn("doesn't jump", moving)
        still = sl.prompt_line(sl.turn_limits(_room(), "Gentlemen... get thee to your hearts."), _room(), "Eli")
        self.assertNotIn("heading line", still)
        self.assertIn("Time doesn't jump ahead in this turn.", still)

    def test_an_unchanged_scene_is_not_described_again(self):
        st = _room()
        st.scene_turn = 3
        line = "don't describe the setting, the light or the air again"
        self.assertIn(line, sl.prompt_line(sl.turn_limits(st, "I nod."), st, "Eli"))
        self.assertNotIn(line, sl.prompt_line(sl.turn_limits(st, "I head to the Great Hall for breakfast"), st, "Eli"))
        st.scene_turn = 0                                           # a scene's first turn is described
        self.assertNotIn(line, sl.prompt_line(sl.turn_limits(st, "I nod."), st, "Eli"))

    def test_the_narrator_is_not_told_to_begin_with_someone_it_may_not_write(self):
        line = "don't describe the setting, the light or the air again"
        st = _room(1)
        st.scene_turn = 3
        st.cast["m0"].held = True                                    # the GM voices the only other one
        self.assertNotIn(line, sl.prompt_line(sl.turn_limits(st, "I nod."), st, "Eli"))
        st.cast["m0"].held = False
        st.cast["m0"].tier, st.cast["m0"].role = "core", "primary_ai"   # the core AI: another writer's
        self.assertNotIn(line, sl.prompt_line(sl.turn_limits(st, "I nod."), st, "Eli"))
        self.assertIn(line, sl.prompt_line(sl.turn_limits(st, "I nod."), st, "Eli", core=True))
        st.cast["m1"] = CastMember(id="m1", display_name="Jory", tier="side", presence="present")
        self.assertIn(line, sl.prompt_line(sl.turn_limits(st, "I nod."), st, "Eli"))
        st.cast["m1"].presence = "nearby"                            # only who is in the scene counts
        self.assertNotIn(line, sl.prompt_line(sl.turn_limits(st, "I nod."), st, "Eli"))

    def test_a_named_place_must_have_been_named(self):
        self.assertTrue(sl.named_in("The Harbor Tavern", "Meet me at the harbor tavern."))
        self.assertTrue(sl.named_in("Docks", "down by the dock"))
        self.assertFalse(sl.named_in("The Sunken Cathedral", "I walk up to the lighthouse."))
        self.assertFalse(sl.named_in("The", "the"))


# --- the narrator's heading -----------------------------------------------------------------------------
class Heading(unittest.TestCase):
    def test_a_heading_gives_the_place_and_the_time(self):
        for line, place, time in [
                ("# Great Hall — Morning", "Great Hall", "Morning"),
                ("# Gryffindor Boys' Common Room - The Next Morning", "Gryffindor Boys' Common Room", "The Next Morning"),
                ("# The Great Hall", "The Great Hall", ""),
                ("# The Next Morning", "", "The Next Morning"),
                ("## Great Hall, dinner", "Great Hall", "dinner"),
                ("No heading here.", "", "")]:
            with self.subTest(line=line):
                self.assertEqual(sl.parse_heading([_seg("", "", line + "\n\nThe hall is loud.")]), (place, time))

    def test_an_unasked_heading_is_stripped_and_kept_for_the_warning(self):
        lim = sl.turn_limits(_room(), "Gentlemen... get thee to your hearts.")
        out = sl.strip_headings([_seg("", "", "# Great Hall — Morning\n\nThe hall is loud.")], lim)
        self.assertEqual(out[0]["text"], "The hall is loud.")
        self.assertEqual((lim.narrated_place, lim.narrated_time), ("Great Hall", "Morning"))
        self.assertFalse(lim.may_move)

    def test_a_heading_in_a_tagged_paragraph_is_read_and_removed(self):
        segs = [_seg("Hermione", "h", "# Great Hall — Morning"), _seg("Hermione", "h", "She smiles.\n# Library — Noon")]
        lim = sl.turn_limits(_room(), "I head out.")
        out = sl.strip_headings(segs, lim)
        self.assertEqual((lim.narrated_place, lim.narrated_time), ("Great Hall", "Morning"))
        self.assertEqual([s["text"] for s in out], ["She smiles."])


# --- the warning on its own -----------------------------------------------------------------------------
class Drift(unittest.TestCase):
    @staticmethod
    def _same(place):
        return place.lower() == "common room"

    def test_a_missed_move_and_a_missed_time(self):
        lim = sl.turn_limits(_room(), "I head to the Great Hall for breakfast.")
        self.assertEqual(sl.drift(lim, False, False, "", self._same),
                         {"kind": "missed", "place": "Great Hall", "time": ""})
        self.assertIsNone(sl.drift(lim, True, False, "", self._same))           # it moved
        lim = sl.turn_limits(_room(), "I go to bed.")
        self.assertEqual(sl.drift(lim, False, False, "", self._same)["kind"], "missed")
        self.assertIsNone(sl.drift(lim, False, True, "", self._same))           # time moved on

    def test_an_unasked_place_or_jump(self):
        lim = sl.turn_limits(_room(), "I nod.")
        lim.narrated_place = "Great Hall"
        self.assertEqual(sl.drift(lim, False, False, "", self._same),
                         {"kind": "unasked", "place": "Great Hall", "time": ""})
        lim.narrated_place = "The Common Room"                                  # where it already is
        self.assertIsNone(sl.drift(lim, False, False, "", lambda p: True))
        lim = sl.turn_limits(_room(), "I nod.")
        self.assertEqual(sl.drift(lim, False, False, "By morning the fog lifts.", self._same)["time"], "By morning")
        self.assertIsNone(sl.drift(lim, False, False, "We had dinner yesterday.", self._same))
        self.assertIsNone(sl.drift(None, False, False, "the next morning", self._same))


# --- turns ----------------------------------------------------------------------------------------------
class Shifts(TurnsBase):
    def setUp(self):
        super().setUp()
        self.model = WhereWhen()

    def _state(self):
        return self.t.campaigns.load_state(self.cid)

    def _update(self):
        return next(e for e in reversed(self.t.campaigns.read_timeline(self.cid)) if e.type == "state_update")

    def _drift(self):
        return service.view(self.t, self.cid)["drift"]

    def test_the_heading_moves_the_scene_when_the_extraction_says_nothing(self):
        self.model.tokens = ["# The Lighthouse — Dusk\n\nThe lamp turns slowly overhead."]
        out = self.turn("I walk up to the lighthouse.")
        st = self._state()
        self.assertEqual((st.location, st.date), ("The Lighthouse", "Dusk"))
        self.assertEqual(self._update().payload["shift"], {"place": "The Lighthouse", "time": "Dusk", "source": "heading"})
        self.assertEqual(self.model.ww_prompts, [])                             # the heading said both
        self.assertNotIn("#", out[-1]["segments"][0]["text"])
        self.assertIn("Begin with one heading line", self.model.prompts[0][0][-1]["content"])

    def test_no_heading_asks_where_and_when(self):
        self.model.tokens = ["The lamp turns slowly overhead as the light fades."]
        self.model.ww = json.dumps({"place": "The Lighthouse", "time": "Dusk"})
        self.turn("I walk up to the lighthouse.")
        st = self._state()
        self.assertEqual((st.location, st.date), ("The Lighthouse", "Dusk"))
        self.assertEqual(len(self.model.ww_prompts), 1)
        self.assertIn("Before this turn: The pier, Spring.", self.model.ww_prompts[0])
        self.assertEqual(self._update().payload["shift"]["source"], "call")

    def test_nothing_from_any_source_moves_nothing_and_warns(self):
        self.model.tokens = ["The lamp turns slowly overhead."]
        self.turn("I walk up to the Old Lighthouse.")
        st = self._state()
        self.assertEqual((st.location, st.date), ("The pier", "Spring"))
        self.assertNotIn("shift", self._update().payload)
        self.assertEqual(self._drift()["kind"], "missed")

    def test_a_turn_with_no_signal_never_asks(self):
        self.model.tokens = ["Gulls wheel over the water."]
        self.turn("I nod.")
        self.assertEqual(self.model.ww_prompts, [])
        self.assertIsNone(self._drift())

    def test_an_invented_place_from_the_call_is_refused(self):
        self.model.tokens = ["The lamp turns slowly overhead."]
        self.model.ww = json.dumps({"place": "The Sunken Cathedral", "time": ""})
        self.turn("I walk up to the lighthouse.")
        self.assertEqual(self._state().location, "The pier")

    def test_a_failed_call_leaves_the_extraction(self):
        self.model.tokens = ["The lamp turns slowly overhead."]
        self.model.ww = "no idea"
        self.model.extract = json.dumps({"place": "The lighthouse"})
        self.turn("I walk up to the lighthouse.")
        self.assertEqual(self._state().location, "The lighthouse")
        self.assertNotIn("shift", self._update().payload)

    def test_the_time_skip_button_moves_time_from_the_call(self):
        self.model.tokens = ["The tide has gone out by morning."]
        self.model.ww = json.dumps({"place": "", "time": "The next morning"})
        self.turn("", direction=BEAT["time"])
        st = self._state()
        self.assertEqual((st.location, st.date), ("The pier", "The next morning"))

    def test_an_agreed_plan_moves_place_and_time_and_the_planner_comes_along(self):
        self.model.tokens = ['[Mara Vell] "Meet me at the Harbor Tavern for supper," she says.']
        self.turn("Where should we talk?")
        self.assertIn(self.mara.id, self._state().present())        # she doesn't speak in the next turn
        self.model.tokens = ["# Harbor Tavern — Supper\n\nThe tavern is warm and loud."]
        self.turn("Later, when they meet...")
        st = self._state()
        self.assertEqual((st.location, st.date), ("Harbor Tavern", "Supper"))
        self.assertEqual(st.cast[self.mara.id].presence, "present")

    def test_a_time_only_shift_takes_the_headings_time_and_not_its_place(self):
        self.model.tokens = ["# The Lighthouse — The next morning\n\nThe fog has lifted."]
        lim = service.scene_for(service.load(self.t, self.cid), self.t, "Tomorrow, I tell her.").limits
        self.assertTrue(lim.expects_time and not lim.may_move)
        self.turn("Tomorrow, I tell her.")
        st = self._state()
        self.assertEqual((st.location, st.date), ("The pier", "The next morning"))
        self.assertEqual(self._update().payload["shift"]["place"], "")

    def test_an_echoed_prompt_line_is_not_stored(self):
        self.model.tokens = ["[The player's note for this turn, out of character: make it tense]\nGulls cry."]
        out = self.turn("I nod.", direction="make it tense")
        self.assertEqual([s["text"] for s in out[-1]["segments"]], ["Gulls cry."])

    def test_an_extraction_failure_still_takes_the_heading(self):
        self.model.tokens = ["# The Lighthouse — Dusk\n\nThe lamp turns."]
        self.model.extract = "not json"
        self.turn("I walk up to the lighthouse.")
        self.assertEqual(self._state().location, "The Lighthouse")

    # --- the warning ---
    def test_an_unasked_heading_is_shown_and_not_applied(self):
        self.model.tokens = ["# The Lighthouse — Dusk\n\nThe lamp turns slowly overhead."]
        out = self.turn("I nod.")
        st = self._state()
        self.assertEqual((st.location, st.date), ("The pier", "Spring"))
        d = self._drift()
        self.assertEqual((d["kind"], d["place"], d["time"]), ("unasked", "The Lighthouse", "Dusk"))
        self.assertEqual(d["event_id"], self._update().id)
        self.assertEqual(d["turn"], next(e for e in self.t.campaigns.read_timeline(self.cid)
                                         if e.type == "narration" and e.id == self._update().payload["turn"]).id)
        self.assertEqual(self._update().payload["drift"], {"kind": "unasked", "place": "The Lighthouse", "time": "Dusk"})
        self.assertTrue(out[-1]["done"])

    def test_a_narrated_time_jump_is_shown(self):
        self.model.tokens = ["They talk until the fire dies, and the next morning the fog has lifted."]
        self.turn("I nod.")
        self.assertEqual((self._drift()["kind"], self._drift()["time"]), ("unasked", "the next morning"))

    def test_a_quiet_turn_has_no_warning(self):
        self.model.tokens = ["Gulls wheel over the water. Mara mentions dinner at the inn last week."]
        self.turn("I nod.")
        self.assertIsNone(self._drift())

    def _settle(self, action, **kw):
        return service.settle_drift(self.t, self.cid, self._drift()["event_id"], DriftRequest(action=action, **kw))

    def test_accept_moves_the_scene_with_everyone_present(self):
        self.model.tokens = ["# The Lighthouse — Dusk\n\nThe lamp turns slowly overhead."]
        self.turn("I nod.")
        present, scene_no = self._state().present(), self._state().scene
        r = self._settle("accept")
        st = self._state()
        self.assertEqual((r["location"], r["date"]), ("The Lighthouse", "Dusk"))
        self.assertEqual((set(st.present()), st.scene), (set(present), scene_no + 1))
        self.assertIsNone(self._drift())
        self.assertEqual([e.type for e in self.t.campaigns.read_events(self.cid)[-2:]],
                         ["drift_settled", "scene_changed"])

    def test_accepting_only_a_time_keeps_the_scene(self):
        self.model.tokens = ["They talk until the fire dies, and the next morning the fog has lifted."]
        self.turn("I nod.")
        scene_no = self._state().scene
        self._settle("accept")
        st = self._state()
        self.assertEqual((st.scene, st.location, st.date), (scene_no, "The pier", "the next morning"))

    def test_fix_uses_the_players_place_and_date(self):
        self.model.tokens = ["# The Lighthouse — Dusk\n\nThe lamp turns."]
        self.turn("I nod.")
        with self.assertRaises(service.Refused):
            self._settle("fix")
        self._settle("fix", location="The pier", date="Dusk")
        st = self._state()
        self.assertEqual((st.location, st.date), ("The pier", "Dusk"))

    def test_dismiss_clears_it_and_the_next_turn_replaces_it(self):
        self.model.tokens = ["# The Lighthouse — Dusk\n\nThe lamp turns."]
        self.turn("I nod.")
        gone = self._drift()["event_id"]
        self._settle("dismiss")
        self.assertIsNone(self._drift())
        self.assertEqual(self._state().location, "The pier")
        with self.assertRaises(service.Refused):
            service.settle_drift(self.t, self.cid, gone, DriftRequest(action="dismiss"))
        self.turn("I nod.")                                               # a new unasked heading
        self.assertIsNotNone(self._drift())
        with self.assertRaises(service.Refused):                          # an older one isn't standing
            service.settle_drift(self.t, self.cid, gone, DriftRequest(action="dismiss"))
        with self.assertRaises(service.Refused):
            self._settle("ignore")
        self.model.tokens = ["Gulls wheel over the water."]
        self.turn("I wave.")
        self.assertIsNone(self._drift())                                  # replaced by a quiet turn

    def test_a_rollback_takes_its_warning_with_it(self):
        before = self._state().state_revision
        self.model.tokens = ["# The Lighthouse — Dusk\n\nThe lamp turns."]
        self.turn("I nod.")
        self.assertIsNotNone(self._drift())
        service.rollback(self.t, self.cid, before)
        self.assertIsNone(self._drift())

    def test_a_gm_scene_change_settles_it(self):
        from campaign.models import SceneChange
        self.model.tokens = ["# The Lighthouse — Dusk\n\nThe lamp turns."]
        self.turn("I nod.")
        service.change_scene(self.t, self.cid, SceneChange(location="The Lighthouse"))
        self.assertIsNone(self._drift())


class DriftApi(ApiBase):
    def test_the_view_shows_it_and_the_route_settles_it(self):
        cid, *_ = self.start()
        self.model.tokens = ["# The Lighthouse — Dusk\n\nThe lamp turns."]
        self.post(f"/campaigns/{cid}/turn", {"input": "I nod."}, 200)
        d = self.c.get(f"{self.base}/campaigns/{cid}").json()["drift"]
        self.assertEqual(d["kind"], "unasked")
        self.post(f"/campaigns/{cid}/drift/{d['event_id']}", {"action": "nope"}, 400)
        r = self.post(f"/campaigns/{cid}/drift/{d['event_id']}", {"action": "accept"}, 200).json()
        self.assertEqual(r["location"], "The Lighthouse")
        self.assertIsNone(self.c.get(f"{self.base}/campaigns/{cid}").json()["drift"])
        self.post(f"/campaigns/{cid}/drift/{d['event_id']}", {"action": "dismiss"}, 400)


# --- #147's clean-ups ------------------------------------------------------------------------------------
NOTE = "A house elf named Tippy brings me American coffee."
REMOVED = ("As you settle in, you notice Professor Sprout seated at the staff table, her morning cup of tea "
           "steaming in front of her as she reviews a stack of papers.")
KEPT = "Her sharp eyes glance up, taking in your presence, before she returns to her work."


class Note(TurnsBase):
    def _tail(self, text, direction):
        r = service.preview(self.t, self.cid, text, direction=direction)
        return r["messages"][-2]["content"], r["messages"][-1]["content"]

    def test_a_note_alone_is_what_happens(self):
        latest, focus = self._tail("", NOTE)
        self.assertEqual(latest, "(Wren hasn't said or done anything new.)")
        self.assertIn(f"Write this happening now, as written: {NOTE}", focus)
        self.assertIn("didn't ask for it", focus)
        self.assertNotIn("out of character", focus)
        self.assertIn("Tippy may join", focus)

    def test_with_an_action_the_note_still_steers_and_comes_first(self):
        latest, focus = self._tail("I sit down.", "make it tense")
        self.assertEqual(latest, "I sit down.")
        self.assertTrue(focus.startswith("[The player's note for this turn, out of character: make it tense]"))
        self.assertNotIn("Write this happening", focus)


class CleanUps(unittest.TestCase):
    def test_a_newcomer_named_in_the_note_gets_past_a_full_room(self):
        st = _room(others=5)
        lim = sl.turn_limits(st, "", NOTE)
        self.assertEqual(lim.newcomers, {"Tippy"})
        self.assertIn("Tippy may join, since Eli named them.", sl.prompt_line(lim, st, "Eli"))
        segs = [_seg("", "", "A soft pop."), _seg("Tippy", "", '"Coffee, sir!"'), _seg("Dobby", "", '"Me too!"')]
        kept, dropped = sl.gate_newcomers(segs, st, lim)
        self.assertEqual([s["speaker"] for s in kept], ["", "Tippy"])
        self.assertTrue(dropped)

    def test_echoed_notes_and_leading_bracket_lines_go(self):
        a = [_seg("", "", "[The player's note: *I get dressed and head to the Great Hall for breakfast.*]\n"
                          "The Great Hall is bathed in soft light.")]
        self.assertEqual(cp.drop_echoes(a)[0]["text"], "The Great Hall is bathed in soft light.")
        b = [_seg("", "", "[Her sharp eyes glance up, taking your presence in.]\n"
                          "[Her sharp eyes glance up, taking my presence in.]"),
             _seg("", "", "The Great Hall remains hushed. [A clock chimes.]")]
        self.assertEqual([s["text"] for s in cp.drop_echoes(b)], ["The Great Hall remains hushed. [A clock chimes.]"])
        c = [_seg("Friend0", "m0", "[whispers] Hello."), _seg("", "", "[A clock chimes.]")]
        self.assertEqual(cp.drop_echoes(c), c)                # after the turn started, a bracket line is the story's
        only = [_seg("", "", "[A clock chimes.]")]
        self.assertEqual(cp.drop_echoes(only), only)          # a turn left with nothing keeps what it wrote

    def test_a_name_only_a_removed_sentence_gave_moves_to_the_next_pronoun(self):
        st = _room()
        self.assertTrue(cp.keep_names(KEPT, [REMOVED], st, KEPT).startswith("Professor Sprout's sharp eyes glance up"))
        named = KEPT + " Professor Sprout sighs."
        self.assertEqual(cp.keep_names(named, [REMOVED], st, named), named)

    def test_the_guard_keeps_the_name(self):
        st = _room()
        st.cast["s"] = CastMember(id="s", display_name="Pomona Sprout", tier="side", presence="present")
        text = "The Hall is quiet. " + REMOVED.replace("Professor Sprout", "Pomona Sprout") + " " + KEPT

        async def judge(*a, **kw):
            return {2}                                        # the sentence where the player notices her
        real = guard.guard_sentences
        guard.guard_sentences = judge
        try:
            out, tidied = asyncio.run(guard.guard_segments(None, [_seg("", "", text)],
                                                           PlayerCharacter(id="p", name="Eli"), state=st))
        finally:
            guard.guard_sentences = real
        self.assertTrue(tidied)
        self.assertEqual(out[0]["text"], "The Hall is quiet. Pomona Sprout's sharp eyes glance up, taking in your "
                                         "presence, before she returns to her work.")

    def test_a_line_after_someone_walks_in_is_theirs_not_the_only_one_here(self):
        st = WorldState(location="Great Hall")
        st.cast["p"] = CastMember(id="p", display_name="Eli", tier="core", role="player", presence="present")
        st.cast["e"] = CastMember(id="e", display_name="House Elves", tier="ephemeral", presence="present")
        st.cast["h"] = CastMember(id="h", display_name="Hermione Jean Granger", tier="side", presence="absent")
        persona = PlayerCharacter(id="p", name="Eli")
        text = ("*As the elf scurries off, Hermione Granger enters the Great Hall. Her eyes widen at the sight of Eli "
                "already there.*\n\n\"Hullo, Eli,\" *she greets him warmly.*")
        segs = cp.parse_segments(text, st, persona)
        self.assertEqual([s["speaker"] for s in segs], ["", "Hermione Jean Granger"])
        alone = cp.parse_segments('"More tea, sir?" it squeaks.', st, persona)
        self.assertEqual(alone[0]["speaker"], "House Elves")  # nobody else named: still the one in the scene


if __name__ == "__main__":
    unittest.main()
