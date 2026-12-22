"""Tokens signed with a key made for the test run, and a verifier for them (SEVERAL_PLAYERS_PLAN.md S-9).
`NE_REQUIRE_CALLER=1 .venv/bin/python -m unittest …` runs the API tests with the caller check on: `ApiBase` then
sends an owner's token for its project on every request."""
from __future__ import annotations

import os
import time
from typing import Optional

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from bifrost.auth.tokens import Claims, sign, verify

KID = "test-key"
_KEY = Ed25519PrivateKey.generate()
_OTHER = Ed25519PrivateKey.generate()                  # a key jp-auth never published


def on() -> bool:
    return os.environ.get("NE_REQUIRE_CALLER", "0") == "1"


def mint(role: Optional[str] = "owner", project: Optional[str] = "local", sub: str = "u-owner", *,
         expired: bool = False, foreign: bool = False, kind: str = "user") -> str:
    now = time.time() - (3600 if expired else 0)
    claims = Claims.new(sub, kind, project_id=project, role=role if project else None, now=now)
    return sign(claims, _OTHER if foreign else _KEY, KID)


_CACHE: dict = {}
_WHOSE: dict = {}                                       # token -> (project, role, sub)


def token_for(project: str, role: str = "owner", sub: str = "u1") -> str:
    """One token per project and role for the whole run, so a stand-in npc_maker can know it by its text."""
    key = (project, role, sub)
    if key not in _CACHE:
        _CACHE[key] = mint(role, project, sub)
        _WHOSE[_CACHE[key]] = key
    return _CACHE[key]


class ProjectToken(httpx.Auth):
    """httpx auth for a test client: a request with no Authorization header gets the owner's token for the project
    its path names."""

    def auth_flow(self, request):
        path = request.url.path
        if path.startswith("/api/v1/projects/"):
            project = path.split("/")[4]
            given = request.headers.get("authorization", "")[7:]
            if not given:
                request.headers["Authorization"] = f"Bearer {token_for(project)}"
            elif given in _WHOSE and _WHOSE[given][0] != project:     # a client keeps one token per project
                _, role, sub = _WHOSE[given]
                request.headers["Authorization"] = f"Bearer {token_for(project, role, sub)}"
        yield request


def role_of(token: str) -> Optional[str]:
    """The role a token of this run was made with, or None."""
    return _WHOSE[token][1] if token in _WHOSE else None


def app_kw() -> dict:
    """CampaignDeps' caller check for a test app: on, with this run's keys, when the suite runs with it on."""
    return {"verify": verifier, "require_caller": True} if on() else {}


async def verifier(token: str):
    return verify(token, {KID: _KEY.public_key()})
