"""The storyteller (STORY_CIRCLE_PLAN.md): story circles in a campaign's state, planned, pressed for and landed.

    .venv/bin/python -m unittest campaign.tests.test_story
"""
from __future__ import annotations

import asyncio
import json
import unittest

from campaign import narrator, service, story
from campaign.jobs import MemoryJobs
from campaign.models import (CampaignOptions, CampaignOptionsRequest, Event, EventMarkRequest, SceneChange, ScenarioStory, StoryBeat,
                             StoryCircle, TimelineEvent, WorldState)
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


GOOD = ["The harbour goes on as it always has, and nobody asks Wren to stay.", "The last ferry is cancelled, and the inn is full.",
        "Mara offers a bed in the lighthouse, for a price.", "The lanterns fail one by one, and the town looks for someone to blame.",
        "The way home is found, lit and open.", "The way home costs the lighthouse its flame.",
        "The pier is empty and the fog is back.", "The ferry calls again, and this time there are people on the pier."]


class Planner:
    """Answers the storyteller's calls from a list, the last one again and again."""
    def __init__(self, *answers):
        self.answers, self.prompts = list(answers), []

    async def generate_answer_full(self, prompt, params):
        self.prompts.append(prompt)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return (a if isinstance(a, str) else json.dumps(a)), False

    async def generate_answer(self, prompt, params):
        return "NONE"


def answer(beats=GOOD, **kw):
    return {"want": "to go home", "need": "to be missed somewhere", "beats": list(beats), **kw}


class StoryBase(TurnsBase):
    def setUp(self):
        super().setUp()
        self.options(story="hidden")

    def options(self, **kw):
        service.set_options(self.t, self.cid, CampaignOptionsRequest(**kw))

    def told(self, n=1, text="Mara trims the wick."):
        """n turns, committed as play would."""
        st = self.t.campaigns.load_state(self.cid)
        evs = []
        for i in range(n):
            evs += [Event(type="player_action", source="player", payload={"text": f"I wait, {i}."}),
                    Event(type="narration", source="model", payload={"text": text, "present": [self.mara.id]})]
        return self.t.campaigns.commit(self.cid, evs, st, st.state_revision)

    def work(self, model):
        return asyncio.run(story.work(self.t, model, self.cid))

    def state(self):
        return self.t.campaigns.load_state(self.cid)


class Planning(StoryBase):
    def test_a_hidden_story_is_planned_after_the_first_turn_and_once(self):
        m = Planner(answer())
        self.assertIsNone(self.work(m))                    # nothing told yet
        self.told()
        self.assertEqual(self.work(m).type, "story_planned")
        c = story.main(self.state())
        self.assertEqual((c.owner, c.want, c.need, c.current), ("wren", "to go home", "to be missed somewhere", 1))
        self.assertEqual([b.intent for b in c.beats], GOOD)
        self.assertEqual([b.status for b in c.beats], ["now"] + ["ahead"] * 7)
        self.assertEqual(self.t.campaigns.read_events(self.cid)[-1].payload, {"circle": c.id})
        self.assertEqual(len(m.prompts), 1)

    def test_off_and_gm_plan_nothing(self):
        self.told()
        for mode in ("off", "gm"):
            self.options(story=mode)
            self.assertIsNone(self.work(Planner(answer())))
            self.assertEqual(self.state().circles, [])

    def test_the_players_want_and_the_authors_need_are_kept(self):
        sc = self.t.catalog.scenarios.get(self.sc.id)
        self.t.catalog.scenarios.save(sc.model_copy(update={"story": ScenarioStory(want="gold", need="to forgive the sea")}))
        self.options(story_want="to find the wreck")
        self.told()
        m = Planner(answer())
        self.work(m)
        c = story.main(self.state())
        self.assertEqual((c.want, c.need), ("to find the wreck", "to forgive the sea"))
        self.assertIn("The want is settled: to find the wreck", m.prompts[0])

    def test_a_line_that_breaks_a_rule_goes_back_and_is_put_right(self):
        self.told()
        bad = GOOD[:2] + ["Wren decides to stay."] + GOOD[3:4] + ["Captain Orsolo brings the way home."] + GOOD[5:]
        m = Planner(answer(bad), answer())
        self.work(m)
        self.assertIn("beat 3 acts for the player", m.prompts[1])
        self.assertIn("beat 5 uses a name the story doesn't have: Orsolo", m.prompts[1])
        self.assertEqual([b.intent for b in story.main(self.state()).beats], GOOD)

    def test_a_plan_that_never_comes_right_is_the_tables_own_words(self):
        self.told()
        m = Planner("I'd love to help!")
        self.work(m)
        self.assertEqual(len(m.prompts), 3)
        beats = story.main(self.state()).beats
        self.assertEqual(beats[0].intent, story.BEATS[0].job.format(who="Wren"))
        self.assertTrue(all(b.intent and "{" not in b.intent for b in beats))

    def test_only_the_bad_lines_are_replaced(self):
        self.told()
        self.work(Planner(answer(GOOD[:7] + ["word " * 60])))
        beats = story.main(self.state()).beats
        self.assertEqual([b.intent for b in beats[:7]], GOOD[:7])
        self.assertEqual(beats[7].intent, story.BEATS[7].job.format(who="Wren"))

    def test_a_need_that_only_names_the_mystery_goes_back(self):
        self.told()
        m = Planner(answer(need="to understand the lantern debt"), answer())
        self.work(m)
        self.assertIn("is about the mystery", m.prompts[1])
        self.assertEqual(story.main(self.state()).need, "to be missed somewhere")

    def test_a_beat_that_was_right_once_is_kept(self):
        self.told()
        self.work(Planner(answer(GOOD[:7] + ["word " * 60]), answer(["word " * 60] + GOOD[1:])))
        self.assertEqual([b.intent for b in story.main(self.state()).beats], GOOD)

    def test_a_story_under_way_starts_where_it_is_and_never_past_search(self):
        self.told(story.UNDER_WAY)
        self.work(Planner(answer(now=7)))
        c = story.main(self.state())
        self.assertEqual((c.current, [b.status for b in c.beats[:5]]), (4, ["landed"] * 3 + ["now", "ahead"]))
        self.assertFalse(any(b.revealed for b in c.beats))         # its reading of the past was never checked

    def test_replanning_keeps_what_was_told(self):
        self.told(3)
        self.work(Planner(answer()))
        c = story.main(self.state())
        c.current = 4
        c.beats[0].told = "The harbour kept its own hours."
        p = service.load(self.t, self.cid)
        m = Planner({"beats": ["The fog takes the pier."] + GOOD[4:]})
        new = asyncio.run(story.replan(p, m, self.t.campaigns.read_timeline(self.cid), c, "Wren left town"))
        self.assertEqual([b.intent for b in new.beats], GOOD[:3] + ["The fog takes the pier."] + GOOD[4:])
        self.assertIn("The harbour kept its own hours.", m.prompts[0])
        self.assertIn("Wren left town", m.prompts[0])
        self.assertEqual((new.want, new.need), (c.want, c.need))

    def test_the_memory_job_plans_and_a_failure_is_its_own(self):
        self.told()

        class Broken(Planner):
            async def generate_answer_full(self, prompt, params):
                raise RuntimeError("no model")
        with self.assertLogs("campaign.story", "ERROR"):
            asyncio.run(MemoryJobs().fold(self.t, Broken(""), self.cid, 8192))
        self.assertEqual(self.state().circles, [])
        asyncio.run(MemoryJobs().fold(self.t, Planner(answer()), self.cid, 8192))
        self.assertEqual(len(self.state().circles), 1)

    def test_a_turn_that_lands_while_it_plans_is_kept(self):
        self.told()

        class Slow(Planner):
            async def generate_answer_full(inner, prompt, params):
                self.told(text="Tom coughs.")
                return await Planner.generate_answer_full(inner, prompt, params)
        self.work(Slow(answer()))
        self.assertEqual(len(self.state().circles), 1)
        self.assertIn("Tom coughs.", [e.payload.get("text") for e in self.t.campaigns.read_timeline(self.cid)])


