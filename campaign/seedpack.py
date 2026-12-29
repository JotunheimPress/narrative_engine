"""Seed pack import: a folder in the RPG brief's layout → a project's catalog. Ported from
Whimsy's services/world_io.py (companion `5ecfd6c`).

    <pack>/
      world.json            {id, name, description, rules, narrator_guidance, writing_style,
                             relationship_mode, cast: [character ids], lore: [...],
                             starts, ends, timeline: [{id, name, on, until, what, access,
                             after, depends_on}]}                                      (required)
      narrator.md           more narrator guidance, appended                        (optional)
      personas/*.json       player character seeds (campaign/convert.players_from formats)
      characters/*.json     NPC seeds in the brief's shape, or V2/V3 cards (JSON)
      lore/*.json           one entry, a list, or {"entries": [...]}
      scenarios/*.json      {id, name, premise, world_id, start_date, start_location,
                             cast, people, initial_state, opening, scene_beats, starts_on,
                             timeline, rules, narrator_guidance, writing_style, content_rating, leaves_out}
      assets/portraits/<id>.png   portraits, by seed id

Every file is untrusted data. The pack is parsed and checked as a whole before anything is
written: a world.json that doesn't load stops the import, a bad file elsewhere is skipped and
reported. Symlinks are skipped and files are size-capped; nothing is run or followed as a path.
Over the API a pack arrives as a zip (`read_zip`), unpacked into a temporary folder with the
same caps and no paths outside it.

Seed ids (the pack's "nimue") are kept on what they become (`seed_id`, and the world's seed id
as `extra["seed_pack"]`), so importing the same pack again finds them. An item already imported
is left as it is (edits stay) unless `replace=True`, which overwrites it from the pack and keeps
its id. Ids inside the pack (casts, lore access, scenario state, relationships) are mapped to
the project's ids; ones that point nowhere are reported.

    .venv/bin/python -m campaign.seedpack PACK [--project local] [--root data/campaign] [--dry-run] [--replace]
"""
from __future__ import annotations

import base64
import io
import json
import tempfile
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

from pydantic import ValidationError

from campaign import calendar, layers
from campaign.convert import event_from_seed, lore_from_seed, players_from, template_from_seed, text
from campaign.models import (LORE_VISIBILITY, TIMELINE_MAX, OpeningLine, PlayerCharacter, Scenario, Template,
                             TimelineEvent, World,
                             clean_id)
from campaign.ports import Refused, Tenant
from campaign.start import initial_state

MAX_JSON = 2 * 1024 * 1024
MAX_TEXT = 256 * 1024
MAX_IMAGE = 8 * 1024 * 1024
MAX_FILES = 500
MAX_ZIP = 64 * 1024 * 1024               # all files unpacked
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class PackError(Refused):
    """The pack can't be imported at all."""


@dataclass
class Pack:
    world: World
    players: Dict[str, PlayerCharacter] = field(default_factory=dict)   # seed id -> player character
    templates: Dict[str, Template] = field(default_factory=dict)        # seed id -> template
    scenarios: Dict[str, Scenario] = field(default_factory=dict)
    scenario_refs: Dict[str, dict] = field(default_factory=dict)        # seed id -> raw ids to map
    world_cast: Optional[List[str]] = None                              # seed ids, None = every template
    warnings: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------
def _files(folder: Path, pattern: str) -> List[Path]:
    if not folder.is_dir() or folder.is_symlink():
        return []
    return [p for p in sorted(folder.glob(pattern)) if p.is_file() and not p.is_symlink()][:MAX_FILES]


def _read_json(p: Path) -> Any:
    if p.stat().st_size > MAX_JSON:
        raise ValueError(f"larger than {MAX_JSON // 1024} KB")
    return json.loads(p.read_text(encoding="utf-8"))


def _portrait(pack_dir: Path, seed_id: str) -> Optional[str]:
    p = pack_dir / "assets" / "portraits" / f"{seed_id}.png"
    if not p.is_file() or p.is_symlink() or p.stat().st_size > MAX_IMAGE:
        return None
    raw = p.read_bytes()
    return base64.b64encode(raw).decode() if raw.startswith(PNG_MAGIC) else None


def _ids(v: Any) -> List[str]:
    return [clean_id(x) for x in v if clean_id(x)] if isinstance(v, list) else []


