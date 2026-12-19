"""Hand-written template quests — one per beat.

Bland, but structurally valid. The arc must never stall because generation
failed three times (§9.3). Also the only quest source that exists before the
planner and expander are built, which is what lets `harness/walk.py` exercise
the whole shape today.

Everything here is deterministic: same (arc seed, beat) in, same quest out.
"""

import random
from typing import Optional

from ..beats import Verb, beat
from ..models import (
    CatalogCreature,
    CatalogItem,
    CatalogLocation,
    CatalogNPC,
    Dossier,
    Objective,
    Quest,
    Reward,
    WorldCatalog,
    WorldDelta,
)

TEMPLATE_VERSION = "template.v1"


def _sentence(text: str) -> str:
    """Upper-case the first letter only. `str.capitalize()` lowercases the rest,
    which flattens the proper nouns these want/need lines are full of."""
    return text[:1].upper() + text[1:] if text else text


# ---------------------------------------------------------------------------
# Catalog picking — deterministic, tier- and tag-aware
# ---------------------------------------------------------------------------
def _rng(seed: int, beat_index: int, nonce: int = 0) -> random.Random:
    return random.Random(seed + beat_index * 1000 + nonce)


def _home(catalog: WorldCatalog, dossier: Dossier) -> CatalogLocation:
    """Where the questgiver actually stands. Beats 1, 2 and 8 happen here."""
    for npc in catalog.npcs:
        if npc.id == dossier.npc_id and npc.location:
            for loc in catalog.locations:
                if loc.id == npc.location:
                    return loc
    return catalog.locations[0]


def _away(catalog: WorldCatalog, dossier: Dossier, seed: int) -> CatalogLocation:
    """Somewhere that does not run by the questgiver's rules.

    Seeded on the ARC seed alone, never on beat or sibling: beat 3 crosses the
    threshold once, and beats 4-6 have to happen on the far side of that same
    crossing. Per-beat seeding scattered one arc over three unrelated places.
    """
    rng = random.Random(seed + 7919)
    home = _home(catalog, dossier)
    candidates = [
        loc for loc in catalog.locations
        if loc.id != home.id and ("dangerous" in loc.tags or "wilderness" in loc.tags)
    ] or [loc for loc in catalog.locations if loc.id != home.id]
    return rng.choice(candidates) if candidates else home


def _creature(
    catalog: WorldCatalog, location: CatalogLocation, tier: int, rng: random.Random
) -> Optional[CatalogCreature]:
    here = [c for c in catalog.creatures if c.location == location.id]
    pool = here or catalog.creatures
    if not pool:
        return None
    # Nearest tier at or below the beat's pressure, else the gentlest thing available.
    fitting = [c for c in pool if c.tier <= tier]
    return rng.choice(fitting) if fitting else min(pool, key=lambda c: c.tier)


def _item(catalog: WorldCatalog, rng: random.Random) -> Optional[CatalogItem]:
    pool = [i for i in catalog.items if "quest" in i.tags] or catalog.items
    return rng.choice(pool) if pool else None


def _reward_item(catalog: WorldCatalog, rng: random.Random) -> Optional[CatalogItem]:
    pool = [i for i in catalog.items if "reward" in i.tags] or catalog.items
    return rng.choice(pool) if pool else None


def _other_npc(
    catalog: WorldCatalog, dossier: Dossier, rng: random.Random, same_faction: bool = False
) -> Optional[CatalogNPC]:
    pool = [n for n in catalog.npcs if n.id != dossier.npc_id]
    if same_faction and dossier.faction:
        pool = [n for n in pool if n.faction == dossier.faction] or pool
    return rng.choice(pool) if pool else None


# ---------------------------------------------------------------------------
# The templates
# ---------------------------------------------------------------------------
def _talk_or_fetch(
    ally: Optional[CatalogNPC],
    item: Optional[CatalogItem],
    location: CatalogLocation,
) -> list[Objective]:
    """A conversational objective that is not "talk to the person talking to you".

    Beats 1, 2 and 8 are scenes with the questgiver, but their *objective* has to
    send the player somewhere — the grammar excludes self-talk for the same
    reason (see grammar.legal_objectives), and the two paths must not disagree.
    """
    if ally:
        return [Objective(verb=Verb.TALK, target=ally.id, count=1,
                          location=ally.location or location.id)]
    if item:
        return [Objective(verb=Verb.FETCH, target=item.id, count=1, location=location.id)]
    return []


