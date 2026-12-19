"""A campaign scene stays where it is unless the player moves it, and the fuller it is the harder it
is to join (WHIMSY_PARITY_PLAN.md S-17; Whimsy #131, campaign/scene_limits.py, cast.join_gap). The
scene buttons are offered as `direction` presets (Whimsy #58).

    .venv/bin/python -m unittest campaign.tests.test_scene_limits
"""
from __future__ import annotations

import json
import unittest

from campaign import cast, narrator as cp, scene_limits as sl, service, state as cs
from campaign.models import CastMember, PlayerCharacter, Scenario, WorldState
from campaign.tests.test_api import ApiBase
from campaign.tests.test_narrator import TurnsBase, scene

BEAT = {b["id"]: b["direction"] for b in sl.SCENE_BEATS}
ELI = PlayerCharacter(id="p", name="Eli")
WANDWORK = ("Ron is in the right direction... it really is more intuitive than you think. With "
            "wandwork... you make the intent, then the wand is the conduit for power.")


def _room(others=3, tier="side", **fields):
    st = WorldState(location="Common Room", **fields)
    st.cast["p"] = CastMember(id="p", display_name="Eli", tier="core", role="player", presence="present")
    for i in range(others):
        st.cast[f"m{i}"] = CastMember(id=f"m{i}", display_name=f"Friend{i}", tier=tier, presence="present")
    st.cast["t"] = CastMember(id="t", display_name="Professor McGonagall", tier="side", presence="absent")
    st.cast["u"] = CastMember(id="u", display_name="Old Tom", tier="side", presence="absent")
    return st


def _seg(name, mid, text="Hello."):
    return {"speaker": name, "member_id": mid, "text": text}


def _apply(st, proposal, limits, text="Narrator: McGonagall and Old Tom are here.", speakers=()):
    return cs.apply(st, proposal, persona=ELI, templates={}, candidates=[], speakers=list(speakers),
                    turn_text=text, event_id="e", limits=limits)


class Moves(unittest.TestCase):
    def test_only_the_players_words_or_a_button_move_the_scene(self):
        for text, direction, moves in [
                (WANDWORK, "", False), ("I sit in the chair opposite Hermione.", "", False),
                ("I head to the library.", "", True), ("I jump in.", "", True),
                ("Let's go back to the tower.", "", True), ("", BEAT["move"], True), ("", BEAT["time"], True),
                ("", BEAT["describe"], False), ("", "We go up to the roof.", True)]:
            with self.subTest(text=text or direction[:20]):
                self.assertIs(sl.turn_limits(_room(), text, direction).may_move, moves)

    def test_an_unasked_move_is_refused_and_an_asked_one_goes_through(self):
        st = _room()
        r = _apply(st, {"place": "Transfiguration Classroom"}, sl.turn_limits(st, WANDWORK))
        self.assertEqual(st.location, "Common Room")
        self.assertFalse(r.scene_changed)
        self.assertEqual(r.rejected[-1]["reason"], "the player didn't go anywhere")
        st = _room()
        self.assertTrue(_apply(st, {"place": "Library"}, sl.turn_limits(st, "I head out.")).scene_changed)
        st = _room()                                         # naming the place is enough
        self.assertTrue(_apply(st, {"place": "The Library"}, sl.turn_limits(st, "The library, then.")).scene_changed)
        st = _room()                                         # but not a plain word of it
        self.assertFalse(_apply(st, {"place": "The Great Hall"}, sl.turn_limits(st, "What a hall.")).scene_changed)

    def test_a_heading_always_goes_from_the_text_and_is_kept_on_the_limits(self):
        segs = [_seg("", "", "# Classroom\n\nThe fire crackles."), _seg("Friend0", "m0"), _seg("", "", "## Hall")]
        limits = sl.TurnLimits()
        self.assertEqual([s["text"] for s in sl.strip_headings(segs, limits)], ["The fire crackles.", "Hello."])
        self.assertEqual((limits.narrated_place, limits.narrated_time), ("Classroom", ""))
        moved = sl.TurnLimits(may_move=True)
        self.assertEqual([s["text"] for s in sl.strip_headings(segs, moved)], ["The fire crackles.", "Hello."])
        self.assertEqual(sl.strip_headings(segs, None), segs)
        voiced = [_seg("Friend0", "m0", "# Great Hall — Morning\nHi.")]          # a core AI's heading too
        limits = sl.TurnLimits()
        self.assertEqual([s["text"] for s in sl.strip_headings(voiced, limits)], ["Hi."])
        self.assertEqual((limits.narrated_place, limits.narrated_time), ("Great Hall", "Morning"))
        only = [_seg("", "", "# Classroom")]
        self.assertEqual(sl.strip_headings(only, sl.TurnLimits()), only)          # never left empty


    def test_a_buttons_own_words_dont_count_as_the_players(self):
        st = _room()
        r = _apply(st, {"place": "Vivid Detail Street"}, sl.turn_limits(st, "", BEAT["describe"]))
        self.assertFalse(r.scene_changed)


