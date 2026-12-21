"""GM narration and NPCs the GM voices (#34, MYTHWARDEN_GM_PLAN.md S-4), over the API on a scratch
file store and a stub model.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import json
import unittest

from campaign import narrator
from campaign.files import open_tenant
from campaign.models import CastMember, PlayerCharacter, WorldState
from campaign.narrator import system_text
from campaign.tests.test_api import ApiBase, events


class GmNarration(ApiBase):
    def state(self, cid):
        return open_tenant(self.root, "local").campaigns.load_state(cid)

    def last(self, cid, kind="narration"):
        return [e for e in open_tenant(self.root, "local").campaigns.read_events(cid) if e.type == kind][-1]

    def test_gm_narration_commits_as_the_gms_and_brings_its_speakers_in(self):
        cid, mara, tom, *_ = self.start()
        self.assertNotIn(tom["id"], self.state(cid).present())
        done = self.post(f"/campaigns/{cid}/narration", {"segments": [
            {"text": "The bell over the door rings."},
            {"member_id": tom["id"], "text": '"Ferry\'s late tonight."'},
            {"speaker": "Harbourmaster Quill", "text": '"Papers, please."'}]}, 200).json()
        self.assertEqual(done["revision"], 2)
        ev = self.last(cid)
        self.assertEqual((ev.source, ev.provenance["extract"]), ("gm", False))
        state = self.state(cid)
        pid = state.player().id
        self.assertIn(tom["id"], state.present())
        self.assertTrue(state.edge(tom["id"], pid).has_met)
        quill = next(m for m in state.cast.values() if m.display_name == "Harbourmaster Quill")
        self.assertEqual((quill.tier, quill.presence), ("ephemeral", "present"))
        self.assertEqual(self.model.extract_prompts, [])                   # no extraction by default
        self.assertEqual(self.model.prompts, [])                           # and no narration call
        shown = [e for e in self.c.get(f"{self.base}/campaigns/{cid}").json()["events"] if e["type"] == "narration"]
        self.assertIn("Papers, please.", shown[-1]["text"])

    def test_with_extract_the_engine_works_out_what_else_changed(self):
        cid, *_ = self.start()
        self.model.extract = json.dumps({"place": "The customs shed"})
        done = self.post(f"/campaigns/{cid}/narration", {"segments": [
            {"text": "Everyone follows the lantern into the customs shed."}], "extract": True}, 200).json()
        self.assertEqual(len(self.model.extract_prompts), 1)
        self.assertEqual(self.state(cid).location, "The customs shed")
        self.assertIn("the scene moved to The customs shed", done["changes"])

    def test_the_gm_cant_narrate_the_players_words(self):
        cid, mara, *_ = self.start()
        pid = self.state(cid).player().id
        for seg in ({"speaker": "Wren", "text": "I'm here."}, {"member_id": pid, "text": "I'm here."},
                    {"member_id": "player", "text": "Hi."}):
            r = self.post(f"/campaigns/{cid}/narration", {"segments": [seg]}, 400)
            self.assertEqual(r.json()["detail"], "The GM can't write the player's words.")
        self.post(f"/campaigns/{cid}/narration", {"segments": [{"text": " "}]}, 400)
        self.post(f"/campaigns/{cid}/narration", {"segments": [{"member_id": "nope", "text": "Hi."}]}, 400)
        self.post("/campaigns/nope/narration", {"segments": [{"text": "Hi."}]}, 404)
        self.assertEqual(self.state(cid).state_revision, 1)


class HeldNpcs(ApiBase):
    def cast(self, cid, member, action, status=200):
        return self.post(f"/campaigns/{cid}/cast/{member}", {"action": action}, status)

    def system(self, cid):
        msgs = self.post(f"/campaigns/{cid}/preview", {"input": "I wave."}, 200).json()["messages"]
        return system_text(msgs[:-1]), msgs[-1]["content"]

    def test_a_held_npc_is_left_to_the_gm(self):
        cid, mara, tom, *_ = self.start()
        held = self.cast(cid, mara["id"], "hold").json()
        self.assertTrue(held["member"]["held"])
        system, focus = self.system(cid)
        self.assertIn("Voiced by the GM: Mara Vell. Never give them words or actions", system)
        self.assertIn("Never write for Mara Vell: the GM voices them.", focus)
        self.model.tokens = ['The fog thickens.\n\n[Mara Vell] "Late again." She folds her arms.\n\n'
                             '"And soaked, too."\n\n[Old Tom] "Evening."']
        done = events(self.post(f"/campaigns/{cid}/turn", {"input": "I wave."}, 200).text)[-1][1]
        self.assertEqual([s["text"] for s in done["segments"]], ["The fog thickens.", '"Evening."'])
        self.assertTrue(done["tidied"])

        self.cast(cid, mara["id"], "hold", 400)                            # already held
        self.cast(cid, mara["id"], "release")
        self.cast(cid, mara["id"], "release", 400)
        system, focus = self.system(cid)
        self.assertNotIn("Voiced by the GM", system)
        self.assertNotIn("the GM voices them", focus)
        self.model.tokens = ['[Mara Vell] "Late again."']
        done = events(self.post(f"/campaigns/{cid}/turn", {"input": "I wave."}, 200).text)[-1][1]
        self.assertEqual([s["member_id"] for s in done["segments"]], [mara["id"]])

    def test_a_held_npcs_untagged_speech_goes_when_it_names_the_player(self):
        """#16: 'She looks at Wren. "…"' was kept when anyone but the held NPC was in the scene too."""
        cid, mara, tom, *_ = self.start()
        self.post(f"/campaigns/{cid}/narration", {"segments": [{"member_id": tom["id"], "text": '"Evening."'}]}, 200)
        self.cast(cid, mara["id"], "hold")
        self.model.tokens = ['She looks at Wren. "You didn\'t see it?"\n\nThe sailors shake their heads. One says, '
                             '"Wasn\'t there."\n\n[Old Tom] "Something\'s wrong down there."']
        done = events(self.post(f"/campaigns/{cid}/turn", {"input": "I ask the sailors, and look to Mara."},
                                200).text)[-1][1]
        self.assertEqual([s["text"] for s in done["segments"]],
                         ['The sailors shake their heads. One says, "Wasn\'t there."', '"Something\'s wrong down there."'])
        self.assertTrue(done["tidied"])

    def test_a_copied_prompt_section_never_reaches_the_story(self):
        """#20: the turn ended with the prompt's scene section, down to who the GM voices."""
        cid, mara, *_ = self.start()
        self.cast(cid, mara["id"], "hold")
        copy = ("%s\nPlace: The pier\n\nIn the scene:\n[Old Tom] The ferryman. Talkative.\n\n"
                "Voiced by the GM: Mara Vell. Never give them words or actions.")
        for heading in ("=== THE SCENE NOW: The pier ===", "= = THE SCENE NOW ==="):
            self.model.tokens = ["The fog thickens.\n\n" + copy % heading]
            done = events(self.post(f"/campaigns/{cid}/turn", {"input": "I wave."}, 200).text)[-1][1]
            self.assertEqual([s["text"] for s in done["segments"]], ["The fog thickens."])
        self.model.tokens = [copy % "=== THE SCENE NOW ==="]              # nothing but a copy: an empty turn
        evs = events(self.post(f"/campaigns/{cid}/turn", {"input": "I wave."}, 200).text)
        self.assertEqual(evs[-1], ("error", {"error": "the narrator came up empty — try again"}))

    def test_every_section_of_the_prompt_is_known_as_a_copy(self):
        cid, mara, *_ = self.start()
        self.cast(cid, mara["id"], "hold")
        system, focus = self.system(cid)
        for line in [x for x in system.splitlines() if x.startswith("===") or x.startswith("Voiced by")] + [
                "=== MARA VELL (YOU PLAY MARA VELL) ===", "=== WHAT MARA VELL KNOWS ===", "=== MARA VELL NOW ===",
                "=== STORY SO FAR ===", "=== RECALLED ===", "=== NOTES (each says who knows it) ==="]:
            with self.subTest(line=line):
                self.assertEqual(narrator.cut_prompt_copy("Fog.\n\n" + line + "\nMore."), "Fog.")
        for text in ("=== Chapter Two ===\nFog.", "The sign says THE SCENE NOW.", "Fog.\n\n===\n\nRain."):
            self.assertEqual(narrator.cut_prompt_copy(text), text)
        note = [x for x in focus.splitlines() if "the GM voices them" in x][0]
        seg = lambda t: {"speaker": "", "member_id": "", "text": t}
        self.assertEqual(narrator.drop_echoes([seg("Fog."), seg(note)]), [seg("Fog.")])

    def test_the_player_cant_be_held_and_a_turn_of_only_held_lines_is_empty(self):
        cid, mara, *_ = self.start()
        pid = open_tenant(self.root, "local").campaigns.load_state(cid).player().id
        r = self.cast(cid, pid, "hold", 400)
        self.assertEqual(r.json()["detail"], "the player's character is the player's to voice")
        self.cast(cid, mara["id"], "hold")
        self.model.tokens = ['[Mara Vell] "Late again."']
        evs = events(self.post(f"/campaigns/{cid}/turn", {"input": "I wave."}, 200).text)
        self.assertEqual(evs[-1], ("error", {"error": "the narrator came up empty — try again"}))
        # The GM's own narration may voice them.
        done = self.post(f"/campaigns/{cid}/narration",
                         {"segments": [{"member_id": mara["id"], "text": '"Late again."'}]}, 200).json()
        self.assertEqual([s["member_id"] for s in done["segments"]], [mara["id"]])


