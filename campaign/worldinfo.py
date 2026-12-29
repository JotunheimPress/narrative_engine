"""World <-> SillyTavern World Info JSON. Ported from Whimsy's services/worldinfo.py (companion
`5ecfd6c`); files exported by either app read the same way.

A SillyTavern World Info file is ``{"entries": {"<uid>": {...}}}`` with entries like
``{uid, key, keysecondary, comment, content, constant, selective, order, position,
disable, caseSensitive, depth, probability, group, …}``. A V2/V3 card's
``character_book`` holds the same entries in another shape: ``keys``, ``secondary_keys``,
``insertion_order``, ``position: before_char|after_char``, with SillyTavern's own settings
in each entry's ``extensions`` under snake_case names. SillyTavern converts between the
two with ``convertCharacterBook`` (public/scripts/world-info.js); ``ST_EXT`` below is that
table.

The engine keeps SillyTavern's settings in the card shape (the entry's ``extensions``), so one
entry can go World Info -> Whimsy -> card (or back) without losing them. Keys neither
shape names go to ``extensions["_st"]`` and come back out on a World Info export.

The engine's own fields travel in ``extensions.whimsy`` (Whimsy's key, kept so the files are
shared): per entry (id, tags, visibility, access) and for the file (the world's rules,
narrator guidance, cast, days, timeline, …). Access lists and the cast are template ids in a project; the file
carries their **names**, and an import maps names back to templates in the importing project.

`parse` reads all three: a Whimsy or engine export, a SillyTavern World Info file, and a card's
character_book (or a whole card, using its book).
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from campaign import layers
from campaign.convert import lore_from_card_entry
from campaign.models import LoreEntry, Template, World

SPEC = "whimsy_world"
SPEC_VERSION = 1

# SillyTavern World Info field -> the card entry's extensions key (convertCharacterBook).
ST_EXT = {
    "position": "position", "excludeRecursion": "exclude_recursion", "preventRecursion": "prevent_recursion",
    "delayUntilRecursion": "delay_until_recursion", "displayIndex": "display_index",
    "probability": "probability", "useProbability": "useProbability", "depth": "depth",
    "selectiveLogic": "selectiveLogic", "outletName": "outlet_name", "group": "group",
    "groupOverride": "group_override", "groupWeight": "group_weight", "scanDepth": "scan_depth",
    "matchWholeWords": "match_whole_words",
    "useGroupScoring": "use_group_scoring", "automationId": "automation_id", "role": "role",
    "vectorized": "vectorized", "sticky": "sticky", "cooldown": "cooldown", "delay": "delay",
    "matchPersonaDescription": "match_persona_description",
    "matchCharacterDescription": "match_character_description",
    "matchCharacterPersonality": "match_character_personality",
    "matchCharacterDepthPrompt": "match_character_depth_prompt", "matchScenario": "match_scenario",
    "matchCreatorNotes": "match_creator_notes", "triggers": "triggers", "ignoreBudget": "ignore_budget",
}
EXT_ST = {v: k for k, v in ST_EXT.items()}
# Top-level World Info keys that map to LoreEntry fields (or are rebuilt on export).
# caseSensitive is the entry's own `case_sensitive` (SillyTavern's null, "use the global
# setting", comes back as false).
_ST_MAPPED = {"uid", "key", "keysecondary", "comment", "content", "constant", "selective", "order",
              "disable", "extensions", "addMemo", "caseSensitive"}
ST_BEFORE, ST_AFTER = 0, 1
_WORLD_FIELDS = ("name", "description", "rules", "narrator_guidance", "relationship_mode", "seed_id", "extra",
                 "kind", "starts", "ends")


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------
def _names(ids: List[str], templates: Dict[str, Template]) -> List[str]:
    return [templates[i].name for i in ids if i in templates and templates[i].name]


def entry_to_st(e: LoreEntry, uid: int, templates: Dict[str, Template]) -> Dict[str, Any]:
    ext = dict(e.extensions or {})
    st_only = ext.pop("_st", None) or {}
    ext.pop("_card", None)
    out: Dict[str, Any] = {
        "uid": uid, "key": list(e.keys), "keysecondary": list(e.secondary_keys),
        "comment": e.name or e.comment, "content": e.content, "constant": e.constant,
        "selective": e.selective, "order": e.insertion_order,
        "position": ST_BEFORE if e.position == "before_char" else ST_AFTER,
        "disable": not e.enabled, "addMemo": bool(e.name or e.comment),
        "caseSensitive": True if e.case_sensitive else None, "displayIndex": uid,
    }
    for key, value in ext.items():                  # SillyTavern's settings, card-shaped
        if key in EXT_ST:
            out[EXT_ST[key]] = value
    for key, value in st_only.items():
        out.setdefault(key, value)
    ours = {"id": e.id, "tags": e.tags, "visibility": e.visibility, "priority": e.priority,
            "access": _names(e.access, templates), "min_stage": ext.pop("min_stage", ""),
            "guarded": e.guarded or None, "cover": e.cover}
    ext = {k: v for k, v in ext.items() if k not in EXT_ST}
    ext["whimsy"] = {k: v for k, v in ours.items() if v not in ("", [], None)}
    out["extensions"] = ext
    return out


def export_world(world: World, templates: Dict[str, Template]) -> Dict[str, Any]:
    """A SillyTavern World Info file that also carries the whole world (for Whimsy or another engine). `world` has
    its setting combined into it (layers.whole): the file is one world on its own."""
    timeline = [{**e.model_dump(), "access": _names(e.access, templates)} for e in world.timeline]
    entries = {str(i): entry_to_st(e, i, templates) for i, e in enumerate(world.lore)}
    return {"name": world.name, "entries": entries,
            "extensions": {"whimsy": {"spec": SPEC, "spec_version": SPEC_VERSION,
                                      **{k: getattr(world, k) for k in _WORLD_FIELDS},
                                      **({"writing_style": world.writing_style} if world.writing_style else {}),
                                      **({"timeline": timeline} if timeline else {}),
                                      "cast": _names(world.cast, templates)}}}


# --------------------------------------------------------------------------
# Import
# --------------------------------------------------------------------------
def entry_from_st(d: Dict[str, Any]) -> LoreEntry:
    ext = dict(d.get("extensions") or {}) if isinstance(d.get("extensions"), dict) else {}
    ours = ext.pop("whimsy", None) or {}
    for st_key, ext_key in ST_EXT.items():
        if st_key in d and st_key != "position":
            ext[ext_key] = d[st_key]
    pos = d.get("position")
    if pos not in (None, ST_BEFORE, ST_AFTER):
        ext["position"] = pos                       # top of AN, @depth, …: SillyTavern's to keep
    unmapped = {k: v for k, v in d.items() if k not in _ST_MAPPED and k not in ST_EXT}
    if unmapped:
        ext["_st"] = unmapped
    keys = d.get("key") or []
    second = d.get("keysecondary") or []
    fields = {k: ours[k] for k in ("id", "tags", "visibility", "priority", "guarded", "cover") if ours.get(k) not in (None, "")}
    if ours.get("min_stage"):
        ext["min_stage"] = ours["min_stage"]        # Whimsy's relationship gate: kept, not used here
    return LoreEntry(
        **fields,
        keys=[str(k) for k in (keys if isinstance(keys, list) else [keys]) if str(k).strip()],
        secondary_keys=[str(k) for k in (second if isinstance(second, list) else [second]) if str(k).strip()],
        name=str(d.get("comment") or ""), content=str(d.get("content") or ""),
        constant=bool(d.get("constant")), selective=bool(d.get("selective")),
        insertion_order=d["order"] if isinstance(d.get("order"), int) else 100,
        position="after_char" if pos == ST_AFTER else "before_char",
        enabled=not bool(d.get("disable")), case_sensitive=bool(d.get("caseSensitive")),
        access=[str(a) for a in ours.get("access") or []],      # names until `parse` maps them
        extensions=ext,
    )


def _is_st(entries: Any) -> bool:
    items = entries.values() if isinstance(entries, dict) else entries if isinstance(entries, list) else []
    return any(isinstance(e, dict) and ("key" in e or "uid" in e) for e in items)


def parse(data: Any, templates: Dict[str, Template], name: str = "") -> Tuple[World, List[str]]:
    """A world from an imported file, and warnings. Raises ValueError for a file that
    isn't one. Names in access lists and the cast become ids of `templates`."""
    if not isinstance(data, dict):
        raise ValueError("not a world or lorebook file")
    book = data
    if isinstance(data.get("data"), dict) and "character_book" in data["data"]:
        book = data["data"].get("character_book") or {}          # a whole card: its book
    elif isinstance(data.get("character_book"), dict):
        book = data["character_book"]
    entries = book.get("entries")
    if entries is None:
        raise ValueError("no entries in that file")
    warnings: List[str] = []
    meta = ((data.get("extensions") or {}).get("whimsy") or {}) if isinstance(data.get("extensions"), dict) else {}
    if _is_st(entries):
        items = entries.values() if isinstance(entries, dict) else entries
        lore = [entry_from_st(e) for e in items if isinstance(e, dict)]
        order = [(e.extensions.get("display_index"), i) for i, e in enumerate(lore)]
        lore = [lore[i] for _, i in sorted(order, key=lambda x: (x[0] if isinstance(x[0], int) else 10 ** 9, x[1]))]
    else:
        items = entries.values() if isinstance(entries, dict) else entries
        lore = [lore_from_card_entry(e) for e in items if isinstance(e, dict)]
    by_name = {}
    for tid, t in templates.items():
        by_name.setdefault((t.name or "").strip().lower(), tid)

    def to_ids(names: List[str], what: str) -> List[str]:
        out = []
        for n in names:
            key = str(n).strip().lower()
            if str(n) in templates:
                out.append(str(n))
            elif key in by_name:
                out.append(by_name[key])
            elif key:
                warnings.append(f"{what}: no template called {n} in this project")
        return list(dict.fromkeys(out))

    for e in lore:
        e.access = to_ids(e.access, f"note {e.name or e.id}")
    seen = set()
    for e in lore:
        if e.id in seen:
            e.id = LoreEntry().id
        seen.add(e.id)
    fields = {k: meta[k] for k in (*_WORLD_FIELDS, "writing_style") if k in meta}
    fields["name"] = (name or fields.get("name") or data.get("name") or book.get("name") or "Imported world")[:120]
    if not meta:
        known = {"entries", "name", "extensions", "data", "character_book", "spec", "spec_version"}
        rest = {k: v for k, v in data.items() if k not in known}
        if rest:
            fields["extra"] = {"sillytavern": rest}
    world = World(**fields, timeline=meta.get("timeline") or [], lore=[e for e in lore if e.content.strip()],
                  cast=to_ids(meta.get("cast") or [], "cast"))
    for ev in world.timeline:
        ev.access = to_ids(ev.access, f"event {ev.name or ev.id}")
    layers.unread(world)
    dropped = len(lore) - len(world.lore)
    if dropped:
        warnings.append(f"{dropped} empty note{'s' if dropped != 1 else ''} left out")
    return world, warnings
