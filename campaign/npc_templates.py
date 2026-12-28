"""A project's templates, from npc_maker once the project is switched over (NPC_MAKER_TEMPLATES_PLAN.md S-4).

`SourcedTemplates` is `Catalog.templates`. Its project's `template_source` record says where characters live:

- `local` (no record, as every project today): the template records, as before.
- `npc_maker`: npc_maker holds them (D-1). The template records become a mirror of the project's NPCs, read by
  everything (background jobs, a request without a token, npc_maker down), and refreshed from npc_maker at
  most every `MIRROR_TTL` seconds, by a request whose token reads secrets (D-5). Writes go to npc_maker first,
  with the caller's token (D-2, D-8), then the mirror. Delete archives the NPC (D-6).

An `npc_link` record per template maps its id to the NPC's (D-3), with the revision, `updated_at` and card as
npc_maker last returned them: a refresh skips an NPC whose revision and `updated_at` are unchanged (a portrait
change moves only `updated_at`), and `npc_card.template_from_npc` reads an edit made there field by field
against that card (D-9).
"""
from __future__ import annotations

import base64
import binascii
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Literal, Optional, Set

from pydantic import BaseModel

from campaign import adventure, auth_context, npc_card
from campaign.hub_out import known_as
from campaign.models import Template
from campaign.npcmaker import Denied, NpcMaker
from campaign.ports import CampaignError, Collection, NotFound, StoreUnavailable

log = logging.getLogger(__name__)

MIRROR_TTL = 5.0                  # seconds between refreshes of one project's mirror
SOURCE_ID = "templates"
LOCAL, NPC_MAKER = "local", "npc_maker"


class TemplateSource(BaseModel):
    id: str = SOURCE_ID
    source: Literal["local", "npc_maker"] = LOCAL
    moved_at: str = ""


class NpcLink(BaseModel):
    id: str                       # the template's id
    npc_id: str
    revision: int
    npc_updated_at: str = ""      # npc_maker's; not `updated_at`, which the stores stamp on save
    card: Dict[str, Any] = {}     # as npc_maker last returned it
    has_portrait: bool = False    # npc_maker has one: a move whose portrait failed sends it again


def make_client(project_id: str, token: str) -> NpcMaker:
    """The npc_maker client for one call; tests replace it."""
    return NpcMaker(project_id, token)


_refreshed: Dict[str, float] = {}
_locks: Dict[str, threading.Lock] = {}
_to_connect: Set[str] = set()     # projects whose new characters may have secrets waiting (`arrived`)
_locks_lock = threading.Lock()


def _lock(key: str) -> threading.Lock:
    with _locks_lock:
        return _locks.setdefault(key, threading.Lock())


def forget(key: Optional[str] = None) -> None:
    """Refresh at the next read (all projects with no key)."""
    if key is None:
        _refreshed.clear()
    else:
        _refreshed.pop(key, None)


def _webp(raw: bytes) -> bool:
    return len(raw) > 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"


def _b64(raw: Optional[bytes]) -> Optional[str]:
    """npc_maker's portrait as a template image: a PNG or JPEG cleaned as an import would be; a WebP (which
    npc_maker also takes) as it is."""
    if not raw:
        return None
    if _webp(raw):
        return base64.b64encode(raw).decode()
    return adventure.clean_image(base64.b64encode(raw).decode())


def _picture(image: Optional[str]) -> Optional[bytes]:
    """A template image as the bytes npc_maker gets: cleaned, or a WebP as it is; None if it isn't a picture."""
    raw = _raw(image)
    if raw is not None and _webp(raw):
        return raw
    return _raw(adventure.clean_image(image))


def _raw(image: Optional[str]) -> Optional[bytes]:
    if not image:
        return None
    try:
        return base64.b64decode(image.partition(",")[2] if image.startswith("data:") else image)
    except (ValueError, binascii.Error):
        return None


