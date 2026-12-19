"""Character-card placeholder tests.

`{{user}}` / `{{char}}` is the convention every V2/V3 card uses. This app named
it on `Persona` and never implemented it, so authored or imported text carrying
those placeholders would have reached the model verbatim.
"""

import unittest

from models.schema import Character, Persona, Scenario, StorySession, WorldSetting

from ..adapters import dossier_from_character, player_name
from ..cards import has_placeholders, scan, substitute


class SubstitutionTests(unittest.TestCase):
    def test_both_placeholders_resolve(self):
        self.assertEqual(
            substitute("{{char}} never says it to {{user}}", "Wren", "Mira"),
            "Mira never says it to Wren")

    def test_case_and_spacing_are_tolerated(self):
        self.assertEqual(substitute("{{ User }}/{{CHAR}}", "Wren", "Mira"), "Wren/Mira")

    def test_angle_variants_from_older_cards(self):
        self.assertEqual(substitute("<user> and <char>", "Wren", "Mira"), "Wren and Mira")

    def test_text_without_placeholders_is_untouched(self):
        self.assertEqual(substitute("plain text", "Wren", "Mira"), "plain text")

    def test_empty_and_none_are_safe(self):
        self.assertEqual(substitute(None, "Wren", "Mira"), "")
        self.assertEqual(substitute("", "Wren", "Mira"), "")

    def test_detection_and_scanning(self):
        self.assertTrue(has_placeholders("hi {{user}}"))
        self.assertFalse(has_placeholders("hi there"))
        c = Character(name="Mira", want="to see {{user}} carry it", need="to let go",
                      constraints=["will not follow {{user}} into the fen"])
        self.assertEqual(sorted(scan(c, ["want", "need", "constraints"])),
                         ["constraints", "want"])


class DossierSubstitutionTests(unittest.TestCase):
    def test_a_dossier_never_carries_a_raw_placeholder(self):
        mira = Character(
            id="c1", name="Mira", is_quest_giver=True,
            want="to see {{user}} hand over the commission",
            need="to accept that {{char}} chose this",
            wound="{{char}} signed the order that sent him away",
            speaking_style="clipped; never uses {{user}}'s first name",
            constraints=["will not follow {{user}} into the fen"],
        )
        scenario = Scenario(id="s", world=WorldSetting(name="W"), characters=[mira])
        dossier = dossier_from_character(mira, scenario, user="Wren")

        for field in (dossier.want, dossier.need, dossier.wound, dossier.voice):
            self.assertNotIn("{{", field, f"unresolved placeholder in {field!r}")
        self.assertIn("Wren", dossier.want)
        self.assertIn("Mira", dossier.need)
        self.assertNotIn("{{", dossier.constraints[0])
        self.assertIn("Wren", dossier.constraints[0])


class PlayerNameTests(unittest.TestCase):
    def test_persona_name_wins(self):
        session = StorySession(persona=Persona(name="Wren"))
        self.assertEqual(player_name(session), "Wren")

    def test_falls_back_to_the_player_character(self):
        scenario = Scenario(characters=[Character(name="Kesh", is_player=True)])
        session = StorySession(scenario=scenario, persona=Persona(name="You"))
        self.assertEqual(player_name(session), "Kesh")

    def test_generic_label_when_nothing_is_named(self):
        """"You" is the default persona name and reads badly in third person."""
        session = StorySession(persona=Persona(name="You"))
        self.assertEqual(player_name(session), "the player")


if __name__ == "__main__":
    unittest.main()
