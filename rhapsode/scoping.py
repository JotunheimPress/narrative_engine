"""Catalog subsetting (§8.2).

Never send the whole catalog. A 400-entry catalog produces an unusable grammar
and a distracted model. Scope to what this beat could plausibly be about:

  * the questgiver's own location, plus any location the beat's skeleton line
    names, plus (from beat 3 on) somewhere across the threshold to go
  * creatures in those locations
  * items tagged `quest`, or already named in the ledger
  * NPCs of the questgiver's faction, plus any faction with a relation entry

Target is 10-30 IDs. This is a real tuning knob and the constants below are the
dial: too narrow and every arc uses the same three monsters, too wide and
targeting drifts. `Scope.size` is reported by the harness so the dial can be
turned against evidence rather than taste.
"""

import hashlib
import re
from dataclasses import dataclass

from .models import (
    CatalogCreature,
    CatalogFaction,
    CatalogItem,
    CatalogLocation,
    CatalogNPC,
    Dossier,
    LedgerEntry,
    SkeletonBeat,
    WorldCatalog,
)

TARGET_MIN_IDS = 10
TARGET_MAX_IDS = 30
MAX_AWAY_LOCATIONS = 2          # how far past the threshold a single beat may range
AWAY_TAGS = ("wilderness", "dangerous", "hostile", "road")


@dataclass
class Scope:
    """A catalog subset, plus why it is this size."""

    catalog: WorldCatalog
    beat: int
    notes: list[str]
    questgiver_id: str = ""

    @property
    def size(self) -> int:
        return len(self.catalog.ids())

    @property
    def hash(self) -> str:
        """Stable over ID content, for the grammar cache key."""
        return hashlib.sha256(
            "|".join(sorted(self.catalog.ids())).encode()
        ).hexdigest()[:12]


def _home(catalog: WorldCatalog, dossier: Dossier) -> CatalogLocation | None:
    npc = next((n for n in catalog.npcs if n.id == dossier.npc_id), None)
    if not npc or not npc.location:
        return None
    return next((l for l in catalog.locations if l.id == npc.location), None)


def _named_in(text: str, locations: list[CatalogLocation]) -> list[CatalogLocation]:
    """Locations the skeleton line actually mentions, matched on name."""
    hits = []
    for loc in locations:
        # Match the distinctive part: "The Grey Fen" should hit on "the Fen" too.
        words = [w for w in re.findall(r"[A-Za-z]+", loc.name) if w.lower() != "the"]
        if not words:
            continue
        if loc.name.lower() in text.lower() or all(
            re.search(rf"\b{re.escape(w)}\b", text, re.I) for w in words
        ):
            hits.append(loc)
    return hits


def scope_for_beat(
    catalog: WorldCatalog,
    dossier: Dossier,
    beat_index: int,
    skeleton: list[SkeletonBeat] | None = None,
    ledger: list[LedgerEntry] | None = None,
) -> Scope:
    """The catalog subset a Stage B call for `beat_index` may reference."""
    notes: list[str] = []

    # --- locations -------------------------------------------------------
    locations: list[CatalogLocation] = []
    home = _home(catalog, dossier)
    if home:
        locations.append(home)
    else:
        notes.append(f"{dossier.npc_id} has no location in the catalog")

    line = next((s.intent for s in (skeleton or []) if s.beat == beat_index), "")
    for loc in _named_in(line, catalog.locations):
        if loc not in locations:
            locations.append(loc)
            notes.append(f"skeleton names {loc.name}")

    # From beat 3 the arc is across the threshold; a scope holding only home
    # cannot express `travel`, and beats 4-6 have nowhere to happen.
    if beat_index >= 3 and len(locations) < 2:
        away = [
            l for l in catalog.locations
            if l not in locations and any(t in AWAY_TAGS for t in l.tags)
        ] or [l for l in catalog.locations if l not in locations]
        added = away[:MAX_AWAY_LOCATIONS]
        locations += added
        if added:
            notes.append("skeleton named no destination; added "
                         + ", ".join(l.name for l in added))

    location_ids = {l.id for l in locations}

    # --- creatures in those locations ------------------------------------
    creatures: list[CatalogCreature] = [
        c for c in catalog.creatures if c.location in location_ids
    ]

    # --- items: quest-tagged, or already part of this arc's history -------
    mentioned = " ".join(e.summary for e in (ledger or []))
    items: list[CatalogItem] = [
        i for i in catalog.items
        if "quest" in i.tags or (i.name and i.name.lower() in mentioned.lower())
    ]

    # --- factions: the questgiver's own, plus anyone it has a stance on ---
    own = next((f for f in catalog.factions if f.id == dossier.faction), None)
    related_ids = {dossier.faction} | set(own.relations) if own else set()
    factions: list[CatalogFaction] = [f for f in catalog.factions if f.id in related_ids]

    # --- NPCs: the questgiver, whoever is nearby, and anyone whose faction
    #     the questgiver has a stance on.
    #
    # The location clause is not in §8.2 but is load-bearing: factions are
    # optional, and a questgiver with none produced `related_ids == set()`, so
    # NO other NPC entered scope. Beat 2 permits only `talk`, so its grammar had
    # no expressible objective and every arc in a factionless world fell back to
    # a template there.
    npcs: list[CatalogNPC] = [
        n for n in catalog.npcs
        if n.id == dossier.npc_id
        or n.location in location_ids
        or (n.faction and n.faction in related_ids)
    ]

    scoped = WorldCatalog(
        catalog_id=catalog.catalog_id,
        locations=locations, npcs=npcs, items=items,
        creatures=creatures, factions=factions,
    )
    scope = Scope(catalog=scoped, beat=beat_index, notes=notes,
                  questgiver_id=dossier.npc_id)

    if scope.size > TARGET_MAX_IDS:
        scope = _trim(scope, dossier)
    if scope.size < TARGET_MIN_IDS:
        scope.notes.append(
            f"scope is {scope.size} IDs, under the {TARGET_MIN_IDS} target — "
            f"expect repetitive targeting"
        )
    return scope


def _trim(scope: Scope, dossier: Dossier) -> Scope:
    """Shed the least load-bearing entries until the scope fits.

    Order matters: creatures and items are interchangeable colour, whereas
    dropping a location or the questgiver's own faction changes what the beat
    can be about at all.
    """
    cat = scope.catalog
    over = scope.size - TARGET_MAX_IDS
    dropped: list[str] = []

    for group_name in ("creatures", "items", "npcs"):
        group = getattr(cat, group_name)
        while over > 0 and len(group) > 1:
            victim = group.pop()
            if group_name == "npcs" and victim.id == dossier.npc_id:
                group.insert(0, victim)   # the questgiver is never optional
                break
            dropped.append(victim.id)
            over -= 1
        if over <= 0:
            break

    if dropped:
        scope.notes.append(f"trimmed to {TARGET_MAX_IDS} IDs, dropped {len(dropped)}")
    return scope
