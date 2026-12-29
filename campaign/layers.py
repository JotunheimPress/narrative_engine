"""Setting, world and story as one world (WORLD_ERAS_PLAN.md D-4 to D-7).

A world may be one era of a setting (`World.builds_on`): the setting holds what is true in every era, the world its
own time, and the story played in it (a `Scenario`) what is that story's alone. They are put together when a campaign
is loaded, and nothing put together is stored, so a change to a setting reaches every era at once.
"""
from __future__ import annotations

import logging
from typing import Iterable, List, Optional, TypeVar

from campaign.models import LoreEntry, PlayerCharacter, Scenario, TimelineEvent, World
from campaign.ports import Refused, Tenant

log = logging.getLogger("campaign.layers")


def _joined(*texts: str) -> str:
    return "\n\n".join(t for t in ((x or "").strip() for x in texts) if t)


E = TypeVar("E", LoreEntry, TimelineEvent)
T = TypeVar("T", World, Scenario)


def _key(e: E) -> str:
    return " ".join(e.name.lower().split())


def without(far: List[E], near: List[E]) -> List[E]:
    """`far` less what `near` has its own version of, by id or by name. One switched off in `near` hides it too."""
    ids, names = {e.id for e in near}, {_key(e) for e in near} - {""}
    return [e for e in far if e.id not in ids and _key(e) not in names]


def style(*items) -> str:
    """The writing style to use: the first that has one and isn't off, the nearest first. Never two together, since
    two manners of writing contradict each other."""
    return next((i.writing_style for i in items if i is not None and i.writing_style and not i.writing_style_off), "")


def unread(item: T) -> T:
    """A world or story out of a file, with its writing style off: that text becomes a rule to the writers, so
    someone here has to read it first. Whatever the file says about it being on doesn't count."""
    item.writing_style_off = bool(item.writing_style)
    return item


def compose(world: World, setting: Optional[World] = None, scenario: Optional[Scenario] = None) -> World:
    """The world a campaign's turns read: the setting's, the era's and the story's, the nearer one winning. The
    story's own lore stays with the scenario. A world with none of this comes back as it is."""
    out: dict = {}
    if setting is not None:                                # its cast is not taken: people belong to an era
        lore = without(setting.lore, world.lore) + world.lore
        # Only here: a story whose entry has the name of its world's has always had both, and keeps them (D-12).
        out = {"rules": _joined(setting.rules, world.rules),
               "narrator_guidance": _joined(setting.narrator_guidance, world.narrator_guidance),
               "description": _joined(setting.description, world.description),
               "lore": without(lore, scenario.lore) if scenario is not None else lore}
    if scenario is not None:
        if scenario.rules.strip():
            out["rules"] = _joined(out.get("rules", world.rules), scenario.rules)
        if scenario.narrator_guidance.strip():
            out["narrator_guidance"] = _joined(out.get("narrator_guidance", world.narrator_guidance),
                                               scenario.narrator_guidance)
        if scenario.timeline:
            out["timeline"] = without(world.timeline, scenario.timeline) + scenario.timeline
        if gone := set(scenario.leaves_out):
            out["cast"] = [c for c in world.cast if c not in gone]
            out["lore"] = [e for e in out.get("lore", world.lore) if e.id not in gone]
            out["timeline"] = [e for e in out.get("timeline", world.timeline) if e.id not in gone]
    used = style(scenario, world, setting)
    if used != style(world):
        out.update(writing_style=used, writing_style_off=False)
    return world.model_copy(update=out) if out else world


def setting_of(tenant: Tenant, world: World) -> Optional[World]:
    """The setting a world builds on, or None. One that is gone is logged: its campaigns go on without it."""
    if not world.builds_on:
        return None
    found = tenant.catalog.worlds.get(world.builds_on)
    if found is None or found.kind != "setting":
        log.warning("world %s builds on %s, which isn't a setting here: left out", world.id, world.builds_on)
        return None
    return found


def composed(tenant: Tenant, world: World, scenario: Optional[Scenario] = None) -> World:
    return compose(world, setting_of(tenant, world), scenario)


def without_played(world: World, players: Iterable[PlayerCharacter]) -> World:
    """The world without the templates these player characters were made from (PLAY_AS_CAST_PLAN.md): whoever is
    played isn't in the cast as well."""
    gone = {pc.template_id for pc in players} - {""}
    if not gone & set(world.cast):
        return world
    return world.model_copy(update={"cast": [c for c in world.cast if c not in gone]})


def whole(tenant: Tenant, world: World, scenario: Optional[Scenario] = None) -> World:
    """A world as it goes into a file on its own: its setting combined into it, and no longer named (S-7). With the
    `scenario` that goes along, without the entries that story replaces: the copy has no setting, and only a world
    with one lets a story's entry stand in for another of its name (D-12)."""
    setting = setting_of(tenant, world)
    out = compose(world, setting)
    if setting is not None and scenario is not None:
        out = out.model_copy(update={"lore": without(out.lore, scenario.lore)})
    return out.model_copy(update={"builds_on": ""}) if out.builds_on else out


def dates(world: World) -> None:
    """Whether a world's days fit together, wherever it comes from."""
    if world.starts and world.ends and world.ends < world.starts:
        raise Refused("this world ends before it starts")
    if world.timeline and not world.starts:
        raise Refused("a world needs the day it starts before it can have a timeline")


def check(tenant: Tenant, world: World) -> None:
    """Whether a world may be saved like this. One level only (D-4)."""
    cat = tenant.catalog
    dates(world)
    if world.kind == "setting":
        if world.timeline:
            raise Refused("a setting holds in every era: its events belong to one of its worlds")
        if world.builds_on:
            raise Refused("a setting can't build on another one")
        if left := [s.name for s in cat.scenarios.list() if s.world_id == world.id]:
            raise Refused(f"a setting isn't played in, and this world has {len(left)} scenario(s) "
                          f"({', '.join(left[:5])})")
        return
    if left := eras(tenant, world.id):
        raise Refused(f"{len(left)} world(s) build on this setting: it can't become a world ({', '.join(left[:5])})")
    if world.builds_on:
        found = cat.worlds.get(world.builds_on)
        if found is None:
            raise Refused("the setting this world builds on isn't in this project")
        if found.kind != "setting":
            raise Refused(f"{found.name} is a world, not a setting: a world can only build on a setting")


def eras(tenant: Tenant, setting_id: str) -> List[str]:
    """The names of the worlds that build on a setting."""
    return [w.name for w in tenant.catalog.worlds.list() if w.builds_on == setting_id]
