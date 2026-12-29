"""S-3 of WHIMSY_CHAT_PLAN.md: the chat prompt is built as companion builds it. Ported from companion's
tests/test_context_budget.py (the prompt's fit), test_repetition_guards.py (DRY and the retake note), the
prompt parts of test_batch1.py–test_batch3.py and test_people.py. Pure functions: no store."""
from __future__ import annotations

import unittest

from muninn import context

from campaign.models import LoreEntry, Person, PlayerCharacter, PlayerControl, Scenario, Template
from chat import prompt as pb
from chat.tests import told
from chat.models import Chat, ChatMessage, ChatOptions, GenerationConfig


def tpl(name="Mira", length="", start="chat", card=None, **kw) -> Template:
    c = dict(card or {})
    if length or start != "chat":
        c.setdefault("extensions", {})["whimsy"] = {"writing": {"reply_length": length, "start_style": start}}
    return Template(name=name, extra={"card": c} if c else {}, **kw)


def view(t=None, scenario=None) -> pb.Card:
    return pb.card_view(t or tpl(), scenario)


def chat(*lines, style="chat", **kw) -> Chat:
    """Messages from (role, text) pairs, or plain strings alternating char, user."""
    msgs = [ChatMessage(role=x[0], content=x[1]) if isinstance(x, tuple)
            else ChatMessage(role="user" if i % 2 else "char", content=x) for i, x in enumerate(lines)]
    return Chat(messages=msgs, options=ChatOptions(style=style, **kw))


ELI = PlayerCharacter(name="Eli")


def build(c=None, p=ELI, s=None, **kw):
    return pb.build_messages(c or view(), p, s or chat("Hello.", "Hi."), **kw)


def tokens(msgs) -> int:
    return sum(context.message_tokens(m) for m in msgs)


class Layers(unittest.TestCase):
    def test_the_twelve_layers_come_in_order_the_per_turn_ones_last(self):
        t = tpl(description="DESC", personality="PERS", example_dialogue="EX",
                card={"scenario": "PREMISE"},
                people=[Person(name="Ron Weasley", relation="friend")],
                lore=[LoreEntry(keys=["hi"], content="BEFORE"),
                      LoreEntry(keys=["hi"], content="AFTER", position="after_char")])
        s = chat("Hello.", "hi")
        s.memory.pinned, s.memory.summary = ["PIN"], "SUMMARY"
        p = PlayerCharacter(name="Eli", title="Pilot", control=PlayerControl(actions=True))
        system = told(build(view(t), p, s, relationship_note="REL", longterm_note="LONG"))
        marks = ["You are Mira", "About Eli: Pilot", "Eli's player allows this", "DESC",
                 "Mira's personality: PERS", "Opening premise", "People in Mira's life",
                 "Example dialogue:\nEX", "Important facts:\n- PIN", "Story so far",
                 pb.PER_TURN_HEAD, "REL", "BEFORE", "AFTER", "LONG"]
        at = [system.index(m) for m in marks]
        self.assertEqual(at, sorted(at))
        self.assertEqual(len(pb.LAYERS), 12)

    def test_a_cards_own_system_prompt_replaces_the_default_and_story_style_has_its_own(self):
        own = view(tpl(card={"system_prompt": "Be {{char}} for {{user}}."}))
        self.assertTrue(told(build(own)).startswith("Be Mira for Eli."))
        self.assertTrue(told(build(s=chat("Hello.", "Hi.", style="story"))).startswith(
            "You are the author of an immersive"))

    def test_a_card_imported_before_d28_reads_with_the_defaults(self):
        c = pb.card_view(Template(name="Old"))
        self.assertEqual((c.system_prompt, c.writing, c.scenario), ("", {"reply_length": "", "start_style": "chat"}, ""))
        self.assertEqual(pb.kobold_params(chat("a", "b"), c)["max_tokens"], 220)
        self.assertTrue(told(build(c)).startswith("You are Old in an immersive"))

    def test_history_skips_system_notes_labels_narration_and_shows_the_chosen_take(self):
        s = chat(("char", "Hello."), ("system", "NOTE ONLY YOU SEE"), ("narrator", "Rain starts."), ("user", "Hi."))
        s.messages[0].swipes, s.messages[0].swipe_index = ["Hello.", "Take two."], 1
        msgs = build(s=s)
        self.assertNotIn("NOTE ONLY YOU SEE", str(msgs))
        self.assertEqual(msgs[1:4], [{"role": "assistant", "content": "Take two."},
                                     {"role": "system", "content": "[Narrator] Rain starts."},
                                     {"role": "user", "content": "Hi."}])

    def test_the_summary_covers_older_turns(self):
        s = chat("Old one.", "Old two.", "New one.", "New two.")
        s.memory.last_summarized_index = 2
        text = str(build(s=s))
        self.assertNotIn("Old one", text)
        self.assertIn("New one", text)

    def test_post_history_instructions_sit_before_the_single_trailing_note(self):
        msgs = build(view(tpl(card={"post_history_instructions": "UJB for {{user}}"})), boundary_note="BOUNDARY")
        self.assertEqual(msgs[-2], {"role": "system", "content": "UJB for Eli"})
        self.assertIn("BOUNDARY", msgs[-1]["content"])
        self.assertTrue(msgs[-1]["content"].endswith("Write Mira's next reply only: about 120 words."))


