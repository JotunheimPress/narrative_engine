"""Port phase 4 (CAMPAIGN_PORT_PLAN.md): what a turn changed (the model proposes, the code
checks), promotion suggestions, and campaign memory (summary + what each member witnessed),
with the fold as a background job that steps aside for turns. Ported from Whimsy's
tests/test_campaign_state_memory.py; its rollback and branch tests came over with phase 1.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import asyncio
import json
import unittest

from campaign import cast, memory as cm, narrator as cp, state as cs
from campaign.jobs import MemoryJobs, YieldingModel
from campaign.models import CastChange, Event, MemberNote, RelationshipEdge, SceneChange, World, WorldState
from campaign import service
from campaign.tests.test_narrator import LORE, MARA, TOM, WREN, StubModel, TurnsBase


def _state():
    st = WorldState(location="The pier", date="Spring")
    templates = {"mara": MARA, "tom": TOM}
    st.cast, st.edges = cast.build(WREN, World(cast=["mara", "tom"]), None, templates,
                                   {"present": ["mara"], "notes": {}})
    return st, templates


def _apply(st, templates, proposal, turn="", speakers=(), candidates=LORE, player=WREN):
    return cs.apply(st, proposal, persona=player, templates=templates, candidates=list(candidates),
                    speakers=list(speakers), turn_text=turn, event_id="ev1")


# --------------------------------------------------------------------------
# Proposals: parse and apply
# --------------------------------------------------------------------------
class Proposals(unittest.TestCase):
    def test_the_json_is_found_in_whatever_the_model_wrote(self):
        self.assertEqual(cs.parse('```json\n{"place": "Docks"}\n```'), {"place": "Docks"})
        self.assertEqual(cs.parse('Sure! {"left": ["Mara"], "x": {"y": "}"}} hope that helps'),
                         {"left": ["Mara"], "x": {"y": "}"}})
        self.assertEqual(cs.parse("{}"), {})
        for bad in ("no json here", "[1, 2]", '{"a": '):
            self.assertIsNone(cs.parse(bad), bad)

    def test_arrivals_and_departures_are_checked(self):
        st, ts = _state()
        r = _apply(st, ts, {"arrived": ["Old Tom", "Wren", "Nobody"], "left": ["Mara Vell"]},
                   turn="Old Tom comes in.\nMara Vell: She slips out the back.")
        self.assertEqual((st.cast["tom"].presence, st.cast["mara"].presence), ("present", "absent"))
        self.assertEqual(r.accepted, ["Old Tom arrived", "Mara Vell left"])
        reasons = [x["reason"] for x in r.rejected]
        self.assertIn("the player's character is the player's to move and feel", reasons)
        self.assertIn("'Nobody' isn't in the cast", reasons)
        r = _apply(st, ts, {"arrived": ["Old Tom"], "left": ["Old Tom"]}, turn="Old Tom comes in.")
        self.assertEqual(r.rejected[0]["reason"], "both arrived and left in one turn")
        self.assertEqual(st.cast["tom"].presence, "present")

    def test_a_departure_has_to_be_in_the_turn(self):
        # #80: the extraction marked a character as gone who walked on beside the player.
        kept = {
            "walking on with the player": "Mara Vell: She walks with Wren toward the doors. \"After you.\"",
            "not named": "Old Tom: The fog thickens.",
            "named, but not leaving": "Mara Vell raises her left hand.",
            "leaving, but only as a pronoun": "Mara Vell: \"Enough.\"\nNarrator: She leaves.",
            "someone else leaving": "Old Tom heads off.\nMara Vell: \"Good riddance.\"",
        }
        for why, turn in kept.items():
            with self.subTest(why):
                st, ts = _state()
                r = _apply(st, ts, {"left": ["Mara Vell"]}, turn=turn, speakers=["mara"])
                self.assertEqual(st.cast["mara"].presence, "present")
                self.assertEqual(r.rejected, [{"item": {"left": "Mara Vell"},
                                               "reason": "the turn doesn't show them leaving"}])
        gone = ["Mara Vell: She turns and leaves the pier.", "Mara Vell strode off without a word.",
                "Mara Vell: She takes her leave.", "Vell: She is gone before Wren can answer.",
                "Mara Vell: The door shuts behind her.", "Mara Vell: She departs at dawn.",
                "Mara Vell exits by the stair.", "Mara Vell: She vanishes into the fog.",
                "Mara Vell disappeared.", "Mara Vell: She excuses herself.",
                "Mara Vell: Soon she is out of sight.", "Mara Vell bids Wren a quiet farewell."]
        for turn in gone:
            with self.subTest(turn):
                st, ts = _state()
                r = _apply(st, ts, {"left": ["Mara Vell"]}, turn=turn, speakers=["mara"])
                self.assertEqual(st.cast["mara"].presence, "absent")
                self.assertEqual(r.accepted, ["Mara Vell left"])

    def test_a_new_place_is_a_new_scene(self):
        st, ts = _state()
        eph = cast.add_ephemeral(st, "Auctioneer", "Lot nine.")
        r = _apply(st, ts, {"place": "The vault", "time": "Midnight", "left": ["Auctioneer"]}, speakers=["mara"])
        self.assertTrue(r.scene_changed)
        self.assertEqual(r.disposed, [eph.id])
        self.assertEqual((st.location, st.date, st.scene), ("The vault", "Midnight", 2))
        self.assertEqual(st.present(), [WREN.id, "mara"])                      # she spoke: she came along
        r = _apply(st, ts, {"time": "Dawn"})
        self.assertFalse(r.scene_changed)
        self.assertEqual((st.date, st.scene), ("Dawn", 2))
        self.assertFalse(_apply(st, ts, {"place": "The vault stairs"}).scene_changed)   # same place
        r = _apply(st, ts, {"place": "The archives in the vault"})                     # a room in it: a move
        self.assertTrue(r.scene_changed)
        self.assertEqual(st.present(), [WREN.id])                              # Mara said nothing: she stayed

    def test_the_same_place_said_differently_is_not_a_new_scene(self):
        st, ts = _state()
        eph = cast.add_ephemeral(st, "Auctioneer", "Lot nine.")
        r = _apply(st, ts, {"place": "The pier/harbor area"})
        self.assertFalse(r.scene_changed)
        self.assertEqual((st.location, st.cast[eph.id].status), ("The pier", "active"))
        self.assertEqual(r.rejected[0]["reason"], "the same place, said differently")
        self.assertEqual(_apply(st, ts, {"place": "the Pier"}).rejected, [])
        self.assertTrue(_apply(st, ts, {"place": "Mara's house"}).scene_changed)

    def test_the_player_finds_out_only_what_the_turn_shows(self):
        st, ts = _state()
        r = _apply(st, ts, {"found_out": ["vault"]}, turn="Tom shrugs.")
        self.assertEqual(r.rejected[0]["reason"], "the turn doesn't show it")
        # Naming a hidden fact isn't finding it out: the turn has to show something of it.
        r = _apply(st, ts, {"found_out": ["vault"]}, turn="Tom points at the vault door.")
        self.assertEqual(r.rejected[0]["reason"], "the turn doesn't show it")
        r = _apply(st, ts, {"found_out": ["vault", "pier", "made_up"]},
                   turn="Tom points at the vault door, deep under the lighthouse.")
        self.assertEqual(r.accepted, ["Wren found out: The vault"])
        self.assertIn("vault", st.discovered_secret_ids)
        self.assertEqual(st.knowledge[-1].model_dump(), {"character_id": WREN.id, "fact_id": "vault",
                                                         "event_id": "ev1", "revealed_to": []})   # #7: their own row
        self.assertEqual({x["item"]["found_out"]: x["reason"] for x in r.rejected},
                         {"pier": "the player already knows it", "made_up": "not one of this turn's facts"})

    def test_an_npc_is_told_only_by_someone_who_knew(self):
        st, ts = _state()
        st.cast["tom"].presence = "present"
        r = _apply(st, ts, {"told": [{"who": "Old Tom", "fact": "debt"}]}, turn="Mara tells Tom about the debt.")
        self.assertEqual(r.accepted, ["Old Tom learned: The debt"])
        self.assertTrue(any(k.character_id == "tom" and k.fact_id == "debt" for k in st.knowledge))
        st.cast["tom"].presence = "absent"
        r = _apply(st, ts, {"told": [{"who": "Mara Vell", "fact": "vault"}]}, turn="The vault is mentioned.")
        self.assertEqual(r.rejected[0]["reason"], "nobody in the scene knew it to tell")
        r = _apply(st, ts, {"told": [{"who": "Old Tom", "fact": "debt"}]}, turn="the debt")
        self.assertEqual(r.rejected[0]["reason"], "Old Tom wasn't in the scene")
        r = _apply(st, ts, {"told": [{"who": "Mara Vell", "fact": "debt"}]}, turn="the debt")
        self.assertEqual(r.rejected[0]["reason"], "Mara Vell already knows it")

    def test_a_fact_copied_with_its_title_is_that_fact(self):
        st, ts = _state()
        r = _apply(st, ts, {"found_out": ["vault: The vault"]}, turn="Tom points at the vault under the lighthouse.")
        self.assertEqual(r.accepted, ["Wren found out: The vault"])
        r = _apply(st, ts, {"found_out": ["crest: something else", 7]}, turn="no")
        self.assertEqual([x["reason"] for x in r.rejected], ["the turn doesn't show it", "not one of this turn's facts"])

    def test_the_player_cant_pass_on_what_they_havent_discovered(self):
        kin = WREN.model_copy(update={"groups": ["family"]})
        st, ts = _state()
        st.cast["mara"].presence = "absent"
        st.cast["tom"].presence = "present"
        st.undiscovered_secret_ids = ["crest"]               # family lore Wren hasn't found yet
        told = {"told": [{"who": "Old Tom", "fact": "crest"}]}
        r = _apply(st, ts, told, turn="Wren mentions the crest.", player=kin)
        self.assertEqual(r.rejected[0]["reason"], "nobody in the scene knew it to tell")
        st.undiscovered_secret_ids = []
        r = _apply(st, ts, told, turn="Wren mentions the crest.", player=kin)
        self.assertEqual(r.accepted, ["Old Tom learned: The crest"])

    def test_feelings_belong_to_npcs_in_the_scene(self):
        st, ts = _state()
        r = _apply(st, ts, {"feelings": [{"from": "Mara Vell", "to": "Wren", "note": "Trusts her a little more"},
                                         {"from": "Wren", "to": "Mara Vell", "note": "Loves her"},
                                         {"from": "Old Tom", "to": "Mara Vell", "note": "Jealous"},
                                         {"from": "Mara Vell", "to": "Mara Vell", "note": "x"}]})
        e = st.edge("mara", WREN.id)
        self.assertEqual((e.note, e.has_met, e.event_ids), ("Trusts her a little more", True, ["ev1"]))
        self.assertEqual([x["reason"] for x in r.rejected], [
            "the player's character is the player's to move and feel", "Old Tom wasn't in the scene",
            "a feeling needs someone else and a note"])
        _apply(st, ts, {"feelings": [{"from": "Old Tom", "to": "Mara Vell", "note": "Jealous"}]}, speakers=["tom"])
        self.assertEqual(st.edge("tom", "mara").note, "Jealous")              # he spoke: he was there

    def test_a_feeling_keeps_the_relation(self):
        st, ts = _state()
        st.edges = [e for e in st.edges if (e.source, e.target) != ("mara", WREN.id)]
        st.edges.append(RelationshipEdge(source="mara", target=WREN.id, relation="aunt", has_met=True))
        _apply(st, ts, {"feelings": [{"from": "Mara Vell", "to": "Wren", "note": "Proud of her"}]})
        e = st.edge("mara", WREN.id)
        self.assertEqual((e.relation, e.note), ("aunt", "Proud of her"))     # "[Auntie]" still finds her

    def test_promotion_is_only_ever_a_suggestion(self):
        st, ts = _state()
        eph = cast.add_ephemeral(st, "Auctioneer", "Lot nine.")
        r = _apply(st, ts, {"promote": [{"name": "Auctioneer", "why": "knows the vault"},
                                        {"name": "Auctioneer", "why": "again"}, {"name": "Mara Vell"}]})
        self.assertEqual(st.cast[eph.id].tier, "ephemeral")
        self.assertEqual([(s.member_id, s.to_tier, s.why) for s in st.suggestions],
                         [(eph.id, "associate", "knows the vault")])
        self.assertEqual(len(r.rejected), 2)
        cast.change(st, eph.id, "promote", tier="associate")
        self.assertEqual(st.suggestions, [])                                 # answered

    def test_a_secret_needs_more_than_a_word_of_its_title(self):
        # Whimsy, 2026-11-12: "Wren found out: The lantern debt" was accepted after Mara only said
        # "some debts take longer" (the title's "lantern" was in the turn).
        from campaign.models import LoreEntry
        debt = LoreEntry(id="lantern_debt", name="The lantern debt", keys=["debt", "owe", "owes"], visibility="narrator",
                         content="Mara bargained with the sea for her brother's life; every lantern she keeps lit pays it down.")
        first = LoreEntry(id="forty_first", name="The forty-first lantern", visibility="undiscovered",
                          keys=["forty-first", "unlit lantern", "dark lantern"],
                          content="One lantern on the wall has never been lit. It belongs to someone who hasn't drowned yet.")
        hint = ('She glances at your raised lantern. "Some debts take longer than others," she says flatly. '
                '"Not every payment lights immediately." She turns back to the wall of lanterns.')
        reveal = ('"The last light was for my brother." She pauses. "He drowned thirty years ago, same night I made '
                  'a bargain with what lives beneath the bay. Every flame I keep burning pays down that debt."')
        for fact, turn, found in ((debt, hint, False), (debt, reveal, True),
                                  (debt, "Mara confesses her bargain with the sea when Wren asks what she owed.", True),
                                  (first, '[Mara Vell] "That one\'s the forty-first lantern. Never lit."', True),
                                  (first, "Forty lanterns line the wall.", False)):
            st, ts = _state()
            r = _apply(st, ts, {"found_out": [fact.id]}, turn=turn, candidates=[fact])
            self.assertIs(bool(r.accepted), found, (fact.id, turn))

    def test_a_runaway_answer_is_capped(self):
        st, ts = _state()
        self.assertEqual(len(_apply(st, ts, {"arrived": ["Nobody"] * 50}).rejected), cs.MAX_ITEMS)
        self.assertEqual(_apply(st, ts, "not a dict").rejected[0]["reason"], "not a JSON object")


    # Ported from Whimsy #112's tests.
    def test_a_dismissed_suggestion_stays_dismissed(self):
        st, ts = _state()
        eph = cast.add_ephemeral(st, "Auctioneer", "Lot nine.")
        _apply(st, ts, {"promote": [{"name": "Auctioneer", "why": "Now present in the scene"}]})
        cast.change(st, eph.id, "dismiss")
        for _ in range(3):                                                   # the turns that follow
            r = _apply(st, ts, {"promote": [{"name": "Auctioneer", "why": "Now present in the scene"}]})
            self.assertEqual(st.suggestions, [])
            self.assertTrue(r.rejected)
        self.assertFalse(cs.suggest(st, eph.id, "came back in a later scene"))
        cast.change(st, eph.id, "promote", tier="associate")                # the player can still promote
        self.assertTrue(cs.suggest(st, eph.id, "knows the vault"))         # and the next step is new
        self.assertEqual([(s.member_id, s.to_tier) for s in st.suggestions], [(eph.id, "side")])
        other = cast.add_ephemeral(st, "Auction clerk", "Next.")
        cs.suggest(st, other.id, "x")
        cast.change(st, other.id, "dismiss")
        cast.merge(st, other.id, eph.id)                                    # merged away: its no goes too
        self.assertNotIn(other.id, st.declined)

    # Ported from Whimsy #120's tests (the KoboldCPP half: Fortuna stays out, D-7).
    def test_promotion_candidates_are_promotable_members_in_the_turn_speakers_first(self):
        st, ts = _state()
        clerk = cast.add_ephemeral(st, "Clerk", "Next.")
        keeper = cast.add_ephemeral(st, "Harbourmaster", "Moorings close at dusk.")
        cast.add_ephemeral(st, "Ferryman", "Fare.")                         # not in the turn
        turn = ('Wren: I sit down.\nOld Tom: "Another round?"\nNarrator: The Harbourmaster counts coins '
                'while Mara watches.\nClerk: "Next."')
        # Old Tom and Mara are side characters already: no step up.
        self.assertEqual(cs.promotion_candidates(st, [clerk.id], turn), [clerk.id, keeper.id])
        st.declined[clerk.id] = ["associate"]                                # dismissed before: never again
        cs.suggest(st, keeper.id, "x")                                      # already waiting
        self.assertEqual(cs.promotion_candidates(st, [], turn), [])

    def test_the_answer_is_asked_for_on_one_line_and_promotions_only_when_someone_could_be(self):
        st, ts = _state()
        for promote in (None, ["Clerk"], []):
            p = cs.build_prompt(st, WREN, ["Wren: I wait."], [], promote)
            self.assertIn("on a single line, with no code fence and no line breaks", p)
        self.assertIn('"promote": [{"name": "someone new this scene', cs.build_prompt(st, WREN, [], []))
        self.assertIn('"name": "one of: Clerk; Old Tom, only if', cs.build_prompt(st, WREN, [], [], ["Clerk", "Old Tom"]))
        slim = cs.build_prompt(st, WREN, [], [], [])
        self.assertNotIn('"promote"', slim)
        self.assertTrue(slim.rstrip().endswith("answer {}."))

    def test_a_one_line_answer_parses(self):
        raw = ('{"place": "The cellar", "left": ["Mara"], "feelings": [{"from": "Mara", '
               '"to": "Eli", "note": "wary"}]}')
        self.assertEqual(cs.parse(raw), {"place": "The cellar", "left": ["Mara"], "feelings": [
            {"from": "Mara", "to": "Eli", "note": "wary"}]})


# --------------------------------------------------------------------------
# Turns end to end (the narrator tests' tenant and stub model)
# --------------------------------------------------------------------------
class StateTurns(TurnsBase):
    def test_a_turn_commits_what_passed_and_logs_what_didnt(self):
        self.model.tokens = ['[Old Tom] "Fare?" Mara walks off toward the vault under the lighthouse.']
        self.model.extract = json.dumps({"arrived": ["Old Tom"], "left": ["Mara Vell"], "found_out": ["vault"],
                                         "feelings": [{"from": "Wren", "to": "Old Tom", "note": "annoyed"}]})
        done = self.turn("I wait by the vault.")[-1]
        self.assertEqual(done["changes"], ["Mara Vell left", "Wren found out: The vault"])
        self.assertEqual(done["present"], ["wren", self.tom.id])
        ev = self.t.campaigns.read_events(self.cid)[-1]
        self.assertEqual(ev.type, "state_update")
        self.assertEqual(ev.payload["proposal"]["left"], ["Mara Vell"])
        self.assertEqual([x["reason"] for x in ev.payload["rejected"]],
                         ["the player's character is the player's to move and feel"])
        self.assertIn("Old Tom (in the scene)", self.model.extract_prompts[0])   # he spoke, so he's here
        self.assertIn("vault: The vault", self.model.extract_prompts[0])
        self.assertIn("vault", self.t.campaigns.load_state(self.cid).discovered_secret_ids)

    def test_a_new_place_commits_a_scene_change(self):
        self.model.tokens = ['[Mara Vell] "Follow me."']
        self.model.extract = json.dumps({"place": "The lighthouse"})
        done = self.turn("I follow her.")[-1]
        self.assertEqual((done["location"], done["scene"]), ("The lighthouse", 2))
        types = [e.type for e in self.t.campaigns.read_events(self.cid)[-2:]]
        self.assertEqual(types, ["state_update", "scene_changed"])

    def test_a_bad_or_failed_extraction_still_keeps_the_turn(self):
        self.model.tokens = ["Gulls cry."]
        self.model.extract = "I think Mara left?"
        done = self.turn("I wait.")[-1]
        self.assertTrue(done["done"])
        self.assertEqual(done["changes"], [])
        self.assertEqual(self.t.campaigns.read_events(self.cid)[-1].provenance["raw"], "I think Mara left?")

        async def broken(prompt, params):
            raise RuntimeError("backend down")
        self.model.generate_answer = broken
        done = self.turn("I wait more.")[-1]
        self.assertTrue(done["done"])
        self.assertEqual(done["revision"], 3)

    def test_an_ephemeral_who_returns_or_is_named_is_suggested(self):
        self.model.tokens = ['[Clerk] "Next."']
        clerk = self.turn("I queue.")[-1]["segments"][0]["member_id"]
        service.change_scene(self.t, self.cid, SceneChange(location="Street"))
        self.model.tokens = ['[Clerk] "You again."']
        done = self.turn("I go back in.")[-1]
        self.assertEqual([(s["member_id"], s["why"]) for s in done["suggestions"]],
                         [(clerk, "came back in a later scene")])
        service.change_cast(self.t, self.cid, clerk, CastChange(action="dismiss"))
        self.model.tokens = ["She waits."]
        done = self.turn("I ask the Clerk her name.")[-1]
        self.assertEqual(done["suggestions"], [])                        # dismissed stays dismissed (Whimsy #112)

    def test_the_extraction_asks_about_promotions_only_for_who_could_be_promoted(self):
        self.model.tokens = ['[Clerk] "Next."']
        self.turn("I queue.")
        self.assertIn('"promote": [{"name": "one of: Clerk, only if they now matter"', self.model.extract_prompts[-1])
        self.model.tokens = ["The queue shuffles."]
        self.turn("I wait.")
        self.assertNotIn('"promote"', self.model.extract_prompts[-1])     # nobody in the turn could be


# --------------------------------------------------------------------------
# Memory
# --------------------------------------------------------------------------
def _ev(seq, type_, text, participants=(), present=()):
    return Event(seq=seq, type=type_, participants=list(participants), payload={"text": text, "present": list(present)})


def _campaign_turns(n, present=("mara",)):
    evs = []
    for i in range(n):
        evs.append(_ev(2 * i + 1, "player_action", f"I do thing {i}."))
        evs.append(_ev(2 * i + 2, "narration", f"Thing {i} happens.", present=present))
    return evs


class Fake:
    """A model for the fold: a summary with its standing line, and two notes."""

    def __init__(self, gate=None):
        self.prompts, self.keys, self.gate = [], [], gate

    async def generate_answer_full(self, prompt, params):
        self.prompts.append(prompt)
        self.keys.append(params.get("genkey"))
        if self.gate is not None:
            await self.gate.wait()
        return "- Wren arrived by ferry.\nWhere things stand: Wren is on the pier with Mara.", False

    async def generate_answer(self, prompt, params):
        self.prompts.append(prompt)
        self.keys.append(params.get("genkey"))
        return "- !Wren promised to pay the debt.\n- Wren asked about the lantern." if "remembers" in prompt else ""

    async def abort(self, key):
        self.keys.append(f"abort:{key}")


class Memory(unittest.TestCase):
    def test_a_member_remembers_only_what_they_witnessed(self):
        evs = [_ev(1, "player_action", "I bribe the guard."), _ev(2, "narration", "The guard pockets it.", present=["g"]),
               _ev(3, "player_action", "I whisper to Mara."),
               _ev(4, "narration", "Mara nods.", participants=["m"], present=["m"]),
               _ev(5, "player_action", "I mention Tom."), _ev(6, "narration", "Everyone talks about Old Tom.", present=["m"]),
               _ev(7, "player_action", "I listen."), _ev(8, "narration", "A voice answers.", participants=["v"])]
        self.assertEqual(cm.witnessed(evs, "g", "Guard Bel"), [0, 1])
        self.assertEqual(cm.witnessed(evs, "m", "Mara Vell"), [2, 3, 4, 5])
        self.assertEqual(cm.witnessed(evs, "t", "Old Tom"), [4, 5])          # named, not present
        self.assertEqual(cm.witnessed(evs, "v", "Vox"), [6, 7])                # spoke, not listed as present
        self.assertEqual(cm.witnessed(evs, "x", "Xan", also=("g",)), [0, 1])  # merged in: theirs too

    def test_notes_are_evicted_ordinary_first(self):
        old = [MemberNote(text=f"n{i}", salience=1) for i in range(3)] + [
            MemberNote(text="key", salience=2), MemberNote(text="mine", origin="user")]
        self.assertEqual([n.text for n in cm.add_notes(old, [MemberNote(text="new")], cap=4)],
                         ["n2", "key", "mine", "new"])

    def test_a_fold_summarises_and_writes_member_notes(self):
        st, ts = _state()
        evs = _campaign_turns(12)
        self.assertFalse(cm.needs_fold(st, evs[:-1]))
        self.assertTrue(cm.needs_fold(st, evs))
        fold = asyncio.run(cm.compute(Fake(), st, evs, WREN, 8192))
        self.assertEqual(fold.through, 12)
        self.assertTrue(fold.summary.endswith("Where things stand: Wren is on the pier with Mara."))
        notes = fold.notes["mara"]
        self.assertEqual([(n.text, n.salience) for n in notes],
                         [("Wren promised to pay the debt.", 2), ("Wren asked about the lantern.", 1)])
        self.assertEqual(notes[0].event_ids, [e.id for e in evs[:12] if e.type == "narration"])
        self.assertNotIn("tom", fold.notes)                                  # he saw none of it
        self.assertTrue(cm.apply_fold(st, fold))
        self.assertEqual(st.summary_through, 12)
        self.assertFalse(cm.apply_fold(st, fold))                            # already folded
        sc = cp.CampaignScene(world=World(name="H", cast=["mara", "tom"]), player=WREN, state=st,
                              templates=ts, events=evs, player_input="I look.")
        msgs = cp.compile_turn(sc, 8192).messages
        self.assertIn("Story so far:\n- Wren arrived by ferry.", msgs[0]["content"])   # stable: the fold's
        self.assertIn("Remembers about Wren: Wren promised to pay the debt.; Wren asked about the lantern.",
                      cp.system_text(msgs))
        history = [m["content"] for m in msgs[1:-2] if m["role"] != "system"]
        self.assertEqual(history[0], "I do thing 6.")
        self.assertNotIn("I do thing 5.", history)


class FoldJobs(TurnsBase):
    def commit_turns(self, n):
        st = self.t.campaigns.load_state(self.cid)
        return self.t.campaigns.commit(self.cid, _campaign_turns(n, present=(self.mara.id,)), st, st.state_revision)

    def test_the_fold_job_commits_its_own_revision(self):
        st = self.commit_turns(13)
        fake = Fake()
        ev = asyncio.run(MemoryJobs().fold(self.t, fake, self.cid, 8192))
        after = self.t.campaigns.load_state(self.cid)
        self.assertEqual(after.state_revision, st.state_revision + 1)
        self.assertGreater(after.summary_through, 0)
        self.assertEqual([n.text for n in after.memories[self.mara.id]][0], "Wren promised to pay the debt.")
        self.assertEqual((ev.type, ev.payload["through_seq"]), ("memory_folded", after.summary_through))
        self.assertTrue(all(k and k.startswith("campaign-mem-") for k in fake.keys))   # every call is abortable

    def test_nothing_due_folds_nothing(self):
        self.assertIsNone(asyncio.run(MemoryJobs().fold(self.t, Fake(), self.cid, 8192)))
        self.assertEqual(self.t.campaigns.load_state(self.cid).state_revision, 1)

    def test_a_turn_makes_a_running_fold_step_aside(self):
        self.commit_turns(13)
        before = self.t.campaigns.load_state(self.cid).state_revision

        async def go():
            gate = asyncio.Event()
            fake, jobs = Fake(gate), MemoryJobs(abort_delays=())
            task = asyncio.create_task(jobs.fold(self.t, fake, self.cid, 8192))
            while not fake.prompts:                                    # the fold is waiting on the model
                await asyncio.sleep(0)
            await jobs.step_aside()
            gate.set()
            return await task, fake, jobs
        ev, fake, jobs = asyncio.run(go())
        self.assertIsNone(ev)                                         # stepped aside: nothing stored
        self.assertTrue(any(k.startswith("abort:campaign-mem-") for k in fake.keys))
        self.assertEqual(self.t.campaigns.load_state(self.cid).state_revision, before)
        self.assertEqual(list(jobs.yields.values()), [1])

    def test_a_fold_that_stepped_aside_twice_is_left_to_finish(self):
        jobs = MemoryJobs(abort_delays=())
        k = YieldingModel(Fake(), "k")
        jobs.running["x"], jobs.yields["x"] = k, 2

        asyncio.run(jobs.step_aside())
        self.assertFalse(k.cancelled)

    def test_a_turn_with_jobs_starts_a_fold(self):
        self.commit_turns(12)
        self.model.tokens = ["Gulls cry."]
        self.model.fold_answer = "- Wren waited.\nWhere things stand: Wren is on the pier."

        async def go():
            jobs = MemoryJobs(abort_delays=())
            out = [x async for x in service.turn(self.t, self.model, self.cid, "I wait.", jobs=jobs)]
            await asyncio.gather(*jobs.tasks)
            return out
        done = asyncio.run(go())[-1]
        self.assertTrue(done["done"])
        last = self.t.campaigns.read_events(self.cid)[-1]
        self.assertEqual(last.type, "memory_folded")
        self.assertIn("Wren waited.", self.t.campaigns.load_state(self.cid).session_summary)


    # S-9, ported from Whimsy #86's tests.
    def test_a_fold_does_not_apply_once_a_turn_it_folded_is_undone(self):
        st = self.t.campaigns.load_state(self.cid)
        evs = _campaign_turns(12)
        fold = asyncio.run(cm.compute(Fake(), st, evs, WREN, 8192))
        self.assertFalse(cm.apply_fold(st, fold, evs[1:]))                  # the first turn was undone
        self.assertEqual(st.summary_through, 0)
        self.assertTrue(cm.apply_fold(st, fold, evs))

    def folding_while(self, during, jobs):
        """A fold over 13 committed turns that runs `during()` on its first model call."""
        self.commit_turns(13)
        before = self.t.campaigns.load_state(self.cid).state_revision

        class During(Fake):
            async def generate_answer_full(inner, prompt, params):
                if not inner.prompts:
                    r = during()
                    if asyncio.iscoroutine(r):
                        await r
                return await Fake.generate_answer_full(inner, prompt, params)
        fake = During()
        ev = asyncio.run(jobs.fold(self.t, fake, self.cid, 8192))
        return ev, fake, before

    def folded(self):
        return [e for e in self.t.campaigns.read_events(self.cid) if e.type == "memory_folded"]

    def test_a_fold_that_outlives_a_rollback_is_dropped(self):
        # Even when nothing stops it in time (it already stepped aside twice, say), it doesn't apply.
        ev, _, before = self.folding_while(lambda: service.rollback(self.t, self.cid, 1), MemoryJobs(abort_delays=()))
        self.assertIsNone(ev)
        self.assertEqual(self.folded(), [])
        self.assertEqual(self.t.campaigns.load_state(self.cid).summary_through, 0)

    def test_rolling_back_stops_a_running_fold_whatever_its_yields(self):
        jobs = MemoryJobs(abort_delays=())
        jobs.yields[f"{self.t.project_id}:{self.cid}"] = 2                  # a turn could no longer stop it

        async def roll_back():
            service.rollback(self.t, self.cid, 1)
            await jobs.stop(self.t, self.cid)
        ev, fake, _ = self.folding_while(roll_back, jobs)
        self.assertIsNone(ev)
        self.assertTrue(any(k.startswith("abort:campaign-mem-") for k in fake.keys))   # stopped by its genkey
        self.assertEqual(self.folded(), [])

    # S-9, ported from Whimsy #108's tests (test_turn_rebase.py).
    def fold_mid_turn(self):
        """Commit a memory fold while the turn's extraction runs, as a fold left to finish would."""
        def fold():
            st = self.t.campaigns.load_state(self.cid)
            st.session_summary, st.summary_through = "Wren came by ferry.", 1
            self.t.campaigns.commit(self.cid, [Event(type="memory_folded", source="model")], st, st.state_revision)
        return fold

    def test_a_turn_survives_a_memory_fold_committed_while_it_was_written(self):
        self.model = Hooked(self.fold_mid_turn())
        self.model.tokens = ['[Mara Vell] "Follow me."']
        self.model.extract = json.dumps({"place": "The lighthouse"})
        done = self.turn("I follow her.")[-1]
        self.assertTrue(done["done"])
        self.assertEqual((done["revision"], done["location"]), (3, "The lighthouse"))
        st = self.t.campaigns.load_state(self.cid)
        self.assertEqual((st.session_summary, st.summary_through), ("Wren came by ferry.", 1))   # the fold's, kept
        self.assertEqual([e.type for e in self.t.campaigns.read_events(self.cid)][-5:],
                         ["memory_folded", "player_action", "narration", "state_update", "scene_changed"])

    def test_anything_else_committed_meanwhile_still_refuses_the_turn(self):
        self.model = Hooked(lambda: service.change_scene(self.t, self.cid, SceneChange(date="Dusk")))
        self.model.tokens = ["Gulls cry."]
        out = self.turn("I wait.")
        self.assertIn("moved on", out[-1]["error"])
        self.assertEqual(self.t.campaigns.load_state(self.cid).state_revision, 2)


class Hooked(StubModel):
    """The narrator tests' stub model, running `hook` when the extraction is asked."""

    def __init__(self, hook):
        super().__init__()
        self.hook = hook

    async def generate_answer(self, prompt, params):
        if prompt.startswith("You keep the records"):
            self.hook()
        return await super().generate_answer(prompt, params)


if __name__ == "__main__":
    unittest.main()
