"""S-5 of WHIMSY_CHAT_PLAN.md: the narrator, Write for me and suggestions work in chats. Ported from companion's
tests/test_roleplay_scene.py, the suggestion parts of test_batch2.py, the draft parts of test_batch3.py (#14) and
the narrator parts of test_people.py; chat/tests/test_on_pg.py runs the API ones again on Postgres."""
from __future__ import annotations

import asyncio
import unittest

from campaign import api
from campaign.models import LoreEntry, Person, PlayerCharacter, PlayerSecret, Template
from chat import prompt as pb
from chat import service
from chat.models import Chat, ChatMessage, ChatOptions, SceneRequest
from chat.tests.test_turn import Gate, HeldModel, TurnBase


def chat(*pairs, **opts) -> Chat:
    return Chat(messages=[ChatMessage(role=r, content=c) for r, c in pairs], options=ChatOptions(**opts))


def card(**kw) -> pb.Card:
    return pb.card_view(Template(name=kw.pop("name", "Hermione"), **kw))


BRIAN = PlayerCharacter(name="Brian")


class Prompts(unittest.TestCase):
    def test_narrator_and_draft_prompts_carry_the_scene_and_the_direction(self):
        s = chat(("char", "Shall we?"))
        n = pb.build_narrator_messages(card(), BRIAN, s, "a storm rolls in")
        self.assertIn("narrator", n[0]["content"])
        self.assertIn("Hermione: Shall we?", n[1]["content"])
        self.assertIn("a storm rolls in", n[1]["content"])
        d = pb.build_draft_messages(card(), BRIAN, s, "agree, nervously")
        self.assertIn("Brian's next message", d[0]["content"])
        self.assertIn("agree, nervously", d[1]["content"])

    def test_the_transcript_labels_speakers_skips_system_notes_and_starts_after_the_summary(self):
        s = chat(("char", "Old."), ("user", "Older."), ("system", "NOTE"), ("narrator", "Rain."), ("user", "Hi."))
        s.memory.last_summarized_index, s.memory.summary = 2, "Earlier they met."
        text = pb.build_narrator_messages(card(), BRIAN, s)[1]["content"]
        self.assertIn("The scene, most recent last:\nNarrator: Rain.\n\nBrian: Hi.", text)
        self.assertIn("Story so far:\nEarlier they met.", text)
        self.assertNotIn("NOTE", text)
        self.assertNotIn("Older.", text)
        empty = pb.build_narrator_messages(card(), BRIAN, Chat())[1]["content"]
        self.assertIn("(nothing has happened yet)", empty)

    def test_narrator_may_voice_other_people_but_never_her_or_the_player(self):
        sys_prompt = pb.build_narrator_messages(card(name="Mira"), PlayerCharacter(name="Sam"),
                                                chat(("user", "Hi.")))[0]["content"]
        self.assertIn("game master", sys_prompt)
        self.assertIn("quotation marks", sys_prompt)
        self.assertIn("Never write a word Mira or Sam says", sys_prompt)

    def test_narrator_sees_triggered_lore_with_stage_gating(self):
        lore = [LoreEntry(keys=["Bram"], content="Old Bram, the gruff innkeeper."),
                LoreEntry(keys=["Bram"], content="Bram's secret debt.", extensions={"min_stage": "Close"})]
        c, s = card(name="Mira", lore=lore), chat(("user", "Where's Bram tonight?"))
        early = pb.build_narrator_messages(c, PlayerCharacter(name="Sam"), s)[1]["content"]
        self.assertIn("World notes:\nOld Bram, the gruff innkeeper.", early)
        self.assertNotIn("secret debt", early)
        late = pb.build_narrator_messages(c, PlayerCharacter(name="Sam"), s,
                                          stage_rank=pb.STAGE_ORDER.index("Close"))[1]["content"]
        self.assertIn("secret debt", late)
        steered = pb.build_narrator_messages(c, PlayerCharacter(name="Sam"), chat(("user", "Hi.")), "Bram walks in")
        self.assertIn("Old Bram", steered[1]["content"])                   # the note triggers lore too

    def test_side_characters_on_or_off(self):
        on = pb.build_narrator_messages(card(), BRIAN, chat(("user", "Hi.")))
        self.assertIn("play every other person", on[0]["content"])
        self.assertIn("line they say out loud", on[1]["content"])
        off = pb.build_narrator_messages(card(), BRIAN, chat(("user", "Hi."), allow_side_characters=False),
                                         "a storm rolls in")
        self.assertIn("Only the two of them", off[0]["content"])
        self.assertNotIn("play every other person", off[0]["content"])
        self.assertIn("bring in no one else", off[1]["content"])
        self.assertNotIn("line they say out loud", off[1]["content"])
        self.assertIn("a storm rolls in", off[1]["content"])

    def test_the_narrator_prefers_known_people_only_with_side_characters(self):
        c = card(people=[Person(name="Ron Weasley", relation="close friend"), Person(name="Captain Rusk")])
        ask = pb.build_narrator_messages(c, BRIAN, chat(("user", "Hi.")), shuffle=lambda x: x.reverse())[1]["content"]
        self.assertIn("make it one of the people in Hermione's life (Captain Rusk, Ron Weasley)", ask)
        self.assertIn("- Ron Weasley: close friend", ask)                  # the roster
        off = pb.build_narrator_messages(c, BRIAN, chat(("user", "Hi."), allow_side_characters=False))
        self.assertNotIn("people in Hermione's life (", off[1]["content"])

    def test_secrets_reach_the_narrator_only(self):
        p = PlayerCharacter(name="Brian", secrets=[PlayerSecret(text="SECRET heir")])
        s = chat(("char", "Hi."))
        self.assertIn("SECRET heir", pb.build_narrator_messages(card(), p, s)[1]["content"])
        self.assertNotIn("SECRET", str(pb.build_draft_messages(card(), p, s)))
        self.assertNotIn("SECRET", pb.build_suggest_prompt(card(), p, s))

    def test_write_for_me_follows_how_i_write(self):
        s = chat(("char", "Hi."))
        p = PlayerCharacter(name="Eli", writing_style="Terse. Third person, present tense.")
        msgs = pb.build_draft_messages(card(name="Mira"), p, s)
        self.assertIn("exactly in Eli's own style, even where the scene above is written differently: "
                      "Terse. Third person, present tense", msgs[0]["content"])
        self.assertNotIn("same person, tense and style", msgs[0]["content"])
        self.assertTrue(msgs[1]["content"].endswith("Eli's style, follow it exactly: Terse. Third person, present tense.]"))
        first = pb.build_draft_messages(card(name="Mira"), PlayerCharacter(name="Eli", writing_style="first-person, wry"), s)
        self.assertIn("So Eli is I and me throughout", first[1]["content"])

    def test_no_writing_style_keeps_the_plain_draft_prompt(self):
        msgs = pb.build_draft_messages(card(name="Mira"), PlayerCharacter(name="Eli"), chat(("char", "Hi.")))
        self.assertEqual(msgs[0]["content"], pb.substitute_macros(pb.DRAFT_SYSTEM, "Mira", "Eli"))
        self.assertTrue(msgs[1]["content"].endswith("[Write Eli's next message.]"))

    def test_trim_keeps_a_side_characters_own_paragraph(self):
        t = 'Thunder rolls.\n\n"Rum\'s out," Bram grumbles, setting a mug down in front of Sam.'
        self.assertEqual(pb.trim_narration(t, "Mira", "Sam"), t)

    def test_trim_cuts_where_the_narrator_starts_writing_her_or_the_player(self):
        t = 'Thunder rolls.\n\n"Rum\'s out," Bram grumbles.\n\nMira looks up. "Then whiskey."'
        self.assertEqual(pb.trim_narration(t, "Mira", "Sam"), 'Thunder rolls.\n\n"Rum\'s out," Bram grumbles.')
        self.assertEqual(pb.trim_narration("Thunder rolls.\n\nThe door bangs; *Sam nods at the stranger.*", "Mira", "Sam"),
                         "Thunder rolls.")
        self.assertEqual(pb.trim_narration("Thunder rolls.\n\n*Mira shivers.*", "Mira", "Sam"), "Thunder rolls.")

    def test_trim_caps_the_paragraphs_and_always_keeps_the_first(self):
        self.assertEqual(pb.trim_narration("A.\n\nB.\n\nC.\n\nD.", "Mira", "Sam"), "A.\n\nB.\n\nC.")
        self.assertEqual(pb.trim_narration("Mira looks up.", "Mira", "Sam"), "Mira looks up.")
        self.assertEqual(pb.trim_narration("", "Mira", "Sam"), "")

    def test_strip_dialogue_drops_whole_sentences_with_speech(self):
        text = ('Rain drums on the roof. A dockhand shoulders in. "Tide\'s turned early," he mutters.'
                '\n\n“Harbourmaster’s closing up.” The lamp gutters.')
        self.assertEqual(pb.strip_dialogue(text), "Rain drums on the roof. A dockhand shoulders in.\n\nThe lamp gutters.")
        self.assertEqual(pb.strip_dialogue('"All hands!" someone shouts.'), "")
        self.assertEqual(pb.strip_dialogue("Thunder rolls over the hills."), "Thunder rolls over the hills.")
        self.assertEqual(pb.strip_dialogue('Rain.\n\n"Hi," he says.\n\nThe lamp gutters.'), "Rain.\n\nThe lamp gutters.")

    def test_parse_suggestions(self):
        text = ("1. I open the book.\n- \"I ask Hermione about the spell\"\nHermione: Let's go!\nI open the book\n"
                "Bold: I leave the library\nI give Brian orders\nExtra one")
        self.assertEqual(pb.parse_suggestions(text, "Hermione", "Brian"),
                         ["I open the book", "I ask Hermione about the spell", "I leave the library"])
        self.assertEqual(pb.parse_suggestions("*I follow the sound*\nI whisper, \"Who's there?", "Hermione", "Brian"),
                         ["I follow the sound", 'I whisper, "Who\'s there?"'])
        self.assertEqual(pb.parse_suggestions("Hermione casts a spell\nOk\n" + "I " + "x" * 100, "Hermione", "Brian"), [])

    def test_the_suggest_prompt_asks_for_the_players_moves_only(self):
        p = pb.build_suggest_prompt(card(), BRIAN, chat(("char", "Shall we study?")))
        self.assertIn("Shall we study?", p)
        self.assertIn("never what Hermione or anyone else does", p)


