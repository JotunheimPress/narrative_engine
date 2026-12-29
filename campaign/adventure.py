"""Adventure packs: a world, a scenario and its characters as one file anyone can import, in companion's
`whimsy_adventure` v1 format (WHIMSY_PARITY_PLAN.md S-23, Whimsy #135), so a pack made in either one
opens in the other.

    manifest.json        {format, version, pack_id, mode, name, exported_at, counts}
    world.json           companion's World
    scenario.json        companion's RelationshipPreset (NE's Scenario)
    characters/NNN.json  companion's CharacterCard (NE's Template)
    persona.json         companion's Persona (NE's PlayerCharacter), optional

Only `fresh` packs, a new start in the world (D-28): a `continue` pack, a story under way, is refused.

**Export** (`export_scenario`) builds every file from the models: the scenario, its world and every
template either names, and, if asked, the scenario's player character, with or without their secrets.
A world that is an era of a setting goes out with the setting combined into it, and its days, its timeline and the
story's own rules go beside companion's fields, which older readers skip (WORLD_ERAS_PLAN.md S-7).
Left out: the project, seed ids of worlds and scenarios, what other apps left in `extra`, and text
embedded in portraits. It is read back before it is handed out.

**Import** (`read_pack`, then `import_pack`) checks the archive (it is untrusted: sizes, names, the
manifest, the ids and how they refer to each other), gives every item a new id (references follow),
and only ever adds: the world gets a free name. A failure removes what it had saved.

Companion's fields that NE has no place for ride along: a preset's relationship sliders, `character_id`,
`style` and `scenario_note` in `Scenario.extra["preset"]`, a lore entry's `min_stage` in its extensions,
a card's other fields in `Template.extra["card"]` (convert.template_from_card), so a pack that comes
back out is the same.
"""
from __future__ import annotations

import base64
import binascii
import io
import json
import re
import secrets
import stat
import uuid
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from pydantic import ValidationError

from campaign import convert, layers
from campaign.models import LoreEntry, PackOffer, PlayerCharacter, Scenario, Template, World
from campaign.ports import NotFound, Refused, Tenant
from campaign.start import initial_state

FORMAT = "whimsy_adventure"
VERSION = 1
MODES = ("fresh", "continue")
MAX_ENTRIES = 512
MAX_FILE = 64 * 1024 ** 2
MAX_TOTAL = 512 * 1024 ** 2
MAX_RATIO = 400                              # uncompressed / compressed, for a file over 1 MiB
MAX_UPLOAD = 64 * 1024 ** 2                  # the zip as sent
KEY = "adventure_pack"                       # World.extra: the pack it came from

_NAME = re.compile(r"^(manifest\.json|world\.json|scenario\.json|persona\.json|characters/\d{3}\.json"
                   r"|campaign/(campaign\.json|state\.json|events\.jsonl))$")
_PACK_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_ITEM_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TIMES = {"created_at", "updated_at"}
PRESET_ONLY = ("character_id", "power_dynamic", "social_acceptance", "affection", "trust", "attraction", "tension",
               "emotional_intimacy", "physical_willingness", "scenario_note", "style")
# Text a person reads: never an id, even when a hand-made id ("mara") is the same word (companion's list).
_TEXT_KEYS = {"name", "display_name", "nickname", "aliases", "title", "text", "content", "description", "keys",
              "secondary_keys", "tags", "comment", "profile", "notes", "note", "relation", "speaker_name", "label",
              "location", "date", "what", "world_time", "start_location", "start_date", "pronouns", "personality", "about"}
CONTINUE_REFUSED = ("this pack carries a story under way; only fresh-start packs can be imported here. "
                    "Export it again from companion as a fresh start")


class AdventureError(Refused):
    """The scenario can't be exported, or the file can't be imported; the message says why."""


# --- portraits (companion's clean_image) ----------------------------------------------------
_PNG = b"\x89PNG\r\n\x1a\n"
# What a PNG needs to look right, animation included. Anything else could be metadata.
_PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT",
             b"bKGD", b"pHYs", b"acTL", b"fcTL", b"fdAT"}
