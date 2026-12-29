"""A setting, an era or a character as a content hub item (jp-parent docs/spec-content-hub.md S-3).

Only what is named here goes out: a field nobody thought of stays behind, and `left_out` says so. Ids of this
project never leave: characters are named by hub id, minted the first time one is published or named, and kept
on the author's own copy as `extra.hub.published = {id, version, of}`. `of` is the copy's own id, so a duplicate
of a published character doesn't pass for it. Lore entries and events keep their ids (D-8).

`preview` answers with every text that would go out and saves nothing.
"""
from __future__ import annotations

import base64
from typing import Any, Dict, Iterator, List, Optional, Tuple, Union

from bifrost.hub import HubError, Item, Manifest, Person, Suggestion, mint, write

from campaign import adventure, convert
from campaign.models import HubItemRequest, Template, World
from campaign.ports import NotFound, Refused, Tenant

KEY = "hub"                              # World.extra, Template.extra
NAME = 80
# What a card may carry beside narrative_engine's own fields. `import_source` (a whole imported file) and whatever
# another app put there stay.
_CARD = {"name", "description", "personality", "mes_example", "first_mes", "pronouns", "extensions", "character_book",
         *convert.CARD_KEPT}
_CARD_ALSO = {"appearance": str, "power_dynamic": (int, float), "social_acceptance": (int, float)}
_SETTINGS = {"people", "writing", "scene_beats", "starters", "look", "appearance", "pronouns", "aliases", "role",
             "speech_style", "goals", "secret_ids", "groups", "agency", "relationships", "content_rating"}
_NOT_TEXT = {"id", "kind", "access", "depends_on", "visibility", "after", "position", "secret_ids", "character_id",
             "basis", "rating", "published_at", "relationship_mode"}

Owner = Union[World, Template]


class _Out:
    """One item being made: the hub ids it needs, and what stays behind."""

    def __init__(self, tenant: Tenant):
        self.cat = tenant.catalog
        self.templates: Dict[str, Template] = {t.id: t for t in self.cat.templates.list()}
        self.stamps: Dict[Tuple[str, str], Dict[str, Any]] = {}     # (collection, id) -> `published` to save
        self.left_out: List[str] = []

    def left(self, what: str) -> None:
        if what not in self.left_out:
            self.left_out.append(what)

    def published(self, item: Owner) -> Dict[str, Any]:
        where = ("worlds" if isinstance(item, World) else "templates", item.id)
        if where in self.stamps:
            return self.stamps[where]
        p = _hub(item).get("published")
        if isinstance(p, dict) and p.get("of") == item.id and isinstance(p.get("id"), str):
            return {"id": p["id"], "version": p["version"] if type(p.get("version")) is int else 0, "of": item.id}
        return {}

    def own_id(self, item: Owner) -> str:
        p = self.published(item)
        if not p:
            p = {"id": mint(item.name), "version": 0, "of": item.id}
            self.stamps["worlds" if isinstance(item, World) else "templates", item.id] = p
        return p["id"]

    def ref(self, item: Owner) -> str:
        """The hub id others know it by: its own, or the one of the item it was added from."""
        came = _hub(item).get("id")
        return self.own_id(item) if self.published(item) or not isinstance(came, str) else came

    def people(self, ids: List[str], where: str) -> List[str]:
        out = []
        for i in ids:
            t = self.templates.get(i)
            if t is None:
                self.left(f"{where}: someone who isn't one of the project's characters")
            elif self.ref(t) not in out:
                out.append(self.ref(t))
        return out

    def lore(self, entries: list, where: str, also: Optional[Dict[str, List[str]]] = None) -> List[dict]:
        out = []
        for e, d in zip(entries, adventure._lore_out(entries)):
            name = f"{where}, {e.name or 'an entry without a name'}"
            if set(e.extensions) - {"min_stage"}:
                self.left(f"{name}: another app's settings")
            d.pop("extensions")
            if not d["min_stage"]:
                d.pop("min_stage")
            d["access"] = self.people([*e.access, *(also or {}).get(e.id, [])], name)
            out.append(d)
        return out


def _hub(item: Owner) -> Dict[str, Any]:
    h = (item.extra or {}).get(KEY)
    return h if isinstance(h, dict) else {}


