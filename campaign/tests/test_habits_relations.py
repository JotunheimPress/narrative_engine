"""Habits and relations (WHIMSY_PARITY_PLAN.md S-19). The writer is told which habits each character, and the
narrator itself, has fallen into (Whimsy #132, #147's `narrator_habits`). How a cast member stands with the
player is shown apart from the passing feeling and never replaced by it (Whimsy #147, #155); the player sets
it with the `relation` cast action, and the memory job works it out from the member's memories while the
engine owns it, only suggesting once the player wrote it (Whimsy #151).

    .venv/bin/python -m unittest campaign.tests.test_habits_relations
"""
from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from campaign import cast, memory as cm, narrator as cp, scene_habits as sh, service, state as cs
from campaign.jobs import MemoryJobs as Jobs
from campaign.models import CastChange, CastMember, Event, MemberNote, PlayerCharacter, RelationshipEdge, WorldState
from campaign.tests.test_narrator import TurnsBase, scene
from campaign.tests.test_scene_limits import _room, _seg


# --- habits ---------------------------------------------------------------------------------------------
def _hstate():
    st = WorldState(location="Common Room")
    for mid, name, role in (("p", "Brian Halden", "player"), ("h", "Hermione Jean Granger", "npc"),
                            ("r", "Ron Weasley", "npc")):
        st.cast[mid] = CastMember(id=mid, display_name=name, tier="side", role=role, presence="present")
    return st


def _turn(*segments):
    return Event(type="narration", payload={
        "text": "", "segments": [{"speaker": m, "member_id": m, "text": t} for m, t in segments]})


FORMULA = [
    'Hermione has gone very still, her voice carrying that particular intensity it gets. "That\'s... that\'s new."',
    'Hermione has gone completely still, with that particular intensity it gets. "That\'s... that\'s clever."',
    'Hermione\'s quill stops. She has gone completely still. "Oh."',
]
CYDONIA = [
    ("The Great Hall remains bathed in early morning light, the enchanted ceiling casting a gentle glow.",
     "The morning light continues its gentle illumination of the hall, casting long shadows."),
    ("The Great Hall remains bathed in soft morning light, though it's beginning to shift.",
     "The morning light continues to strengthen gradually, casting the hall in brighter light."),
    ("The Great Hall remains bathed in gentle morning light, though it continues to strengthen.",
     "The morning light continues its slow journey across the hall, casting long shadows."),
]


def _narrations(pairs):
    return [Event(type="narration", source="model", payload={"segments": [
        _seg("", "", "# Great Hall — Morning\n\n" + a), _seg("Friend0", "m0", '"Tea?" she asks.'), _seg("", "", b)]})
        for a, b in pairs]


