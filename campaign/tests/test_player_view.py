"""A player's own view of a campaign (#35, PLAYER_VIEW_PLAN.md S-1, S-2).

    .venv/bin/python -m unittest campaign.tests.test_player_view -v
"""
from __future__ import annotations

import unittest

from campaign import scene_limits, service
from campaign.models import Person, SceneChange
from campaign.ports import NotFound
from campaign.tests.test_api import ApiBase, events
from campaign.tests.test_narrator import TurnsBase

KEYS = {"campaign", "world", "scene", "cast", "me", "knows", "inventory", "events", "beats"}


class ViewBase(TurnsBase):
    """Lantern Harbor with Mara in the opening scene and Old Tom an absent storyline member, a person with a
    note, a scenario button and a portrait on Mara."""

    def setUp(self):
        super().setUp()
        self.mara = self.t.catalog.templates.save(self.mara.model_copy(update={"image": "mara.png"}))
        self.sc = self.t.catalog.scenarios.save(self.sc.model_copy(update={
            "members": [self.mara.id, self.tom.id],
            "people": [Person(name="Ada Pike", relation="the ferryman's wife", about="She sank the Grey Gull.")],
            "scene_beats": [{"label": "The wreck", "direction": "Reveal that Tom sank the Grey Gull."}]}))
        self.cid = service.start(self.t, self.world.id, self.player.id, self.sc.id).campaign.id

    def view(self):
        return service.player_view(self.t, self.cid)


class PlayerView(ViewBase):
    def test_only_the_named_fields(self):
        v = self.view()
        self.assertEqual(set(v), KEYS)
        self.assertEqual(v["campaign"], {"id": self.cid, "name": service.load(self.t, self.cid).campaign.name})
        self.assertEqual(v["world"], {"name": "Lantern Harbor"})
        self.assertEqual(v["scene"], {"number": 1, "location": "The pier", "date": "Spring", "on": ""})
        for m in v["cast"]:
            self.assertEqual(set(m), {"id", "display_name", "presence", "portrait"})

    def test_the_cast_is_who_is_here_without_the_player(self):
        self.assertEqual(self.view()["cast"], [{"id": self.mara.id, "display_name": "Mara Vell",
                                                "presence": "present", "portrait": True}])

    def test_an_absent_storyline_member_and_a_persons_note_stay_hidden_until_they_come(self):
        full = str(service.view(self.t, self.cid))
        self.assertIn("Old Tom", full)                                  # the author's view has him
        self.assertNotIn("Old Tom", str(self.view()["cast"]))
        self.assertNotIn("Grey Gull", str(self.view()))
        service.change_scene(self.t, self.cid, SceneChange(location="The pier", present=[self.mara.id, self.tom.id]))
        self.assertIn("Old Tom", [m["display_name"] for m in self.view()["cast"]])

    def test_only_the_built_in_scene_buttons(self):
        self.assertEqual(self.view()["beats"], scene_limits.beats(None))
        self.assertNotIn("Grey Gull", str(self.view()["beats"]))
        self.assertIn("Reveal that Tom", str(service.view(self.t, self.cid)["beats"]))

    def test_me_without_secrets_or_settings(self):
        me = self.view()["me"]
        self.assertEqual(me["name"], "Wren")
        for k in ("secrets", "control", "guard", "extra", "project_id", "seed_id", "groups"):
            self.assertNotIn(k, me)
        self.assertNotIn("sister drowned", str(self.view()))

    def test_knows_only_what_the_player_knows(self):
        titles = [k["title"] for k in self.view()["knows"]]
        self.assertIn("The pier", titles)
        self.assertNotIn("The debt", titles)
        self.assertNotIn("The vault", titles)
        for k in self.view()["knows"]:
            self.assertEqual(set(k), {"title", "content"})

    def test_events_are_the_story_with_segments_cut_to_speaker_and_text(self):
        self.model.tokens = ["The fog thickens.\n\n[Mara Vell] \"Lantern's out again.\""]
        self.turn("I look at the lantern.")
        evs = self.view()["events"]
        self.assertIn("narration", [e["type"] for e in evs])
        segs = [s for e in evs for s in e["segments"]]
        self.assertTrue(segs)
        for s in segs:
            self.assertEqual(set(s), {"speaker", "text"})
        self.assertNotIn("state_update", [e["type"] for e in evs])

    def test_what_the_player_learned_from_someone_stays_known_after_they_leave(self):
        from campaign.models import LoreEntry
        self.t.catalog.templates.save(self.mara.model_copy(update={"lore": [
            LoreEntry(id="lamp", name="Her lamp", keys=["lamp"], content="Brass, and older than the town.")]}))
        self.assertIn("Her lamp", [k["title"] for k in self.view()["knows"]])
        service.change_scene(self.t, self.cid, SceneChange(location="The pier", present=[]))
        self.assertNotIn("Mara Vell", str(self.view()["cast"]))
        self.assertIn("Her lamp", [k["title"] for k in self.view()["knows"]])

    def test_unknown_campaign(self):
        with self.assertRaises(NotFound):
            service.player_view(self.t, "nope")