class Room(unittest.TestCase):
    def test_the_scale(self):
        for others, gap, quiet in [(0, 2, 3), (2, 2, 3), (3, 5, 2), (4, 5, 2), (5, None, 1), (8, None, 1)]:
            self.assertEqual((cast.join_gap(others), cast.quiet_turns(others)), (gap, quiet))

    def test_a_nearly_empty_scene_can_take_someone_then_waits(self):
        st = _room(2)
        self.assertTrue(cast.arrivals_open(st))
        cast.note_turn(st, ["t"])
        self.assertFalse(cast.arrivals_open(st))
        cast.note_turn(st, [])
        self.assertFalse(cast.arrivals_open(st))
        cast.note_turn(st, [])
        self.assertTrue(cast.arrivals_open(st))

    def test_a_room_of_three_waits_from_the_start_of_the_scene(self):
        st = _room(3)
        self.assertFalse(cast.arrivals_open(st))
        for _ in range(4):
            cast.note_turn(st, [])
        self.assertFalse(cast.arrivals_open(st))
        cast.note_turn(st, [])
        self.assertTrue(cast.arrivals_open(st))

    def test_a_full_room_never_opens_and_a_new_scene_starts_counting_again(self):
        st = _room(5, scene_turn=50)
        self.assertFalse(cast.arrivals_open(st))
        st.last_arrival = 40
        cast.change_scene(st, "Hall", None, ["m0"])
        self.assertEqual((st.scene_turn, st.last_arrival), (0, -99))
        self.assertTrue(cast.arrivals_open(st))

    def test_a_fuller_room_fades_minor_characters_sooner(self):
        st = _room(5, tier="ephemeral")
        cast.fade_quiet(st, [])
        self.assertTrue(all(st.cast[f"m{i}"].presence == "nearby" for i in range(5)))

    def test_a_pinned_character_stays_and_a_side_character_only_keeps_count(self):
        st = _room(5, tier="ephemeral")
        st.cast["m0"].pinned = True
        cast.fade_quiet(st, [])
        self.assertEqual(st.cast["m0"].presence, "present")
        st = _room(5)
        cast.fade_quiet(st, ["m1"])
        self.assertEqual([st.cast[f"m{i}"].quiet for i in range(3)], [1, 0, 1])
        self.assertTrue(all(st.cast[f"m{i}"].presence == "present" for i in range(5)))

    def test_past_the_limit_the_least_involved_side_characters_step_back(self):
        st = _room(7)
        st.cast["m0"].quiet, st.cast["m1"].quiet = 4, 3
        st.cast["m2"].pinned = True
        self.assertEqual(cast.thin_room(st, ["m3"]), ["m0", "m1"])
        self.assertEqual(len(cast.others_here(st)), 5)
        self.assertEqual(st.cast["m2"].presence, "present")

    def test_the_core_ai_and_minor_characters_never_thin_the_room(self):
        st = _room(6)
        st.cast["m0"].role, st.cast["m0"].tier, st.cast["m0"].quiet = "primary_ai", "core", 9
        st.cast["m1"].tier, st.cast["m1"].quiet = "ephemeral", 8
        self.assertEqual(cast.thin_room(st, []), ["m2"])
        st = _room(7)
        self.assertEqual(cast.thin_room(st, [f"m{i}" for i in range(7)]), [])      # all took part: nobody goes

    def test_the_turn_steps_back_the_extra_people(self):
        st = _room(7)
        st.cast["m6"].quiet = 3
        r = _apply(st, {}, None, text="Narrator: Quiet.")
        self.assertIn("Friend6 stepped back (nearby)", r.accepted)


