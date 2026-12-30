"""Turns with someone in the scene who must not learn a shared secret (SHARED_SECRETS_PLAN.md S-2 to S-5, S-12).

Mara and the player's character Wren share where Mara is from; Old Tom doesn't know."""
from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from campaign import knowledge, narrator, service
from campaign import state as state_mod
from campaign.models import (CampaignOptionsRequest, CharacterKnowledge, Event, LoreEntry, MemberNote, RelationshipEdge, SceneChange, SceneRecord,
                             Scenario, Template)
from campaign.tests.test_narrator import TurnsBase, run, scene
from chat import fortuna

KEY = "Moonwell"
ORIGIN = LoreEntry(id="origin", name="Where she is from", keys=[KEY], content="Mara climbed out of the Moonwell.",
                   guarded=True, cover="She is a cousin from up the coast.", access=["mara"])
HINT = "You know there is more to me."


class Judge:
    """Fortuna, answering by what is asked: `yes` maps the start of a question to what makes it a yes."""
    def __init__(self, on=True):
        self.on, self.asked, self.yes, self.to = on, [], {}, {}

    def available(self):
        return self.on

    async def decide(self, state, questions, timeout=None):
        """Whom the player speaks to: `to` maps a name to how likely it is them."""
        self.asked.append((questions["q"]["instructions"], state))
        if isinstance(self.to, Exception):
            raise self.to
        named = {k: next((p for n, p in self.to.items() if f"says it to {n}," in v), 0.0) for k, v in questions["q"]["criteria"].items()}
        return {"q": {"probabilities": {**named, "nobody": 1 - sum(named.values())}}}

    async def noul(self, state, questions, timeout=None):
        text = questions["q"][0]
        self.asked.append((text, state))
        for start, test in self.yes.items():
            if text.startswith(start):
                p = test(state.split("\n\n", 1)[1])
                if isinstance(p, Exception):
                    raise p
                return {"q": float(p)}
        return {"q": 0.0}


class Without(unittest.TestCase):
    def cut(self, text, *keys):
        return knowledge.without(text, [ORIGIN.model_copy(update={"keys": list(keys or (KEY,))})])

    def test_only_the_sentences_that_hold_it_go(self):
        self.assertEqual(self.cut('She waits. The moonwells sang. "Fine." She left.'), 'She waits. "Fine." She left.')
        self.assertEqual(self.cut("One.\nBorn of the Moonwell.\nTwo."), "One.\nTwo.")

    def test_a_name_or_label_stays(self):
        self.assertEqual(self.cut("- Mara (side): From the Moonwell."), "- Mara (side)")
        self.assertEqual(self.cut("Personality: Bold. Loves the Moonwell. Kind."), "Personality: Bold. Kind.")
        self.assertEqual(self.cut("With Wren: has met Wren; relationship: Moonwell twin; just now: warm"),
                         "With Wren: has met Wren; just now: warm")

    def test_nothing_else_is_touched(self):
        for text in ("", "She waits.  Twice.\n\n- [Mara]: a; b", "The moon. A well."):
            self.assertEqual(self.cut(text), text)
        self.assertEqual(knowledge.without(f"A {KEY}.", []), f"A {KEY}.")
        self.assertEqual(self.cut("Any text.", " "), "Any text.")


