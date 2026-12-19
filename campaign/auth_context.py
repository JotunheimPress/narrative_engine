"""The caller's token, for the npc_maker calls a request makes (NPC_MAKER_TEMPLATES_PLAN.md S-3, D-2).

`Caller` (pure ASGI middleware, installed by `campaign.api.install`) reads `Authorization: Bearer …` and keeps it
in a context variable for the rest of the request, a streamed reply included. Context variables follow
`asyncio.to_thread` and Starlette's thread pool, so the synchronous `Collection` calls see it too.

narrative_engine never verifies the token: npc_maker does, on every call (jp-parent#14). The role is read
from its claims without checking the signature, only to decide whether a read may refresh the mirror (D-5).
The token is never stored, logged, or put in an error.

Background work (`detached`) runs with no token: a memory job outlives the request, and its token expires
(likely failure 2), so it reads the mirror.
"""
from __future__ import annotations

import base64
import contextvars
import json
from typing import Any, Awaitable, Optional, TypeVar

T = TypeVar("T")

_token: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("caller_token", default=None)
SECRET_ROLES = ("owner", "editor")              # npc_maker's roles that may read secrets (services/access.py)


def caller_token() -> Optional[str]:
    return _token.get()


def caller_role() -> Optional[str]:
    """The `role` claim of the caller's token, unverified; None if there is no token or it isn't a JWT."""
    tok = _token.get()
    if not tok or tok.count(".") != 2:
        return None
    part = tok.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (ValueError, TypeError):
        return None
    role = claims.get("role") if isinstance(claims, dict) else None
    return role if isinstance(role, str) else None


def reads_secrets() -> bool:
    return caller_role() in SECRET_ROLES


def bearer(header: Optional[str]) -> Optional[str]:
    if not header:
        return None
    scheme, _, value = header.strip().partition(" ")
    value = value.strip()
    return value if scheme.lower() == "bearer" and value and " " not in value else None


class Caller:
    """ASGI middleware: the request's Bearer token in `caller_token()` until the response is sent."""

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        header = next((v.decode("latin-1") for k, v in scope.get("headers") or [] if k == b"authorization"), None)
        mark = _token.set(bearer(header))
        try:
            await self.app(scope, receive, send)
        finally:
            _token.reset(mark)


async def detached(work: Awaitable[T]) -> T:
    """Await `work` with no caller token. Start a task with it (`create_task(detached(...))`): the task's
    copy of the context loses the token, the request's keeps it."""
    _token.set(None)
    return await work


class as_caller:
    """`with as_caller(token):` for tests and command-line tools."""

    def __init__(self, token: Optional[str]):
        self.token, self.mark = token, None

    def __enter__(self) -> "as_caller":
        self.mark = _token.set(self.token)
        return self

    def __exit__(self, *_: Any) -> None:
        _token.reset(self.mark)
