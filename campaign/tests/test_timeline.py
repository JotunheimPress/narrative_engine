"""An era's timeline (WORLD_ERAS_PLAN.md S-4).

    .venv/bin/python -m unittest campaign.tests.test_timeline
"""
from __future__ import annotations

import json
import unittest

from pydantic import ValidationError

from campaign import layers, service, timeline
from campaign.models import (CharacterKnowledge, Event, EventMark, EventMarkRequest, Scenario, SceneChange, TimelineEvent,
                             World, WorldState)
from campaign.ports import NotFound, Refused
from campaign.tests.test_narrator import TurnsBase


def ev(id, on, what="", **kw):
    return TimelineEvent(id=id, name=kw.pop("name", id.title()), on=on, what=what or f"{id} happens.", **kw)


EVENTS = [ev("fair", "1994-10-20", until="1994-10-22"), ev("storm", "1994-10-06"), ev("vote", "1994-10-12", after="narrator"),
          ev("wreck", "1994-09-10"), ev("off", "1994-10-05", enabled=False)]


class Rules(unittest.TestCase):
    def test_what_an_event_may_be(self):
        for bad in ({"on": ""}, {"on": "soon"}, {"on": "1994-10-04", "until": "1994-10-01"}):
            with self.assertRaises(ValidationError):
                TimelineEvent(**bad)
        e = TimelineEvent(on="1994-10-04", what="x " * 500, after="everybody")
        self.assertEqual((len(e.what) <= 600, e.after), (True, "narrator"))
        with self.assertRaises(ValidationError):
            World(starts="1994-09-01", timeline=[ev(str(i), "1994-10-01") for i in range(201)])

    def test_a_jump_marks_everything_in_between_in_order_and_once(self):
        st = WorldState(on="1994-10-21")
        self.assertEqual(timeline.settle(st, EVENTS), ["wreck", "storm", "vote"])      # the fair is still on
        self.assertEqual(timeline.settle(st, EVENTS), [])
        self.assertEqual((st.timeline["storm"].by, st.timeline["storm"].on), ("date", "1994-10-06"))

    def test_an_event_is_not_over_on_its_own_day(self):
        st = WorldState(on="1994-10-06")
        self.assertEqual(timeline.settle(st, EVENTS), ["wreck"])

    def test_what_the_story_did_stays(self):
        st = WorldState(on="1994-11-01", timeline={"storm": EventMark(status="prevented", by="story"),
                                                   "vote": EventMark(status="changed", note="They tied.", by="story")})
        self.assertEqual(timeline.settle(st, EVENTS), ["wreck", "fair"])
        self.assertEqual([st.timeline[x].status for x in ("storm", "vote")], ["prevented", "changed"])
        st.on = "1994-10-01"                                       # set back by hand: only the day's own marks go
        timeline.settle(st, EVENTS)
        self.assertEqual(sorted(st.timeline), ["storm", "vote", "wreck"])

    def test_a_world_without_a_day_marks_nothing(self):
        st = WorldState()
        self.assertEqual((timeline.settle(st, EVENTS), st.timeline), ([], {}))

    def test_the_storys_events_join_the_eras(self):
        w = World(starts="1994-09-01", timeline=EVENTS)
        got = layers.compose(w, None, Scenario(timeline=[ev("s2", "1994-10-06", name="Storm"), ev("own", "1994-10-07")],
                                               leaves_out=["vote"]))
        self.assertEqual([e.id for e in got.timeline], ["fair", "wreck", "off", "s2", "own"])