class Newcomers(unittest.TestCase):
    def test_a_newcomer_who_may_not_join_loses_their_paragraphs(self):
        st = _room(3)
        segs = [_seg("Friend0", "m0"), _seg("Professor McGonagall", "t"), _seg("", "", "Rain falls.")]
        out, dropped = sl.gate_newcomers(segs, st, sl.turn_limits(st, WANDWORK))
        self.assertTrue(dropped)
        self.assertEqual([s["speaker"] for s in out], ["Friend0", ""])

    def test_someone_the_player_names_gets_in_even_a_full_room(self):
        st = _room(5)
        limits = sl.turn_limits(st, "I ask McGonagall what she thinks.")
        out, dropped = sl.gate_newcomers([_seg("Professor McGonagall", "t"), _seg("Old Tom", "u")], st, limits)
        self.assertTrue(dropped)
        self.assertEqual([s["member_id"] for s in out], ["t"])

    def test_someone_arrives_lets_in_one_person(self):
        st = _room(5)
        limits = sl.turn_limits(st, "", BEAT["arrive"])
        self.assertTrue(limits.someone_arrives)
        out, _ = sl.gate_newcomers([_seg("Old Tom", "u"), _seg("Old Tom", "u"), _seg("A Stranger", ""),
                                    _seg("Professor McGonagall", "t")], st, limits)
        self.assertEqual([s["speaker"] for s in out], ["Old Tom", "Old Tom"])

    def test_an_open_room_lets_in_one_and_generic_voices_and_the_answering_voice_always_speak(self):
        st = _room(2)
        segs = [_seg("A Stranger", ""), _seg("Old Tom", "u"), _seg("Crowd", ""), _seg("Professor McGonagall", "t")]
        out, dropped = sl.gate_newcomers(segs, st, sl.turn_limits(st, WANDWORK), voice="t")
        self.assertTrue(dropped)
        self.assertEqual([s["speaker"] for s in out], ["A Stranger", "Crowd", "Professor McGonagall"])

    def test_who_the_player_invites(self):
        st = _room(2)
        st.cast["t"].status = "archived"
        limits = sl.turn_limits(st, "I wave at Friend0, Eli and Professor McGonagall.", "Old Tom comes over.")
        self.assertEqual(limits.invited, {"u"})                     # named in the note; not here, me or archived

    def test_a_turn_with_only_newcomers_is_not_left_empty(self):
        st = _room(5)
        segs = [_seg("Old Tom", "u")]
        self.assertEqual(sl.gate_newcomers(segs, st, sl.TurnLimits()), (segs, False))
        self.assertEqual(sl.gate_newcomers(segs, st, None), (segs, False))

    def test_the_record_keeps_to_the_same_limit(self):
        st = _room(5)
        r = _apply(st, {"arrived": ["Old Tom"]}, sl.turn_limits(st, WANDWORK))
        self.assertEqual(st.cast["u"].presence, "absent")
        self.assertEqual(r.rejected[-1]["reason"], "the scene has no room for anyone new yet")
        st = _room(5)
        _apply(st, {"arrived": ["Old Tom"]}, sl.turn_limits(st, "Old Tom, over here!"))
        self.assertEqual(st.cast["u"].presence, "present")

    def test_the_open_slot_takes_one_arrival_and_someone_arrives_one_per_turn(self):
        st = _room(2)
        r = _apply(st, {"arrived": ["Old Tom", "Professor McGonagall"]}, sl.turn_limits(st, WANDWORK))
        self.assertEqual((st.cast["u"].presence, st.cast["t"].presence), ("present", "absent"))
        self.assertEqual(st.last_arrival, st.scene_turn)
        st = _room(5)
        r = _apply(st, {"arrived": ["Old Tom"]}, sl.turn_limits(st, "", BEAT["arrive"]))
        self.assertEqual(r.accepted, ["Old Tom arrived"])
        st = _room(5)
        st.last_arrival = st.scene_turn                      # someone already came in this turn
        r = _apply(st, {"arrived": ["Old Tom"]}, sl.turn_limits(st, "", BEAT["arrive"]))
        self.assertEqual(st.cast["u"].presence, "absent")

    def test_someone_the_room_turned_away_comes_in_when_shown_again(self):
        # #166: Hermione walked in with Harry; the room took Harry, and she stayed away for good.
        st = _room(5)
        _apply(st, {"arrived": ["Old Tom"]}, sl.turn_limits(st, WANDWORK))
        self.assertEqual((st.cast["u"].presence, st.turned_away), ("absent", {"u": 0}))
        cast.note_turn(st, [])
        segs = [_seg("Friend0", "m0"), _seg("Old Tom", "u")]
        self.assertEqual(sl.gate_newcomers(segs, st, sl.turn_limits(st, WANDWORK)), (segs, False))
        r = _apply(st, {"arrived": ["Old Tom"]}, sl.turn_limits(st, WANDWORK))
        self.assertEqual((st.cast["u"].presence, st.turned_away), ("present", {}))
        self.assertIn("Old Tom arrived", r.accepted)

    def test_turned_away_lasts_only_a_few_turns(self):
        st = _room(5)
        _apply(st, {"arrived": ["Old Tom"]}, sl.turn_limits(st, WANDWORK))
        for _ in range(cast.TURNED_AWAY_TURNS + 1):
            cast.note_turn(st, [])
        segs = [_seg("Friend0", "m0"), _seg("Old Tom", "u")]
        self.assertTrue(sl.gate_newcomers(segs, st, sl.turn_limits(st, WANDWORK))[1])
        r = _apply(st, {"arrived": ["Old Tom"]}, sl.turn_limits(st, WANDWORK))
        self.assertEqual(st.cast["u"].presence, "absent")
        self.assertEqual(r.rejected[-1]["reason"], "the scene has no room for anyone new yet")

    def test_someone_who_came_in_another_way_is_no_longer_turned_away(self):
        st = _room(5)
        _apply(st, {"arrived": ["Old Tom"]}, sl.turn_limits(st, WANDWORK))
        st.cast["u"].presence = "present"                     # he spoke: the cast pass brought him in
        cast.note_turn(st, [])
        _apply(st, {}, sl.turn_limits(st, WANDWORK))
        self.assertEqual(st.turned_away, {})

    def test_a_new_scene_forgets_who_was_turned_away(self):
        st = _room(5)
        _apply(st, {"arrived": ["Old Tom"]}, sl.turn_limits(st, WANDWORK))
        cast.change_scene(st, "The yard", None, [m for m in st.present()])
        self.assertEqual(st.turned_away, {})

    def test_someone_already_here_or_speaking_isnt_a_newcomer(self):
        st = _room(5)
        r = _apply(st, {"arrived": ["Friend0", "Old Tom"]}, sl.turn_limits(st, WANDWORK), speakers=["u"])
        self.assertEqual(st.cast["u"].presence, "present")
        self.assertNotIn("the scene has no room for anyone new yet", [x["reason"] for x in r.rejected])