_JPEG_APPS = {0xE0: b"JFIF\0", 0xE2: b"ICC_PROFILE\0", 0xEE: b"Adobe"}    # these change how it looks


def clean_image(b64: Optional[str]) -> Optional[str]:
    """The portrait with only what it needs to be drawn: no text, EXIF, comments, content credentials or
    trailing data. None for anything that isn't a whole PNG or JPEG."""
    if not b64 or not isinstance(b64, str):
        return None
    try:
        raw = base64.b64decode(b64.partition(",")[2] if b64.startswith("data:") else b64, validate=False)
    except (ValueError, binascii.Error):
        return None
    out = _clean_png(raw) if raw.startswith(_PNG) else _clean_jpeg(raw) if raw[:2] == b"\xff\xd8" else None
    return base64.b64encode(out).decode() if out else None


def _clean_png(raw: bytes) -> Optional[bytes]:
    out, at = [_PNG], len(_PNG)
    while at + 12 <= len(raw):
        size = int.from_bytes(raw[at:at + 4], "big")
        kind, end = raw[at + 4:at + 8], at + 12 + size
        if end > len(raw):
            return None
        if kind in _PNG_KEEP:
            out.append(raw[at:end])
        at = end
        if kind == b"IEND":
            return b"".join(out)                # anything after the image goes too
    return None


def _clean_jpeg(raw: bytes) -> Optional[bytes]:
    out, at = [raw[:2]], 2
    while at + 4 <= len(raw) or raw[at:at + 2] == b"\xff\xd9":
        if raw[at] != 0xFF:
            return None
        marker = raw[at + 1]
        if marker == 0xFF:                      # padding before a marker
            at += 1
            continue
        if marker == 0xD9:                      # the end: anything after it goes
            return b"".join(out) + b"\xff\xd9"
        end = at + 2 + int.from_bytes(raw[at + 2:at + 4], "big")
        if end < at + 4 or end > len(raw):
            return None
        segment = raw[at:end]
        at = end
        if marker == 0xDA:                      # a scan: its data runs to the next real marker
            while at + 1 < len(raw) and not (raw[at] == 0xFF and raw[at + 1] not in (0x00, 0xFF)
                                             and not 0xD0 <= raw[at + 1] <= 0xD7):
                at += 1
            out.append(segment + raw[end:at])
        elif 0xE0 <= marker <= 0xEF:
            if marker in _JPEG_APPS and segment[4:].startswith(_JPEG_APPS[marker]):
                out.append(segment)
        elif marker != 0xFE:
            out.append(segment)
    return None


# --- companion's shapes <-> NE's models ------------------------------------------------------
def _lore_in(entries: Any) -> List[LoreEntry]:
    """Companion's LorebookEntry → LoreEntry; `min_stage` goes into the extensions."""
    out = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        d = {k: v for k, v in e.items() if k in LoreEntry.model_fields}
        ext = dict(e.get("extensions") or {}) if isinstance(e.get("extensions"), dict) else {}
        if e.get("min_stage"):
            ext["min_stage"] = e["min_stage"]
        out.append(LoreEntry.model_validate({**d, "extensions": ext}))
    return out


def _lore_out(entries: List[LoreEntry]) -> List[dict]:
    """LoreEntry → companion's LorebookEntry. Other apps' extensions stay behind, as companion's export does."""
    out = []
    for e in entries:
        d = e.model_dump()
        stage = d["extensions"].get("min_stage")
        d["extensions"] = {}
        d["min_stage"] = stage if isinstance(stage, str) else ""
        for k in ("guarded", "cover"):
            if not d[k]:
                del d[k]                          # a pack without them is as it always was
        out.append(d)
    return out


def _days_out(item, *fields: str) -> dict:
    """The fields of WORLD_ERAS_PLAN.md that are set: a pack without them is as it always was."""
    d = item.model_dump(include=set(fields))
    return {k: d[k] for k in fields if d[k]}


def world_in(d: dict) -> World:
    # A pack's world stands alone: it can't be a setting, or name one that happens to be here.
    w = {k: v for k, v in d.items() if k in World.model_fields and k not in _TIMES
         and k not in ("lore", "project_id", "kind", "builds_on")}
    return layers.unread(World.model_validate({**w, "lore": _lore_in(d.get("lore"))}))


