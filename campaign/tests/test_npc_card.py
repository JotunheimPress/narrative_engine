"""A template as an npc_maker card and back (NPC_MAKER_TEMPLATES_PLAN.md S-1).

    .venv/bin/python -m unittest campaign.tests.test_npc_card
"""
from __future__ import annotations

import copy
import unittest

from campaign import convert, npc_card
from campaign.models import Agency, LoreEntry, Person, SeedRelationship, Template

KEPT_OUT = {"created_at", "updated_at"}


def full() -> Template:
    """A template with every field set, the adventure pack tag included."""
    return Template(
        id="t-wren", seed_id="wren", name="Wren Hale", pronouns="she/her", description="A harbor pilot.",
        personality="Dry, loyal.", speech_style="Short sentences.", example_dialogue="<START>\nWren: Tide's turning.",
        goals=["Find her brother", "Keep the lamps lit"], secret_ids=["l-debt"], groups=["family"],
        aliases=["the pilot"], role="major_npc",
        agency=Agency(can_initiate_scenes=False, can_disagree_with_player=True, omniscient=False),
        relationships=[SeedRelationship(character_id="t-tom", type="friend", initial_attitude="warm", has_met=True)],
        people=[Person(name="Ada", relation="sister", about="Gone to sea.")],
        lore=[LoreEntry(id="l-debt", name="Debt", keys=["debt"], content="She owes the harbormaster.",
                        visibility="secret", access=["t-wren"], priority=5, tags=["money"]),
              LoreEntry(id="l-lamp", name="Lamps", keys=["lamp"], content="Seven lamps on the wall.")],
        first_line="You're late.", image="aW1n",
        extra={"adventure_pack": {"pack_id": "p1", "import_id": "i1"},
               "card": {"tags": ["harbor"], "creator": "me", "extensions": {"whimsy": {"writing": "terse"}}}})


def same(a: Template, b: Template) -> dict:
    return a.model_dump(exclude=KEPT_OUT), b.model_dump(exclude=KEPT_OUT)


def as_npc_maker_keeps(card: dict) -> dict:
    """npc_maker's card model keeps only the fields it knows, and its book entries lose ours."""
    known = {"name", "description", "personality", "scenario", "first_mes", "mes_example", "creator_notes",
             "system_prompt", "pronouns", "post_history_instructions", "alternate_greetings", "tags", "creator",
             "character_version", "character_book", "extensions", "nickname", "group_only_greetings"}
    out = {k: copy.deepcopy(v) for k, v in card.items() if k in known}
    for e in (out.get("character_book") or {}).get("entries") or []:
        for k in ("visibility", "access", "priority", "tags", "comment", "position"):
            e.pop(k, None)
    return out


class RoundTrip(unittest.TestCase):
    def test_nothing_is_lost_through_a_card_alone(self):
        t = full()
        card = npc_card.card_from_template(t)
        self.assertNotIn("image", card)
        self.assertNotIn("id", card)
        back = npc_card.template_from_npc(card, t.id, t.image)
        self.assertEqual(*same(back, t))

    def test_nothing_is_lost_when_npc_maker_reshapes_the_card(self):
        t = full()
        kept = as_npc_maker_keeps(npc_card.card_from_template(t))
        back = npc_card.template_from_npc(kept, t.id, t.image, base_card=kept, base=t)
        self.assertEqual(*same(back, t))
        self.assertEqual(npc_card.template_from_npc(kept, t.id, t.image).extra["adventure_pack"],
                         t.extra["adventure_pack"])                  # no history: from the stored template

    def test_the_card_reads_in_other_tools(self):
        card = npc_card.card_from_template(full())
        plain = convert.template_from_card(card)
        self.assertEqual((plain.name, plain.description, plain.goals, plain.role),
                         ("Wren Hale", "A harbor pilot.", ["Find her brother", "Keep the lamps lit"], "major_npc"))
        self.assertEqual(card["extensions"]["narrative_engine"]["v"], 1)


