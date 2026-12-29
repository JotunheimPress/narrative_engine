"""Character and player files from elsewhere → templates and player characters. Ported from
Whimsy's services/card_io.py (card_from_spec, entry_from_spec), services/npc.py and
services/persona_io.py, mapped onto narrative_engine's flat fields.

Templates come from:
- a V2/V3 character card (JSON: `{"spec": "chara_card_v2" | "chara_card_v3", "data": {...}}`
  or a bare data dict). Whimsy's RPG fields ride in `data.extensions.whimsy`, its People in
  `data.extensions.pantheon.people`. The character_book becomes the template's lore.
- an NPC seed in the RPG brief's shape (`nature`, `background`, `motivations`,
  `relationships`, `agency`, …).
Card fields a template has no place for (scenario, system prompt, greetings, creator …) are
kept in `extra["card"]`, and unknown keys elsewhere in `extra`, so nothing is lost.

Player characters come from Whimsy's `whimsy_persona` export, the brief's persona seed shape
(appearance as an object, `magic`, `birth_year`, secret ids, `control.ai_may_control_*`),
SillyTavern's persona backup, or any object with a `name`.

Every file is untrusted data: strings are capped, ids cleaned, and nothing is run or followed.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

from campaign.models import (AGENCY_DEFAULTS, LoreEntry, PlayerCharacter, PlayerControl, PlayerSecret, Template,
                             TimelineEvent, clean_id)

LORE_EXT_FIELDS = ("id", "tags", "visibility", "access", "guarded", "cover")
CARD_KEPT = ("scenario", "system_prompt", "post_history_instructions", "alternate_greetings", "tags",
             "creator", "creator_notes", "character_version", "nickname", "group_only_greetings")
_ENTRY_MAPPED = {"keys", "content", "extensions", "enabled", "insertion_order", "case_sensitive", "name",
                 "priority", "comment", "selective", "secondary_keys", "constant", "position", "min_stage", "id"}


def text(v: Any) -> str:
    """A string from a string, a list of strings or a {label: value} object."""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return ", ".join(t for t in (text(x).strip() for x in v) if t)
    if isinstance(v, dict):
        return "; ".join(f"{k}: {t}" for k, t in ((k, text(x).strip()) for k, x in v.items()) if t)
    return str(v)


# --------------------------------------------------------------------------
# Lore
# --------------------------------------------------------------------------
def lore_from_card_entry(e: Dict[str, Any]) -> LoreEntry:
    """One character_book entry → a LoreEntry. Whimsy's fields come from extensions.whimsy;
    the source's own extensions stay, and unmapped keys go under extensions["_card"]."""
    ext = dict(e.get("extensions") or {}) if isinstance(e.get("extensions"), dict) else {}
    ours = ext.pop("whimsy", None) or {}
    fields = {k: ours[k] for k in LORE_EXT_FIELDS if ours.get(k) not in (None, "")}
    unmapped = {k: v for k, v in e.items() if k not in _ENTRY_MAPPED}
    if unmapped:
        ext["_card"] = unmapped
    if ours.get("min_stage") or e.get("min_stage"):
        ext["min_stage"] = ours.get("min_stage") or e.get("min_stage")   # Whimsy's relationship gate
    position = e.get("position") if e.get("position") in ("before_char", "after_char") else "before_char"
    return LoreEntry(
        **fields,
        keys=[str(k) for k in (e.get("keys") or []) if str(k).strip()],
        content=text(e.get("content")),
        enabled=e.get("enabled", True) is not False,
        insertion_order=e["insertion_order"] if isinstance(e.get("insertion_order"), int) else 100,
        case_sensitive=bool(e.get("case_sensitive")),
        name=text(e.get("name") or e.get("comment")),
        priority=e["priority"] if isinstance(e.get("priority"), int) else 10,
        selective=bool(e.get("selective")),
        secondary_keys=[str(k) for k in (e.get("secondary_keys") or []) if str(k).strip()],
        constant=bool(e.get("constant")),
        position=position,
        comment=text(e.get("comment")),
        extensions=ext,
    )


