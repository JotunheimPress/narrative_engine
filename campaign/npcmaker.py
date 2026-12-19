"""A client for npc_maker's NPC and portrait routes (NPC_MAKER_TEMPLATES_PLAN.md S-2).

One project, one caller's token (D-2): every call sends it as `Authorization: Bearer`, and nowhere else (never
in a URL, a log line or an error message). npc_maker's answers become the ports' errors:

| npc_maker                         | here                                   |
|-----------------------------------|----------------------------------------|
| 404                               | `NotFound`                             |
| 409, the NPC archived             | `NotFound` (it is deleted, to us: D-6) |
| 409 otherwise                     | `RevisionClash` (`.revision`: current) |
| 401, 403                          | `Denied`, a `Refused` with `.status`   |
| 400, 413, 422                     | `Refused`                              |
| 503, other 5xx, no answer in time | `StoreUnavailable`                     |

Synchronous, like the `Collection` port it serves.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

from campaign.ports import NotFound, Refused, RevisionClash, StoreUnavailable

DEFAULT_URL = "http://npc_maker:7865"
TIMEOUT = 10.0                         # seconds, per call
PORTRAIT_TYPES = ("image/png", "image/jpeg", "image/webp")


def base_url() -> str:
    return (os.environ.get("NPC_MAKER_URL") or DEFAULT_URL).rstrip("/")


class Denied(Refused):
    """npc_maker refused the caller: no token, an expired one (401) or a role that can't (403)."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


class Clash(RevisionClash):
    def __init__(self, message: str, revision: Optional[int]):
        super().__init__(message)
        self.revision = revision


def _detail(r: httpx.Response) -> Tuple[str, Dict[str, Any]]:
    try:
        body = r.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    text = body.get("detail") or body.get("title") or f"npc_maker answered {r.status_code}"
    return str(text), body


def _raise(r: httpx.Response) -> None:
    if r.status_code < 400:
        return
    text, body = _detail(r)
    s = r.status_code
    if s == 404:
        raise NotFound(text)
    if s == 409:
        if body.get("archived"):
            raise NotFound(text)
        rev = body.get("revision")
        raise Clash(text, rev if isinstance(rev, int) else None)
    if s in (401, 403):
        raise Denied(text, s)
    if s in (400, 413, 422):
        raise Refused(text)
    raise StoreUnavailable(f"npc_maker: {text}")


class NpcMaker:
    """npc_maker's NPCs in one project, as one caller."""

    def __init__(self, project_id: str, token: str, url: Optional[str] = None,
                 transport: Optional[httpx.BaseTransport] = None, timeout: float = TIMEOUT):
        if not token:
            raise Denied("sign in to change characters", 401)
        self._base = f"{(url or base_url()).rstrip('/')}/api/v1/projects/{quote(project_id, safe='')}/npcs"
        self._http = httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=timeout,
                                  transport=transport, follow_redirects=False)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "NpcMaker":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _call(self, method: str, path: str = "", **kw: Any) -> httpx.Response:
        try:
            r = self._http.request(method, self._base + path, **kw)
        except httpx.TimeoutException:
            raise StoreUnavailable("npc_maker didn't answer in time") from None
        except httpx.HTTPError as exc:
            raise StoreUnavailable(f"npc_maker can't be reached ({type(exc).__name__})") from None
        _raise(r)
        return r

    @staticmethod
    def _one(npc_id: str) -> str:
        return "/" + quote(npc_id, safe="")

    # NPCs: each an `NpcOut` dict, {id, revision, name, tags, has_portrait, archived, card, …}
    def list(self) -> List[Dict[str, Any]]:
        """Every NPC not archived, with its card (npc_maker's list isn't paged)."""
        out = self._call("GET").json()
        if not isinstance(out, list):                   # not the answer this client knows: never "no NPCs"
            raise StoreUnavailable("npc_maker's list wasn't a list")
        return [n for n in out if isinstance(n, dict) and not n.get("archived")]

    def get(self, npc_id: str) -> Dict[str, Any]:
        return self._call("GET", self._one(npc_id)).json()

    def create(self, card: Dict[str, Any]) -> Dict[str, Any]:
        return self._call("POST", json={"card": card}).json()

    def update(self, npc_id: str, card: Dict[str, Any], revision: int) -> Dict[str, Any]:
        return self._call("PUT", self._one(npc_id), json={"card": card, "revision": revision}).json()

    def archive(self, npc_id: str) -> Dict[str, Any]:
        return self._call("POST", self._one(npc_id) + "/archive").json()

    # Portraits
    def portrait(self, npc_id: str) -> Optional[bytes]:
        """The portrait's bytes, or None when it has none."""
        try:
            return self._call("GET", self._one(npc_id) + "/portrait").content
        except NotFound:
            return None

    def set_portrait(self, npc_id: str, image: bytes) -> Dict[str, Any]:
        kind = ("image/png" if image.startswith(b"\x89PNG") else "image/jpeg" if image[:2] == b"\xff\xd8"
                else "image/webp" if image[8:12] == b"WEBP" else None)
        if kind is None:
            raise Refused("a portrait is a PNG, JPEG or WebP picture")
        return self._call("PUT", self._one(npc_id) + "/portrait", content=image,
                          headers={"Content-Type": kind}).json()

    def drop_portrait(self, npc_id: str) -> None:
        try:
            self._call("DELETE", self._one(npc_id) + "/portrait")
        except NotFound:
            pass
