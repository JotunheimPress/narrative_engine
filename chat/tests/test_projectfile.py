"""The project file is a clean start for chats (WHIMSY_CHAT_PLAN.md S-11, D-30): each pairing's default
relationship and the chat settings go out; chats, memories, moved relationships and recall rows don't. In
another project, or on the other store, a pairing it brings starts at its default with no history, and a
pairing the project has already is left alone. Runs on Postgres too (test_on_pg).

    .venv/bin/python -m unittest chat.tests.test_projectfile
"""
from __future__ import annotations

import io
import json
import unittest
from pathlib import Path

from campaign import projectfile as pf
from campaign.tests import pgtest
from campaign.tests import test_api as base
from campaign.tests.test_projectfile import unzip, zip_of
from chat.models import MemoryFact, Pairing, RelationshipDefault, chat_owner, pair_owner
from chat.tests.store_contract import vec
from chat.tests.test_turn import TurnBase

FAMILY = {"affection": 70.0, "trust": 80.0, "social_acceptance": 90.0}


def defaults_of(tenant) -> list:
    return [(p.key, p.default.model_dump() if p.default else None) for p in tenant.chats.pairings()]


def settings_of(tenant) -> list:
    return [s.model_dump(exclude={"project_id", "updated_at"}) for s in tenant.catalog.chat_settings.list()]


class Base(TurnBase):
    def setUp(self):
        super().setUp()
        self.here = self.tenant()
        self.there = base.open_tenant(self.root, "elsewhere")

    def played(self):
        """Mira and Eli played, with memory, a moved relationship and recall rows, and a default; Rowan's
        mother with only a default; a scenario chat; the settings changed."""
        self.turn(text="I sit by the window.")
        self.c.patch(f"{self.base}/chat-settings", json={"intimacy": True, "summarize_after": 30, "context_limit": 4096,
                                                         "default_player_id": self.eli["id"]})
        self.mum = self.template(name="Lady Halden")
        self.c.put(f"{self.base}/pairings/{self.mum['id']}/{self.eli['id']}/default", json=FAMILY)
        self.c.put(f"{self.base}/pairings/{self.mira['id']}/{self.eli['id']}/default", json={"trust": 10})
        chats = self.here.chats
        p = chats.pairing(self.mira["id"], self.eli["id"])
        p.memory.summary = "They met at the station in the rain."
        p.memory.facts.append(MemoryFact(text="Eli hates trains.", origin="auto"))
        p.memory.swept_sessions[self.id] = 2
        p.relationship.trust = 61.5
        p.relationship.milestones = ["friend"]
        chats.save_pairing(p, p.revision)
        sc = self.scenario(trust=40)
        self.scene = self.chat(template_id=self.mira["id"], player_id=self.eli["id"], scenario_id=sc["id"])["id"]
        self.stranger = self.template(name="Corso")
        chats.save_pairing(Pairing(template_id=self.stranger["id"], player_id=self.eli["id"],
                                   relationship={"trust": 30.0}), 0)          # moved, but no default
        for owner in (pair_owner(self.mira["id"], self.eli["id"]), chat_owner(self.scene)):
            chats.recall_add(owner, "turn", [{"key": "k", "vector": vec(1, 0), "meta": {"text": "x"}}])

    def export(self, tenant=None) -> bytes:
        buf = io.BytesIO()
        self.manifest = pf.export_project(tenant or self.here, buf)
        return buf.getvalue()

    def into(self, tenant, data: bytes, dry_run=False) -> dict:
        return pf.import_file(tenant, pf.read_upload(data), dry_run)

    def assertCleanStart(self, there):
        """Every pairing with a default, at its default with nothing remembered; no chats; the settings."""
        self.assertEqual(there.chats.list(), [])
        self.assertEqual(defaults_of(there), [p for p in defaults_of(self.here) if p[1] is not None])
        for p in there.chats.pairings():
            self.assertEqual(p.relationship.model_dump(exclude={"created_at", "updated_at"}),
                             p.default.relationship(p.template_id, p.player_id).model_dump(
                                 exclude={"created_at", "updated_at"}))
            self.assertEqual((p.memory.summary, p.memory.facts, p.memory.swept_sessions, p.revision), ("", [], {}, 1))
            self.assertEqual(there.chats.recall_rows(pair_owner(p.template_id, p.player_id), "turn"), [])
        self.assertEqual(settings_of(there), settings_of(self.here))