def verdict(answer_="landed", quote="Mara trims the wick and says nothing", told="Mara kept her silence.", **kw):
    return {"why": "it did", "answer": answer_, "quote": quote, "told": told, **kw}


class Landing(StoryBase):
    TEXT = "Mara trims the wick, and says nothing. The gulls lift off the wall."

    def setUp(self):
        super().setUp()
        self.told(1, "The ferry leaves Wren on the pier in the rain.")
        self.work(Planner(answer()))
        self.events_before = len(self.t.campaigns.read_events(self.cid))

    def circle(self):
        return story.main(self.state())

    def test_a_check_comes_every_six_turns_or_when_a_scene_ends(self):
        self.told(5, self.TEXT)
        self.assertIsNone(self.work(Planner(verdict())))
        st = self.state()
        self.t.campaigns.commit(self.cid, [Event(type="scene_changed", payload={"scene": 2})], st, st.state_revision)
        self.assertIsNotNone(self.work(Planner(verdict("not_yet"))))
        self.told(6, self.TEXT)
        self.assertIsNotNone(self.work(Planner(verdict("not_yet"))))
        self.assertIsNone(self.work(Planner(verdict("not_yet"))))
        self.assertEqual(self.circle().current, 1)

    def test_a_beat_lands_on_a_quote_from_the_story_one_at_a_time(self):
        self.told(6, self.TEXT)
        ev = self.work(Planner(verdict()))
        c = self.circle()
        self.assertEqual((c.current, c.beats[0].status, c.beats[1].status), (2, "landed", "now"))
        self.assertEqual((c.beats[0].told, c.beats[0].revealed), ("Mara kept her silence.", True))
        self.assertIn(self.TEXT, [e.payload.get("text") for e in self.t.campaigns.read_timeline(self.cid)
                                  if e.seq == c.beats[0].evidence_seq])
        self.assertEqual(ev.payload, {"circle": c.id, "beat": 1, "answer": "landed"})

    def test_a_made_up_or_short_quote_moves_nothing(self):
        for q in ("Mara weeps and gives Wren the key", "says nothing", "", None):
            self.told(6, self.TEXT)
            self.work(Planner(verdict(quote=q)))
            self.assertEqual(self.circle().current, 1)
        self.told(6, self.TEXT)
        self.work(Planner("Yes, it landed!"))
        self.assertEqual(self.circle().current, 1)

    def test_told_never_carries_what_the_story_has_not_said(self):
        st = self.state()
        st.circles[0].beats[0].intent = "Mara hides the smuggler's ledger from Wren."
        self.t.campaigns.commit(self.cid, [Event(type="note")], st, st.state_revision)
        self.told(6, self.TEXT)
        self.work(Planner(verdict(told="Mara hid the smuggler's ledger.")))
        self.assertEqual(self.circle().beats[0].told, "Mara trims the wick and says nothing")

    def test_twice_diverged_plans_the_rest_again(self):
        self.told(6, self.TEXT)
        self.work(Planner(verdict("diverged")))
        self.assertEqual((self.circle().diverged, [b.intent for b in self.circle().beats]), (1, GOOD))
        self.told(6, self.TEXT)
        new = ["The fog takes the pier."] + GOOD[1:]
        ev = self.work(Planner(verdict("diverged"), {"beats": new}))
        self.assertEqual(ev.payload["answer"], "replanned")
        self.assertEqual((self.circle().diverged, self.circle().current), (0, 1))
        self.assertEqual([b.intent for b in self.circle().beats], new)

    def test_a_beat_that_was_pushed_and_did_not_come_is_planned_again(self):
        self.told(30, self.TEXT)
        self.work(Planner(verdict("not_yet")))
        self.assertEqual(self.circle().beats[0].intent, GOOD[0])         # the push is still to come
        self.told(1, self.TEXT)                                          # it came, and a check follows at once
        new = ["The fog takes the pier."] + GOOD[1:]
        model = Planner(verdict("not_yet"), {"beats": new})
        self.assertEqual(self.work(model).payload["answer"], "replanned")
        self.assertEqual((self.circle().current, [b.intent for b in self.circle().beats]), (1, new))
        self.assertEqual(story.pressure(self.circle(), self.t.campaigns.read_timeline(self.cid)), "ease")
        self.told(1, self.TEXT)
        self.assertIsNone(self.work(Planner(verdict("not_yet"))))        # and the new beat gets its own patience

    def test_a_pushed_beat_that_came_lands(self):
        self.told(31, self.TEXT)
        self.assertEqual(self.work(Planner(verdict())).payload["answer"], "landed")
        self.assertEqual(self.circle().current, 2)

    def test_the_first_beat_may_be_the_opening(self):
        first = next(e for e in self.t.campaigns.read_timeline(self.cid) if "ferry leaves" in e.payload.get("text", ""))
        self.assertLessEqual(first.seq, self.circle().opened_seq)
        self.told(6, "Rain falls on the pier.")
        self.work(Planner(verdict(quote=" ".join(first.payload["text"].split()[:8]))))
        self.assertEqual((self.circle().current, self.circle().beats[0].evidence_seq), (2, first.seq))

    def test_the_last_beat_closes_the_circle(self):
        st = self.state()
        st.circles[0].current = 8
        self.t.campaigns.commit(self.cid, [Event(type="note")], st, st.state_revision)
        self.told(6, self.TEXT)
        self.work(Planner(verdict()))
        self.assertEqual(self.circle().status, "complete")
        self.told(6, self.TEXT)
        self.assertEqual(story.for_turn(service.load(self.t, self.cid), []), ("", ""))
        self.assertIsNone(self.work(Planner(verdict())))

    def test_a_job_that_gave_way_to_a_turn_changes_nothing(self):
        from campaign.jobs import Yielded
        self.told(6, self.TEXT)
        rev = self.state().state_revision

        class Gives(Planner):
            async def generate_answer_full(self, prompt, params):
                raise Yielded()
        with self.assertRaises(Yielded):
            self.work(Gives(""))
        self.assertEqual(self.state().state_revision, rev)

    def test_turns_undone_or_added_while_it_reads(self):
        before = self.state().state_revision
        self.told(6, self.TEXT)

        class During(Planner):
            def __init__(inner, act, *a):
                super().__init__(*a)
                inner.act = act

            async def generate_answer_full(inner, prompt, params):
                inner.act()
                return await Planner.generate_answer_full(inner, prompt, params)
        self.work(During(lambda: self.told(text="Tom coughs."), verdict()))
        self.assertEqual(self.circle().current, 2)
        self.assertIn("Tom coughs.", [e.payload.get("text") for e in self.t.campaigns.read_timeline(self.cid)])
        self.told(6, self.TEXT)
        self.work(During(lambda: service.rollback(self.t, self.cid, before), verdict()))
        self.assertEqual(self.circle().current, 1)

    def test_a_turn_and_another_take_still_work_after_a_check(self):
        self.model.tokens = ["The gulls go quiet."]
        self.turn("I look at the sea.")
        self.told(5, self.TEXT)
        self.turn("I look again.")
        self.assertIsNotNone(self.work(Planner(verdict())))
        self.assertTrue(service.view(self.t, self.cid)["retake_id"])
        self.assertTrue(self.turn("", retake=True)[-1].get("done"))