def lore_from_seed(d: Any, fallback_id: str) -> LoreEntry:
    """A lore entry in the brief's shape ({id, title, keywords, content, visibility, access})."""
    if not isinstance(d, dict):
        raise ValueError("a lore entry must be an object")
    keys = d.get("keywords", d.get("keys", []))
    entry: Dict[str, Any] = {
        "id": clean_id(d.get("id") or fallback_id),
        "name": text(d.get("title") or d.get("name")).strip()[:120],
        "keys": [str(k).strip() for k in (keys if isinstance(keys, list) else [keys]) if str(k).strip()][:20],
        "content": text(d.get("content") or d.get("text")).strip(),
        "tags": [str(t).strip() for t in d.get("tags") or [] if str(t).strip()][:20],
        "visibility": d.get("visibility", "public"),
        "access": [clean_id(a) for a in d.get("access") or [] if clean_id(a)],
    }
    for k in ("priority", "enabled", "constant", "case_sensitive", "insertion_order", "comment", "guarded", "cover"):
        if k in d:
            entry[k] = d[k]
    if not entry["content"]:
        raise ValueError(f"lore entry {entry['id'] or '?'} has no content")
    return LoreEntry(**entry)


def event_from_seed(d: Any) -> TimelineEvent:
    """A timeline event ({id, name, on, until, what, access, after, depends_on}). Without an id it takes its name's,
    so the same pack imported again finds the event a playthrough has marked."""
    if not isinstance(d, dict):
        raise ValueError("an event must be an object")
    name = text(d.get("name") or d.get("title")).strip()
    fields = {k: d[k] for k in ("on", "until", "after", "enabled") if k in d}
    return TimelineEvent(id=clean_id(d.get("id") or name) or clean_id(d.get("on")) or "event", name=name,
                         what=text(d.get("what") or d.get("content")).strip(),
                         **{k: [clean_id(x) for x in d.get(k) or [] if clean_id(x)] for k in ("access", "depends_on")},
                         **{"on": "", **fields})


# --------------------------------------------------------------------------
# Templates
# --------------------------------------------------------------------------
_RPG = ("aliases", "role", "speech_style", "goals", "secret_ids", "agency", "relationships", "groups", "seed_id")
# Whimsy keeps its own card settings (writing, people, scene_beats, starters, …) in extensions.whimsy beside
# the RPG fields since 2026-12-10; cards made before had them under this key, still read.
OLD_SETTINGS_KEY = "pantheon"


def card_settings(ext: Any) -> Dict[str, Any]:
    """Whimsy's card settings from a card's extensions: extensions.whimsy less the RPG fields, over the
    older key's. A new dict."""
    if not isinstance(ext, dict):
        return {}
    old = ext.get(OLD_SETTINGS_KEY) if isinstance(ext.get(OLD_SETTINGS_KEY), dict) else {}
    new = ext.get("whimsy") if isinstance(ext.get("whimsy"), dict) else {}
    return {**old, **{k: v for k, v in new.items() if k not in _RPG and k != "seed_pack"}}


def _rpg_fields(d: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: d[k] for k in _RPG if d.get(k) not in (None, "", [], {})}
    if isinstance(out.get("agency"), dict):
        out["agency"] = {k: bool(out["agency"].get(k, v)) for k, v in AGENCY_DEFAULTS.items()}
    elif "agency" in out:
        out.pop("agency")
    return out


def is_card(d: Any) -> bool:
    return isinstance(d, dict) and (any(k in d for k in ("spec", "data")) or isinstance(d.get("first_mes"), str))


def template_from_card(spec: Dict[str, Any]) -> Template:
    """A V2/V3 card (or a bare data dict) → a template."""
    data = spec.get("data", spec) if isinstance(spec, dict) else {}
    if not isinstance(data, dict) or not text(data.get("name")).strip():
        raise ValueError("a card needs a name")
    ext = dict(data.get("extensions") or {}) if isinstance(data.get("extensions"), dict) else {}
    settings = card_settings(ext)
    rpg = _rpg_fields(ext.pop("whimsy", None) or {})
    ext.pop(OLD_SETTINGS_KEY, None)
    people = settings.pop("people", None)
    if settings:
        ext["whimsy"] = settings
    book = data.get("character_book") if isinstance(data.get("character_book"), dict) else {}
    lore = [lore_from_card_entry(e) for e in book.get("entries") or [] if isinstance(e, dict)]
    card = {k: data[k] for k in CARD_KEPT if data.get(k) not in (None, "", [])}
    if ext:
        card["extensions"] = ext
    known = set(CARD_KEPT) | {"name", "description", "personality", "mes_example", "first_mes", "character_book",
                              "extensions", "pronouns"}
    unknown = {k: v for k, v in data.items() if k not in known}
    if unknown:
        card["unmapped"] = unknown
    return Template(name=text(data.get("name")).strip()[:80], description=text(data.get("description")),
                    personality=text(data.get("personality")), example_dialogue=text(data.get("mes_example")),
                    first_line=text(data.get("first_mes")), pronouns=text(data.get("pronouns")).strip()[:40],
                    lore=[e for e in lore if e.content.strip()], people=people if isinstance(people, list) else [],
                    extra={"card": card} if card else {}, **rpg)


