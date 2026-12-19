"""Finished scenes get records (WHIMSY_PARITY_PLAN.md S-11; Whimsy #99, #114): a few notes per
finished scene, written once by the memory job, and a core AI who didn't see the whole story gets
only the records of the scenes they were in. Ported from Whimsy's tests/test_scene_records.py.

    .venv/bin/python -m unittest campaign.tests.test_scene_records
"""
from __future__ import annotations

import asyncio
import unittest

from campaign import memory as cm
from campaign import service
from campaign.jobs import MemoryJobs
from campaign.models import Event, SceneRecord
from campaign.tests.test_narrator import WREN, TurnsBase
from campaign.tests.test_state_memory import _state


def ev(seq, type_, text="", present=(), **payload):
    return Event(seq=seq, type=type_, payload={"text": text, "present": list(present), **payload})


def three_scenes():
    return [ev(1, "player_action", "I board the ferry."),
            ev(2, "narration", "Tom rings the bell as the ferry leaves.", present=["tom"]),
            ev(3, "scene_changed", scene=2, location="The pier", date="Dusk"),
            ev(4, "player_action", "I ask Mara about the debt."),
            ev(5, "narration", "Mara says the sea is owed a lantern.", present=["mara"]),
            ev(6, "scene_changed", scene=3, location="The vault", date="Night"),
            ev(7, "narration", "The vault door groans.", present=["mara"])]


class Notes:
    def __init__(self, answer="- Wren rode the ferry with Old Tom.\n- Old Tom rang the bell."):
        self.answer, self.prompts = answer, []

    async def generate_answer_full(self, prompt, params):
        self.prompts.append(prompt)
        return self.answer, False

    async def generate_answer(self, prompt, params):
        return "NONE"


class Records(unittest.TestCase):
    def test_finished_scenes_are_found_with_their_place(self):
        st, _ = _state()
        scenes = cm.finished_scenes(st, three_scenes())
        self.assertEqual([(s.scene, s.location, [e.seq for e in s.turns]) for s in scenes],
                         [(1, "", [1, 2]), (2, "The pier", [4, 5])])

    def test_recorded_scenes_are_not_found_again(self):
        st, _ = _state()
        evs = three_scenes()
        st.scene_records = [SceneRecord(scene=1, event_id=cm.finished_scenes(st, evs)[0].closer.id)]
        self.assertEqual([s.scene for s in cm.finished_scenes(st, evs)], [2])

    def test_a_scene_record_is_notes_from_its_turns(self):
        st, _ = _state()
        fs = cm.finished_scenes(st, three_scenes())[1]
        fake = Notes("1. Mara told Wren the sea is owed a lantern\n* Wren asked about the debt\n- x\n- y\n- z")
        rec = asyncio.run(cm.scene_record(fake, fs, st, WREN, 8192))
        self.assertEqual(rec.text.splitlines(), ["- Mara told Wren the sea is owed a lantern",
                                                 "- Wren asked about the debt", "- x", "- y"])
        self.assertEqual((rec.scene, rec.location, rec.from_seq, rec.through_seq), (2, "The pier", 4, 5))
        self.assertEqual((rec.present, rec.event_id), (["mara"], fs.closer.id))
        self.assertIn("The scene: The pier, Dusk.", fake.prompts[0])
        self.assertIn("Mara says the sea is owed", fake.prompts[0])

    def test_a_cut_off_last_note_is_dropped(self):
        st, _ = _state()
        fs = cm.finished_scenes(st, three_scenes())[1]
        rec = asyncio.run(cm.scene_record(Notes("- Mara spoke of the debt.\n- Wren listened.\n- Then she clearly intrigu"),
                                          fs, st, WREN, 8192))
        self.assertEqual(rec.text, "- Mara spoke of the debt.\n- Wren listened.")

    def test_a_story_shaped_record_is_refused(self):
        st, _ = _state()
        fs = cm.finished_scenes(st, three_scenes())[0]
        self.assertIsNone(asyncio.run(cm.scene_record(Notes('[Old Tom] Tom rings it again.\n[Old Tom] "All aboard!"'),
                                                      fs, st, WREN, 8192)))

    def test_scenes_seen_are_only_those_on_the_timeline_they_were_in(self):
        st, _ = _state()
        evs = three_scenes()
        a, b = cm.finished_scenes(st, evs)
        st.scene_records = [SceneRecord(scene=1, location="The ferry", present=["tom"], text="- ferry", event_id=a.closer.id),
                            SceneRecord(scene=2, present=["mara"], text="- debt", event_id=b.closer.id),
                            SceneRecord(scene=9, present=["mara"], text="- undone", event_id="gone")]
        self.assertEqual(cm.scenes_seen(st, evs, "mara"), [("scene:2", "Scene 2, which you were in:\n- debt")])
        self.assertEqual(cm.scenes_seen(st, evs, "tom"), [("scene:1", "Scene 1 (The ferry), which you were in:\n- ferry")])
        self.assertEqual(len(cm.scenes_seen(st, evs, "old-mara", also=("mara",))), 1)    # merged into her