class PromptOrder(unittest.TestCase):
    """D-31: what changes every turn comes after the history, so KoboldCPP can reuse all before it."""

    def test_two_turns_share_everything_up_to_the_newest_message(self):
        lore = [LoreEntry(keys=["dock"], content="LORE")]
        one = build(view(tpl(lore=lore)), s=chat("Hello.", "Hi.", "Tea?", "To the dock."), relationship_note="REL 1",
                    longterm_note="LONG 1")
        two = build(view(tpl(lore=lore)), s=chat("Hello.", "Hi.", "Tea?", "To the dock.", "Gladly.", "Let us go."),
                    relationship_note="REL 2", longterm_note="LONG 2")
        self.assertEqual(one[:4], two[:4])                        # the system message, Hello, Hi, Tea?
        self.assertEqual([m["role"] for m in one[4:]], ["system", "user", "system"])
        for x in ("REL 1", "LORE", "LONG 1"):
            self.assertIn(x, one[4]["content"])
            self.assertNotIn(x, one[0]["content"])
        self.assertEqual(one[5]["content"], "To the dock.")

    def test_with_no_message_to_answer_the_background_follows_the_history(self):
        msgs = build(s=chat("Hello.", "Hi.", "Tea?"), relationship_note="REL")
        self.assertEqual([m["role"] for m in msgs], ["system", "assistant", "user", "assistant", "system", "system"])
        self.assertIn("REL", msgs[4]["content"])

    def test_with_nothing_per_turn_there_is_no_message_for_it(self):
        self.assertNotIn(pb.PER_TURN_HEAD, str(build()))


class ChatLength(unittest.TestCase):
    """D-31: a chat's own reply length, over its card's."""

    def test_the_chats_length_wins_over_the_cards_and_empty_keeps_it(self):
        c = view(tpl(length="passage"))
        for picked, tokens_, words in (("short", 110, "about 60 words"), ("", 600, "about 400 words")):
            s = chat("Hello.", "Hi.", reply_length=picked)
            self.assertEqual(pb.kobold_params(s, c)["max_tokens"], tokens_)
            self.assertIn(words, build(c, s=s)[-1]["content"])

    def test_with_no_length_set_a_chat_reply_is_asked_for_120_words_and_a_passage_isnt(self):
        self.assertTrue(build()[-1]["content"].endswith("Write Mira's next reply only: about 120 words."))
        self.assertIn("[Length] Keep Mira's reply to about 120 words.", build()[-1]["content"])
        self.assertEqual(pb.kobold_params(chat("Hello.", "Hi."), view())["max_tokens"], 220)
        self.assertNotIn("120 words", build(s=chat("Hello.", "Hi.", style="story"))[-1]["content"])

    def test_it_never_caps_a_narration_or_a_draft(self):
        self.assertEqual(pb.scene_params(chat("Hello.", reply_length="short"), 200, [])["max_tokens"], 200)


