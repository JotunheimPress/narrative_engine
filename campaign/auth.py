"""narrative_engine requires a caller (SEVERAL_PLAYERS_PLAN.md S-9, jp-parent docs/spec-shared-auth.md S-5).

Off unless `NE_REQUIRE_CALLER=1`: with it off nothing here runs, and bifrost needn't be installed. On, every
`/api/v1/projects/{project_id}/…` route checks the caller before anything else (`check`, a router dependency):

- a Bearer token, verified against jp-auth's keys (`NE_AUTH_JWKS_URL`, through bifrost's `JwksCache`): none, a bad
  one or an expired one is 401 `unauthenticated`; keys that can't be fetched are 503 `auth-unavailable`, never
  "allow";
- a token for another project than the path's: 404, so ids can't be probed;
- the route's rule (`access.RULES`) and the token's project role (`access.ROLES_FOR`): no right is 404 too;
- a campaign's own routes (rules `gm` and `player`, S-10) go by the caller's membership (`campaign/members.py`),
  not their project role (jp-parent D-2, D-3): the GM has both, a player only `player` routes, for their own
  character (403 "that isn't your character") and in the player's view (`access.PLAYER` args). A removed member
  is told so (403).

The verified caller is kept for the request (`caller()`); a player's routes read their character from it
(`own_player`). The token itself is
still `auth_context`'s, forwarded to npc_maker and never stored or logged.
"""
from __future__ import annotations

import contextvars
import os
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable, List, Optional

from fastapi import Request

from campaign import access
from campaign.auth_context import bearer


@dataclass(frozen=True)
class Caller:
    account_id: str
    project_id: str
    project_role: Optional[str]          # None: no project role (a player invited to a campaign has none)
    kind: str = "user"
    campaign_role: Optional[str] = None  # on a campaign's own route: "gm" or "player"
    player_id: Optional[str] = None      # a player's character


NOT_YOURS = "that isn't your character"
REMOVED = "you're no longer in this campaign"
PLAYER_VIEW = "a player plays in the player's view"

class AuthProblem(Exception):
    """A refusal, as one of the contract's problem types."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail)
        self.code = code


STATUS = {"unauthenticated": (401, "Sign in first"), "not-found": (404, "Not found"),
          "auth-unavailable": (503, "Sign-in can't be checked right now"), "forbidden": (403, "Not allowed")}

_caller: contextvars.ContextVar[Optional[Caller]] = contextvars.ContextVar("verified_caller", default=None)


def caller() -> Optional[Caller]:
    """The verified caller of this request, or None (not required, or a public route)."""
    return _caller.get()


def required() -> bool:
    return os.environ.get("NE_REQUIRE_CALLER", "0") == "1"


Verify = Callable[[str], Awaitable[Any]]          # token -> bifrost Claims; raises bifrost's AuthError


def jwks_verifier(url: Optional[str] = None) -> Verify:
    """bifrost's `JwksCache` on `NE_AUTH_JWKS_URL` (Q-2), made on first use."""
    import httpx
    from bifrost.auth.jwks import JwksCache
    where = url or os.environ.get("NE_AUTH_JWKS_URL", "")
    if not where:
        raise RuntimeError("NE_REQUIRE_CALLER=1 needs NE_AUTH_JWKS_URL")
    cache = JwksCache(where, httpx.AsyncClient())
    return cache.verify


def own_player(given: str) -> str:
    """The player character a player route answers for: a player's own (D-12), else what the request named."""
    c = caller()
    return c.player_id if c is not None and c.campaign_role == "player" and c.player_id else given


Members = Callable[[str, str], List[Any]]        # (project, campaign) -> its CampaignMember rows; CampaignError if none


async def _args(request: Request) -> dict:
    """The values a player route was called with: the query, then a JSON body's top level."""
    out = dict(request.query_params)
    if request.method in ("POST", "PUT", "PATCH"):
        try:
            body = await request.json()
        except Exception:
            body = None
        if isinstance(body, dict):
            out.update({k: v for k, v in body.items() if k not in out})
    return out


def _false(v) -> bool:
    return v in (None, False, "false", "False", "0", "")


async def _as_member(request: Request, op: str, rule: str, who: Caller, members: Members) -> Caller:
    from campaign import members as m
    from campaign.ports import CampaignError
    project, campaign = request.path_params.get("project_id"), request.path_params.get("campaign_id")
    try:
        rows = members(project, campaign)
    except CampaignError:
        raise AuthProblem("not-found") from None
    mine, removed = m.whose(rows, who.account_id, who.project_role)
    if mine is None:
        raise AuthProblem("forbidden", REMOVED) if removed else AuthProblem("not-found")
    if mine.role == "player":
        if rule != "player":
            raise AuthProblem("not-found")
        args = await _args(request)
        for name, want in access.PLAYER[op]["args"].items():
            got = args.get(name)
            if want == access.VIEWER:
                if got and got != mine.player_id:
                    raise AuthProblem("forbidden", NOT_YOURS)
            elif want is False:
                if not _false(got):
                    raise AuthProblem("forbidden", PLAYER_VIEW)
            elif got != want:
                raise AuthProblem("forbidden", PLAYER_VIEW)
        actions = args.get("actions") or []
        if any(isinstance(a, dict) and a.get("player_id") not in (None, mine.player_id) for a in actions):
            raise AuthProblem("forbidden", NOT_YOURS)
    return replace(who, campaign_role=mine.role, player_id=mine.player_id)


def checker(verify: Optional[Verify] = None, require: Optional[bool] = None,
            members: Optional[Members] = None) -> Callable[[Request], Awaitable[None]]:
    """The router dependency. `verify` and `require` are for tests; by default the environment decides. `members`
    reads a campaign's members, for its own routes."""
    made: list = []

    async def check(request: Request) -> None:
        if not (required() if require is None else require):
            return
        route = request.scope.get("route")
        op = getattr(route, "operation_id", None) or ""
        rule = access.RULES.get(op)
        if rule is None:
            raise AuthProblem("not-found", "this route has no rule")      # never "allow" an unplaced route
        if rule == "public":
            return
        token = bearer(request.headers.get("authorization"))
        if token is None or len(request.headers.getlist("authorization")) != 1:
            raise AuthProblem("unauthenticated", "a Bearer token is needed")
        fn = verify
        if fn is None:
            if not made:
                made.append(jwks_verifier())
            fn = made[0]
        from bifrost.auth.tokens import AuthError
        try:
            claims = await fn(token)
        except AuthError as exc:
            code = exc.code if exc.code in STATUS else "unauthenticated"
            raise AuthProblem(code, str(exc)) from None
        project = request.path_params.get("project_id")
        if claims.project_id is None or claims.project_id != project:
            raise AuthProblem("not-found")
        who = Caller(account_id=claims.sub, project_id=claims.project_id, project_role=claims.role, kind=claims.kind)
        if rule in access.CAMPAIGN_RULES:
            if members is None:
                raise AuthProblem("not-found", "no members to check")
            who = await _as_member(request, op, rule, who, members)
        elif claims.role not in access.ROLES_FOR[rule]:
            raise AuthProblem("not-found")
        _caller.set(who)

    return check