def world_out(w: World, cast: List[str]) -> dict:
    return {"id": w.id, "seed_id": "", "name": w.name, "description": w.description, "rules": w.rules,
            "narrator_guidance": w.narrator_guidance, "lore": _lore_out(w.lore), "cast": cast,
            "relationship_mode": w.relationship_mode, "extra": {},
            **_days_out(w, "starts", "ends", "timeline", "writing_style")}


def scenario_in(d: dict) -> Scenario:
    s = {k: v for k, v in d.items() if k in Scenario.model_fields and k not in _TIMES
         and k not in ("lore", "project_id", "player_id", "extra", "pack")}
    preset = {k: d[k] for k in PRESET_ONLY if k in d}
    return layers.unread(Scenario.model_validate({
        **s, "player_id": d.get("persona_id") or "", "lore": _lore_in(d.get("lore")),
        "extra": {"preset": preset} if preset else {}}))


def _story_out(sc: Scenario) -> dict:
    """What the story is about, when it says. Never what the character needs: its next author may be its player."""
    s = sc.story
    if not (s.want or s.need or s.question):
        return {}                                 # a pack without it is as it always was
    return {"story": {"want": s.want, "question": s.question, **({"need_left_out": True} if s.need else {})}}


def scenario_out(sc: Scenario, cast: List[str], members: List[str], player_id: str, left_out: str) -> dict:
    """`left_out`: the player character's name when they stay behind, so People don't bring them back as an NPC."""
    preset = sc.extra.get("preset") if isinstance(sc.extra.get("preset"), dict) else {}
    people = [p.model_dump() for p in sc.people
              if not (left_out and p.name.strip().lower() == left_out.strip().lower())]
    state = dict(sc.initial_state or {})
    if not player_id:
        state.pop("player_id", None)
    return {**{k: preset[k] for k in PRESET_ONLY if k in preset},
            "id": sc.id, "name": sc.name, "description": sc.description, "persona_id": player_id,
            "opening": [o.model_dump() for o in sc.opening], "lore": _lore_out(sc.lore),
            "scene_beats": list(sc.scene_beats), "people": people, "world_id": sc.world_id,
            "start_date": sc.start_date, "start_location": sc.start_location, "cast": cast, "members": members,
            "initial_state": state, "seed_id": "", **_story_out(sc),
            **_days_out(sc, "starts_on", "timeline", "rules", "narrator_guidance", "leaves_out",
                        "writing_style")}


def template_in(d: dict) -> Template:
    """Companion's CharacterCard → a template: convert.template_from_card, with the book's entries read as
    companion writes them (`id`, `visibility`, `access` on the entry) and the portrait cleaned."""
    card = {k: v for k, v in d.items() if k not in ("character_book", "image", "id")}
    t = convert.template_from_card(card)
    book = d.get("character_book") if isinstance(d.get("character_book"), dict) else {}
    t.lore = [e for e in _lore_in(book.get("entries")) if e.content.strip()]
    t.id, t.image = d["id"], clean_image(d.get("image"))
    return t


_RPG_OUT = ("aliases", "role", "speech_style", "goals", "secret_ids", "groups", "seed_id")


def template_out(t: Template) -> dict:
    card = dict((t.extra or {}).get("card") or {}) if isinstance((t.extra or {}).get("card"), dict) else {}
    ext = dict(card.get("extensions") or {}) if isinstance(card.get("extensions"), dict) else {}
    rpg = {k: getattr(t, k) for k in _RPG_OUT if getattr(t, k) not in ("", [], None)}
    rpg["agency"] = t.agency.model_dump()
    if t.relationships:
        rpg["relationships"] = [r.model_dump(exclude_none=True) for r in t.relationships]
    settings = convert.card_settings(ext)        # a template stored before 2026-12-10 has the older key
    ext.pop(convert.OLD_SETTINGS_KEY, None)
    if t.people:
        settings["people"] = [p.model_dump() for p in t.people]
    ext["whimsy"] = {**settings, **rpg}
    unmapped = card.get("unmapped") if isinstance(card.get("unmapped"), dict) else {}
    out = {**unmapped, **{k: card[k] for k in convert.CARD_KEPT if k in card}}   # fields NE had no place for
    out.update({"id": t.id, "name": t.name, "description": t.description, "personality": t.personality,
                "mes_example": t.example_dialogue, "first_mes": t.first_line, "pronouns": t.pronouns,
                "image": clean_image(t.image), "extensions": ext})
    if t.lore:
        out["character_book"] = {"entries": _lore_out(t.lore), "extensions": {}}
    return out


