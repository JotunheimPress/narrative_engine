"""Adventure packs as things of their own (ADVENTURE_PACKS_PLAN.md): the packs a project made (scenarios with a
`pack`) and the ones it imported (items tagged `extra["adventure_pack"]` by `adventure.import_pack`), listed for a
frontend, and an import deleted as one.

An import made before the tags (D-5) has only its world tagged, with no `import_id`: it is listed as
`w-<world id>`, and holds the world and what was made with it (within `SAME_IMPORT` of it): its scenarios and the
templates and player characters they name. What the user added to that world later is theirs, not the pack's.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from campaign.adventure import KEY
from campaign.ports import NotFound, Tenant

LEGACY = "w-"
SAME_IMPORT = 120          # seconds: an import saves its items one after another, so they were made together


def _when(stamp: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None


def _with(world) -> Any:
    """Whether an item was made by the same old import as `world`."""
    at = _when(world.created_at)
    return lambda item: (at is not None and (t := _when(item.created_at)) is not None
                         and abs((t - at).total_seconds()) <= SAME_IMPORT)


def tag(item: Any) -> Dict[str, Any]:
    v = (getattr(item, "extra", None) or {}).get(KEY)
    return v if isinstance(v, dict) else {}


def import_of(item: Any) -> str:
    """The import an item came in with, or '' (an item tagged before D-3 has none)."""
    return str(tag(item).get("import_id") or "")


def made(tenant: Tenant) -> List[dict]:
    cat = tenant.catalog
    worlds = {w.id: w for w in cat.worlds.list()}
    rows = []
    for sc in cat.scenarios.list():
        if sc.pack is None:
            continue
        pc = cat.players.get(sc.player_id) if sc.pack.persona and sc.player_id else None
        w = worlds.get(sc.world_id)
        rows.append({"scenario_id": sc.id, "scenario": sc.name, "world_id": sc.world_id, "world": w.name if w else "",
                     "persona_name": pc.name if pc else "", "pack": sc.pack.model_dump()})
    return sorted(rows, key=lambda r: (r["pack"]["name"].lower(), r["scenario_id"]))


def imported(tenant: Tenant) -> List[dict]:
    """One row per import, anchored on its world: an import whose world was deleted by hand isn't listed."""
    cat = tenant.catalog
    scenarios, players, templates = cat.scenarios.list(), cat.players.list(), cat.templates.list()
    rows = []
    for w in cat.worlds.list():
        t = tag(w)
        if not t:
            continue
        iid = import_of(w)
        if iid:
            sc = next((s for s in scenarios if import_of(s) == iid), None)
            pc = next((p for p in players if import_of(p) == iid), None)
            characters = sum(1 for x in templates if import_of(x) == iid)
            player_id = pc.id if pc else ""
        else:
            sc = next((s for s in sorted(scenarios, key=lambda s: s.created_at) if s.world_id == w.id), None)
            player_id = sc.player_id if sc and sc.player_id and cat.players.get(sc.player_id) else ""
            characters = len(w.cast)
        rows.append({"import_id": iid or LEGACY + w.id, "pack_id": str(t.get("pack_id") or ""),
                     "name": str(t.get("name") or w.name), "about": str(t.get("about") or ""),
                     "imported_at": str(t.get("imported_at") or w.created_at), "world_id": w.id, "world": w.name,
                     "scenario_id": sc.id if sc else "", "scenario": sc.name if sc else "", "player_id": player_id,
                     "counts": {"characters": characters, "persona": int(bool(player_id))}})
    return sorted(rows, key=lambda r: r["imported_at"], reverse=True)


def listing(tenant: Tenant) -> dict:
    return {"made": made(tenant), "imported": imported(tenant)}


# --- deleting an import (S-3) ------------------------------------------------------------------------------------
def _named(items) -> List[dict]:
    return [{"id": i.id, "name": i.name} for i in items]