class OpeningNote(unittest.TestCase):
    """D-31: with names out of the penalties' reach, the prompt keeps replies from all opening on one."""

    def note(self, *replies, char="Mira Vane"):
        return pb.opening_note(list(replies), char)

    def test_a_name_in_either_of_the_last_two_replies_asks_for_another_opening(self):
        for r in ('*Mira\'s eyes narrow.* "No."', "Mira nods.", "**Vane turns.**"):
            self.assertIn("began with Mira Vane's name", self.note(r))
            self.assertIn("began with Mira Vane's name", self.note(r, '"Go on."'))
            self.assertEqual(self.note(r, '"Go on."', "The door creaks."), "")

    def test_the_same_word_twice_does_too_and_speech_never_does(self):
        self.assertIn('the word "She"', self.note("*She nods.*", "She turns."))
        self.assertEqual(self.note("She nods."), "")
        self.assertEqual(self.note("She nods.", "He turns."), "")
        self.assertEqual(self.note('"Mira," he says.', '"Mira!"'), "")
        self.assertEqual(self.note(), "")

    def test_the_article_of_a_title_is_not_a_name(self):
        self.assertEqual(self.note("The door creaks.", char="The Captain"), "")
        self.assertIn("name", self.note("Captain or not, she waits.", char="The Captain"))

    def test_it_sits_before_the_closing_line_and_reads_the_take_on_screen(self):
        s = chat("Mira nods.", "Hi.")
        tail = build(s=s)[-1]["content"]
        self.assertLess(tail.index("[Opening]"), tail.index("[Now]"))
        s.messages[0].swipes, s.messages[0].swipe_index = ["Mira nods.", '"Well?"'], 1
        self.assertNotIn("[Opening]", build(s=s)[-1]["content"])


class TrailingNote(unittest.TestCase):
    def test_its_order_is_retake_length_direction_boundary_focus(self):
        c = view(tpl(length="paragraph"))
        tail = build(c, boundary_note="BOUNDARY", direction="Make it rain.", retake_of=["Old take."])[-1]["content"]
        marks = ["another take", "[Length]", "[Direction from Eli", "BOUNDARY", "[Now] Reply to Eli's latest"]
        at = [tail.index(m) for m in marks]
        self.assertEqual(at, sorted(at))
        self.assertIn("Mira's rewritten reply", tail)

    def test_story_note_takes_the_length_and_the_side_characters_option(self):
        c = view(tpl(length="paragraph"))
        tail = build(c, s=chat("Hello.", "Hi.", style="story"))[-1]["content"]
        self.assertIn("like a novel: about 120 words of prose", tail)
        self.assertNotIn("[Length]", tail)
        self.assertTrue(tail.endswith("Write the next passage only: about 120 words."))
        alone = build(s=chat("Hello.", "Hi.", style="story", allow_side_characters=False))[-1]["content"]
        self.assertIn("Only Mira and Eli are in this scene", alone)

    def test_the_direction_is_capped(self):
        note = pb.direction_note("word " * 200, "Mira", "Eli")
        self.assertIn(" …\n", note)
        self.assertLess(len(note.split("For Mira's next reply: ")[1].split("\n")[0]), pb.DIRECTION_CHARS + 3)
        self.assertEqual(pb.direction_note("  ", "Mira", "Eli"), "")

    def test_the_focus_quote_is_trimmed(self):
        note = pb.focus_note("x " * 300, "Mira", "Eli")
        self.assertIn(" …\"", note)

    def test_after_a_narration_she_reacts_and_after_her_own_line_she_goes_on(self):
        narr = build(s=chat(("char", "Hello."), ("user", "Hi."), ("narrator", "The door bangs open.")))[-1]["content"]
        self.assertIn('Something just happened in the scene (narration, not Eli\'s words): "The door bangs open."', narr)
        cont = build(s=chat(("char", "Hello."), ("user", "Hi."), ("char", "Well?")))[-1]["content"]
        self.assertIn("Eli has not spoken yet — Mira carries the scene on. Take it further", cont)
        sized = build(view(tpl(length="short")), s=chat(("char", "Hello."), ("user", "Hi."), ("char", "Well?")))
        self.assertIn("Take it further", sized[-1]["content"])