def marked():
    """A scene with the word in every place D-5 names."""
    says = f"The {KEY} made her."
    sc = scene(old_tom="present", player_input="I look out to sea.")
    sc.world = sc.world.model_copy(update={"rules": f"Keep calm. {says}", "description": f"A town. {says}",
                                           "narrator_guidance": f"Be brief. {says}", "lore": [
                                               ORIGIN, LoreEntry(id="sea", name="The sea", constant=True, content=f"Cold. {says}")]})
    sc.scenario = Scenario(description=f"Wren arrives. {says}")
    sc.player = sc.player.model_copy(update={"description": f"A sailor. {says}", "abilities": f"Knots. {says}"})
    mara = sc.templates["mara"]
    sc.templates = {**sc.templates, "mara": mara.model_copy(update={"secret_ids": ["origin"], "description": f"{says} A lamplighter."}),
                    "tom": sc.templates["tom"].model_copy(update={"description": f"The ferryman. {says}", "personality": f"Gruff. {says}",
                                                                  "goals": [says], "example_dialogue": says})}
    st = sc.state
    st.knowledge.append(CharacterKnowledge(character_id=st.player().id, fact_id="origin"))
    st.session_summary, st.summary_through = f"They met. {says}", 1
    st.memories["tom"] = [MemberNote(text=says)]
    st.cast["tom"].notes = says
    st.edges.append(RelationshipEdge(source="tom", target="mara", has_met=True, relation="friend", note=says))
    st.scene_records = [SceneRecord(scene=1, text=f"- {says}", present=["tom"], event_id="s1")]
    sc.events = [Event(type="scene_changed", id="s1", seq=1), Event(type="setup", seq=2, payload={"text": says}),
                 Event(type="narration", seq=1, participants=["mara"], payload={"text": says, "present": ["mara"]}),
                 Event(type="narration", seq=4, participants=["mara"], payload={"text": f"Fog. {says}", "present": ["mara"]})]
    sc.recalled = [{"text": says, "seq": 1}]
    sc.direction, sc.retake, sc.story = says, f"Another take. {says}", f"Press on. {says}"
    sc.story_now = says
    return sc


def said(compiled):
    return "\n".join(m["content"] for m in compiled.messages)


class NeverShown(unittest.TestCase):
    def core(self, who, sc=None):
        sc = sc or marked()
        return said(narrator.compile_core(sc, sc.state.cast[who], 32768))

    def test_a_character_who_does_not_know_is_never_shown_it(self):
        for order in ("stable_first", "classic"):
            sc = marked()
            text = said(narrator.compile_core(sc, sc.state.cast["tom"], 32768, order=order))
            self.assertNotIn(KEY.lower(), text.lower())
            self.assertNotIn("Where she is from", text)
            self.assertIn("The ferryman.", text)
            self.assertIn("Mara Vell", text)

    def test_nor_is_the_narrator_of_a_guarded_turn(self):
        for order in ("stable_first", "classic"):
            text = said(narrator.compile_turn(marked(), 32768, order=order))
            self.assertNotIn(KEY.lower(), text.lower())
            self.assertNotIn("Where she is from", text)
            self.assertIn("A lamplighter.", text)
            self.assertIn("They met.", text)

    def test_nor_is_one_who_knows_while_someone_here_does_not(self):
        for order in ("stable_first", "classic"):
            sc = marked()
            text = said(narrator.compile_core(sc, sc.state.cast["mara"], 32768, order=order))
            self.assertNotIn(ORIGIN.content, text)
            self.assertNotIn(f"A sailor. The {KEY} made her.", text)
            self.assertIn("A sailor.", text)

    def test_the_entry_itself_is_hidden_whatever_its_words(self):
        for who in ("mara", "tom"):
            sc = marked()
            sc.world.lore[0] = ORIGIN.model_copy(update={"content": "She was never born.", "constant": True})
            self.assertNotIn("never born", self.core(who, sc))

    def test_one_who_knows_is_shown_it_once_the_player_raises_it_or_all_know(self):
        sc = marked()
        sc.raised = ["origin"]
        self.assertIn(ORIGIN.content, self.core("mara", sc))
        self.assertNotIn(KEY, self.core("tom", sc))
        sc = marked()
        sc.state.cast["tom"].presence = "absent"
        self.assertIn(ORIGIN.content, self.core("mara", sc))
        self.assertIn(f"A sailor. The {KEY} made her.", self.core("mara", sc))

    def test_earlier_turns_and_lines_about_it_are_left_out(self):
        sc = marked()
        sc.events.append(Event(type="narration", id="plan", seq=5, participants=["mara"],
                               payload={"text": "Let us rehearse.", "present": ["mara"]}))
        sc.state.session_summary = "They met.\nThey rehearsed."
        for who in ("mara", None):
            write = lambda: said(narrator.compile_core(sc, sc.state.cast[who], 32768) if who else narrator.compile_turn(sc, 32768))
            sc.unsaid = {}
            self.assertIn("Let us rehearse.", write())
            sc.unsaid = {"origin": {"plan", "They rehearsed."}}
            self.assertNotIn("rehearse", write())
        sc.raised = ["origin"]
        self.assertIn("Let us rehearse.", self.core("mara", sc))

    def test_the_narrator_is_when_everyone_here_knows(self):
        sc = marked()
        sc.state.cast["tom"].presence = "absent"
        self.assertIn(KEY, said(narrator.compile_turn(sc, 32768)))

    def test_what_they_saw_themselves_is_not_cut(self):
        sc = marked()
        sc.events[-1].payload["present"] = ["mara", "tom"]
        self.assertIn(KEY, self.core("tom", sc))