class Habits(unittest.TestCase):
    def test_a_repeated_opening_is_found_despite_a_changed_word(self):
        got = sh.habits_of([_turn(("h", t)) for t in FORMULA[:2]], _hstate(), "h")
        self.assertIn(got[0], ('opening with "has gone very still her"', 'opening with "has gone completely still with"'))

    def test_a_worn_phrase_and_a_stammer_are_found(self):
        got = sh.habits_of([_turn(("h", t)) for t in FORMULA[:2]], _hstate(), "h")
        self.assertIn('"that particular intensity it gets"', got)
        self.assertIn('stammering "that\'s... that\'s"', got)

    def test_what_is_said_aloud_is_not_a_narration_habit(self):
        same = 'She nods. "The theoretical framework needs careful attention today."'
        got = sh.habits_of([_turn(("h", same)), _turn(("h", same))], _hstate(), "h")
        self.assertFalse(any("framework" in h for h in got))

    def test_only_their_own_paragraphs_count(self):
        line = "Someone stares across the crowded common room with obvious suspicion."
        self.assertEqual(sh.habits_of([_turn(("r", line)), _turn(("r", line)), _turn(("h", "She sits."))],
                                      _hstate(), "h"), [])

    def test_one_turn_is_not_a_habit(self):
        self.assertEqual(sh.habits_of([_turn(("h", FORMULA[0]))], _hstate(), "h"), [])

    def test_only_the_last_six_turns_are_read(self):
        old = [_turn(("h", "Hermione tilts her head with remarkable composure tonight."))] * 2
        new = [_turn(("h", f"Fresh thing number {w} happens.")) for w in "abcdef"]
        self.assertFalse(any("composure" in h for h in sh.habits_of(old + new, _hstate(), "h")))

    def test_a_merged_entrys_turns_count(self):
        st = _hstate()
        st.merged["old"] = "h"
        self.assertTrue(sh.habits_of([_turn(("old", FORMULA[0])), _turn(("h", FORMULA[1]))], st, "h"))

    def test_a_phrase_does_not_run_across_a_line_of_dialogue(self):
        text = 'Ron looks up slowly. "Fine," he says quietly, "whatever you think is best today."'
        got = sh.habits_of([_turn(("r", text)), _turn(("r", text))], _hstate(), "r")
        self.assertFalse(any("says quietly whatever" in h for h in got))

    def test_the_note_names_the_habit_and_lets_people_stay_quiet(self):
        line = sh.prompt_line([_turn(("h", t)) for t in FORMULA[:2]], _hstate())
        for bit in ("Hermione Jean Granger:", "Don't use these", "disagree", "Not everyone has to react"):
            self.assertIn(bit, line)

    def test_no_habits_and_one_person_means_no_note(self):
        st = _hstate()
        st.cast["r"].presence = "absent"
        self.assertEqual(sh.prompt_line([], st), "")

    def test_the_core_ai_only_hears_about_their_own(self):
        self.assertEqual(sh.prompt_line([_turn(("r", t)) for t in FORMULA[:2]], _hstate(), "h"), "")
        self.assertIn("Hermione Jean Granger:", sh.prompt_line([_turn(("h", t)) for t in FORMULA[:2]], _hstate(), "h"))

    def test_the_narrators_worn_opening_and_scenery_are_named(self):
        st = _room()
        got = sh.narrator_habits(_narrations(CYDONIA), st)
        self.assertEqual(got[0], 'opening with "the great hall remains bathed in"')
        self.assertTrue(any("morning light continues" in h for h in got[1:]))
        self.assertTrue(sh.prompt_line(_narrations(CYDONIA), st).startswith("The narration has fallen into habits: opening with"))
        self.assertEqual(sh.narrator_habits(_narrations(CYDONIA[:1]), st), [])      # one turn isn't a habit
        varied = [("Rain lashes the windows of the hall.", "A door bangs somewhere."),
                  ("Owls sweep in with the post.", "Someone laughs at the Ravenclaw table.")]
        self.assertEqual(sh.narrator_habits(_narrations(varied), st), [])
        self.assertNotIn("The narration has fallen", sh.prompt_line(_narrations(CYDONIA), st, "m0"))   # a core AI
        gm = [Event(type="narration", source="gm", payload=e.payload) for e in _narrations(CYDONIA)]
        self.assertEqual(sh.narrator_habits(gm, st), [])                            # the GM's own words aren't

    def test_both_voices_carry_the_note_at_the_end(self):
        sc = scene(player_input="I look around.", Old_Tom="present")
        sc.events = [Event(seq=i + 1, type="narration", payload={
            "text": FORMULA[i], "segments": [{"speaker": "Mara Vell", "member_id": "mara", "text": FORMULA[i]}]})
            for i in range(2)]
        last = cp.compile_turn(sc, 8192).messages[-1]["content"]
        self.assertIn("Don't use these this turn", last)
        self.assertIn("that particular intensity it gets", last)
        core = cp.compile_core(sc, sc.state.cast["mara"], 8192).messages[-1]["content"]
        self.assertIn("that particular intensity it gets", core)
        self.assertNotIn("Not everyone has to react", core)