class Episodes(StoryBase):
    def setUp(self):
        super().setUp()
        t = self.t.catalog.templates.get(self.mara.id)
        self.t.catalog.templates.save(t.model_copy(update={"goals": ["Keep the lights"]}))
        t = self.t.catalog.templates.get(self.tom.id)
        self.t.catalog.templates.save(t.model_copy(update={"goals": ["Sell the ferry"]}))
        self.told()
        self.work(Planner(answer()))

    def episodes(self):
        return [c for c in self.state().circles if c.kind == "episode"]

    def edit(self, change):
        st = self.state()
        change(st)
        self.t.campaigns.commit(self.cid, [Event(type="note")], st, st.state_revision)

    def open(self, **kw):
        self.told(6)
        self.work(Planner(verdict("not_yet")))                  # the main story's check; the next job may open one
        m = Planner(answer(choice=1, title="The dark lantern", **kw))
        self.work(m)
        return m

    def test_one_opens_after_a_while_from_someones_goal(self):
        self.told(5)
        self.work(Planner(answer()))
        self.assertEqual(self.episodes(), [])
        self.told(1)
        self.work(Planner(verdict("not_yet")))
        self.assertEqual(self.episodes(), [])                   # one long call to a turn
        m = Planner(answer(choice=1, title="The dark lantern"))
        self.work(m)
        (c,) = self.episodes()
        self.assertEqual((c.owner, c.title, c.parent, c.status), (self.mara.id, "The dark lantern", self.state().circles[0].id, "active"))
        self.assertIn("1. Mara Vell wants: Keep the lights", m.prompts[-1])
        self.assertIn(GOOD[0], m.prompts[-1])                   # where the main story is
        self.told(6)
        self.work(Planner(verdict("not_yet")))
        self.assertEqual(len(self.episodes()), 1)               # none on top of another

    def test_a_loose_thread_is_a_seed_and_the_last_owner_waits(self):
        from campaign.models import SceneRecord
        self.edit(lambda st: st.scene_records.append(SceneRecord(scene=1, text="- Old Tom hid a letter.\n- It rained.")))
        p = service.load(self.t, self.cid)
        got = story.seeds(p, self.t.campaigns.read_timeline(self.cid))
        self.assertEqual({(s.kind, s.owner) for s in got},
                         {("goal", self.mara.id), ("goal", self.tom.id), ("thread", self.tom.id)})
        self.edit(lambda st: st.circles.append(circle(kind="episode", owner=self.tom.id, status="complete")))
        p = service.load(self.t, self.cid)
        self.assertEqual({s.owner for s in story.seeds(p, [])}, {self.mara.id})

    def test_an_odd_choice_or_title_is_put_right(self):
        self.told(6)
        self.work(Planner(verdict("not_yet")))
        self.work(Planner(answer(choice=99, title="Wren decides everything about the Orsolo letters and more")))
        (c,) = self.episodes()
        self.assertEqual((c.owner, c.title), (self.mara.id, "Mara Vell's trouble"))

    def test_two_beats_may_land_in_a_check_each_on_its_own_quote(self):
        self.open()
        self.told(1, "Mara trims the wick, and says nothing.")
        self.told(2, "The lamp room door swings open on its own.")
        self.work(Planner(verdict(), verdict(quote="The lamp room door swings open on its own", told="A door opened.")))
        (c,) = self.episodes()
        self.assertEqual((c.current, [b.told for b in c.beats[:2]]), (3, ["Mara kept her silence.", "A door opened."]))
        self.assertLess(c.beats[0].evidence_seq, c.beats[1].evidence_seq)

    def test_a_finished_episode_has_the_main_story_checked(self):
        self.open()
        self.edit(lambda st: setattr(st.circles[1], "current", 8))
        self.told(3, "Mara trims the wick, and says nothing.")
        self.work(Planner(verdict()))
        self.assertEqual(self.episodes()[0].status, "complete")
        m = Planner(verdict("not_yet"))
        self.assertEqual(self.work(m).payload["circle"], story.main(self.state()).id)
        self.assertIn(GOOD[0], m.prompts[0])

    def test_one_left_alone_fades_and_shows(self):
        self.open()
        self.edit(lambda st: setattr(st.cast[self.mara.id], "presence", "absent"))
        st = self.state()
        evs = [Event(type="narration", source="model", payload={"text": "Rain."}) for _ in range(12)]
        self.t.campaigns.commit(self.cid, evs, st, st.state_revision)
        self.work(Planner(verdict("not_yet")))
        self.assertEqual(self.episodes()[0].status, "faded")
        text, _ = story.for_turn(service.load(self.t, self.cid), self.t.campaigns.read_timeline(self.cid))
        self.assertIn("While Wren was elsewhere", text)
        self.assertLessEqual(len(text), story.LAYER_CHARS)

    def test_a_held_character_has_no_episode(self):
        self.edit(lambda st: setattr(st.cast[self.mara.id], "held", True))
        self.assertEqual({s.owner for s in story.seeds(service.load(self.t, self.cid), [])}, {self.tom.id})


