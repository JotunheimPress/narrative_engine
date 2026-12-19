"""The quest ledger bridge: a recorded outcome reaches the story.

The engine's ledger lived only in SQLite; the narrator learned of a finished quest
only if the rolling summary happened to keep it. Now the engine calls the app's
`on_outcome` hook once per outcome, and the app copies it into the session's
quest log (shown to the narrator) and the questgiver's memory.
"""
import os
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("RHAPSODE_DB", ":memory:")

from models.schema import Character, Message, Persona, QuestRecord, Scenario, StorySession  # noqa: E402
from rhapsode.api import EngineDeps, build_router  # noqa: E402
from rhapsode.models import Arc, LedgerEntry, Objective, Quest, QuestOutcome  # noqa: E402
from rhapsode.store import Store  # noqa: E402
from services import prompt_builder, quests  # noqa: E402
from .test_api import make_session  # noqa: E402


def _arc(character_id="char-mira", title="The Drowned Bell", beat=1):
    arc = Arc(npc_id=f"npc.{character_id}", character_id=character_id, session_id="s1",
              seed=1, current_beat=beat)
    arc.quests[str(beat)] = [Quest(
        arc_id=arc.arc_id, beat=beat, title=title, hook="Find it.", completion="Done.",
        failure="No.", objectives=[Objective(verb="talk", target="npc.char-hale", count=1,
                                             location="loc.fen")])]
    return arc


class HookTest(unittest.TestCase):
    def setUp(self):
        self.sessions = {"s1": make_session("s1")}
        self.saved, self.calls = [], []
        self.store = Store(":memory:")

        async def load(sid):
            return self.sessions[sid]

        async def save(s):
            self.saved.append(s.id)

        async def on_outcome(session, arc, quest, entry):
            self.calls.append((session.id, arc.arc_id, quest.title, entry.outcome))

        app = FastAPI()
        app.include_router(build_router(EngineDeps(
            load_session=load, save_session=save, kobold_url=lambda: "http://x",
            store=self.store, on_outcome=on_outcome)))
        self.client = TestClient(app)

    def tearDown(self):
        self.store.close()

    def test_called_once_per_outcome_and_the_session_is_saved(self):
        arc = _arc()
        self.store.save_arc(arc)
        qid = arc.quests["1"][0].quest_id
        url = f"/api/sessions/s1/arcs/{arc.arc_id}/events"
        r = self.client.post(url, json={"quest_id": qid, "outcome": "completed"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.calls, [("s1", arc.arc_id, "The Drowned Bell", QuestOutcome.COMPLETED)])
        self.assertIn("s1", self.saved)
        again = self.client.post(url, json={"quest_id": qid, "outcome": "completed"})
        self.assertEqual(again.status_code, 409)
        self.assertEqual(len(self.calls), 1)


def _story():
    mira = Character(id="char-mira", name="Mira")
    sc = Scenario(characters=[mira, Character(name="Wren", is_player=True)])
    return StorySession(scenario=sc, persona=Persona(name="Wren"),
                        messages=[Message(role="narrator", content="The fen is quiet.")])


class RecordTest(unittest.TestCase):
    def test_outcome_goes_to_the_log_and_the_questgivers_memory_once(self):
        s, arc = _story(), _arc()
        quest = arc.quests["1"][0]
        entry = LedgerEntry(beat=1, quest_id=quest.quest_id, outcome=QuestOutcome.COMPLETED,
                            summary="Wren pulled the bell from the drowned chapel.")
        rec = quests.record(s, arc, quest, entry)
        self.assertEqual((rec.npc_name, rec.outcome, rec.at), ("Mira", "completed", 1))
        notes = s.npc_memory["char-mira"].notes
        self.assertEqual([(n.text, n.origin) for n in notes], [
            ('Wren completed "The Drowned Bell" for Mira: Wren pulled the bell from the drowned chapel.',
             "quest")])
        self.assertIsNone(quests.record(s, arc, quest, entry))      # idempotent
        self.assertEqual(len(s.quest_log), 1)

    def test_summary_equal_to_the_title_is_not_repeated(self):
        s, arc = _story(), _arc()
        quest = arc.quests["1"][0]
        quests.record(s, arc, quest, LedgerEntry(beat=1, quest_id=quest.quest_id,
                                                 outcome=QuestOutcome.FAILED, summary=quest.title))
        self.assertEqual(s.npc_memory["char-mira"].notes[0].text, 'Wren failed "The Drowned Bell" for Mira')


class PromptTest(unittest.TestCase):
    def test_the_narrator_sees_the_log_and_old_entries_drop_to_fit(self):
        s = _story()
        self.assertNotIn("QUEST LOG", prompt_builder.build_messages(s, "", "continue")[0]["content"])
        for i in range(12):
            s.quest_log.append(QuestRecord(quest_id=f"q{i}", npc_name="Mira", title=f"Quest {i}",
                                           outcome="completed", summary="x" * 120))
        system = prompt_builder.build_messages(s, "", "continue")[0]["content"]
        self.assertIn('- Wren completed "Quest 11" for Mira', system)
        self.assertNotIn('"Quest 0"', system)                      # oldest dropped
        block = quests.log_block(s)
        self.assertLessEqual(len(block), quests.LOG_BUDGET)


class MainWiringTest(unittest.TestCase):
    """Through main.py's own app: the hook is wired and the session gets the outcome."""

    def test_recording_an_outcome_over_http_reaches_the_session(self):
        import tempfile
        from pathlib import Path
        from unittest import mock
        import main
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(main, "SESSIONS_DIR", Path(tmp.name)), \
                mock.patch.object(main, "sessions", {}):
            s = _story()
            import asyncio
            asyncio.run(main._save_session(s))
            arc = _arc()
            arc.session_id = s.id
            main.arc_store.save_arc(arc)
            client = TestClient(main.app)
            r = client.post(f"/api/sessions/{s.id}/arcs/{arc.arc_id}/events",
                            json={"quest_id": arc.quests["1"][0].quest_id, "outcome": "completed"})
            self.assertEqual(r.status_code, 200, r.text)
            live = main.sessions[s.id]
            self.assertEqual([q.title for q in live.quest_log], ["The Drowned Bell"])
            self.assertEqual(live.npc_memory["char-mira"].notes[0].origin, "quest")


if __name__ == "__main__":
    unittest.main()
