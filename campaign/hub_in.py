"""Adding from a content hub: what was picked, and nothing else (jp-parent docs/spec-content-hub.md S-4).

What is added is the project's own copy, marked `extra.hub`:

    id, version, source    the hub item it came from
    content                `fingerprint` of the copy as it was added, to tell later whether it was edited
    waiting                {"lore" | "timeline": {entry id: [hub ids]}}: who should know an entry and isn't here yet

An entry that waits is as it would be for anyone not on its list: the narrator has it, and nobody else does.
Hub files are untrusted. `bifrost.hub` has checked the file; the models here check the content.
"""
from __future__ import annotations

import base64
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from bifrost.hub import Hub, HubError, Item, Listed, content_hash
from pydantic import ValidationError

from campaign import adventure, layers
from campaign.adventure import KEY as PACK_TAG
from campaign.hub_out import KEY, Owner, clean_card, known_as
from campaign.models import HubAddRequest, HubCharacterPick, HubMark, HubSettingPick, Template, TimelineEvent, World
from campaign.ports import NotFound, Refused, Tenant

log = logging.getLogger("campaign.hub")
MARKS = ("mythwarden",)                  # HubMark.key
WORLD_FIELDS = ("name", "description", "rules", "narrator_guidance", "relationship_mode", "starts", "ends")
ERA = "era"                              # in `into`: the era being added
# Not the author's words, or changed here without anyone editing them.
_NOT_EDITS = {"id", "project_id", "seed_id", "created_at", "updated_at", "extra", "image", "cast", "builds_on",
              "relationships"}


# ---- looking ----------------------------------------------------------------------------
def _about(x: Listed) -> Dict[str, Any]:
    d = x.manifest.to_dict()
    for k in ("format", "format_version", "content"):
        d.pop(k)
    return {"source": x.source, **d}


def listing(hub: Hub, kind: str = "") -> Dict[str, Any]:
    got = hub.list()
    return {"items": [_about(x) for x in got.items if kind in ("", x.manifest.kind)],
            "problems": [{"source": p.source, "detail": p.detail} for p in got.problems]}


def show(hub: Hub, kind: str, hub_id: str, version: Optional[int] = None, source: Optional[str] = None,
         full: bool = False) -> Dict[str, Any]:
    x = hub.find(kind, hub_id, version, source)
    item = hub.get(kind, hub_id, x.manifest.version, x.source)
    c = item.content
    book = c.get("character_book") if isinstance(c.get("character_book"), dict) else {}
    lore = [e for e in _list(c.get("lore")) + _list(book.get("entries")) if isinstance(e, dict)]
    secrets = [e for e in lore if e.get("visibility", "public") != "public"]
    out = {**_about(x), "picture": item.picture is not None,
           "counts": {"lore": len(lore), "secrets": len(secrets), "events": len(_list(c.get("timeline"))),
                      "characters": len(item.manifest.characters)}}
    return {**out, "item": c} if full else out


def _list(v: Any) -> list:
    return v if isinstance(v, list) else []


# ---- what is there already --------------------------------------------------------------
def _marked(item: Owner, mark: Optional[HubMark]) -> bool:
    """Whether an item is one of `mark`'s (D-18). Without a mark: whether it is nobody's in particular."""
    for key in MARKS:
        has = (item.extra or {}).get(key)
        if mark is None or mark.key != key:
            if has:
                return False
        elif not isinstance(has, dict) or any(has.get(k) != v for k, v in mark.value.items()):
            return False
    return True


def _name(text: str) -> str:
    return " ".join(text.lower().split())


@dataclass
class _Character:
    pick: HubCharacterPick
    listed: Listed
    here: Optional[Template]             # the one who is them already, by hub id or by name
    by: str = ""                         # "id" or "name"

    @property
    def how(self) -> str:
        return "added" if self.here is None or self.pick.name_taken == "beside" else (
            "kept" if self.pick.name_taken == "keep" else "replaced")


class _Saves:
    """What one call wrote, to take back if it fails. Noted before each save: one to npc_maker can fail half done."""

    def __init__(self) -> None:
        self.undo: List[Callable[[], Any]] = []

    def new(self, coll: Any, item: Owner) -> None:
        self.undo.append(lambda: coll.delete(item.id))
        coll.save(item)

    def change(self, coll: Any, old: Owner, item: Owner) -> None:
        self.undo.append(lambda: coll.save(old))
        coll.save(item)

    def back(self) -> None:
        for undo in reversed(self.undo):
            try:
                undo()
            except Exception:  # noqa: BLE001 - the rest must still go back, and the first failure is the one to tell
                log.exception("an add from a hub failed, and part of it couldn't be taken back")


