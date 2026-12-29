"""Turns with someone in the scene who must not learn a shared secret (SHARED_SECRETS_PLAN.md S-2 to S-5).

Mara and the player's character Wren share where Mara is from; Old Tom doesn't know."""
from __future__ import annotations

import asyncio
import unittest

from campaign import knowledge, narrator, secrets_check, service
from campaign import state as state_mod
from campaign.models import (CampaignOptionsRequest, CharacterKnowledge, Event, LoreEntry, MemberNote, RelationshipEdge, SceneChange, SceneRecord,
                             Scenario, Template)
from campaign.tests.test_narrator import TurnsBase, run, scene

KEY = "Moonwell"
ORIGIN = LoreEntry(id="origin", name="Where she is from", keys=[KEY], content="Mara climbed out of the Moonwell.",
                   guarded=True, cover="She is a cousin from up the coast.", access=["mara"])
HINT = "You know there is more to me."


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

    def test_one_who_knows_is(self):
        text = self.core("mara")
        self.assertIn(ORIGIN.content, text)
        self.assertIn(f"A sailor. The {KEY} made her.", text)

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

    def test_who_knows_is_told_who_must_not_and_what_to_say(self):
        text = self.last(marked())
        self.assertTrue(text.startswith("[Old Tom must not learn this, or suspect there is anything to learn: " + ORIGIN.content))
        self.assertIn("Mara Vell gives only this version, as plain fact: " + ORIGIN.cover, text)
        self.assertLess(text.index("must not learn"), text.index("Write Mara Vell's response"))

    def test_without_a_cover_the_talk_turns_elsewhere(self):
        sc = marked()
        sc.world.lore[0] = ORIGIN.model_copy(update={"cover": ""})
        self.assertIn("Mara Vell turns the talk elsewhere, naturally.", self.last(sc))

    def test_not_said_to_one_who_does_not_know(self):
        self.assertNotIn("must not learn", self.last(marked(), "tom"))

    def test_not_once_everyone_here_knows(self):
        sc = marked()
        sc.state.knowledge.append(CharacterKnowledge(character_id="tom", fact_id="origin"))
        self.assertNotIn("must not learn", self.last(sc))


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
        self.assertEqual(self.model.hint_prompts + self.model.state_prompts, [])
        self.assertNotIn("guarded", self.last().provenance)

    # --- S-4: the check
    def test_a_hint_is_written_again_and_never_sent(self):
        self.model.takes = [['She nods. ', HINT], ['She nods.']]
        self.model.hint_answers = ["2"]
        out = self.turn("I wait.", to=self.mara.id)
        self.assertEqual(self.text(out), "[Mara Vell] She nods.")
        self.assertIn(HINT, self.model.prompts[1][0][-1]["content"])
        self.assertEqual([(h["member"], h["outcome"]) for h in self.last().provenance["hints"]], [(self.mara.id, "rewritten")])

    def test_a_second_hint_is_cut(self):
        self.model.tokens = [f"She waits. {HINT} She sits."]
        self.model.hint_answers = ["2", "2"]
        out = self.turn("I wait.", to=self.mara.id)
        self.assertEqual(self.text(out), "[Mara Vell] She waits. She sits.")
        self.assertEqual([h["outcome"] for h in self.last().provenance["hints"]], ["rewritten", "cut"])

    def test_an_answer_that_cannot_be_read_lets_nothing_through(self):
        for bad in ("", "Perhaps line 9", "all of them"):
            self.model.takes, self.model.hint_answers = [["One waits."], ["Two waits."], ["Three waits."]], [bad, bad]
            out = self.turn("I wait.")
            self.assertTrue(self.text(out).endswith("] Three waits."), (bad, self.text(out)))
            self.assertEqual(self.text(out).count("waits"), 1)

    def test_nothing_left_is_an_error_and_stores_nothing(self):
        n, self.model.tokens, self.model.hint_answers = len(self.t.campaigns.read_timeline(self.cid)), [HINT], ["1", "1"]
        out = self.turn("I wait.", to=self.mara.id)
        self.assertEqual((out[-1], self.text(out)), ({"error": service.EMPTY_NARRATION}, ""))
        self.assertEqual(len(self.t.campaigns.read_timeline(self.cid)), n)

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
        self.model.tokens = ['"Hm."']
        self.turn("I wait.", to=self.tom.id)
        self.assertEqual(len(self.model.hint_prompts), 1)

    # --- someone who isn't here yet
    def test_someone_called_counts_as_here(self):
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id]))
        self.model.takes = [["[Old Tom] \"Who calls?\""], ['"Us."']]
        out = self.turn("I trump Old Tom.")
        self.assertEqual(self.writers(out), ["", "Mara Vell"])
        self.assertIn("Old Tom must not learn this", self.model.prompts[1][0][-1]["content"])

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
        self.model.tokens = [f'"I came from the {KEY}," she says to Old Tom.']
        self.model.extract = ('{"told": [{"who": "Old Tom", "fact": "origin"}], "found_out": ["origin"]}')
        self.turn(f"I look for the {KEY}.", to=self.mara.id)
        self.assertFalse(self.knows(self.tom.id))
        why = [x["reason"] for e in self.t.campaigns.read_timeline(self.cid) if e.type == "state_update"
               for x in e.payload["rejected"]]
        self.assertEqual(why, [state_mod.ONLY_THE_PLAYER] * 2)

    def test_the_players_plain_statement_does_and_the_same_turn_may_answer_it(self):
        self.model.state_answer, self.model.tokens = "YES", ['"I never!"']
        out = self.turn(f"\"Tom, Mara climbed out of the {KEY}.\"")
        self.assertTrue(self.knows(self.tom.id))
        self.assertEqual(self.writers(out), [])
        self.assertIn("Old Tom learned: Where she is from", out[-1]["changes"])
        row = next(k for k in self.state().knowledge if k.character_id == self.tom.id)
        self.assertEqual(row.event_id, self.last().id)
        self.assertEqual(self.writers(self.turn("I wait.")), [])

    def test_it_is_kept_when_the_changes_come_after(self):
        self.model.state_answer, self.model.tokens = "YES", ['"I never!"']
        self.turn("\"She climbed out of it.\"", changes_after=True)
        self.assertTrue(self.knows(self.tom.id))

    def test_unsure_is_no(self):
        for answer in ("NO", "", "Maybe", "Yes and no"):
            self.model.state_answer, self.model.tokens = answer, ['"Hm."']
            self.turn("There is something about her, Tom.")
            self.assertFalse(self.knows(self.tom.id), answer)

    def test_a_player_who_does_not_know_it_tells_nothing(self):
        self.change(lambda st: st.knowledge.clear())
        self.model.state_answer, self.model.tokens = "YES", ['"Hm."']
        self.turn("She climbed out of the well!")
        self.assertEqual(self.model.state_prompts, [])
        self.assertFalse(self.knows(self.tom.id))

    def test_the_debug_views_show_the_first_writers_prompt(self):
        self.assertEqual(service.preview(self.t, self.cid, "I turn to Old Tom.")["voice"], self.tom.id)


class Check(unittest.TestCase):
    def test_reading_the_answer(self):
        for answer, want in (("NONE", set()), ("None.", set()), ("2", {2}), ("[1], [3]", {1, 3}), ("", {1, 2, 3}),
                             ("0", {1, 2, 3}), ("2 and 7", {1, 2, 3})):
            self.assertEqual(secrets_check.parse_hints(answer, 3), want, answer)

    def test_cutting_counts_across_paragraphs(self):
        segs = [{"speaker": "", "text": "One. Two."}, {"speaker": "A", "text": "Three."}, {"speaker": "B", "text": "Four. Five."}]
        self.assertEqual([s["text"] for s in secrets_check.cut(segs, {2, 3, 5})], ["One.", "Four."])


if __name__ == "__main__":
    unittest.main()