def _rules(v: Any) -> str:
    return "\n".join(f"- {r}" for r in v) if isinstance(v, list) else text(v).strip()


def _timeline(pack: Pack, items: Any, where: str) -> List[TimelineEvent]:
    """The events that load; the others are reported. One id each, since a playthrough's marks go by it."""
    out: Dict[str, TimelineEvent] = {}
    for i, d in enumerate(items if isinstance(items, list) else [], 1):
        try:
            e = event_from_seed(d)
        except (ValueError, ValidationError) as exc:
            pack.skipped.append(f"{where}: event {i}: {str(exc).splitlines()[0]}")
            continue
        if e.id in out or len(out) == TIMELINE_MAX:
            pack.skipped.append(f"{where}: event {i}: " + (f"the id {e.id} is used twice" if e.id in out
                                                           else f"more than {TIMELINE_MAX} events"))
            continue
        out[e.id] = e
    return list(out.values())


def read_pack(pack_dir: Path) -> Pack:
    """Parse and check a pack. Writes nothing."""
    pack_dir = Path(pack_dir)
    wfile = pack_dir / "world.json"
    if not wfile.is_file() or wfile.is_symlink():
        raise PackError("no world.json in the pack")
    try:
        wd = _read_json(wfile)
    except (ValueError, OSError) as exc:
        raise PackError(f"world.json: {exc}") from exc
    if not isinstance(wd, dict):
        raise PackError("world.json must be an object")
    seed = clean_id(wd.get("id") or pack_dir.name)
    if not seed:
        raise PackError("world.json needs an id")
    guidance = text(wd.get("narrator_guidance")).strip()
    nfile = pack_dir / "narrator.md"
    if nfile.is_file() and not nfile.is_symlink() and nfile.stat().st_size <= MAX_TEXT:
        guidance = "\n\n".join(t for t in (guidance, nfile.read_text(encoding="utf-8").strip()) if t)
    known = {"schema_version", "id", "name", "description", "rules", "narrator_guidance", "relationship_mode",
             "writing_style", "writing_style_off", "cast", "lore", "starts", "ends", "timeline"}
    try:
        days = {k: calendar.iso(wd.get(k)) for k in ("starts", "ends")}
    except ValueError as exc:
        raise PackError(f"world.json: {exc}") from exc
    world = World(**days, seed_id=seed, name=text(wd.get("name")).strip()[:120] or seed,
                  description=text(wd.get("description")).strip(),
                  rules=_rules(wd.get("rules")),
                  writing_style=text(wd.get("writing_style")),
                  narrator_guidance=guidance, relationship_mode=wd.get("relationship_mode") or "qualitative",
                  extra={k: v for k, v in wd.items() if k not in known})
    pack = Pack(world=layers.unread(world))
    if isinstance(wd.get("cast"), list):
        pack.world_cast = _ids(wd["cast"])

    def each(sub: str):
        for p in _files(pack_dir / sub, "*.json"):
            try:
                yield p, _read_json(p)
            except (ValueError, OSError) as exc:
                pack.skipped.append(f"{sub}/{p.name}: {exc}")

    lore = []
    sources = [("world.json", wd.get("lore"))] if isinstance(wd.get("lore"), list) else []
    sources += [(f"lore/{p.name}", d) for p, d in each("lore")]
    for name, d in sources:
        items = d.get("entries") if isinstance(d, dict) and isinstance(d.get("entries"), list) else d
        items = items if isinstance(items, list) else [items]
        for i, item in enumerate(items):
            stem = Path(name).stem + (f"_{i + 1}" if len(items) > 1 else "")
            try:
                entry = lore_from_seed(item, stem)
            except (ValueError, ValidationError) as exc:
                pack.skipped.append(f"{name}: {exc}")
                continue
            raw = str(item.get("visibility") or "public").strip().lower()
            if raw not in LORE_VISIBILITY:
                pack.warnings.append(f"lore {entry.id}: visibility {raw!r} is unknown; it is narrator-only "
                                     f"until you change it")
            lore.append(entry)
    world.timeline = _timeline(pack, wd.get("timeline"), "world.json")
    try:
        layers.dates(world)
    except Refused as exc:
        raise PackError(f"world.json: {exc}") from exc
    ids = [e.id for e in lore]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        pack.warnings.append(f"lore id {dup} is used more than once; later ones get new ids")
    world.lore = lore

    for p, d in each("personas"):
        try:
            found = players_from(d)
        except ValueError as exc:
            pack.skipped.append(f"personas/{p.name}: {exc}")
            continue
        for i, player in enumerate(found):
            sid = clean_id((d.get("id") if isinstance(d, dict) and len(found) == 1 else "")
                           or (p.stem if len(found) == 1 else f"{p.stem}_{i + 1}"))
            player.seed_id = sid
            player.extra = {**player.extra, "seed_pack": seed}
            player.extra.pop("id", None)
            player.image = player.image or _portrait(pack_dir, sid)
            pack.players[sid] = player

    for p, d in each("characters"):
        if not isinstance(d, dict):
            pack.skipped.append(f"characters/{p.name}: not an object")
            continue
        sid = clean_id(d.get("id") or p.stem)
        try:
            t = template_from_seed(d, sid)
        except (ValueError, ValidationError) as exc:
            pack.skipped.append(f"characters/{p.name}: {exc}")
            continue
        t.extra = {**t.extra, "seed_pack": seed}
        t.image = t.image or _portrait(pack_dir, sid)
        if sid in pack.templates or sid in pack.players:
            pack.warnings.append(f"id {sid} is used by more than one file; characters/{p.name} skipped")
            continue
        pack.templates[sid] = t

    for p, d in each("scenarios"):
        if not isinstance(d, dict):
            pack.skipped.append(f"scenarios/{p.name}: not an object")
            continue
        sid = clean_id(d.get("id") or p.stem)
        opening = d.get("opening")
        if isinstance(opening, str):
            opening = [{"kind": "narrator", "text": opening}] if opening.strip() else []
        try:
            sc = Scenario(seed_id=sid, name=text(d.get("name") or d.get("title")).strip()[:120] or sid,
                          description=text(d.get("premise") or d.get("description")).strip(),
                          premise=text(d.get("premise")).strip(),
                          start_date=text(d.get("start_date") or d.get("date")).strip()[:80],
                          start_location=text(d.get("start_location") or d.get("location")).strip()[:120],
                          people=d.get("people") if isinstance(d.get("people"), list) else [],
                          scene_beats=d.get("scene_beats") if isinstance(d.get("scene_beats"), list) else [],
                          opening=[OpeningLine(**o) for o in opening or [] if isinstance(o, dict)],
                          starts_on=d.get("starts_on") or "", rules=_rules(d.get("rules")),
                          narrator_guidance=text(d.get("narrator_guidance")).strip(),
                          writing_style=text(d.get("writing_style")), content_rating=text(d.get("content_rating")),
                          leaves_out=_ids(d.get("leaves_out")))
            sc.timeline = _timeline(pack, d.get("timeline"), f"scenarios/{p.name}")
        except (ValueError, ValidationError) as exc:
            pack.skipped.append(f"scenarios/{p.name}: {exc}")
            continue
        state = d.get("initial_state") if isinstance(d.get("initial_state"), dict) else {}
        pack.scenarios[sid] = layers.unread(sc)
        pack.scenario_refs[sid] = {"world_id": clean_id(d.get("world_id") or state.get("world_id") or seed),
                                   "cast": d.get("cast") or d.get("initial_cast") or [],
                                   "members": d.get("members") or [],
                                   "player_id": clean_id(d.get("player_id") or state.get("player_id")),
                                   "initial_state": state}
    _check(pack)
    return pack