# ---- adding -----------------------------------------------------------------------------
def add(tenant: Tenant, hub: Hub, body: HubAddRequest) -> Dict[str, Any]:
    if body.era is None and body.setting is None and not body.characters:
        raise Refused("pick something to add")
    if body.era is None and body.setting is not None and not (body.setting.use == "suggested" and body.setting.id):
        raise Refused("without an era, say which of the hub's settings to add")
    cat, mark = tenant.catalog, body.mark
    worlds = [w for w in cat.worlds.list() if _marked(w, mark)]
    templates = [t for t in cat.templates.list() if _marked(t, mark)]

    era = _find(hub, "era", body.era.id, body.era.version, body.era.source) if body.era else None
    # Fetched now, for a dry run too: what waits is counted from its content.
    era_item = _fetch(hub, era) if era else None
    setting_here, setting = _setting(hub, body.setting, era, worlds)
    people = _characters(hub, body, era, templates)
    into = _into(people, worlds, era is not None)

    # Hub id -> the character of this project who is them. New ones have their id already.
    new_ids = {c.listed.manifest.id: c.here.id if c.here is not None and c.how != "added" else str(uuid.uuid4())
               for c in people}
    ids = {**{i: t.id for t in reversed(templates) for i in known_as(t)}, **new_ids}
    waiting: List[Dict[str, Dict[str, List[str]]]] = []
    world = None
    if era_item is not None:
        world, waits = _world(tenant, era_item, era, ids, mark, worlds)
        waiting.append(waits)
        listed = {p.id: p.in_cast for p in era_item.manifest.characters}
        world.cast = [new_ids[c.listed.manifest.id] for c in people
                      if listed.get(c.listed.manifest.id) or ERA in c.pick.into]
    setting_world = None
    if setting is not None:
        setting_world, waits = _world(tenant, _fetch(hub, setting), setting, ids, mark, worlds)
        waiting.append(waits)
    if world is not None:
        world.builds_on = setting_world.id if setting_world else setting_here.id if setting_here else ""
        layers.dates(world)

    out = _answer(body, era, world, setting, setting_world, setting_here, people, new_ids, waiting, into)
    if body.dry_run:
        return out

    made = [(c, _template(tenant, _fetch(hub, c.listed), c, new_ids[c.listed.manifest.id], ids, templates, mark))
            for c in people if c.how != "kept"]                    # all read and checked before the first is saved
    saves = _Saves()
    try:
        for c, t in made:
            if c.how == "replaced":
                saves.change(cat.templates, c.here, t)
            else:
                saves.new(cat.templates, t)
        if setting_world is not None:
            layers.check(tenant, setting_world)
            saves.new(cat.worlds, setting_world)
        if world is not None:
            layers.check(tenant, world)
            saves.new(cat.worlds, world)
        for world_id, joining in into.items():
            old = cat.worlds.get(world_id)
            if old is None:
                raise Refused("a world to add them to is gone: look again")
            joining = [new_ids[i] for i in joining if new_ids[i] not in old.cast]
            if joining:
                saves.change(cat.worlds, old, old.model_copy(update={"cast": [*old.cast, *joining]}))
    except BaseException:
        saves.back()
        raise
    return out


def _find(hub: Hub, kind: str, hub_id: str, version: Optional[int], source: Optional[str]) -> Listed:
    try:
        return hub.find(kind, hub_id, version, source)
    except HubError as exc:
        if exc.code == "not-found":
            raise HubError("not-found", f"no hub here has the {kind} {hub_id[:80]}"
                           + (f", version {version}" if version else "")) from None
        raise


def _fetch(hub: Hub, x: Listed) -> Item:
    return hub.get(x.manifest.kind, x.manifest.id, x.manifest.version, x.source)


def _near(hub: Hub, kind: str, hub_id: str, version: Optional[int], source: Optional[str],
          era: Optional[Listed]) -> Listed:
    """An item named beside an era: from the era's own hub if it is there, unless a source is named."""
    if source is None and era is not None:
        try:
            return hub.find(kind, hub_id, version, era.source)
        except HubError as exc:
            if exc.code != "not-found":
                raise
    return _find(hub, kind, hub_id, version, source)


