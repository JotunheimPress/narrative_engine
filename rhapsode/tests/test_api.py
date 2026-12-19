"""Router tests.

Routes that need the model are exercised by `harness/play.py` against a real
KoboldCPP; these cover everything else — wiring, scoping, error handling, and
the session isolation that "session-scoped" actually means.

The scenarios here are the app's real `models.schema` objects, because the point
of these tests is the seam between the two.
"""

import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from models.schema import Character, Persona, Relationship, Scenario, StorySession, WorldSetting

from ..api import EngineDeps, build_router, delete_session_arcs
from ..models import Arc, CatalogCreature, CatalogItem, CatalogLocation, Objective, Quest
from ..store import Store


def furnished_world():
    return WorldSetting(
        name="The Fen", location="Ashford",
        locations=[CatalogLocation(id="loc.ashford", name="Ashford", tags=["town", "safe"]),
                   CatalogLocation(id="loc.fen", name="The Fen", tags=["dangerous"])],
        creatures=[CatalogCreature(id="cre.lurker", name="lurker", location="loc.fen")],
        items=[CatalogItem(id="item.seal", name="seal", tags=["quest"])],
    )


def make_session(session_id="s1", *, furnished=True, ready=True):
    mira = Character(
        id="char-mira", name="Mira", is_quest_giver=True, location="loc.ashford",
        speaking_style="clipped",
        want="to reclaim the commission" if ready else "",
        need="to let him go" if ready else "",
    )
    hale = Character(id="char-hale", name="Hale", location="loc.fen")
    player = Character(id="char-you", name="You", is_player=True)
    scenario = Scenario(id="sc1", name="Test",
                        world=furnished_world() if furnished else WorldSetting(name="Bare"),
                        characters=[mira, hale, player])
    session = StorySession(id=session_id, name="Test", scenario=scenario,
                           persona=Persona(id="p1", name="You"))
    session.relationships["char-mira"] = Relationship(character_id="char-mira",
                                                      persona_id="p1", trust=10.0)
    return session


class RouterTestCase(unittest.TestCase):
    def setUp(self):
        self.sessions = {"s1": make_session("s1"), "s2": make_session("s2")}
        self.saved: list[str] = []
        self.store = Store(":memory:")

        async def load_session(session_id):
            from fastapi import HTTPException
            if session_id not in self.sessions:
                raise HTTPException(404, "no such session")
            return self.sessions[session_id]

        async def save_session(session):
            self.saved.append(session.id)

        app = FastAPI()
        app.include_router(build_router(EngineDeps(
            load_session=load_session, save_session=save_session,
            kobold_url=lambda: "http://localhost:5001", store=self.store)))
        self.client = TestClient(app)

    def tearDown(self):
        self.store.close()

    def seed_arc(self, session_id="s1", character_id="char-mira", beat=1):
        arc = Arc(npc_id=f"npc.{character_id}", character_id=character_id,
                  session_id=session_id, seed=1, current_beat=beat)
        arc.quests[str(beat)] = [Quest(
            arc_id=arc.arc_id, beat=beat, title="A Quest", hook="Something I must ask.",
            completion="It is done.", failure="No matter.",
            objectives=[Objective(verb="talk", target="npc.char-hale", count=1,
                                  location="loc.fen")])]
        self.store.save_arc(arc)
        return arc


class WorldTests(RouterTestCase):
    def test_world_reports_the_derived_catalog(self):
        body = self.client.get("/api/sessions/s1/world").json()
        self.assertEqual(body["catalog_id"], "scenario.sc1")
        self.assertEqual({l["id"] for l in body["locations"]},
                         {"loc.ashford", "loc.fen"})
        self.assertEqual({n["name"] for n in body["npcs"]}, {"Mira", "Hale"},
                         "the player is not an NPC")
        self.assertEqual(body["gaps"], [])

    def test_a_bare_world_reports_its_gaps_rather_than_failing(self):
        self.sessions["s1"] = make_session("s1", furnished=False)
        body = self.client.get("/api/sessions/s1/world").json()
        self.assertFalse(body["authored"])
        self.assertTrue(any("creatures" in g for g in body["gaps"]))
        self.assertEqual(len(body["locations"]), 1,
                         "a bare world still gets one place to stand")

    def test_generating_over_an_authored_world_needs_overwrite(self):
        resp = self.client.post("/api/sessions/s1/world/generate", json={})
        self.assertEqual(resp.status_code, 409)
        self.assertIn("overwrite", resp.json()["detail"])


class QuestGiverTests(RouterTestCase):
    def test_lists_only_quest_givers_with_readiness(self):
        body = self.client.get("/api/sessions/s1/quest-givers").json()
        self.assertEqual(len(body), 1)
        self.assertEqual(body[0]["name"], "Mira")
        self.assertTrue(body[0]["ready"])
        self.assertIsNone(body[0]["arc_id"])

    def test_an_unready_quest_giver_says_what_is_missing(self):
        self.sessions["s1"] = make_session("s1", ready=False)
        body = self.client.get("/api/sessions/s1/quest-givers").json()
        self.assertFalse(body[0]["ready"])
        self.assertIn("want", body[0]["missing"])

    def test_an_existing_arc_is_reported_against_its_giver(self):
        arc = self.seed_arc()
        body = self.client.get("/api/sessions/s1/quest-givers").json()
        self.assertEqual(body[0]["arc_id"], arc.arc_id)