class CleanStart(Base):
    def test_defaults_and_settings_go_and_nothing_that_happened_does(self):
        self.played()
        data = self.export()
        names = unzip(data)
        self.assertEqual((self.manifest["version"], self.manifest["counts"]["pairings"],
                          self.manifest["counts"]["chat_settings"]), (2, 2, 1))
        self.assertEqual(sorted(n.split("/")[0] for n in names if "/" in n and n.split("/")[0] not in pf.KINDS),
                         ["chat_settings", "pairings", "pairings"])            # no chats, campaigns or recall
        seed = json.loads(names[f"pairings/{self.mira['id']}__{self.eli['id']}.json"])
        self.assertEqual(set(seed), {"template_id", "player_id", "default"})   # no memory, no relationship
        r = self.into(self.there, data)
        self.assertEqual(r["added"], self.manifest["counts"])
        self.assertCleanStart(self.there)
        mira = self.there.chats.pairing(self.mira["id"], self.eli["id"])
        self.assertEqual((mira.relationship.trust, mira.relationship.milestones), (10.0, []))
        self.assertEqual(self.there.chats.pairing(self.stranger["id"], self.eli["id"]).revision, 0)  # never sent
        self.assertTrue(all(p.project_id == "elsewhere" for p in self.there.chats.pairings()))
        self.assertTrue(self.there.catalog.chat_settings.get("chat").intimacy)
        self.assertEqual(self.there.catalog.chat_settings.get("chat").context_limit, 4096)   # WHIMSY_FRONTEND_PLAN.md S-2
        self.assertEqual(self.there.catalog.chat_settings.get("chat").default_player_id, self.eli["id"])  # S-5

    def test_a_brought_pairing_plays_from_its_default(self):
        self.played()
        self.into(self.there, self.export())
        there = "/api/v1/projects/elsewhere"
        got = self.c.get(f"{there}/pairings/{self.mum['id']}/{self.eli['id']}").json()
        self.assertEqual((got["affection"], got["trust"], got["social_acceptance"], got["default"]["trust"]),
                         (70.0, 80.0, 90.0, 80.0))
        chat = self.c.post(f"{there}/chats", json={"template_id": self.mum["id"], "player_id": self.eli["id"]}).json()
        r = self.c.post(f"{there}/chats/{chat['id']}/turn", json={"text": "Hello, Mother."})
        self.assertEqual(r.status_code, 200, r.text)
        got = self.c.get(f"{there}/pairings/{self.mum['id']}/{self.eli['id']}").json()
        self.assertGreaterEqual(got["trust"], 70.0)                         # the turn went on from the default
        self.assertEqual(got["social_acceptance"], 90.0)

    def test_a_pairing_the_project_has_is_left_alone(self):
        self.played()
        data = self.export()
        chats = self.here.chats
        before = chats.pairing(self.mira["id"], self.eli["id"])
        r = self.into(self.here, data)
        self.assertEqual(sum(r["added"].values()), 0)
        self.assertEqual(r["skipped"], self.manifest["counts"])
        listed = {(x["kind"], x["id"]) for x in r["skipped_items"]}
        self.assertTrue({("pairings", before.key), ("chat_settings", "chat")} <= listed)
        self.assertEqual(chats.pairing(self.mira["id"], self.eli["id"]), before)
        self.assertEqual(len(chats.list()), 2)

    def test_a_pairing_never_saved_there_comes_in_and_one_deleted_comes_back(self):
        self.played()
        data = self.export()
        self.here.chats.delete_pairing(self.mum["id"], self.eli["id"])
        r = self.into(self.here, data)
        self.assertEqual((r["added"]["pairings"], sum(r["added"].values())), (1, 1))
        self.assertEqual(self.here.chats.pairing(self.mum["id"], self.eli["id"]).relationship.trust, 80.0)

    def test_a_dry_run_writes_nothing(self):
        self.played()
        r = self.into(self.there, self.export(), dry_run=True)
        self.assertEqual((r["added"]["pairings"], r["dry_run"]), (2, True))
        self.assertEqual((self.there.chats.pairings(), self.there.catalog.chat_settings.list()), ([], []))

    def test_a_failed_write_removes_the_pairings_it_added(self):
        self.played()
        contents = pf.read_upload(self.export())
        real, n = self.there.chats.restore_pairing, []

        def second_fails(pairing):
            n.append(pairing.key)
            if len(n) == 2:
                raise OSError("disk full")
            return real(pairing)
        self.there.chats.restore_pairing = second_fails
        with self.assertRaises(OSError):
            pf.import_file(self.there, contents)
        self.assertEqual(len(n), 2)
        self.assertEqual((self.there.chats.pairings(), self.there.catalog.chat_settings.list()), ([], []))
        for kind in pf.KINDS:
            self.assertEqual(getattr(self.there.catalog, kind).list(), [], kind)

    def test_a_project_without_defaults_sends_no_pairings(self):
        self.turn(text="hi")
        self.assertEqual(self.export() and self.manifest["counts"]["pairings"], 0)