class SourcedTemplates:
    """`Collection[Template]` over the template records, the links and the source record of one project."""

    def __init__(self, project_id: str, mirror: Collection[Template], links: Collection[NpcLink],
                 sources: Collection[TemplateSource], key: str):
        self.project_id, self.mirror, self.links, self.sources, self.key = project_id, mirror, links, sources, key
        self.npc_project = project_id                   # the project's name in npc_maker; the same one
        # Called after a refresh brought in a character from a content hub (campaign/hub_in.arrived).
        self.arrived: Optional[Callable[[List[Template]], Any]] = None

    # ---- the switch ----
    def source(self) -> str:
        s = self.sources.get(SOURCE_ID)
        return s.source if s is not None else LOCAL

    def on_npc_maker(self) -> bool:
        return self.source() == NPC_MAKER

    def _client(self) -> NpcMaker:
        token = auth_context.caller_token()
        if not token:
            raise Denied("sign in to change characters", 401)
        return make_client(self.npc_project, token)

    # ---- reading ----
    def refresh(self, force: bool = False) -> bool:
        """Bring the mirror up to npc_maker's NPCs, if this caller may and it is due. True if it ran."""
        token = auth_context.caller_token()
        if not token or not auth_context.reads_secrets():
            return False
        lock = _lock(self.key)
        with lock:
            if not force and time.monotonic() - _refreshed.get(self.key, -MIRROR_TTL) < MIRROR_TTL:
                return False
            _refreshed[self.key] = time.monotonic()      # a failed refresh waits its turn too, or every read retries
            try:
                with make_client(self.npc_project, token) as client:
                    self._refresh(client)
            except (StoreUnavailable, CampaignError, ValueError) as exc:    # any odd answer: the mirror
                log.info("templates for %s from the mirror: %s", self.project_id, type(exc).__name__)
                return False
        if self.key in _to_connect and self.arrived is not None:
            _to_connect.discard(self.key)
            try:
                self.arrived(self.mirror.list())
            except Exception:  # noqa: BLE001 - whoever is reading gets their characters; the next refresh tries again
                _to_connect.add(self.key)
                log.exception("secrets waiting in %s couldn't be connected", self.project_id)
        return True

    def _refresh(self, client: NpcMaker) -> None:
        npcs = client.list()
        links = {l.npc_id: l for l in self.links.list()}
        seen = set()
        for n in npcs:
            npc_id = n.get("id")
            if not isinstance(npc_id, str):
                continue
            seen.add(npc_id)                           # listed: never dropped below, even if unreadable
            if not isinstance(n.get("card"), dict):
                continue
            link = links.get(npc_id)
            if link is not None and link.revision == n.get("revision") and link.npc_updated_at == n.get("updated_at"):
                continue
            tid = link.id if link is not None else npc_id
            base = self.mirror.get(tid) if link is not None else None
            if not n.get("has_portrait"):
                image = None
            elif link is None or link.npc_updated_at != n.get("updated_at") or base is None:
                image = _b64(client.portrait(npc_id))
            else:
                image = base.image
            t = npc_card.template_from_npc(n["card"], tid, image, base_card=link.card if link else None, base=base)
            t = t.model_copy(update={"project_id": self.project_id,
                                     **({"created_at": base.created_at} if base is not None else {})})
            self.mirror.save(t)
            if known_as(t) and (base is None or known_as(t) != known_as(base)):
                _to_connect.add(self.key)
            self.links.save(NpcLink(id=tid, npc_id=npc_id, revision=int(n.get("revision") or 0),
                                    npc_updated_at=str(n.get("updated_at") or ""), card=n["card"],
                                    has_portrait=bool(n.get("has_portrait"))))
        for npc_id, link in links.items():
            if npc_id not in seen:                     # archived in npc_maker, or gone: deleted here (D-6)
                self.mirror.delete(link.id)
                self.links.delete(link.id)

    def get(self, item_id: str) -> Optional[Template]:
        if self.on_npc_maker():
            self.refresh()
        return self.mirror.get(item_id)

    def list(self) -> List[Template]:
        if self.on_npc_maker():
            self.refresh()
        return self.mirror.list()

    # ---- writing ----
    def save(self, item: Template) -> Template:
        if not self.on_npc_maker():
            return self.mirror.save(item)
        with self._client() as client:
            return self.push(client, item)

    def push(self, client: NpcMaker, item: Template) -> Template:
        """Write one template to npc_maker (create, or update at the linked revision), its portrait if it
        changed, then the mirror and the link."""
        link = self.links.get(item.id)
        before = self.mirror.get(item.id)
        card = npc_card.card_from_template(item)
        npc = client.update(link.npc_id, card, link.revision) if link is not None else client.create(card)
        self._link(item.id, npc, card)                          # linked at once: a failure below leaves no orphan
        had = before.image if before is not None and link is not None and link.has_portrait else None
        if (item.image or None) != (had or None):
            if not item.image:
                client.drop_portrait(npc["id"])
                npc = client.get(npc["id"])
            else:
                pic = _picture(item.image)                      # not a picture: npc_maker's is left as it is
                if pic is not None:
                    npc = client.set_portrait(npc["id"], pic)
            self._link(item.id, npc, card)
        return self.mirror.save(item)                           # kept as given, as a local project keeps it

    def _link(self, template_id: str, npc: Dict[str, Any], card: Dict[str, Any]) -> None:
        self.links.save(NpcLink(id=template_id, npc_id=npc["id"], revision=int(npc.get("revision") or 0),
                                npc_updated_at=str(npc.get("updated_at") or ""), card=npc.get("card") or card,
                                has_portrait=bool(npc.get("has_portrait"))))

    def delete(self, item_id: str) -> bool:
        if not self.on_npc_maker():
            return self.mirror.delete(item_id)
        link = self.links.get(item_id)
        if link is not None:
            with self._client() as client:
                try:
                    client.archive(link.npc_id)
                except NotFound:
                    pass                                # archived or gone already
            self.links.delete(item_id)
        return self.mirror.delete(item_id) or link is not None


