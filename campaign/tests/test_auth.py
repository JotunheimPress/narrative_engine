"""narrative_engine requires a caller (SEVERAL_PLAYERS_PLAN.md S-9): every served /api/v1 route, tried with no token,
a bad one, an expired one, one for another project, one signed with a key jp-auth never published, one with no
project role, and one of each project role. Each is refused or let through as `access.RULES` and `ROLES_FOR`
say, which follow jp-parent `docs/spec-shared-auth.md` ("Who may do what"). The keys are made for the run
(`minted`); no jp-auth is needed.

    .venv/bin/python -m unittest campaign.tests.test_auth
"""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from campaign import access, api, auth, members
from campaign.files import open_tenant
from campaign.jobs import MemoryJobs
from campaign.tests import minted
from campaign.tests.test_narrator import StubModel

PROJECT = "local"
ROLES = ("owner", "editor", "tester", "viewer")


def routes(app):
    """(operation id, method, path with every parameter filled) for each served /api/v1 route."""
    out = []
    for path, ops in app.openapi()["paths"].items():
        for method, op in ops.items():
            filled = re.sub(r"\{[a-z_]+\}", "x", path.replace("{project_id}", PROJECT))
            out.append((op["operationId"], method.upper(), filled))
    return out


class Walk(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)

        async def tokens() -> int:
            return 8192
        deps = api.CampaignDeps(tenant=lambda p: open_tenant(root, p), model=StubModel, context_tokens=tokens,
                                jobs=MemoryJobs(abort_delays=()), verify=minted.verifier, require_caller=True)
        self.app = FastAPI()
        self.app.include_router(api.build_router(deps))
        self.app.include_router(api.health_router(deps))
        api.install(self.app)
        self.c = TestClient(self.app, raise_server_exceptions=False)
        self.refusals = []
        real = auth.AuthProblem.__init__

        def spy(problem, code, detail=""):
            self.refusals.append(code)
            real(problem, code, detail)
        p = mock.patch.object(auth.AuthProblem, "__init__", spy)
        p.start()
        self.addCleanup(p.stop)

    def call(self, method, path, token=None, header=None):
        self.refusals.clear()
        headers = {"Authorization": header if header is not None else f"Bearer {token}"} if (token or header) else {}
        body = {} if method in ("POST", "PUT", "PATCH") else None
        r = self.c.request(method, path, headers=headers, json=body)
        return r, list(self.refusals)

    def test_every_route_has_a_rule_and_the_walk_sees_them_all(self):
        ops = [op for op, _, _ in routes(self.app)]
        self.assertGreater(len(ops), 80)
        self.assertEqual([op for op in ops if op not in access.RULES], [])

    def test_a_caller_without_a_right_is_refused(self):
        bad = {
            "no token": (None, None, "unauthenticated", 401),
            "not a bearer": (None, "Basic dXNlcjpwYXNz", "unauthenticated", 401),
            "not a token": ("opaque", None, "unauthenticated", 401),
            "expired": (minted.mint("owner", expired=True), None, "unauthenticated", 401),
            "another key": (minted.mint("owner", foreign=True), None, "unauthenticated", 401),
            "another project": (minted.mint("owner", "elsewhere"), None, "not-found", 404),
            "no project": (minted.mint(None, None), None, "not-found", 404),
            "no role": (minted.mint(None), None, "not-found", 404),
        }
        for op, method, path in routes(self.app):
            for what, (token, header, code, status) in bad.items():
                with self.subTest(op=op, token=what):
                    r, refused = self.call(method, path, token, header)
                    if access.RULES[op] == "public" or (what == "no role" and None in access.ROLES_FOR[access.RULES[op]]):
                        self.assertEqual(refused, [])
                        continue
                    self.assertEqual((refused, r.status_code), ([code], status), r.text)
                    self.assertEqual(r.headers["content-type"], "application/problem+json")
                    self.assertNotIn("x", r.json().get("detail", "").split())   # nothing about the route's ids
                    if status == 401:
                        self.assertEqual(r.headers.get("www-authenticate"), "Bearer")

    def test_each_project_role_gets_what_the_table_gives(self):
        for op, method, path in routes(self.app):
            rule = access.RULES[op]
            for role in ROLES:
                with self.subTest(op=op, role=role):
                    r, refused = self.call(method, path, minted.mint(role))
                    allowed = rule == "public" or role in access.ROLES_FOR[rule]
                    self.assertEqual(refused, [] if allowed else ["not-found"], r.text)
                    if not allowed:
                        self.assertEqual(r.status_code, 404)

    def test_the_table_cell_by_cell(self):
        # jp-parent "Who may do what": catalog read for every project role, change for owner and editor, making a
        # campaign for owner, editor and tester. A campaign's own routes go by its members (class Members), never
        # by a project role (D-3).
        want = {"catalog-read": {"owner", "editor", "tester", "viewer"}, "catalog-change": {"owner", "editor"},
                "create": {"owner", "editor", "tester"}, "gm": set(), "player": set()}
        for rule, roles in want.items():
            self.assertEqual(set(access.ROLES_FOR[rule]), roles, rule)
        self.assertEqual(access.RULES["create_campaign"], "create")
        self.assertEqual(access.RULES["replace_world"], "catalog-change")
        self.assertEqual(access.RULES["get_world"], "catalog-read")
        self.assertEqual({access.RULES[op] for op in access.PLAYER}, {"player"})
        for op in ("list_campaign_members", "set_campaign_member", "remove_campaign_member", "change_scene",
                   "change_cast", "preview_turn", "list_checkpoints", "rollback_campaign", "branch_campaign",
                   "export_campaign", "delete_campaign", "get_campaign", "offer_moves"):
            self.assertEqual(access.RULES[op], "gm", op)

    def test_the_caller_is_kept_for_the_request(self):
        seen = []
        with mock.patch.object(auth, "_caller") as var:
            var.set.side_effect = seen.append
            self.call("GET", f"/api/v1/projects/{PROJECT}/worlds", minted.mint("editor", sub="u-ed"))
        self.assertEqual([(c.account_id, c.project_id, c.project_role) for c in seen], [("u-ed", PROJECT, "editor")])

    def test_keys_that_cant_be_fetched_are_a_503_never_allow(self):
        from bifrost.auth.tokens import AuthError

        async def down(token):
            raise AuthError("sign-in keys can't be fetched", "auth-unavailable")
        app = FastAPI()
        deps = api.CampaignDeps(tenant=lambda p: open_tenant(Path(self._tmp.name), p), model=StubModel,
                                context_tokens=None, verify=down, require_caller=True)
        app.include_router(api.build_router(deps))
        api.install(app)
        r = TestClient(app).get(f"/api/v1/projects/{PROJECT}/worlds",
                                headers={"Authorization": f"Bearer {minted.mint()}"})
        self.assertEqual((r.status_code, r.json()["type"]), (503, api.PROBLEM + "auth-unavailable"))

    def test_off_nothing_changes(self):
        app = FastAPI()
        deps = api.CampaignDeps(tenant=lambda p: open_tenant(Path(self._tmp.name), p), model=StubModel,
                                context_tokens=None, require_caller=False)
        app.include_router(api.build_router(deps))
        api.install(app)
        self.assertEqual(TestClient(app).get(f"/api/v1/projects/{PROJECT}/worlds").status_code, 200)
        with mock.patch.dict("os.environ", {"NE_REQUIRE_CALLER": "0"}):
            self.assertFalse(auth.required())
        with mock.patch.dict("os.environ", {"NE_REQUIRE_CALLER": "1"}):
            self.assertTrue(auth.required())