class Told(unittest.TestCase):
    def crowd(self, sc):
        for i in range(3):
            sc.state.cast[f"x{i}"] = CastMember(id=f"x{i}", display_name=f"Extra{i}", tier="ephemeral",
                                                presence="present")

    def test_the_narrator_is_told_the_limits(self):
        sc = scene(player_input="I look around.")
        self.crowd(sc)
        sc.limits = sl.turn_limits(sc.state, sc.player_input)
        text = cp.system_text(cp.compile_turn(sc, 8192).messages)
        self.assertIn("[The scene stays in The pier: don't move it anywhere else or write a location heading. "
                      "Time doesn't jump ahead in this turn. "
                      "Nobody else comes in: only the people in the scene speak or act.]", text)
        sc.limits = None
        self.assertNotIn("The scene stays in", cp.system_text(cp.compile_turn(sc, 8192).messages))

    def test_the_lines_for_a_named_guest_someone_arrives_and_an_open_room(self):
        st = _room(2)
        st.location = "The pier"
        self.assertEqual(sl.prompt_line(sl.turn_limits(st, "I wave at Old Tom."), st, "Eli"),
                         "The scene stays in The pier: don't move it anywhere else or write a location heading. "
                         "Time doesn't jump ahead in this turn. "
                         "Old Tom may join, since Eli named them. At most one other person may come in, "
                         "and only if the story needs it.")
        st = _room(5)
        self.assertEqual(sl.prompt_line(sl.turn_limits(st, "I head out.", BEAT["arrive"]), st, "Eli"),
                         "This turn moves on to a new place. Begin with one heading line: '# <place> — <time of day>', "
                         "using the place and time the story has now reached. Time doesn't jump ahead in this turn. "
                         "One new person may arrive.")
        self.assertEqual(sl.prompt_line(sl.turn_limits(st, "I ask Old Tom.", ""), st, "Eli", core=True),
                         "The scene stays in Common Room: don't move it anywhere else or write a location heading. "
                         "Time doesn't jump ahead in this turn.")
        self.assertIn("Apart from them, nobody else comes in", sl.prompt_line(sl.turn_limits(st, "I ask Old Tom."), st, "Eli"))
        self.assertEqual(sl.prompt_line(None, st, "Eli"), "")

    def test_the_core_ai_is_told_only_where_the_scene_is(self):
        sc = scene(player_input="I look around.")
        cast.change(sc.state, "mara", "promote", tier="core")
        sc.limits = sl.turn_limits(sc.state, sc.player_input)
        text = cp.system_text(cp.compile_core(sc, sc.state.cast["mara"], 8192).messages)
        self.assertIn("[The scene stays in The pier", text)
        self.assertNotIn("Nobody else comes in", text)


