"""An era's timeline (WORLD_ERAS_PLAN.md S-4).

    .venv/bin/python -m unittest campaign.tests.test_timeline
"""
from __future__ import annotations

import asyncio
import json
import unittest

from pydantic import ValidationError

from campaign import layers, narrator, service, timeline
from campaign.models import (CharacterKnowledge, Event, EventMark, EventMarkRequest, Scenario, SceneChange, SceneRecord,
                             TimelineEvent,
                             World, WorldState)
from campaign.jobs import Yielded
from campaign.ports import NotFound, Refused
from campaign.tests.test_narrator import TurnsBase
from campaign.tests.test_story import Planner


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

    def test_what_they_were_told_of_beforehand_is_coming_and_nothing_else(self):
        coming = lambda: service.timeline(self.t, self.cid)["coming"]                 # noqa: E731
        self.assertEqual(coming(), [])                                 # the storm, the vote and the fair aren't hinted at
        w = self.t.catalog.worlds.get(self.world.id)
        w.timeline = [e.model_copy(update={"access": [self.player.id]}) if e.id == "storm" else e for e in w.timeline]
        self.t.catalog.worlds.save(w)
        service.mark_event(self.t, self.cid, "storm", EventMarkRequest(status="prevented", note="Hush."), secrets=True)
        self.assertEqual([(e["id"], sorted(e)) for e in coming()], [("storm", ["id", "name", "on", "text", "until"])])
        self.assertNotIn("Hush.", str(coming()))
        self.go("1994-10-13")
        self.assertEqual(coming(), [])
        self.assertNotIn("coming", service.timeline(self.t, self.cid, secrets=True))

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


