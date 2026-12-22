"""narrative_engine requires a caller (SEVERAL_PLAYERS_PLAN.md S-9, jp-parent docs/spec-shared-auth.md S-5).

Off unless `NE_REQUIRE_CALLER=1`: with it off nothing here runs, and bifrost needn't be installed. On, every
`/api/v1/projects/{project_id}/…` route checks the caller before anything else (`check`, a router dependency):

- a Bearer token, verified against jp-auth's keys (`NE_AUTH_JWKS_URL`, through bifrost's `JwksCache`): none, a bad
  one or an expired one is 401 `unauthenticated`; keys that can't be fetched are 503 `auth-unavailable`, never
  "allow";
- a token for another project than the path's: 404, so ids can't be probed;
- the route's rule (`access.RULES`) and the token's project role (`access.ROLES_FOR`): no right is 404 too.

The verified caller is kept for the request (`caller()`), for the campaign roles of S-10. The token itself is
still `auth_context`'s, forwarded to npc_maker and never stored or logged.
"""
from __future__ import annotations

import contextvars
import os
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Optional

from fastapi import Request

from campaign import access
from campaign.auth_context import bearer


@dataclass(frozen=True)
class Caller:
    account_id: str
    project_id: str
    project_role: Optional[str]          # None: no project role (a player invited to a campaign has none)
    kind: str = "user"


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


def checker(verify: Optional[Verify] = None, require: Optional[bool] = None) -> Callable[[Request], Awaitable[None]]:
    """The router dependency. `verify` and `require` are for tests; by default the environment decides."""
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
        if claims.role not in access.ROLES_FOR[rule]:
            raise AuthProblem("not-found")
        _caller.set(Caller(account_id=claims.sub, project_id=claims.project_id, project_role=claims.role,
                           kind=claims.kind))

    return check