class Revealed(StoryBase):
    def tell(self, *circles):
        st = self.told(2)
        st.circles = list(circles)
        self.t.campaigns.commit(self.cid, [Event(type="note")], st, st.state_revision)
        return service.story_told(self.t, self.cid)

    def landed(self, n, **kw):
        seq = [e.seq for e in self.t.campaigns.read_timeline(self.cid) if e.type == "narration"][-1]
        return circle(current=min(n + 1, 8), beats=[
            StoryBeat(n=i, intent=PLAN, told=f"Told {i}." if i <= n else "", status="landed" if i <= n else "ahead",
                      evidence_seq=seq if i <= n else 0, revealed=i <= n) for i in range(1, 9)], **kw)

    def test_a_told_beat_is_a_line_without_its_name(self):
        out = self.tell(self.landed(2))
        self.assertEqual([x["text"] for x in out["told"]], ["Told 1.", "Told 2."])
        self.assertEqual(set(out["told"][0]), {"circle", "kind", "title", "text", "on", "seq", "event_id"})
        text = json.dumps(out)
        for word in [PLAN, *(b.name for b in story.BEATS)]:
            self.assertNotIn(word, text)
        self.assertEqual(out["complete"], [])

    def test_an_episodes_title_shows_from_its_second_beat(self):
        self.assertEqual({x["title"] for x in self.tell(self.landed(1, kind="episode", title="The dark lantern"))["told"]}, {""})
        self.assertEqual({x["title"] for x in self.tell(self.landed(2, kind="episode", title="The dark lantern"))["told"]},
                         {"The dark lantern"})

    def test_a_closed_circle_is_shown_whole(self):
        (c,) = self.tell(self.landed(8, status="complete", need="to be missed"))["complete"]
        self.assertEqual([b["name"] for b in c["beats"]], [b.name for b in story.BEATS])
        self.assertEqual((c["want"], c["need"], c["beats"][7]["text"]), ("to go home", "to be missed", "Told 8."))
        self.assertEqual(self.tell(self.landed(8, status="complete", by="gm"))["complete"][0]["need"], PLAN)

    def test_beats_from_before_the_plan_are_never_shown(self):
        c = self.landed(3)
        c.beats[0].revealed = False
        self.assertEqual([x["text"] for x in self.tell(c)["told"]], ["Told 2.", "Told 3."])

    def test_one_of_several_players_reads_only_what_they_were_there_for(self):
        seen = [Event(type="narration", source="model", seq=5, payload={"text": "x", "present": ["ana"]})]
        st = WorldState(circles=[circle(beats=[StoryBeat(n=i, told="Told." if i == 1 else "", evidence_seq=5, revealed=i == 1)
                                               for i in range(1, 9)])])
        self.assertEqual(len(story.revealed(st, seen, "ana")["told"]), 1)
        self.assertEqual(story.revealed(st, seen, "bo")["told"], [])

    def test_a_pack_says_the_need_was_left_out(self):
        from campaign import adventure
        sc = self.sc.model_copy(update={"story": ScenarioStory(want="gold", need=PLAN)})
        out = adventure.scenario_out(sc, [], [], "", "")
        self.assertEqual(out["story"], {"want": "gold", "question": "", "need_left_out": True})
        self.assertEqual(adventure.scenario_in(out).story.want, "gold")
        self.assertNotIn("story", adventure.scenario_out(self.sc, [], [], "", ""))