class Already(unittest.TestCase):
    """#78: somebody asked for advice put their question of the turn before again."""
    ASKED = ['He frowns. "Aye. She has your captain\'s patience about her. So when do you mean to sell the boat? Why?"',
             '"You did well." He nods. "Your captain\'s patience about everything. When do you mean to sell the boat?"']

    def test_a_question_is_listed_once_newest_first_and_short_ones_may_come_again(self):
        evs = [_turn(("r", '"Who else has seen the chart?"')), *(_turn(("r", t)) for t in self.ASKED)]
        self.assertEqual(sh.asked_before(evs, _hstate(), "r"),
                         ["When do you mean to sell the boat?", "Who else has seen the chart?"])
        self.assertEqual(sh.asked_before(evs, _hstate(), "h"), [])                       # his, not hers
        self.assertEqual(sh.asked_before([_turn(("r", "Would he ask her that again? He wonders."))], _hstate(), "r"), [])

    def test_only_the_last_six_turns_count(self):
        evs = [_turn(("r", self.ASKED[0]))] + [_turn(("r", '"Hm."'))] * sh.TURNS_READ
        self.assertEqual(sh.asked_before(evs, _hstate(), "r"), [])

    def test_words_said_aloud_twice_are_a_set_phrase(self):
        evs = [_turn(("r", t)) for t in self.ASKED]
        self.assertEqual(sh.set_phrases(evs, _hstate(), "r"), ["your captain's patience about"])
        self.assertEqual(sh.set_phrases(evs[:1], _hstate(), "r"), [])
        again = [_turn(("r", '"Who painted the lighthouse door?"'))] * 2
        self.assertEqual(sh.set_phrases(again, _hstate(), "r"), [])                      # a question: listed as one already

    def test_each_writer_is_told_of_their_own_and_the_narrator_of_everyones(self):
        evs = [_turn(("r", self.ASKED[1]), ("h", '"Did you read the whole chapter?"'))]
        his = sh.prompt_line(evs, _hstate(), "r")
        self.assertIn('Ron Weasley has already asked "When do you mean to sell the boat?".', his)
        self.assertIn("don't ask or say it again", his)
        self.assertNotIn("chapter", his)
        both = sh.prompt_line(evs, _hstate())
        self.assertIn("sell the boat?", both)
        self.assertIn('Hermione Jean Granger has already asked "Did you read the whole chapter?".', both)
        self.assertNotIn("chapter", sh.prompt_line(evs, _hstate(), resting=["h"]))

    def test_those_spoken_to_come_first_and_others_writers_are_left_out(self):
        st = _room(4)
        evs = [_turn(*((f"m{i}", f'"Who moved the lantern number {w}?"') for i, w in enumerate(("one", "two", "three", "four"))))]
        self.assertNotIn("number four", sh.prompt_line(evs, st))                        # three people at most
        self.assertIn("number four", sh.prompt_line(evs, st, first=["m3"]))
        line = sh.prompt_line(evs, st, first=["m3"], not_ours={"m0"})
        self.assertIn("number four", line)
        self.assertNotIn("number one", line)

    def test_a_question_from_a_turn_left_unsaid_is_not_quoted(self):
        sc = scene(player_input="I look around.", Old_Tom="present")
        said = '"When will you tell her whose lantern it is?"'
        sc.events = [Event(id="e1", seq=1, type="narration", payload={
            "text": said, "segments": [{"speaker": "Old Tom", "member_id": "tom", "text": said}]})]
        both = lambda: (cp.compile_turn(sc, 8192), cp.compile_core(sc, sc.state.cast["tom"], 8192))     # noqa: E731
        for c in both():
            self.assertIn("whose lantern", c.messages[-1]["content"])
        with mock.patch.object(cp, "_left_unsaid", lambda scene, hidden: {"e1"}):
            for c in both():
                self.assertFalse([m for m in c.messages if "whose lantern" in m["content"]])

    def test_what_asks_for_advice(self):
        for text in ("I wanted your counsel on this, dad.", "I wanted your council on this, dad.", "What do you think?",
                     "What do you think of her?", "What should I do?", "I need some advice.", "Any advice?", "What would you do?",
                     "How should we tell them?", "Should I go to Tom first?", "I ask Mara for her opinion.", "Advise me.",
                     "I'd like to hear your thoughts.", "What's your honest opinion?", "What do you think I should do?",
                     "What do you think we should do?", "I need advice.", "Can you give me some advice?",
                     "Do you have any advice for me?", "Tell me what to do.", "I don't know what to do.",
                     "I'm not sure. What should I do?", "*asks Mara for advice*", "Don't you have any advice?"):
            self.assertTrue(sh.asks_advice(text), text)
        for text in ("I don't need your advice.", "I never wanted your opinion.", "The council vote is lost.",
                     "Thank you for your advice.", "What do you think you're doing?", "I take her advice and leave.",
                     "What do you do when it rains.", "I look around.", "", "What did you do with the boat?",
                     "What do you do for a living?", "How would you do that?", "What did you suggest to him?",
                     "Should I know you?", "How should I know?", "Why should I trust you?", "I don't think I need your advice.",
                     "I no longer need or want your advice.", "Tom asked me for his advice."):
            self.assertFalse(sh.asks_advice(text), text)

    def last(self, sc, writer=""):
        c = cp.compile_core(sc, sc.state.cast[writer], 8192) if writer else cp.compile_turn(sc, 8192)
        return c.messages[-1]["content"]

    def test_whoever_is_asked_for_advice_is_told_to_give_it(self):
        sc = scene(player_input="I wanted your counsel on this.", Old_Tom="present")
        self.assertIn("Whoever is asked gives it now", self.last(sc))
        self.assertIn("Mara Vell gives it now", self.last(sc, "mara"))
        sc.player_input = "*I glance at Tom, then lean in.* What should I do?"            # the player picked Mara to answer
        self.assertIn("Mara Vell gives it now", self.last(sc, "mara"))
        sc.player_input = "I look around."
        self.assertNotIn("gives it now", self.last(sc))

    def test_with_several_writers_only_the_one_asked_gives_advice(self):
        sc = scene(player_input="What should I do?", Old_Tom="present")
        sc.alone = ["Mara Vell", "Old Tom"]
        self.assertNotIn("gives it now", self.last(sc))                                   # the narrator writes neither
        self.assertIn("Mara Vell gives it now", self.last(sc, "mara"))                    # asked of nobody by name
        sc.alone = ["Mara Vell"]
        self.assertNotIn("gives it now", self.last(sc))                                   # she answers: not Tom as well
        sc.alone = ["Mara Vell", "Old Tom"]
        sc.said_to = "tom"
        self.assertNotIn("gives it now", self.last(sc, "mara"))
        sc.said_to, sc.player_input = "", "Tom, what should I do?"
        self.assertNotIn("gives it now", self.last(sc, "mara"))
        self.assertIn("Old Tom gives it now", self.last(sc, "tom"))
        sc.sole = True
        self.assertIn("Mara Vell gives it now", self.last(sc, "mara"))
        sc.sole, sc.player_input = False, "Wren: What should I do?"                       # the player's own name asks nobody
        self.assertIn("Mara Vell gives it now", self.last(sc, "mara"))

    def test_the_narrator_gives_advice_only_for_those_it_writes(self):
        sc = scene(player_input="Tom, what should I do?", Old_Tom="present")
        self.assertIn("Old Tom gives it now", self.last(sc))
        sc.state.cast["tom"].held = True                                                  # the GM voices him
        self.assertNotIn("gives it now", self.last(sc))
        sc.player_input = "What should I do?"
        self.assertIn("Whoever is asked gives it now", self.last(sc))                     # Mara can
        for m in ("mara", "tom"):
            sc.state.cast[m].presence = "absent"
        self.assertNotIn("gives it now", self.last(sc))                                   # alone, thinking aloud