class Job(TurnsBase):
    def play_two_scenes(self):
        st = self.t.campaigns.load_state(self.cid)
        evs = [ev(0, "player_action", "I board the ferry."),
               ev(0, "narration", "Old Tom rings the bell.", present=["tom"]),
               ev(0, "scene_changed", scene=2, location="The pier", date="Dusk"),
               ev(0, "narration", "Mara waits on the pier.", present=["mara"])]
        return self.t.campaigns.commit(self.cid, evs, st, st.state_revision)

    def test_the_memory_job_records_finished_scenes_once(self):
        self.play_two_scenes()
        asyncio.run(MemoryJobs().fold(self.t, Notes(), self.cid, 8192))
        after = self.t.campaigns.load_state(self.cid)
        self.assertEqual([r.text for r in after.scene_records], ["- Wren rode the ferry with Old Tom.\n- Old Tom rang the bell."])
        self.assertEqual(after.scene_records[0].present, ["tom"])
        last = self.t.campaigns.read_events(self.cid)[-1]
        self.assertEqual((last.type, last.payload["scenes"][0]["scene"]), ("scene_recorded", 1))
        asyncio.run(MemoryJobs().fold(self.t, Notes(), self.cid, 8192))      # not written twice
        self.assertEqual(len(self.t.campaigns.load_state(self.cid).scene_records), 1)

    def test_a_scene_rolled_back_while_it_was_recorded_is_not_stored(self):
        self.play_two_scenes()

        class Rolls(Notes):
            async def generate_answer_full(inner, prompt, params):
                service.rollback(self.t, self.cid, 1)
                return await Notes.generate_answer_full(inner, prompt, params)
        asyncio.run(MemoryJobs().fold(self.t, Rolls(), self.cid, 8192))
        self.assertEqual(self.t.campaigns.load_state(self.cid).scene_records, [])
        self.assertNotIn("scene_recorded", [e.type for e in self.t.campaigns.read_events(self.cid)])

    def test_a_turn_survives_a_scene_record_saved_while_it_was_written(self):
        from campaign.tests.test_state_memory import Hooked
        st = self.play_two_scenes()
        closer = [e for e in self.t.campaigns.read_events(self.cid) if e.type == "scene_changed"][-1]

        def record():
            s = self.t.campaigns.load_state(self.cid)
            s.scene_records = [SceneRecord(scene=1, present=["tom"], text="- ferry", event_id=closer.id)]
            self.t.campaigns.commit(self.cid, [Event(type="scene_recorded", source="model")], s, s.state_revision)
        self.model = Hooked(record)
        self.model.tokens = ["Gulls cry."]
        done = self.turn("I wait.")[-1]
        self.assertTrue(done["done"])
        self.assertEqual(done["revision"], st.state_revision + 2)
        self.assertEqual(len(self.t.campaigns.load_state(self.cid).scene_records), 1)    # the record's, kept

    def test_a_state_saved_before_scene_records_loads(self):
        from campaign.models import WorldState
        self.assertEqual(WorldState.model_validate({"location": "The pier"}).scene_records, [])


if __name__ == "__main__":
    unittest.main()