def template_quest(
    beat_index: int,
    dossier: Dossier,
    catalog: WorldCatalog,
    seed: int = 0,
    arc_id: str = "",
    sibling: int = 0,
) -> Quest:
    """A structurally valid quest for `beat_index`.

    `sibling` distinguishes the 2-4 quests of the beat-4 fan-out; it is ignored
    elsewhere. Verb choice is pinned per beat, never sampled, so the template
    output can never violate the beat table.
    """
    b = beat(beat_index)
    rng = _rng(seed, beat_index, sibling)
    npc = dossier.name
    home = _home(catalog, dossier)
    away = _away(catalog, dossier, seed)
    item = _item(catalog, rng)
    ally = _other_npc(catalog, dossier, rng, same_faction=True)

    objectives: list[Objective] = []
    rewards: list[Reward] = []
    deltas: list[WorldDelta] = []
    title = f"{npc}'s Errand"
    hook = f"{npc} has something to ask of you."
    completion = f"{npc} accepts what you have brought."
    failure = f"{npc} says nothing for a moment, and then moves on."

    if beat_index == 1:  # You — establish the normal
        title = f"A Day in {home.name}"
        hook = (f"\"Nothing dramatic,\" {npc} says. \"Just the ordinary running of things. "
                f"Walk with me a while and you'll see how {home.name} keeps itself.\"")
        objectives = _talk_or_fetch(ally, item, home)
        completion = f"\"There. That's the whole of it,\" {npc} says. \"Most days look like that one.\""

    elif beat_index == 2:  # Need — the ask
        title = "The Ask"
        hook = (f"\"I need something,\" {npc} says, and stops, as though the sentence "
                f"cost more than expected. \"{_sentence(dossier.want)}. That's all.\"")
        objectives = _talk_or_fetch(ally, item, home)
        completion = f"\"Then you understand what I'm asking,\" {npc} says. \"Good.\""

    elif beat_index == 3:  # Go — cross the threshold
        title = f"The Road to {away.name}"
        hook = (f"\"It isn't here,\" {npc} says. \"It's out at {away.name}, and I can't go — "
                f"so you'll go, and you'll go today.\"")
        objectives = [Objective(verb=Verb.TRAVEL, target=away.id, count=1, location=away.id)]
        completion = f"\"You reached it,\" {npc} says. \"That's further than I've managed in years.\""

    elif beat_index == 4:  # Search — the long middle, 2-4 siblings
        creature = _creature(catalog, away, tier=2, rng=rng)
        variants = [
            ("What the Fen Keeps",
             f"\"Whatever's out there is thinning the ranks,\" {npc} says. \"Thin it back.\"",
             [Objective(verb=Verb.KILL, target=creature.id, count=4, location=away.id)]
             if creature else []),
            ("Small Things, Carried Far",
             f"\"There's a piece of this I can't reach from a desk,\" {npc} says. "
             f"\"Bring it to me and I'll tell you the rest.\"",
             [Objective(verb=Verb.FETCH, target=item.id, count=1, location=away.id)]
             if item else []),
            ("Someone Who Was There",
             f"\"Someone saw it happen,\" {npc} says. \"Find out who, and get them talking.\"",
             [Objective(verb=Verb.TALK, target=ally.id, count=1,
                        location=ally.location or home.id)] if ally else []),
            ("The Long Way Round",
             f"\"Try it again,\" {npc} says, \"and this time don't come back empty.\"",
             [Objective(verb=Verb.FETCH, target=item.id, count=2, location=away.id)]
             if item else []),
        ]
        title, hook, objectives = variants[sibling % len(variants)]
        completion = f"\"That's a piece of it,\" {npc} says. \"Not the whole. A piece.\""
        failure = f"\"Then it's worse out there than I was told,\" {npc} says."

    elif beat_index == 5:  # Find — get the thing wanted
        creature = _creature(catalog, away, tier=3, rng=rng)
        title = "What Was Wanted"
        hook = (f"\"It's there. I know it's there,\" {npc} says. \"Bring it out and this "
                f"ends the way I said it would.\"")
        objectives = [o for o in (
            Objective(verb=Verb.KILL, target=creature.id, count=1, location=away.id)
            if creature else None,
            Objective(verb=Verb.FETCH, target=item.id, count=1, location=away.id)
            if item else None,
        ) if o]
        completion = (f"{npc} holds it a long moment. \"I thought it would feel different "
                      f"than this,\" they say.")

    elif beat_index == 6:  # Take — pay the price
        creature = _creature(catalog, away, tier=3, rng=rng)
        title = "The Price"
        hook = (f"\"They followed you back,\" {npc} says, very evenly. \"That's on me. "
                f"Stand with me and we'll settle it here.\"")
        objectives = [Objective(verb=Verb.KILL, target=creature.id, count=2, location=away.id)] \
            if creature else [Objective(verb=Verb.ESCORT, target=ally.id, count=1, location=home.id)] \
            if ally else []
        completion = f"\"Well,\" {npc} says. \"Now we both know what it cost.\""

    elif beat_index == 7:  # Return — come back changed
        title = f"Back to {home.name}"
        hook = (f"\"Take me home,\" {npc} says. \"I'd rather not walk into {home.name} "
                f"on my own looking like this.\"")
        objectives = [Objective(verb=Verb.ESCORT, target=dossier.npc_id, count=1, location=home.id)] \
            if _home(catalog, dossier) else []
        completion = f"{npc} looks at {home.name} for a while before going in."

    elif beat_index == 8:  # Change — the new normal
        title = "The New Normal"
        hook = (f"\"Sit,\" {npc} says. \"I've been wrong about something for a long while "
                f"and I'd like to say it out loud once.\"")
        objectives = _talk_or_fetch(ally, item, home)
        completion = (f"\"{_sentence(dossier.need)},\" {npc} says. \"That's the thing. "
                      f"Took the whole of it to get there.\"")

    # Relationship movement comes from the beat table, so a template quest and a
    # generated one move the arc by the same amount.
    deltas = [WorldDelta(key=f"rel.{axis}", op="add", value=value)
              for axis, value in b.deltas]

    reward = _reward_item(catalog, rng)
    if reward and beat_index in (4, 5, 6, 8):
        rewards = [Reward(type="item", id=reward.id, count=1)]

    return Quest(
        arc_id=arc_id,
        beat=beat_index,
        title=title,
        hook=hook,
        objectives=objectives,
        completion=completion,
        failure=failure,
        rewards=rewards,
        world_deltas=deltas,
        min_completions=b.min_completions if b.is_fan_out else 1,
        prompt_version=TEMPLATE_VERSION,
        generated_by="template",
    )
