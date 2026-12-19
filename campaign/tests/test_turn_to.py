"""The player says who a turn is to (TURN_TO_PLAN.md S-1). No model needed."""
from __future__ import annotations

import json

from campaign import scene_limits, service
from campaign.models import CampaignOptionsRequest, SceneChange
from campaign.service import Refused
from campaign.tests.test_api import ApiBase, events
from campaign.tests.test_narrator import TurnsBase


class TurnTo(TurnsBase):
    def setUp(self):
        super().setUp()
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id, self.tom.id]))
        self.model.tokens = ['[Mara Vell] "Aye."']
        self.model.extract = "{}"

    def who(self, text, **kw):
        return self.turn(text, **kw)[-1]["voice"]

    def state(self):
        return self.t.campaigns.load_state(self.cid)

    def change(self, mid, **kw):
        st = self.state()
        for k, v in kw.items():
            setattr(st.cast[mid], k, v)
        self.t.campaigns.commit(self.cid, [], st, st.state_revision)

    def last(self):
        return [e for e in self.t.campaigns.read_timeline(self.cid) if e.type == "narration"][-1]

    def test_each_value(self):
        self.assertEqual(self.who("Indeed. They are our kin.", to=self.mara.id), self.mara.id)   # names nobody
        self.assertIn("Write Mara Vell's response", self.model.prompts[-1][0][-1]["content"])
        self.assertEqual(self.last().provenance["to"], self.mara.id)
        self.assertEqual(self.who("Mara, what did you see?", to=self.tom.id), self.tom.id)       # the pick, not the name
        self.assertEqual(self.who("Mara, what did you see?", to="all"), "")
        self.assertEqual(self.last().provenance["to"], "all")
        self.assertEqual(self.who("Mara, what did you see?"), self.mara.id)                      # worked out, as before
        self.assertNotIn("to", self.last().provenance)
        self.assertEqual(self.who("Indeed."), "")

    def test_who_may_not_be_picked(self):
        player = self.state().player().id
        tpl = self.state().cast[self.mara.id].template_id
        for change, why in (({}, None), ({"presence": "nearby"}, "isn't in the scene"),
                            ({"presence": "absent"}, "isn't in the scene"), ({"status": "archived"}, "isn't in the scene"),
                            ({"held": True}, "held for the GM"), ({"template_id": "gone"}, "no template")):
            self.change(self.mara.id, presence="present", status="active", held=False, template_id=tpl)
            self.change(self.mara.id, **change)
            if why is None:
                self.assertEqual(self.who("Well?", to=self.mara.id), self.mara.id)
                continue
            with self.assertRaises(Refused) as e:
                self.turn("Well?", to=self.mara.id)
            self.assertIn("Mara Vell", str(e.exception))
            self.assertIn(why, str(e.exception))
        for to, why in ((player, "own character"), ("nobody", "that id")):
            with self.assertRaises(Refused) as e:
                self.turn("Well?", to=to)
            self.assertIn(why, str(e.exception))
        for mode in ("narrate", "core"):
            with self.assertRaises(Refused) as e:
                self.turn("Well?", to=self.tom.id, mode=mode)
            self.assertIn("not with narrate or core", str(e.exception))
        with self.assertRaises(Refused):
            self.turn("", to=self.tom.id)                                         # nothing said

    def test_the_route_refuses_before_the_stream(self):
        st = self.state()
        self.assertEqual(service.turn_voice(st, "", "Well?", to=self.tom.id).id, self.tom.id)   # no templates given
        with self.assertRaises(Refused):
            service.turn_voice(st, "", "Well?", to=self.tom.id, known={})
        self.assertEqual(service.preview(self.t, self.cid, "Well?", to=self.tom.id)["voice"], self.tom.id)
        self.assertEqual(service.preview(self.t, self.cid, "Tom, well?", to="all")["voice"], "")

    def test_a_pick_comes_before_the_core_ai_and_the_option(self):
        self.change(self.mara.id, role="primary_ai", tier="core")
        self.assertEqual(self.who("Well?"), self.mara.id)                          # the core AI's, as ever
        self.assertEqual(self.who("Well?", to=self.tom.id), self.tom.id)
        self.assertEqual(self.who("Well?", to=self.mara.id), self.mara.id)
        self.assertEqual(self.who("Come on. I walk to the lighthouse.", to=self.mara.id), self.mara.id)   # as with no `to`
        service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id, self.tom.id]))
        self.model.tokens = ["Fog rolls in."]
        self.assertEqual(self.who("I call for Tippy.", to=self.mara.id), "")                                     # the narrator doesn't voice the core AI
        self.assertEqual(self.who("Well?", to="all"), "")
        self.change(self.mara.id, role="npc", tier="side")
        service.set_options(self.t, self.cid, CampaignOptionsRequest(addressed_voice=False))
        self.assertEqual(self.who("Tom, well?"), "")
        self.assertEqual(self.who("Well?", to=self.tom.id), self.tom.id)

    def test_the_narrator_takes_what_one_character_cant_carry_out(self):
        for text, kw in (("Goodbye. I walk to the lighthouse.", {}),
                         ("Wake me then.", {"direction": scene_limits._BEATS["move"]}),
                         ("Wake me then.", {"direction": scene_limits._BEATS["arrive"]}),
                         ("We sleep.\n((skip to the next morning))", {}),
                         ("I call for Tippy.", {})):
            self.assertEqual(self.who(text, to=self.mara.id, **kw), "", text)
            service.change_scene(self.t, self.cid, SceneChange(present=[self.mara.id, self.tom.id]))
        for text, kw in (("Look at this.", {"direction": "Raise the stakes."}),     # a note is for them
                         ("Look at this.\n((be brief))", {}),
                         ("Did you go to the lighthouse yesterday?", {})):
            self.assertEqual(self.who(text, to=self.mara.id, **kw), self.mara.id, text)

    def test_it_stays_in_the_moment_and_nobody_fades(self):
        self.change(self.tom.id, tier="associate")
        before = self.state().date
        for _ in range(8):
            self.who("Tomorrow after supper, then?", to=self.mara.id)
            self.assertNotIn("moves on", self.model.prompts[-1][0][-1]["content"])
        st = self.state()
        self.assertEqual((st.cast[self.tom.id].presence, st.cast[self.tom.id].quiet, st.date), ("present", 0, before))

    def test_a_reply_of_only_a_name_tag_is_written_once_more(self):
        # #181: on a campaign with no history the character's writer sometimes stops after "[Old Tom]".
        self.model.takes = [["[Old Tom]"], ['[Old Tom] "Aye, thick as wool."']]
        out = self.turn("Strange fog tonight.", to=self.tom.id)
        self.assertEqual([e["retry"] for e in out if "retry" in e], [{"empty": True}])
        self.assertEqual(out[-1]["voice"], self.tom.id)
        self.assertIn("thick as wool", out[-1]["text"])
        self.assertEqual(self.last().provenance["retry"], {"raw": "[Old Tom]", "empty": True})
        self.model.takes = [[""], ["Fog rolls in."]]                              # the narrator's too
        self.assertIn("Fog", self.turn("I wait.", to="all")[-1]["text"])
        calls = len(self.model.prompts)
        self.model.takes = [["[Old Tom]"], ["[Old Tom]\n"], ['[Old Tom] "Never asked."']]
        self.assertEqual(self.turn("Well?", to=self.tom.id)[-1], {"error": service.EMPTY_NARRATION})   # twice: it fails
        self.assertEqual(len(self.model.prompts) - calls, 2)
        for bare in ("[Old Tom", "[Old Tom] *", "[Old Tom]:\n\n"):                 # a piece of a tag
            self.model.takes = [[bare], ['[Old Tom] "Aye, thick as wool."']]
            out = self.turn("Well?", to=self.tom.id)
            self.assertEqual((sum("retry" in e for e in out), out[-1].get("voice")), (1, self.tom.id), bare)
        self.model.takes = []

    def test_a_copy_after_an_empty_take_still_gets_its_own_retry(self):
        line = "the gulls wheel over the grey water and cry out for the boats that never came home again"
        self.model.takes = [[f'[Old Tom] "Aye, {line}."']]
        self.turn("Well?", to=self.tom.id)
        self.model.takes = [["[Old Tom]"], [f'[Old Tom] "Aye, {line}."'], ['[Old Tom] "Thick as wool tonight."']]
        out = self.turn("And now?", to=self.tom.id)
        self.assertEqual([sorted(e["retry"]) for e in out if "retry" in e], [["empty"], ["copied"]])
        self.assertIn("Thick as wool", out[-1]["text"])
        self.assertEqual(sorted(self.last().provenance["retry"]), ["copied", "empty", "raw"])
        self.model.takes = []

    def test_another_take_follows_it(self):
        self.who("Well?", to=self.mara.id)
        self.assertEqual(self.who("", retake=True), self.mara.id)                  # as it was
        self.model.tokens = ['[Old Tom] "Hm."']
        self.assertEqual(self.who("", retake=True, to=self.tom.id), self.tom.id)
        self.assertEqual(self.last().payload["segments"][0]["member_id"], self.tom.id)
        self.model.tokens = ["Fog rolls in."]
        self.assertEqual(self.who("", retake=True, to="all"), "")
        self.assertEqual(self.who("", retake=True), "")
        with self.assertRaises(Refused):
            self.turn("", retake=True, to="nobody")


