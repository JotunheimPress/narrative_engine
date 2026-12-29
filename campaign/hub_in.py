"""Adding from a content hub: what was picked, and nothing else (jp-parent docs/spec-content-hub.md S-4).

What is added is the project's own copy, marked `extra.hub`:

    id, version, source    the hub item it came from
    content                `fingerprint` of the copy as it was added, to tell later whether it was edited
    waiting                {"lore" | "timeline": {entry id: [hub ids]}}: who should know an entry and isn't here yet
    people                 {hub id: template id}: who is one of its characters without coming from the hub (D-12)

An entry that waits is as it would be for anyone not on its list: the narrator has it, and nobody else does. When
the character arrives, by an add here or from npc_maker (`arrived`), `_connect` puts them on its list. `updates` finds
copies whose hub has a newer version, and `update` brings one up to it if nobody edited it.
Hub files are untrusted. `bifrost.hub` has checked the file; the models here check the content.
"""
from __future__ import annotations

import base64
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from bifrost.hub import Hub, HubError, Item, Listed, content_hash
from pydantic import ValidationError

from campaign import adventure, layers
from campaign.adventure import KEY as PACK_TAG
from campaign.hub_out import KEY, Owner, clean_card, known_as
from campaign.models import (HubAddRequest, HubCharacterPick, HubMark, HubSettingPick, HubUpdateRequest, Template,
                             TimelineEvent, World)
from campaign.ports import NotFound, Refused, Tenant

log = logging.getLogger("campaign.hub")
MARK = "mythwarden"                      # HubMark.key: `extra.mythwarden.owner` is whose an item is
WORLD_FIELDS = ("name", "description", "rules", "narrator_guidance", "writing_style", "relationship_mode", "starts",
                "ends")
ERA = "era"                              # in `into`: the era being added
# Not the author's words, or changed here without anyone editing them.
_NOT_EDITS = {"id", "project_id", "seed_id", "created_at", "updated_at", "extra", "image", "cast", "builds_on",
              "writing_style_off"}

_CARD_EMPTY = {"appearance": "", "power_dynamic": 0, "social_acceptance": 50}     # npc_maker's card when nobody set them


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
def _whose(item: Owner) -> str:
    """Whose an item is, in a project that holds several people's (D-18): "" for nobody's in particular."""
    has = (item.extra or {}).get(MARK)
    return (str(has.get("owner") or "?") if isinstance(has, dict) else "?") if has else ""


def _marked(item: Owner, mark: Optional[HubMark]) -> bool:
    return _whose(item) == (mark.value["owner"] if mark is not None else "")


def _hub(item: Owner) -> Dict[str, Any]:
    h = (item.extra or {}).get(KEY)
    return h if isinstance(h, dict) else {}


def _ids(templates: Iterable[Template]) -> Dict[str, str]:
    """Hub id -> who that is here: of two, whoever was here first."""
    out: Dict[str, str] = {}
    for t in sorted(templates, key=lambda t: t.created_at):
        for i in known_as(t):
            out.setdefault(i, t.id)
    return out


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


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
    ids = {**_ids(templates), **new_ids}
    by_name = {c.listed.manifest.id: c.here.id for c in people if c.how == "kept" and c.by == "name"}
    waiting: List[Dict[str, Dict[str, List[str]]]] = []
    world = None
    if era_item is not None:
        world, waits = _world(tenant, era_item, era, ids, mark, worlds, by_name)
        waiting.append(waits)
        listed = {p.id: p.in_cast for p in era_item.manifest.characters}
        world.cast = [new_ids[c.listed.manifest.id] for c in people
                      if listed.get(c.listed.manifest.id) or ERA in c.pick.into]
    setting_world = None
    if setting is not None:
        setting_world, waits = _world(tenant, _fetch(hub, setting), setting, ids, mark, worlds, by_name)
        waiting.append(waits)
    if world is not None:
        world.builds_on = setting_world.id if setting_world else setting_here.id if setting_here else ""
        layers.dates(world)

    out = _answer(body, era, world, setting, setting_world, setting_here, people, new_ids, waiting, into, worlds)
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
                saves.change(cat.worlds, old, old.model_copy(update={"cast": [*old.cast, *joining], "updated_at": now()}))
        if people:                                                 # worlds that were here already may wait for them
            _connect(cat, cat.templates.list(), saves, body.mark.value["owner"] if body.mark else "", new_ids, by_name)
    except BaseException:
        saves.back()
        raise
    return out