def known_as(item: Owner) -> List[str]:
    """The hub ids an item of the project goes by: the one it was added from, and the one it was published as."""
    h = _hub(item)
    p = h.get("published")
    return [i for i in (h.get("id"), p.get("id") if isinstance(p, dict) and p.get("of") == item.id else None)
            if isinstance(i, str)]


def clean_card(card: Dict[str, Any]) -> List[str]:
    """Takes out of a card what a hub item may not carry, and says what that was. Both ways: a file is untrusted."""
    left = []
    for k in [k for k in card if k not in _CARD]:
        kind = _CARD_ALSO.get(k)
        if kind is None or not isinstance(card[k], kind):
            card.pop(k)
            left.append(f"card: {k}")
    ext = card.get("extensions") if isinstance(card.get("extensions"), dict) else {}
    settings = ext.get("whimsy") if isinstance(ext.get("whimsy"), dict) else {}
    left += [f"card: {k}'s settings" for k in ext if k not in ("whimsy", KEY)]
    left += [f"card: {k}" for k in settings if k not in _SETTINGS]
    card["extensions"] = {"whimsy": {k: v for k, v in settings.items() if k in _SETTINGS}}
    return left


def _line(text: str) -> str:
    return " ".join(text.split())[:NAME]


def _world(out: _Out, w: World) -> Tuple[str, Dict[str, Any], Tuple[Person, ...]]:
    kind = "setting" if w.kind == "setting" else "era"
    cast = []
    for i in w.cast:
        if i in out.templates:
            cast.append(out.templates[i])
        else:
            out.left("cast: a character who isn't in the project any more")
    # A character can also know an entry by their own `secret_ids`. Said on the entry too, or whoever takes the
    # era without them wouldn't hear that it holds a secret of theirs.
    holders: Dict[str, List[str]] = {}
    for t in cast:
        for s in t.secret_ids:
            holders.setdefault(s, []).append(t.id)
    content: Dict[str, Any] = {"name": w.name, "description": w.description, "rules": w.rules,
                               "narrator_guidance": w.narrator_guidance, "relationship_mode": w.relationship_mode,
                               "lore": out.lore(w.lore, "lore", holders)}
    if w.writing_style:
        content["writing_style"] = w.writing_style       # whoever adds it reads it before it is used (layers.unread)
    if kind == "era":
        content.update(starts=w.starts, ends=w.ends, timeline=[
            {**e.model_dump(), "access": out.people(e.access, f"timeline, {e.name or e.on}")} for e in w.timeline])
    elif w.timeline:
        out.left("timeline: a setting has none")
    named = {a for e in [*content["lore"], *content.get("timeline", [])] for a in e["access"]}
    in_cast = {out.ref(t) for t in cast}
    people: Dict[str, Person] = {}
    for t in [*cast, *out.templates.values()]:
        if t in cast or (out.published(t) or _hub(t).get("id")) and out.ref(t) in named:
            people.setdefault(out.ref(t), Person(out.ref(t), _line(t.name), out.ref(t) in in_cast))
    return kind, content, tuple(people.values())


def _character(out: _Out, t: Template) -> Dict[str, Any]:
    # A relationship names a seed id (cast.seed), or an id.
    by_seed = {i: x for x in out.templates.values() for i in (*known_as(x), x.seed_id) if i}
    rels = []
    for r in t.relationships:
        other = by_seed.get(r.character_id) or out.templates.get(r.character_id)
        if other is None:
            out.left(f"relationships: {r.type or 'one'} (to someone who isn't one of the project's characters)")
        else:
            rels.append(r.model_copy(update={"character_id": out.ref(other)}))
    card = adventure.template_out(t.model_copy(update={"relationships": rels, "seed_id": "", "image": None}))
    for k in ("id", "image", "character_book"):
        card.pop(k, None)
    for what in clean_card(card):
        out.left(what)
    if t.lore:
        card["character_book"] = {"entries": out.lore(t.lore, "own lore")}
    return card


def _picture(out: _Out, t: Template) -> Optional[bytes]:
    if not t.image:
        return None
    clean = adventure.clean_image(t.image)
    if clean is None:
        out.left("portrait: it isn't a PNG or JPEG")
        return None
    return base64.b64decode(clean)


