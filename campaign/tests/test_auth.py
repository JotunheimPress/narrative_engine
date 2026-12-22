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

from campaign import access, api, auth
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
                    if access.RULES[op] == "public":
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
        # campaign for owner, editor and tester. The campaign's GM and players come in S-10 (D-44).
        want = {"catalog-read": {"owner", "editor", "tester", "viewer"}, "catalog-change": {"owner", "editor"},
                "create": {"owner", "editor", "tester"}}
        for rule, roles in want.items():
            self.assertEqual(set(access.ROLES_FOR[rule]), roles, rule)
        self.assertEqual(access.RULES["create_campaign"], "create")
        self.assertEqual(access.RULES["replace_world"], "catalog-change")
        self.assertEqual(access.RULES["get_world"], "catalog-read")
        self.assertEqual({access.RULES[op] for op in access.PLAYER}, {"player"})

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


if __name__ == "__main__":
    unittest.main()