def _check(pack: Pack) -> None:
    """References that point nowhere, reported before anything is written."""
    w = pack.warnings
    people = set(pack.templates) | set(pack.players)
    for sid in pack.world_cast or []:
        if sid not in pack.templates:
            w.append(f"world cast: {sid} has no character file")
    for e in pack.world.lore:
        for a in e.access:
            if a not in people:
                w.append(f"lore {e.id}: access names {a}, who isn't in the pack")
    for e in [*pack.world.timeline, *(e for sc in pack.scenarios.values() for e in sc.timeline)]:
        for a in e.access:
            if a not in people:
                w.append(f"event {e.id}: access names {a}, who isn't in the pack")
    lore_ids = {e.id for e in pack.world.lore}
    written = {s.id for p in pack.players.values() for s in p.secrets if s.text}
    for sid, player in pack.players.items():
        for s in player.secrets:
            if not s.text and s.id not in lore_ids:
                w.append(f"persona {sid}: secret {s.id} has no text yet")
    for sid, t in pack.templates.items():
        for s in t.secret_ids:
            if s not in lore_ids and s not in written:
                w.append(f"character {sid}: secret {s} has no lore entry or text yet")
        for r in t.relationships:
            if r.character_id not in people:
                w.append(f"character {sid}: relationship with {r.character_id}, who isn't in the pack")
    for sid, refs in pack.scenario_refs.items():
        if refs["world_id"] != pack.world.seed_id:
            w.append(f"scenario {sid}: world_id {refs['world_id']} isn't this world ({pack.world.seed_id}); "
                     f"it is imported into this one")
        for c in dict.fromkeys(_ids(refs["cast"]) + _ids(refs["members"]) + _ids(refs["initial_state"].get("active_npc_ids"))):
            if c not in pack.templates:
                w.append(f"scenario {sid}: cast member {c} has no character file")
        if refs["player_id"] and refs["player_id"] not in pack.players:
            w.append(f"scenario {sid}: player {refs['player_id']} has no persona file")


