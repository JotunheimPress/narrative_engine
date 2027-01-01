"""Port phase 2 (CAMPAIGN_PORT_PLAN.md): the cast in character circles and the service calls
that change it. Ported from Whimsy's tests/test_character_circles.py and the campaign-start
tests of test_campaign_prompt.py. The tests that need the narrator prompt or a turn come over
with phase 3.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from campaign import cast, service
from campaign.files import open_tenant
from campaign.models import (CastChange, CharacterKnowledge, LoreEntry, MemberNote, OpeningLine, Person,
                             PlayerCharacter, RelationshipEdge, Scenario, SceneChange, Template, World,
                             WorldState)
from campaign.ports import NotFound, Refused, RevisionClash

WREN = PlayerCharacter(name="Wren", seed_id="wren")


def tpl(name, **kw):
    return Template(name=name, description=f"{name} is here.", **kw)


# --------------------------------------------------------------------------
# Building the cast
# --------------------------------------------------------------------------
class Build(unittest.TestCase):
    def test_the_cast_starts_from_world_scenario_and_people(self):
        mara = tpl("Mara Vell", seed_id="mara",
                   relationships=[{"character_id": "wren", "type": "mentor", "initial_attitude": "Fond"},
                                  {"character_id": "tom", "type": "rival"}],
                   people=[{"name": "Old Tom", "relation": "rival"},
                           {"name": "Jory Pike", "relation": "apprentice", "about": "Always late."}])
        tom = tpl("Old Tom", seed_id="tom", people=[{"name": "Jory", "relation": "nephew"}])
        sc = Scenario(people=[{"name": "Jory Pike", "relation": "ferry boy"},
                              {"name": "Hagan", "relation": "harbourmaster"}])
        members, edges = cast.build(WREN, World(cast=["m", "t"]), sc, {"m": mara, "t": tom},
                                    {"present": ["m"], "notes": {"t": {"has_met": True, "note": "owes him"}}})
        by = {m.display_name: m for m in members.values()}
        self.assertEqual({n: (m.tier, m.presence) for n, m in by.items()}, {
            "Wren": ("core", "present"), "Mara Vell": ("side", "present"), "Old Tom": ("side", "absent"),
            "Jory Pike": ("associate", "absent"), "Hagan": ("associate", "absent")})
        self.assertEqual(by["Jory Pike"].profile, "apprentice of Mara Vell: Always late.")   # one Jory, not three
        self.assertEqual(by["Hagan"].profile, "harbourmaster")
        got = {(members[e.source].display_name, members[e.target].display_name): (e.note, e.has_met)
               for e in edges}
        # A relationship written on a template is with someone they know: already met.
        self.assertEqual(got, {("Mara Vell", "Old Tom"): ("rival", True),
                               ("Mara Vell", "Jory Pike"): ("apprentice", True),
                               ("Old Tom", "Jory Pike"): ("nephew", True),
                               ("Mara Vell", "Wren"): ("mentor; Fond", True),
                               ("Old Tom", "Wren"): ("owes him", True)})

    def test_family_know_the_player_unless_the_seed_or_scenario_says_not(self):
        def kin(name, sid, rel, **extra):
            return tpl(name, seed_id=sid, relationships=[{"character_id": "brian", "type": rel, **extra}])
        ts = {"dad": kin("Nathaniel Halden", "dad", "father"),
              "sis": kin("Catherine Halden", "sis", "younger sister"),
              "nim": kin("Nimue", "nim", "ancestress", initial_attitude="Protective"),
              "new": kin("Mara Vell", "new", "stranger", initial_attitude="Wary"),
              "pen": kin("Pen Pal", "pen", "pen pal", has_met=False)}
        brian = PlayerCharacter(name="Brian Halden", seed_id="brian")
        members, edges = cast.build(brian, World(cast=list(ts)), None, ts,
                                    {"present": ["dad"], "notes": {"nim": {"has_met": False}}})
        got = {members[e.source].display_name: (e.note, e.has_met) for e in edges if e.target == brian.id}
        self.assertEqual(got, {"Nathaniel Halden": ("father", True),
                               "Catherine Halden": ("younger sister", True),
                               "Nimue": ("ancestress; Protective", False),       # the scenario's note wins
                               "Mara Vell": ("stranger; Wary", False), "Pen Pal": ("pen pal", False)})


# --------------------------------------------------------------------------
# Names, speaker tags and family words
# --------------------------------------------------------------------------
def family():
    def kin(name, sid, rel):
        return tpl(name, seed_id=sid, relationships=[{"character_id": "brian", "type": rel}])
    ts = {"viv": kin("Vivienne Ashcroft Halden", "viv", "mother"), "nat": kin("Nathaniel Halden", "nat", "father"),
          "ali": kin("Alistair Morgan Halden", "ali", "grandfather"),
          "ele": kin("Eleanor Whitcombe Halden", "ele", "grandmother"),
          "cat": kin("Catherine Halden", "cat", "younger sister"),
          "tom": kin("Thomas Halden", "tom", "younger brother")}
    brian = PlayerCharacter(name="Brian Merlin Halden", seed_id="brian")
    # The scenario's notes replace the edge notes ("mother" is gone from Vivienne's).
    notes = {"viv": {"has_met": True, "note": "concerned and protective"},
             "ali": {"has_met": True, "note": "cautious but supportive"}}
    st = WorldState()
    st.cast, st.edges = cast.build(brian, World(cast=list(ts)), None, ts, {"present": list(ts), "notes": notes})
    return st, brian, ts


class Names(unittest.TestCase):
    def test_names_resolve_to_members_and_shared_first_names_dont(self):
        st = WorldState()
        st.cast, _ = cast.build(WREN, World(cast=["a", "b"]), None,
                                {"a": tpl("Mara Vell", aliases=["The Lamplighter"]), "b": tpl("Mara Quill")},
                                {"present": [], "notes": {}})
        idx = cast.name_index(st)
        self.assertEqual((idx["mara vell"], idx["the lamplighter"]), ("a", "a"))
        self.assertNotIn("mara", idx)
        self.assertEqual(cast.mentioned(st, "I ask the lamplighter about Mara Quill."), ["a", "b"])
        self.assertEqual(cast.mentioned(st, "Marathon"), [])

    def test_a_shortened_name_is_the_same_person_not_a_new_one(self):
        brian = PlayerCharacter(name="Brian Merlin Halden")
        ts = {"viv": tpl("Vivienne Ashcroft Halden"), "ali": tpl("Alistair Morgan Halden"),
              "tom": tpl("Thomas Gareth Halden"), "nim": tpl("Nimue", aliases=["Lady of the Lake"])}
        st = WorldState()
        st.cast, _ = cast.build(brian, World(cast=list(ts)), None, ts, {"present": ["viv", "ali"], "notes": {}})
        self.assertEqual(cast.match(st, "Vivienne Ashcroft"), "viv")
        self.assertEqual(cast.match(st, "Thomas Halden"), "tom")
        for name in ("Vivienne Ashcroft", "Alistair Morgan", "Brian Halden", "Lady of the Lake"):
            self.assertIsNone(cast.add_ephemeral(st, name, "x"), name)
        # A name several members share is nobody in particular, and still not a new person.
        self.assertEqual(cast.match(st, "Halden"), "")
        self.assertIsNone(cast.add_ephemeral(st, "Halden", "x"))
        self.assertIsNotNone(cast.add_ephemeral(st, "Harbourmaster", "x"))   # a stranger still is

    def test_a_garbled_tag_is_not_a_new_person(self):
        # The port's live check, 2026-11-12: the model wrote these tags for known people.
        st, brian, _ = family()
        self.assertEqual(cast.match(st, "Vivienne Ashcrofthald"), "viv")        # cut short
        self.assertEqual(cast.match(st, "Alistair MorganHalden"), "ali")        # run together
        self.assertEqual(cast.match(st, "AlistairMorgan"), "ali")
        self.assertEqual(cast.match(st, "Catherine Hal"), "cat")
        self.assertEqual(cast.match(st, "Halden"), "")                          # shared: nobody
        self.assertIsNone(cast.add_ephemeral(st, "AlistairNathaniel", "x"))    # two people mashed
        self.assertIsNone(cast.add_ephemeral(st, "Thomas Catherine", "x"))
        self.assertIsNotNone(cast.add_ephemeral(st, "Alistair's Valet", "x"))   # a new word: someone new
        self.assertIsNotNone(cast.add_ephemeral(st, "Mrs Ava", "x"))            # too short to be a cut name

    def test_a_misspelled_surname_is_still_that_person(self):
        # Whimsy's Haldon campaign, 2026-11-12: "[Vivienne Haldon]" became someone met in passing.
        st, brian, _ = family()
        self.assertEqual(cast.match(st, "Vivienne Haldon"), "viv")
        self.assertEqual(cast.match(st, "Alistair Haldon"), "ali")
        self.assertIsNone(cast.add_ephemeral(st, "Vivienne Haldon", "x"))
        self.assertIsNone(cast.add_ephemeral(st, "Haldon", "x"))
        self.assertEqual(cast.match(st, "Catherina Halden"), "cat")
        self.assertIsNotNone(cast.add_ephemeral(st, "Morgana Vale", "x"))
        self.assertFalse(cast.same_word("mara", "mary") or cast.same_word("tom", "tim"))
        self.assertTrue(cast.same_word("halden", "haldon") and cast.same_word("ashcroft", "ashcoft"))
        self.assertFalse(cast.same_word("halden", "avalanche"))

    # Ported from Whimsy #92's tests.
    def test_a_badly_misspelled_long_tag_is_still_that_person(self):
        from campaign import narrator
        ts = {"her": tpl("Hermione Jean Granger", seed_id="her"), "ron": tpl("Ronald Bilius Weasley", seed_id="ron"),
              "dra": tpl("Draconia Lucinda Malfoy", seed_id="dra")}
        brian = PlayerCharacter(name="Brian Merlin Halden")
        st = WorldState()
        st.cast, st.edges = cast.build(brian, World(cast=list(ts)), None, ts, {"present": list(ts), "notes": {}})
        for tag in ("Hermione Jran Granger", "Hermione Jea Granger", "Hermione Jean Gander", "Hermione John Gringer",
                    "Hermione Jeanne Granger", "Hermione Jean Granegr", "Hermione Jane Granger"):
            self.assertEqual(cast.match(st, tag), "her", tag)
        self.assertEqual(cast.match(st, "Ronald Blius Wesley"), "ron")
        self.assertEqual(cast.match(st, "Draco Malfoy"), "")                  # someone else: not her
        self.assertEqual(cast.match(st, "Severus Snape"), "")
        raw = ('[Hermione Jean Granger]\nHermione follows his gaze.\n\n'
               '[Hermione Jran Granger]\n"That blonde is Draconia Malfoy."')
        segs, dropped = narrator.keep_voice(narrator.parse_segments(raw, st, brian), st, st.cast["her"])
        self.assertFalse(dropped)
        self.assertEqual([(s["member_id"], s["text"]) for s in segs][-1], ("her", '"That blonde is Draconia Malfoy."'))

    def test_a_close_tag_between_two_people_is_nobody(self):
        ts = {"a": tpl("Catherine Nimue Halden", seed_id="a"), "b": tpl("Katherine Nimue Halden", seed_id="b"),
              "m": tpl("Mara Vell", seed_id="m")}
        st = WorldState()
        st.cast, st.edges = cast.build(PlayerCharacter(name="Brian"), World(cast=list(ts)), None, ts,
                                       {"present": list(ts), "notes": {}})
        self.assertEqual(cast.close_match(st, "Cathrine Nimue Halden"), "")    # as near one as the other
        self.assertEqual(cast.match(st, "Mara Vill"), "")                      # too short to judge

    # Ported from Whimsy #109's tests.
    def test_a_name_after_a_title_or_epithet_is_who_it_means(self):
        from campaign import narrator
        ts = {k: tpl(n, seed_id=k) for k, n in (("t", "Old Tom"), ("j", "Jory Pike"), ("c", "Captain Marrow"),
                                                 ("e", "Lady Eleanor Halden"), ("h", "House Halden"))}
        wren = PlayerCharacter(name="Wren Hale")
        st = WorldState()
        st.cast, st.edges = cast.build(wren, World(cast=list(ts)), None, ts, {"present": list(ts), "notes": {}})
        raw = ('[Jory Pike] "If you\'re here about the bay," he says, "you should know."\n\n'
               'Tom glares at him. "Go on then. Get out from underfoot."\n\nThe boy grins.')
        self.assertEqual([s["member_id"] for s in narrator.parse_segments(raw, st, wren)], ["j", "t", ""])
        self.assertEqual((cast.match(st, "Tom"), cast.match(st, "Marrow"), cast.match(st, "Eleanor")), ("t", "c", "e"))
        self.assertEqual(cast.match(st, "Captain"), "c")                       # a title still names its one holder
        self.assertEqual(cast.mentioned(st, "An old man waves from the boat."), [])     # an epithet doesn't
        self.assertEqual(cast.mentioned(st, "The house is quiet."), [])        # nor a group word (Whimsy #129)
        self.assertEqual((cast.given_name("old tom"), cast.given_name("tom")), ("tom", ""))

    def test_a_family_word_is_that_relative(self):
        st, brian, _ = family()
        e = st.edge("viv", brian.id)
        self.assertEqual((e.note, e.relation), ("concerned and protective", "mother"))
        for tag, who in (("Mum", "viv"), ("Grandfather", "ali"), ("Grandma", "ele"), ("Dad", "nat"),
                         ("My little sister", "cat"), ("Grandmother Eleanor", "ele"), ("Brother", "tom")):
            self.assertEqual(cast.match(st, tag), who, tag)
        for tag in ("Mum", "Grandfather", "Mother"):
            self.assertIsNone(cast.add_ephemeral(st, tag, "x"), tag)
        self.assertIsNotNone(cast.add_ephemeral(st, "Uncle", "x"))     # no uncle in the cast: someone new

    def test_a_family_word_two_relatives_share_is_nobody_in_particular(self):
        st, brian, _ = family()
        st.edge("tom", brian.id).relation = "younger sister"
        self.assertEqual(cast.match(st, "Sister"), "")
        self.assertIsNone(cast.add_ephemeral(st, "Sister", "x"))

    def test_a_family_tie_the_engine_wrote_as_a_sentence_is_still_that_relative(self):
        # #76: the memory job's sentence replaces the seeded word, so "Father" reached nobody.
        st, brian, _ = family()
        e = st.edge("nat", brian.id)
        for rel in ("Brian's father; Brian is his son", "Brian\u2019s estranged father, who taught him to fence", "Brian's father and teacher",
                    "Nathaniel is Brian's father", "Father of Brian; proud of him", "Nathaniel is his father",
                    "Brian Merlin Halden's father"):
            e.relation = rel
            self.assertEqual(cast.match(st, "Dad"), "nat", rel)
        for rel in ("A friend of Brian's father", "Sees Brian as her father", "Brian is his father", "Brian's father-in-law",
                    "Brian's father's oldest friend", "Brian's father figure", "Served Brian's father for years",
                    "Mentor; Brian's father sent him", "Brian's father trusts him completely",
                    "Stands by Brian as her father in all but name", "Brian's brother in arms", "Father of Catherine"):
            e.relation = rel
            self.assertEqual(cast.match(st, "Dad"), "", rel)

    def test_a_cast_without_relations_gets_them_from_the_templates(self):
        st, brian, ts = family()
        for e in st.edges:
            e.relation = ""
        self.assertEqual(cast.match(st, "Mum"), "")
        cast.fill_relations(st, ts, brian)
        self.assertEqual((cast.match(st, "Mum"), cast.match(st, "Grandad")), ("viv", "ali"))


# --------------------------------------------------------------------------
# Scenes, tiers and merging, as plain functions
# --------------------------------------------------------------------------
class Changes(unittest.TestCase):
    def setUp(self):
        self.st = WorldState(location="The pier")
        self.st.cast, self.st.edges = cast.build(WREN, World(cast=["mara", "tom"]), None,
                                                 {"mara": tpl("Mara Vell"), "tom": tpl("Old Tom")},
                                                 {"present": ["mara"], "notes": {}})

    def test_ephemerals_are_checked_and_leave_with_their_scene(self):
        made = [cast.add_ephemeral(self.st, f"Guard {i}", "Halt.") for i in range(6)]
        self.assertEqual(sum(m is not None for m in made), cast.EPHEMERAL_PER_SCENE)
        for name in ("Narrator", "Crowd", "Wren", "x"):
            self.assertIsNone(cast.add_ephemeral(self.st, name, ""), name)
        pinned = made[0]
        cast.change(self.st, pinned.id, "pin")
        gone = cast.change_scene(self.st, "The vault", None, ["mara"])
        self.assertEqual(sorted(gone), sorted(m.id for m in made[1:4]))
        self.assertEqual(self.st.cast[pinned.id].status, "active")
        self.assertTrue(cast.arrive(self.st, made[1].id))                     # back: active again
        self.assertEqual((self.st.cast[made[1].id].status, self.st.cast[made[1].id].scene), ("active", 2))

    def test_changes_that_dont_make_sense_are_refused(self):
        pid = WREN.id
        for mid, action, kw in [(pid, "promote", {"tier": "side"}), ("mara", "promote", {"tier": "associate"}),
                                ("mara", "demote", {"tier": "ephemeral"}), ("mara", "pin", {}),
                                ("mara", "rename", {"text": "Old Tom"}),
                                ("mara", "presence", {"presence": "hiding"}), ("mara", "fly", {}),
                                ("nobody", "archive", {})]:
            with self.assertRaises(cast.CastError, msg=(mid, action)):
                cast.change(self.st, mid, action, **kw)
        eph = cast.add_ephemeral(self.st, "Auctioneer", "Lot nine.")
        with self.assertRaises(cast.CastError) as e:
            cast.change(self.st, eph.id, "promote", tier="side")
        self.assertIn("template", str(e.exception))

    def test_merging_two_entries_of_one_person(self):
        st, brian, _ = family()
        eph = cast.add_ephemeral(st, "Lady Ashcroft", '"Breathe," she says.')
        st.edges.append(RelationshipEdge(source=eph.id, target=brian.id, has_met=True, event_ids=["ev1"]))
        st.edges.append(RelationshipEdge(source="nat", target=eph.id, note="his wife"))
        st.knowledge.append(CharacterKnowledge(character_id=eph.id, fact_id="vault"))
        st.memories[eph.id] = [MemberNote(text="He was pale.")]
        step = cast.merge(st, eph.id, "viv")
        viv = st.cast["viv"]
        self.assertEqual((step.action, st.merged), ("merge", {eph.id: "viv"}))
        self.assertNotIn(eph.id, st.cast)
        self.assertIn("Lady Ashcroft", viv.aliases)
        self.assertEqual((viv.tier, viv.presence), ("side", "present"))
        e = st.edge("viv", brian.id)
        self.assertEqual((e.relation, e.note, e.event_ids), ("mother", "concerned and protective", ["ev1"]))
        self.assertEqual(st.edge("nat", "viv").note, "his wife")
        self.assertEqual([k.character_id for k in st.knowledge if k.fact_id == "vault"], ["viv"])
        self.assertEqual([n.text for n in st.memories["viv"]], ["He was pale."])
        self.assertEqual(cast.match(st, "Lady Ashcroft"), "viv")      # the narrator's tag finds her now
        for a, b in (("viv", "viv"), ("viv", brian.id)):
            with self.assertRaises(cast.CastError):
                cast.merge(st, a, b)


# --------------------------------------------------------------------------
# Through the service, on a file tenant
# --------------------------------------------------------------------------
class Service(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.t = open_tenant(Path(self._tmp.name))
        cat = self.t.catalog
        self.mara = cat.templates.save(tpl("Mara Vell", secret_ids=["debt"]))
        self.tom = cat.templates.save(tpl("Old Tom"))
        self.world = cat.worlds.save(World(name="Lantern Harbor", cast=[self.mara.id, self.tom.id],
                                           lore=[LoreEntry(id="debt", name="The debt", visibility="narrator")]))
        self.player = cat.players.save(WREN.model_copy(update={"id": "wren"}))
        self.sc = cat.scenarios.save(Scenario(
            name="Arrival", world_id=self.world.id, start_date="Spring", start_location="The pier",
            cast=[self.mara.id], people=[Person(name="Hagan", relation="harbourmaster")],
            initial_state={"undiscovered_secret_ids": ["vault"], "relationships": {self.tom.id: {"has_met": False}}},
            opening=[OpeningLine(kind="narrator", text="The ferry docks for {{user}}."),
                     OpeningLine(kind="note_ai", text="Tom saw the wreck.")]))

    def tearDown(self):
        self._tmp.cleanup()

    def start(self):
        return service.start(self.t, self.world.id, self.player.id, self.sc.id)

    def change(self, cid, mid, **kw):
        return service.change_cast(self.t, cid, mid, CastChange(**kw))

    def test_a_campaign_starts_from_its_scenario(self):
        p = self.start()
        st = p.state
        self.assertEqual((p.campaign.name, st.state_revision), ("Lantern Harbor: Arrival", 1))
        self.assertEqual((st.date, st.location), ("Spring", "The pier"))
        self.assertEqual([st.cast[m].display_name for m in st.present()], ["Wren", "Mara Vell"])
        self.assertEqual({m.display_name: m.tier for m in st.cast.values()},
                         {"Wren": "core", "Mara Vell": "side", "Old Tom": "side", "Hagan": "associate"})
        self.assertFalse(st.edge(self.tom.id, "wren").has_met)
        evs = self.t.campaigns.read_events(p.campaign.id)
        self.assertEqual([(e.type, e.payload.get("text")) for e in evs[1:]],
                         [("narration", "The ferry docks for Wren."), ("setup", "Tom saw the wreck.")])

    def test_a_campaign_checks_what_it_is_made_of(self):
        other = self.t.catalog.worlds.save(World(name="Elsewhere"))
        with self.assertRaises(Refused):
            service.start(self.t, other.id, self.player.id, self.sc.id)
        with self.assertRaises(NotFound):
            service.start(self.t, self.world.id, "nobody")
        bad = self.t.catalog.scenarios.save(Scenario(world_id=self.world.id, initial_state={"active_npc_ids": "x"}))
        with self.assertRaises(Refused):
            service.start(self.t, self.world.id, self.player.id, bad.id)

    def test_an_ephemeral_is_promoted_with_a_template_made_for_them(self):
        p = self.start()
        cid = p.campaign.id
        st = p.state.model_copy(deep=True)
        eph = cast.add_ephemeral(st, "Auctioneer", '"Lot nine," she calls.')
        self.t.campaigns.commit(cid, [], st, st.state_revision)
        r = self.change(cid, eph.id, action="promote", tier="associate", reason="She knows the vault")
        self.assertEqual((r["member"]["tier"], r["member"]["history"][0]["to_tier"]), ("associate", "associate"))
        with self.assertRaises(Refused):
            self.change(cid, eph.id, action="promote", tier="side")
        r = self.change(cid, eph.id, action="promote", tier="side", create_template=True)
        made = self.t.catalog.templates.get(r["template_id"])
        self.assertEqual(made.name, "Auctioneer")
        self.assertIn("Lot nine", made.description)
        self.assertEqual((r["member"]["id"], r["member"]["template_id"]), (eph.id, made.id))
        r = self.change(cid, eph.id, action="demote", tier="associate")
        self.assertEqual(r["member"]["template_id"], made.id)                  # the template stays linked
        self.assertEqual([h["to_tier"] for h in r["member"]["history"]], ["associate", "side", "associate"])
        loaded = service.load(self.t, cid)
        self.assertIn(made.id, loaded.templates)                              # loaded with the campaign

    def test_bad_changes_store_nothing(self):
        p = self.start()
        cid = p.campaign.id
        for mid, kw in [("wren", dict(action="promote", tier="side")),
                        (self.mara.id, dict(action="pin")), (self.mara.id, dict(action="fly")),
                        (self.mara.id, dict(action="link", template_id="nope")),
                        (self.mara.id, dict(action="link", create_template=True)),
                        (self.mara.id, dict(action="merge", into="wren"))]:
            with self.assertRaises((Refused, NotFound), msg=kw):
                self.change(cid, mid, **kw)
        with self.assertRaises(NotFound):
            self.change(cid, "nobody", action="archive")
        with self.assertRaises(RevisionClash):
            self.change(cid, self.mara.id, action="archive", revision=0)
        with self.assertRaises(Refused):
            service.change_scene(self.t, cid, SceneChange(present=["ghost"]))
        self.assertEqual(self.t.campaigns.load_state(cid).state_revision, 1)
        self.assertEqual(len(self.t.catalog.templates.list()), 2)              # no template left behind

    def test_archive_restore_rename_scene_and_merge(self):
        p = self.start()
        cid = p.campaign.id
        self.change(cid, self.mara.id, action="archive")
        st = self.t.campaigns.load_state(cid)
        self.assertEqual((st.cast[self.mara.id].status, st.cast[self.mara.id].presence), ("archived", "absent"))
        with self.assertRaises(Refused):
            self.change(cid, self.mara.id, action="presence", presence="present")
        self.change(cid, self.mara.id, action="restore")
        r = self.change(cid, self.mara.id, action="rename", text="Mara the Lamplighter")
        self.assertEqual(r["member"]["aliases"], ["Mara Vell"])
        moved = service.change_scene(self.t, cid, SceneChange(location="The vault", present=[self.tom.id]))
        self.assertEqual((moved["scene"], moved["present"]), (2, ["wren", self.tom.id]))
        hagan = next(m.id for m in self.t.campaigns.load_state(cid).cast.values() if m.display_name == "Hagan")
        before = [e.id for e in self.t.campaigns.read_events(cid)]
        r = self.change(cid, hagan, action="merge", into=self.tom.id)
        self.assertIn("Hagan", r["member"]["aliases"])
        st = self.t.campaigns.load_state(cid)
        self.assertEqual(st.merged, {hagan: self.tom.id})
        evs = self.t.campaigns.read_events(cid)
        self.assertEqual([e.id for e in evs[:len(before)]], before)            # history never rewritten
        self.assertEqual(evs[-1].payload["action"], "merge")
        self.assertEqual(self.t.catalog.templates.get(self.tom.id).name, "Old Tom")   # templates untouched

    def test_two_campaigns_keep_their_own_circles(self):
        a, b = self.start(), self.start()
        self.change(a.campaign.id, self.tom.id, action="demote", tier="associate")
        self.change(a.campaign.id, self.tom.id, action="notes", text="Hates Wren now.")
        tb = self.t.campaigns.load_state(b.campaign.id).cast[self.tom.id]
        self.assertEqual((tb.tier, tb.notes), ("side", ""))

    def test_the_players_name_follows_the_player_character(self):
        p = self.start()
        self.t.catalog.players.save(self.player.model_copy(update={"name": "Wren Hale"}))
        self.assertEqual(service.load(self.t, p.campaign.id).state.cast["wren"].display_name, "Wren Hale")


if __name__ == "__main__":
    unittest.main()