class Route(ApiBase):
    def test_served_and_404(self):
        cid, mara, *_ = self.start()
        r = self.c.get(f"{self.base}/campaigns/{cid}/player-view")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(set(r.json()), KEYS)
        self.assertEqual([m["display_name"] for m in r.json()["cast"]], ["Mara Vell"])
        self.assertEqual(self.c.get(self.base + "/campaigns/nope/player-view").status_code, 404)


DONE_KEYS = {"done", "pending", "voice", "text", "segments", "revision", "scene", "location", "date", "on", "cast"}


class PlayerTurn(ApiBase):
    """S-2: `view: "player"` on a turn."""

    def setUp(self):
        super().setUp()
        self.cid, self.mara, *_ = self.start()
        self.model.tokens = ["The fog thickens.\n\n[Mara Vell] \"Lantern's out again.\""]

    def play(self, status=200, **body):
        r = self.post(f"/campaigns/{self.cid}/turn", {"input": "I look at the lantern.", **body}, status)
        return events(r.text) if status == 200 else r

    def test_the_players_done_has_only_its_keys(self):
        done = self.play(view="player")[-1]
        self.assertEqual(done[0], "done")
        self.assertEqual(set(done[1]), DONE_KEYS)
        self.assertEqual([m["display_name"] for m in done[1]["cast"]], ["Mara Vell"])
        for seg in done[1]["segments"]:
            self.assertEqual(set(seg), {"speaker", "text"})
        self.assertEqual(done[1]["voice"], "")

    def test_no_update_reaches_the_player(self):
        got = [e for e, _ in self.play(view="player", changes_after=True)]
        self.assertIn("done", got)
        self.assertNotIn("update", got)
        self.assertIn("update", [e for e, _ in self.play(changes_after=True)])       # the GM's still has it

    def test_a_model_failure_is_told_in_general_words(self):
        self.model.fail = RuntimeError("kobold at 10.0.0.5 said: SECRET backend detail")
        ev, data = self.play(view="player")[-1]
        self.assertEqual((ev, data), ("error", {"error": service.PLAYER_ERROR}))
        ev, data = self.play()[-1]
        self.assertIn("SECRET backend detail", data["error"])                       # the GM's keeps the reason

    def test_the_players_own_errors_stay_as_they_are(self):
        self.assertEqual(service.player_error(service.TURN_MOVED_ON), service.TURN_MOVED_ON)
        self.assertEqual(service.player_error(service.EMPTY_NARRATION), service.EMPTY_NARRATION)
        self.assertEqual(service.player_error("Mara owes the sea"), service.PLAYER_ERROR)
        self.model.tokens = [""]
        self.assertEqual(self.play(view="player")[-1], ("error", {"error": service.EMPTY_NARRATION}))

    def test_a_players_turn_streams_no_live_text(self):
        got = [e for e, _ in self.play(view="player")]
        self.assertNotIn("text", got)
        self.assertEqual(got[-1], "done")
        self.assertIn("text", [e for e, _ in self.play()])                              # the GM's still streams

    def test_a_failure_shaping_the_players_done_is_an_error_not_a_broken_stream(self):
        from campaign import api as api_mod
        import asyncio

        async def items():
            yield {"done": True, "voice": "", "text": "x", "segments": []}

        def broken(done):
            raise RuntimeError("SECRET the campaign is gone")

        async def collect():
            return "".join([x async for x in api_mod.turn_stream(items(), player=broken)])
        self.assertEqual(events(asyncio.run(collect())), [("error", {"error": service.PLAYER_ERROR})])

    def test_a_retry_tells_the_player_nothing_but_to_start_again(self):
        from campaign import api as api_mod

        async def items():
            yield {"retry": {"copied": "the whole of an earlier narration"}}
            yield {"done": True, "voice": "", "text": "x", "segments": []}

        async def collect(**kw):
            return "".join([x async for x in api_mod.turn_stream(items(), **kw)])
        import asyncio
        got = events(asyncio.run(collect(player=lambda d: {"done": True})))
        self.assertEqual(got, [("retry", {}), ("done", {"done": True})])
        got = events(asyncio.run(collect(player=lambda d: {"done": True}, live_text=False)))
        self.assertEqual(got, [("done", {"done": True})])                               # no text, nothing to clear
        self.assertIn("earlier narration", asyncio.run(collect()))

    def test_drafts_retakes_and_other_views_are_refused(self):
        self.play(400, view="player", draft=True)
        self.play()
        self.play(400, view="player", retake=True, input="")
        self.play(400, view="gm")

    def test_a_turn_without_view_is_unchanged(self):
        done = self.play()[-1][1]
        self.assertIn("cast", done)
        self.assertIsInstance(done["cast"], dict)
        self.assertIn("suggestions", done)
        self.assertIn("changes", done)
        self.assertEqual([s["member_id"] for s in done["segments"]][-1], self.mara["id"])
        self.assertEqual(set(done), {"done", "pending", "voice", "text", "segments", "tidied", "revision", "present",
                                     "changes", "scene", "location", "date", "on", "suggestions", "cast", "note", "retake"})

    def test_a_core_ais_voice_is_their_name(self):
        from campaign.files import open_tenant
        parts = service.load(open_tenant(self.root, "local"), self.cid)
        got = service.player_done({"voice": self.mara["id"], "text": "x", "segments": []}, parts)
        self.assertEqual(got["voice"], "Mara Vell")