# --- the standing relationship --------------------------------------------------------------------------
class Ties(unittest.TestCase):
    def test_the_standing_relationship_is_shown_and_a_turns_feeling_never_replaces_it(self):
        st = _room(others=1)
        st.edges.append(RelationshipEdge(source="m0", target="p", has_met=True, note="surprised and pleased but uncertain"))
        cast.change(st, "m0", "relation", text="courting;  first kiss at the theatre; goodnight kisses each night")
        e = st.edge("m0", "p")
        self.assertEqual(e.relation, "courting; first kiss at the theatre; goodnight kisses each night")
        cs.apply(st, {"feelings": [{"from": "Friend0", "to": "Eli", "note": "flustered"}]},
                 persona=PlayerCharacter(id="p", name="Eli"), templates={}, candidates=[], speakers=["m0"],
                 turn_text="Friend0 blushes.", event_id="x")
        self.assertEqual((e.relation, e.note), ("courting; first kiss at the theatre; goodnight kisses each night",
                                                "flustered"))
        self.assertEqual(cp._tie_bits(e), ["relationship: courting; first kiss at the theatre; goodnight kisses each night",
                                           "just now: flustered"])

    def test_only_someone_else_stands_with_the_player(self):
        with self.assertRaises(cast.CastError):
            cast.change(_room(), "p", "relation", text="myself")

    def test_a_relation_with_nobody_yet_makes_the_tie(self):
        st = _room(others=1)
        cast.change(st, "m0", "relation", text="x" * 400)
        e = st.edge("m0", "p")
        self.assertEqual((len(e.relation), e.relation_by, e.has_met), (cast.RELATION_CHARS, "player", True))