class Beats(unittest.TestCase):
    def test_the_built_in_buttons_then_the_scenarios_own_cleaned(self):
        sc = Scenario(scene_beats=[{"label": " Ask  her ", "direction": "She tells a secret.", "target": "core"},
                                   {"label": "No text"}, "bad",
                                   {"label": "x" * 50, "direction": "y" * 400, "target": "someone", "fill": 1}]
                      + [{"label": f"B{i}", "direction": "Go."} for i in range(8)])
        self.assertEqual(sc.scene_beats[0], {"label": "Ask her", "direction": "She tells a secret.", "target": "core",
                                             "fill": False})
        self.assertEqual((len(sc.scene_beats[1]["label"]), len(sc.scene_beats[1]["direction"]),
                          sc.scene_beats[1]["target"], sc.scene_beats[1]["fill"]), (32, 300, "narrator", True))
        self.assertEqual(len(sc.scene_beats), sl.SCENE_BEAT_MAX)
        out = sl.beats(sc)
        self.assertEqual([b["id"] for b in out][:6], ["time", "describe", "arrive", "stakes", "move", "scen0"])
        self.assertTrue(all(b["target"] == "narrator" and b["fill"] is False for b in out[:5]))
        self.assertEqual(len(sl.beats(None)), 5)


class Turns(TurnsBase):
    def test_a_turn_holds_its_place_and_lets_in_one_newcomer(self):
        self.model.tokens = ['# The Lighthouse\n\n[Mara Vell] "Again?"\n\n[Old Tom] "Evening."\n\n[Gull Keeper] "Hi!"']
        self.model.extract = json.dumps({"place": "The Lighthouse"})
        done = self.turn("I knock.")[-1]
        st = self.t.campaigns.load_state(self.cid)
        narr = [e for e in self.t.campaigns.read_timeline(self.cid) if e.type == "narration"][-1]
        self.assertEqual(st.location, "The pier")
        self.assertNotIn("Lighthouse", narr.payload["text"])
        self.assertIn("Old Tom", narr.payload["text"])
        self.assertNotIn("Hi!", narr.payload["text"])
        self.assertTrue(done["tidied"])
        self.assertEqual((st.last_arrival, st.scene_turn), (1, 1))
        self.assertIn("[The scene stays in The pier", "\n".join(m["content"] for m in self.model.prompts[-1][0]))

    def test_change_of_scene_moves_it(self):
        self.model.tokens = ['# The Lighthouse\n\n[Mara Vell] "Up we go."']
        self.model.extract = json.dumps({"place": "The Lighthouse"})
        self.turn("", direction=BEAT["move"])
        st = self.t.campaigns.load_state(self.cid)
        self.assertEqual((st.location, st.scene_turn), ("The Lighthouse", 0))

    def test_the_late_extraction_keeps_to_the_limits_too(self):
        self.model.tokens = ['[Mara Vell] "Again?"']
        self.model.extract = json.dumps({"place": "The Lighthouse"})
        out = self.turn("I knock.", changes_after=True)
        self.assertIn("the player didn't go anywhere", [x["reason"] for x in
                      self.t.campaigns.read_events(self.cid)[-1].payload["rejected"]])
        self.assertEqual(out[-1]["location"], "The pier")


class View(ApiBase):
    def test_the_campaign_view_lists_the_scene_buttons(self):
        cid, *_ = self.start()
        beats = self.c.get(f"{self.base}/campaigns/{cid}").json()["beats"]
        self.assertEqual([b["id"] for b in beats], ["time", "describe", "arrive", "stakes", "move"])


if __name__ == "__main__":
    unittest.main()