class Pressure(StoryBase):
    BEAT = "The last ferry is cancelled"

    def setUp(self):
        super().setUp()
        self.told()
        self.work(Planner(answer([self.BEAT + "."] + ["LATER-7f3a comes."] * 7)))

    def prompt(self, text="I look at the sea.", tokens=8192, direction=""):
        p = service.load(self.t, self.cid)
        scene = service.scene_for(p, self.t, text, direction)
        from campaign import narrator
        return narrator.compile_turn(scene, tokens)

    def test_patience(self):
        c = story.main(self.state())
        seen = []
        for n in range(44):
            evs = [Event(type="narration", source="model", seq=c.opened_seq + 1 + i) for i in range(n)]
            seen.append(story.pressure(c, evs))
        self.assertEqual(seen[:15] + seen[31:36], ["ease"] * 20)
        self.assertEqual(seen[15:30], ["press"] * 15)
        self.assertEqual([i for i, x in enumerate(seen) if x == "turn"], [30, 36, 42])
        ep = circle(kind="episode")
        self.assertEqual([story.pressure(ep, [Event(type="narration", source="model", seq=ep.opened_seq + i + 1) for i in range(n)])
                          for n in (1, 2, 4, 5, 6, 7)], ["ease", "press", "turn", "ease", "ease", "turn"])

    def test_the_narrator_gets_the_present_beat_and_no_later_one(self):
        c = self.prompt()
        text = json.dumps(c.messages)
        self.assertIn(self.BEAT, text)
        self.assertNotIn("LATER-7f3a", text)
        self.assertNotIn("to be missed somewhere", text)
        layer = next(l for l in c.layers if l["name"] == "story")
        self.assertEqual(layer["dropped"], [])

    def test_the_layer_is_within_its_length_with_an_episode_beside_it(self):
        st = self.state()
        st.circles[0].beats[0].intent = "word " * 60
        ep = circle(kind="episode", owner=self.mara.id)
        ep.beats[0].intent = "other " * 60
        st.circles.append(ep)
        self.t.campaigns.commit(self.cid, [Event(type="note")], st, st.state_revision)
        text, _ = story.for_turn(service.load(self.t, self.cid), [])
        self.assertLessEqual(len(text), story.LAYER_CHARS)
        self.assertIn("The main story: word", text)
        self.assertIn("Beside it: other", text)

    def test_a_push_adds_a_closing_line(self):
        self.assertNotIn("This turn opens with an event", self.prompt().messages[-1]["content"])
        self.told(30)
        self.assertIn("This turn opens with an event", self.prompt().messages[-1]["content"])

    def test_a_small_window_the_players_note_and_off_leave_it_out(self):
        self.assertNotIn(self.BEAT, json.dumps(self.prompt(tokens=2048).messages))
        self.assertNotIn(self.BEAT, json.dumps(self.prompt(direction="make it rain").messages))
        self.assertNotIn(self.BEAT, json.dumps(self.prompt("I wait.\n((make it rain))").messages))
        self.options(story="off")
        c = self.prompt()
        self.assertNotIn(self.BEAT, json.dumps(c.messages))
        self.assertNotIn("story", [l["name"] for l in c.layers])

    def test_the_narrator_takes_a_turn_that_has_a_push(self):
        ask = "I ask Mara what she heard."
        self.assertEqual(service.preview(self.t, self.cid, ask)["voice"], self.mara.id)
        self.told(30)
        self.assertEqual(service.preview(self.t, self.cid, ask)["voice"], "")
        self.assertEqual(service.preview(self.t, self.cid, ask, to=self.mara.id)["voice"], self.mara.id)     # picked

    def test_a_push_nobody_was_told_of_is_still_owed(self):
        c = story.main(self.state())
        def evs(*voices):
            return [Event(type="narration", source="model", seq=c.opened_seq + 1 + i, provenance={"voice": v})
                    for i, v in enumerate([""] * 30 + list(voices))]
        self.assertEqual((story.pressure(c, evs("mara")), story.pushed(c, evs("mara"))), ("turn", False))
        self.assertEqual((story.pressure(c, evs("mara", "")), story.pushed(c, evs("mara", ""))), ("ease", True))

    def test_a_characters_own_prompt_never_has_it(self):
        from campaign import narrator
        self.told(30)
        p = service.load(self.t, self.cid)
        scene = service.scene_for(p, self.t, "I ask Mara.")
        self.assertTrue(scene.story and scene.story_now)
        c = narrator.compile_core(scene, p.state.cast[self.mara.id], 8192)
        self.assertNotIn(self.BEAT, json.dumps(c.messages))
        self.assertNotIn("This turn opens with an event", json.dumps(c.messages))

    def test_debug_and_preview_name_the_layer_and_hide_it(self):
        self.model.tokens = ["The gulls go quiet."]
        self.turn("I look at the sea.")
        for out in (service.debug(self.t, self.cid)["prompt"], service.preview(self.t, self.cid, "I look up.")):
            text = json.dumps(out)
            self.assertNotIn(self.BEAT, text)
            self.assertIn(service.STORY_HIDDEN, text)
            self.assertIn("story", [l["name"] for l in out["layers"]])
        self.options(story="gm")
        self.assertIn(self.BEAT, json.dumps(service.preview(self.t, self.cid, "I look up.")))