class CoreReads(TurnsBase):
    def test_the_core_ai_reads_the_relationship_set_through_the_cast_route(self):
        service.change_cast(self.t, self.cid, self.mara.id, CastChange(action="relation", text="old friend of the family"))
        service.change_cast(self.t, self.cid, self.mara.id, CastChange(action="promote", tier="core"))
        r = service.preview(self.t, self.cid, "Hello.", mode="core")
        self.assertIn("With Wren: has met Wren; relationship: old friend of the family",
                      "\n".join(m["content"] for m in r["messages"]))
        ev = self.t.campaigns.read_events(self.cid)[-2]
        self.assertEqual((ev.type, ev.payload["action"]), ("cast_changed", "relation"))


# --- filled from memories -------------------------------------------------------------------------------
NOTES = ["He shared his favourite film with her in the theatre", "He held her hands and kissed her in the theatre",
         "He suggested a routine of goodnight kisses"]
ANSWER = "Courting: first kiss in the theatre, goodnight kisses each night"
ELI = PlayerCharacter(id="p", name="Eli")


class Model:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    async def generate_answer(self, prompt, params):
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _rstate(notes=NOTES, tier="side"):
    st = WorldState(location="Great Hall")
    st.cast["p"] = CastMember(id="p", display_name="Eli", tier="core", role="player", presence="present")
    st.cast["h"] = CastMember(id="h", display_name="Hermione Jean Granger", tier=tier, presence="present")
    st.memories["h"] = [MemberNote(text=t) for t in notes]
    return st


def _fill(st, answer=ANSWER):
    k = Model(answer)
    return asyncio.run(cm.relation_from_memories(k, st, "h", ELI)), k