def player_in(d: dict) -> PlayerCharacter:
    p = convert.players_from({k: v for k, v in d.items() if k not in ("id", "image")})[0]
    p.id, p.image = d["id"], clean_image(d.get("image"))
    p.extra = {k: v for k, v in p.extra.items() if k not in ("seed_pack",)}
    groups = p.extra.pop("groups", None)                 # companion keeps a persona's groups in extra
    if isinstance(groups, list) and not p.groups:
        p.groups = [convert.clean_id(g) for g in groups if convert.clean_id(g)][:12]
    if isinstance(p.extra.get("seed_id"), str) and not p.seed_id:
        p.seed_id = convert.clean_id(p.extra.pop("seed_id"))
    return p


def player_out(p: PlayerCharacter, with_secrets: bool) -> dict:
    d = p.model_dump(exclude={"project_id", "seed_id", "groups", "schema_version", "created_at", "updated_at",
                              "extra"})
    d["image"] = clean_image(p.image)
    d["is_default"] = False
    d["extra"] = {k: v for k, v in (("seed_id", p.seed_id), ("groups", p.groups)) if v}
    if not with_secrets:
        d["secrets"] = []
    return d


# --- export --------------------------------------------------------------------------------
def export_scenario(tenant: Tenant, scenario_id: str, player: Optional[bool] = None,
                    player_secrets: Optional[bool] = None) -> tuple:
    """A fresh-start pack of a scenario: (zip bytes, manifest). `player` adds the scenario's player
    character, with their secrets unless `player_secrets` is False. Left out, a scenario made into a pack
    exports as its pack says (ADVENTURE_PACKS_PLAN.md D-7), and any other without its player character."""
    cat = tenant.catalog
    sc = cat.scenarios.get(scenario_id)
    if sc is None:
        raise AdventureError("scenario not found")
    offer = sc.pack
    pc = cat.players.get(sc.player_id) if sc.player_id else None
    if player is None:                  # a pack whose persona was deleted since goes out without one
        player = bool(offer and offer.persona and pc is not None)
    if player_secrets is None:
        player_secrets = offer.persona_secrets if offer is not None else True
    world = cat.worlds.get(sc.world_id)
    if world is None:
        raise AdventureError("this scenario's world was deleted")
    world = layers.whole(tenant, world, sc)
    if player and pc is None:
        raise AdventureError("this scenario has no player character to include")
    present = list((sc.initial_state or {}).get("active_npc_ids") or []) if isinstance(
        (sc.initial_state or {}).get("active_npc_ids"), list) else []
    wanted = list(dict.fromkeys(list(world.cast) + list(sc.members) + list(sc.cast) + present))
    templates = {i: t for i in wanted if (t := cat.templates.get(i)) is not None}
    files = {"world.json": world_out(world, [c for c in world.cast if c in templates]),
             "scenario.json": scenario_out(sc, [c for c in sc.cast if c in templates],
                                           [c for c in sc.members if c in templates],
                                           pc.id if player else "", pc.name if pc is not None and not player else "")}
    for n, t in enumerate(templates.values(), 1):
        files[f"characters/{n:03d}.json"] = template_out(t)
    if player:
        files["persona.json"] = player_out(pc, player_secrets)
    manifest = {"format": FORMAT, "version": VERSION, "pack_id": offer.pack_id if offer else secrets.token_hex(16),
                "mode": "fresh", "name": (offer.name if offer else "") or sc.name or world.name,
                "exported_at": datetime.now(timezone.utc).date().isoformat(),
                "counts": {"characters": len(templates), "lore": len(world.lore), "persona": int(player), "turns": 0}}
    if offer and offer.about:
        manifest["about"] = offer.about
    bodies = [("manifest.json", json.dumps(manifest, indent=2))] + [
        (name, json.dumps(d, indent=2, ensure_ascii=False)) for name, d in files.items()]
    sizes = [len(b.encode()) for _, b in bodies]
    if max(sizes) > MAX_FILE or sum(sizes) > MAX_TOTAL:
        raise AdventureError("too large for one pack")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for name, body in bodies:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            data = body.encode()
            # An import refuses what looks like a zip bomb; text that repetitive goes in as it is.
            tight = len(data) > 1024 ** 2 and len(zlib.compress(data, 6)) * MAX_RATIO <= len(data)
            info.compress_type = zipfile.ZIP_STORED if tight else zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            zf.writestr(info, data)
    data = buf.getvalue()
    try:
        read_pack(data)                         # never hand out a pack that every import refuses
    except AdventureError as exc:
        raise AdventureError(f"part of this scenario can't go in a pack: {exc}")
    return data, manifest


