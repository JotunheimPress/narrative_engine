"""What day it is (WORLD_ERAS_PLAN.md S-3).

    .venv/bin/python -m unittest campaign.tests.test_calendar
"""
from __future__ import annotations

import unittest

from pydantic import ValidationError

from campaign import calendar, narrator, service
from campaign.models import Scenario, SceneChange, World, WorldState
from campaign.ports import Refused
from campaign.tests.test_narrator import TurnsBase

TUE = "1994-10-04"                       # a Tuesday
# (today, the turn's words, the day after it, what is left as the time)
TABLE = [
    (TUE, "evening", TUE, "evening"), (TUE, "that night", TUE, "that night"), (TUE, "late night", TUE, "late night"),
    (TUE, "10:30", TUE, "10:30"), (TUE, "an hour later", TUE, "an hour later"),
    (TUE, "just before dawn", TUE, "just before dawn"), (TUE, "the sun sets", TUE, "the sun sets"),
    (TUE, "Christmas", TUE, "Christmas"), (TUE, "a few days later", TUE, "a few days later"),
    (TUE, "tomorrow", "1994-10-05", ""), (TUE, "The Next Morning", "1994-10-05", "Morning"),
    (TUE, "early the next morning", "1994-10-05", "early morning"), (TUE, "the following afternoon", "1994-10-05", "afternoon"),
    (TUE, "just before dawn the next day", "1994-10-05", "just before dawn"),
    (TUE, "the morning after", "1994-10-05", "morning"), (TUE, "the next day, noon", "1994-10-05", "noon"),
    (TUE, "the day after tomorrow", "1994-10-06", ""),
    (TUE, "Three days later", "1994-10-07", ""), (TUE, "3 days later, dusk", "1994-10-07", "dusk"),
    (TUE, "after three nights", "1994-10-07", ""), (TUE, "a couple of days later", "1994-10-06", ""),
    (TUE, "in two weeks", "1994-10-18", ""), (TUE, "a week later", "1994-10-11", ""), (TUE, "next week", "1994-10-11", ""),
    (TUE, "a fortnight later", "1994-10-18", ""), (TUE, "a month later", "1994-11-04", ""),
    (TUE, "Tuesday evening", TUE, "evening"), (TUE, "next Tuesday", "1994-10-11", ""), (TUE, "Friday", "1994-10-07", ""),
    (TUE, "Monday morning", "1994-10-10", "morning"), (TUE, "half past nine, Wednesday", "1994-10-05", "half past nine"),
    (TUE, "Tuesday 4 October 1994, evening", TUE, "evening"), (TUE, "5 October 1994", "1994-10-05", ""),
    (TUE, "October 31st, 1994, dusk", "1994-10-31", "dusk"), (TUE, "the 12th of October", "1994-10-12", ""),
    (TUE, "31 October", "1994-10-31", ""), (TUE, "1994-10-09", "1994-10-09", ""),
    (TUE, "October 1994", TUE, ""), (TUE, "6 October, 10:30", "1994-10-06", "10:30"),
    # no move: back, too far, or a day that isn't one
    (TUE, "3 October 1994", TUE, ""), (TUE, "1 October", TUE, ""), (TUE, "two days ago", TUE, "two days ago"),
    (TUE, "last Friday", TUE, "last Friday"), (TUE, "the night before", TUE, "the night before"),
    (TUE, "5 November 1994", TUE, ""), (TUE, "60 days later", TUE, ""), (TUE, "31 February 1995", TUE, ""),
    # the turn of a year, leap days, the ends of months
    ("1994-12-31", "the next morning", "1995-01-01", "morning"), ("1994-12-30", "2 January", "1995-01-02", ""),
    ("1996-02-28", "tomorrow", "1996-02-29", ""), ("1995-02-28", "tomorrow", "1995-03-01", ""),
    ("1996-02-20", "29 February", "1996-02-29", ""), ("1995-02-20", "29 February", "1995-02-20", ""),
    ("1995-01-31", "a month later", "1995-02-28", ""), ("1900-02-28", "tomorrow", "1900-03-01", ""),
    ("0998-05-01", "3 May 998", "0998-05-03", ""), ("9999-12-31", "tomorrow", "9999-12-31", "tomorrow"),
    # a world without days is left alone
    ("", "the next morning", "", "the next morning"), ("", "4 October 1994", "", "4 October 1994"),
]