_SEED_USED = {"schema_version", "id", "name", "aliases", "role", "nature", "personality", "background",
              "description", "appearance", "relationships", "motivations", "goals", "speech_style", "secret_ids",
              "agency", "pronouns", "first_message", "greeting", "scenario", "tags", "groups", "people"}


def template_from_seed(d: Dict[str, Any], seed_id: str = "") -> Template:
    """An NPC seed in the brief's shape (or a V2/V3 card) → a template."""
    if is_card(d):
        t = template_from_card(d)
    else:
        if not isinstance(d, dict):
            raise ValueError("a character must be an object")
        desc = [text(d.get(k)).strip() for k in ("nature", "description", "background")]
        appearance = text(d.get("appearance")).strip()[:600]
        if appearance:
            desc.append(f"Appearance: {appearance}")
        rpg = _rpg_fields({**d, "goals": d.get("goals") or d.get("motivations") or []})
        rest = {k: v for k, v in d.items() if k not in _SEED_USED}
        extra: Dict[str, Any] = {"seed": rest} if rest else {}
        if d.get("scenario") or d.get("tags"):
            extra["card"] = {k: d[k] for k in ("scenario", "tags") if d.get(k)}
        t = Template(name=text(d.get("name")).strip()[:80] or seed_id or "Someone",
                     description="\n\n".join(x for x in desc if x), personality=text(d.get("personality")).strip(),
                     pronouns=text(d.get("pronouns")).strip()[:40],
                     first_line=text(d.get("first_message") or d.get("greeting")).strip(),
                     people=d.get("people") if isinstance(d.get("people"), list) else [], extra=extra, **rpg)
    if seed_id:
        t.seed_id = clean_id(seed_id)
    return t


# --------------------------------------------------------------------------
# Player characters
# --------------------------------------------------------------------------
PERSONA_SPEC = "whimsy_persona"
_ONE_LINE = {"name": 80, "title": 120, "pronouns": 40, "appearance": 200, "writing_style": 300, "age": 100,
             "origin": 100, "family": 100}
_MULTI_LINE = {"description": 4000, "background": 4000, "personality": 300, "abilities": 400, "limitations": 300}
_PLAYER_KNOWN = set(PlayerCharacter.model_fields) - {"id", "extra", "project_id", "created_at", "updated_at"}
SECRETS_MAX = 10


def _secrets(items: Any) -> List[PlayerSecret]:
    """Each {id, text}. A bare string is an id when it looks like one ("possible_pendragon_heir")
    and text otherwise. One with an id but no text is kept, as a slot to write."""
    out, seen = [], set()
    for s in items if isinstance(items, list) else []:
        if isinstance(s, str):
            s = {"id": s} if re.fullmatch(r"[a-z0-9_-]{1,64}", s.strip()) else {"text": s}
        if not isinstance(s, dict):
            continue
        body = " ".join(str(s.get("text") or "").split())[:400]
        sid = clean_id(s.get("id"))
        if not (body or sid):
            continue
        sec = PlayerSecret(text=body, **({"id": sid} if sid else {}))
        if sec.id not in seen:
            seen.add(sec.id)
            out.append(sec)
    return out[:SECRETS_MAX]