class Guarding(unittest.TestCase):
    def last(self, sc, who="mara"):
        return narrator.compile_core(sc, sc.state.cast[who], 32768).messages[-1]["content"]

    def test_who_knows_is_told_the_cover_as_true(self):
        text = self.last(marked())
        self.assertTrue(text.startswith("[True, and known to Mara Vell: " + ORIGIN.cover))
        self.assertNotIn("must not learn", text)

    def test_without_a_cover_the_talk_turns_elsewhere(self):
        sc = marked()
        sc.world.lore[0] = ORIGIN.model_copy(update={"cover": ""})
        self.assertIn("[If the talk comes to \u201cWhere she is from\u201d, Mara Vell speaks of something else.]", self.last(sc))
        sc.world.lore[0] = ORIGIN.model_copy(update={"cover": "", "name": "The Moonwell"})
        self.assertNotIn("If the talk", self.last(sc))

    def test_when_the_player_raises_it_they_are_told_who_must_not_learn(self):
        sc = marked()
        sc.raised = ["origin"]
        text = self.last(sc)
        self.assertTrue(text.startswith("[Old Tom must not learn this, or suspect there is anything to learn: " + ORIGIN.content))
        self.assertIn("Mara Vell gives only this version, as plain fact: " + ORIGIN.cover, text)

    def test_not_said_to_one_who_does_not_know(self):
        self.assertNotIn("True, and known", self.last(marked(), "tom"))

    def test_not_once_everyone_here_knows(self):
        sc = marked()
        sc.state.knowledge.append(CharacterKnowledge(character_id="tom", fact_id="origin"))
        self.assertNotIn("True, and known", self.last(sc))