class HeldSpeech(unittest.TestCase):
    """`narrator.without_held` on untagged speech (#16), with Mara held and Old Tom free, both present."""

    def left(self, text, said="", pronouns=None, alone=False, words=None):
        st = WorldState(campaign_id="c")
        for mid, name, role, held in (("w", "Wren", "player", False), ("mara", "Mara Vell", "npc", True),
                                      ("tom", "Old Tom", "npc", False)):
            st.cast[mid] = CastMember(id=mid, display_name=name, role=role, held=held,
                                      presence="absent" if alone and mid == "tom" else "present")
        segs = narrator.parse_segments(text, st, PlayerCharacter(name="Wren"))
        return [s["text"] for s in narrator.without_held(st, segs, said, pronouns, words)[0]]

    def test_speech_that_is_plainly_theirs_goes(self):
        line = 'She looks at Wren. "You didn\'t see it?"'
        self.assertEqual(self.left("[Mara Vell] \"Late.\"\n\n" + line), [])
        self.assertEqual(self.left("Mara sets down her lantern.\n\n" + line), ["Mara sets down her lantern."])
        self.assertEqual(self.left(line, said="I look to Mara."), [])
        self.assertEqual(self.left(line + '\n\n"Answer me."', said="I look to Mara."), [])
        self.assertEqual(self.left('"You\'re late," says Mara, and Old Tom looks at Wren.'), [])

    def test_speech_that_may_be_someone_elses_stays(self):
        line = 'She looks at Wren. "You didn\'t see it?"'
        for text, said, pronouns in (
                (line, "", None),                                                    # nobody in view
                (line, "I look to Old Tom.", None),
                (line, "I look to Mara and Old Tom.", None),
                (line, "I look to Mara.", {"mara": "he/him"}),
                ('They look at Wren. "No."', "I look to Mara.", None),
                ('The sailors look at Wren. "No."', "I look to Mara.", None),
                ('A guard steps up to Wren.\n\n' + line, "I look to Mara.", None),
                ('Wren waits.\n\n' + line, "I look to Mara.", None),
                ('The sailors look at Wren. "No."\n\n' + line, "I look to Mara.", None)):
            with self.subTest(text=text, said=said):
                self.assertEqual(self.left(text, said, pronouns), text.split("\n\n"))
        self.assertEqual(self.left('They look at Wren. "No."', "I look to Mara.", {"mara": "they/them"}), [])

    def test_passers_by_keep_their_speech_when_the_held_npc_is_alone(self):
        """#18: with only the held NPC in the scene, everyone's untagged speech was taken for theirs."""
        crowd = 'The dock hands shake their heads. One says, "Wasn\'t there."'
        she = {"mara": "she/her"}
        for text, pronouns in (
                (crowd, None), (crowd, she), (crowd + '\n\n"Nor me."', she),
                ('The innkeeper frowns. "No," he says.', None),
                ('The guards look round. She spits. "No."', None),
                ('A guard steps up.\n\nHe looks at Wren. "Move."', None),
                ('A guard steps up.\n\nHe looks at Wren. "Move."', she)):
            with self.subTest(text=text, pronouns=pronouns):
                self.assertEqual(self.left(text, "I look to Mara.", pronouns, alone=True), text.split("\n\n"))
        self.assertEqual(self.left('[Mara Vell] "Late."\n\n' + crowd, alone=True), [crowd])

    def test_the_held_npc_alone_still_gets_no_lines(self):
        line = 'She looks at Wren. "You didn\'t see it?"'
        for text in (line, '"Late again."', '"Sit," she says. "Tea?"', 'Wren waits.\n\n' + line,
                     'The bell stops. She turns. "Well?"', 'Mara looks at Wren. "Well?"',
                     '[Mara Vell] "Late."\n\n"And soaked, too."'):
            with self.subTest(text=text):
                self.assertEqual([x for x in self.left(text, alone=True) if '"' in x], [])
        crowd = 'The dock hands shake their heads. One says, "Wasn\'t there."'
        self.assertEqual(self.left(crowd + "\n\n" + line, "", {"mara": "she/her"}, alone=True), [crowd])

    def test_speech_under_what_their_description_calls_them_goes(self):
        """Real replies: after her own tagged line, 'The lamplighter's voice drops lower. "…"' was kept."""
        mara, she = {"mara": "lamplighter", "tom": "ferryman"}, {"mara": "she/her"}
        for text in ('[Mara Vell] "The truth?"\n\nThe lamplighter\'s voice drops lower. "A boat didn\'t come back."',
                     'The lamplighter squints. "Signal from the ferry." She adjusts her lantern. "He\'ll dock soon."',
                     'The lamplighter looks up.\n\nShe sighs. "Well?"'):
            for alone in (False, True):
                with self.subTest(text=text, alone=alone):
                    self.assertEqual([x for x in self.left(text, "", she, alone, mara) if '"' in x], [])
        for text in ('[Old Tom] "I saw it."\n\nThe lamplighter shrugs. "No."',
                     '[Old Tom] The lamplighter shrugs. "No."'):
            with self.subTest(text=text):
                self.assertEqual(self.left(text, "", she, False, mara), ['"I saw it."'] if "\n" in text else [])
        for text in ('[Old Tom] The lamplighter shrugs. Tom says, "No."', '[Old Tom] The lamplighter shrugs.'):
            with self.subTest(text=text):
                self.assertEqual(len(self.left(text, "", she, False, mara)), 1)
        for text in ('The dock hand looks at the lamplighter. "No."',
                     'The lamplighter turns. The dock hand spits. "No."',
                     'A second lamplighter waits.\n\nThe lamplighter shrugs. "No."',
                     'The lamplighters shrug. "No."',
                     'The lamplighter shrugs. He spits. "No."',
                     'The ferryman nods. "I saw it."',
                     'Two lamplighters stand by the gate.\n\nThe lamplighter nods. "No."',
                     'The lamplighter and a guard look round. "No."'):
            with self.subTest(text=text):
                self.assertEqual(self.left(text, "", she, False, mara), text.split("\n\n"))
        for text in ('[Old Tom] "I saw it." The lamplighter shrugs.',    # the quote comes first: may be Tom's
                     '[Old Tom] "I saw it."\n\n"Aye." The lamplighter frowns.'):
            with self.subTest(text=text):
                self.assertEqual(self.left(text, "", she, False, mara), text.replace("[Old Tom] ", "").split("\n\n"))
        line = 'The ferryman shrugs. "No."'                   # two in the scene are called that: nobody's
        self.assertEqual(self.left(line, "", she, False, {"mara": "ferryman", "tom": "ferryman"}), [line])
        line = 'Two watchmen stand by the gate.\n\nThe watchman nods. "No."'
        self.assertEqual(self.left(line, "", she, False, {"mara": "watchman"}), line.split("\n\n"))

    def test_what_a_description_calls_them(self):
        for text, word in (("The harbour's lamplighter. Blunt, tired, watchful.", "lamplighter"),
                           ("Mara is the harbour's night watchman of the docks.", "watchman"),
                           ("Ferryman, sixty.", "ferryman"), ("A harbour thief who trusts no one", "thief"),
                           ("A guard at the north gate.", ""), ("Innkeeper, sixty.", ""),  # too common: extras
                           ("Old, grumpy, kind.", ""), ("A quiet, watchful woman.", ""), ("Young and sharp.", ""),
                           ("Blunt, tired, watchful.", ""), ("She has grey eyes.", ""), ("", "")):
            with self.subTest(text=text):
                self.assertEqual(narrator.called(text), word)

    def test_what_they_do_in_prose_stays(self):
        """MYTHWARDEN_GM_PLAN.md Q-2, the owner's answer."""
        text = "Her hand moves to one of the lanterns. She looks at Wren."
        self.assertEqual(self.left(text, said="I look to Mara."), [text])


if __name__ == "__main__":
    unittest.main()
