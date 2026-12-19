"""Scenario -> engine contracts.

The engine is deliberately ignorant of this app: it takes a `WorldCatalog` and a
`Dossier` and does not care where they came from. This module is the one place
that knows both sides, so the coupling lives here and nowhere else.

Everything below is a pure function of a scenario — no LLM, no I/O — so the SPA
can call it on every request without cost. Filling in a world that has no
locations, items or creatures is `worldgen.py`'s job, not this one's.
"""

from typing import Any, Optional

from .cards import substitute, substitute_all
from .models import (
    CatalogNPC,
    Dossier,
    WorldCatalog,
)

NPC_PREFIX = "npc."


class ScenarioIncomplete(ValueError):
    """The scenario cannot produce what the engine needs, and says exactly why."""


def npc_id_for(character: Any) -> str:
    return f"{NPC_PREFIX}{character.id}"


def character_id_from(npc_id: str) -> str:
    return npc_id[len(NPC_PREFIX):] if npc_id.startswith(NPC_PREFIX) else npc_id


def _home_location_id(scenario: Any) -> str:
    """Every catalog needs at least one place, or nothing can be located.

    A scenario written before world entities existed still has `world.location`
    as free text, so it becomes the one place the story starts in.
    """
    world = scenario.world
    if world.locations:
        return world.locations[0].id
    return "loc.home"


def catalog_from_scenario(scenario: Any) -> WorldCatalog:
    """Build the engine's catalog from a scenario.

    Locations, items, creatures and factions come from the world as authored.
    NPCs are derived from the scenario's own non-player characters, so an arc
    can only ever send the player to people who exist in the story.
    """
    world = scenario.world
    locations = list(world.locations)

    if not locations:
        from .models import CatalogLocation
        locations = [CatalogLocation(
            id="loc.home",
            name=world.location or world.name or "Here",
            tags=["home"],
        )]

    home = locations[0].id
    known_locations = {l.id for l in locations}
    known_factions = {f.id for f in world.factions}

    npcs: list[CatalogNPC] = []
    for character in scenario.characters:
        if character.is_player:
            continue
        npcs.append(CatalogNPC(
            id=npc_id_for(character),
            name=character.name,
            # An unset or stale location would put someone nowhere, and scoping
            # would then never reach them.
            location=character.location if character.location in known_locations else home,
            faction=character.faction if character.faction in known_factions else "",
            role=character.role or "",
        ))

    return WorldCatalog(
        catalog_id=f"scenario.{scenario.id}",
        locations=locations,
        npcs=npcs,
        items=list(world.items),
        creatures=list(world.creatures),
        factions=list(world.factions),
    )


def missing_dossier_fields(character: Any) -> list[str]:
    """What still has to be authored before this character can give quests.

    The UI needs this as a list rather than an exception: "Mira needs a `need`"
    is a form to fill in, not an error to show.
    """
    missing: list[str] = []
    if not (character.want or "").strip():
        missing.append("want")
    if not (character.need or "").strip():
        missing.append("need")
    if ((character.want or "").strip().lower()
            == (character.need or "").strip().lower()
            and (character.want or "").strip()):
        missing.append("need (must differ from want — the gap drives the arc)")
    return missing


def dossier_from_character(character: Any, scenario: Any,
                           user: str = "the player") -> Dossier:
    """The questgiver's characterization, as the engine wants it.

    Author-supplied text is resolved through the card convention on the way in,
    so `{{user}}` and `{{char}}` never reach the model literally — whether they
    were typed here or arrived with an imported character card.
    """
    missing = missing_dossier_fields(character)
    if missing:
        raise ScenarioIncomplete(
            f"{character.name} cannot give quests yet — missing: {', '.join(missing)}"
        )

    catalog = catalog_from_scenario(scenario)
    npc = next((n for n in catalog.npcs if n.id == npc_id_for(character)), None)

    def resolved(text: str) -> str:
        return substitute(text, user, character.name)

    return Dossier(
        npc_id=npc_id_for(character),
        character_id=character.id,
        name=character.name,
        want=resolved(character.want),
        need=resolved(character.need),
        wound=resolved(character.wound or ""),
        # `speaking_style` is what the app already asks authors for; personality
        # is the fallback so an older character is not voiceless.
        voice=resolved((character.speaking_style or character.personality or "").strip()),
        faction=npc.faction if npc else "",
        constraints=substitute_all(character.constraints or [], user, character.name),
    )


def player_name(session: Any) -> str:
    """What to call the person doing the quests.

    The persona is the app's own answer to "who is {{user}}"; the scenario's
    player character is the fallback, and a generic label the last resort. The
    planner writes the name into the skeleton, so a real one reads far better
    than "the player".
    """
    persona = getattr(session, "persona", None)
    if persona and (persona.name or "").strip() and persona.name.strip() != "You":
        return persona.name.strip()
    scenario = getattr(session, "scenario", None)
    player = next((c for c in (scenario.characters if scenario else []) if c.is_player), None)
    if player and (player.name or "").strip() and player.name.strip() != "You":
        return player.name.strip()
    return "the player"


def quest_givers(scenario: Any) -> list[Any]:
    return [c for c in (scenario.characters if scenario else [])
            if c.is_quest_giver and not c.is_player]


def find_quest_giver(scenario: Any, character_id: str) -> Optional[Any]:
    return next((c for c in quest_givers(scenario) if c.id == character_id), None)


def world_is_expressive(catalog: WorldCatalog) -> list[str]:
    """Whether an arc built on this catalog can express all eight beats.

    Reported rather than raised: an under-furnished world still runs, it just
    falls back to template quests wherever the grammar has nothing to offer.
    """
    gaps: list[str] = []
    if len(catalog.locations) < 2:
        gaps.append("only one location — beats 3 and 7 have nowhere to cross to")
    if not catalog.creatures:
        gaps.append("no creatures — beats 5 and 6 cannot use `kill`")
    if not [i for i in catalog.items if "quest" in i.tags]:
        gaps.append("no quest-tagged items — `fetch` has no targets")
    if len(catalog.npcs) < 2:
        gaps.append("fewer than two NPCs — `talk` and `escort` have almost no targets")
    return gaps