def _suggests(out: _Out, item: Owner, asked: list) -> Tuple[Suggestion, ...]:
    """What the author named, by hub id or by an id of this project, and the setting an era builds on."""
    found: Dict[Tuple[str, str], Suggestion] = {}
    for s in asked:
        coll = {"setting": out.cat.worlds, "era": out.cat.worlds, "character": out.cat.templates}.get(s.kind)
        mine = coll.get(s.id) if coll is not None else None
        if isinstance(mine, World) and (mine.kind == "setting") != (s.kind == "setting"):
            raise Refused(f"{mine.name} isn't a {s.kind}")
        hub_id, name = (out.ref(mine), mine.name) if mine is not None else (s.id, s.name)
        found.setdefault((s.kind, hub_id), Suggestion(s.kind, hub_id, _line(s.name or name), s.why))
    if isinstance(item, World) and item.builds_on and item.kind != "setting":
        setting = out.cat.worlds.get(item.builds_on)
        if setting is not None:
            found.setdefault(("setting", out.ref(setting)), Suggestion("setting", out.ref(setting), _line(setting.name)))
    return tuple(found.values())


def _make(tenant: Tenant, collection: str, item_id: str, body: HubItemRequest) -> Tuple[_Out, Item, bytes]:
    out = _Out(tenant)
    item = getattr(tenant.catalog, collection).get(item_id)
    if item is None:
        raise NotFound("world not found" if collection == "worlds" else "template not found")
    hub_id = out.own_id(item)
    stamp = {**out.published(item), "version": out.published(item)["version"] + 1}
    out.stamps[collection, item.id] = stamp
    picture, people = None, ()
    if isinstance(item, World):
        kind, content, people = _world(out, item)
    else:
        kind, content, picture = "character", _character(out, item), _picture(out, item)
    notes, came = body.notes, _hub(item).get("id")
    if isinstance(came, str) and came != hub_id:                   # someone else's, changed here (D-6)
        notes = f"{notes}\nMade from {came}.".strip()
    made = Item(Manifest(kind=kind, id=hub_id, version=stamp["version"], name=" ".join(item.name.split()), by=body.by,
                         basis=body.basis, licence=body.licence, rating=body.rating, about=body.about, notes=notes,
                         suggests=_suggests(out, item, body.suggests), characters=people), content, picture)
    try:
        return out, made, write(made)
    except HubError as exc:
        raise Refused(exc.detail) from None


def publish(tenant: Tenant, collection: str, item_id: str, body: HubItemRequest) -> Tuple[bytes, Manifest]:
    """The item's file, its next version. The ids it uses are saved first, so the next version uses them again."""
    out, made, data = _make(tenant, collection, item_id, body)
    # The item itself last: a save that fails before it leaves its version as it was.
    for (coll, i), stamp in sorted(out.stamps.items(), key=lambda s: s[0] == (collection, item_id)):
        store = getattr(tenant.catalog, coll)
        now = store.get(i)                                         # as it is now: only its mark changes
        if now is None:
            raise Refused("it changed while the file was made: try again")
        store.save(now.model_copy(update={"extra": {**(now.extra or {}), KEY: {**_hub(now), "published": stamp}}}))
    return data, made.manifest


def preview(tenant: Tenant, collection: str, item_id: str, body: HubItemRequest) -> Dict[str, Any]:
    """Every text `publish` would send out (`id`: a word for programs), and what stays behind. Saves nothing, so an
    id that isn't minted yet is another one when it is published."""
    out, made, data = _make(tenant, collection, item_id, body)
    manifest = made.manifest.to_dict()
    for k in ("format", "format_version", "content"):
        manifest.pop(k)
    return {"manifest": manifest, "texts": [*_texts(manifest, "about the item"), *_texts(made.content, "")],
            "picture": made.picture is not None, "size": len(data), "left_out": out.left_out}


def _texts(v: Any, where: str, key: str = "") -> Iterator[Dict[str, Any]]:
    if isinstance(v, str):
        if v.strip():
            yield {"where": where, "text": v, "id": key in _NOT_TEXT}
    elif isinstance(v, dict):
        for k, x in v.items():
            yield from _texts(x, f"{where} › {k}" if where else k, k)
    elif isinstance(v, list):
        for n, x in enumerate(v, 1):
            name = x.get("name") if isinstance(x, dict) else None
            yield from _texts(x, f"{where} › {name or n}", key)