# ---- secrets find who they waited for (S-5) ------------------------------------------------
def _waiting(item: Owner) -> Dict[str, Dict[str, List[str]]]:
    w = _hub(item).get("waiting")
    return {part: {e: [i for i in who if isinstance(i, str)] for e, who in w[part].items() if isinstance(who, list)}
            for part in ("lore", "timeline") if isinstance(w.get(part), dict)} if isinstance(w, dict) else {}


def _told(item: Owner, ids: Dict[str, str], by_name: Dict[str, str]) -> Optional[Owner]:
    """The item with those who are here now on the lists that waited for them; None if nobody is."""
    before = _waiting(item)
    if not any(i in ids for by_entry in before.values() for who in by_entry.values() for i in who):
        return None
    new, after, people = item.model_copy(deep=True), {}, {}
    for part, by_entry in before.items():
        entries = {e.id: e for e in getattr(new, part, [])}
        for entry_id, who in by_entry.items():
            entry = entries.get(entry_id)
            if entry is None:                                      # deleted here since
                continue
            entry.access = list(dict.fromkeys([*entry.access, *(ids[i] for i in who if i in ids)]))
            people.update({i: by_name[i] for i in who if i in by_name})
            if left := [i for i in who if i not in ids]:
                after.setdefault(part, {})[entry_id] = left
    hub = {k: v for k, v in _hub(item).items() if k != "waiting"}
    new.extra = {**item.extra, KEY: _with(hub, after, {**_people(item), **people})}
    new.updated_at = now()
    return new


def _people(item: Owner) -> Dict[str, str]:
    p = _hub(item).get("people")
    return {k: v for k, v in p.items() if isinstance(v, str)} if isinstance(p, dict) else {}


def _with(hub: Dict[str, Any], waiting: Dict[str, Dict[str, List[str]]], people: Dict[str, str]) -> Dict[str, Any]:
    waiting = {k: v for k, v in waiting.items() if v}
    return {**{k: v for k, v in hub.items() if k not in ("waiting", "people")}, **({"waiting": waiting} if waiting else {}),
            **({"people": people} if people else {})}


def _connect(cat: Any, templates: List[Template], saves: _Saves, owner: Optional[str] = None,
             picked: Optional[Dict[str, str]] = None, by_name: Optional[Dict[str, str]] = None) -> List[str]:
    """Every item that waited for someone who is here now; the names of those that changed. `owner`: only theirs."""
    done = []
    for coll, items in ((cat.worlds, cat.worlds.list()), (cat.templates, templates)):
        for item in items:
            if not _waiting(item) or owner is not None and _whose(item) != owner:
                continue
            near = [t for t in templates if _whose(t) == _whose(item)]
            new = _told(item, {**(picked or {}), **_ids(near)}, by_name or {})
            if new is not None:
                saves.change(coll, item, new)
                done.append(item.name)
    return done


def connect(tenant: Tenant, mark: Optional[HubMark] = None) -> List[str]:
    """Secrets whose character is here now, connected. Playthroughs under way aren't touched: they tell only who is
    in their own cast."""
    cat = tenant.catalog
    return _connect(cat, cat.templates.list(), _Saves(), mark.value["owner"] if mark is not None else None)