class PlayerWrite(ApiBase):
    """#156: `view: "player"` on Write for me."""

    def setUp(self):
        super().setUp()
        mara, tom, world, _, sc = self.world()
        player = self.post("/players", {"name": "Wren", "control": {"actions": True, "words": True,
                                                                     "thoughts": True}}, 201).json()
        self.cid = self.post("/campaigns", {"world_id": world["id"], "player_id": player["id"],
                                            "scenario_id": sc["id"]}, 201).json()["campaign"]["id"]
        self.model.tokens = ["I step closer to the lantern and look up at the glass."]

    def write(self, status=200, **body):
        r = self.post(f"/campaigns/{self.cid}/write", {"input": "", **body}, status)
        return events(r.text) if status == 200 else r

    def test_it_still_streams_and_ends_in_the_text(self):
        got = self.write(view="player")
        self.assertIn("text", [e for e, _ in got])
        self.assertEqual(got[-1][0], "done")
        self.assertIn("lantern", got[-1][1]["text"])

    def test_a_model_failure_is_an_error_in_either_form(self):
        self.model.fail = RuntimeError("kobold at 10.0.0.5: SECRET detail")
        self.assertEqual(self.write(view="player")[-1], ("error", {"error": service.WRITE_PLAYER_ERROR}))
        ev, data = self.write()[-1]                                        # was a broken stream
        self.assertEqual(ev, "error")
        self.assertIn("SECRET detail", data["error"])

    def test_its_own_fixed_message_stays(self):
        self.assertEqual(service.player_error(service.ASSIST_ECHO, service.WRITE_PLAYER_ERROR), service.ASSIST_ECHO)

    def test_another_view_is_refused(self):
        self.write(400, view="gm")


if __name__ == "__main__":
    unittest.main()