class Repetition(unittest.TestCase):
    """companion tests/test_repetition_guards.py."""

    def test_dry_is_on_by_default_and_reaches_the_backend(self):
        params = pb.kobold_params(Chat(), names=["Eli Vane"])
        self.assertEqual((params["dry_multiplier"], params["dry_allowed_length"], params["rep_pen"],
                          params["dry_penalty_last_n"], params["stop"]), (0.8, 3, 1.0, 2048, None))
        self.assertEqual(params["dry_sequence_breakers"][-2:], ["Eli", "Vane"])
        # A chat saved with companion's penalties plays with the campaign's (D-31).
        old = pb.kobold_params(Chat.model_validate({"generation": {"max_tokens": 220, "rep_pen": 1.1,
                                                                   "dry_allowed_length": 2, "dry_penalty_last_n": 0}}))
        self.assertEqual((old["dry_multiplier"], old["rep_pen"], old["dry_allowed_length"], old["dry_penalty_last_n"]),
                         (0.8, 1.0, 3, 2048))
        off = Chat(generation=GenerationConfig(dry_multiplier=0.0))
        self.assertEqual(pb.kobold_params(off)["dry_multiplier"], 0.0)

    def test_dry_reaches_past_what_follows_the_newest_reply(self):
        msgs = build(s=chat("Hello.", "Hi.", "Tea?", "Yes."), longterm_note="LONG " * 400)
        after = [m for m in msgs[msgs.index({"role": "assistant", "content": "Tea?"}) + 1:]]
        self.assertGreater(tokens(after), 300)
        self.assertEqual(pb.kobold_params(Chat(), messages=msgs)["dry_penalty_last_n"], 2048 + tokens(after))

    def test_another_take_quotes_the_take_it_replaces_and_focus_stays_last(self):
        s = chat("Hello.", "Tea?")
        first = build(s=s)[-1]["content"]
        retake = build(s=s, retake_of=["*Mira laughs and pours the tea.* \"Sit, sit.\""])[-1]["content"]
        self.assertNotIn("another take", first)
        self.assertIn("another take", retake)
        self.assertIn("Mira laughs and pours the tea.", retake)
        self.assertTrue(retake.endswith(pb.focus_note("Tea?", "Mira", "Eli", sized=pb.CHAT_WORDS)))

    def test_retake_note_quotes_at_most_two_trimmed_takes(self):
        note = pb.retake_note(["a " * 400, "second", "third"], "Iris", "Eli")
        self.assertIn('"second"', note)
        self.assertIn('"third"', note)
        self.assertNotIn("a a a", note)
        self.assertEqual(pb.retake_note(["", "  "], "Iris", "Eli"), "")
        long_one = pb.retake_note(["b " * 400], "Iris", "Eli")
        self.assertIn("this one: ", long_one)
        self.assertIn(" …\"", long_one)