def arrived(cat: Any, templates: List[Template]) -> None:
    """After a refresh from npc_maker brought in a character from a hub (npc_templates.SourcedTemplates.refresh)."""
    if done := _connect(cat, templates, _Saves()):
        log.info("secrets connected in %d item(s)", len(done))


# ---- newer versions (S-5) ------------------------------------------------------------------
def _kind(item: Owner) -> str:
    return "character" if isinstance(item, Template) else "setting" if item.kind == "setting" else "era"


def _newer(hub: Hub, items: Iterable[Owner]) -> List[Tuple[Owner, Listed]]:
    """Copies whose own hub (D-26) has a newer version, with it."""
    newest = {(x.source, x.manifest.kind, x.manifest.id): x for x in hub.list().items}
    out = []
    for item in items:
        h = _hub(item)
        x = newest.get((h.get("source"), _kind(item), h.get("id")))
        if x is not None and type(h.get("version")) is int and x.manifest.version > h["version"]:
            out.append((item, x))
    return out


def _edited(hub: Hub, item: Owner) -> bool:
    """Whether a copy was changed since it was added. One npc_maker added has no fingerprint of ours: it is compared
    with the version it came from, and counts as edited when that can't be had."""
    h = _hub(item)
    if isinstance(h.get("content"), str):
        return h["content"] != fingerprint(item)
    try:
        was = hub.get(_kind(item), h["id"], h["version"], h["source"])
        card = dict(was.content)
        clean_card(card)
        return fingerprint(adventure.template_in({**card, "id": item.id})) != fingerprint(item)
    except (HubError, ValueError, TypeError, AttributeError):
        return True


def updates(tenant: Tenant, hub: Hub, mark: Optional[HubMark] = None) -> List[Dict[str, Any]]:
    cat = tenant.catalog
    items = [i for i in [*cat.worlds.list(), *cat.templates.list()] if _marked(i, mark)]
    return [{"kind": _kind(i), "id": i.id, "name": i.name, "hub_id": x.manifest.id, "source": x.source,
             "have": _hub(i)["version"], "newest": x.manifest.version, "notes": x.manifest.notes,
             "edited": _edited(hub, i)} for i, x in _newer(hub, items)]


def update(tenant: Tenant, hub: Hub, body: HubUpdateRequest) -> Dict[str, Any]:
    cat, mark = tenant.catalog, body.mark
    coll = cat.templates if body.kind == "character" else cat.worlds
    old = coll.get(body.id)
    if old is None or _kind(old) != body.kind or not _marked(old, mark):
        raise NotFound(f"{body.kind} not found")
    found = _newer(hub, [old])
    if not found:
        raise Refused(f"{old.name} is the newest version its hub has")
    if _edited(hub, old):
        raise Refused(f"you changed {old.name}, so it isn't replaced: add the new version beside it")
    x = found[0][1]
    templates = [t for t in cat.templates.list() if _marked(t, mark)]
    here = {t.id for t in templates}
    people = {i: t for i, t in _people(old).items() if t in here}
    ids = {**_ids(templates), **people}
    if isinstance(old, World):
        others = [w for w in cat.worlds.list() if _marked(w, mark) and w.id != old.id]
        new, waiting = _world(tenant, _fetch(hub, x), x, ids, mark, others, people)
        new.cast, new.builds_on = old.cast, old.builds_on
        if new.writing_style == old.writing_style:                 # read already
            new.writing_style_off = old.writing_style_off
    else:
        pick = HubCharacterPick(id=x.manifest.id, name_taken="replace")
        new = _template(tenant, _fetch(hub, x), _Character(pick, x, old, "id"), old.id, ids, templates, mark)
        new.image, waiting = old.image or new.image, _waiting(new)
    for part in ("lore", "timeline"):                              # whoever knows an entry here goes on knowing it
        had = {e.id: e.access for e in getattr(old, part, [])}
        for e in getattr(new, part, []):
            e.access = list(dict.fromkeys([*e.access, *had.get(e.id, [])]))
    made = _hub(new)
    rest = {k: v for k, v in old.extra.items() if k not in ("card", KEY)}
    new.extra = {**new.extra, **rest, KEY: _with({**_hub(old), **made}, waiting, people)}
    new.id, new.created_at, new.updated_at = old.id, old.created_at, now()
    if isinstance(new, World):
        layers.check(tenant, new)
    coll.save(new)
    names = {p.id: p.name for p in x.manifest.characters}
    return {"kind": body.kind, "id": new.id, "name": new.name, "version": x.manifest.version,
            "waiting": _count([waiting], names)}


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
    card = dict((item.extra or {}).get("card") or {})
    whimsy = (card.pop("extensions", None) or {}).get("whimsy")    # other apps' settings, npc_maker's own included, aren't
    # npc_maker sends every field of its card, empty ones and its own dates too: only what someone filled in counts.
    more = card.pop("unmapped", None) or {}
    card.update({k: more[k] for k, empty in _CARD_EMPTY.items() if more.get(k, empty) != empty})
    d = item.model_dump(mode="json", exclude=_NOT_EDITS, exclude_defaults=True)
    for e in [*d.get("lore", []), *d.get("timeline", [])]:
        e.pop("access", None)
    return content_hash({**d, "card": card, "settings": whimsy or {}})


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


