"""A stand-in for npc_maker's NPC and portrait routes, as an httpx transport: tests never reach a running
npc_maker. It keeps what npc_maker keeps (revisions, archive, portraits apart from the card) and records each
request, so a test can see what was sent.

    stub = NpcMakerStub(); NpcMaker("p1", "tok", transport=stub.transport())
"""
from __future__ import annotations

import itertools
import json
import re
from typing import Any, Callable, Dict, List, Optional

import httpx

from campaign.tests import minted

FULL, TESTER = "full", "tester"
_PATH = re.compile(r"^/api/v1/projects/(?P<project>[^/]+)/npcs(?:/(?P<id>[^/]+)(?:/(?P<sub>[a-z-]+))?)?$")


class NpcMakerStub:
    def __init__(self, tokens: Optional[Dict[str, str]] = None, project: str = "p1"):
        self.tokens = tokens if tokens is not None else {"tok": FULL, "tester-tok": TESTER}
        self.project = project
        self.npcs: Dict[str, Dict[str, Any]] = {}
        self.portraits: Dict[str, tuple] = {}
        self.requests: List[httpx.Request] = []
        self.fail: Optional[Callable[[httpx.Request], Optional[httpx.Response]]] = None
        self.keep: Callable[[dict], dict] = lambda card: card     # how npc_maker reshapes a card it stores
        self._ids = itertools.count(1)
        self._clock = itertools.count(1)

    def _touch(self, n: dict) -> None:
        n["updated_at"] = f"2026-12-14T00:00:00.{next(self._clock):06d}Z"

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # what npc_maker would hold, for tests
    def add(self, card: dict, npc_id: Optional[str] = None) -> dict:
        n = {"id": npc_id or f"npc-{next(self._ids)}", "project_id": self.project, "revision": 1,
             "name": card.get("name", ""), "tags": list(card.get("tags") or []), "has_portrait": False,
             "archived": None, "created_at": "2026-12-14T00:00:00Z", "updated_at": "2026-12-14T00:00:00Z",
             "card": self.keep(json.loads(json.dumps(card)))}
        self.npcs[n["id"]] = n
        return n

    def edit(self, npc_id: str, **fields: Any) -> dict:
        """An edit made in npc_maker's own app."""
        n = self.npcs[npc_id]
        n["card"] = {**n["card"], **fields}
        n["revision"] += 1
        n["name"] = n["card"].get("name", n["name"])
        self._touch(n)
        return n

    def repaint(self, npc_id: str, raw: Optional[bytes], kind: str = "image/png") -> None:
        """A portrait changed in npc_maker's app: its revision stays, `updated_at` moves."""
        if raw is None:
            self.portraits.pop(npc_id, None)
        else:
            self.portraits[npc_id] = (kind, raw)
        self.npcs[npc_id]["has_portrait"] = raw is not None
        self._touch(self.npcs[npc_id])

    @staticmethod
    def _problem(status: int, code: str, detail: str = "", **extra: Any) -> httpx.Response:
        return httpx.Response(status, json={"type": "urn:jotunheim:problem:" + code, "status": status,
                                            "detail": detail, **extra},
                              headers={"Content-Type": "application/problem+json"})

    def _out(self, n: dict, role: str) -> dict:
        out = json.loads(json.dumps(n))
        if role != FULL:
            book = out["card"].get("character_book") or {}
            book["entries"] = [e for e in book.get("entries") or [] if e.get("visibility") != "secret"]
            ext = out["card"].get("extensions") or {}
            ext.pop("narrative_engine", None)
        return out

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail is not None:
            r = self.fail(request)
            if r is not None:
                return r
        auth = request.headers.get("Authorization", "")
        role = self.tokens.get(auth[7:]) if auth.startswith("Bearer ") else None
        if role is None and auth.startswith("Bearer ") and minted.on():        # S-9: the suite with the check on
            role = {"owner": FULL, "editor": FULL, "tester": TESTER}.get(minted.role_of(auth[7:]) or "")
        if role is None:
            return self._problem(401, "unauthenticated", "sign in again")
        m = _PATH.match(request.url.path)
        if not m or m["project"] != self.project:
            return self._problem(404, "not-found", "no such project")
        npc_id, sub, method = m["id"], m["sub"], request.method
        writes = method in ("POST", "PUT", "DELETE")
        if writes and role != FULL:
            return self._problem(403, "forbidden", f"a {role} can't do that in this project")
        if npc_id is None:
            if method == "GET":
                return httpx.Response(200, json=[self._out(n, role) for n in self.npcs.values() if not n["archived"]])
            card = json.loads(request.content)["card"]
            if not card.get("name"):
                return self._problem(422, "invalid-request", "card.name: required")
            return httpx.Response(201, json=self._out(self.add(card), role))
        n = self.npcs.get(npc_id)
        if n is None:
            return self._problem(404, "not-found", "no such NPC")
        if sub is None:
            if method == "GET":
                return httpx.Response(200, json=self._out(n, role))
            body = json.loads(request.content)
            if n["archived"]:
                return self._problem(409, "conflict", "it is archived", archived=True)
            if body["revision"] != n["revision"]:
                return self._problem(409, "conflict", "this was changed since that revision", revision=n["revision"])
            n["card"], n["revision"], n["name"] = self.keep(body["card"]), n["revision"] + 1, body["card"]["name"]
            self._touch(n)
            return httpx.Response(200, json=self._out(n, role))
        if sub == "archive":
            n["archived"] = "2026-12-14T01:00:00Z"
            self._touch(n)
            return httpx.Response(200, json=self._out(n, role))
        if sub == "portrait":
            if method == "GET":
                if npc_id not in self.portraits:
                    return self._problem(404, "not-found", "no portrait")
                kind, raw = self.portraits[npc_id]
                return httpx.Response(200, content=raw, headers={"Content-Type": kind})
            if n["archived"]:
                return self._problem(409, "conflict", "it is archived", archived=True)
            if method == "PUT":
                self.portraits[npc_id] = (request.headers["Content-Type"], request.content)
                n["has_portrait"] = True
            else:
                self.portraits.pop(npc_id, None)
                n["has_portrait"] = False
            self._touch(n)
            return httpx.Response(200, json=self._out(n, role))
        return self._problem(404, "not-found", "no such route")