class Lengths(unittest.TestCase):
    """companion tests/test_batch1.py, #8."""

    def test_card_writing_is_cleaned(self):
        self.assertEqual(pb.card_writing(Template(name="A")), {"reply_length": "", "start_style": "chat"})
        bad = tpl(card={"extensions": {"pantheon": {"writing": {"reply_length": "novel", "start_style": "poem"}}}})
        self.assertEqual(pb.card_writing(bad), {"reply_length": "", "start_style": "chat"})
        self.assertEqual(pb.card_writing(tpl(length="two", start="story")), {"reply_length": "two", "start_style": "story"})

    def test_a_card_from_before_the_key_moved_keeps_its_writing(self):
        old = {"writing": {"reply_length": "short", "start_style": "story"}}
        self.assertEqual(pb.card_writing(tpl(card={"extensions": {"pantheon": old}})),
                         {"reply_length": "short", "start_style": "story"})
        both = {"pantheon": old, "whimsy": {"writing": {"reply_length": "two"}, "speech_style": "Terse."}}
        self.assertEqual(pb.card_writing(tpl(card={"extensions": both}))["reply_length"], "two")      # the new key wins

    def test_reply_budget_follows_the_card(self):
        for length, budget in (("", 220), ("short", 110), ("paragraph", 200), ("two", 340), ("passage", 600)):
            with self.subTest(length=length):
                self.assertEqual(pb.kobold_params(chat("Hello.", "Hi."), view(tpl(length=length)))["max_tokens"], budget)

    def test_story_raises_the_budget_and_a_higher_setting_wins(self):
        self.assertEqual(pb.reply_max_tokens(chat(style="story"), view()), 600)
        big = Chat(options=ChatOptions(style="story"), generation=GenerationConfig(max_tokens=900))
        self.assertEqual(pb.reply_max_tokens(big, view()), 900)

    def test_a_length_in_chat_style(self):
        tail = build(view(tpl(length="paragraph")))[-1]["content"]
        self.assertIn("[Length] Keep Mira's reply to about 120 words.", tail)
        self.assertTrue(tail.endswith("Write Mira's next reply only: about 120 words."))


class Player(unittest.TestCase):
    """companion tests/test_batch1.py #10 and test_batch3.py #15: the player character in her prompt."""

    def test_pronouns_and_appearance_reach_her_prompt_once(self):
        p = PlayerCharacter(name="Eli", pronouns="they/them", title="Pilot", appearance="tall, rain-soaked greatcoat.")
        system = told(build(p=p))
        self.assertEqual(system.count("About Eli (pronouns: they/them): Pilot. Appearance: tall, rain-soaked greatcoat"), 1)

    def test_secrets_never_reach_her_prompt(self):
        from campaign.models import PlayerSecret
        p = PlayerCharacter(name="Eli", secrets=[PlayerSecret(text="SECRET heir")])
        self.assertNotIn("SECRET", str(build(p=p)))

    def test_macros_use_the_names(self):
        t = tpl(description="{{char}} owes {{USER}} money.")
        self.assertIn("Mira owes Eli money.", told(build(view(t))))