def _world(tenant: Tenant, item: Item, x: Listed, ids: Dict[str, str], mark: Optional[HubMark], worlds: List[World],
           by_name: Dict[str, str]) -> Tuple[World, Dict[str, Dict[str, List[str]]]]:
    c, setting = item.content, x.manifest.kind == "setting"

    def make() -> World:
        # Events first as events: World's own validation would take them too, but `access` is mapped on the models.
        events = [] if setting else [TimelineEvent.model_validate(e) for e in _list(c.get("timeline"))]
        return World.model_validate({**{k: c[k] for k in WORLD_FIELDS if k in c}, "project_id": tenant.project_id,
                                     "kind": "setting" if setting else "world", "timeline": events,
                                     "lore": adventure._lore_in(c.get("lore"))})
    w = layers.unread(_checked(x.manifest.name, make))
    w.name = adventure._free_name(w.name, {o.name for o in worlds})
    waiting = {"lore": _known(w.lore, ids), "timeline": _known(w.timeline, ids)}
    w.extra = _extra(w, x, mark, waiting)
    named = {p.id for p in x.manifest.characters}
    w.extra[KEY] = _with(w.extra[KEY], waiting, {i: t for i, t in by_name.items() if i in named})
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
            into: Dict[str, List[str]], worlds: List[World]) -> Dict[str, Any]:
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
            "wanted_by": _wanted(worlds, m.id),                    # worlds here with secrets of theirs, to offer (D-11)
            "in_era": world is not None and new_ids[m.id] in world.cast})
    names = {p.id: p.name for x in (setting, era) if x is not None for p in x.manifest.characters}
    return {"dry_run": dry, "era": added(era, world) if world is not None else None, "setting": chosen,
            "characters": characters, "waiting": _count(waiting, names)}


def _count(waiting: List[Dict[str, Dict[str, List[str]]]], names: Dict[str, str]) -> List[Dict[str, Any]]:
    """Who isn't here, and how many secrets wait for them."""
    count: Dict[str, int] = {}
    for hub_ids in (v for waits in waiting for by_entry in waits.values() for v in by_entry.values()):
        for i in hub_ids:
            count[i] = count.get(i, 0) + 1
    return [{"id": i, "name": names.get(i, ""), "secrets": n} for i, n in count.items()]


def _wanted(worlds: List[World], hub_id: str) -> List[Dict[str, Any]]:
    out = []
    for w in worlds:
        n = sum(hub_id in who for by_entry in _waiting(w).values() for who in by_entry.values())
        if n:
            out.append({"world_id": w.id, "name": w.name, "secrets": n})
    return out