class SceneBase(TurnBase):
    def scene(self, what, status=200, **body):
        r = self.c.post(f"{self.base}/chats/{self.id}/{what}", json=body)
        self.assertEqual(r.status_code, status, r.text)
        from campaign.tests.test_api import events
        return events(r.text) if what != "suggest" and status == 200 else r.json()

    def roles(self):
        return [m.role for m in self.saved().messages]


class Narrate(SceneBase):
    def setUp(self):
        super().setUp()
        self.model.tokens = ["A bell", " rings."]

    def test_narrate_saves_a_narrator_message_and_leaves_her_state_alone(self):
        before = self.saved()
        evs = self.scene("narrate")
        self.assertEqual(evs[-1][0], "done")
        s = self.saved()
        self.assertEqual((s.messages[-1].role, s.messages[-1].content), ("narrator", "A bell rings."))
        self.assertEqual((s.mood, s.relationship), (before.mood, before.relationship))
        self.assertEqual((evs[-1][1]["message_id"], evs[-1][1]["revision"]), (s.messages[-1].id, s.revision))
        self.assertEqual(self.before, [1])
        _, params = self.model.prompts[0]
        self.assertEqual((params["stop"], params["max_tokens"]), (["\nMira:", "\nEli:"], 220))

    def test_the_direction_steers_it_and_a_story_chat_still_gets_a_short_beat(self):
        self.opt(style="story")
        self.scene("narrate", direction="a storm rolls in")
        messages, params = self.model.prompts[0]
        self.assertIn("with this happening, in your own words: a storm rolls in", messages[1]["content"])
        self.assertEqual(params["max_tokens"], 220)                        # a story reply would get 600

    def test_another_take_replaces_only_the_last_narration(self):
        self.scene("narrate")
        self.model.tokens = ["Thunder."]
        self.scene("narrate", replace=True)
        s = self.saved()
        self.assertEqual(self.roles(), ["char", "user", "char", "narrator"])
        self.assertEqual(s.messages[-1].content, "Thunder.")
        self.assertNotIn("A bell rings", self.model.prompts[1][0][1]["content"])   # the old one left the scene

    def test_replace_without_a_trailing_narration_just_adds_one(self):
        self.scene("narrate", replace=True)
        self.assertEqual(self.roles(), ["char", "user", "char", "narrator"])

    def test_labels_are_cleaned_and_an_empty_narration_is_an_error(self):
        self.model.tokens = ["Narrator: ", "Rain falls."]
        self.scene("narrate")
        self.assertEqual(self.saved().messages[-1].content, "Rain falls.")
        self.model.tokens = ["Narrator:", "  "]
        self.assertEqual(self.scene("narrate")[-1][0], "error")
        self.assertEqual(self.roles(), ["char", "user", "char", "narrator"])

    def test_side_characters_off_keeps_no_dialogue_and_only_dialogue_is_an_error(self):
        self.opt(allow_side_characters=False)
        self.model.tokens = ["Wind rattles the shutters. ", '"Close them!" a voice calls.']
        self.scene("narrate")
        self.assertEqual(self.saved().messages[-1].content, "Wind rattles the shutters.")
        self.assertIn("Only the two of them", self.model.prompts[-1][0][0]["content"])
        self.model.tokens = ['"Who goes there?" a guard calls.']
        self.assertEqual(self.scene("narrate")[-1][0], "error")
        self.assertEqual(self.roles(), ["char", "user", "char", "narrator"])

    def test_a_trailing_paragraph_that_writes_her_is_trimmed(self):
        self.model.tokens = ['Thunder rolls.\n\n"Rum\'s out," Bram grumbles.\n\nMira looks up.']
        self.scene("narrate")
        self.assertEqual(self.saved().messages[-1].content, 'Thunder rolls.\n\n"Rum\'s out," Bram grumbles.')

    def test_a_failed_model_and_an_unknown_chat(self):
        self.model.fail = RuntimeError("down")
        self.assertEqual(self.scene("narrate"), [("error", {"error": "down"})])
        self.assertEqual(self.roles(), ["char", "user", "char"])
        self.assertEqual(self.c.post(f"{self.base}/chats/nope/narrate", json={}).status_code, 404)

    def test_she_reacts_to_a_narration_with_continue(self):
        self.scene("narrate")
        self.model.tokens = ["She", " looks", " up."]
        self.turn(continue_turn=True)
        self.assertEqual(self.roles(), ["char", "user", "char", "narrator", "char"])
        self.assertEqual(self.saved().messages[-1].content, "She looks up.")
        self.assertIn("Something just happened in the scene", self.tail())