def delete_import(tenant: Tenant, import_id: str, dry_run: bool = False) -> dict:
    """What an import brought in, and the campaigns started from it, deleted (D-4, D-6), except what something
    outside it still uses: that is kept, with the reason. A dry run only says. A failure partway is reported and
    the rest goes on; calling again finishes, since what is left still carries the tag."""
    from campaign import service

    cat = tenant.catalog
    worlds, scenarios = cat.worlds.list(), cat.scenarios.list()
    players, templates = cat.players.list(), cat.templates.list()
    campaigns = tenant.campaigns.list_campaigns()
    chats = tenant.chats.list() if tenant.chats is not None else []
    if import_id.startswith(LEGACY):
        wid = import_id[len(LEGACY):]
        world = next((w for w in worlds if w.id == wid and tag(w) and not import_of(w)), None)
        if world is None:
            raise NotFound("that import no longer exists")
        same = _with(world)
        d_world = {wid}
        d_scen = {s.id for s in scenarios if s.world_id == wid and same(s)}
        named = [s for s in scenarios if s.id in d_scen]
        d_player = {s.player_id for s in named if s.player_id} & {p.id for p in players if same(p)}
        d_tmpl = ((set(world.cast) | {c for s in named for c in (*s.cast, *s.members)})
                  & {t.id for t in templates if same(t)})
    else:
        d_world = {w.id for w in worlds if import_of(w) == import_id}
        d_scen = {s.id for s in scenarios if import_of(s) == import_id}
        d_player = {p.id for p in players if import_of(p) == import_id}
        d_tmpl = {t.id for t in templates if import_of(t) == import_id}
        if not (d_world or d_scen or d_player or d_tmpl):
            raise NotFound("that import no longer exists")
    pack_worlds, pack_scen = set(d_world), set(d_scen)
    d_camp = {c.id for c in campaigns if c.scenario_id in d_scen or (not c.scenario_id and c.world_id in d_world)}

    keep: List[dict] = []
    with_chats_t = {c.template_id for c in chats if c.template_id}
    with_chats_p = {c.player_id for c in chats if c.player_id}
    with_chats_s = {c.scenario_id for c in chats if c.scenario_id}
    members: Dict[str, set] = {}                    # campaign id -> the templates in its cast

    def cast_of(c) -> set:
        if c.id not in members:
            try:
                st = tenant.campaigns.load_state(c.id)
            except Exception:  # noqa: BLE001 - an unreadable campaign names no one
                st = None
            members[c.id] = {m.template_id for m in (st.cast.values() if st else ()) if m.template_id}
        return members[c.id]

    def where(s, own: str) -> str:
        return f"in {s.name}, which is kept" if s.id in pack_scen else f"in your {own} {s.name}"

    def kept(kind: str, item, reason: str, pool: set) -> None:
        pool.discard(item.id)
        keep.append({"kind": kind, "id": item.id, "name": item.name, "reason": reason})

    changed = True
    while changed:                                  # what is kept is outside too: repeat until nothing moves
        changed = False
        out_worlds = [w for w in worlds if w.id not in d_world]
        out_scen = [s for s in scenarios if s.id not in d_scen]
        out_camp = [c for c in campaigns if c.id not in d_camp]
        for s in [s for s in scenarios if s.id in d_scen and s.id in with_chats_s]:
            kept("scenario", s, "has chats", d_scen)
            changed = True
        for t in [t for t in templates if t.id in d_tmpl]:
            w = next((w for w in out_worlds if t.id in w.cast), None)
            s = next((s for s in out_scen if t.id in s.cast or t.id in s.members), None)
            c = next((c for c in out_camp if t.id in cast_of(c)), None)
            reason = ("has chats" if t.id in with_chats_t else
                      f"in your campaign {c.name}" if c else
                      where(s, "scenario") if s else
                      (f"in {w.name}, which is kept" if w.id in pack_worlds else "in another world's cast")
                      if w else "")
            if reason:
                kept("character", t, reason, d_tmpl)
                changed = True
        for p in [p for p in players if p.id in d_player]:
            s = next((s for s in out_scen if s.player_id == p.id), None)
            c = next((c for c in out_camp if c.player_id == p.id), None)
            reason = ("has chats" if p.id in with_chats_p else f"in your campaign {c.name}" if c else
                      where(s, "scenario") if s else "")
            if reason:
                kept("persona", p, reason, d_player)
                changed = True
        for w in [w for w in worlds if w.id in d_world]:
            s = next((s for s in out_scen if s.world_id == w.id), None)
            c = next((c for c in out_camp if c.world_id == w.id), None)
            reason = (f"in your campaign {c.name}" if c else
                      (f"has {s.name}, which is kept" if s.id in pack_scen else f"in your scenario {s.name}")
                      if s else "")
            if reason:
                kept("world", w, reason, d_world)
                changed = True

    gone = {"campaigns": _named(c for c in campaigns if c.id in d_camp),
            "world": next(iter(_named(w for w in worlds if w.id in d_world)), None),
            "scenarios": _named(s for s in scenarios if s.id in d_scen),
            "characters": _named(t for t in templates if t.id in d_tmpl),
            "personas": _named(p for p in players if p.id in d_player)}
    failed: List[dict] = []
    if not dry_run:
        steps = ([("campaign", i, tenant.campaigns.delete) for i in sorted(d_camp)]
                 + [("scenario", i, cat.scenarios.delete) for i in sorted(d_scen)]
                 + [("persona", i, lambda i: service.delete_player(tenant, i)) for i in sorted(d_player)]
                 + [("character", i, lambda i: service.delete_template(tenant, i)) for i in sorted(d_tmpl)]
                 + [("world", i, lambda i: service.delete_world(tenant, i)) for i in sorted(d_world)])
        for kind, item_id, fn in steps:
            try:
                fn(item_id)
            except Exception as exc:  # noqa: BLE001 - reported, and the next call finishes
                failed.append({"kind": kind, "id": item_id, "error": str(exc) or type(exc).__name__})
        # What is kept becomes an ordinary item of the project's: no longer part of the pack (D-11). Only once the
        # rest is gone: after a failure the tags are what lets the next call find it.
        colls = {"character": cat.templates, "persona": cat.players, "world": cat.worlds, "scenario": cat.scenarios}
        for k in ([] if failed else keep):
            item = colls[k["kind"]].get(k["id"])
            if item is not None and KEY in item.extra:
                try:
                    colls[k["kind"]].save(item.model_copy(update={
                        "extra": {key: v for key, v in item.extra.items() if key != KEY}}))
                except Exception as exc:  # noqa: BLE001 - still tagged: the next call finishes it
                    failed.append({"kind": k["kind"], "id": k["id"], "error": str(exc) or type(exc).__name__})
    return {"delete": gone, "keep": keep, "done": not dry_run and not failed, "failed": failed}