class Fill(unittest.TestCase):
    def test_an_empty_tie_is_filled_from_memories_and_redone_when_they_change(self):
        st = _rstate()
        self.assertEqual(cm.relations_due(st), ["h"])
        (rel, basis), k = _fill(st)
        self.assertIn("kissed her in the theatre", k.prompts[0])
        self.assertIn("invent nothing", k.prompts[0])
        self.assertTrue(cm.apply_relation(st, "h", rel, basis))
        e = st.edge("h", "p")
        self.assertEqual((e.relation, e.relation_by, e.has_met), (ANSWER, "engine", True))
        self.assertEqual(cm.relations_due(st), [])                          # nothing new to read
        st.memories["h"].append(MemberNote(text="They argued about house-elf rights"))
        self.assertEqual(cm.relations_due(st), ["h"])
        (rel, basis), k = _fill(st, "Courting, though they argue about house-elf rights")
        self.assertIn('it was last put as: "Courting', k.prompts[0])
        cm.apply_relation(st, "h", rel, basis)
        self.assertEqual(e.relation, "Courting, though they argue about house-elf rights")

    def test_once_the_player_writes_it_the_engine_only_suggests(self):
        st = _rstate()
        cast.change(st, "h", "relation", text="girlfriend")
        e = st.edge("h", "p")
        self.assertEqual(e.relation_by, "player")
        (rel, basis), _ = _fill(st)
        cm.apply_relation(st, "h", rel, basis)
        self.assertEqual((e.relation, e.relation_suggested), ("girlfriend", ANSWER))
        cast.change(st, "h", "relation", text=ANSWER)                       # took it: theirs, no suggestion
        self.assertEqual((e.relation_by, e.relation_suggested), ("player", ""))
        st.memories["h"].append(MemberNote(text="He gave her a scarf"))
        cm.apply_relation(st, "h", *_fill(st)[0])                           # the same reading: nothing to suggest
        self.assertEqual((e.relation, e.relation_suggested), (ANSWER, ""))
        cast.change(st, "h", "relation", text="")                           # cleared: the engine's again
        self.assertEqual(e.relation_by, "")
        cm.apply_relation(st, "h", *_fill(st)[0])
        self.assertEqual((e.relation, e.relation_by), (ANSWER, "engine"))

    def test_who_is_worked_out(self):
        for notes, tier, due in [(NOTES[:1], "side", False), (NOTES, "ephemeral", False),
                                 (NOTES, "associate", False), (NOTES, "core", True)]:
            with self.subTest(tier=tier, notes=len(notes)):
                self.assertIs(cm.relations_due(_rstate(notes, tier)) == ["h"], due)
        st = _rstate()
        st.cast["h"].status = "archived"
        self.assertEqual(cm.relations_due(st), [])

    def test_present_members_first_and_a_few_a_job(self):
        st = _rstate()
        for mid, presence in (("a", "absent"), ("b", "present"), ("c", "nearby")):
            st.cast[mid] = CastMember(id=mid, display_name=f"Friend {mid}", tier="side", presence=presence)
            st.memories[mid] = [MemberNote(text=t) for t in NOTES]
        st.cast["h"].presence = "absent"
        self.assertEqual(cm.relations_due(st), ["b", "h"][:cm.RELATION_PER_JOB])

    def test_none_failure_and_invention(self):
        st = _rstate()
        self.assertEqual(_fill(st, "NONE")[0][0], "")
        self.assertIsNone(_fill(st, RuntimeError("down"))[0])
        self.assertIsNone(_fill(st, "Engaged to Draco Malfoy since the summer")[0])     # nobody she remembers
        self.assertEqual(_fill(st, "How Hermione stands with Eli: " + ANSWER)[0][0], ANSWER)
        st.memories["h"].append(MemberNote(text="x"))
        (rel, basis), _ = _fill(_rstate())
        self.assertFalse(cm.apply_relation(st, "h", rel, basis))               # memories changed meanwhile

    def test_nothing_between_them_keeps_the_old_relation(self):
        st = _rstate()
        st.edges.append(RelationshipEdge(source="h", target="p", relation="classmate"))
        cm.apply_relation(st, "h", *_fill(st, "NONE")[0])
        e = st.edge("h", "p")
        self.assertEqual((e.relation, e.relation_by), ("classmate", ""))
        self.assertEqual(cm.relations_due(st), [])