class Lines(unittest.TestCase):
    known = story._words_of("Wren Mara Vell the old harbour lantern")

    def test_what_a_line_may_say(self):
        for line in ("Mara tells Wren the ferry is gone.", "Mara's lantern goes out before Wren can reach it.",
                     "The fog closes in. Everyone turns to Wren.", "Wren is offered lodgings.",
                     "Mara offers Wren lodgings and Wren's maps go missing."):
            self.assertEqual(story.check_line(line, ["Wren"], self.known), "", line)
        for line, why in (("", "empty"), ("Wren finally realizes the truth.", "acts for the player"),
                          ("The fog lifts, and Wren completes the map.", "acts for the player"),
                          ("Now the choice is whether Wren will choose the sea.", "acts for the player"),
                          ("A letter comes from Lord Ashgrove.", "Lord, Ashgrove")):
            self.assertIn(why, story.check_line(line, ["Wren"], self.known), line)

    def test_a_pronoun_is_whoever_was_named_last(self):
        for line in ("Mara bargains with the old harbour, and she asks Wren to choose.",
                     "A bed is found for Wren, and they are thanked.", "The lantern is lit for Wren, but they can't see it."):
            self.assertEqual(story.check_line(line, ["Wren"], self.known), "", line)
        for line in ("The ferry brings someone to Wren, and they greet them.",
                     "The lantern falls near Wren, and she quietly mends it.", "The ferry comes, but Wren doesn't leave.",
                     "When Wren returns to the harbour, Mara waits."):
            self.assertIn("acts for the player", story.check_line(line, ["Wren"], self.known), line)

    def test_a_line_isnt_written_to_the_player(self):
        for line in ("You arrive with maps.", "The storm breaks and you instinctively grab Mara."):
            self.assertIn("speaks to the player", story.check_line(line, ["Wren"], self.known), line)
        self.assertEqual(story.check_line("Mara asks, \"Will you stay?\"", ["Wren"], self.known), "")

    def test_hearsay_is_known_from_its_words(self):
        for quote in ("They say the big clock on the stair has stopped.", "I heard the harbour master closed the pier."):
            self.assertTrue(story._HEARSAY.search(quote), quote)
        for quote in ("We don't work with liars, he says, loud enough for the room.", "It was me, Mara says."):
            self.assertFalse(story._HEARSAY.search(quote), quote)


