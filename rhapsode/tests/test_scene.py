"""Scene presence (services/scene.py): who is in the scene for the prompt.

The first version substring-matched names over the last 3 messages and fell back to
the first NPC: "Al" was in "also", "Gareth" didn't find "Sir Gareth", an NPC who had
left still counted, and a player alone in the hills got the first NPC's relationship
text anyway.
"""
import unittest

from models.schema import Character, Message, Relationship, Scenario, StoryMode, StorySession
from muninn import names
from services import prompt_builder, scene

EXITS = [  # (sentence, NPC, says they left)
    ("Pell leaves to scout the road ahead.", "Pell", True),
    ("Varkas left.", "Varkas", True),
    ("Varkas left at dawn.", "Varkas", True),
    ("Pell has already left.", "Pell", True),
    ("Hesk is long gone, back to the city.", "Hesk", True),
    ("Ivo slips away into the crowd.", "Ivo", True),
    ("Tamsin heads out to scout.", "Tamsin", True),
    ("Oyo takes her leave.", "Oyo", True),
    ("Rook shrugs, stands and walks out into the rain.", "Rook", True),
    ("Mira points left, toward the ridge.", "Mira", False),
    ("Rook turns left at the well.", "Rook", False),
    ("Hesk waves with his left hand.", "Hesk", False),
    ("Mira gathers fallen leaves.", "Mira", False),
    ("Mira walks beside you.", "Mira", False),
]


def _sess(npcs, history, mode=StoryMode.ADVENTURE):
    chars = [Character(name=n) for n in npcs] + [Character(name="Wren", is_player=True)]
    s = StorySession(mode=mode, scenario=Scenario(characters=chars))
    s.messages = [Message(role="narrator" if i % 2 == 0 else "player", content=t)
                  for i, t in enumerate(history)]
    return s, {c.name: c.id for c in chars}


def _here(s, ids, extra=""):
    by_id = {v: k for k, v in ids.items()}
    return {by_id[i] for i in scene.present(s, s.scenario, extra)}


class ExitTest(unittest.TestCase):
    def test_exit_sentences(self):
        for sentence, npc, want in EXITS:
            self.assertEqual(scene._exit_sentence(sentence, names.pattern(npc)), want, sentence)


class PresenceTest(unittest.TestCase):
    def test_whole_names_titles_and_parts(self):
        s, ids = _sess(["Brenna", "Al", "Captain Imra", "Sir Gareth"], ["The deck heaves.", "I hold on."])
        self.assertEqual(_here(s, ids, "Brenna also calls out; the captain nods to Gareth."),
                         {"Brenna", "Captain Imra", "Sir Gareth"})

    def test_pronoun_stretch_inside_the_window(self):
        s, ids = _sess(["Brenna", "Mira"], ["Mira joins you on the wall.", "I point.", "She counts.", "I ask."])
        self.assertEqual(_here(s, ids, "'Forty,' she says."), {"Mira"})

    def test_named_long_ago_falls_out_of_the_window(self):
        s, ids = _sess(["Hesk", "Ivo"], ["Hesk and Ivo wave you off.", "I go.", "Road.", "I walk.", "Night.", "Camp."])
        self.assertEqual(_here(s, ids, "You eat alone."), set())

    def test_leaving_and_coming_back(self):
        s, ids = _sess(["Tamsin", "Pell"], ["Pell leaves to scout.", "I sit.", "The fire crackles."])
        self.assertEqual(_here(s, ids, "Tamsin hands you soup."), {"Tamsin"})
        s.messages.append(Message(role="narrator", content="Pell returns, muddy to the knees."))
        self.assertEqual(_here(s, ids), {"Pell"})
        s2, ids2 = _sess(["Pell", "Tamsin"], ["Camp."])
        self.assertEqual(_here(s2, ids2, "Pell leaves at dusk. Near midnight Pell comes back."), {"Pell"})

    def test_alone_means_nobody_unless_there_is_only_one_npc_or_chat_mode(self):
        s, ids = _sess(["Brenna", "Varkas"], ["You leave town.", "I walk alone."])
        self.assertEqual(_here(s, ids, "The hills are empty."), set())
        s1, ids1 = _sess(["Lyria"], ["The road.", "I walk."])
        self.assertEqual(_here(s1, ids1, "Rain falls."), {"Lyria"})
        sc, idsc = _sess(["Lyria", "Hesk"], ["Hi."], mode=StoryMode.CHAT)
        self.assertEqual(_here(sc, idsc, "'Of course,' she says."), {"Lyria"})

    def test_the_prompt_leaves_out_a_departed_npcs_relationship(self):
        s, ids = _sess(["Tamsin", "Pell"], ["Pell leaves to scout the road.", "I sit.", "Tamsin stirs the pot."])
        for cid in ids.values():
            s.relationships[cid] = Relationship(character_id=cid, affection=30)
        block = prompt_builder.relationship_block(s, s.scenario)
        self.assertIn("between Tamsin and", block)
        self.assertNotIn("between Pell and", block)


if __name__ == "__main__":
    unittest.main()