class Prompts(TurnsBase):
    COMING = [ev("ball", "1994-10-10", "BALL-9c1 opens."), ev("raid", "1994-10-08", "RAID-9c1 comes.", access=["MARA"]),
              ev("late", "1994-12-24", "LATE-9c1 comes.")]
    PAST = [ev("flood", "1994-10-01", "FLOOD-9c1 rose."), ev("theft", "1994-10-02", "THEFT-9c1 was done.", after="restricted",
                                                              access=["MARA"]),
            ev("old", "1994-05-01", "OLD-9c1 was built.")]
    TODAY = [ev("market", "1994-10-03", "MARKET-9c1 is on.", until="1994-10-05")]

    def setUp(self):
        super().setUp()
        events = [e.model_copy(update={"access": [self.mara.id for _ in e.access]}) for e in self.COMING + self.PAST + self.TODAY]
        self.t.catalog.worlds.save(self.world.model_copy(update={"starts": "1994-10-04", "timeline": events}))
        self.cid = service.start(self.t, self.world.id, self.player.id, self.sc.id).campaign.id

    def prompt(self, member="", cid=None):
        p = service.load(self.t, cid or self.cid)
        scene = service.scene_for(p, self.t, "I look around.")
        c = narrator.compile_core(scene, p.state.cast[member], 16384) if member else narrator.compile_turn(scene, 16384)
        return "\n".join(m["content"] for m in c.messages), c

    def test_the_narrator_gets_what_is_near(self):
        text, c = self.prompt()
        for x in ("MARKET-9c1", "FLOOD-9c1", "THEFT-9c1", "in 4 days, Raid: RAID-9c1", "in 6 days, Ball: BALL-9c1", timeline.NO_FUTURE):
            self.assertIn(x, text)
        self.assertNotIn("LATE-9c1", text)
        self.assertIn("RAID-9c1 comes. (Known to Mara Vell.)", text)
        self.assertEqual(text.count("FLOOD-9c1"), 1)                       # not in the notes as well
        self.assertLessEqual(len(next(m for m in [timeline.layer(timeline.shown(
            service.load(self.t, self.cid).world.timeline, service.load(self.t, self.cid).state, {}))])), timeline.LAYER_CHARS)

    def test_a_character_gets_only_what_they_know(self):
        mara, _ = self.prompt(self.mara.id)
        for x in ("RAID-9c1", "THEFT-9c1", "FLOOD-9c1", timeline.NO_FUTURE):
            self.assertIn(x, mara)
        for x in ("BALL-9c1", "MARKET-9c1", "LATE-9c1"):
            self.assertNotIn(x, mara)
        tom, _ = self.prompt(self.tom.id)
        self.assertIn("FLOOD-9c1", tom)
        for x in ("RAID-9c1", "THEFT-9c1", "BALL-9c1", "LATE-9c1"):
            self.assertNotIn(x, tom)

    def test_a_changed_event_is_given_as_it_went_and_a_prevented_one_not_to_characters(self):
        for i, status, note in (("flood", "changed", "The dam held."), ("raid", "prevented", "They were warned.")):
            service.mark_event(self.t, self.cid, i, EventMarkRequest(status=status, note=note), secrets=True)
        text, _ = self.prompt()
        self.assertNotIn("FLOOD-9c1", text)
        self.assertIn("The dam held.", text)
        self.assertIn("It didn't happen. They were warned.", text)
        self.assertNotIn("They were warned.", self.prompt(self.mara.id)[0])

    def test_an_old_event_is_a_fact_found_by_meaning(self):
        p = service.load(self.t, self.cid)
        scene = service.scene_for(p, self.t, "I look around.")
        old = next(e for e in narrator.all_lore(scene) if e.id == "old")
        self.assertEqual((old.keys, old.constant, old.visibility), ([], False, "public"))
        scene.found_lore = ["old"]
        self.assertIn("OLD-9c1", json.dumps(narrator.compile_turn(scene, 16384).messages))
        self.assertNotIn("ball", [e.id for e in narrator.all_lore(scene)])

    def test_debug_and_preview_do_not_give_away_what_is_coming(self):
        self.model.tokens = ["The gulls go quiet."]
        self.turn("I look at the sea.")
        self.assertIn("BALL-9c1", json.dumps(self.model.prompts, default=str))
        for out in (service.debug(self.t, self.cid), service.preview(self.t, self.cid, "I look up.")):
            text = json.dumps(out, default=str)
            self.assertNotIn("BALL-9c1", text)
            self.assertIn(service.COMING_HIDDEN, text)

    def test_a_full_timeline_stays_short(self):
        many = [ev(f"e{i}", f"1994-10-{i + 1:02d}", "word " * 110) for i in range(14)]
        st = service.load(self.t, self.cid).state
        got = timeline.shown(many, st, {})
        self.assertLessEqual(len(timeline.layer(got)), timeline.LAYER_CHARS)
        self.assertTrue(got.today)

    def test_a_world_without_dates_has_no_layer(self):
        self.t.catalog.worlds.save(self.world)
        cid = service.start(self.t, self.world.id, self.player.id, self.sc.id).campaign.id
        text, c = self.prompt(cid=cid)
        self.assertNotIn("timeline", [l["name"] for l in c.layers])
        self.assertNotIn(timeline.NO_FUTURE, text)


