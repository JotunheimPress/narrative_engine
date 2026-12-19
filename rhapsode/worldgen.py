"""Furnish a world so a scenario can support quests.

`adapters.catalog_from_scenario` builds a catalog from what a scenario already
holds. Scenarios written before the narrative engine existed hold characters and
prose and nothing else — no places, no creatures, nothing to fetch — and an arc
on such a catalog falls back to template quests at every beat.

This generates the missing furniture once, from the world's own description, so
it can be saved onto the scenario and edited by hand thereafter. It is authoring
help, not part of the runtime path: nothing here runs while a player is playing.

**The model never writes an ID.** It gives names, and slugs are derived here.
That removes an entire class of failure — malformed IDs, collisions, IDs that do
not match the entity they name — and with it the risk of a caller-supplied
string reaching the grammar builder.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from .llm import Generation, KoboldLLM, LLMError, extract_json
from .models import (
    CatalogCreature,
    CatalogFaction,
    CatalogItem,
    CatalogLocation,
)
from . import prompts

PROMPT_VERSION = "worldgen.v1"
MAX_REPAIRS = 2

LOCATION_TAGS = {"town", "wilderness", "safe", "dangerous", "interior", "road",
                 "crowded", "sacred", "ruin"}


@dataclass
class WorldEntities:
    locations: list[CatalogLocation] = field(default_factory=list)
    factions: list[CatalogFaction] = field(default_factory=list)
    creatures: list[CatalogCreature] = field(default_factory=list)
    items: list[CatalogItem] = field(default_factory=list)
    generations: list[Generation] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def slug(prefix: str, name: str, taken: set[str]) -> str:
    """`("loc", "The Grey Fen")` -> `loc.grey_fen`, uniquely."""
    words = [w for w in re.findall(r"[A-Za-z0-9]+", name.lower()) if w != "the"]
    base = "_".join(words) or "unnamed"
    candidate = f"{prefix}.{base}"
    n = 2
    while candidate in taken:
        candidate = f"{prefix}.{base}_{n}"
        n += 1
    taken.add(candidate)
    return candidate


def _validate(payload: Any) -> list[str]:
    """Structural check before any slugging happens."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["output must be a JSON object"]

    expected = {"locations": (4, 6), "factions": (2, 3),
                "creatures": (3, 4), "items": (4, 6)}
    for key, (low, high) in expected.items():
        group = payload.get(key)
        if not isinstance(group, list):
            errors.append(f'"{key}" must be an array')
            continue
        if not low <= len(group) <= high:
            errors.append(f'"{key}" must hold {low} to {high} entries, got {len(group)}')
        for i, entry in enumerate(group):
            if not isinstance(entry, dict) or not str(entry.get("name", "")).strip():
                errors.append(f"{key}[{i}] needs a name")

    if errors:
        return errors

    location_names = {str(l["name"]).strip().lower() for l in payload["locations"]}
    for i, creature in enumerate(payload["creatures"]):
        lives_at = str(creature.get("lives_at", "")).strip().lower()
        if lives_at not in location_names:
            errors.append(
                f'creatures[{i}].lives_at "{creature.get("lives_at")}" is not one of the '
                f"locations you wrote"
            )
    if not any(bool(i.get("quest_item")) for i in payload["items"]):
        errors.append("at least one item must have quest_item true, or nothing can be "
                      "fetched")
    return errors


def _build(payload: dict, start_location: str) -> WorldEntities:
    """Turn validated names into catalog entities with derived IDs."""
    taken: set[str] = set()
    warnings: list[str] = []

    locations: list[CatalogLocation] = []
    by_location_name: dict[str, str] = {}
    for entry in payload["locations"]:
        name = str(entry["name"]).strip()
        entity_id = slug("loc", name, taken)
        tags = [t for t in (entry.get("tags") or []) if t in LOCATION_TAGS]
        locations.append(CatalogLocation(id=entity_id, name=name, tags=tags))
        by_location_name[name.lower()] = entity_id

    # The place the story starts must come first — scoping treats a questgiver's
    # own location as home, and the catalog's first location is the fallback.
    if start_location:
        for i, loc in enumerate(locations):
            if start_location.strip().lower() in loc.name.lower():
                locations.insert(0, locations.pop(i))
                break
        else:
            warnings.append(
                f'the world starts at "{start_location}", which is not among the '
                f"generated locations"
            )

    factions: list[CatalogFaction] = []
    by_faction_name: dict[str, str] = {}
    for entry in payload["factions"]:
        name = str(entry["name"]).strip()
        entity_id = slug("fac", name, taken)
        factions.append(CatalogFaction(id=entity_id, name=name))
        by_faction_name[name.lower()] = entity_id
    for entry, faction in zip(payload["factions"], factions):
        faction.relations = {
            by_faction_name[str(other).strip().lower()]: "hostile"
            for other in (entry.get("hostile_to") or [])
            if str(other).strip().lower() in by_faction_name
            and by_faction_name[str(other).strip().lower()] != faction.id
        }

    creatures = [
        CatalogCreature(
            id=slug("cre", str(entry["name"]).strip(), taken),
            name=str(entry["name"]).strip(),
            location=by_location_name.get(str(entry.get("lives_at", "")).strip().lower(), ""),
            faction=by_faction_name.get(str(entry.get("faction", "")).strip().lower(), ""),
            tier=max(1, min(3, int(entry.get("tier", 1) or 1))),
        )
        for entry in payload["creatures"]
    ]

    items = [
        CatalogItem(
            id=slug("item", str(entry["name"]).strip(), taken),
            name=str(entry["name"]).strip(),
            tags=["quest"] if entry.get("quest_item") else ["reward"],
        )
        for entry in payload["items"]
    ]

    return WorldEntities(locations=locations, factions=factions,
                         creatures=creatures, items=items, warnings=warnings)


async def generate_world(
    llm: KoboldLLM,
    world: Any,
    character_names: Optional[list[str]] = None,
    *,
    seed: Optional[int] = None,
    temperature: float = 0.9,
) -> WorldEntities:
    """Invent locations, factions, creatures and items for `world`."""
    prompt = prompts.load(
        PROMPT_VERSION,
        world_name=world.name or "(unnamed)",
        genre=world.genre or "unspecified",
        tone=world.tone or "unspecified",
        time_period=world.time_period or "unspecified",
        start_location=world.location or "(unspecified)",
        description=world.description or "",
        lore=world.lore or "",
        characters="\n".join(f"  - {n}" for n in (character_names or []))
                   or "  (nobody yet)",
    )

    generations: list[Generation] = []
    errors: list[str] = []

    for attempt in range(MAX_REPAIRS + 1):
        this_prompt = prompt if attempt == 0 else (
            prompt + "\n\n" + prompts.load(
                "repair.v1", errors="\n".join(f"- {e}" for e in errors))
        )
        gen = await llm.complete(
            this_prompt, max_length=1400, temperature=temperature,
            seed=None if seed is None else seed + attempt,
            stage="worldgen" if attempt == 0 else "repair",
            prompt_version=PROMPT_VERSION, attempt=attempt,
        )
        generations.append(gen)

        if gen.truncated:
            errors = ["the answer was cut off; write fewer, shorter entries"]
            continue
        try:
            payload = extract_json(gen.text, expect=dict)
        except LLMError as e:
            errors = [str(e)]
            continue

        errors = _validate(payload)
        if not errors:
            entities = _build(payload, world.location or "")
            entities.generations = generations
            return entities

    raise LLMError(
        f"world generation failed after {MAX_REPAIRS + 1} attempts: " + "; ".join(errors)
    )