class People(unittest.TestCase):
    """companion tests/test_people.py: the prompt parts."""
    PEOPLE = [{"name": "Ron Weasley", "relation": "close friend", "about": "Hopeless with paperwork."},
              {"name": "Captain Rusk", "relation": "rival", "about": ""}]

    def card(self, scenario=None):
        return view(tpl(name="Hermione", people=self.PEOPLE), scenario)

    def test_people_are_cleaned_and_capped(self):
        self.assertEqual(self.card().people, self.PEOPLE)
        self.assertEqual(pb.clean_people([{"name": ""}, "junk", {"name": " A  b "}]),
                         [{"name": "A b", "relation": "", "about": ""}])
        self.assertEqual(len(pb.clean_people([{"name": f"P{i}"} for i in range(30)])), pb.PEOPLE_MAX)

    def test_the_roster_is_in_her_prompt(self):
        roster = ("People in Hermione's life (they can appear in the story; play them as described):\n"
                  "- Ron Weasley: close friend\n- Captain Rusk: rival")
        self.assertIn(roster, told(build(self.card())))
        self.assertNotIn("People in", told(build()))

    def test_the_roster_has_a_budget(self):
        big = view(tpl(name="A", people=[{"name": f"Person {i:02d}x", "relation": "r" * 90} for i in range(20)]))
        self.assertLessEqual(len(pb.people_roster(big, "A", "U")), pb.PEOPLE_ROSTER_CHARS)

    def test_details_come_in_when_mentioned(self):
        mentioned = told(build(self.card(), s=chat("Hello.", "How is Ron these days?")))
        self.assertIn("Ron Weasley (close friend): Hopeless with paperwork.", mentioned)
        quiet = told(build(self.card(), s=chat("Hello.", "Nice weather.")))
        self.assertNotIn("Hopeless with paperwork", quiet)
        rusk = told(build(self.card(), s=chat("Hello.", "Is Rusk here?")))
        self.assertNotIn("Captain Rusk (rival):", rusk)          # nothing written about him: no entry

    def test_lore_keys_for_people(self):
        self.assertEqual(pb.lore_keys("Minerva McGonagall"), ["Minerva McGonagall", "Minerva", "McGonagall"])
        self.assertEqual(pb.lore_keys("Captain Rusk"), ["Captain Rusk", "Rusk"])
        self.assertEqual(pb.lore_keys("the Salt Gate", person=False), ["Salt Gate"])
        self.assertEqual(pb.lore_keys("Rumour 3"), [])

    def test_scenario_people_join_the_cards_and_win_on_a_name(self):
        sc = Scenario(name="Heist", people=[
            {"name": "Mags", "relation": "tavern keeper", "about": "Pours strong rum, hears everything."},
            {"name": "Ron Weasley", "relation": "her partner on this job", "about": "Nervous about the plan."}])
        text = told(build(self.card(sc), s=chat("Hello.", "Is Mags around? And Ron?")))
        roster = text.split("People in Hermione's life")[1].split("\n\n")[0]
        self.assertIn("- Mags: tavern keeper", roster)
        self.assertIn("- Ron Weasley: her partner on this job", roster)
        self.assertIn("- Captain Rusk: rival", roster)
        self.assertNotIn("close friend", roster)
        self.assertIn("Mags (tavern keeper): Pours strong rum", text)
        self.assertNotIn("Hopeless with paperwork", text)

    def test_a_card_alone_holds_twenty_and_with_a_scenario_forty(self):
        many = [{"name": f"P{i}"} for i in range(30)]
        joined = pb.join_people(many, [{"name": f"S{i}"} for i in range(30)])
        self.assertEqual((len(pb.join_people(many, [])), len(joined), joined[0]["name"]), (20, 40, "S0"))

    def test_the_template_is_never_changed(self):
        t = tpl(name="Hermione", people=self.PEOPLE)
        pb.card_view(t, Scenario(name="X", people=[{"name": "Mags", "about": "x"}],
                                 lore=[LoreEntry(keys=["k"], content="SCEN")]))
        self.assertEqual((len(t.people), t.lore), (2, []))