EDITS = {
    "name": ("name", "Wren Halloway"), "description": ("description", "A retired pilot."),
    "personality": ("personality", "Warm now."), "example_dialogue": ("mes_example", "<START>\nWren: Hello."),
    "first_line": ("first_mes", "At last."), "pronouns": ("pronouns", "they/them"),
}
WHIMSY_EDITS = {
    "aliases": ["Hale"], "role": "minor_npc", "speech_style": "Long sentences.", "goals": ["Rest"],
    "secret_ids": [], "groups": [], "seed_id": "wren-2",
    "agency": {"can_initiate_scenes": True, "can_disagree_with_player": False, "omniscient": True},
    "relationships": [{"character_id": "t-tom", "type": "rival"}],
}


class EditedInNpcMaker(unittest.TestCase):
    """An edit made in npc_maker wins, field by field; the rest stays as narrative_engine stored it."""

    def setUp(self):
        self.t = full()
        self.base_card = as_npc_maker_keeps(npc_card.card_from_template(self.t))

    def edited(self, change) -> Template:
        card = copy.deepcopy(self.base_card)
        change(card)
        return npc_card.template_from_npc(card, self.t.id, self.t.image, base_card=self.base_card, base=self.t)

    def test_each_card_field(self):
        for field, (key, value) in EDITS.items():
            with self.subTest(field=field):
                got = self.edited(lambda c: c.__setitem__(key, value))
                self.assertEqual(getattr(got, field), value)
                self.assertEqual(got.lore, self.t.lore)                # the book wasn't touched: ours stays
                self.assertEqual(got.extra["adventure_pack"], self.t.extra["adventure_pack"])

    def test_each_whimsy_field(self):
        for field, value in WHIMSY_EDITS.items():
            with self.subTest(field=field):
                got = self.edited(lambda c: c["extensions"]["whimsy"].__setitem__(field, value))
                want = getattr(Template.model_validate({"name": "x", field: value}), field)
                self.assertEqual(getattr(got, field), want)
                self.assertEqual(got.description, self.t.description)

    def test_people_and_the_book(self):
        got = self.edited(lambda c: c["extensions"]["whimsy"].__setitem__("people", [{"name": "Bo"}]))
        self.assertEqual([p.name for p in got.people], ["Bo"])
        got = self.edited(lambda c: c["character_book"]["entries"][1].__setitem__("content", "Eight lamps."))
        self.assertEqual([e.content for e in got.lore], ["She owes the harbormaster.", "Eight lamps."])

    def test_card_only_keys(self):
        got = self.edited(lambda c: c.__setitem__("tags", ["harbor", "pilot"]))
        self.assertEqual(got.extra["card"]["tags"], ["harbor", "pilot"])
        self.assertEqual(got.extra["adventure_pack"], self.t.extra["adventure_pack"])


class MadeInNpcMaker(unittest.TestCase):
    def test_a_card_with_no_history_reads_as_a_card(self):
        card = {"name": "Mara Vell", "description": "A smuggler.", "first_mes": "Quiet.",
                "extensions": {"whimsy": {"role": "minor_npc"}}}
        got = npc_card.template_from_npc(card, "npc-1", None)
        self.assertEqual((got.id, got.name, got.description, got.first_line, got.role, got.image),
                         ("npc-1", "Mara Vell", "A smuggler.", "Quiet.", "minor_npc", None))

    def test_an_unreadable_block_is_ignored(self):
        card = {"name": "Mara", "extensions": {"narrative_engine": {"v": 99, "template": {}}}}
        self.assertEqual(npc_card.template_from_npc(card, "npc-1").name, "Mara")
        self.assertIsNone(npc_card.stored({"name": "M", "extensions": {"narrative_engine": {"v": 1, "template": 3}}}))


if __name__ == "__main__":
    unittest.main()