class FillJob(TurnsBase):
    def test_the_memory_job_fills_it_and_a_turn_meanwhile_keeps_its_feeling(self):
        st = self.t.campaigns.load_state(self.cid)
        pid = st.player().id
        st.memories[self.mara.id] = [MemberNote(text="Wren paid her ferry debt"), MemberNote(text="Wren kept her secret")]
        self.t.campaigns.commit(self.cid, [], st, st.state_revision)
        k = Model("Indebted ally: Wren paid her ferry debt and kept her secret")
        player = self.t.catalog.players.get(self.player.id)
        ev = asyncio.run(Jobs.fill_relations(self.t.campaigns, self.cid, k, player))
        self.assertEqual((ev.type, ev.payload["relations"]),
                         ("relation_updated", {self.mara.id: "Indebted ally: Wren paid her ferry debt and kept her secret"}))
        e = self.t.campaigns.load_state(self.cid).edge(self.mara.id, pid)
        self.assertEqual(e.relation_by, "engine")
        self.assertIsNone(asyncio.run(Jobs.fill_relations(self.t.campaigns, self.cid, k, player)))   # nothing due
        # A turn that started before the job is composed again over it (a memory event): it keeps the job's
        # relation and adds its own feeling.
        self.assertIn("relation_updated", cm.MEMORY_EVENTS)
        self.model.tokens = ['[Mara Vell] "Thank you."']
        self.model.extract = '{"feelings": [{"from": "Mara Vell", "to": "Wren", "note": "grateful"}]}'
        self.turn("I nod.")
        e = self.t.campaigns.load_state(self.cid).edge(self.mara.id, pid)
        self.assertEqual((e.relation_by, e.note), ("engine", "grateful"))

    def test_the_fold_job_runs_it_and_memories_changing_meanwhile_commit_nothing(self):
        st = self.t.campaigns.load_state(self.cid)
        st.memories[self.mara.id] = [MemberNote(text="Wren paid her ferry debt"), MemberNote(text="Wren kept her secret")]
        self.t.campaigns.commit(self.cid, [], st, st.state_revision)
        before = self.t.campaigns.load_state(self.cid).state_revision
        cid, store = self.cid, self.t.campaigns

        class Moving(Model):                                          # a fold lands while it thinks
            async def generate_answer(self, prompt, params):
                fresh = store.load_state(cid)
                fresh.memories[next(iter(fresh.memories))].append(MemberNote(text="Wren lied to her"))
                store.commit(cid, [], fresh, fresh.state_revision)
                return await super().generate_answer(prompt, params)
        player = self.t.catalog.players.get(self.player.id)
        self.assertIsNone(asyncio.run(Jobs.fill_relations(store, cid, Moving("Ally of Wren"), player)))
        self.assertEqual(store.load_state(cid).state_revision, before + 1)          # only the meddling commit
        k = Model("Ally of Wren: she paid the debt")
        asyncio.run(Jobs().fold(self.t, k, cid, 8192))
        self.assertTrue(any(p.startswith("Below is everything Mara Vell remembers") for p in k.prompts))
        self.assertEqual(store.read_events(cid)[-1].type, "relation_updated")

    def test_a_turn_racing_the_job_is_recomposed_over_it(self):
        st = self.t.campaigns.load_state(self.cid)
        st.memories[self.mara.id] = [MemberNote(text="Wren paid her ferry debt"), MemberNote(text="Wren kept her secret")]
        self.t.campaigns.commit(self.cid, [], st, st.state_revision)
        player = self.t.catalog.players.get(self.player.id)
        real = self.model.generate_answer

        async def extract_after_the_job(prompt, params):              # the job lands mid-turn
            if prompt.startswith("You keep the records"):
                await Jobs.fill_relations(self.t.campaigns, self.cid, Model("Indebted ally of Wren"), player)
            return await real(prompt, params)
        self.model.generate_answer = extract_after_the_job
        self.model.tokens = ['[Mara Vell] "Thank you."']
        self.model.extract = '{"feelings": [{"from": "Mara Vell", "to": "Wren", "note": "grateful"}]}'
        out = self.turn("I nod.")
        self.assertTrue(out[-1]["done"])
        e = self.t.campaigns.load_state(self.cid).edge(self.mara.id, st.player().id)
        self.assertEqual((e.relation, e.note), ("Indebted ally of Wren", "grateful"))


if __name__ == "__main__":
    unittest.main()