class Lore(unittest.TestCase):
    """companion tests/test_batch3.py #16, and stage gates."""
    CARD = [LoreEntry(keys=["brother"], content="CARD: Tomas is Mira's brother.")]
    SCEN = [LoreEntry(keys=["dock"], content="SCEN: The dock is watched at night."),
            LoreEntry(constant=True, content="SCEN-ALWAYS: It is 1890s Lisbon.")]

    def test_scenario_lore_is_scanned_beside_the_cards(self):
        c = view(tpl(lore=self.CARD), Scenario(name="Heist", lore=self.SCEN))
        before, _ = pb.select_lorebook(c.lore, "my brother is at the dock")
        self.assertEqual(before, ["CARD: Tomas is Mira's brother.", "SCEN: The dock is watched at night.",
                                  "SCEN-ALWAYS: It is 1890s Lisbon."])
        plain = view(tpl(lore=self.CARD))
        self.assertNotIn("SCEN", told(build(plain, s=chat("Hi.", "Meet me at the dock, brother."))))

    def test_lore_case_is_per_entry(self):
        entries = [LoreEntry(keys=["Tomas"], case_sensitive=True, content="A"), LoreEntry(keys=["Dock"], content="B")]
        self.assertEqual(pb.select_lorebook(entries, "Tomas went to the dock")[0], ["A", "B"])
        self.assertEqual(pb.select_lorebook(entries, "tomas went")[0], [])

    def test_selective_disabled_order_and_position(self):
        entries = [LoreEntry(keys=["ship"], selective=True, secondary_keys=["storm"], content="SEL"),
                   LoreEntry(keys=["ship"], enabled=False, content="OFF"),
                   LoreEntry(keys=["ship"], insertion_order=5, content="FIRST"),
                   LoreEntry(keys=["ship"], position="after_char", content="AFTER")]
        self.assertEqual(pb.select_lorebook(entries, "the ship"), (["FIRST"], ["AFTER"]))
        self.assertEqual(pb.select_lorebook(entries, "the ship in a storm")[0], ["FIRST", "SEL"])

    def test_min_stage_waits_for_the_relationship(self):
        gated = [LoreEntry(constant=True, content="CLOSE ONLY", extensions={"min_stage": "Close"})]
        self.assertEqual(pb.select_lorebook(gated, "", stage_rank=2)[0], [])
        self.assertEqual(pb.select_lorebook(gated, "", stage_rank=3)[0], ["CLOSE ONLY"])
        self.assertNotIn("CLOSE ONLY", told(build(view(tpl(lore=gated)), stage_rank=0)))

    def test_only_the_last_four_messages_are_scanned(self):
        c = view(tpl(lore=self.CARD))
        s = chat("my brother", "a", "b", "c", "d")
        self.assertNotIn("CARD:", told(build(c, s=s)))
        s.messages.append(ChatMessage(role="char", content="brother?"))
        self.assertIn("CARD:", told(build(c, s=s)))