def _player_fields(d: Dict[str, Any]) -> Dict[str, Any]:
    """The brief's seed shape (or Whimsy's own) → PlayerCharacter fields; the rest → extra."""
    out: Dict[str, Any] = {}
    extra: Dict[str, Any] = dict(d["extra"]) if isinstance(d.get("extra"), dict) else {}
    used = {"id", "is_default", "extra", "schema_version", "age", "birth_year", "appearance", "abilities",
            "magic", "secrets", "control", "seed_id"}
    for k in ("name", "title", "pronouns", "description", "background", "writing_style", "origin", "family",
              "personality", "limitations", "image", "guard", "groups", "template_id"):
        if d.get(k) not in (None, "", [], {}):
            out[k] = d[k]
    if d.get("age") not in (None, ""):
        out["age"] = text(d["age"])
    elif isinstance(d.get("birth_year"), (int, str)) and str(d["birth_year"]).strip():
        out["age"] = f"Born {d['birth_year']}"
    look = d.get("appearance")
    if isinstance(look, dict):
        look = dict(look)
        if "portrait" in look:
            extra["appearance"] = {"portrait": look.pop("portrait")}
        parts = []
        for k, v in look.items():
            t = text(v).strip().rstrip(".")
            if t and k in ("hair", "eyes") and k not in t.lower():
                head, sep, rest = t.partition(";")
                t = f"{head.rstrip()} {k}{sep}{rest}"
            if t:
                parts.append(t)
        out["appearance"] = "; ".join(parts)
    elif look:
        out["appearance"] = look
    abilities = [text(d.get("abilities"))] if d.get("abilities") else []
    magic = d.get("magic")
    if isinstance(magic, dict):
        head, pot = text(magic.get("inheritance")).strip(), text(magic.get("potential")).strip()
        head = f"{head} ({pot.lower()} potential)" if head and pot else head or (f"{pot} potential" if pot else "")
        abilities.append(": ".join(x for x in (head, text(magic.get("abilities")).strip()) if x))
        if magic.get("limitations") and not out.get("limitations"):
            out["limitations"] = text(magic["limitations"])
        rest = {k: v for k, v in magic.items() if k not in ("inheritance", "potential", "abilities", "limitations")}
        if rest:
            extra["magic"] = rest
    if any(a.strip() for a in abilities):
        out["abilities"] = ". ".join(a.strip().rstrip(".") for a in abilities if a.strip())
    if d.get("secrets"):
        out["secrets"] = _secrets(d["secrets"])
    ctl = d.get("control")
    if isinstance(ctl, dict):
        out["control"] = PlayerControl(**{k: bool(ctl.get(k, ctl.get(f"ai_may_control_{k}", False)))
                                          for k in ("actions", "dialogue", "thoughts")})
        rest = {k: v for k, v in ctl.items() if not k.startswith("ai_may_control_")
                and k not in ("actions", "dialogue", "thoughts")}
        if rest:
            extra["control"] = rest
    for k, v in d.items():
        if k not in used and k not in out and k not in _PLAYER_KNOWN:
            extra[k] = v
    for k, cap in _ONE_LINE.items():
        if k in out:
            out[k] = " ".join(text(out[k]).split())[:cap]
    for k, cap in _MULTI_LINE.items():
        if k in out:
            out[k] = text(out[k]).strip()[:cap]
    if not isinstance(out.get("image"), str):
        out.pop("image", None)
    if not isinstance(out.get("guard"), bool):
        out.pop("guard", None)
    if extra:
        out["extra"] = extra
    return out


def players_from(obj: Any) -> List[PlayerCharacter]:
    """Every player character in an imported JSON value. Raises ValueError when there's none."""
    if not isinstance(obj, dict):
        raise ValueError("not a player character file")
    if obj.get("spec") == PERSONA_SPEC:
        found = [obj.get("data") or {}]
    elif isinstance(obj.get("personas"), dict):                     # SillyTavern backup
        descs = obj.get("persona_descriptions") or {}
        found = []
        for avatar, name in obj["personas"].items():
            desc = descs.get(avatar) or {}
            found.append({"name": name, "description": desc.get("description", ""),
                          "extra": {"sillytavern": {"avatar": avatar,
                                                    **{k: v for k, v in desc.items() if k != "description"}}}})
    elif isinstance(obj.get("data"), dict) and obj["data"].get("name"):
        found = [obj["data"]]
    else:
        found = [obj]
    out = [PlayerCharacter(**_player_fields(d)) for d in found
           if isinstance(d, dict) and str(d.get("name") or "").strip()]
    if not out:
        raise ValueError("no player character with a name in that file")
    return out