class Turn(TurnsBase):
    def setUp(self):
        super().setUp()
        w = self.t.catalog.worlds.get(self.world.id)
        w.lore.append(ORIGIN.model_copy(update={"access": [self.mara.id]}))
        self.t.catalog.worlds.save(w)
        self.pid = self.state().player().id
        self.change(lambda st: st.knowledge.append(CharacterKnowledge(character_id=self.pid, fact_id="origin")))
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id, self.tom.id]))
        self.model.extract = "{}"
        self.judge = Judge()
        patch = mock.patch.object(fortuna, "client", lambda: self.judge)
        patch.start()
        self.addCleanup(patch.stop)

    def state(self):
        return self.t.campaigns.load_state(self.cid)

    def change(self, fn):
        st = self.state()
        fn(st)
        self.t.campaigns.commit(self.cid, [], st, st.state_revision)

    def last(self):
        return [e for e in self.t.campaigns.read_timeline(self.cid) if e.type == "narration"][-1]

    def writers(self, out):
        return [x["writing"]["name"] for x in out if "writing" in x]

    def text(self, out):
        return "".join(x.get("token", "") for x in out)

    def knows(self, who):
        return any(k.character_id == who and k.fact_id == "origin" for k in self.state().knowledge)

    def spoken_to_narrator(self):
        """A campaign where a turn to one character is still the whole scene's."""
        service.set_options(self.t, self.cid, CampaignOptionsRequest(addressed_voice=False))

    # --- S-4: who writes, and in what order
    def test_each_character_is_written_alone_in_order(self):
        self.spoken_to_narrator()
        self.model.takes = [['"Aye," he says.'], ['"Evening," she says.']]
        out = self.turn("I turn to Old Tom.")             # spoken to first, though Mara comes first in the cast
        self.assertEqual(self.writers(out), ["Old Tom", "Mara Vell"])
        self.assertEqual(self.text(out), '[Old Tom] "Aye," he says.\n\n[Mara Vell] "Evening," she says.')
        self.assertEqual([p[0][0]["content"].split(" in a long")[0] for p in self.model.prompts], ["You are Old Tom", "You are Mara Vell"])
        self.assertIn('(So far this turn)\n[Old Tom] "Aye," he says.', self.model.prompts[1][0][-2]["content"])
        self.assertNotIn("So far this turn", self.model.prompts[0][0][-2]["content"])
        prov = self.last().provenance
        self.assertEqual((prov["guarded"], prov["voices"]), (["origin"], [self.tom.id, self.mara.id]))
        self.assertNotIn("hints", prov)
        self.assertEqual(out[-1]["text"], self.text(out))

    def test_who_has_been_quiet_longest_goes_first(self):
        self.model.tokens = ['"Hm."']
        self.turn("I sit down.", to=self.mara.id)
        self.assertEqual(self.writers(self.turn("I wait."))[0], "Old Tom")

    def test_who_the_player_speaks_to_goes_first(self):
        self.model.tokens = ['"Hm."']
        self.turn("I sit down.", to=self.tom.id)                       # so Mara would go first
        for to, first in (({"Old Tom": 0.9}, "Old Tom"), ({"Old Tom": 0.8}, "Mara Vell"), (fortuna.FortunaError("down"), "Mara Vell")):
            self.judge.to = to
            self.assertEqual(self.writers(self.turn("What do you say, old man?"))[0], first)
            said_so = [p for p, *_ in self.model.prompts[-2:] if "says this to Old Tom, not to Mara Vell." in str(p)]
            self.assertEqual(len(said_so), int(first == "Old Tom"))
            self.assertNotIn("not to Old Tom", str(self.model.prompts[-2:]))
            self.turn("I sit down.", to=self.tom.id)

    def test_nobody_is_asked_when_a_name_says_so(self):
        self.spoken_to_narrator()
        self.model.tokens = ['"Hm."']
        self.judge.to = {"Mara Vell": 1.0}
        self.assertEqual(self.writers(self.turn("I turn to Old Tom."))[0], "Old Tom")
        self.assertFalse([q for q, _ in self.judge.asked if q.startswith("Who is")])

    def test_at_most_three(self):
        for i in range(3):
            t = self.t.catalog.templates.save(Template(name=f"Hand{i} Pike", description="A hand."))
            self.change(lambda st, t=t: st.cast.update({t.id: st.cast[self.tom.id].model_copy(
                update={"id": t.id, "template_id": t.id, "display_name": t.name, "aliases": []})}))
        self.model.tokens = ['"Hm."']
        out = self.turn("I wait.")
        self.assertEqual(len(self.writers(out)), 3)
        self.assertEqual(len(set(self.last().provenance["rested"])), 2)

    def test_a_turn_to_one_is_theirs_only(self):
        self.model.tokens = ['"Aye."']
        self.assertEqual(self.writers(self.turn("Well?", to=self.tom.id)), ["Old Tom"])

    def test_a_move_is_the_narrators_and_never_theirs_to_voice(self):
        self.model.takes = [["The road climbs.\n\n[Old Tom] \"I shouldn't speak.\""]]
        out = self.turn("I walk to the lighthouse.")
        self.assertEqual(self.writers(out), [""])
        self.assertEqual(self.text(out), "The road climbs.")
        self.assertIn("Never write for Mara Vell or Old Tom: another writer plays them.", self.model.prompts[0][0][-1]["content"])

    def test_one_line_for_another_is_dropped(self):
        self.spoken_to_narrator()
        self.model.takes = [['[Old Tom] "Aye."\n\n[Mara Vell] "Tell him."'], ['[Mara Vell] "Evening."']]
        self.assertEqual(self.text(self.turn("I turn to Old Tom.")), '[Old Tom] "Aye."\n\n[Mara Vell] "Evening."')

    def test_a_line_spoken_to_another_is_still_theirs(self):
        self.model.tokens = ['"Evening," she says to Old Tom.']
        self.assertEqual(self.text(self.turn("I wait.", to=self.mara.id)), '[Mara Vell] "Evening," she says to Old Tom.')

    def test_everyone_knowing_is_an_ordinary_turn(self):
        self.change(lambda st: st.knowledge.append(CharacterKnowledge(character_id=self.tom.id, fact_id="origin")))
        self.model.tokens = ["Fog. ", "More fog."]
        out = self.turn("I wait.")
        self.assertEqual(([x["token"] for x in out if "token" in x], self.writers(out)), (["Fog. ", "More fog."], []))
        self.assertEqual(self.judge.asked + self.model.state_prompts, [])
        self.assertNotIn("guarded", self.last().provenance)

    # --- S-12: what is shown while it is written, and the check after
    def test_it_streams_by_the_sentence(self):
        self.model.takes = [["The rain ", "falls. She ", "turns away", " from it."]]
        out = self.turn("I wait.", to=self.mara.id)
        self.assertEqual([x["token"] for x in out if "token" in x], ["[Mara Vell] The rain falls.", " She turns away from it."])

    def test_a_sentence_with_its_words_is_never_sent(self):
        self.model.takes = [["She waits. The Moon", "well made me. She sits."]]
        out = self.turn("I wait.", to=self.mara.id)
        self.assertNotIn("made me", self.text(out))
        self.assertEqual(out[-1]["text"], "[Mara Vell] She waits. She sits.")
        self.assertEqual([(h["member"], h["outcome"]) for h in self.last().provenance["hints"]], [(self.mara.id, "cut")])

    def test_what_everyone_hears_anyway_is_no_slip(self):
        self.model.takes = [["She looks at the Moonwell."]]
        out = self.turn("I point at the Moonwell.", to=self.mara.id)           # said openly: Fortuna says it is no aside
        self.assertEqual(self.text(out), "[Mara Vell] She looks at the Moonwell.")
        self.model.takes = [["He looks at the Moonwell."]]                      # and who doesn't know can't give it away
        self.assertIn("Moonwell", self.text(self.turn("I wait.", to=self.tom.id)))

    def test_each_way_of_giving_someone_a_line_is_seen(self):
        speech = narrator.speech_of(["G\u00e9rard"])
        for verb in ("says", "repeats", "continues", "admits", "observes"):
            self.assertTrue(speech.search(f'"Aye," G\u00e9rard {verb}, slowly.'), verb)
            self.assertTrue(speech.search(f'G\u00e9rard {verb}, "Aye."'), verb)
        self.assertFalse(speech.search('"Aye," she says to G\u00e9rard.'))

    def test_a_lone_writer_speaks_for_nobody_else(self):
        self.model.takes = [["She nods.\n\n\"And how much do I need to know?\" Old Tom asks. \"Tell me.\"\n\nShe sits.\n\n"
                             "Old Tom's laugh rumbles out. \"Aye.\"\n\n[Old Tom] \"Well?\"\n\n\"Evening,\" she says to Old Tom."]]
        out = self.turn("I wait.", to=self.mara.id)
        want = "[Mara Vell] She nods.\n\nShe sits.\n\n\"Evening,\" she says to Old Tom."
        self.assertEqual(self.text(out), want)
        self.assertEqual(out[-1]["text"].replace("[Mara Vell] ", ""), want.replace("[Mara Vell] ", ""))

    def test_without_fortuna_the_words_alone_decide(self):
        for judge in (Judge(on=False), Judge()):
            judge.yes = {q: lambda s: fortuna.FortunaError("down") for q in ("Who", "Does")}
            self.judge = judge
            self.model.takes = [["She waits. From the Moonwell. She sits."]]
            self.assertEqual(self.turn("I wait.", to=self.mara.id)[-1]["text"], "[Mara Vell] She waits. She sits.")

    def test_nothing_left_is_an_error_and_stores_nothing(self):
        n, self.model.tokens = len(self.t.campaigns.read_timeline(self.cid)), [f"The {KEY} made me."]
        out = self.turn("I wait.", to=self.mara.id)
        self.assertEqual((out[-1], self.text(out)), ({"error": service.EMPTY_NARRATION}, ""))
        self.assertEqual(len(self.t.campaigns.read_timeline(self.cid)), n)

    # --- S-12: what they are given of earlier, and of the player's action
    def test_a_private_turn_about_it_is_left_out_and_asked_about_once(self):
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id]))
        self.model.tokens = ["We rehearse it."]
        self.turn("Let us practise.", to=self.mara.id)
        self.model.tokens = ["Gulls cry."]
        self.turn("What a day.", to=self.mara.id)
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id, self.tom.id]))
        self.judge.yes["Does this touch"] = lambda s: "rehearse" in s
        for _ in range(2):
            self.turn("I wait.", to=self.mara.id)
            sent = str(self.model.prompts[-1][0])
            self.assertNotIn("rehearse", sent)
            self.assertNotIn("practise", sent)
            self.assertIn("Gulls cry.", sent)
        asked = [s for q, s in self.judge.asked if q.startswith("Does this touch") and "rehearse" in s]
        self.assertEqual(len(asked), 1)

    def private(self, *turns):
        """Turns with only Mara there, then Old Tom comes."""
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id]))
        ids = []
        for text in turns:
            self.model.tokens = [text]
            self.turn("Go on.", to=self.mara.id)
            ids.append(self.last().id)
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id, self.tom.id]))
        self.judge.yes["Does this touch"] = lambda s: "rehearse" in s
        self.model.tokens = ["She waits."]
        return ids

    def to_mara(self):
        self.turn("I wait.", to=self.mara.id)
        return str(self.model.prompts[-1][0])

    def test_what_comes_between_two_of_those_is_left_out_too(self):
        self.private("Rain falls.", "We rehearse it.", "You are real to me.", "We rehearse more.", "Gulls cry.", "Fog comes.", "We rehearse last.")
        sent = self.to_mara()
        self.assertNotIn("real to me", sent)
        for text in ("Rain falls.", "Gulls cry.", "Fog comes."):
            self.assertIn(text, sent)

    def test_a_turn_everyone_was_there_for_is_never_left_out(self):
        self.private("We rehearse it.")
        self.model.tokens = ["All three laugh."]
        self.turn("I laugh.", to=self.mara.id)
        self.private("We rehearse more.")
        self.assertIn("All three laugh.", self.to_mara())

    def test_a_summary_line_between_two_of_those_goes_too(self):
        self.private()
        self.change(lambda st: setattr(st, "session_summary", "They met.\nThey rehearse.\nHe comforts her.\nThey rehearse again.\nTea."))
        sent = self.to_mara()
        self.assertNotIn("comforts", sent)
        self.assertIn("They met.", sent)
        self.assertIn("Tea.", sent)

    def test_memories_that_come_mostly_from_those_turns_are_left_out(self):
        a, b, c = self.private("We rehearse it.", "We rehearse more.", "Gulls cry.")
        self.change(lambda st: (setattr(st, "summary_through", 10 ** 6), st.memories.update({self.mara.id: [
            MemberNote(text="He called her real", event_ids=[a, b, c]), MemberNote(text="He fed the gulls", event_ids=[a, c]),
            MemberNote(text="He likes tea")]})))
        sent = self.to_mara()
        self.assertNotIn("called her real", sent)
        self.assertIn("He fed the gulls; He likes tea", sent)
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id]))
        self.assertIn("called her real", self.to_mara())

    def test_a_recalled_piece_of_a_left_out_turn_goes_whatever_it_says(self):
        self.private("We rehearse it.")
        seq = self.last().seq
        hits = [{"text": "A tender word.", "seq": seq, "event_id": "x"}, {"text": "An old song.", "seq": 0, "event_id": "y"}]
        with mock.patch.object(service.recall_mod, "search", lambda *a, **k: [dict(h) for h in hits]):
            sent = self.to_mara()
        self.assertNotIn("A tender word.", sent)
        self.assertIn("An old song.", sent)

    def test_only_the_newest_of_the_old_turns_are_asked_about(self):
        self.private("Rain falls.", "Wind blows.", "Gulls cry.")
        self.change(lambda st: setattr(st, "summary_through", 10 ** 6))
        with mock.patch.object(service, "OLD_TURNS", 2):
            self.to_mara()
        asked = " ".join(s for q, s in self.judge.asked if q.startswith("Does this touch"))
        self.assertNotIn("Rain falls.", asked)
        self.assertIn("Wind blows.", asked)

    def test_without_fortuna_a_private_turn_with_its_words_is_left_out_whole(self):
        self.judge.on = False
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id]))
        self.model.tokens = [f"She points at the {KEY}. Nobody else must hear."]
        self.turn("Let us practise.", to=self.mara.id)
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id, self.tom.id]))
        self.model.tokens = ["She waits."]
        self.turn("I wait.", to=self.mara.id)
        self.assertNotIn("Nobody else must hear", str(self.model.prompts[-1][0]))

    def test_what_is_whispered_reaches_only_who_knows(self):
        self.spoken_to_narrator()
        self.judge.yes["Does this hold"] = lambda s: "whisper" in s
        action = f"I sit down. I whisper to Mara: the {KEY} must stay ours."
        self.model.tokens = ['"Hm."']
        self.turn(action)
        by = {p[0][0]["content"].split(" in a long")[0]: str(p[0]) for p in self.model.prompts[-2:]}
        self.assertIn("must stay ours", by["You are Mara Vell"])
        self.assertIn("Old Tom must not learn this", by["You are Mara Vell"])
        self.assertNotIn("must stay ours", by["You are Old Tom"])
        self.assertIn("I sit down.", by["You are Old Tom"])

    def test_another_take_and_a_draft_go_the_same_way(self):
        self.model.tokens = ['"Hm."']
        self.turn("I wait.")
        self.assertEqual(len(self.writers(self.turn("", retake=True))), 2)
        self.assertEqual(self.last().provenance["guarded"], ["origin"])
        self.assertEqual(len(self.writers(run(service.draft_turn(self.t, self.model, self.cid, "I wait.")))), 2)

    def test_stopping_halfway_stores_nothing(self):
        n = len(self.t.campaigns.read_timeline(self.cid))
        self.model.tokens = ['"Hm."']

        async def leave():
            gen = service.turn(self.t, self.model, self.cid, "I wait.")
            async for item in gen:
                if "token" in item:
                    break
            await gen.aclose()
        asyncio.run(leave())
        self.assertEqual(len(self.t.campaigns.read_timeline(self.cid)), n)

    def test_the_checks_do_not_need_the_guard_option(self):
        service.set_options(self.t, self.cid, CampaignOptionsRequest(guard=False))
        self.model.tokens = [f"She waits. The {KEY}."]
        self.assertEqual(self.turn("I wait.", to=self.mara.id)[-1]["text"], "[Mara Vell] She waits.")

    # --- someone who isn't here yet
    def test_someone_called_counts_as_here(self):
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id]))
        self.model.takes = [["[Old Tom] \"Who calls?\""], ['"Us."']]
        out = self.turn("I trump Old Tom.")
        self.assertEqual(self.writers(out), ["", "Mara Vell"])
        self.assertIn("True, and known to Mara Vell", self.model.prompts[1][0][-1]["content"])

    def test_someone_only_named_who_comes_in_anyway_is_written_again(self):
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id]))
        self.model.takes = [[f"[Old Tom] \"{HINT}\""], ["[Old Tom] \"Evening.\""], ['"Evening."']]
        out = self.turn("What would Old Tom say?")
        self.assertNotIn(HINT, self.text(out))
        self.assertIn("", self.writers(out))

    def test_being_talked_about_is_an_ordinary_turn(self):
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id]))
        self.model.tokens = ["[Mara Vell] ", "\"He'd laugh.\""]
        out = self.turn("What would Old Tom say?")
        self.assertEqual((self.writers(out), self.text(out)), ([], "[Mara Vell] \"He'd laugh.\""))

    # --- S-5: only the player lets it out
    def test_a_slip_teaches_nobody(self):
        self.judge.yes["Does this hold"] = lambda s: 1             # raised with her, so she is shown it
        self.model.tokens = ['"I climbed out of a well," she says to Old Tom.']
        self.model.extract = ('{"told": [{"who": "Old Tom", "fact": "origin"}], "found_out": ["origin"]}')
        self.turn(f"I look for the {KEY}.", to=self.mara.id)
        self.assertFalse(self.knows(self.tom.id))
        why = [x["reason"] for e in self.t.campaigns.read_timeline(self.cid) if e.type == "state_update"
               for x in e.payload["rejected"]]
        self.assertEqual(why, [state_mod.ONLY_THE_PLAYER] * 2)

    def test_the_players_plain_statement_does_and_the_same_turn_may_answer_it(self):
        self.judge.on = False
        self.model.state_answer, self.model.tokens = "YES", ['"I never!"']
        out = self.turn(f"\"Tom, Mara climbed out of the {KEY}.\"")
        self.assertTrue(self.knows(self.tom.id))
        self.assertEqual(self.writers(out), [])
        self.assertIn("Old Tom learned: Where she is from", out[-1]["changes"])
        row = next(k for k in self.state().knowledge if k.character_id == self.tom.id)
        self.assertEqual(row.event_id, self.last().id)
        self.assertEqual(self.writers(self.turn("I wait.")), [])

    def test_it_is_kept_when_the_changes_come_after(self):
        self.judge.on = False
        self.model.state_answer, self.model.tokens = "YES", ['"I never!"']
        self.turn("\"She climbed out of it.\"", changes_after=True)
        self.assertTrue(self.knows(self.tom.id))

    def test_fortuna_says_whether_it_was_told_else_the_model(self):
        self.model.tokens = ['"Hm."']
        self.model.state_answer = "YES"
        self.judge.yes["Does Wren plainly tell"] = lambda s: 0.55
        self.turn("There is something about her, Tom.")
        self.assertFalse(self.knows(self.tom.id))
        self.assertEqual(self.model.state_prompts, [])
        self.judge.yes["Does Wren plainly tell"] = lambda s: 0.8
        self.turn("She climbed out of it, Tom.")
        self.assertTrue(self.knows(self.tom.id))

    def test_unsure_is_no(self):
        self.judge.on = False
        for answer in ("NO", "", "Maybe", "Yes and no"):
            self.model.state_answer, self.model.tokens = answer, ['"Hm."']
            self.turn("There is something about her, Tom.")
            self.assertFalse(self.knows(self.tom.id), answer)

    def test_a_player_who_does_not_know_it_tells_nothing(self):
        self.judge.on = False
        self.change(lambda st: st.knowledge.clear())
        self.model.state_answer, self.model.tokens = "YES", ['"Hm."']
        self.turn("She climbed out of the well!")
        self.assertEqual(self.model.state_prompts, [])
        self.assertFalse(self.knows(self.tom.id))

    def test_the_debug_views_show_the_first_writers_prompt(self):
        self.assertEqual(service.preview(self.t, self.cid, "I turn to Old Tom.")["voice"], self.tom.id)


if __name__ == "__main__":
    unittest.main()