class Window(unittest.TestCase):
    """companion tests/test_context_budget.py: the prompt fits the window."""

    def long_chat(self, turns, size):
        return chat(*[f"turn {i} " + "x" * size for i in range(turns)])

    def test_without_a_window_nothing_is_dropped(self):
        msgs = build(s=self.long_chat(40, 2000))
        self.assertEqual(sum(1 for m in msgs if m["role"] in ("user", "assistant")), 40)

    def test_overflow_drops_oldest_turns_and_keeps_system_and_tail(self):
        s = self.long_chat(41, 2000)
        trimmed: list = []
        msgs = build(s=s, boundary_note="BOUNDARY", context_tokens=8192, trimmed=trimmed)
        self.assertGreater(trimmed[0], 0)
        self.assertIn("Mira", told(msgs))
        self.assertIn("BOUNDARY", msgs[-1]["content"])
        turns = [m for m in msgs if m["role"] in ("user", "assistant")]
        self.assertTrue(turns[-1]["content"].startswith("turn 40 "))
        self.assertFalse(any(m["content"].startswith("turn 0 ") for m in turns))
        self.assertLessEqual(tokens(msgs) + context.reply_reserve(s.generation.max_tokens), 8192)

    def test_a_bigger_window_keeps_more(self):
        s = self.long_chat(41, 2000)
        small, big = [], []
        build(s=s, context_tokens=8192, trimmed=small)
        build(s=s, context_tokens=16384, trimmed=big)
        self.assertLess(big[0], small[0])

    def test_the_message_being_answered_is_never_dropped(self):
        msgs = build(s=chat(("user", "x" * 60000)), context_tokens=4096)
        self.assertTrue(any(m["role"] == "user" for m in msgs))

    # --- companion #81: a system block bigger than the window loses its least needed parts ---
    def big_card(self, lore=6, lore_chars=3000, example_chars=6000, desc_chars=2000):
        entries = [LoreEntry(keys=["x"], content=f"LORE{i} " + "l" * lore_chars, constant=True, insertion_order=i)
                   for i in range(lore)]
        return view(tpl(description="DESC " + "d" * desc_chars, lore=entries,
                        example_dialogue=("EXAMPLE " + "e" * example_chars) if example_chars else ""))

    def rich(self, pinned=(), summary=""):
        s = chat(("char", "hello"), ("user", "LATEST hi"))
        s.memory.pinned, s.memory.summary = list(pinned), summary
        return s

    def fits(self, msgs, s, c, window):
        return tokens(msgs) + context.reply_reserve(pb.reply_max_tokens(s, c)) <= window

    def test_a_system_block_that_fits_is_untouched(self):
        c, s = self.big_card(), self.rich()
        cut: list = []
        big = build(c, s=s, context_tokens=32768, cut=cut)
        self.assertEqual(cut, [])
        self.assertEqual(big, build(c, s=s))

    def test_examples_go_first_then_lore_lowest_order_first(self):
        c, s = self.big_card(), self.rich()
        cut: list = []
        msgs = build(c, s=s, relationship_note="REL", boundary_note="BOUNDARY", context_tokens=4096, cut=cut)
        system = told(msgs)
        self.assertEqual(cut[0], "example dialogue")
        self.assertNotIn("EXAMPLE", system)
        self.assertRegex(cut[1], r"lore entr(y|ies)$")
        kept = [i for i in range(6) if f"LORE{i} " in system]
        self.assertTrue(kept)
        self.assertEqual(kept, list(range(6 - len(kept), 6)))
        for never in ("REL", "DESC", "Eli"):
            self.assertIn(never, system)
        self.assertEqual(msgs[-2]["content"], "LATEST hi")
        self.assertIn("BOUNDARY", msgs[-1]["content"])
        self.assertTrue(self.fits(msgs, s, c, 4096))

    def test_memory_goes_before_the_character_and_the_rules_always_stay(self):
        c = self.big_card(lore=2, example_chars=100, desc_chars=16000)
        s = self.rich(pinned=["PIN-OLD " + "p" * 1500, "PIN-NEW " + "p" * 1500], summary="SUMMARY " + "s" * 3000)
        cut: list = []
        msgs = build(c, s=s, relationship_note="REL", longterm_note="LONGTERM " + "t" * 3000,
                     context_tokens=4096, cut=cut)
        system = told(msgs)
        self.assertEqual(cut[:5], ["example dialogue", "2 lore entries", "the story so far",
                                   "the long-term memory block", "2 pinned facts"])
        self.assertEqual(cut[5], "the end of the character definition")
        self.assertTrue(system.startswith("You are Mira in an immersive"))
        self.assertIn("REL", system)
        self.assertIn("DESC", system)
        self.assertTrue(self.fits(msgs, s, c, 4096))

    def test_the_newer_pinned_fact_outlasts_the_older(self):
        c = self.big_card(lore=0, example_chars=0, desc_chars=10)
        s = self.rich(pinned=["PIN-OLD " + "p" * 9000, "PIN-NEW " + "p" * 9000])
        cut: list = []
        msgs = build(c, s=s, context_tokens=4096, cut=cut)
        self.assertEqual(cut, ["1 pinned fact"])
        self.assertIn("PIN-NEW", told(msgs))
        self.assertNotIn("PIN-OLD", told(msgs))

    def test_the_roster_goes_after_lore_and_before_the_summary(self):
        c = view(tpl(people=[{"name": f"Person {i}", "relation": "r" * 80} for i in range(10)],
                     description="D"))
        s = self.rich(summary="SUMMARY " + "s" * 2000)
        cut: list = []
        build(c, s=s, context_tokens=900, cut=cut)
        self.assertEqual(cut[:2], ["the people list", "the story so far"])


if __name__ == "__main__":
    unittest.main()