# --- a scenario made into a pack (ADVENTURE_PACKS_PLAN.md S-1) -------------------------------------------
PACK_NAME_MAX = 80
PACK_ABOUT_MAX = 600


def set_pack(tenant: Tenant, scenario_id: str, name: str, about: str = "", persona: bool = False,
             persona_secrets: bool = False) -> PackOffer:
    """Make the scenario an adventure pack, or change its pack. Its `pack_id` and `created_at` stay."""
    cat = tenant.catalog
    sc = cat.scenarios.get(scenario_id)
    if sc is None:
        raise NotFound("scenario not found")
    if not sc.world_id or cat.worlds.get(sc.world_id) is None:
        raise Refused("a scenario needs a world to be an adventure pack")
    name, about = " ".join(str(name or "").split()), str(about or "").strip()
    if not name:
        raise Refused("give the pack a name")
    if len(name) > PACK_NAME_MAX:
        raise Refused(f"the pack's name is longer than {PACK_NAME_MAX} characters")
    if len(about) > PACK_ABOUT_MAX:
        raise Refused(f"what the pack is about is longer than {PACK_ABOUT_MAX} characters")
    if persona and (not sc.player_id or cat.players.get(sc.player_id) is None):
        raise Refused("this scenario has no persona to include")
    stamp = datetime.now(timezone.utc).isoformat()
    old = sc.pack
    offer = PackOffer(name=name, about=about, persona=bool(persona), persona_secrets=bool(persona and persona_secrets),
                      updated_at=stamp, **({"pack_id": old.pack_id, "created_at": old.created_at} if old else
                                           {"created_at": stamp}))
    cat.scenarios.save(sc.model_copy(update={"pack": offer, "updated_at": stamp}))
    return offer


def unmark_pack(tenant: Tenant, scenario_id: str) -> bool:
    """The scenario is no longer a pack; nothing else about it changes. False if it wasn't one."""
    cat = tenant.catalog
    sc = cat.scenarios.get(scenario_id)
    if sc is None:
        raise NotFound("scenario not found")
    if sc.pack is None:
        return False
    cat.scenarios.save(sc.model_copy(update={"pack": None, "updated_at": datetime.now(timezone.utc).isoformat()}))
    return True


def filename(manifest: dict) -> str:
    """Named for the adventure, never for who made it."""
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", str(manifest.get("name") or "")).strip("-")[:60] or "adventure"
    return f"{safe}.whimsy-adventure.zip"


# --- import --------------------------------------------------------------------------------
@dataclass
class Pack:
    manifest: dict
    world: dict
    scenario: dict
    persona: Optional[dict]
    cards: List[dict] = field(default_factory=list)


def _doc(zf: zipfile.ZipFile, name: str) -> dict:
    # zipfile reads no more than the header's size and checks the CRC, so the size check stands.
    d = json.loads(zf.read(name).decode("utf-8"))
    if not isinstance(d, dict):
        raise AdventureError(f"{name} isn't an object")
    return d