def read_zip(data: bytes) -> tuple[Pack, tempfile.TemporaryDirectory]:
    """A pack sent as a zip. world.json may sit at the top or in one folder. Paths that would
    leave the folder, links and oversized archives are refused. The caller keeps the returned
    folder alive while the pack is used (portraits are read from it)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise PackError("not a zip file")
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > MAX_FILES * 5:
        raise PackError("too many files in the zip")
    if sum(i.file_size for i in infos) > MAX_ZIP:
        raise PackError(f"the zip unpacks to more than {MAX_ZIP // (1024 * 1024)} MB")
    tmp = tempfile.TemporaryDirectory(prefix="seedpack-")
    root = Path(tmp.name)
    for i in infos:
        parts = PurePosixPath(i.filename.replace("\\", "/")).parts
        if not parts or i.filename.startswith("/") or ".." in parts or ":" in parts[0]:
            tmp.cleanup()
            raise PackError(f"unsafe path in the zip: {i.filename}")
        if (i.external_attr >> 16) & 0o170000 == 0o120000:     # a symlink
            continue
        dest = root.joinpath(*parts)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(i) as src:
            dest.write_bytes(src.read(MAX_ZIP + 1)[:MAX_ZIP])
    top = root
    if not (root / "world.json").exists():
        dirs = [p for p in root.iterdir() if p.is_dir()]
        if len(dirs) == 1 and (dirs[0] / "world.json").exists():
            top = dirs[0]
    try:
        return read_pack(top), tmp
    except Exception:
        tmp.cleanup()
        raise


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------
def import_pack(pack: Pack, tenant: Tenant, *, replace: bool = False, dry_run: bool = False) -> Dict[str, Any]:
    """Write a parsed pack into a project's catalog. Returns what happened."""
    cat = tenant.catalog
    seed = pack.world.seed_id
    report: Dict[str, Any] = {"world": pack.world.name, "created": [], "updated": [], "kept": [],
                              "warnings": list(pack.warnings), "skipped": list(pack.skipped)}

    def place(kind: str, sid: str, new, old, coll):
        """Use `old`'s id; write unless it exists and is kept. Returns the stored model."""
        label = f"{kind} {sid}"
        new.project_id = tenant.project_id
        if old is not None and not replace:
            report["kept"].append(label)
            return old
        if old is not None:
            new.id, new.created_at = old.id, old.created_at
            if getattr(new, "image", "x") is None and getattr(old, "image", None):
                new.image = old.image
            if kind == "world":                    # a pack can't say these: set here, so they stay
                new.kind, new.builds_on = old.kind, old.builds_on
            report["updated"].append(label)
        else:
            report["created"].append(label)
        if not dry_run:
            coll.save(new)
        return new

    def mine(m) -> bool:
        return (m.extra or {}).get("seed_pack") == seed and bool(m.seed_id)

    old_players = {m.seed_id: m for m in cat.players.list() if mine(m)}
    old_templates = {m.seed_id: m for m in cat.templates.list() if mine(m)}
    old_world = next((w for w in cat.worlds.list() if w.seed_id == seed), None)

    template_ids = {sid: (old_templates.get(sid) or t).id for sid, t in pack.templates.items()}
    for p in pack.players.values():                        # who they were made from, by the pack's own id
        p.template_id = template_ids.get(clean_id(p.template_id), "")
    player_ids = {sid: place("persona", sid, p, old_players.get(sid), cat.players).id
                  for sid, p in pack.players.items()}
    for sid, t in pack.templates.items():
        place("character", sid, t, old_templates.get(sid), cat.templates)

    def m(ids: List[str]) -> List[str]:
        return [template_ids.get(i) or player_ids.get(i) for i in ids if template_ids.get(i) or player_ids.get(i)]

    world = pack.world
    for e in [*world.lore, *world.timeline]:
        e.access = m(e.access)
    world.cast = m(pack.world_cast) if pack.world_cast is not None else list(template_ids.values())
    seen: set = set()
    for e in world.lore:
        if e.id in seen:
            e.id = uuid.uuid4().hex[:12]
        seen.add(e.id)
    world = place("world", seed, world, old_world, cat.worlds)

    old_scenarios = {s.seed_id: s for s in cat.scenarios.list() if s.world_id == world.id and s.seed_id}
    secret_ids = ({e.id for e in world.lore} | {s.id for p in pack.players.values() for s in p.secrets}
                  | {x for t in pack.templates.values() for x in t.secret_ids})
    for sid, sc in pack.scenarios.items():
        refs = pack.scenario_refs[sid]
        state = dict(refs["initial_state"])
        for k in ("world_id", "scenario_id", "player_id", "campaign_id", "state_revision", "schema_version",
                  "updated_at"):
            state.pop(k, None)
        for k in ("discovered_secret_ids", "undiscovered_secret_ids"):
            for x in _ids(state.get(k)):
                if x not in secret_ids:
                    report["warnings"].append(f"scenario {sid}: {k} names {x}, which has no lore entry or secret")
        if isinstance(state.get("active_npc_ids"), list):
            state["active_npc_ids"] = m(_ids(state["active_npc_ids"]))
        if isinstance(state.get("relationships"), dict):
            state["relationships"] = {template_ids[clean_id(k)]: v for k, v in state["relationships"].items()
                                      if clean_id(k) in template_ids}
        for e in sc.timeline:
            e.access = m(e.access)
        sc.leaves_out = [template_ids.get(x, x) for x in sc.leaves_out]
        sc.world_id = world.id
        sc.cast = m(_ids(refs["cast"])) or state.get("active_npc_ids", [])
        sc.members = list(dict.fromkeys(m(_ids(refs["members"])) + sc.cast))   # the cast belongs to it (Whimsy #91)
        sc.player_id = player_ids.get(refs["player_id"], "")
        sc.initial_state = state
        try:
            initial_state(sc)
        except ValidationError as exc:
            report["warnings"].append(f"scenario {sid}: initial_state doesn't load ({exc.errors()[0]['msg']}); "
                                      f"a campaign can't start from it yet")
        place("scenario", sid, sc, old_scenarios.get(sid), cat.scenarios)
    report["world_id"] = world.id
    report["dry_run"] = dry_run
    return report


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    from campaign import db as dbm
    from campaign.files import open_tenant
    from campaign.pg import open_pg_tenant
    ap = argparse.ArgumentParser(prog="python -m campaign.seedpack", description="Import a seed pack folder.")
    ap.add_argument("pack", type=Path)
    ap.add_argument("--project", default="local")
    ap.add_argument("--root", type=Path, help="a file store instead of the database (tests)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--replace", action="store_true")
    a = ap.parse_args(argv)
    try:
        pack = read_pack(a.pack)
    except PackError as exc:
        print(f"Can't import: {exc}")
        return 1
    if a.root:
        tenant = open_tenant(a.root, a.project)
    elif dbm.url_from_env():
        engine = dbm.open_engine(dbm.url_from_env())
        dbm.migrate(engine)
        tenant = open_pg_tenant(dbm.Db(engine), a.project)
    else:
        print("DATABASE_URL is not set")
        return 1
    report = import_pack(pack, tenant, replace=a.replace, dry_run=a.dry_run)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
