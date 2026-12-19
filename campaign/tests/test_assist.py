"""Help for the player outside a turn (#33, MYTHWARDEN_GM_PLAN.md S-7): Write for me, suggested moves
and a recap, over the API on a scratch file store and model doubles.

    .venv/bin/python -m unittest discover -s campaign/tests -t .
"""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest import mock

from campaign import service
from campaign.files import open_tenant
from campaign.models import Event, MemberNote
from campaign.tests.test_api import ApiBase, events

HIDDEN = ("NARRATORONLY", "TOMSECRET", "NPCDESC", "GMNOTES", "NPCMEMORY", "SUMMARYMARK", "SETUPMARK",
          "PLAYERSECRET", "DRAFTMARK")


class Assist(ApiBase):
    def setUp(self):
        super().setUp()
        self.answers = []                                  # what the model says; empty = echo the prompt
        self.asked = []
        stub = self.model

        async def answer(prompt, params):
            if prompt.startswith("You keep the records") or "will remember about" in prompt or "Judge only" in prompt:
                return await type(stub).generate_answer(stub, prompt, params)
            self.asked.append(prompt)
            return self.answers.pop(0) if self.answers else prompt
        self.model.generate_answer = answer
        narrate = self.model.chat_generate_stream

        def chat(messages, params):
            if not messages[0]["content"].startswith("You help the player"):
                return narrate(messages, params)               # a turn's narration

            async def gen():
                self.asked.append("\n\n".join(m["content"] for m in messages))
                said = self.answers.pop(0) if self.answers else "I wave."
                for piece in (said if isinstance(said, list) else [said]):    # a list streams in pieces
                    yield piece
            return gen()
        self.model.chat_generate_stream = chat

    def store(self):
        return open_tenant(self.root, "local").campaigns

    def secret_campaign(self, control=None):
        """A campaign with a marker in every place the player may not see."""
        mara = self.post("/templates", {"name": "Mara Vell", "description": "The lamplighter. NPCDESC"}, 201).json()
        tom = self.post("/templates", {"name": "Old Tom", "description": "The ferryman.", "secret_ids": ["toll"]}, 201).json()
        lore = [{"id": "toll", "name": "The toll", "keys": ["ferry"], "content": "TOMSECRET Tom skims.",
                 "visibility": "narrator"},
                {"id": "storm", "name": "The storm", "keys": ["storm"], "content": "NARRATORONLY a storm.",
                 "visibility": "narrator", "constant": True},
                {"id": "pier", "name": "The pier", "keys": ["pier"], "content": "PUBLICLORE Old and creaking.",
                 "constant": True}]
        world = self.post("/worlds", {"name": "Lantern Harbor", "cast": [mara["id"], tom["id"]], "lore": lore}, 201).json()
        player = self.post("/players", {"name": "Wren", "pronouns": "she/her", "secrets": [{"text": "PLAYERSECRET a stolen name"}],
                                        "control": control or {"actions": True, "dialogue": True, "thoughts": True}},
                           201).json()
        sc = self.post("/scenarios", {"name": "Arrival", "world_id": world["id"], "start_location": "The pier",
                                      "cast": [mara["id"], tom["id"]],
                                      "opening": [{"kind": "narrator", "text": "The ferry docks. STORYMARK"},
                                                  {"kind": "note_ai", "text": "SETUPMARK the GM's setup"}]}, 201).json()
        cid = self.post("/campaigns", {"world_id": world["id"], "player_id": player["id"],
                                       "scenario_id": sc["id"]}, 201).json()["campaign"]["id"]
        self.post(f"/campaigns/{cid}/cast/{tom['id']}", {"action": "notes", "text": "GMNOTES owes Wren"}, 200)
        st = self.store().load_state(cid)
        st.memories[mara["id"]] = [MemberNote(text="NPCMEMORY Wren was kind")]
        st.session_summary = "SUMMARYMARK all of it"
        self.store().commit(cid, [Event(type="memory_folded", source="model")], st, st.state_revision)
        self.model.tokens = ['[Mara Vell] "DRAFTMARK not yet."']
        self.post(f"/campaigns/{cid}/turn", {"input": "I wave.", "draft": True}, 200)
        return cid, mara, tom

    def revision(self, cid):
        return (self.store().load_state(cid).state_revision, len(self.store().read_events(cid)))

    def test_nothing_the_player_may_not_see_reaches_a_prompt_or_an_answer(self):
        cid, *_ = self.secret_campaign()
        before = self.revision(cid)
        out = [self.post(f"/campaigns/{cid}/assist", {"kind": "write", "input": "the storm and the ferry"}, 200).json(),
               self.post(f"/campaigns/{cid}/assist", {"kind": "suggest"}, 200).json(),
               self.c.get(f"{self.base}/campaigns/{cid}/recap").json()]
        self.assertEqual(len(self.asked), 3)
        everything = json.dumps(out) + "\n".join(self.asked)      # an answer can only come from its prompt
        for marker in HIDDEN:
            self.assertNotIn(marker, everything, marker)
        self.assertIn("PUBLICLORE", self.asked[0])                        # what the player knows is there
        self.assertIn("STORYMARK", self.asked[0])
        self.assertIn("Here with Wren: Mara Vell, Old Tom", self.asked[0])
        self.assertIn("STORYMARK", self.asked[2])
        self.assertIn("(Wren's pronouns: she/her)", self.asked[2])
        self.assertEqual(self.revision(cid), before)                       # nothing stored

    def test_write_keeps_to_what_the_player_lets_the_ai_write(self):
        said = '"Evening, Mara," I say, and I step onto the pier, wondering why she is here.'
        cases = [({"actions": False, "dialogue": False, "thoughts": False}, None, ""),
                 ({"actions": False, "dialogue": True, "thoughts": False}, '"Evening, Mara,"',
                  "Include only Wren's spoken words; no actions and no thoughts."),
                 ({"actions": True, "dialogue": False, "thoughts": False},
                  "I say, and I step onto the pier, wondering why she is here.",
                  "Include only Wren's actions; no spoken words and no thoughts."),
                 ({"actions": True, "dialogue": True, "thoughts": True}, said,
                  "Include only Wren's actions and spoken words and thoughts. Never"),
                 ({"actions": False, "dialogue": False, "thoughts": True},
                  "I say, and I step onto the pier, wondering why she is here.",
                  "Include only Wren's thoughts; no actions and no spoken words.")]
        for control, want, line in cases:
            with self.subTest(control=control):
                self.asked.clear()
                cid, *_ = self.secret_campaign(control)
                self.answers = [said]
                if want is None:
                    r = self.post(f"/campaigns/{cid}/assist", {"kind": "write"}, 400)
                    self.assertEqual(r.json()["detail"], service.assist_mod.WRITE_OFF)
                    self.assertEqual(self.asked, [])
                    self.answers.clear()
                    continue
                got = self.post(f"/campaigns/{cid}/assist", {"kind": "write", "input": "greet her"}, 200).json()
                self.assertEqual(got, {"kind": "write", "text": want})
                self.assertIn(line, self.asked[0])
                self.assertIn("My idea for it: greet her", self.asked[0])

    # --- Write for me, streamed (WHIMSY_FRONTEND_PLAN.md S-3) -------------------------
    def write(self, cid, body=None, status=200):
        r = self.c.post(f"{self.base}/campaigns/{cid}/write", json=body or {})
        self.assertEqual(r.status_code, status, r.text)
        return r

    def test_write_streams_its_pieces_then_the_text_to_keep(self):
        cid, *_ = self.secret_campaign({"actions": True, "dialogue": False, "thoughts": False})
        self.answers = [["I step onto the pier, ", '"Evening," I say, ', "and wave."]]
        self.before.clear()
        got = events(self.write(cid, {"input": "greet her"}).text)
        self.assertEqual([e for e, _ in got], ["text", "text", "text", "done"])
        self.assertEqual("".join(d["delta"] for e, d in got if e == "text"),
                         'I step onto the pier, "Evening," I say, and wave.')
        self.assertEqual(got[-1][1], {"text": "I step onto the pier, I say, and wave."})   # tidied: no words
        self.assertIn("My idea for it: greet her", self.asked[0])
        self.assertEqual(self.before, [1])                  # the app's other jobs stepped aside

    def test_write_tries_once_more_after_an_echo_then_gives_up(self):
        cid, *_ = self.secret_campaign()
        echo = "- Write in first person POV - One short paragraph - Here is my reply:"
        self.answers = [echo, ["I nod ", "to the fog."]]
        got = events(self.write(cid).text)
        self.assertEqual([e for e, _ in got], ["text", "retry", "text", "text", "done"])
        self.assertEqual(got[1][1], {"echo": True})
        self.assertEqual(got[-1][1], {"text": "I nod to the fog."})
        self.answers = [echo, echo]
        got = events(self.write(cid).text)
        self.assertEqual([e for e, _ in got], ["text", "retry", "text", "error"])
        self.assertEqual(got[-1][1], {"error": service.ASSIST_ECHO})
        self.answers = [["", "   "]]                      # nothing written counts as a failed try
        self.assertEqual([e for e, _ in events(self.write(cid).text)][-3:], ["retry", "text", "done"])

    def test_write_is_refused_before_the_stream(self):
        cid, *_ = self.secret_campaign({"actions": False, "dialogue": False, "thoughts": False})
        self.asked.clear()
        self.before.clear()
        self.assertEqual(self.write(cid, status=400).json()["detail"], service.assist_mod.WRITE_OFF)
        cid, *_ = self.secret_campaign()
        self.asked.clear()
        self.before.clear()
        with service._Writing(open_tenant(self.root, "local"), cid):
            self.assertEqual(self.write(cid, status=400).json()["detail"], service.ASSIST_BUSY)
        self.write("nope", status=404)
        self.assertEqual((self.asked, self.before), ([], []))

    def test_suggestions_are_three_short_lines(self):
        cid, *_ = self.secret_campaign()
        self.answers = ["1. Ask Mara about the lamps.\n- Look along the pier.\n\n* " + "Walk " * 40 + "\nFourth."]
        got = self.post(f"/campaigns/{cid}/assist", {"kind": "suggest"}, 200).json()["suggestions"]
        self.assertEqual(got[:2], ["Ask Mara about the lamps.", "Look along the pier."])
        self.assertEqual(len(got), 3)
        self.assertLessEqual(len(got[2]), 121)
        self.post(f"/campaigns/{cid}/assist", {"kind": "fly"}, 400)
        self.post("/campaigns/nope/assist", {"kind": "suggest"}, 404)

    def test_assist_is_refused_while_a_turn_is_written_and_times_out(self):
        cid, *_ = self.secret_campaign()
        with service._Writing(open_tenant(self.root, "local"), cid):
            r = self.post(f"/campaigns/{cid}/assist", {"kind": "suggest"}, 400)
            self.assertEqual(r.json()["detail"], service.ASSIST_BUSY)
        self.assertEqual(self.asked, [])
        self.post(f"/campaigns/{cid}/assist", {"kind": "suggest"}, 200)    # free again

        async def slow(messages, params):
            await asyncio.sleep(1)
            yield "late"
        self.model.chat_generate_stream = slow
        with mock.patch.object(service, "ASSIST_TIMEOUT_S", 0.05):
            r = self.post(f"/campaigns/{cid}/assist", {"kind": "suggest"}, 400)
        self.assertEqual(r.json()["detail"], "the model didn't answer in time: try again")

    def test_a_turn_marks_its_campaign_as_being_written(self):
        cid, mara, *_ = self.start()
        seen = []
        tenant = open_tenant(self.root, "local")

        async def watch(messages, params):
            seen.append(service.writing(tenant, cid))
            yield '[Mara Vell] "Evening."'
        self.model.chat_generate_stream = watch
        self.post(f"/campaigns/{cid}/turn", {"input": "I wave."}, 200)
        self.assertEqual(seen, [True])
        self.assertFalse(service.writing(tenant, cid))

    def test_a_recap_is_short_cached_and_follows_the_timeline(self):
        cid, mara, *_ = self.secret_campaign()
        self.answers = [" ".join(["word"] * 400)]
        first = self.c.get(f"{self.base}/campaigns/{cid}/recap").json()
        self.assertEqual(len(first["recap"].split()), 300)
        self.assertFalse(first["cached"])
        again = self.c.get(f"{self.base}/campaigns/{cid}/recap").json()
        self.assertEqual((again["recap"], again["cached"]), (first["recap"], True))
        self.assertEqual(len(self.asked), 1)
        early = self.c.get(f"{self.base}/campaigns/{cid}/recap?through_seq=1").json()
        self.assertEqual((early["recap"], early["through_seq"]), ("", 1))   # campaign_created has no text
        self.assertEqual(len(self.asked), 1)
        self.post(f"/campaigns/{cid}/drafts/" + self.c.get(f"{self.base}/campaigns/{cid}/drafts").json()["items"][0]["id"]
                  + "/reject", {}, 200)
        self.model.tokens = ['[Mara Vell] "Evening."']
        events(self.post(f"/campaigns/{cid}/turn", {"input": "I wave."}, 200).text)
        later = self.c.get(f"{self.base}/campaigns/{cid}/recap").json()
        self.assertFalse(later["cached"])
        self.assertIn("Wren: I wave.", self.asked[-1])
        self.assertGreater(later["through_seq"], first["through_seq"])

    def test_a_chat_models_preambles_and_markdown_are_taken_off(self):
        """What the live check (S-8) got back from a chat model."""
        cid, *_ = self.secret_campaign()
        self.answers = ["Here are three things Wren Hale could do next:\n- Ask Mara what the debt is\n"
                        "- **Look** at the dark lantern\n- Leave for the sea wall"]
        got = self.post(f"/campaigns/{cid}/assist", {"kind": "suggest"}, 200).json()["suggestions"]
        self.assertEqual(got, ["Ask Mara what the debt is", "Look at the dark lantern", "Leave for the sea wall"])
        self.answers = ["Sure! Here's Wren's next move:\n\nI nod to the fog. \"Goodnight.\""]
        got = self.post(f"/campaigns/{cid}/assist", {"kind": "write"}, 200).json()["text"]
        self.assertEqual(got, 'I nod to the fog. "Goodnight."')
        self.answers = ["Here is a recap of the session: **Recap:** Wren arrived in the fog."]
        got = self.c.get(f"{self.base}/campaigns/{cid}/recap").json()["recap"]
        self.assertEqual(got, "Wren arrived in the fog.")
        for prompt in self.asked[:2]:
            self.assertIn(service.assist_mod.ONLY, prompt)

    def test_an_answer_that_echoes_the_rules_is_tried_again_then_refused(self):
        """What the live check (S-8) got back from Write for me."""
        cid, *_ = self.secret_campaign()
        echo = ("- Write in first person POV - One short paragraph - Only Wren Hale's actions "
                "- No decisions that change the story - Here is my reply:")
        self.answers = [echo, "I nod to the fog."]
        self.assertEqual(self.post(f"/campaigns/{cid}/assist", {"kind": "write"}, 200).json()["text"],
                         "I nod to the fog.")
        self.answers = [echo, echo]
        r = self.post(f"/campaigns/{cid}/assist", {"kind": "write"}, 400)
        self.assertEqual(r.json()["detail"], service.ASSIST_ECHO)
        self.assertEqual(len(self.asked), 4)
        self.answers = ["You respond only in character as Old Tom, Mara Vell, or Jory Pike.\n"
                        "Ask Jory about his duties\nLook outside"]
        got = self.post(f"/campaigns/{cid}/assist", {"kind": "suggest"}, 200).json()["suggestions"]
        self.assertEqual(got, ["Ask Jory about his duties", "Look outside"])

    def test_unwrap_leaves_a_plain_answer_alone(self):
        unwrap = service.assist_mod.unwrap
        for plain in ("I ask her why.", "Okay is what I tell her, and I sit.", "Here, by the wall, I wait.",
                      'Surely not, I think. "Mara?"'):
            self.assertEqual(unwrap(plain), plain)


if __name__ == "__main__":
    unittest.main()