class Words(unittest.TestCase):
    def test_the_table(self):
        self.assertGreaterEqual(len(TABLE), 40)
        for on, words, to, time in TABLE:
            with self.subTest(on=on, words=words):
                self.assertEqual((calendar.advance(on, words), calendar.time_of(words, on)), (to, time))

    def test_a_long_jump_is_the_players_to_ask_for(self):
        self.assertEqual(calendar.advance(TUE, "two months later", "I wait two months."), "1994-12-04")
        self.assertEqual(calendar.advance(TUE, "24 December 1994", "I stay until 24 December."), "1994-12-24")
        self.assertEqual(calendar.advance(TUE, "a year later", "I wait two months."), TUE)
        self.assertEqual(calendar.advance(TUE, "3 May 1990", "I remember 3 May 1990."), TUE)

    def test_a_day_set_by_hand_may_go_back(self):
        st = WorldState(on=TUE, date="evening")
        calendar.tell(st, "3 May 1990, dawn", by_hand=True)
        self.assertEqual((st.on, st.date, calendar.when(st)), ("1990-05-03", "dawn", "Thursday 3 May 1990, dawn"))

    def test_the_same_day_said_again_keeps_the_time(self):
        st = WorldState(on=TUE, date="evening")
        calendar.tell(st, "Tuesday 4 October 1994")
        self.assertEqual(calendar.when(st), "Tuesday 4 October 1994, evening")
        calendar.tell(st, "tomorrow")
        self.assertEqual(calendar.when(st), "Wednesday 5 October 1994")      # another day: its hour isn't known

    def test_days_are_checked_where_they_are_written(self):
        self.assertEqual(World(starts=" 1994-09-01 ").starts, "1994-09-01")
        for bad in ("September", "1994-13-01"):
            with self.assertRaises(ValidationError):
                World(starts=bad)
            with self.assertRaises(ValidationError):
                Scenario(starts_on=bad)
        self.assertEqual(WorldState(on="soon").on, "")


class Played(TurnsBase):
    def setUp(self):
        super().setUp()
        self.t.catalog.worlds.save(self.world.model_copy(update={"starts": "1994-09-01"}))
        self.dated = self.play()

    def play(self, **kw):
        sc = self.t.catalog.scenarios.save(self.sc.model_copy(update=kw))
        self.cid = service.start(self.t, self.world.id, self.player.id, sc.id).campaign.id
        return self.cid

    def state(self):
        return self.t.campaigns.load_state(self.cid)

    def test_where_a_campaign_starts(self):
        self.assertEqual((self.state().on, self.state().date), ("1994-09-01", "Spring"))
        self.play(starts_on=TUE, start_date="4 October 1994, dusk")
        self.assertEqual((self.state().on, self.state().date), (TUE, "dusk"))

    def test_turns_move_the_day_and_the_prompt_says_it(self):
        self.model.tokens = ["The night passes.\n\n[Mara Vell] \"Up you get.\""]
        self.model.extract = '{"time": "the next morning"}'
        done = self.turn("I sleep.")[-1]
        st = self.state()
        self.assertEqual((st.on, st.date), ("1994-09-02", "morning"))
        self.assertEqual((done["on"], done["date"]), ("1994-09-02", "morning"))
        p = service.load(self.t, self.cid)
        scene = service.scene_for(p, self.t, "I get up.")
        for c in (narrator.compile_turn(scene, 8192), narrator.compile_core(scene, p.state.cast[self.mara.id], 8192)):
            self.assertIn("Date: Friday 2 September 1994, morning", "\n".join(m["content"] for m in c.messages))
        service.rollback(self.t, self.cid, 1)
        self.assertEqual((self.state().on, self.state().date), ("1994-09-01", "Spring"))

    def test_the_scene_form_sets_any_day(self):
        service.change_scene(self.t, self.cid, SceneChange(on="1990-05-03", date="dawn", present=[]))
        self.assertEqual((self.state().on, self.state().date), ("1990-05-03", "dawn"))
        service.change_scene(self.t, self.cid, SceneChange(date="24 December 1994, dusk", present=[]))
        self.assertEqual((self.state().on, self.state().date), ("1994-12-24", "dusk"))
        with self.assertRaisesRegex(Refused, "written like"):
            service.change_scene(self.t, self.cid, SceneChange(on="soon", present=[]))
        view = service.player_view(self.t, self.cid)
        self.assertEqual(view["scene"]["on"], "1994-12-24")

    def test_a_world_without_dates_keeps_its_words(self):
        self.t.catalog.worlds.save(self.world)
        self.play()
        self.model.tokens = ["The night passes."]
        self.model.extract = '{"time": "the next morning"}'
        self.turn("I sleep.")
        self.assertEqual((self.state().on, self.state().date), ("", "the next morning"))


if __name__ == "__main__":
    unittest.main()