class NarrateWhileStreaming(SceneBase):
    def run_narrate(self, model, change=None, **req):
        t = self.tenant()

        async def go():
            gen = service.narrate(t, model, self.id, SceneRequest(**req))
            task = asyncio.create_task(self._collect(gen))
            if change:
                await model.gate.started.wait()
                change(t)
                model.gate.release.set()
            return await task
        return asyncio.run(go())

    @staticmethod
    async def _collect(gen):
        return [x async for x in gen]

    def test_an_edit_during_narration_is_not_rolled_back(self):
        def change(t):
            service.edit_message(t, self.id, t.chats.load(self.id).messages[1].id, "changed")
        self.run_narrate(HeldModel(Gate(), tokens=("A bell rings.",)), change)
        s = self.saved()
        self.assertEqual((s.messages[1].content, s.messages[-1].role), ("changed", "narrator"))

    def test_a_replace_after_a_change_keeps_the_new_last_message(self):
        """The narration being replaced is gone already: only it may be popped."""
        store = self.tenant().chats
        c = store.load(self.id)
        c.messages.append(ChatMessage(role="narrator", content="Old beat."))
        store.save(c, c.revision)

        def change(t):
            def fn(x):
                x.messages.append(ChatMessage(role="user", content="typed meanwhile"))
            service.change(t, self.id, fn)
        self.run_narrate(HeldModel(Gate(), tokens=("New beat.",)), change, replace=True)
        self.assertEqual([m.content for m in self.saved().messages][-3:], ["Old beat.", "typed meanwhile", "New beat."])

    def test_side_characters_turned_off_mid_stream_counts(self):
        def change(t):
            service.set_options(t, self.id, service.ChatOptionsPatch(allow_side_characters=False))
        self.run_narrate(HeldModel(Gate(), tokens=('Rain. "Who\'s there?" a voice calls.',)), change)
        self.assertEqual(self.saved().messages[-1].content, "Rain.")

    def test_a_chat_deleted_mid_stream_stays_deleted(self):
        out = self.run_narrate(HeldModel(Gate(), tokens=("Rain.",)), lambda t: service.delete(t, self.id))
        self.assertEqual(out[-1], {"error": "that chat no longer exists"})
        self.assertIsNone(self.tenant().chats.load(self.id))

    def test_stopping_the_narrator_saves_nothing(self):
        t = self.tenant()

        async def go():
            body = api.turn_stream(service.narrate(t, HeldModel(delay=0.3), self.id, SceneRequest()), keepalive=0.02)
            async for chunk in body:
                if chunk.startswith(": keep-alive"):
                    break
            await body.aclose()
            await asyncio.sleep(0.4)
        asyncio.run(go())
        self.assertEqual(self.roles(), ["char", "user", "char"])