class Api(ApiBase):
    def test_to_over_http(self):
        cid, *_ = self.start()
        cast = self.c.get(f"{self.base}/campaigns/{cid}").json()["state"]["cast"]
        here = [m for m in cast.values() if m["presence"] == "present" and m["role"] != "player"]
        away = [m for m in cast.values() if m["presence"] != "present"]
        turn = f"/campaigns/{cid}/turn"
        self.model.tokens = [f'[{here[0]["display_name"]}] "Aye."']
        done = events(self.post(turn, {"input": "Well?", "to": here[0]["id"]}, 200).text)[-1][1]
        self.assertEqual(done["voice"], here[0]["id"])
        self.assertEqual(self.post(f"/campaigns/{cid}/preview", {"input": "Well?", "to": here[0]["id"]}, 200).json()["voice"],
                         here[0]["id"])
        for body, why in (({"input": "Well?", "to": "nobody"}, "that id"),
                          ({"input": "Well?", "to": here[0]["id"], "mode": "narrate"}, "narrate or core"),
                          ({"retake": True, "to": "nobody"}, "that id"),
                          *((({"input": "Well?", "to": away[0]["id"]}, "isn't in the scene"),) if away else ())):
            self.assertIn(why, self.post(turn, body, 400).json()["detail"], body)
        self.assertEqual(self.post(turn, {"input": "Well?", "to": "nobody", "view": "player"}, 400).json()["detail"],
                         service.CANT_ANSWER)
        self.model.tokens = ["Fog."]
        self.assertEqual(events(self.post(turn, {"retake": True, "to": "all"}, 200).text)[-1][1]["voice"], "")

    def test_a_retake_is_judged_on_the_scene_before_the_turn(self):
        cid, *_ = self.start()
        cast = self.c.get(f"{self.base}/campaigns/{cid}").json()["state"]["cast"]
        here = next(m for m in cast.values() if m["presence"] == "present" and m["role"] != "player")
        turn = f"/campaigns/{cid}/turn"
        self.model.tokens = [f'{here["display_name"]} walks off into the fog.']
        self.model.extract = json.dumps({"left": [here["display_name"]]})        # the take had them leave
        self.post(turn, {"input": "Well?", "to": "all"}, 200)
        now = self.c.get(f"{self.base}/campaigns/{cid}").json()["state"]["cast"][here["id"]]
        self.assertNotEqual(now["presence"], "present")
        self.assertIn("isn't in the scene", self.post(turn, {"input": "Well?", "to": here["id"]}, 400).json()["detail"])
        self.model.tokens = [f'[{here["display_name"]}] "Aye."']
        self.model.extract = "{}"
        done = events(self.post(turn, {"retake": True, "to": here["id"]}, 200).text)[-1][1]   # they were there then
        self.assertEqual(done["voice"], here["id"])