def _check_sizes(infos: List[zipfile.ZipInfo]) -> None:
    """Refuse links and anything too large or too compressed, from the headers alone."""
    total = 0
    for info in infos:
        if stat.S_ISLNK(info.external_attr >> 16):
            raise AdventureError(f"{info.filename}: links aren't allowed")
        if info.file_size > MAX_FILE:
            raise AdventureError(f"{info.filename} is too large")
        if info.file_size > 1024 ** 2 and info.file_size > MAX_RATIO * max(info.compress_size, 1):
            raise AdventureError(f"{info.filename} is compressed too tightly to be safe")
        total += info.file_size
    if total > MAX_TOTAL:
        raise AdventureError("too large")


def read_pack(data: bytes) -> Pack:
    """Read and check a pack. Writes nothing."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return _read(zf)
    except AdventureError:
        raise
    except ValidationError as exc:
        e = exc.errors()[0]
        raise AdventureError(f"{exc.title}: {'.'.join(map(str, e['loc']))}: {e['msg']}")
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError) as exc:
        raise AdventureError(f"not a readable zip file ({exc})")
    except (ValueError, KeyError, RuntimeError, NotImplementedError, RecursionError, OverflowError,
            AttributeError, TypeError, IndexError) as exc:
        raise AdventureError(f"unreadable ({exc})")


def _read(zf: zipfile.ZipFile) -> Pack:
    infos = [i for i in zf.infolist() if not i.filename.endswith("/")]
    names = [i.filename for i in infos]
    if len(infos) > MAX_ENTRIES:
        raise AdventureError(f"too many files ({len(infos)})")
    if "manifest.json" not in names:
        raise AdventureError("not an adventure pack (no manifest.json)")
    _check_sizes(infos)
    m = _doc(zf, "manifest.json")
    if m.get("format") != FORMAT:
        raise AdventureError("not an adventure pack")
    version = m.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise AdventureError("its manifest has no valid version")
    if version > VERSION:
        raise AdventureError(f"it was made by a newer version of the format ({version})")
    if m.get("mode") not in MODES or not isinstance(m.get("pack_id"), str) or not _PACK_ID.match(m["pack_id"]):
        raise AdventureError("its manifest is damaged")
    for n in names:
        if not _NAME.match(n) or names.count(n) > 1:
            raise AdventureError(f"{n}: not part of an adventure pack")
    if m["mode"] == "continue":
        raise AdventureError(CONTINUE_REFUSED)
    for n in ("world.json", "scenario.json"):
        if n not in names:
            raise AdventureError(f"{n} is missing")
    pack = Pack(m, _doc(zf, "world.json"), _doc(zf, "scenario.json"),
                _doc(zf, "persona.json") if "persona.json" in names else None,
                [_doc(zf, n) for n in sorted(names) if n.startswith("characters/")])
    _validate(pack)
    return pack


def _validate(pack: Pack) -> None:
    """Everything converts, and the ids inside agree with each other."""
    docs = [pack.world, pack.scenario, *pack.cards] + ([pack.persona] if pack.persona is not None else [])
    ids = [d.get("id") for d in docs]
    if not all(isinstance(i, str) and _ITEM_ID.match(i) for i in ids) or len(set(ids)) != len(ids):
        raise AdventureError("its ids are damaged")
    world, sc = world_in(pack.world), scenario_in(pack.scenario)
    try:
        layers.dates(world)
    except Refused as exc:
        raise AdventureError(str(exc))
    for d in pack.cards:
        template_in(d)
    if pack.persona is not None:
        player_in(pack.persona)
    if sc.world_id != world.id:
        raise AdventureError("its scenario belongs to another world")
    if sc.player_id and (pack.persona is None or sc.player_id != pack.persona["id"]):
        sc.player_id = ""                       # a persona left behind: the importer picks their own
    initial_state(sc)


def _remap(obj: Any, ids: Dict[str, str]) -> Any:
    """Every id, as a value or a key, becomes its new one. Text stays as it is."""
    if isinstance(obj, str):
        return ids.get(obj, obj)
    if isinstance(obj, list):
        return [_remap(v, ids) for v in obj]
    if isinstance(obj, dict):
        return {ids.get(k, k): (v if k in _TEXT_KEYS and _texts(v) else _remap(v, ids)) for k, v in obj.items()}
    return obj


def _texts(v: Any) -> bool:
    return isinstance(v, str) or (isinstance(v, list) and all(isinstance(x, str) for x in v))


def _free_name(name: str, taken: Set[str]) -> str:
    low = {t.strip().lower() for t in taken}
    if name.strip().lower() not in low:
        return name
    n = 2
    while f"{name} ({n})".strip().lower() in low:
        n += 1
    return f"{name} ({n})"


def seen_before(tenant: Tenant, pack: Pack) -> bool:
    """Has this very file been imported into the project already?"""
    def came(w: World) -> str:
        v = w.extra.get(KEY)
        return v.get("pack_id", "") if isinstance(v, dict) else ""
    return any(came(w) == pack.manifest["pack_id"] for w in tenant.catalog.worlds.list())


def describe(tenant: Tenant, pack: Pack) -> dict:
    """What a pack holds, to show before it is imported."""
    return {"mode": pack.manifest["mode"], "name": str(pack.manifest.get("name") or pack.world.get("name") or ""),
            "about": str(pack.manifest.get("about") or ""),
            "world": str(pack.world.get("name") or ""), "scenario": str(pack.scenario.get("name") or ""),
            "persona": str((pack.persona or {}).get("name") or ""),
            "characters": [str(c.get("name") or "") for c in pack.cards],
            "lore": len(pack.world.get("lore") or []), "seen_before": seen_before(tenant, pack)}


def import_pack(tenant: Tenant, pack: Pack) -> dict:
    """Add the pack to the project as new items; nothing already there is touched. Every item gets a new id
    (references follow), so the same pack imported twice is two copies (`seen_before` says so)."""
    again = seen_before(tenant, pack)
    docs = [pack.world, pack.scenario, *pack.cards] + ([pack.persona] if pack.persona is not None else [])
    ids = {d["id"]: str(uuid.uuid4()) for d in docs}
    world = world_in(_remap(pack.world, ids))
    sc = scenario_in(_remap(pack.scenario, ids))
    templates = [template_in(_remap(d, ids)) for d in pack.cards]
    player = player_in(_remap(pack.persona, ids)) if pack.persona is not None else None
    if player is None or sc.player_id != player.id:
        sc.player_id = ""
    world.name = _free_name(world.name, {w.name for w in tenant.catalog.worlds.list()})
    world.seed_id = ""
    # Every item names its import, so the pack can be listed and deleted as one (ADVENTURE_PACKS_PLAN.md D-3);
    # the world also keeps what the list shows.
    import_id = uuid.uuid4().hex
    tag = {"pack_id": pack.manifest["pack_id"], "import_id": import_id}
    world.extra = {**world.extra, KEY: {**tag, "name": str(pack.manifest.get("name") or world.name),
                                        "about": str(pack.manifest.get("about") or "")[:600],
                                        "imported_at": datetime.now(timezone.utc).isoformat()}}
    for item in (sc, *templates, *([player] if player is not None else [])):
        item.extra = {**item.extra, KEY: dict(tag)}
    have = set(world.cast)
    world.cast += [c for c in sc.members if c not in have]           # a scenario's members are in its world
    seen: Set[str] = set()
    for e in world.lore:
        if not e.id or e.id in seen:
            e.id = uuid.uuid4().hex[:12]
        seen.add(e.id)
    project = tenant.project_id
    saved: List[tuple] = []
    cat = tenant.catalog
    try:
        for t in templates:
            saved.append((cat.templates, cat.templates.save(t.model_copy(update={"project_id": project})).id))
        if player is not None:
            saved.append((cat.players, cat.players.save(player.model_copy(update={"project_id": project})).id))
        saved.append((cat.worlds, cat.worlds.save(world.model_copy(update={"project_id": project})).id))
        saved.append((cat.scenarios, cat.scenarios.save(sc.model_copy(update={"project_id": project})).id))
    except BaseException:
        for coll, item_id in reversed(saved):
            coll.delete(item_id)
        raise
    return {"mode": "fresh", "name": str(pack.manifest.get("name") or world.name), "world": world.name,
            "import_id": import_id, "world_id": world.id, "scenario_id": sc.id, "player_id": player.id if player else "",
            "template_ids": [t.id for t in templates],
            "counts": {"characters": len(templates), "lore": len(world.lore), "persona": int(player is not None)},
            "seen_before": again}