class Members(unittest.TestCase):
    """jp-parent's table for a real campaign: its GM, its two players, a removed one, and project roles that
    aren't members. Ana and Bo play; the GM is the account that made the campaign."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

        async def tokens() -> int:
            return 8192
        self.model = StubModel()
        self.model.tokens = ["The ferry docks."]
        deps = api.CampaignDeps(tenant=lambda p: open_tenant(self.root, p), model=lambda: self.model,
                                context_tokens=tokens, jobs=MemoryJobs(abort_delays=()), verify=minted.verifier,
                                require_caller=True)
        app = FastAPI()
        app.include_router(api.build_router(deps))
        api.install(app)
        self.c = TestClient(app)
        self.tok = {"gm": minted.mint("tester", sub="gm"), "ana": minted.mint(None, sub="acct-ana"),
                    "bo": minted.mint(None, sub="acct-bo"), "owner": minted.mint("owner", sub="boss"),
                    "editor": minted.mint("editor", sub="ed"), "viewer": minted.mint("viewer", sub="vi")}
        self.base = f"/api/v1/projects/{PROJECT}"
        ids = {}
        for name in ("Ana", "Bo"):
            r = self.req("POST", "/players", "owner", json={"name": name})
            self.assertEqual(r.status_code, 201, r.text)
            ids[name] = r.json()["id"]
        self.ana, self.bo = ids["Ana"], ids["Bo"]
        w = self.req("POST", "/worlds", "owner", json={"name": "Harbor"})
        r = self.req("POST", "/campaigns", "gm", json={"world_id": w.json()["id"], "player_ids": [self.ana, self.bo]})
        self.assertEqual(r.status_code, 201, r.text)
        self.cid = r.json()["campaign"]["id"]
        self.camp = f"/campaigns/{self.cid}"
        for who, pid in (("acct-ana", self.ana), ("acct-bo", self.bo)):
            r = self.req("PUT", f"{self.camp}/members/{who}", "gm", json={"role": "player", "player_id": pid})
            self.assertEqual(r.status_code, 200, r.text)

    def req(self, method, path, who, **kw):
        headers = {"Authorization": f"Bearer {self.tok[who]}"} if who else {}
        return self.c.request(method, self.base + path, headers=headers, **kw)

    def test_the_creator_is_gm_and_the_players_are_listed(self):
        r = self.req("GET", f"{self.camp}/members", "gm")
        self.assertEqual(sorted((m["account_id"], m["role"], m["player_id"]) for m in r.json()["items"]),
                         [("acct-ana", "player", self.ana), ("acct-bo", "player", self.bo), ("gm", "gm", None)])

    def test_the_table_for_a_campaigns_routes(self):
        gm_only = [("GET", ""), ("GET", "/members"), ("GET", "/checkpoints"), ("GET", "/debug"),
                   ("GET", "/export"), ("POST", "/scene"), ("POST", "/moves")]
        for method, path in gm_only:
            for who, status in (("gm", None), ("ana", 404), ("owner", 404), ("editor", 404), ("viewer", 404)):
                with self.subTest(route=path, who=who):
                    r = self.req(method, self.camp + path, who, json={} if method == "POST" else None)
                    if status is None:
                        self.assertNotIn(r.status_code, (401, 403, 404), r.text)
                    else:
                        self.assertEqual(r.status_code, status, r.text)
        for who, status in (("gm", 200), ("ana", 200), ("bo", 200), ("owner", 404), ("editor", 404),
                            ("viewer", 404)):
            with self.subTest(route="player-view", who=who):
                q = {"player_id": self.ana} if who == "gm" else None
                r = self.req("GET", f"{self.camp}/player-view", who, params=q)
                self.assertEqual(r.status_code, status, r.text)

    def test_a_player_sees_their_own_character_without_naming_it(self):
        for who, pid in (("ana", self.ana), ("bo", self.bo)):
            r = self.req("GET", f"{self.camp}/player-view", who)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["me"]["id"], pid)

    def test_a_player_naming_another_character_is_403(self):
        r = self.req("GET", f"{self.camp}/player-view", "ana", params={"player_id": self.bo})
        self.assertEqual((r.status_code, r.json()["detail"]), (403, auth.NOT_YOURS))
        r = self.req("POST", f"{self.camp}/turn", "ana",
                     json={"view": "player", "actions": [{"player_id": self.bo, "text": "I wave."}]})
        self.assertEqual((r.status_code, r.json()["detail"]), (403, auth.NOT_YOURS))

    def test_a_player_plays_only_in_the_players_view(self):
        r = self.req("POST", f"{self.camp}/turn", "ana", json={"input": "I wave."})
        self.assertEqual((r.status_code, r.json()["detail"]), (403, auth.PLAYER_VIEW))
        r = self.req("GET", f"{self.camp}/scenario", "ana", params={"secrets": "true"})
        self.assertEqual((r.status_code, r.json()["detail"]), (403, auth.PLAYER_VIEW))
        r = self.req("POST", f"{self.camp}/turn", "ana", json={"view": "player", "input": "I wave."})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("event: done", r.text)

    def test_removal_takes_effect_at_once(self):
        token = self.tok["bo"]
        self.assertEqual(self.req("GET", f"{self.camp}/player-view", "bo").status_code, 200)
        r = self.req("DELETE", f"{self.camp}/members/acct-bo", "gm")
        self.assertEqual(r.status_code, 200, r.text)
        r = self.req("GET", f"{self.camp}/player-view", "bo")         # the same token, still valid
        self.assertEqual((r.status_code, r.json()["detail"]), (403, auth.REMOVED))
        self.assertEqual(self.tok["bo"], token)
        items = self.req("GET", f"{self.camp}/members", "gm").json()["items"]
        self.assertNotIn("acct-bo", [m["account_id"] for m in items])
        self.assertEqual([c["id"] for c in self.req("GET", "/campaigns", "bo").json()["items"]], [])

    def test_a_character_that_leaves_takes_its_player_with_it(self):
        r = self.req("DELETE", f"{self.camp}/players/{self.bo}", "gm")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.req("GET", f"{self.camp}/player-view", "bo").status_code, 403)

    def test_the_gm_rules_for_members(self):
        cases = [({"role": "gm", "player_id": self.ana}, members.GM_PLAYS_NONE),
                 ({"role": "player"}, members.NAME_ONE),
                 ({"role": "player", "player_id": "nobody"}, members.NOT_IN),
                 ({"role": "player", "player_id": self.ana}, members.TAKEN)]
        for body, why in cases:
            with self.subTest(body=body):
                r = self.req("PUT", f"{self.camp}/members/acct-cy", "gm", json=body)
                self.assertEqual((r.status_code, r.json()["detail"]), (400, why))
        r = self.req("DELETE", f"{self.camp}/members/gm", "gm")
        self.assertEqual((r.status_code, r.json()["detail"]), (400, members.KEEP_A_GM))
        r = self.req("PUT", f"{self.camp}/members/gm", "gm", json={"role": "player", "player_id": self.ana})
        self.assertEqual(r.status_code, 400)
        # A second GM, then the first may step down.
        self.assertEqual(self.req("PUT", f"{self.camp}/members/ed", "gm", json={"role": "gm"}).status_code, 200)
        self.assertEqual(self.req("DELETE", f"{self.camp}/members/gm", "gm").status_code, 200)
        self.assertEqual(self.req("GET", self.camp, "editor").status_code, 200)
        self.assertEqual(self.req("GET", self.camp, "gm").status_code, 403)

    def test_a_player_cant_change_members(self):
        r = self.req("PUT", f"{self.camp}/members/acct-ana", "ana", json={"role": "gm"})
        self.assertEqual(r.status_code, 404)

    def test_each_caller_lists_their_own_campaigns(self):
        for who, n in (("gm", 1), ("ana", 1), ("owner", 0), ("viewer", 0)):
            with self.subTest(who=who):
                self.assertEqual(len(self.req("GET", "/campaigns", who).json()["items"]), n)

    def test_a_campaign_without_a_gm_is_the_owners(self):
        # Made before members, or while the check was off (D-49): no rows at all.
        from campaign import service
        t = open_tenant(self.root, PROJECT)
        w = t.catalog.worlds.list()[0]
        old = service.start(t, w.id, self.ana).campaign.id
        self.assertEqual(self.req("GET", f"/campaigns/{old}", "owner").status_code, 200)
        self.assertEqual(self.req("GET", f"/campaigns/{old}", "editor").status_code, 404)
        self.assertEqual(self.req("GET", f"/campaigns/{old}", "ana").status_code, 404)
        self.assertIn(old, [c["id"] for c in self.req("GET", "/campaigns", "owner").json()["items"]])
        # Once the owner names a GM, it is theirs alone.
        self.assertEqual(self.req("PUT", f"/campaigns/{old}/members/ed", "owner", json={"role": "gm"}).status_code, 200)
        self.assertEqual(self.req("GET", f"/campaigns/{old}", "owner").status_code, 404)
        self.assertEqual(self.req("GET", f"/campaigns/{old}", "editor").status_code, 200)

    def test_branch_and_import_make_their_maker_gm(self):
        r = self.req("POST", f"{self.camp}/branch", "gm", json={"revision": 1})
        self.assertEqual(r.status_code, 201, r.text)
        new = r.json()["campaign"]["id"]
        items = self.req("GET", f"/campaigns/{new}/members", "gm").json()["items"]
        self.assertEqual([(m["account_id"], m["role"]) for m in items], [("gm", "gm")])
        self.assertEqual(self.req("GET", f"/campaigns/{new}/player-view", "ana").status_code, 404)

    def test_members_go_with_their_campaign(self):
        self.assertEqual(self.req("DELETE", self.camp, "gm").status_code, 200)
        self.assertEqual(self.req("GET", f"{self.camp}/members", "gm").status_code, 404)


if __name__ == "__main__":
    unittest.main()