STORM = "The Great Gale tears the ferry from its moorings."
WITH_STORM = GOOD[:3] + [STORM] + GOOD[4:]


class EraEvents(StoryBase):
    """An event of the era becomes a beat (S-6)."""
    TEXT = "Mara trims the wick and counts the coins twice."

    def setUp(self):
        super().setUp()
        w = self.world.model_copy(update={"starts": "1994-10-04", "timeline": [
            TimelineEvent(id="gale", name="The Great Gale", on="1994-10-08", what="WINDSECRET: boats are lost."),
            TimelineEvent(id="vote", name="The council vote", on="1994-10-20", what="The harbour is sold.")]})
        self.t.catalog.worlds.save(w)
        self.cid = service.start(self.t, w.id, self.player.id, self.sc.id).campaign.id
        self.options(story="hidden")
        self.told()

    def plan(self, beats=WITH_STORM, current=1, **kw):
        m = Planner(answer(beats, **kw))
        self.work(m)
        st = self.state()
        for b in st.circles[0].beats:
            b.status = "landed" if b.n < current else "now" if b.n == current else "ahead"
        st.circles[0].current = current
        self.t.campaigns.commit(self.cid, [Event(type="note")], st, st.state_revision)
        return m

    def c(self):
        return story.main(self.state())

    def ties(self):
        return {b.n: b.event_id for b in self.c().beats if b.event_id}

    def go(self, day):
        service.change_scene(self.t, self.cid, SceneChange(on=day, present=[self.mara.id]))

    def push(self):
        return story.pressure(self.c(), self.t.campaigns.read_timeline(self.cid), service.load(self.t, self.cid))

    def layer(self):
        return story.for_turn(service.load(self.t, self.cid), self.t.campaigns.read_timeline(self.cid))

    def test_planning_sees_what_is_coming_and_ties_a_beat_to_it(self):
        m = self.plan(event=1, event_beat=4)
        self.assertIn("1. Saturday 8 October 1994, in 4 days: The Great Gale: WINDSECRET", m.prompts[0])
        self.assertIn("2. Thursday 20 October 1994", m.prompts[0])
        self.assertEqual(self.ties(), {4: "gale"})

    def test_a_tie_its_line_says_nothing_of_is_dropped_and_one_left_unsaid_is_made(self):
        self.plan(event=2, event_beat=6)                               # beat 6 isn't about the vote; beat 4 names the gale
        self.assertEqual(self.ties(), {4: "gale"})

    def dates(self, known="", gone=()):
        w = self.t.catalog.worlds.get(self.cid and service.load(self.t, self.cid).campaign.world_id)
        return story.Dates([e for e in w.timeline if e.id not in gone], [e for e in w.timeline if e.id in gone], story._plain(known))

    def test_a_name_the_story_already_uses_is_not_enough_to_tie(self):
        old = "Nobody has spoken of her father since the Great Gale."
        self.assertIsNone(self.dates("The town lost its fleet in the Great Gale.").ties([old], 1, {})[0])
        self.assertEqual(self.dates().ties([old], 1, {})[0].id, "gale")
        self.assertEqual(self.dates("the great gale").ties(["The Great Gale comes, and boats are lost."], 1, {})[0].id, "gale")

    def test_beats_keep_the_days_and_their_order(self):
        d = self.dates()
        self.assertIn("keep the order", d.check(["The council vote is lost.", "The Great Gale comes."], 1, {})[1])
        self.assertIn("day is fixed", d.check(["The Great Gale comes two days early."], 1, {})[0])
        self.assertEqual(d.check(["The Great Gale comes.", "The council vote is lost."], 1, {}), {})

    def test_what_was_prevented_may_only_be_spoken_of_as_off(self):
        d = self.dates(gone=("vote",))
        self.assertIn("won't happen", d.check(["The council vote sells the pier."], 1, {})[0])
        self.assertEqual(d.check(["The council vote is called off, and the mayor wants to know why."], 1, {}), {})
        d.known = "the council vote"                                   # one of long ago, by the same name
        self.assertEqual(d.check(["Mara keeps the papers of the council vote her father lost."], 1, {}), {})
        self.assertIn("won't happen", d.check(["The council vote comes: the harbour is sold."], 1, {})[0])

    def test_a_line_that_moves_an_event_goes_back(self):
        bad = GOOD[:3] + ["The Great Gale comes two days early."] + GOOD[4:]
        m = Planner(answer(bad), answer(WITH_STORM))
        self.work(m)
        self.assertIn("beat 4 moves The Great Gale", m.prompts[1])
        self.assertEqual(self.ties(), {4: "gale"})

    def test_no_dates_no_calendar(self):
        w = self.t.catalog.worlds.get(self.world.id)
        self.t.catalog.worlds.save(w.model_copy(update={"timeline": []}))
        self.assertNotIn("event_beat", self.plan(GOOD).prompts[0])
        self.assertEqual(self.ties(), {})

    def test_it_is_not_pressed_for_or_looked_for_before_its_day(self):
        self.plan(current=4)
        self.told(20, self.TEXT)
        self.assertEqual(self.push(), "wait")
        text, now = self.layer()
        self.assertIn("nobody knows of it", text)
        self.assertEqual(now, "")
        m = Planner(verdict())
        self.assertIsNone(self.work(m))
        self.assertEqual(m.prompts, [])

    def test_on_its_day_it_is_brought_on_soon(self):
        self.plan(current=4)
        self.told(3, self.TEXT)
        self.go("1994-10-08")
        self.assertEqual(self.push(), "press")                         # before the job has seen the day
        self.told(1, self.TEXT)
        self.assertEqual(self.work(Planner(verdict("not_yet"))).type, "story_beat")
        self.assertGreater(self.c().came_seq, 0)
        self.assertEqual(self.push(), "press")
        self.told(2, self.TEXT)
        self.assertEqual(self.push(), "turn")
        self.assertIn(STORM, self.layer()[1])

    def test_the_date_wins_over_a_beat_that_is_not_ready(self):
        self.plan(current=2)
        self.go("1994-10-10")
        self.told(1, self.TEXT)
        new = ["The wrecks wash up below the lighthouse."] * 6
        m = Planner({"beats": new})
        self.assertEqual(self.work(m).payload["answer"], "replanned")
        self.assertIn("The Great Gale has already happened", m.prompts[0])
        self.assertEqual([b.intent for b in self.c().beats], WITH_STORM[:2] + new)      # the present beat stays
        self.assertEqual((self.c().current, self.ties()), (2, {}))
        self.assertEqual(self.state().timeline["gale"].status, "happened")
        self.assertEqual(self.work(Planner(verdict("not_yet"))).payload["answer"], "not_yet")    # once

    def test_a_day_gone_by_unseen_is_looked_for_once_and_then_planned_again(self):
        self.plan(current=4)
        self.go("1994-10-10")
        self.told(1, self.TEXT)
        m = Planner(verdict("not_yet"), {"beats": ["The wrecks wash up below the lighthouse."] * 5})
        self.assertEqual(self.work(m).payload["answer"], "replanned")
        self.assertIn("has already happened", m.prompts[1])
        self.assertEqual((self.c().current, self.ties(), self.c().came_seq), (4, {}, 0))

    def test_a_day_that_was_played_lands_its_beat(self):
        self.plan(WITH_STORM[:4] + ["The Great Gale has left the pier bare."] + WITH_STORM[5:], current=4)
        self.assertEqual(self.ties(), {4: "gale", 5: "gale"})
        self.go("1994-10-08")
        self.told(1, "The gale takes the ferry and half the pier with it.")
        self.go("1994-10-09")
        m = Planner(verdict(quote="The gale takes the ferry and half the pier with it."), verdict("not_yet"))
        self.assertEqual(self.work(m).payload["answer"], "landed")
        self.assertEqual(self.c().current, 5)
        self.assertIsNone(story.overtaken(self.c(), service.load(self.t, self.cid), []))     # what came of it stands

    def test_a_changed_or_prevented_event_is_untied_and_planned_again(self):
        for status, words in (("prevented", "won't happen: The ferry is hauled out."), ("changed", "goes differently now: The ferry is hauled out.")):
            with self.subTest(status):
                self.setUp()
                self.plan(current=2)
                service.mark_event(self.t, self.cid, "gale", EventMarkRequest(status=status, note="The ferry is hauled out."), secrets=True)
                m = Planner({"event": 1, "event_beat": 5, "beats": GOOD[2:4] + ["The council sells the harbour."] + GOOD[5:]})
                self.assertEqual(self.work(m).payload["answer"], "replanned")
                self.assertIn(words, m.prompts[0])
                self.assertNotIn("1994, in 4 days", m.prompts[0])      # it isn't offered again
                self.assertEqual(self.ties(), {5: "vote"})

    def test_the_story_does_not_wait_for_ever(self):
        self.plan(current=4)
        self.told(story.PATIENCE["main"][1], self.TEXT)
        m = Planner({"beats": GOOD[3:]})
        self.assertEqual(self.work(m).payload["answer"], "replanned")
        self.assertIn("still 4 days off", m.prompts[0])
        self.assertEqual(self.ties(), {})

    def test_an_event_that_left_the_world_is_let_go(self):
        self.plan(current=2)
        w = self.t.catalog.worlds.get(self.world.id)
        self.t.catalog.worlds.save(w.model_copy(update={"timeline": []}))
        self.assertEqual(self.work(Planner({"beats": GOOD[2:]})).payload["answer"], "replanned")
        self.assertEqual(self.ties(), {})

    def test_the_event_reaches_no_character_and_no_player(self):
        self.plan(event=1, event_beat=4, current=4)
        p = service.load(self.t, self.cid)
        core = narrator.compile_core(service.scene_for(p, self.t, "Hello."), p.state.cast[self.mara.id], 8192)
        views = [core.messages, service.preview(self.t, self.cid, "Hello."), service.view(self.t, self.cid), service.debug(self.t, self.cid, 8192), service.export(self.t, self.cid),
                 story.revealed(self.state(), self.t.campaigns.read_timeline(self.cid))]
        for out in views:
            for secret in ("WINDSECRET", STORM, "Great Gale"):
                self.assertNotIn(secret, json.dumps(out, default=str))



if __name__ == "__main__":
    unittest.main()