class StoryChanges(TurnsBase):
    SCENE = "Mara sets the lamp oil alight and the fairground burns to the ground."

    def setUp(self):
        super().setUp()
        self.t.catalog.worlds.save(self.world.model_copy(update={"starts": "1994-10-04", "timeline": [
            ev("fair", "1994-10-20", "The fair opens.", name="The Harbour Fair"),
            ev("dance", "1994-10-21", "They dance.", depends_on=["fair"]), ev("vote", "1994-10-25", "They vote."),
            ev("far", "1995-06-01", "It opens.", name="Next year's fair")]}))
        self.cid = service.start(self.t, self.world.id, self.player.id, self.sc.id).campaign.id
        self.ended()

    def ended(self, text=SCENE + " The fair is all anyone speaks of."):
        store = self.t.campaigns
        st = store.load_state(self.cid)
        st = store.commit(self.cid, [Event(type="narration", source="model", payload={"text": text, "present": [self.mara.id]})],
                          st, st.state_revision)
        seq = store.read_timeline(self.cid)[-1].seq
        st.scene_records.append(SceneRecord(scene=st.scene, from_seq=seq, through_seq=seq, text="- It burned.", event_id=f"s{seq}"))
        store.commit(self.cid, [Event(type="note")], st, st.state_revision)

    def work(self, *answers):
        model = Planner(*answers)
        asyncio.run(timeline.work(self.t, model, self.cid))
        return model

    def marks(self):
        return {k: (m.status, m.by) for k, m in self.t.campaigns.load_state(self.cid).timeline.items()}

    def say(self, answer, quote=SCENE, note="It burned down."):
        return {"why": "x", "answer": answer, "quote": quote, "note": note}

    def test_an_answer_sets_its_mark_and_what_depends_on_it_is_asked_next(self):
        model = self.work(self.say("prevented"), self.say("changed", note="They dance on the pier."))
        self.assertEqual(self.marks(), {"fair": ("prevented", "story"), "dance": ("changed", "story")})
        self.assertEqual(len(model.prompts), 2)                       # not the vote, nor next year's
        self.assertIn("It didn't happen. It burned down.", model.prompts[1])
        self.assertEqual(self.t.campaigns.load_state(self.cid).timeline["dance"].note, "They dance on the pier.")
        self.assertEqual(self.work(self.say("prevented")).prompts, [])          # the scene has been looked at

    def test_still_or_anything_unclear_changes_nothing(self):
        for a in (self.say("still"), "No idea!", self.say("prevented", quote="The fair was called off by the mayor."),
                  self.say("prevented", note=""), self.say("cancelled")):
            self.work(a)
            self.assertEqual(self.marks(), {})
            self.ended()

    def test_a_players_mark_is_never_asked_about(self):
        service.mark_event(self.t, self.cid, "fair", EventMarkRequest(status="changed", note="Moved."), secrets=True)
        self.work(self.say("still"))
        self.assertEqual(self.marks(), {"fair": ("changed", "player")})

    def test_a_player_who_marks_it_meanwhile_wins(self):
        def meanwhile():
            service.mark_event(self.t, self.cid, "fair", EventMarkRequest(status="changed", note="Moved."), secrets=True)

        class Slow(Planner):
            async def generate_answer_full(inner, prompt, params):
                if not inner.prompts:
                    meanwhile()
                return await Planner.generate_answer_full(inner, prompt, params)
        asyncio.run(timeline.work(self.t, Slow(self.say("prevented"), self.say("still")), self.cid))
        self.assertEqual(self.marks(), {"fair": ("changed", "player")})

    def test_an_error_or_a_turn_changes_nothing_and_it_is_tried_again(self):
        class Fails:
            def __init__(self, exc):
                self.exc = exc

            async def generate_answer_full(self, prompt, params):
                raise self.exc
        with self.assertLogs("campaign.timeline", "ERROR"):
            asyncio.run(timeline.work(self.t, Fails(RuntimeError("down")), self.cid))
        with self.assertRaises(Yielded):
            asyncio.run(timeline.work(self.t, Fails(Yielded()), self.cid))
        self.assertEqual(self.marks(), {})
        self.work(self.say("prevented"), self.say("still"))
        self.assertEqual(self.marks(), {"fair": ("prevented", "story")})

    def test_a_prevented_event_does_not_happen_when_its_day_comes(self):
        self.work(self.say("prevented"), self.say("still"))
        service.change_scene(self.t, self.cid, SceneChange(on="1994-11-01", present=[]))
        self.assertEqual(self.marks(), {"fair": ("prevented", "story"), "dance": ("happened", "date"), "vote": ("happened", "date")})


if __name__ == "__main__":
    unittest.main()