class Files(Base):
    def files(self):
        self.played()
        return unzip(self.export())

    def refused(self, data: bytes, says: str):
        with self.assertRaises(pf.ProjectFileError) as cm:
            pf.read_upload(data)
        self.assertIn(says, str(cm.exception))

    def test_a_default_player_not_in_the_project_is_dropped(self):      # WHIMSY_FRONTEND_PLAN.md S-5
        f = self.files()
        sn = "chat_settings/chat.json"
        self.into(self.there, zip_of({**f, sn: {**json.loads(f[sn]), "default_player_id": "gone"}}))
        got = self.there.catalog.chat_settings.get("chat")
        self.assertEqual((got.default_player_id, got.intimacy), ("", True))     # the rest kept

    def test_damaged_pairings_are_refused(self):
        f = self.files()
        pn = f"pairings/{self.mum['id']}__{self.eli['id']}.json"
        seed = json.loads(f[pn])
        self.refused(zip_of({**f, pn: {**seed, "player_id": "someone"}}), "not its file name")
        self.refused(zip_of({**f, pn: {**seed, "default": {"trust": 101}}}), pn)
        self.refused(zip_of({**f, pn: {k: v for k, v in seed.items() if k != "default"}}), pn)
        self.refused(zip_of({**f, pn: "{"}), pn)
        sn = "chat_settings/chat.json"
        self.refused(zip_of({**f, sn: {**json.loads(f[sn]), "keep_recent": 1}}), sn)
        self.refused(zip_of({**f, sn: {**json.loads(f[sn]), "context_limit": 3000}}), sn)   # WHIMSY_FRONTEND_PLAN.md S-2
        for name in ("chats/x.json", "pairings/a/b.json", "pairings/.x.json", "chat_recall/x/turn.json"):
            self.refused(zip_of({**f, name: "{}"}), "not part of a project file")

    def test_pairings_into_a_project_that_cant_hold_them_are_refused(self):
        f = self.files()
        self.there.chats = None
        with self.assertRaises(pf.ProjectFileError) as cm:
            self.into(self.there, zip_of(f))
        self.assertIn("can't hold chats", str(cm.exception))
        self.assertEqual(self.there.catalog.templates.list(), [])
        self.assertEqual(self.export(self.there) and self.manifest["counts"]["pairings"], 0)

    def test_a_default_reads_as_the_relationship_it_starts(self):
        d = RelationshipDefault(**FAMILY, power_dynamic=-20)
        rel = d.relationship("t", "p")
        self.assertEqual((rel.character_id, rel.persona_id, rel.affection, rel.trust, rel.power_dynamic,
                          rel.social_acceptance, rel.tension, rel.milestones),
                         ("t", "p", 70.0, 80.0, -20.0, 90.0, 0.0, ["friends", "close"]))


@pgtest.live
class OtherStore(Base):
    """Out of the file store and into an empty project on Postgres, and back into files (S-11's check)."""

    def test_from_files_into_postgres_and_back(self):
        from campaign import files, pg
        self.played()
        scratch = pgtest.Scratch()
        self.addCleanup(scratch.close)
        on_pg = pg.open_pg_tenant(scratch.db, "moved")
        r = self.into(on_pg, self.export())
        self.assertEqual(r["added"]["pairings"], 2)
        self.assertCleanStart(on_pg)
        back = files.open_tenant(Path(self.root) / "back", "returned")
        self.into(back, self.export(on_pg))
        self.assertCleanStart(back)


if __name__ == "__main__":
    unittest.main()
