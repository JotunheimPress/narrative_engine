"""A scenario's members: everyone in its storyline, the cast at the start and anyone else who belongs to it,
added to a campaign as absent side characters (WHIMSY_PARITY_PLAN.md S-20, Whimsy #91).

    .venv/bin/python -m unittest campaign.tests.test_storyline_members
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from campaign import seedpack, service
from campaign.files import open_tenant
from campaign.models import Scenario, Template
from campaign.tests.test_api import ApiBase
from campaign.tests.test_imports import write_pack
from campaign.tests.test_narrator import TurnsBase


class Model(unittest.TestCase):
    def test_members_always_hold_the_cast(self):
        sc = Scenario(cast=["a", "a", ""], members=["b", "a", ""])
        self.assertEqual((sc.cast, sc.members), (["a"], ["b", "a"]))
        self.assertEqual(Scenario(cast=["a"]).members, ["a"])

    def test_a_scenario_stored_before_members_reads_with_its_cast(self):
        old = {k: v for k, v in Scenario(cast=["a"]).model_dump().items() if k != "members"}
        self.assertEqual(Scenario.model_validate(old).members, ["a"])
        self.assertEqual(Scenario.model_validate_json(json.dumps(old)).members, ["a"])


class Start(TurnsBase):
    def setUp(self):
        super().setUp()
        self.jory = self.t.catalog.templates.save(Template(name="Jory Pike"))     # not in the world's cast
        self.sc2 = self.t.catalog.scenarios.save(Scenario(
            name="Apprentice", world_id=self.world.id, start_location="The pier", cast=[self.mara.id],
            members=[self.jory.id]))

    def test_a_member_starts_as_an_absent_side_character(self):
        p = service.start(self.t, self.world.id, self.player.id, self.sc2.id)
        jory = p.state.cast[self.jory.id]
        self.assertEqual((jory.display_name, jory.tier, jory.presence), ("Jory Pike", "side", "absent"))
        self.assertEqual(p.state.cast[self.mara.id].presence, "present")
        plain = service.start(self.t, self.world.id, self.player.id, self.sc.id)     # not a member of that one
        self.assertNotIn(self.jory.id, plain.state.cast)

    def test_a_deleted_template_leaves_the_members_too(self):
        service.delete_template(self.t, self.jory.id)
        self.assertEqual(self.t.catalog.scenarios.get(self.sc2.id).members, [self.mara.id])
        service.delete_template(self.t, self.mara.id)
        sc = self.t.catalog.scenarios.get(self.sc2.id)
        self.assertEqual((sc.cast, sc.members), ([], []))


class Pack(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.t = open_tenant(self.tmp / "store", "local")

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_packs_members_are_imported_and_checked(self):
        root = write_pack(self.tmp)
        f = root / "scenarios" / "arrival.json"
        f.write_text(json.dumps(json.loads(f.read_text()) | {"members": ["tom", "ghost"]}))
        pack = seedpack.read_pack(root)
        self.assertIn("scenario arrival: cast member ghost has no character file", pack.warnings)
        seedpack.import_pack(pack, self.t)
        cat = self.t.catalog
        ids = {x.seed_id: x.id for x in cat.templates.list()}
        sc = cat.scenarios.list()[0]
        self.assertEqual((sc.cast, sc.members), ([ids["mara"]], [ids["tom"], ids["mara"]]))


class Api(ApiBase):
    def test_a_scenario_keeps_its_members(self):
        mara, tom, world, player, sc = self.world()
        got = self.post("/scenarios", {"name": "Two", "world_id": world["id"], "cast": [mara["id"]],
                                       "members": [tom["id"]]}, 201).json()
        self.assertEqual(got["members"], [tom["id"], mara["id"]])
        self.assertEqual(self.c.get(f"{self.base}/scenarios/{got['id']}").json()["members"], [tom["id"], mara["id"]])


if __name__ == "__main__":
    unittest.main()