def _setting(hub: Hub, pick: Optional[HubSettingPick], era: Optional[Listed],
             worlds: List[World]) -> Tuple[Optional[World], Optional[Listed]]:
    """(the project's own setting to use, the hub's to add): one of them, or neither."""
    if pick is None or pick.use == "none":
        return None, None
    if pick.use == "mine":
        mine = next((w for w in worlds if w.id == pick.world_id), None)
        if mine is None or mine.kind != "setting":
            raise Refused("that isn't one of your settings")
        return mine, None
    hub_id = pick.id or next((s.id for s in era.manifest.suggests if s.kind == "setting"), "") if era else pick.id
    if not hub_id:
        raise Refused("this era doesn't suggest a setting: choose one of yours, or none")
    here = next((w for w in worlds if w.kind == "setting" and hub_id in known_as(w)), None)
    return (here, None) if here is not None else (None, _near(hub, "setting", hub_id, pick.version, pick.source, era))


def _characters(hub: Hub, body: HubAddRequest, era: Optional[Listed], templates: List[Template]) -> List[_Character]:
    out: List[_Character] = []
    for pick in body.characters:
        if any(c.listed.manifest.id == pick.id for c in out):
            raise Refused("the same character is picked twice")
        x = _near(hub, "character", pick.id, pick.version, pick.source, era)
        by_id = next((t for t in templates if pick.id in known_as(t)), None)
        here = by_id or next((t for t in templates if _name(t.name) == _name(x.manifest.name)), None)
        c = _Character(pick, x, here, "" if here is None else "id" if by_id is not None else "name")
        if c.how != "added" and any(o.how != "added" and o.here is c.here for o in out):
            raise Refused(f"two of the characters picked would both be your {here.name}: add one beside")
        out.append(c)
    return out


def _into(people: List[_Character], worlds: List[World], has_era: bool) -> Dict[str, List[str]]:
    """World id -> the hub ids of who joins its cast."""
    out: Dict[str, List[str]] = {}
    ours = {w.id: w for w in worlds}
    for c in people:
        for i in c.pick.into:
            if i == ERA and has_era:
                continue
            if i not in ours or ours[i].kind == "setting":
                raise Refused("that isn't one of your worlds")
            if c.listed.manifest.id not in out.setdefault(i, []):
                out[i].append(c.listed.manifest.id)
    return out


# ---- a hub item as the project's own -----------------------------------------------------
def _known(entries: list, ids: Dict[str, str]) -> Dict[str, List[str]]:
    """Each entry's `access` from hub ids to this project's, and who isn't here: entry id -> hub ids."""
    waits: Dict[str, List[str]] = {}
    for e in entries:
        if left := [a for a in dict.fromkeys(e.access) if a not in ids]:
            waits[e.id] = left
        e.access = list(dict.fromkeys(ids[a] for a in e.access if a in ids))
    return waits


def fingerprint(item: Owner) -> str:
    """A hash of what a person can edit in a copy. Not its ids, its portrait, who is in it or who knows what: those
    change here without the text being edited."""
    d = item.model_dump(mode="json", exclude=_NOT_EDITS, exclude_defaults=True)
    for e in [*d.get("lore", []), *d.get("timeline", [])]:
        e.pop("access", None)
    return content_hash({**d, "card": (item.extra or {}).get("card") or {}})


def _extra(item: Owner, x: Listed, mark: Optional[HubMark], waiting: Dict[str, Dict[str, List[str]]],
           old: Optional[Owner] = None) -> Dict[str, Any]:
    had = (old.extra or {}) if old is not None else {}
    out = {k: v for k, v in (item.extra or {}).items() if k == "card"}
    if PACK_TAG in had:
        out[PACK_TAG] = had[PACK_TAG]
    if mark is not None:
        out[mark.key] = {**(had.get(mark.key) or {}), **mark.value}
    item.extra = out
    hub = {"id": x.manifest.id, "version": x.manifest.version, "source": x.source, "content": fingerprint(item)}
    if waiting := {k: v for k, v in waiting.items() if v}:
        hub["waiting"] = waiting
    return {**out, KEY: hub}


