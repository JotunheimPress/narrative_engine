"""The storyteller (STORY_CIRCLE_PLAN.md): story circles in a campaign's state, planned, pressed for and landed.

    .venv/bin/python -m unittest campaign.tests.test_story
"""
from __future__ import annotations

import json
import unittest

from campaign import service, story
from campaign.models import CampaignOptions, CampaignOptionsRequest, Event, StoryBeat, StoryCircle, WorldState
from campaign.tests.test_narrator import TurnsBase
from rhapsode import beats as rhapsode_beats

PLAN = "SECRET-circle-7f3a"


def circle(**kw) -> StoryCircle:
    kw.setdefault("beats", [StoryBeat(n=n, intent=f"{PLAN} {n}", status="now" if n == 1 else "ahead")
                            for n in range(1, 9)])
    return StoryCircle(**{"title": PLAN, "owner": "wren", "want": "to go home", "need": PLAN, **kw})


class Table(unittest.TestCase):
    def test_the_beats_are_rhapsodes(self):
        self.assertEqual([(b.n, b.name) for b in story.BEATS], [(b.index, b.name) for b in rhapsode_beats.BEATS])

    def test_a_circle_has_eight_beats_in_order(self):
        self.assertEqual([b.n for b in StoryCircle().beats], list(range(1, 9)))
        with self.assertRaises(ValueError):
            StoryCircle(beats=[StoryBeat(n=1)])

    def test_an_unknown_mode_is_off_and_an_unknown_status_refused(self):
        self.assertEqual(CampaignOptions(story="loud").story, "off")
        with self.assertRaises(ValueError):
            StoryCircle(status="???")

    def test_an_old_state_has_no_circles(self):
        self.assertEqual(WorldState.model_validate({"location": "The pier"}).circles, [])


class Stored(TurnsBase):
    def put(self, *circles):
        st = self.t.campaigns.load_state(self.cid)
        st.circles = list(circles)
        return self.t.campaigns.commit(self.cid, [Event(type="note", source="system")], st, st.state_revision)

    def test_rollback_and_branch_keep_the_circles_of_their_revision(self):
        before = self.t.campaigns.load_state(self.cid).state_revision
        with_one = self.put(circle(current=1)).state_revision
        self.put(circle(current=1), circle(kind="episode"))
        service.set_options(self.t, self.cid, CampaignOptionsRequest(story="hidden", story_want="to go home"))
        b = service.branch(self.t, self.cid, with_one)
        self.assertEqual(len(b.state.circles), 1)
        self.assertEqual((b.campaign.options.story, b.campaign.options.story_want), ("hidden", "to go home"))
        service.rollback(self.t, self.cid, with_one)
        self.assertEqual(len(self.t.campaigns.load_state(self.cid).circles), 1)
        service.rollback(self.t, self.cid, before)
        self.assertEqual(self.t.campaigns.load_state(self.cid).circles, [])

    def test_no_view_debug_or_export_holds_the_plan(self):
        self.put(circle())
        for out in (service.view(self.t, self.cid), service.player_view(self.t, self.cid),
                    service.debug(self.t, self.cid), service.export(self.t, self.cid),
                    service.export(self.t, self.cid, secrets=True)):
            self.assertNotIn(PLAN, json.dumps(out, default=str))


if __name__ == "__main__":
    unittest.main()
