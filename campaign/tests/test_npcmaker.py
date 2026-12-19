"""The npc_maker client against a stand-in (NPC_MAKER_TEMPLATES_PLAN.md S-2).

    .venv/bin/python -m unittest campaign.tests.test_npcmaker
"""
from __future__ import annotations

import unittest

import httpx

from campaign import npcmaker
from campaign.npcmaker import Clash, Denied, NpcMaker
from campaign.ports import NotFound, Refused, RevisionClash, StoreUnavailable
from campaign.tests.npcmaker_stub import NpcMakerStub

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


class Calls(unittest.TestCase):
    def setUp(self):
        self.stub = NpcMakerStub()
        self.c = NpcMaker("p1", "tok", url="http://npc", transport=self.stub.transport())

    def test_create_get_update_list_archive(self):
        n = self.c.create({"name": "Wren"})
        self.assertEqual(self.c.get(n["id"])["card"]["name"], "Wren")
        n2 = self.c.update(n["id"], {"name": "Wren Hale"}, n["revision"])
        self.assertEqual(n2["revision"], n["revision"] + 1)
        self.assertEqual([x["name"] for x in self.c.list()], ["Wren Hale"])
        self.c.archive(n["id"])
        self.assertEqual(self.c.list(), [])

    def test_portraits(self):
        n = self.c.create({"name": "Wren"})
        self.assertIsNone(self.c.portrait(n["id"]))
        self.c.set_portrait(n["id"], PNG)
        self.assertEqual(self.c.portrait(n["id"]), PNG)
        self.assertEqual(self.stub.portraits[n["id"]][0], "image/png")
        self.c.drop_portrait(n["id"])
        self.assertIsNone(self.c.portrait(n["id"]))
        with self.assertRaises(Refused):
            self.c.set_portrait(n["id"], b"GIF89a....")

    def test_ids_are_quoted_into_the_path(self):
        with self.assertRaises(NotFound):
            self.c.get("../../other/npcs/x")
        self.assertIn("%2F", str(self.stub.requests[-1].url))


class TheToken(unittest.TestCase):
    def test_sent_as_a_bearer_header_and_nowhere_else(self):
        stub = NpcMakerStub(tokens={"s3cret-tok": "full"})
        c = NpcMaker("p1", "s3cret-tok", url="http://npc", transport=stub.transport())
        n = c.create({"name": "Wren"})
        c.update(n["id"], {"name": "W"}, n["revision"])
        c.set_portrait(n["id"], PNG)
        for r in stub.requests:
            self.assertEqual(r.headers["Authorization"], "Bearer s3cret-tok")
            self.assertNotIn("s3cret", str(r.url))
            self.assertNotIn(b"s3cret", r.content)
            self.assertEqual([k for k, v in r.headers.items() if "s3cret" in v], ["authorization"])

    def test_none_is_refused_before_any_call(self):
        with self.assertRaises(Denied) as e:
            NpcMaker("p1", "", url="http://npc")
        self.assertEqual(e.exception.status, 401)

    def test_not_in_an_error(self):
        stub = NpcMakerStub(tokens={})
        c = NpcMaker("p1", "s3cret-tok", url="http://npc", transport=stub.transport())
        with self.assertRaises(Denied) as e:
            c.list()
        self.assertNotIn("s3cret", str(e.exception))


def answering(status, body=None, exc=None):
    def handler(request):
        if exc is not None:
            raise exc
        return httpx.Response(status, json=body if body is not None else {"detail": "said so"})
    return NpcMaker("p1", "tok", url="http://npc", transport=httpx.MockTransport(handler))


class Errors(unittest.TestCase):
    def test_each_mapping(self):
        cases = [
            (404, None, None, NotFound), (409, {"detail": "gone", "archived": True}, None, NotFound),
            (401, None, None, Denied), (403, None, None, Denied), (400, None, None, Refused),
            (422, None, None, Refused), (413, None, None, Refused), (503, None, None, StoreUnavailable),
            (500, None, None, StoreUnavailable), (502, None, None, StoreUnavailable),
            (0, None, httpx.ConnectError("refused"), StoreUnavailable),
            (0, None, httpx.ReadTimeout("slow"), StoreUnavailable),
        ]
        for status, body, exc, want in cases:
            with self.subTest(status=status, exc=exc):
                with self.assertRaises(want) as e:
                    answering(status, body, exc).get("x")
                self.assertIs(type(e.exception), want)

    def test_a_timeout_says_so(self):
        with self.assertRaises(StoreUnavailable) as e:
            answering(0, exc=httpx.ReadTimeout("slow")).get("x")
        self.assertIn("in time", str(e.exception))

    def test_list_leaves_out_archived_ones_even_if_sent(self):
        rows = [{"id": "a", "archived": None, "card": {}}, {"id": "b", "archived": "2026-12-14", "card": {}}, "junk"]
        self.assertEqual([n["id"] for n in answering(200, rows).list()], ["a"])

    def test_a_clash_names_the_current_revision(self):
        with self.assertRaises(RevisionClash) as e:
            answering(409, {"detail": "changed", "revision": 7}).update("x", {"name": "W"}, 3)
        self.assertIsInstance(e.exception, Clash)
        self.assertEqual(e.exception.revision, 7)

    def test_denied_keeps_the_status_and_npc_makers_words(self):
        with self.assertRaises(Denied) as e:
            answering(403, {"detail": "a tester can't do that in this project"}).create({"name": "W"})
        self.assertEqual((e.exception.status, str(e.exception)), (403, "a tester can't do that in this project"))

    def test_a_tester_cant_write(self):
        stub = NpcMakerStub()
        with self.assertRaises(Denied):
            NpcMaker("p1", "tester-tok", url="http://npc", transport=stub.transport()).create({"name": "W"})

    def test_the_url_setting(self):
        import os
        old = os.environ.pop("NPC_MAKER_URL", None)
        try:
            self.assertEqual(npcmaker.base_url(), "http://npc_maker:7865")
            os.environ["NPC_MAKER_URL"] = "http://elsewhere:1/"
            self.assertEqual(npcmaker.base_url(), "http://elsewhere:1")
        finally:
            os.environ.pop("NPC_MAKER_URL", None)
            if old is not None:
                os.environ["NPC_MAKER_URL"] = old


if __name__ == "__main__":
    unittest.main()