def _checked(what: str, make: Callable[[], Any]) -> Any:
    try:
        return make()
    except (ValueError, TypeError, AttributeError) as exc:         # a pydantic error is a ValueError
        detail = exc.errors()[0].get("msg", "") if isinstance(exc, ValidationError) and exc.errors() else ""
        raise Refused(f"{what} can't be read" + (f" ({detail})" if detail else "")) from None


def _world(tenant: Tenant, item: Item, x: Listed, ids: Dict[str, str], mark: Optional[HubMark],
           worlds: List[World]) -> Tuple[World, Dict[str, Dict[str, List[str]]]]:
    c, setting = item.content, x.manifest.kind == "setting"

    def make() -> World:
        # Events first as events: World's own validation would take them too, but `access` is mapped on the models.
        events = [] if setting else [TimelineEvent.model_validate(e) for e in _list(c.get("timeline"))]
        return World.model_validate({**{k: c[k] for k in WORLD_FIELDS if k in c}, "project_id": tenant.project_id,
                                     "kind": "setting" if setting else "world", "timeline": events,
                                     "lore": adventure._lore_in(c.get("lore"))})
    w = _checked(x.manifest.name, make)
    w.name = adventure._free_name(w.name, {o.name for o in worlds})
    waiting = {"lore": _known(w.lore, ids), "timeline": _known(w.timeline, ids)}
    w.extra = _extra(w, x, mark, waiting)
    return w, waiting


def _template(tenant: Tenant, item: Item, c: _Character, template_id: str, ids: Dict[str, str],
              templates: List[Template], mark: Optional[HubMark]) -> Template:
    card = dict(item.content)
    clean_card(card)
    old = c.here if c.how == "replaced" else None
    image = base64.b64encode(item.picture).decode() if item.picture else None
    t = _checked(c.listed.manifest.name, lambda: adventure.template_in({**card, "id": template_id, "image": image}))
    t.project_id = tenant.project_id
    waiting = {"lore": _known(t.lore, ids)}
    # Relationships are found by seed id: a hub id stays one, for a character who has yet to come, and one who is
    # here under another is named by it.
    seeds = {o.id: o.seed_id for o in templates}
    for r in t.relationships:
        there = ids.get(r.character_id)
        if there in seeds:
            r.character_id = seeds[there] or there
    t.seed_id = c.listed.manifest.id
    if old is not None:
        t.created_at, t.seed_id = old.created_at, old.seed_id or t.seed_id
        t.image = t.image or old.image
    t.extra = _extra(t, c.listed, mark, waiting, old)
    return t


# ---- the answer --------------------------------------------------------------------------
def _answer(body: HubAddRequest, era: Optional[Listed], world: Optional[World], setting: Optional[Listed],
            setting_world: Optional[World], setting_here: Optional[World], people: List[_Character],
            new_ids: Dict[str, str], waiting: List[Dict[str, Dict[str, List[str]]]],
            into: Dict[str, List[str]]) -> Dict[str, Any]:
    """The same for a dry run, but without the ids of what isn't there yet."""
    dry = body.dry_run

    def added(x: Listed, w: World) -> Dict[str, Any]:
        return {"world_id": "" if dry else w.id, "name": w.name, "id": x.manifest.id, "version": x.manifest.version,
                "source": x.source}
    if setting_here is not None:
        chosen = {"how": "mine" if body.setting.use == "mine" else "here", "world_id": setting_here.id,
                  "name": setting_here.name}
    else:
        chosen = {"how": "added", **added(setting, setting_world)} if setting_world is not None else None
    characters = []
    for c in people:
        m = c.listed.manifest
        characters.append({
            "id": m.id, "version": m.version, "source": c.listed.source, "name": m.name, "how": c.how,
            "template_id": "" if dry and c.how == "added" else new_ids[m.id],
            "here": {"template_id": c.here.id, "name": c.here.name, "by": c.by} if c.here is not None else None,
            "into": [w for w, joining in into.items() if m.id in joining],
            "in_era": world is not None and new_ids[m.id] in world.cast})
    names = {p.id: p.name for x in (setting, era) if x is not None for p in x.manifest.characters}
    count: Dict[str, int] = {}
    for hub_ids in (v for waits in waiting for by_entry in waits.values() for v in by_entry.values()):
        for i in hub_ids:
            count[i] = count.get(i, 0) + 1
    return {"dry_run": dry, "era": added(era, world) if world is not None else None, "setting": chosen,
            "characters": characters,
            "waiting": [{"id": i, "name": names.get(i, ""), "secrets": n} for i, n in count.items()]}