class ArcCreationTests(RouterTestCase):
    def test_creating_for_a_non_quest_giver_is_refused(self):
        resp = self.client.post("/api/sessions/s1/arcs", json={"character_id": "char-hale"})
        self.assertEqual(resp.status_code, 404)

    def test_creating_for_an_unready_character_says_what_is_missing(self):
        self.sessions["s1"] = make_session("s1", ready=False)
        resp = self.client.post("/api/sessions/s1/arcs", json={"character_id": "char-mira"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("want", resp.json()["detail"])

    def test_a_second_arc_for_the_same_giver_needs_replace(self):
        self.seed_arc()
        resp = self.client.post("/api/sessions/s1/arcs", json={"character_id": "char-mira"})
        self.assertEqual(resp.status_code, 409)
        self.assertIn("replace", resp.json()["detail"])


class SessionScopeTests(RouterTestCase):
    def test_an_arc_is_invisible_from_another_session(self):
        """Session-scoped means scoped, not merely labelled."""
        arc = self.seed_arc(session_id="s1")
        self.assertEqual(self.client.get(f"/api/sessions/s1/arcs/{arc.arc_id}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/sessions/s2/arcs/{arc.arc_id}").status_code, 404)

    def test_listing_arcs_is_per_session(self):
        self.seed_arc(session_id="s1")
        self.seed_arc(session_id="s2")
        self.assertEqual(len(self.client.get("/api/sessions/s1/arcs").json()), 1)
        self.assertEqual(len(self.client.get("/api/sessions/s2/arcs").json()), 1)

    def test_deleting_a_session_takes_its_arcs_and_leaves_others(self):
        self.seed_arc(session_id="s1")
        keep = self.seed_arc(session_id="s2")
        self.assertEqual(delete_session_arcs(self.store, "s1"), 1)
        self.assertEqual(self.store.list_arcs(session_id="s1"), [])
        self.assertIsNotNone(self.store.load_arc(keep.arc_id))


class EventTests(RouterTestCase):
    def test_recording_an_outcome_advances_and_moves_the_relationship(self):
        """The bridge, live: an arc event moves the session's Relationship."""
        arc = self.seed_arc()
        quest = arc.quests_at(1)[0]
        from ..expander import assign_deltas
        assign_deltas(quest)
        self.store.save_arc(arc)

        before = self.sessions["s1"].relationships["char-mira"].trust
        resp = self.client.post(f"/api/sessions/s1/arcs/{arc.arc_id}/events",
                                json={"quest_id": quest.quest_id, "outcome": "completed"})
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["advanced"])
        self.assertEqual(body["current_beat"], 2)
        self.assertEqual(body["relationship_deltas"], {"trust": 2.0})
        self.assertEqual(self.sessions["s1"].relationships["char-mira"].trust, before + 2)
        self.assertIn("s1", self.saved, "a moved relationship must be persisted")

    def test_an_unknown_outcome_is_refused(self):
        arc = self.seed_arc()
        resp = self.client.post(f"/api/sessions/s1/arcs/{arc.arc_id}/events",
                                json={"quest_id": arc.quests_at(1)[0].quest_id,
                                      "outcome": "vibes"})
        self.assertEqual(resp.status_code, 400)

    def test_recording_the_same_quest_twice_is_refused(self):
        arc = self.seed_arc()
        quest_id = arc.quests_at(1)[0].quest_id
        payload = {"quest_id": quest_id, "outcome": "completed"}
        self.client.post(f"/api/sessions/s1/arcs/{arc.arc_id}/events", json=payload)
        second = self.client.post(f"/api/sessions/s1/arcs/{arc.arc_id}/events", json=payload)
        self.assertEqual(second.status_code, 409)


class PresentationTests(RouterTestCase):
    def test_quests_carry_resolved_names_so_the_ui_needs_no_catalog(self):
        arc = self.seed_arc()
        body = self.client.get(f"/api/sessions/s1/arcs/{arc.arc_id}").json()
        objective = body["quests"]["1"][0]["objectives"][0]
        self.assertEqual(objective["target_name"], "Hale")
        self.assertEqual(objective["location_name"], "The Fen")
        self.assertEqual(body["beat_name"], "You")

    def test_terminating_keeps_the_arc_and_its_ledger(self):
        arc = self.seed_arc()
        resp = self.client.delete(f"/api/sessions/s1/arcs/{arc.arc_id}?terminated=true")
        self.assertEqual(resp.json()["status"], "terminated")
        self.assertIsNotNone(self.store.load_arc(arc.arc_id))

    def test_deleting_removes_it(self):
        arc = self.seed_arc()
        self.client.delete(f"/api/sessions/s1/arcs/{arc.arc_id}")
        self.assertIsNone(self.store.load_arc(arc.arc_id))


if __name__ == "__main__":
    unittest.main()