# ---- moving a project to npc_maker (S-5) ----
def source_of(templates: SourcedTemplates) -> Dict[str, Any]:
    """{source, moved, left}: where the project's characters live, how many are linked to an NPC, how many
    aren't yet."""
    linked = {l.id for l in templates.links.list()}
    ids = {t.id for t in templates.mirror.list()}
    return {"source": templates.source(), "moved": len(ids & linked), "left": len(ids - linked)}


def npc_of(templates: Any, template_id: str) -> Optional[str]:
    """The id of the NPC in npc_maker that a template is, or None: a local project, or a template not linked
    yet. A moved template keeps its own id here and has another in npc_maker, so a client that talks to npc_maker
    itself (a portrait job) needs this one."""
    links = getattr(templates, "links", None)
    if links is None or not templates.on_npc_maker():
        return None
    link = links.get(template_id)
    return link.npc_id if link is not None else None


def move(templates: SourcedTemplates, dry_run: bool = False) -> Dict[str, Any]:
    """Copy every template not linked yet to npc_maker (card, portrait), link it, and switch the project over
    when none failed. Ids stay (D-3). Run again, it skips what's linked. Needs a token that reads secrets, or
    the NPCs would be made from what a tester may see."""
    token = auth_context.caller_token()
    if not token:
        raise Denied("sign in to move characters", 401)
    if not auth_context.reads_secrets():
        raise Denied("only an owner or editor can move a project's characters", 403)
    links = {l.id: l for l in templates.links.list()}
    todo = [t for t in templates.mirror.list()                 # not moved, or moved but its portrait didn't go
            if t.id not in links or (not links[t.id].has_portrait and _picture(t.image) is not None)]
    moved: List[Dict[str, Any]] = []
    failed: List[Dict[str, Any]] = []
    with make_client(templates.npc_project, token) as client:
        client.list()                                      # the token works here before anything is written
        for t in todo:
            if dry_run:
                moved.append({"template_id": t.id, "npc_id": None, "name": t.name})
                continue
            try:
                templates.push(client, t)
            except Denied:
                raise
            except (StoreUnavailable, CampaignError) as exc:
                failed.append({"template_id": t.id, "name": t.name, "reason": str(exc)})
                continue
            link = templates.links.get(t.id)
            moved.append({"template_id": t.id, "npc_id": link.npc_id if link else None, "name": t.name})
    switched = False
    if not dry_run and not failed and not templates.on_npc_maker():
        from datetime import datetime, timezone
        templates.sources.save(TemplateSource(source=NPC_MAKER,
                                              moved_at=datetime.now(timezone.utc).isoformat(timespec="seconds")))
        switched = True
    forget(templates.key)
    return {"dry_run": dry_run, "moved": moved, "failed": failed, "switched": switched,
            "source": templates.source()}