class Draft(SceneBase):
    def test_draft_returns_the_players_reply_and_saves_nothing(self):
        self.model.tokens = ["Eli", ": Sure,", " let's", " start."]
        before = self.saved().model_dump()
        evs = self.scene("draft", direction="agree")
        self.assertEqual(evs[-1], ("done", {"text": "Sure, let's start."}))
        self.assertEqual(self.saved().model_dump(), before)
        messages, params = self.model.prompts[0]
        self.assertIn("Eli wants to: agree", messages[1]["content"])
        self.assertEqual((params["stop"], params["max_tokens"]), (["\nMira:", "\nNarrator:", "\n\n"], 200))
        self.assertEqual(self.before, [1])

    def test_a_failed_draft_is_an_error(self):
        self.model.fail = RuntimeError("down")
        self.assertEqual(self.scene("draft"), [("error", {"error": "down"})])


class Suggest(SceneBase):
    def test_suggestions_off_make_no_model_call(self):
        self.assertEqual(self.scene("suggest"), {"actions": []})
        self.assertEqual(self.model.guard_prompts, [])

    def test_suggestions_after_her_reply(self):
        self.opt(suggest_actions=True)
        self.model.guard_answer = "1. I open the book.\n- \"I ask Mira about the spell\"\nI give Eli orders\nI leave"
        self.assertEqual(self.scene("suggest"), {"actions": ["I open the book", "I ask Mira about the spell", "I leave"]})
        self.assertIn("m2", self.model.guard_prompts[-1])

    def test_no_suggestions_when_it_is_her_turn(self):
        self.opt(suggest_actions=True)
        self.seed("Yes.")
        self.assertEqual(self.scene("suggest"), {"actions": []})
        self.assertEqual(self.model.guard_prompts, [])

    def test_suggestions_after_a_narration_and_a_failed_call(self):
        self.opt(suggest_actions=True)
        store = self.tenant().chats
        c = store.load(self.id)
        c.messages += [ChatMessage(role="narrator", content="A bell rings."), ChatMessage(role="system", content="note")]
        store.save(c, c.revision)
        self.model.guard_answer = "*I follow the sound*\nI whisper, \"Who's there?"
        self.assertEqual(self.scene("suggest")["actions"], ["I follow the sound", 'I whisper, "Who\'s there?"'])

        async def broken(prompt, params):
            raise RuntimeError("down")
        self.model.generate_answer = broken
        self.assertEqual(self.scene("suggest"), {"actions": []})


if __name__ == "__main__":
    unittest.main()
