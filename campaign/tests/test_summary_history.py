"""Summary history and rebuilding memory (WHIMSY_PARITY_PLAN.md S-13; Whimsy #103, #102): the
summary a fold, rebuild or restore replaces is kept and can be put back, and a campaign's memory
can be made again from its event log, as one revision.

    .venv/bin/python -m unittest campaign.tests.test_summary_history
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import unittest
from unittest import mock

from campaign import memory as cm
from campaign import service
from campaign.jobs import MemoryJobs, YieldingModel
from campaign.models import MemberNote, SceneChange, SummaryVersion
from campaign.ports import Refused, RevisionClash
from campaign.tests.test_api import ApiBase
from campaign.tests.test_narrator import TurnsBase
from campaign.tests.test_state_memory import _state

FOLD = "- Wren talked with Mara Vell.\nWhere things stand: Wren is on the pier."


class History(unittest.TestCase):
    def test_the_last_five_replaced_summaries_are_kept(self):
        st, _ = _state()
        cm.keep_summary(st, "fold")                                         # nothing yet: nothing kept
        self.assertEqual(st.summary_history, [])
        for i in range(7):
            st.session_summary, st.summary_through = f"- summary {i}", i
            cm.keep_summary(st, "fold")
        self.assertEqual([v.summary for v in st.summary_history], [f"- summary {i}" for i in range(2, 7)])

    def test_a_restore_puts_one_back_and_keeps_the_one_it_replaces(self):
        st, _ = _state()
        st.summary_history = [SummaryVersion(summary="- old", through=4), SummaryVersion(summary="- older", through=2)]
        st.session_summary, st.summary_through = "- bad", 9
        v = cm.restore_summary(st, 0)
        self.assertEqual((v.summary, st.session_summary, st.summary_through), ("- old", "- old", 4))
        self.assertEqual([(x.summary, x.source) for x in st.summary_history], [("- older", "fold"), ("- bad", "restore")])
        with self.assertRaises(IndexError):
            cm.restore_summary(st, 5)
        with self.assertRaises(IndexError):
            cm.restore_summary(st, -1)

    def test_a_fold_keeps_the_summary_it_replaces(self):
        st, _ = _state()
        st.session_summary = "- before"
        fold = cm.Fold(summary="- after", through=4, start=0)
        self.assertTrue(cm.apply_fold(st, fold))
        self.assertEqual([(v.summary, v.source) for v in st.summary_history], [("- before", "fold")])


class Routes(ApiBase):
    def setup_summaries(self):
        cid, *_ = self.start()
        t = self.tenant()
        st = t.campaigns.load_state(cid)
        st.session_summary, st.summary_through = "- now", 3
        st.summary_history = [SummaryVersion(summary="- then", through=1)]
        t.campaigns.commit(cid, [], st, st.state_revision)
        return cid

    def tenant(self):
        from campaign.files import open_tenant
        return open_tenant(self.root, "local")

    def test_list_restore_and_undo(self):
        cid = self.setup_summaries()
        got = self.c.get(f"{self.base}/campaigns/{cid}/summaries").json()
        self.assertEqual(got["current"], {"summary": "- now", "through": 3})
        self.assertEqual([(h["index"], h["summary"]) for h in got["history"]], [(0, "- then")])
        out = self.post(f"/campaigns/{cid}/summaries/0/restore", {}, 200).json()
        self.assertEqual(out["through"], 1)
        st = self.tenant().campaigns.load_state(cid)
        self.assertEqual((st.session_summary, [v.summary for v in st.summary_history]), ("- then", ["- now"]))
        self.assertEqual(self.tenant().campaigns.read_events(cid)[-1].type, "summary_restored")
        self.post(f"/campaigns/{cid}/summaries/0/restore", {}, 200)            # and back
        self.assertEqual(self.tenant().campaigns.load_state(cid).session_summary, "- now")
        self.post(f"/campaigns/{cid}/summaries/7/restore", {}, 404)
        self.post(f"/campaigns/{cid}/summaries/0/restore", {"expected_revision": 1}, 409)

    def test_a_restore_stops_a_running_fold(self):
        cid = self.setup_summaries()
        k = YieldingModel(self.model, "campaign-mem-x")
        self.jobs.running[f"local:{cid}"], self.jobs.yields[f"local:{cid}"] = k, 2
        self.post(f"/campaigns/{cid}/summaries/0/restore", {}, 200)
        self.assertTrue(k.cancelled)

    def test_the_rebuild_route_reports_and_writes(self):
        cid = self.setup_summaries()
        self.model.fold_answer = FOLD
        dry = self.post(f"/campaigns/{cid}/memory/rebuild", {"dry_run": True}, 200).json()
        self.assertFalse(dry["written"])
        self.assertEqual(dry["summary"]["before"]["through"], 3)
        self.assertEqual(self.tenant().campaigns.load_state(cid).session_summary, "- now")
        self.post(f"/campaigns/{cid}/memory/rebuild", {}, 400)               # nothing to fold: covers less
        out = self.post(f"/campaigns/{cid}/memory/rebuild", {"force": True}, 200).json()
        self.assertTrue(out["written"])
        st = self.tenant().campaigns.load_state(cid)
        self.assertEqual((st.session_summary, st.summary_history[-1].summary, st.summary_history[-1].source),
                         ("", "- now", "rebuild"))


class Rebuild(TurnsBase):
    def play(self, n, scene_at=None):
        """`n` turns, each followed by the memory job, as the server runs them."""
        self.model.fold_answer = FOLD
        self.model.extract = "{}"

        async def go():
            jobs = MemoryJobs(abort_delays=())
            for i in range(n):
                if i == scene_at:
                    service.change_scene(self.t, self.cid, SceneChange(location="The lighthouse"))
                self.model.tokens = [f'[Mara Vell] "Turn {i} is here."']
                [x async for x in service.turn(self.t, self.model, self.cid, f"I do thing {i}.", jobs=jobs)]
                await asyncio.gather(*jobs.tasks)
        asyncio.run(go())
        return self.t.campaigns.load_state(self.cid)

    @staticmethod
    def fields(st):
        return {"summary": st.session_summary, "through": st.summary_through,
                "memories": {m: [n.text for n in ns] for m, ns in st.memories.items()},
                "notes_through": st.notes_through,
                "scenes": [(r.scene, r.location, r.from_seq, r.through_seq, r.present, r.text) for r in st.scene_records]}

    def rebuild(self, **kw):
        return asyncio.run(service.rebuild_memory(self.t, self.model, self.cid, 8192, **kw))

    def test_a_rebuild_of_a_played_campaign_gives_what_the_memory_job_did(self):
        played = self.play(16, scene_at=3)
        self.assertGreater(played.summary_through, 0)                        # the job folded,
        self.assertTrue(played.scene_records)                                # and recorded the scene
        out = self.rebuild()
        self.assertTrue(out["written"])
        rebuilt = self.t.campaigns.load_state(self.cid)
        self.assertEqual(self.fields(rebuilt), self.fields(played))
        self.assertEqual(rebuilt.state_revision, played.state_revision + 1)
        ev = self.t.campaigns.read_events(self.cid)[-1]
        self.assertEqual((ev.type, ev.provenance["rebuilt"]), ("memory_folded", "memory/rebuild"))

    def test_a_rebuild_keeps_hand_notes_and_replaces_the_rest(self):
        self.play(14)
        st = self.t.campaigns.load_state(self.cid)
        m = self.mara.id
        st.memories = {m: [MemberNote(text="Mine: Mara owes the sea.", origin="user"), MemberNote(text="old auto note")]}
        st.session_summary = "Narration: [Mara Vell] broken story text"
        self.t.campaigns.commit(self.cid, [], st, st.state_revision)
        self.rebuild()
        after = self.t.campaigns.load_state(self.cid)
        texts = [n.text for n in after.memories[m]]
        self.assertEqual(texts[0], "Mine: Mara owes the sea.")
        self.assertNotIn("old auto note", texts)
        self.assertIn("Wren talked with Mara Vell.", texts)
        self.assertNotIn("broken story text", after.session_summary)
        self.assertEqual((after.summary_history[-1].summary, after.summary_history[-1].source),
                         ("Narration: [Mara Vell] broken story text", "rebuild"))
        self.assertTrue(all(v.source != "fold" or v.summary != after.session_summary for v in after.summary_history))

    def test_the_rebuilds_own_folds_dont_go_into_the_history(self):
        st = self.play(20)                                                   # two folds
        st.summary_history = []
        evs = self.t.campaigns.read_timeline(self.cid)
        new = asyncio.run(cm.rebuild(self.model, st, evs, self.player, 8192, say=lambda m: None))
        self.assertEqual(sum(e.type == "memory_folded" for e in evs), 2)
        self.assertEqual(new.summary_history, [])

    def test_a_dry_run_writes_nothing(self):
        before = self.play(14)
        out = self.rebuild(dry_run=True)
        self.assertFalse(out["written"])
        self.assertEqual(self.t.campaigns.load_state(self.cid).state_revision, before.state_revision)

    def test_a_rebuild_that_covers_less_is_refused_unless_forced(self):
        before = self.play(14)
        self.model.fold_answer = ""                                          # every fold fails
        with self.assertRaises(Refused):
            self.rebuild()
        self.assertEqual(self.t.campaigns.load_state(self.cid).state_revision, before.state_revision)
        self.rebuild(force=True)
        self.assertEqual(self.t.campaigns.load_state(self.cid).summary_through, 0)

    def test_a_campaign_that_changed_meanwhile_is_not_overwritten(self):
        self.play(14)
        real = cm.rebuild

        async def busy(*a, **kw):
            out = await real(*a, **kw)
            service.change_scene(self.t, self.cid, SceneChange(date="Dusk"))  # a GM's change meanwhile
            return out
        with mock.patch.object(cm, "rebuild", busy):
            with self.assertRaises(RevisionClash):
                self.rebuild()
        self.assertEqual(self.t.campaigns.load_state(self.cid).date, "Dusk")


class Cli(unittest.TestCase):
    def test_the_command_asks_the_server(self):
        sent = {}

        class Answer:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"written": False}).encode()

        def urlopen(req):
            sent.update(url=req.full_url, body=json.loads(req.data))
            return Answer()
        out = io.StringIO()
        with mock.patch("urllib.request.urlopen", urlopen), contextlib.redirect_stdout(out):
            self.assertEqual(cm._main(["rebuild", "c-1", "--url", "http://ne:7866", "--dry-run"]), 0)
        self.assertIn('"written": false', out.getvalue())
        self.assertEqual(sent["url"], "http://ne:7866/api/v1/projects/local/campaigns/c-1/memory/rebuild")
        self.assertEqual(sent["body"], {"dry_run": True, "force": False})


if __name__ == "__main__":
    unittest.main()