class Played(TurnsBase):
    def setUp(self):
        super().setUp()
        self.world = self.t.catalog.worlds.save(self.world.model_copy(update={
            "starts": "1994-10-04", "timeline": EVENTS + [ev("secret", "1994-10-05", "A door opens.", access=[self.mara.id],
                                                             after="restricted")]}))
        self.cid = service.start(self.t, self.world.id, self.player.id, self.sc.id).campaign.id

    def state(self):
        return self.t.campaigns.load_state(self.cid)

    def go(self, day):
        service.change_scene(self.t, self.cid, SceneChange(on=day, present=[self.mara.id]))

    def told(self, **kw):
        return service.timeline(self.t, self.cid, **kw)["events"]

    def test_one_from_before_the_campaign_has_happened(self):
        self.assertEqual(list(self.state().timeline), ["wreck"])
        self.assertEqual([(e["id"], e["status"]) for e in self.told()], [("wreck", "happened")])

    def test_a_turn_that_moves_the_day_marks_and_a_rollback_unmarks(self):
        self.model.tokens, self.model.extract = ["Three days go by."], '{"time": "three days later"}'
        self.turn("I wait out the weather.")
        rev = self.state().state_revision
        self.assertEqual(sorted(self.state().timeline), ["secret", "storm", "wreck"])
        branch = service.branch(self.t, self.cid, 1).campaign.id
        self.assertEqual(list(self.t.campaigns.load_state(branch).timeline), ["wreck"])
        self.assertEqual(self.t.campaigns.load_state(service.branch(self.t, self.cid, rev).campaign.id).on, "1994-10-07")
        service.rollback(self.t, self.cid, 1)
        self.assertEqual(list(self.state().timeline), ["wreck"])

    def test_the_player_is_told_only_what_has_passed_and_they_may_know(self):
        self.go("1994-10-13")
        self.assertEqual([e["id"] for e in self.told()], ["wreck", "storm"])      # not the vote, the secret or the fair
        st = self.state()
        st.knowledge.append(CharacterKnowledge(character_id=st.player().id, fact_id="secret"))
        self.t.campaigns.commit(self.cid, [Event(type="note")], st, st.state_revision)
        self.assertEqual([e["id"] for e in self.told()], ["wreck", "secret", "storm"])
        every = self.told(secrets=True)
        self.assertEqual([(e["id"], e["passed"]) for e in every][-1], ("fair", False))
        self.assertEqual(len(every), 5)

    def test_a_mark_is_corrected_once_the_day_has_passed(self):
        with self.assertRaises(NotFound):
            service.mark_event(self.t, self.cid, "storm", EventMarkRequest(status="prevented"))
        self.go("1994-10-13")
        out = service.mark_event(self.t, self.cid, "storm", EventMarkRequest(status="prevented", note="It blew over."))
        self.assertEqual((out["event"]["status"], out["event"]["text"], out["event"]["by"]),
                         ("prevented", "It didn't happen. It blew over.", "player"))
        self.assertEqual([e["status"] for e in self.told()], ["happened", "prevented"])
        service.mark_event(self.t, self.cid, "storm", EventMarkRequest())          # taken away: the day decides again
        self.assertEqual(self.state().timeline["storm"].by, "date")

    def test_a_gm_marks_a_coming_one_and_no_view_shows_it(self):
        service.mark_event(self.t, self.cid, "fair", EventMarkRequest(status="changed", note="FAIR-MOVED"), secrets=True)
        for out in (service.view(self.t, self.cid), service.player_view(self.t, self.cid), self.told(),
                    service.debug(self.t, self.cid) if self.t.campaigns.read_timeline(self.cid)[-1].type == "narration" else {}):
            text = json.dumps(out, default=str)
            self.assertNotIn("FAIR-MOVED", text)
            self.assertNotIn("fair happens", text)
        self.go("1994-10-23")
        self.assertEqual(self.told()[-1]["text"], "FAIR-MOVED")

    def test_a_timeline_needs_an_era_with_dates(self):
        for w in (World(timeline=EVENTS), World(kind="setting", starts="1994-01-01", timeline=EVENTS),
                  World(starts="1994-10-04", ends="1994-10-01")):
            with self.assertRaises(Refused):
                layers.check(self.t, w)


if __name__ == "__main__":
    unittest.main()
